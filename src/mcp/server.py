"""OpenYuGi MCP server: tools for agents, as a thin layer over the REST API.

Every tool is one or a few calls to ``/api/v1`` with the configured API key (see
``client.py``); nothing reads or writes OpenYuGi's files directly. Results are
kept small and say what changed, with the history ``correlation_id`` of the call
(look it up with ``history_query(correlation_id=...)``).

Tools are grouped by name prefix: ``info_``, ``catalog_``, ``collection_``,
``storage_``, ``deck_``, ``history_``, ``settings_`` and ``keys_``, plus the
feature-detected ``prices_``, ``purchases_``, ``ledger_``, ``sealed_``, ``opening_``, ``undo_``, ``scan_``, ``backup_`` and ``images_`` tools,
which only work on servers that offer those routes (they say so otherwise).
"""

from __future__ import annotations

import base64
import binascii
import functools
import os
import tempfile
from typing import Annotated, Any, Awaitable, Callable, Dict, List, Literal, Optional, Union

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from src.mcp.client import ApiError, FeatureUnavailable, OpenYuGiApi, Result, Unreachable, seg

INSTRUCTIONS = """\
OpenYuGi is a Yu-Gi-Oh! collection manager. These tools act through its API with an API key;
the key's scope (read < write < admin) decides what is allowed, and every change is recorded in
the history with the key name and source "mcp".
Guidelines: look things up before changing them (catalog_search_cards, collection_list_cards);
identify printings by set_code and rarity (or variant_id); ask the user before any tool marked
DESTRUCTIVE and before bulk changes; cite the source of every price you record; after a change,
report what changed and its correlation_id. Tools that need a newer OpenYuGi say so clearly.
"""

COLLECTION = Annotated[str, Field(description="Collection file name, e.g. main.json (see collection_list)")]
CARD_ID = Annotated[int, Field(description="Card (passcode) id from the catalog, e.g. 89631139")]
LANGUAGE = Annotated[str, Field(description="Card database language code", pattern=r"^[a-z]{2}$")]
FOLDER = Annotated[str, Field(description="Deck folder path; 'main' is the root, nested as 'Tournament/2026'")]
REQUEST_ID = Annotated[Optional[str], Field(description="Your own id for this change. Repeating the call with it after a lost "
                                                        "answer never records twice")]
NEW_ID = Annotated[str, Field(min_length=1, max_length=200, description="Your own new id for this one change. Send the same id if you repeat the call "
                              "after a lost answer: then it is not recorded twice. Another change needs another id")]
DETAIL_LIMIT = 50


def _collection_summary(collection: Dict[str, Any]) -> Dict[str, Any]:
    cards = collection.get("cards") or []
    copies = 0
    for card in cards:
        for variant in card.get("variants") or []:
            copies += sum(int(e.get("quantity") or 0) for e in variant.get("entries") or [])
    return {"name": collection.get("name"), "distinct_cards": len(cards), "copies": copies}


def _card_brief(card: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "name", "type", "attribute", "race", "level", "atk", "def", "archetype")
    brief = {k: card.get(k) for k in keys if card.get(k) is not None}
    brief["printings"] = len(card.get("card_sets") or [])
    return brief


def _changed(result: Result, what: str, /, **details: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True, "changed": what}
    out.update({k: v for k, v in details.items() if v is not None})
    if result.correlation_id:
        out["correlation_id"] = result.correlation_id
        out["history"] = f"history_query(correlation_id='{result.correlation_id}') lists the recorded entries"
    return out


OUTPUT_DIR_ENV = "OPENYUGI_MCP_OUTPUT_DIR"


def build_server(api: OpenYuGiApi, *, output_dir: Optional[str] = None) -> MCPServer:
    """``output_dir`` (default: ``$OPENYUGI_MCP_OUTPUT_DIR``) is the only folder a tool may write
    to (``backup_export``); without it, no tool writes files."""
    if output_dir is None:
        output_dir = os.environ.get(OUTPUT_DIR_ENV) or None
    server = MCPServer("openyugi", instructions=INSTRUCTIONS)

    def tool(*, read_only: bool = False, destructive: bool = False, idempotent: bool = False,
             needs: Optional[tuple] = None):
        """Register a tool. ``needs=(method, path, feature)`` feature-detects an optional route."""

        def decorate(func: Callable[..., Awaitable[Any]]):
            @functools.wraps(func)
            async def wrapper(*args: Any, **kwargs: Any) -> Dict[str, Any]:
                try:
                    if needs:
                        await api.require(*needs)
                    result = await func(*args, **kwargs)
                except (ApiError, FeatureUnavailable, Unreachable, ValueError) as exc:
                    raise ToolError(str(exc)) from None
                # One structured JSON object per call (a bare list would become many content blocks).
                return result if isinstance(result, dict) else {"items": result}


            annotations = ToolAnnotations(read_only_hint=read_only, destructive_hint=destructive,
                                          idempotent_hint=idempotent or read_only, open_world_hint=False)
            # Plain JSON text: SDK-structured output would wrap every result in {"result": ...}.
            return server.tool(annotations=annotations, structured_output=False)(wrapper)

        return decorate

    async def call(method: str, path: str, **kwargs: Any) -> Result:
        return await api.request(method, path, **kwargs)

    # ------------------------------------------------------------------ info

    @tool(read_only=True)
    async def info_whoami() -> Dict[str, Any]:
        """Who the API key is (name, scope) and which optional OpenYuGi features this server offers."""
        me = (await call("GET", "/auth/me")).data
        routes = await api.routes()
        features = {
            "catalog_admin": ("PATCH", "/api/v1/db/cards/{card_id}") in routes,
            "prices": ("POST", "/api/v1/prices/points") in routes,
            "purchases": ("POST", "/api/v1/purchases") in routes,
            "ledger": ("POST", "/api/v1/ledger/transactions") in routes,
            "sealed": ("POST", "/api/v1/sealed/products") in routes,
            "openings": ("POST", "/api/v1/openings/cards/scan") in routes,
            "undo": ("POST", "/api/v1/undo") in routes,
            "scan": ("POST", "/api/v1/scan") in routes,
            "backup": ("GET", "/api/v1/backup/export") in routes,
            "images": ("GET", "/api/v1/images/{filename}") in routes,
        }
        return {"me": me, "features": features}

    @tool(read_only=True)
    async def info_describe_route(
        method: Annotated[str, Field(description="HTTP method, e.g. POST")],
        path: Annotated[str, Field(description="Route template, e.g. /prices/points or /api/v1/prices/points")],
    ) -> Dict[str, Any]:
        """The OpenAPI description (parameters, body schema) of one OpenYuGi API route. Use it to build
        the `body` of tools that take a free-form body (prices, purchases)."""
        return await api.describe(method, path)

    # ------------------------------------------------------------------ catalog (read)

    @tool(read_only=True)
    async def catalog_search_cards(
        name: Annotated[Optional[str], Field(description="Part of the card name")] = None,
        archetype: Optional[str] = None,
        type: Annotated[Optional[str], Field(description="e.g. 'Spell Card', 'Effect Monster'")] = None,
        attribute: Optional[str] = None,
        race: Optional[str] = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
    ) -> Dict[str, Any]:
        """Search the card catalog (all cards OpenYuGi knows). Returns brief matches; use
        catalog_get_card for printings (set codes, rarities, variant ids)."""
        if not any((name, archetype, type, attribute, race)):
            raise ToolError("Give at least one filter (name, archetype, type, attribute or race)")
        cards = (await call("GET", "/db/cards", params={"name": name, "archetype": archetype, "type": type,
                                                       "attribute": attribute, "race": race})).data
        return {"total": len(cards), "cards": [_card_brief(c) for c in cards[:limit]]}

    @tool(read_only=True)
    async def catalog_get_card(card_id: CARD_ID) -> Dict[str, Any]:
        """One catalog card with its text and every printing (set_code, set_rarity, variant_id, image id)."""
        return (await call("GET", f"/db/cards/{seg(card_id)}")).data

    @tool(read_only=True)
    async def catalog_list_sets(
        query: Annotated[Optional[str], Field(description="Filter by set name or code")] = None,
        limit: Annotated[int, Field(ge=1, le=1000)] = 50,
    ) -> Dict[str, Any]:
        """Known sets (code, name, release date)."""
        sets = (await call("GET", "/db/sets")).data
        if query:
            q = query.lower()
            sets = [s for s in sets if q in str(s.get("name", "")).lower() or q in str(s.get("code", "")).lower()]
        return {"total": len(sets), "sets": sets[:limit]}

    @tool(read_only=True)
    async def catalog_get_set(set_code: Annotated[str, Field(description="Set code or prefix, e.g. LOB")]) -> Dict[str, Any]:
        """A set with the cards printed in it."""
        return (await call("GET", f"/db/sets/{seg(set_code)}")).data

    # ------------------------------------------------------------------ catalog (admin)

    @tool()
    async def catalog_import_from_yugipedia(
        url: Annotated[str, Field(description="https://yugipedia.com/wiki/... page of a card or a set")],
        kind: Literal["card", "set"] = "card",
    ) -> Dict[str, Any]:
        """Import a card or a whole set from Yugipedia into the catalog (admin key). Use for cards the
        downloaded database does not have yet."""
        r = await call("POST", f"/db/import/{seg(kind)}", json={"url": url})
        return _changed(r, f"Imported {kind} from Yugipedia", result=r.data)

    CATALOG = "catalog administration (catalog overlay)"

    @tool(needs=("PATCH", "/db/cards/{card_id}", CATALOG))
    async def catalog_edit_card(
        card_id: CARD_ID,
        fields: Annotated[Dict[str, Any], Field(description=(
            "Fields to change: name, type, frameType, desc, typeline, race, atk, def, level, scale, "
            "linkval, linkmarkers, attribute, archetype"))],
        language: LANGUAGE = "en",
    ) -> Dict[str, Any]:
        """Edit catalog card details (admin key). Kept as a local edit that survives database refreshes."""
        r = await call("PATCH", f"/db/cards/{seg(card_id)}", json=fields, params={"language": language})
        return _changed(r, f"Edited card {card_id}: {', '.join(sorted(fields))}", card=_card_brief(r.data))

    @tool(needs=("POST", "/db/cards", CATALOG))
    async def catalog_create_custom_card(
        name: str,
        type: Annotated[str, Field(description="e.g. 'Effect Monster', 'Spell Card'")],
        fields: Annotated[Optional[Dict[str, Any]], Field(description="Other card fields (desc, atk, ...), optional id")] = None,
        language: LANGUAGE = "en",
    ) -> Dict[str, Any]:
        """Create a card that is not in the downloaded database (admin key). Add printings with
        catalog_add_variant."""
        body = {**(fields or {}), "name": name, "type": type}
        r = await call("POST", "/db/cards", json=body, params={"language": language})
        return _changed(r, f"Created custom card {r.data.get('id')}", card=_card_brief(r.data))

    @tool(destructive=True, needs=("DELETE", "/db/cards/{card_id}", CATALOG))
    async def catalog_delete_card(card_id: CARD_ID, language: LANGUAGE = "en") -> Dict[str, Any]:
        """DESTRUCTIVE: remove a card from the catalog (admin key; stays removed after refreshes).
        Ask the user first."""
        r = await call("DELETE", f"/db/cards/{seg(card_id)}", params={"language": language})
        return _changed(r, f"Deleted card {card_id}", message=r.data.get("message"))

    @tool(needs=("POST", "/db/cards/{card_id}/variants", CATALOG))
    async def catalog_add_variant(
        card_id: CARD_ID,
        set_code: Annotated[str, Field(description="e.g. LOB-EN001")],
        set_rarity: Annotated[str, Field(description="e.g. Ultra Rare")],
        image_id: Annotated[Optional[int], Field(description="Artwork id (card_images) if not the default")] = None,
        set_name: Optional[str] = None,
        language: LANGUAGE = "en",
    ) -> Dict[str, Any]:
        """Add a printing (set code + rarity + artwork) to a catalog card (admin key)."""
        body = {"set_code": set_code, "set_rarity": set_rarity, "image_id": image_id, "set_name": set_name}
        r = await call("POST", f"/db/cards/{seg(card_id)}/variants",
                       json={k: v for k, v in body.items() if v is not None}, params={"language": language})
        return _changed(r, f"Added {set_code} {set_rarity} to card {card_id}", variant=r.data)

    @tool(needs=("PATCH", "/db/cards/{card_id}/variants/{variant_id}", CATALOG))
    async def catalog_edit_variant(
        card_id: CARD_ID,
        variant_id: str,
        set_code: Optional[str] = None,
        set_rarity: Optional[str] = None,
        image_id: Optional[int] = None,
        cardmarket_url: Optional[str] = None,
        language: LANGUAGE = "en",
    ) -> Dict[str, Any]:
        """Change a printing's set code, rarity, artwork or Cardmarket link (admin key). Refused (409)
        if it would duplicate another printing of the card."""
        body = {"set_code": set_code, "set_rarity": set_rarity, "image_id": image_id, "cardmarket_url": cardmarket_url}
        body = {k: v for k, v in body.items() if v is not None}
        if not body:
            raise ToolError("Nothing to change")
        r = await call("PATCH", f"/db/cards/{seg(card_id)}/variants/{seg(variant_id)}", json=body, params={"language": language})
        return _changed(r, f"Edited variant {variant_id} of card {card_id}", variant=r.data)

    @tool(destructive=True, needs=("DELETE", "/db/cards/{card_id}/variants/{variant_id}", CATALOG))
    async def catalog_delete_variant(card_id: CARD_ID, variant_id: str, language: LANGUAGE = "en") -> Dict[str, Any]:
        """DESTRUCTIVE: remove one printing from a catalog card (admin key). Ask the user first."""
        r = await call("DELETE", f"/db/cards/{seg(card_id)}/variants/{seg(variant_id)}", params={"language": language})
        return _changed(r, f"Deleted variant {variant_id} of card {card_id}")

    @tool(needs=("POST", "/db/sets/{prefix}/rename", CATALOG))
    async def catalog_rename_set_prefix(
        prefix: Annotated[str, Field(description="Current set prefix, e.g. LOB")],
        new_prefix: str,
        language: LANGUAGE = "en",
    ) -> Dict[str, Any]:
        """Rename a set prefix on every printing (admin key), e.g. WC08 -> WC8X. Also applies to printings a
        later refresh brings back. Ask the user first: it changes many printings."""
        r = await call("POST", f"/db/sets/{seg(prefix)}/rename", json={"new_prefix": new_prefix}, params={"language": language})
        return _changed(r, f"Renamed {prefix} to {new_prefix}", count=r.data.get("count"))

    @tool(needs=("POST", "/db/sets/{prefix}/rarities", CATALOG))
    async def catalog_add_set_rarity(prefix: str, rarity: str, language: LANGUAGE = "en") -> Dict[str, Any]:
        """Add a rarity to every card of a set (admin key), e.g. a reprint in Quarter Century Secret Rare."""
        r = await call("POST", f"/db/sets/{seg(prefix)}/rarities", json={"rarity": rarity}, params={"language": language})
        return _changed(r, f"Added {rarity} to set {prefix}", count=r.data.get("count"))

    @tool(destructive=True, needs=("DELETE", "/db/sets/{prefix}", CATALOG))
    async def catalog_delete_set(prefix: str, language: LANGUAGE = "en") -> Dict[str, Any]:
        """DESTRUCTIVE: remove every printing of a set from the catalog (admin key). Ask the user first."""
        r = await call("DELETE", f"/db/sets/{seg(prefix)}", params={"language": language})
        return _changed(r, f"Deleted set {prefix}", count=r.data.get("count"))

    @tool(needs=("POST", "/db/update/check", CATALOG))  # writes the cache and report, not the catalog
    async def catalog_update_check(refresh: bool = False, max_requests: Optional[int] = None,
                                   wait: bool = True) -> Dict[str, Any]:
        """Reviewed card database update, step 1 (admin key; changes nothing): fetch Yugipedia and YGOPRODeck
        (cached; ``refresh`` downloads again) and write a dry-run report with counts per category: new cards and
        printings, renames, field changes, conflicts, suspicious values. ``max_requests`` caps real requests."""
        body: Dict[str, Any] = {"refresh": refresh, "wait": wait}
        if max_requests is not None:
            body["max_requests"] = max_requests
        return (await call("POST", "/db/update/check", json=body)).data

    @tool(read_only=True, needs=("GET", "/db/update/items", CATALOG))
    async def catalog_update_items(category: Optional[str] = None, language: Optional[LANGUAGE] = None,
                                   kind: Literal["items", "conflicts", "unreleased", "local"] = "items",
                                   limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        """Items of the last update report: proposed changes (with catalog, Yugipedia and YGOPRODeck values and
        flags), conflicts, skipped unreleased cards, or local edits Yugipedia disagrees with."""
        params: Dict[str, Any] = {"kind": kind, "limit": limit, "offset": offset}
        if category:
            params["category"] = category
        if language:
            params["language"] = language
        return (await call("GET", "/db/update/items", params=params)).data

    @tool(destructive=True, needs=("POST", "/db/update/apply", CATALOG))
    async def catalog_update_apply(ids: Optional[List[str]] = None, categories: Optional[List[str]] = None,
                                   include_flagged: bool = False, dry_run: bool = True,
                                   safe_only: bool = False) -> Dict[str, Any]:
        """DESTRUCTIVE (overwrites catalog fields): reviewed card database update, step 2 (admin key): apply
        report items as local catalog edits (in the
        history, undoable; local edits are never overwritten). Pick ``ids``, or ``categories`` (new_card,
        new_printing, rename, text, field, field:def ...), or neither for every preselected item. Flagged items
        (suspicious or sources disagree) only by id or with ``include_flagged``. Default ``dry_run``: show what
        would be applied. Ask the user before ``dry_run=false``."""
        body: Dict[str, Any] = {"include_flagged": include_flagged, "dry_run": dry_run}
        if safe_only:
            body["safe_only"] = True  # known rarity, Yugipedia-confirmed, released, sources agree
        if ids is not None:
            body["ids"] = ids
        if categories is not None:
            body["categories"] = categories
        r = await call("POST", "/db/update/apply", json=body)
        return r.data if dry_run else _changed(r, "Catalog update applied", result=r.data)

    @tool(read_only=True, needs=("GET", "/db/overlay/summary", CATALOG))
    async def catalog_local_edits_summary() -> Dict[str, Any]:
        """Counts of local catalog edits (custom cards, edited cards, variants, set rules) and the
        one-time migration status per language."""
        return (await call("GET", "/db/overlay/summary")).data

    @tool(read_only=True, needs=("GET", "/db/overlay/migration/report", CATALOG))
    async def catalog_migration_report(
        language: LANGUAGE = "en",
        kind: Annotated[Optional[str], Field(description=(
            "Only this section: possible_deletions, field_edits, custom_cards, variant_adds, variant_edits"))] = None,
        state: Annotated[Optional[Literal["pending", "applied", "dismissed"]], Field(
            description="For possible_deletions: only rows in this state")] = None,
        limit: Annotated[int, Field(ge=1, le=1000)] = 100,
    ) -> Dict[str, Any]:
        """The one-time catalog migration report (admin key): what was kept from the old database and the
        possible deletions to decide on."""
        report = (await call("GET", "/db/overlay/migration/report", params={"language": language})).data
        items = report.get("items") or {}
        sections = [kind] if kind else list(items)
        out = {k: v for k, v in report.items() if k != "items"}
        for name in sections:
            rows = items.get(name) or []
            if state:
                rows = [r for r in rows if r.get("state", "pending") == state]
            out[name] = {"total": len(rows), "rows": [{k: v for k, v in r.items() if k != "card"} for r in rows[:limit]]}
        return out

    @tool(destructive=True, needs=("POST", "/db/overlay/migration/possible-deletions", CATALOG))
    async def catalog_resolve_possible_deletions(
        action: Literal["apply", "dismiss", "undo"],
        ids: Annotated[Optional[List[str]], Field(description="Row ids from catalog_migration_report; omit for all eligible rows")] = None,
        language: LANGUAGE = "en",
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (action='apply' hides printings): decide possible deletions from the migration report
        (admin key); confirm with the user. 'dismiss' keeps them, 'undo' restores applied ones."""
        body: Dict[str, Any] = {"action": action}
        if ids is not None:
            body["ids"] = ids
        r = await call("POST", "/db/overlay/migration/possible-deletions", json=body, params={"language": language})
        return _changed(r, f"{action}: {r.data.get('changed')} possible deletions", ids=r.data.get("ids"))

    @tool(read_only=True, needs=("GET", "/banlists", CATALOG))
    async def catalog_banlists(name: Annotated[Optional[str], Field(description="Banlist name; omit to list them")] = None) -> Dict[str, Any]:
        """List banlists, or get one (card id -> status)."""
        return (await call("GET", f"/banlists/{seg(name)}" if name else "/banlists")).data

    # ------------------------------------------------------------------ collections

    @tool(read_only=True)
    async def collection_list() -> Dict[str, Any]:
        """Collection files (use the file name, e.g. main.json, in the other tools)."""
        return (await call("GET", "/collections")).data

    @tool(read_only=True)
    async def collection_list_cards(
        collection: COLLECTION,
        name: Annotated[Optional[str], Field(description="Part of the card name")] = None,
        card_id: Optional[int] = None,
        archetype: Optional[str] = None,
        limit: Annotated[int, Field(ge=1, le=500)] = DETAIL_LIMIT,
    ) -> Dict[str, Any]:
        """Cards in a collection with their printings and entries (quantity, condition, language, edition,
        storage). Filter to keep results small."""
        cards = (await call("GET", f"/collections/{seg(collection)}/cards",
                            params={"name": name, "card_id": card_id, "archetype": archetype})).data["cards"]
        return {"total": len(cards), "cards": cards[:limit]}

    @tool(read_only=True)
    async def collection_summary(collection: COLLECTION) -> Dict[str, Any]:
        """Name, description and counts of a collection."""
        data = (await call("GET", f"/collections/{seg(collection)}")).data
        return {**_collection_summary(data), "description": data.get("description")}

    @tool()
    async def collection_create(name: str) -> Dict[str, Any]:
        """Create an empty collection (returns its file name for the other tools)."""
        r = await call("POST", "/collections", json={"name": name})
        return _changed(r, f"Created collection {name}", collection=_collection_summary(r.data))

    @tool()
    async def collection_add_card(
        collection: COLLECTION,
        card_id: CARD_ID,
        set_code: Annotated[str, Field(description="Printing's set code, e.g. LOB-EN001")],
        rarity: Annotated[str, Field(description="Printing's rarity, e.g. Ultra Rare")],
        quantity: Annotated[int, Field(gt=0)] = 1,
        condition: Annotated[str, Field(description="Mint, Near Mint, Excellent, Good, Light Played, Played, Poor")] = "Near Mint",
        language: Annotated[str, Field(description="Card language: EN, DE, FR, IT, ES, PT, JP, KR, ...")] = "EN",
        first_edition: bool = False,
        storage_location: Annotated[Optional[str], Field(description="Existing storage name; omit for unassigned")] = None,
        image_id: Optional[int] = None,
        variant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Add copies of a card printing to a collection. Take set_code and rarity from catalog_get_card: the API
        does not reject printings the catalog does not list."""
        body = {"card_id": card_id, "set_code": set_code, "rarity": rarity, "quantity": quantity,
                "condition": condition, "language": language, "first_edition": first_edition,
                "storage_location": storage_location, "image_id": image_id, "variant_id": variant_id}
        r = await call("POST", f"/collections/{seg(collection)}/cards", json={k: v for k, v in body.items() if v is not None})
        return _changed(r, f"Added {quantity}x {card_id} {set_code} {rarity} to {collection}",
                        collection=_collection_summary(r.data["collection"]))

    @tool(destructive=True)
    async def collection_set_quantity(
        collection: COLLECTION,
        card_id: CARD_ID,
        set_code: str,
        rarity: str,
        quantity: Annotated[int, Field(ge=0, description="New total for this entry; 0 removes it")],
        condition: str = "Near Mint",
        language: str = "EN",
        first_edition: bool = False,
        storage_location: Optional[str] = None,
        variant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE when lowering: set the quantity of one entry (printing + condition + language + edition +
        storage); lowering it removes copies, so confirm with the user."""
        body = {"card_id": card_id, "set_code": set_code, "rarity": rarity, "quantity": quantity,
                "condition": condition, "language": language, "first_edition": first_edition,
                "storage_location": storage_location, "variant_id": variant_id}
        r = await call("PATCH", f"/collections/{seg(collection)}/cards/{seg(card_id)}",
                       json={k: v for k, v in body.items() if v is not None})
        return _changed(r, f"Set {card_id} {set_code} {rarity} to {quantity} in {collection}",
                        collection=_collection_summary(r.data["collection"]))

    @tool(destructive=True)
    async def collection_remove_card(
        collection: COLLECTION,
        card_id: CARD_ID,
        variant_id: Optional[str] = None,
        set_code: Optional[str] = None,
        rarity: Optional[str] = None,
        language: Optional[str] = None,
        condition: Optional[str] = None,
        first_edition: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE: remove copies of a card from a collection (all copies matching the filters; with no
        filters, every copy of the card). Confirm with the user first."""
        params = {"variant_id": variant_id, "set_code": set_code, "rarity": rarity, "language": language,
                  "condition": condition, "first_edition": first_edition}
        r = await call("DELETE", f"/collections/{seg(collection)}/cards/{seg(card_id)}", params=params)
        return _changed(r, f"Removed card {card_id} copies from {collection}",
                        collection=_collection_summary(r.data["collection"]))

    @tool(destructive=True)
    async def collection_edit_entry(
        collection: COLLECTION,
        entry: Annotated[Dict[str, Any], Field(description=(
            "The entry to change: card_id, variant_id (or set_code + rarity), condition, language, "
            "first_edition, storage_location, storage_position"))],
        changes: Annotated[Dict[str, Any], Field(description=(
            "Fields to change: condition, language, first_edition, storage_location, storage_position, "
            "quantity (0 removes), purchase_price, market_value, purchase_date (YYYY-MM-DD)"))],
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (quantity 0 removes the entry; values are overwritten): change one entry's condition,
        language, edition, storage, quantity or purchase details."""
        r = await call("PATCH", f"/collections/{seg(collection)}/entries", json={"entry": entry, "changes": changes})
        return _changed(r, f"Edited an entry of card {entry.get('card_id')} in {collection}",
                        fields=sorted(changes), collection=_collection_summary(r.data))

    @tool()
    async def collection_move_entry(
        collection: COLLECTION,
        entry: Annotated[Dict[str, Any], Field(description="The entry, as for collection_edit_entry")],
        to_storage: Annotated[Optional[str], Field(description="Destination storage name; null = unassigned")],
        quantity: Annotated[int, Field(ge=1)] = 1,
        to_position: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Move copies of an entry to another storage location (box, binder, ...)."""
        body = {"entry": entry, "to_storage": to_storage, "to_position": to_position, "quantity": quantity}
        r = await call("POST", f"/collections/{seg(collection)}/entries/move", json=body)
        return _changed(r, f"Moved {quantity} copies to {to_storage or 'unassigned'}",
                        collection=_collection_summary(r.data))

    @tool(destructive=True)
    async def collection_batch(
        collection: COLLECTION,
        operations: Annotated[List[Dict[str, Any]], Field(description=(
            "Up to 1000 operations, each with op = add | set | remove | edit | move and that operation's "
            "fields (see info_describe_route('POST', '/collections/{filename}/batch')). All or nothing."))],
        description: Annotated[Optional[str], Field(description="Shown in the undo log")] = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (set/remove operations remove copies): apply many collection changes at once, all or
        nothing, as one history operation. Confirm bulk changes with the user."""
        body: Dict[str, Any] = {"operations": operations}
        if description:
            body["description"] = description
        r = await call("POST", f"/collections/{seg(collection)}/batch", json=body)
        return _changed(r, f"Applied {r.data.get('applied')} operations to {collection}",
                        collection=_collection_summary(r.data["collection"]))

    # ------------------------------------------------------------------ storage

    @tool(read_only=True)
    async def storage_list(collection: COLLECTION) -> Dict[str, Any]:
        """Storage locations (boxes, binders, ...) of a collection with card counts."""
        return (await call("GET", f"/collections/{seg(collection)}/storage")).data

    @tool()
    async def storage_create(
        collection: COLLECTION,
        name: str,
        type: Annotated[Optional[str], Field(description="e.g. Box, Binder, Deck Box")] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a storage location in a collection."""
        body = {k: v for k, v in {"name": name, "type": type, "description": description}.items() if v is not None}
        r = await call("POST", f"/collections/{seg(collection)}/storage", json=body)
        return _changed(r, f"Created storage {name}", storage=r.data)

    # ------------------------------------------------------------------ decks

    @tool(read_only=True)
    async def deck_list(
        query: Annotated[str, Field(description="Text search over name, folder, notes, format, tags")] = "",
        folder: Optional[str] = None,
        collection: Annotated[Optional[str], Field(description="Compute ownership % against this collection")] = None,
    ) -> Dict[str, Any]:
        """Decks with folder, size, tags and (with a collection) ownership percentage."""
        return (await call("GET", "/decks", params={"q": query or None, "folder": folder, "collection": collection})).data

    @tool(read_only=True)
    async def deck_get(name: str, folder: FOLDER = "main") -> Dict[str, Any]:
        """A deck's main, extra and side card ids."""
        return (await call("GET", f"/decks/{seg(name)}", params={"folder": folder})).data

    @tool()
    async def deck_create(
        name: str,
        main: List[int],
        extra: List[int] = [],
        side: List[int] = [],
        folder: FOLDER = "main",
    ) -> Dict[str, Any]:
        """Create a deck from card ids (one id per copy)."""
        r = await call("POST", "/decks", json={"name": name, "folder": folder, "main": main, "extra": extra, "side": side})
        return _changed(r, f"Created deck {name}", deck=r.data)

    @tool(destructive=True)
    async def deck_save(name: str, main: List[int], extra: List[int] = [], side: List[int] = [],
                        folder: FOLDER = "main") -> Dict[str, Any]:
        """DESTRUCTIVE: replace a deck's cards with exactly these lists (cards not listed are removed)."""
        r = await call("PUT", f"/decks/{seg(name)}", json={"main": main, "extra": extra, "side": side},
                       params={"folder": folder})
        return _changed(r, f"Saved deck {name}", deck=r.data)

    @tool(destructive=True)
    async def deck_import(
        url: Annotated[Optional[str], Field(description="https://ygoprodeck.com/deck/... link")] = None,
        ydk: Annotated[Optional[str], Field(description="YDK file content")] = None,
        name: Optional[str] = None,
        folder: FOLDER = "main",
        overwrite: Annotated[bool, Field(description="Replace an existing deck of the same name (destructive)")] = False,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE with overwrite=true (replaces a deck of the same name): import a deck from a YGOPRODeck
        link or YDK text."""
        if not (url or ydk):
            raise ToolError("Give url or ydk")
        body = {"url": url, "ydk": ydk, "name": name, "folder": folder, "overwrite": overwrite}
        r = await call("POST", "/decks/import", json={k: v for k, v in body.items() if v is not None})
        return _changed(r, f"Imported deck {r.data.get('name')}", deck=r.data)

    @tool(read_only=True)
    async def deck_ownership(name: str, collection: COLLECTION, folder: FOLDER = "main") -> Dict[str, Any]:
        """Which cards of a deck the collection owns and which are missing."""
        return (await call("GET", f"/decks/{seg(name)}/ownership", params={"collection": collection, "folder": folder})).data

    @tool(read_only=True, needs=("GET", "/decks/{filename}/suggestions", "deck suggestions"))
    async def deck_suggestions(name: str, folder: FOLDER = "main") -> Dict[str, Any]:
        """Suggestions stored for a deck, and whether the person applied or dismissed them."""
        return (await call("GET", f"/decks/{seg(name)}/suggestions", params={"folder": folder})).data

    @tool(needs=("POST", "/decks/{filename}/suggestions", "deck suggestions"))
    async def deck_suggest(
        name: str,
        suggestions: Annotated[List[Dict[str, Any]], Field(description=(
            "1 to 10 of {reason, changes: [{card_id, copies, from_section, to_section}]}. Sections: main, extra, side. Only "
            "to_section adds copies, only from_section removes them, both move them. One suggestion is applied as a whole"))],
        asked: Annotated[str, Field(description="What the person asked for, in their words")] = "",
        revision: Annotated[Optional[str], Field(description="revision from deck_get, so nothing is suggested for an older deck")] = None,
        folder: FOLDER = "main",
    ) -> Dict[str, Any]:
        """Suggest changes to a deck. Prefer this to deck_save: the deck stays as it is, and the person sees every
        suggestion with its reason in the app and applies or dismisses it. Plain text, short reasons."""
        body = {"asked": asked, "suggestions": suggestions, "revision": revision}
        r = await call("POST", f"/decks/{seg(name)}/suggestions", json={k: v for k, v in body.items() if v is not None},
                       params={"folder": folder})
        return _changed(r, f"Added suggestions for deck {name}. The deck itself is unchanged", suggestions=r.data)

    @tool(read_only=True, needs=("GET", "/deck-copies", "free copies"))
    async def deck_free_copies(
        collection: COLLECTION,
        query: Annotated[str, Field(description="Part of the card name")] = "",
        archetype: str = "",
        type: Annotated[str, Field(description="Part of the card type, e.g. Trap or Synchro")] = "",
        card_ids: Annotated[List[int], Field(description="Only these cards, also those not owned")] = [],
        for_deck: Annotated[Optional[str], Field(description="A deck you want to change: its own copies count as free")] = None,
        folder: FOLDER = "main",
        only_free: bool = False,
        limit: Annotated[int, Field(ge=1, le=1000)] = 200,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> Dict[str, Any]:
        """Which cards a collection owns, and how many copies no other deck uses (every saved deck counts as built).
        Use it to build with cards the person has."""
        return (await call("GET", "/deck-copies", params={
            "collection": collection, "q": query or None, "archetype": archetype or None, "type": type or None, "card_id": card_ids or None,
            "deck": for_deck, "folder": folder, "only_free": str(only_free).lower(), "limit": limit, "offset": offset})).data

    @tool(read_only=True, needs=("POST", "/decks/summary", "deck check"))
    async def deck_check(
        name: Annotated[Optional[str], Field(description="A saved deck; or give the cards instead")] = None,
        main: List[int] = [],
        extra: List[int] = [],
        side: List[int] = [],
        folder: FOLDER = "main",
        banlist: Annotated[Optional[str], Field(description="A list, or a family such as TCG for its newest one. Default: the deck's own")] = None,
        collection: Annotated[Optional[str], Field(description="Also count owned and missing copies in this collection")] = None,
    ) -> Dict[str, Any]:
        """Check a deck, or cards that are not saved: sizes, parts, copies, ban list, opening hand, archetypes, and what is
        missing. Lists every card with its name. Saves nothing; use it before deck_suggest and deck_propose."""
        cards = {"main": main, "extra": extra, "side": side}
        if (name is None) == (not any(cards.values())):
            raise ToolError("Give either name or cards")
        more = {k: v for k, v in {"banlist": banlist, "collection": collection}.items() if v is not None}
        if name is not None:
            return (await call("GET", f"/decks/{seg(name)}/summary", params={"folder": folder, **more})).data
        return (await call("POST", "/decks/summary", json={**cards, **more})).data

    @tool(read_only=True, needs=("GET", "/deck-proposals", "proposed decks"))
    async def deck_proposals() -> Dict[str, Any]:
        """New decks that were proposed, and whether the person made a deck of them or dismissed them."""
        return (await call("GET", "/deck-proposals")).data

    @tool(needs=("POST", "/deck-proposals", "proposed decks"))
    async def deck_propose(
        name: str,
        reason: Annotated[str, Field(description="How the deck works, for the person. Plain text, at most 400 characters")],
        main: Annotated[List[int], Field(description="One card id per copy")],
        extra: List[int] = [],
        side: List[int] = [],
        asked: Annotated[str, Field(description="What the person asked for, in their words")] = "",
    ) -> Dict[str, Any]:
        """Propose a whole new deck. Prefer this to deck_create: it is a draft that the person sees in the app and makes a
        deck of, or dismisses."""
        r = await call("POST", "/deck-proposals", json={"name": name, "reason": reason, "asked": asked, "main": main, "extra": extra, "side": side})
        return _changed(r, f"Proposed the deck {name}. It is a draft until the person takes it", proposals=[
            {k: one[k] for k in ("id", "name", "state")} for one in r.data["proposals"]])

    # ------------------------------------------------------------------ history

    @tool(read_only=True)
    async def history_query(
        entity_type: Annotated[Optional[str], Field(description="e.g. collection, deck, catalog, catalog_overlay, price")] = None,
        entity_id: Optional[str] = None,
        actor: Annotated[Optional[str], Field(description="Key or user name")] = None,
        source: Annotated[Optional[str], Field(description="ui, api, mcp, import, scan, system")] = None,
        action: Optional[str] = None,
        since: Annotated[Optional[str], Field(description="ISO date or date-time")] = None,
        until: Optional[str] = None,
        q: Annotated[Optional[str], Field(description="Text search over the whole entry")] = None,
        correlation_id: Annotated[Optional[str], Field(description="Entries of one call (returned by changing tools)")] = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> Dict[str, Any]:
        """Search the audit history (newest first): who changed what, when, from where."""
        params = {"entity_type": entity_type, "entity_id": entity_id, "actor": actor, "source": source,
                  "action": action, "since": since, "until": until, "q": q, "correlation_id": correlation_id,
                  "limit": limit, "offset": offset}
        return (await call("GET", "/history", params=params)).data

    @tool(read_only=True)
    async def history_get_entry(entry_id: str, full: Annotated[bool, Field(description="Include the full stored diff")] = False) -> Dict[str, Any]:
        """One history entry; with full=True also its complete before/after diff."""
        return (await call("GET", f"/history/{seg(entry_id)}/full" if full else f"/history/{seg(entry_id)}")).data

    @tool(read_only=True)
    async def history_status() -> Dict[str, Any]:
        """Health of the history log (pending writes, storage used)."""
        return (await call("GET", "/history/status")).data

    # ------------------------------------------------------------------ settings and keys (admin)

    @tool(read_only=True)
    async def settings_get() -> Dict[str, Any]:
        """App and scanner settings (admin key). Secrets are never returned."""
        return (await call("GET", "/settings")).data

    @tool(destructive=True)
    async def settings_update(
        area: Literal["app", "scanner"],
        changes: Annotated[Dict[str, Any], Field(description="Settings to change (see settings_get for names)")],
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (overwrites settings): change app or scanner settings (admin key). Ask the user first."""
        r = await call("PATCH", f"/settings/{seg(area)}", json=changes)
        return _changed(r, f"Updated {area} settings: {', '.join(sorted(changes))}")

    @tool(read_only=True)
    async def keys_list() -> Dict[str, Any]:
        """API keys (admin key): name, scope, prefix, created, last used, expiry. Key values are never shown."""
        return (await call("GET", "/keys")).data

    # ------------------------------------------------------------------ prices (feature-detected, #603)

    PRICES = "prices"

    @tool(needs=("POST", "/prices/points", PRICES))
    async def prices_record(
        points: Annotated[List[Dict[str, Any]], Field(description=(
            "Price points: {subject: {kind: variant|card|set|product, card_id, variant_id, set_code, ...}, "
            "source (e.g. cardmarket-priceguide or agent:<name>), currency, price, observed_at (YYYY-MM-DD), "
            "price_type (trend, low, ...), source_url}. See info_describe_route('POST', '/prices/points')."))],
    ) -> Dict[str, Any]:
        """Record observed prices. Always give the real source and source_url of each price."""
        for point in points:  # the API takes card ids as strings; agents often pass the integer
            subject = point.get("subject")
            if isinstance(subject, dict) and isinstance(subject.get("card_id"), int):
                subject["card_id"] = str(subject["card_id"])
        if len(points) == 1:
            r = await call("POST", "/prices/points", json=points[0])
        else:
            await api.require("POST", "/prices/points/batch", PRICES)
            r = await call("POST", "/prices/points/batch", json={"points": points})
        return _changed(r, f"Recorded prices: {r.data.get('accepted')} accepted", result=r.data)

    @tool(read_only=True, needs=("GET", "/prices/history", PRICES))
    async def prices_query(
        latest: Annotated[bool, Field(description="Only the newest point of each series")] = True,
        card_id: Annotated[Optional[Union[int, str]], Field(description="Card (passcode) id")] = None,
        variant_id: Optional[str] = None,
        set_code: Optional[str] = None,
        source: Optional[str] = None,
        currency: Optional[str] = None,
        since: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Price history (or latest prices) of a card, printing or set."""
        params = {"card_id": None if card_id is None else str(card_id), "variant_id": variant_id,
                  "set_code": set_code, "source": source, "currency": currency}
        if latest:
            await api.require("GET", "/prices/latest", PRICES)
            return (await call("GET", "/prices/latest", params=params)).data
        return (await call("GET", "/prices/history", params={**params, "since": since})).data

    @tool(read_only=True, needs=("GET", "/prices/value", PRICES))
    async def prices_value(
        item: Annotated[str, Field(description="card:<card id>/<variant id> or sealed:cm-<Cardmarket product number>")],
        day: Annotated[Optional[str], Field(description="YYYY-MM-DD; default today")] = None,
        products: Annotated[bool, Field(description="Also the market products behind the value")] = False,
    ) -> Dict[str, Any]:
        """What one printing or sealed product is worth, in EUR, with range and certainty. amount null means unknown,
        not 0. link_confirmed false: it is not proven which version of the card the prices belong to; the amount is
        then the cheapest version. products=true lists the possible ones with their values."""
        data = (await call("GET", "/prices/value", params={"item": item, "day": day})).data
        if products:
            await api.require("GET", "/prices/links", PRICES)
            data = {**data, "products": (await call("GET", "/prices/links", params={"item": item})).data}
        return data

    # ------------------------------------------------------------------ purchases (feature-detected, #603)

    PURCHASES = "purchases"

    @tool(needs=("POST", "/purchases", PURCHASES))
    async def purchases_record(
        order: Annotated[Dict[str, Any], Field(description=(
            "The purchase (seller, date, items, totals, ...); see info_describe_route('POST', '/purchases')"))],
        request_id: NEW_ID,
    ) -> Dict[str, Any]:
        """Record a purchase (e.g. a Cardmarket order)."""
        r = await call("POST", "/purchases", json=order, request_id=request_id)
        return _changed(r, "Recorded a purchase", purchase=r.data, replayed=(r.data or {}).get("replayed") or None)

    @tool(read_only=True, needs=("GET", "/purchases", PURCHASES))
    async def purchases_list(params: Annotated[Optional[Dict[str, Any]], Field(description="Filters; see info_describe_route('GET', '/purchases')")] = None) -> Dict[str, Any]:
        """List recorded purchases (orders with seller, date, items and totals)."""
        return (await call("GET", "/purchases", params=params or {})).data

    # ------------------------------------------------------------------ ledger, sealed products, openings, undo (#671)

    LEDGER = "purchases, sales and profit"

    def _saved(r: Result, what: str, /, **details: Any) -> Dict[str, Any]:
        """Like ``_changed``, with how to undo it and everything the server wants the user to know."""
        data = r.data or {}
        operation = data.get("operation_id")
        return _changed(r, what, **details, warnings=data.get("warnings") or None, replayed=data.get("replayed") or None,
                        operation_id=operation, undo=operation and f"undo_apply(operation_id='{operation}') takes all of it back")

    @tool(read_only=True, needs=("GET", "/ledger/transactions", LEDGER))
    async def ledger_list(
        type: Optional[Literal["buy", "sell", "open", "expense", "adjust"]] = None,
        query: Annotated[Optional[str], Field(description="Part of a name, seller, order number or note")] = None,
        since: Annotated[Optional[str], Field(description="YYYY-MM-DD")] = None,
        until: Annotated[Optional[str], Field(description="YYYY-MM-DD")] = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> Dict[str, Any]:
        """Purchases, sales, openings, expenses and adjustments with their lines, newest first."""
        return (await call("GET", "/ledger/transactions", params={"type": type, "q": query, "since": since, "until": until,
                                                                  "limit": limit, "offset": offset})).data

    @tool(needs=("POST", "/ledger/transactions", LEDGER))
    async def ledger_record(
        transaction: Annotated[Dict[str, Any], Field(description=(
            "{type: buy|sell|expense|adjust, date, currency, platform, reference (order number), counterparty, lines: [{item: {kind: "
            "card, key: '<card_id>/<variant_id>', label}, {kind: sealed, key: <product id>, label} or {kind: accessory, key: <name>}, quantity, amount (whole line, as "
            "text like '3.50')}], extras: [{kind: shipping|fee|discount, amount}]}. A sale takes its cards out of the collection with "
            "apply_to: {collection, entries}. See info_describe_route('POST', '/ledger/transactions')"))],
        request_id: NEW_ID,
    ) -> Dict[str, Any]:
        """Record a purchase, sale, expense or adjustment. Leave out an amount that is not known; never guess one.
        A purchase does not add cards to the collection. Read the warnings to the user."""
        r = await call("POST", "/ledger/transactions", json=transaction, request_id=request_id)
        return _saved(r, f"Recorded: {transaction.get('type')}", transaction=r.data["transaction"])

    @tool(destructive=True, needs=("PUT", "/ledger/transactions/{transaction_id}", LEDGER))
    async def ledger_correct(
        transaction_id: str,
        transaction: Annotated[Dict[str, Any], Field(description="The whole transaction as it should be. Keep the `id` of each line that stays")],
        revision: Annotated[int, Field(description="`revision` of the transaction you read; refused if it changed since")],
        request_id: NEW_ID,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (replaces the entry; lines left out are gone): correct a purchase, sale, expense or adjustment.
        Read it with ledger_list first."""
        r = await call("PUT", f"/ledger/transactions/{seg(transaction_id)}", json=transaction, params={"revision": revision},
                       request_id=request_id)
        return _saved(r, f"Corrected {transaction_id}", transaction=r.data["transaction"])

    @tool(destructive=True, needs=("DELETE", "/ledger/transactions/{transaction_id}", LEDGER))
    async def ledger_remove(transaction_id: str, request_id: REQUEST_ID = None) -> Dict[str, Any]:
        """DESTRUCTIVE: remove a transaction. The collection stays as it is; to take back both, use undo_apply. Refused while sales
        or openings use its copies. Ask the user first."""
        r = await call("DELETE", f"/ledger/transactions/{seg(transaction_id)}", request_id=request_id)
        return _saved(r, f"Removed {transaction_id}")

    @tool(needs=("POST", "/ledger/transactions/{transaction_id}/receive", LEDGER))
    async def ledger_receive(
        transaction_id: str,
        lines: Annotated[Optional[Dict[str, int]], Field(description="{line id: copies that arrived}; default: everything")] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Confirm that ordered copies arrived."""
        r = await call("POST", f"/ledger/transactions/{seg(transaction_id)}/receive", json={"lines": lines}, request_id=request_id)
        return _saved(r, f"Copies of {transaction_id} arrived", transaction=r.data["transaction"])

    @tool(read_only=True, needs=("GET", "/ledger/results", LEDGER))
    async def ledger_results(
        group_by: Literal["total", "area", "item", "product", "opening", "set", "month"] = "total",
        since: Annotated[Optional[str], Field(description="YYYY-MM-DD")] = None,
        until: Annotated[Optional[str], Field(description="YYYY-MM-DD")] = None,
        query: str = "",
        collections: Annotated[Optional[List[str]], Field(description="Collection files to count; default: all")] = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> Dict[str, Any]:
        """Profit and loss: spent, earned, held and the result. Values are estimates; say so, and pass on the `notes` and
        what is unknown. `overlaps`: two files hold the same stacks, so values may be doubled; tell the user."""
        return (await call("GET", "/ledger/results", params={"group_by": group_by, "from": since, "to": until, "q": query, "limit": limit,
                                                             "collection": collections})).data

    SEALED = "sealed products"

    @tool(read_only=True, needs=("GET", "/sealed/products", SEALED))
    async def sealed_list(prices: Annotated[bool, Field(description="With current prices (slower)")] = False) -> Dict[str, Any]:
        """Sealed products with contents, copies in stock, cost and what is still `missing` to open them."""
        return (await call("GET", "/sealed/products", params={"prices": prices})).data

    @tool(needs=("POST", "/sealed/products", SEALED))
    async def sealed_create(
        product: Annotated[Dict[str, Any], Field(description=(
            "{name, type: booster_box|booster_pack|case|structure_deck|starter_deck|tin|special_edition|bundle|other, set_codes, "
            "packs_per_box, cards_per_pack, ...}. Leave out what is not known. See info_describe_route('POST', '/sealed/products')"))],
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Add a sealed product to the list of products. Copies come with ledger_record or sealed_add_stock."""
        r = await call("POST", "/sealed/products", json=product, request_id=request_id)
        return _saved(r, f"Added product {product.get('name')}", product=r.data["product"])

    @tool(needs=("POST", "/sealed/products/{product_id}/stock", SEALED))
    async def sealed_add_stock(
        product_id: str,
        quantity: Annotated[int, Field(ge=1)],
        date: Annotated[str, Field(description="When it was bought or counted, YYYY-MM-DD")],
        request_id: NEW_ID,
        total: Annotated[Optional[str], Field(description="Paid for all copies together, like '89.90'; leave out if unknown")] = None,
        currency: str = "EUR",
        language: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Add sealed copies the user has. An order with shipping or several items goes to ledger_record."""
        body = {"quantity": quantity, "date": date, "total": total, "currency": currency, "language": language}
        r = await call("POST", f"/sealed/products/{seg(product_id)}/stock", json=body, request_id=request_id)
        return _saved(r, f"Added {quantity} sealed copies", stock=r.data["product"]["stock"])

    OPENINGS = "opened products"

    @tool(read_only=True, needs=("GET", "/openings", OPENINGS))
    async def opening_list(status: Literal["running", "finished", "all"] = "running") -> Dict[str, Any]:
        """Opened boxes, decks and packs with progress, cost and result."""
        return (await call("GET", "/openings", params={"status": status})).data

    @tool(read_only=True, needs=("GET", "/openings/{opening_id}", OPENINGS))
    async def opening_get(opening_id: str) -> Dict[str, Any]:
        """One opened product with every card, its pack, cost and value, and cards still to be decided."""
        return (await call("GET", f"/openings/{seg(opening_id)}")).data

    @tool(needs=("POST", "/openings", OPENINGS))
    async def opening_start(
        product_id: str,
        request_id: NEW_ID,
        date: Annotated[Optional[str], Field(description="Opening day, YYYY-MM-DD; default: today")] = None,
        values: Annotated[Optional[Dict[str, Any]], Field(description=(
            "Contents the server asks for (missing_values): packs, cards_per_pack, fixed_count, set_codes, language; or lot_id. "
            "Ask the user, do not guess"))] = None,
    ) -> Dict[str, Any]:
        """Open one sealed copy: it leaves the sealed stock and its cards can be recorded."""
        r = await call("POST", "/openings", json={**(values or {}), "product_id": product_id, "date": date}, request_id=request_id)
        return _saved(r, f"Opened {r.data['opening']['name']}", opening=r.data["opening"])

    @tool(idempotent=True, needs=("POST", "/openings/cards/scan", OPENINGS))
    async def opening_add_card(
        card: Annotated[Dict[str, Any], Field(description="{card_id, variant_id, name, set_code, rarity, language, condition, first_edition} of the one card")],
        source_ref: Annotated[str, Field(description="Unique id for this physical card; the same one is never recorded twice")],
        collection: COLLECTION,
        opening_id: Annotated[Optional[str], Field(description="The product it came from; without it, only a clear fit is saved")] = None,
        pack: Annotated[Optional[int], Field(ge=0, description="Pack number; 0: fixed contents. Default: the pack in progress")] = None,
        storage: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record one card pulled from an opened product: into the collection and its pack at once. `saved: false` means that
        nothing was saved; ask the user what `result` asks."""
        body = {"card": card, "source_ref": source_ref, "collection": collection, "opening_id": opening_id, "pack": pack, "storage": storage}
        r = await call("POST", "/openings/cards/scan", json={k: v for k, v in body.items() if v is not None})
        if not r.data["saved"]:
            return {"ok": False, "saved": False, "result": r.data["result"], "warnings": r.data["warnings"]}
        return _saved(r, "Recorded the card", result=r.data["result"])

    @tool(needs=("PATCH", "/openings/cards/{pull_id}", OPENINGS))
    async def opening_correct_card(
        pull_id: str,
        changes: Annotated[Dict[str, Any], Field(description="card (the right printing), or value (EUR on opening day), or market_value: true")],
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Correct the printing or value of a recorded card. A copy the scan put into the collection is corrected with it."""
        r = await call("PATCH", f"/openings/cards/{seg(pull_id)}", json=changes, request_id=request_id)
        return _saved(r, f"Corrected card {pull_id}")

    @tool(needs=("POST", "/openings/cards/move", OPENINGS))
    async def opening_move_cards(
        cards: Annotated[List[str], Field(description="Pull ids or source_refs")],
        opening_id: str,
        pack: Optional[int] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Correct which opened product or pack cards came from. The collection stays as it is."""
        r = await call("POST", "/openings/cards/move", json={"cards": cards, "opening_id": opening_id, "pack": pack}, request_id=request_id)
        return _saved(r, f"Moved {len(cards)} cards")

    @tool(destructive=True, needs=("POST", "/openings/cards/take-out", OPENINGS))
    async def opening_take_out_card(
        card: Annotated[str, Field(description="Pull id or source_ref")], request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE: a card recorded by mistake, for example twice, leaves its pack and the collection. Ask the user first."""
        return _saved(await call("POST", "/openings/cards/take-out", json={"card": card}, request_id=request_id), f"Took out card {card}")

    @tool(needs=("POST", "/openings/{opening_id}/finish", OPENINGS))
    async def opening_finish(
        opening_id: str,
        request_id: NEW_ID,
        options: Annotated[Optional[Dict[str, Any]], Field(description=(
            "The user's answers if the server says that something is not recorded: packs_left (keep_sealed, not_scanned, sold, given_away), "
            "accept_missing_cards, ... See info_describe_route('POST', '/openings/{opening_id}/finish')"))] = None,
    ) -> Dict[str, Any]:
        """Finish an opened product. Ask the user first if cards are missing or undecided."""
        r = await call("POST", f"/openings/{seg(opening_id)}/finish", json=options or {}, request_id=request_id)
        return _saved(r, f"Finished {r.data['opening']['name']}", opening=r.data["opening"])

    @tool(destructive=True, needs=("DELETE", "/openings/{opening_id}", OPENINGS))
    async def opening_cancel(opening_id: str, request_id: REQUEST_ID = None) -> Dict[str, Any]:
        """DESTRUCTIVE: it was not opened after all. The copy is sealed again; its cards lose the link to it but stay in the
        collection. Ask the user first."""
        return _saved(await call("DELETE", f"/openings/{seg(opening_id)}", request_id=request_id), f"Cancelled opening {opening_id}")

    UNDO = "undo"

    @tool(read_only=True, needs=("GET", "/undo", UNDO))
    async def undo_list(
        scope: Annotated[str, Field(description="'ledger' or 'collection:<file>', e.g. collection:main.json")] = "ledger",
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
    ) -> Dict[str, Any]:
        """What can be undone, newest first, and what has to be undone before it."""
        return (await call("GET", "/undo", params={"scope": scope, "limit": limit})).data

    @tool(destructive=True, needs=("POST", "/undo", UNDO))
    async def undo_apply(
        operation_id: Annotated[str, Field(description="From the answer of the change, or from undo_list")], request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE: take back one change completely (collection, purchases and import together), or nothing if later changes
        build on it. Changes of the user: ask first."""
        r = await call("POST", "/undo", json={"operation_id": operation_id}, request_id=request_id)
        return _changed(r, f"Undone: {r.data['summary']}", warnings=r.data["warnings"] or None, replayed=r.data["replayed"] or None)

    # ------------------------------------------------------------------ scan (feature-detected, #575)

    SCAN = "photo scan"

    @tool(read_only=True, needs=("POST", "/scan", SCAN))
    async def scan_photo(
        image_base64: Annotated[str, Field(description="The photo (JPEG/PNG), base64-encoded")],
        rotation: Literal[0, 90, 180, 270] = 0,
        max_candidates: Annotated[int, Field(ge=1, le=20)] = 5,
    ) -> Dict[str, Any]:
        """Identify the card on a photo. Returns ranked candidates and a scan_id; nothing is added. Confirm the
        printing with the user when unsure, then call scan_commit."""
        try:
            base64.b64decode(image_base64, validate=True)
        except (binascii.Error, ValueError):
            raise ToolError("image_base64 is not valid base64") from None
        return (await call("POST", "/scan", json={"image_base64": image_base64},
                           params={"rotation": rotation, "max_candidates": max_candidates})).data

    @tool(needs=("POST", "/scan/{scan_id}/commit", SCAN))
    async def scan_commit(
        scan_id: str,
        choice: Annotated[Dict[str, Any], Field(description=(
            "rank of the chosen candidate, collection, quantity, condition, language, ...; "
            "see info_describe_route('POST', '/scan/{scan_id}/commit')"))],
    ) -> Dict[str, Any]:
        """Add the chosen candidate of a scan to a collection."""
        r = await call("POST", f"/scan/{seg(scan_id)}/commit", json=choice)
        collection = r.data.get("collection") if isinstance(r.data, dict) else None
        return _changed(r, "Added the scanned card", collection=_collection_summary(collection) if collection else None)

    # ------------------------------------------------------------------ images (feature-detected, #621)

    IMAGES = "card image sync"

    def _sync_summary(report: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not report:
            return None
        keys = ("dry_run", "high_res", "catalog", "images", "printings", "download", "requests", "seconds",
                "art_check", "attribution", "notes")
        out = {k: report[k] for k in keys if k in report}
        for key in ("missing", "ambiguous", "pending", "local_only", "failed", "printings_missing",
                    "printings_art_mismatch", "printings_ambiguous", "printings_unmatched", "would_replace", "replaced"):
            items = report.get(key) or []
            out[key] = items[:DETAIL_LIMIT]
            if len(items) > DETAIL_LIMIT:
                out[f"{key}_truncated"] = True
        return out

    @tool(needs=("POST", "/images/sync", IMAGES))
    async def images_sync(
        dry_run: Annotated[bool, Field(description="Only report sources, missing and local-only images (default)")] = True,
        high_res: Annotated[bool, Field(description="Also fetch the large _high.jpg files")] = False,
        max_downloads: Annotated[Optional[int], Field(description="Stop after this many files", ge=1)] = None,
        max_lookups: Annotated[Optional[int], Field(
            description="Network lookups for this run (Konami pages are slow); the rest stay pending", ge=1)] = None,
        wait: Annotated[bool, Field(description="Wait for the report (a dry run takes seconds to a minute)")] = True,
    ) -> Dict[str, Any]:
        """Card image sync (admin key). By default a dry run: per image source (YGOPRODeck, YGOResources, Yugipedia) how many
        images and printings resolve, which are missing (with the reason), ambiguous or local-only. With
        dry_run=false it downloads missing files politely (ask the user first); it never deletes or overwrites
        valid local files."""
        body = {"dry_run": dry_run, "high_res": high_res, "max_downloads": max_downloads, "max_lookups": max_lookups,
                "wait": wait}
        data = (await call("POST", "/images/sync", json=body)).data or {}
        return {"running": data.get("running"), "status": data.get("status"), "report": _sync_summary(data.get("report"))}

    @tool(read_only=True, needs=("GET", "/images/sync", IMAGES))
    async def images_sync_status() -> Dict[str, Any]:
        """Whether an image sync is running, and the last sync report (admin key)."""
        data = (await call("GET", "/images/sync")).data or {}
        return {"running": data.get("running"), "status": data.get("status"), "report": _sync_summary(data.get("report"))}

    @tool(idempotent=True, needs=("GET", "/images/{filename}", IMAGES))  # writes into the output folder
    async def images_get(
        filename: Annotated[str, Field(description="Image file name, e.g. 89631139.jpg or 89631139_high.jpg",
                                       pattern=r"^[0-9]{1,12}(_high)?[.](jpg|png)$")],
    ) -> Dict[str, Any]:
        """Copy one card image file from OpenYuGi's data/images (read key), e.g. a local-only upload listed by
        images_sync. With an MCP output folder (OPENYUGI_MCP_OUTPUT_DIR) it is saved there (never replacing a
        file); otherwise the result says how to download it."""
        url = f"{api.base_url}/api/v1/images/{filename}"
        if not output_dir:
            return {"saved": False, "download": {"method": "GET", "url": url,
                                                 "header": "Authorization: Bearer <API key>"},
                    "curl": f'curl -fO -H "Authorization: Bearer $OPENYUGI_API_KEY" "{url}"',
                    "note": f"Set {OUTPUT_DIR_ENV} for the MCP server to let images_get save the file itself."}
        folder = os.path.realpath(os.path.expanduser(output_dir))
        if not os.path.isdir(folder):
            raise ToolError(f"{OUTPUT_DIR_ENV} is not an existing folder")
        target = os.path.join(folder, filename)
        if os.path.exists(target):
            raise ToolError(f"{filename} already exists in the output folder; nothing was replaced")
        fd, temp = tempfile.mkstemp(prefix=".openyugi-image-", suffix=".part", dir=folder)
        try:
            with os.fdopen(fd, "wb") as handle:
                info = await api.download(f"/images/{seg(filename)}", handle)
            os.replace(temp, target)
        except BaseException:
            if os.path.exists(temp):
                os.remove(temp)
            raise
        return {"saved": True, "saved_to": target, "bytes": info["bytes"], "sha256": info["sha256"]}

    # ------------------------------------------------------------------ backup (feature-detected, #602)

    @tool(destructive=True, needs=("GET", "/backup/export", "backup"))
    async def backup_export(
        images: Annotated[bool, Field(description="Include the card image cache (large)")] = True,
        filename: Annotated[Optional[str], Field(description=(
            "File name inside the MCP output folder; default: the server's name for the backup"))] = None,
        overwrite: Annotated[bool, Field(description="Replace an existing file of that name (destructive)")] = False,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE with overwrite=true: back up the whole OpenYuGi instance (admin key). Without an MCP output
        folder (OPENYUGI_MCP_OUTPUT_DIR) nothing is downloaded: the result says how to download the backup with
        the API key. With it, the backup is saved in that folder only."""
        params = {"images": str(images).lower()}
        url = f"{api.base_url}/api/v1/backup/export?images={params['images']}"
        if not output_dir:
            return {"saved": False, "format": "application/zip",
                    "download": {"method": "GET", "url": url, "header": "Authorization: Bearer <admin API key>"},
                    "curl": f'curl -fOJ -H "Authorization: Bearer $OPENYUGI_API_KEY" "{url}"',
                    "note": f"Set {OUTPUT_DIR_ENV} for the MCP server to let backup_export save the file itself."}
        folder = os.path.realpath(os.path.expanduser(output_dir))
        if not os.path.isdir(folder):
            raise ToolError(f"{OUTPUT_DIR_ENV} is not an existing folder")
        if filename is not None and (os.path.basename(filename) != filename or filename in ("", ".", "..")):
            raise ToolError("filename must be a plain file name, without folders")
        fd, temp = tempfile.mkstemp(prefix=".openyugi-backup-", suffix=".part", dir=folder)
        try:
            with os.fdopen(fd, "wb") as handle:
                info = await api.download("/backup/export", handle, params=params)
            name = filename or os.path.basename(info.get("suggested_name") or "") or "openyugi-backup.zip"
            target = os.path.realpath(os.path.join(folder, name))
            if os.path.dirname(target) != folder:
                raise ToolError("The backup file must stay inside the MCP output folder")
            if os.path.exists(target) and not overwrite:
                raise ToolError(f"{name} already exists in the output folder; pass overwrite=true to replace it")
            os.replace(temp, target)
        except BaseException:
            if os.path.exists(temp):
                os.remove(temp)
            raise
        return {"saved": True, "saved_to": target, "bytes": info["bytes"], "sha256": info["sha256"]}

    return server
