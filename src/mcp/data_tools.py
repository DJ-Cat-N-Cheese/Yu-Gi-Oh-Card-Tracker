"""More tools of the MCP server: imports, the finer work on purchases, sealed products and openings, decks, storages,
catalog questions and updates. Same rules as in ``server.py``, which registers them.

One tool stands for a group of related routes where the ``action`` is all that differs. Long lists come in pages.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Any, Awaitable, Callable, Dict, List, Literal, Optional

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from src.mcp.client import ApiError, OpenYuGiApi, Result, seg
from src.mcp.common import COLLECTION, FOLDER, LANGUAGE, NEW_ID, REQUEST_ID, changed, given, named, page

LIMIT = Annotated[int, Field(ge=1, le=200)]
OFFSET = Annotated[int, Field(ge=0)]
DAY = Annotated[Optional[str], Field(description="YYYY-MM-DD")]
PRODUCT = Annotated[str, Field(description="Product id, see sealed_list")]
IMPORT_ID = Annotated[str, Field(description="From import_start or import_get")]
REVISION = Annotated[int, Field(ge=1, description="`revision` of the draft you looked at; refused if it changed since")]
NO_DECK = "deck_delete, with an admin key"
Call = Callable[..., Awaitable[Result]]


def _filled(row: Dict[str, Any], *keep: str) -> Dict[str, Any]:
    """Without what is empty. ``keep``: fields where nothing means "unknown", so it has to be seen."""
    return {k: v for k, v in row.items() if k in keep or v not in (None, "", [], {}, False)}


def _draft(data: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "revision", "base", "state", "source", "rows", "options", "order", "counts", "kinds", "saves", "money", "preview", "present",
            "new_storages", "warnings", "ignored_lines", "block_reason", "operation_id")
    out = _filled({k: data.get(k) for k in keys})
    out["ignored_lines"], out["ignored_lines_total"] = (data.get("ignored_lines") or [])[:10], len(data.get("ignored_lines") or [])
    if data.get("state") == "needs_columns":
        out["csv"] = data.get("csv")  # only until its columns are chosen
    return out


def _row(row: Dict[str, Any]) -> Dict[str, Any]:
    out = _filled({k: v for k, v in row.items() if k not in ("item", "product", "product_alternatives", "alternatives", "not_received", "currency",
                                                             "proposed_product")}, "unit_amount")
    if row.get("product"):
        out["product"] = {k: row["product"].get(k) for k in ("id", "name")}
    if row.get("status") in ("needs_decision", "unread"):  # what there is to choose from
        out["alternatives"] = (row.get("alternatives") or [])[:5]
        out["products"] = [{k: p.get(k) for k in ("id", "name", "type")} for p in (row.get("product_alternatives") or [])[:5]]
        out["proposed_product"] = row.get("proposed_product")
    missing = _filled(row.get("not_received") or {})
    return _filled({**out, "not_received": missing}, "unit_amount")


def _find_folder(nodes: Any, path: Any) -> Optional[Dict[str, Any]]:
    todo = list(nodes) if isinstance(nodes, list) else [nodes]
    while todo:
        node = todo.pop()
        if node.get("path") == path:
            return node
        todo.extend(node.get("children") or ())
    return None


def add_import_tools(tool: Callable[..., Any], call: Call) -> None:
    IMPORTS = "imports"

    @tool(foreign=True, needs=("POST", "/imports", IMPORTS))
    async def import_start(
        text: Annotated[Optional[str], Field(description="Pasted order, card list, CSV or JSON")] = None,
        content_base64: Annotated[Optional[str], Field(description="Instead of text: a file (PDF, CSV, JSON, text), base64")] = None,
        filename: Annotated[str, Field(description="Needed with a file; its ending says what it is")] = "",
        options: Annotated[Optional[Dict[str, Any]], Field(description=(
            "collection (file), mode, default_storage, missing_storages: create|map|unassigned|stop, record_purchase, arrived (false: "
            "still on its way), overwrite_prices, again (only if the user says that they really got a saved order "
            "twice; while it is recorded as a purchase, record_purchase: false is needed too)"))] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Read an order, list or backup into a draft. Nothing is added yet. Next: import_rows for lines that need a
        decision, import_correct, then show the user `saves`, `money` and `warnings` and call import_save."""
        body = given(text=text, content_base64=content_base64, filename=filename or None, options=options)
        r = await call("POST", "/imports", json=body, request_id=request_id)
        return changed(r, "Read into a draft; nothing is saved yet", draft=_draft(r.data), undo=None)

    @tool(foreign=True, needs=("POST", "/imports/orders", "orders of any shop"))
    async def import_order(
        order: Annotated[Dict[str, Any], Field(description=(
            "{site, seller (on a market place; never an address), reference (order number), moments: {ordered, paid, sent, arrived: 'YYYY-MM-DD' or "
            "'YYYY-MM-DDTHH:MM', tracking}, currency: 'EUR', shipping ('0' if free), fees, total, lines: [{kind: card|sealed|accessory, name, "
            "quantity, code: 'TDE-EN001' or only the set, rarity, language, condition, first_edition, price: of one copy as text like '3.50', comment}]}"))],
        options: Annotated[Optional[Dict[str, Any]], Field(description="As for import_start; arrived: false while it is on its way")] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """The confirmation of any other shop, read by you, into a draft. Not for Cardmarket: give its PDF or text to import_start.
        Leave out what the confirmation does not name; never guess. Nothing is saved yet: show the user the draft and what is open, and call
        import_save only when the user says so. The same order can be sent again: it stays one."""
        r = await call("POST", "/imports/orders", json=given(order=order, options=options), request_id=request_id)
        return changed(r, "Read into a draft; nothing is saved yet", draft=_draft(r.data), undo=None)

    @tool(needs=("POST", "/imports/{import_id}/dates", "dates of orders"))
    async def import_add_dates(
        import_id: IMPORT_ID,
        revision: REVISION,
        base: Annotated[str, Field(description="`base` of the draft the user saw")],
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """The order is recorded already, and this document knows more (`order.new_dates`): its number, when it was paid, sent, arrived, or the tracking code.
        Adds only that, no cards and no costs."""
        r = await call("POST", f"/imports/{seg(import_id)}/dates", json={"revision": revision, "base": base}, request_id=request_id)
        return changed(r, "Added dates to an order that was there", dates=r.data["dates"], entry_id=r.data["entry_id"])

    @tool(destructive=True, foreign=True, needs=("POST", "/money/orders/change", "changing an order"))
    async def purchases_change(
        order: Annotated[Dict[str, Any], Field(description="{number} (on Cardmarket the purchase number), or {seller, date: 'YYYY-MM-DD'}, or {id}")],
        changes: Annotated[List[Dict[str, Any]], Field(min_length=1, description=(
            "[{do, line, quantity, to, price, refund, amount, date, note}]. do: remove (not sent; refund: what came back for it) | change (to: only what is "
            "different, such as {language: 'DE'}, {condition: 'EX'}, {first_edition: false}; price) | replace (to: what came instead; the price stays unless "
            "given) | add (to; price of one copy, '0' if free) | tip | refund | other (amount; of the order, or of `line`). "
            "line: its id, card name or set code. quantity: default all. to: {name, code: 'TDE-EN001', rarity, language, condition, "
            "first_edition}, {kind: sealed|accessory, name} or {item: 'card:<card_id>/<variant_id>'}. date: of the money, default today. note: short, why"))],
        answers: Annotated[Optional[Dict[str, str]], Field(description="To the `questions` before: {question id: choice id}")] = None,
        token: Annotated[Optional[str], Field(description="Of the preview the user agreed to. Without it nothing is saved")] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE with `token` (cards can leave the collection), else a preview: change an order after a message from the seller
        ("I do not have X any more", "Y is German", "Z instead of X"), with its cards and money. First call without token: what
        happens, in words, or `questions`; ask the user, never guess. Then the same order, changes and answers with the `token` save exactly this."""
        body = {"order": order, "changes": changes, **given(answers=answers, token=token)}
        r = await call("POST", "/money/orders/change", json=body, request_id=request_id if token else None)
        if not r.data["saved"]:
            return {"saved": False, **r.data["preview"]}
        entry, saved = r.data["result"]["entry"], r.data["result"]
        lines = [{"id": line["id"], "label": line["label"], "quantity": line["quantity"], "amount": line["amount"], "not_sent": line["never_came"]}
                 for line in entry["line_list"]]
        return changed(replace(r, data=saved), "Changed the order", entry_id=entry["id"], original_total=entry["original_total"], total=entry["total"],
                       refunded=entry["refunded"], lines=lines, **given(warnings=saved["warnings"] or None, replayed=saved["replayed"] or None))

    @tool(read_only=True, foreign=True, needs=("GET", "/money/sellers", "sellers"))
    async def purchases_sellers(limit: LIMIT = 50, offset: OFFSET = 0) -> Dict[str, Any]:
        """Whom the user ordered from, the last order first: orders, copies, spent, usual days until sent and in transit, copies that did not come.
        null: not known. `alike`: ids of names that may be the same seller; the user decides that in OpenYuGi."""
        data = (await call("GET", "/money/sellers")).data
        return {**page(data["sellers"], "sellers", limit, offset), "alike": data["alike"], "orders_without_seller": data["orders_without_seller"]}

    @tool(read_only=True, needs=("GET", "/imports", IMPORTS))
    async def import_get(
        import_id: Annotated[Optional[str], Field(description="Omit to list the drafts, newest first")] = None,
        removals: Annotated[bool, Field(description="Also every stack that saving would make smaller or remove")] = False,
        limit: LIMIT = 50, offset: OFFSET = 0,
    ) -> Dict[str, Any]:
        """A draft: what saving it would do, its sums, warnings and why it cannot be saved yet (`block_reason`)."""
        if import_id is None:
            data = (await call("GET", "/imports")).data
            return {**page(data["imports"], "imports", limit, offset), "unreadable": data["unreadable"]}
        path = f"/imports/{seg(import_id)}"
        out = _draft((await call("GET", path)).data)
        if removals:
            out["removals"] = (await call("GET", f"{path}/removals", params={"limit": limit, "offset": offset})).data
        return out

    @tool(read_only=True, needs=("GET", "/imports/{import_id}/rows", IMPORTS))
    async def import_rows(
        import_id: IMPORT_ID,
        printings_of: Annotated[Optional[int], Field(description="Instead: every printing of the card in this line, to choose from")] = None,
        query: Annotated[Optional[str], Field(description="Words that must all occur")] = None,
        status: Annotated[Optional[List[str]], Field(description="As in `counts`; needs_decision and unread wait for the user")] = None,
        only: Annotated[Optional[Literal["noted", "edited", "left_out"]], Field(description=(
            "noted: something was assumed; left_out: will not be saved"))] = None,
        limit: LIMIT = 30, offset: OFFSET = 0,
    ) -> Dict[str, Any]:
        """The lines of a draft, each with its original text, match, price and what is unclear. Tell the user about `notes`."""
        if printings_of is not None:
            return (await call("GET", f"/imports/{seg(import_id)}/rows/{seg(printings_of)}/printings")).data
        params = {"q": query, "status": status, "limit": limit, "offset": offset, **({only: True} if only else {})}
        data = (await call("GET", f"/imports/{seg(import_id)}/rows", params=params)).data
        return {"revision": data["revision"], "base": data["base"], "total": data["total"], "offset": offset, "rows": [_row(r) for r in data["rows"]]}

    @tool(foreign=True, needs=("PATCH", "/imports/{import_id}", IMPORTS))
    async def import_change(
        import_id: IMPORT_ID,
        revision: REVISION,
        options: Annotated[Optional[Dict[str, Any]], Field(description="As for import_start; also storage_map {name in the file: storage or null}")] = None,
        order: Annotated[Optional[Dict[str, Any]], Field(description="platform, reference, seller, date, currency, fx_rate, shipping, fees, amounts [{kind: tip|refund|other, amount, date, note}] of the whole order")] = None,
        csv: Annotated[Optional[Dict[str, Any]], Field(description=(
            "column_map {our field: column of the file}, preset, separator, discard_corrections"))] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Change where a draft goes (`present`: the cards of the order may be there already; ask, then mode prices_only), the details of the order, or how the columns of a CSV file are read."""
        body = given(options=options, order=order, csv=csv)
        r = await call("PATCH", f"/imports/{seg(import_id)}", json=body, params={"revision": revision}, request_id=request_id)
        return changed(r, f"Changed draft {import_id}", draft=_draft(r.data), undo=None)

    @tool(foreign=True, needs=("POST", "/imports/{import_id}/rows/batch", IMPORTS))
    async def import_correct(
        import_id: IMPORT_ID,
        revision: REVISION,
        change: Annotated[Dict[str, Any], Field(description=(
            "sent: 'changed' or 'replaced' (the line was read rightly, but the seller sent this instead; quantity: of so many copies), note, printing {card_id, variant_id}, product_id or new_product, quantity, condition, language, first_edition, storage, unit_amount "
            "(null: unknown), purchase_date, exclude (leave the line out), not_sent, refunded, refunded_on, there (copies that the collection has already: they only get price and date, the rest is added), reset (take back all corrections)"))],
        rows: Annotated[Optional[List[int]], Field(description="Line ids")] = None,
        add: Annotated[bool, Field(description="`change` is a line of its own that came in addition: also `kind`, `name` of an accessory")] = False,
        filter: Annotated[Optional[Dict[str, Any]], Field(description="Instead of rows: q, status, kind, set, rarity, storage, noted, edited, left_out")] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Correct lines of a draft, all of them or none. Ask the user if a printing is not certain."""
        if [rows is not None, filter is not None, add].count(True) != 1:
            raise ToolError("Give either rows, filter or add")
        if add:
            r = await call("POST", f"/imports/{seg(import_id)}/rows", json=change, params={"revision": revision}, request_id=request_id)
            return changed(r, f"Added a line to draft {import_id}", draft=_draft(r.data["draft"]), row_id=r.data["row"]["id"], undo="import_correct with {'exclude': true}")
        body = {"change": change, **given(rows=rows, filter=filter)}
        r = await call("POST", f"/imports/{seg(import_id)}/rows/batch", json=body, params={"revision": revision}, request_id=request_id)
        return changed(r, f"Corrected lines of draft {import_id}", draft=_draft(r.data), undo="import_correct with {'reset': true}")

    @tool(destructive=True, needs=("POST", "/imports/{import_id}/commit", IMPORTS))
    async def import_save(
        import_id: IMPORT_ID,
        revision: REVISION,
        base: Annotated[str, Field(description="`base` of the draft the user agreed to")],
        request_id: NEW_ID,
        keep_open_lines: Annotated[bool, Field(description="Save what is ready; open lines stay in the draft. Not for orders")] = False,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE if `saves.removed` is not 0 (then it removes cards): save a draft into the collection and as a purchase,
        exactly as import_get shows it, or nothing. Show the user `saves` first."""
        body = {"revision": revision, "base": base, "unresolved": "keep" if keep_open_lines else "stop"}
        r = await call("POST", f"/imports/{seg(import_id)}/commit", json=body, request_id=request_id)
        return changed(r, "Saved the import", saved=r.data["summary"], transaction_id=r.data["transaction_id"], state=r.data["draft"]["state"])

    @tool(destructive=True, needs=("DELETE", "/imports/{import_id}", IMPORTS))
    async def import_discard(import_id: IMPORT_ID) -> Dict[str, Any]:
        """DESTRUCTIVE, no way back: throw a draft and its corrections away. What was saved from it stays."""
        r = await call("DELETE", f"/imports/{seg(import_id)}")
        return changed(r, f"Threw away draft {import_id}", undo="none; read the file again with import_start")


def add_ledger_tools(tool: Callable[..., Any], call: Call, api: OpenYuGiApi) -> None:
    LEDGER, SEALED, OPENINGS = "purchases, sales and profit", "sealed products", "opened products"

    @tool(read_only=True, needs=("GET", "/ledger/items/{ref}", LEDGER))
    async def ledger_get(
        transaction_id: Optional[str] = None,
        item: Annotated[Optional[str], Field(description="card:<card_id>/<variant_id>, card:<card_id> or sealed:<product id>")] = None,
    ) -> Dict[str, Any]:
        """One purchase, sale, opening or expense with its `revision`; or what one item cost and brought in."""
        if (transaction_id is None) == (item is None):
            raise ToolError("Give either transaction_id or item")
        path = f"/ledger/transactions/{seg(transaction_id)}" if transaction_id else f"/ledger/items/{seg(item)}"
        return (await call("GET", path)).data

    @tool(read_only=True, needs=("GET", "/operations/pending", LEDGER))
    async def ledger_check() -> Dict[str, Any]:
        """Whether purchases and sales can be read completely and add up, and operations that wait for the user's decision."""
        state = (await call("GET", "/ledger/status")).data
        out = {"status": {k: v for k, v in state.items() if k != "missing"}, "waiting": (await call("GET", "/operations/pending")).data["operations"]}
        if state["state"] in ("ok", "missing_entries"):
            out["balance"] = (await call("GET", "/ledger/balance")).data
        if state["state"] != "ok":
            out["next"] = "The user can look at the repair in the app, under purchases; there is no tool for it."
        return out

    @tool(destructive=True, needs=("POST", "/operations/{operation_id}/resolve", LEDGER))
    async def ledger_decide(
        operation_id: Annotated[str, Field(description="Of `waiting` in ledger_check")],
        choice: Annotated[Literal["keep", "take_back"], Field(description=(
            "keep: collection and purchase stay as they are now; take_back: the purchase or sale is undone, with every stack nobody changed since"))],
    ) -> Dict[str, Any]:
        """DESTRUCTIVE and final: settle an operation that a crash or another program interrupted. The user has to decide."""
        r = await call("POST", f"/operations/{seg(operation_id)}/resolve", json={"choice": choice})
        return changed(r, f"Decided {operation_id}: {choice}", undo="none; this was the decision")

    @tool(needs=("POST", "/ledger/opening-amount", LEDGER))
    async def ledger_opening_amount(
        amount: Annotated[str, Field(description="EUR for all copies together, like '250.00'")],
        date: Annotated[str, Field(description="From when on these copies count as owned, YYYY-MM-DD")],
        collections: Annotated[Optional[List[str]], Field(description="Collection files; default: all")] = None,
        token: Annotated[Optional[str], Field(description="Of the preview the user agreed to. Without it nothing is saved")] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Share one amount over all copies whose cost is not known, by today's value. First call: a preview with a `token`."""
        body = {"amount": amount, "date": date, "preview": token is None, **given(collections=collections, token=token)}
        r = await call("POST", "/ledger/opening-amount", json=body, request_id=request_id)
        if token is None:
            return {name: page(v, name, 30, 0) if isinstance(v, list) and len(v) > 30 else v for name, v in r.data.items()}
        return changed(r, "Shared the amount", copies=r.data["copies"], copies_left_out=r.data["copies_left_out"])

    @tool(foreign=True, needs=("POST", "/ledger/old-orders/move", LEDGER))
    async def ledger_old_data(
        what: Literal["orders", "storages"],
        token: Annotated[Optional[str], Field(description="orders: move them, with the `token` of the list the user agreed to")] = None,
        convert: Annotated[Optional[Dict[str, Any]], Field(description=(
            "storages: one to turn into sealed stock, see info_describe_route('POST', '/sealed/old-storages/convert')"))] = None,
        limit: LIMIT = 30, offset: OFFSET = 0, request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """What an older OpenYuGi kept elsewhere: orders that are not among the purchases yet, and sealed products kept as
        storages. Lists them; with token or convert it takes them over."""
        if what == "storages":
            if convert is None:
                return (await call("GET", "/sealed/old-storages")).data
            r = await call("POST", "/sealed/old-storages/convert", json=convert, request_id=request_id)
            return changed(r, "Turned the storage into sealed stock", product=r.data["product"]["product"], transaction_id=r.data["transaction_id"])
        if token is None:
            data = (await call("GET", "/ledger/old-orders")).data
            return {**{k: v for k, v in data.items() if k != "unclear"}, **page(data["orders"], "orders", limit, offset)}
        r = await call("POST", "/ledger/old-orders/move", json={"token": token}, request_id=request_id)
        return changed(r, "Moved the old orders", orders=r.data["orders"], notes=r.data["notes"], copies=r.data["copies"])

    @tool(read_only=True, needs=("GET", "/sealed/products/{product_id}", SEALED))
    async def sealed_get(
        product_id: PRODUCT,
        contents_proposal: Annotated[bool, Field(description="Also the cards the catalog knows for its sets, for fixed_cards")] = False,
        limit: LIMIT = 60, offset: OFFSET = 0,
    ) -> Dict[str, Any]:
        """One sealed product with all details, copies, cost and price."""
        out = (await call("GET", f"/sealed/products/{seg(product_id)}")).data
        if contents_proposal:
            found = (await call("GET", f"/sealed/products/{seg(product_id)}/contents-proposal")).data
            out = {**out, "proposal": {"note": found["note"], **page(found["cards"], "cards", limit, offset)}}
        return out

    @tool(destructive=True, needs=("PATCH", "/sealed/products/{product_id}", SEALED))
    async def sealed_change(
        product_id: PRODUCT,
        changes: Annotated[Dict[str, Any], Field(description="Fields of the product to change, as for sealed_create; null empties one")],
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (overwrites these details): correct a sealed product. Openings keep the contents they started with."""
        r = await call("PATCH", f"/sealed/products/{seg(product_id)}", json=changes, request_id=request_id)
        return changed(r, f"Changed product {product_id}: {', '.join(sorted(changes))}", product=r.data["product"]["product"], missing=r.data["product"]["missing"])

    @tool(destructive=True, needs=("DELETE", "/sealed/products/{product_id}", SEALED))
    async def sealed_remove(product_id: PRODUCT, request_id: REQUEST_ID = None) -> Dict[str, Any]:
        """DESTRUCTIVE: remove a product from the list. Refused while purchases, sales or openings name it."""
        r = await call("DELETE", f"/sealed/products/{seg(product_id)}", request_id=request_id)
        return changed(r, f"Removed product {product_id}")

    @tool(needs=("POST", "/sealed/products/{product_id}/unpack", SEALED))
    async def sealed_unpack(product_id: PRODUCT, request_id: NEW_ID, date: DAY = None, language: Optional[str] = None,
                            lot_id: Optional[str] = None) -> Dict[str, Any]:
        """Turn one sealed case into its sealed boxes, each with its share of the cost."""
        r = await call("POST", f"/sealed/products/{seg(product_id)}/unpack", json=given(date=date, language=language, lot_id=lot_id), request_id=request_id)
        return changed(r, "Unpacked the case", opening=_opening(r.data["opening"]))

    def _opening(data: Dict[str, Any]) -> Dict[str, Any]:
        """Without its cards, which opening_get shows in pages."""
        return {k: v for k, v in data.items() if k not in ("pulls", "contents", "taken_packs")}

    @tool(needs=("PATCH", "/openings/{opening_id}", OPENINGS))
    async def opening_change(
        action: Annotated[Literal["edit", "set_pack", "take_packs_out", "put_packs_back", "update_prices", "tick_contents", "reopen", "scan_into"], Field(description=(
            "values of edit: name, packs, cards_per_pack, language, date, method (value|equal), unrecorded_cards, unrecorded_value, pack_value, contents_from_product; "
            "set_pack: pack (0: fixed contents), closed, actual_cards; take_packs_out, put_packs_back: packs (unopened, kept sealed); "
            "update_prices: resettle (needed once finished); tick_contents: slots {slot: copies}, default all. "
            "scan_into: the next scans go here; without opening_id nowhere"))],
        opening_id: Optional[str] = None,
        values: Optional[Dict[str, Any]] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """Correct an opened product, its packs, prices or fixed contents, or open a finished one again."""
        if action == "scan_into":
            before = (await call("GET", "/openings/scan-target")).data["opening_id"]
            r = await call("PUT", "/openings/scan-target", json={"opening_id": opening_id})
            # Not data, only where the next scan goes; so the history has no entry for it.
            return changed(replace(r, correlation_id=None), f"Scans go into {opening_id}" if opening_id else "Scans go into no opened product",
                           previous=before, undo="opening_change(action='scan_into') with the previous one, or without opening_id")
        if opening_id is None:
            raise ToolError(f"{action} needs opening_id")
        body, path = dict(values or {}), f"/openings/{seg(opening_id)}"
        if action == "set_pack":
            if "pack" not in body:
                raise ToolError("set_pack needs values.pack")
            r = await call("PUT", f"{path}/packs/{seg(body.pop('pack'))}", json=body, request_id=request_id)
        else:
            method, tail = {"edit": ("PATCH", ""), "take_packs_out": ("POST", "/packs/take-out"), "put_packs_back": ("POST", "/packs/put-back"),
                            "update_prices": ("POST", "/prices"), "tick_contents": ("POST", "/contents"), "reopen": ("POST", "/reopen")}[action]
            r = await call(method, path + tail, json=None if action == "reopen" else body, request_id=request_id)
        return changed(r, f"{action}: {opening_id}", opening=_opening(r.data["opening"]))

    @tool(foreign=True, needs=("POST", "/openings/assign", OPENINGS))
    async def opening_assign_cards(
        action: Annotated[Literal["suggest", "assign", "hold", "drop", "release"], Field(description=(
            "values of suggest (records nothing: which product and pack cards probably came from, and why): cards [{card, source_ref}], preferred_opening_id; "
            "assign (cards that are in a collection already): cards [{card, source_ref, opening_id, pack, value}], or order_lot_id for "
            "an ordered copy; hold (a card nobody recognised keeps its place in the pack): source_ref, opening_id, reason; drop (free such "
            "places): source_refs; release (they came out of no product): cards [pull id or source_ref]"))],
        values: Dict[str, Any],
        request_id: Annotated[Optional[str], Field(description="Needed but for suggest")] = None,
    ) -> Dict[str, Any]:
        """Say where cards came from, without touching the collection. For a new card use opening_add_card."""
        if action == "suggest":
            return (await call("POST", "/openings/suggest", json=values)).data
        if not request_id:
            raise ToolError(f"{action} needs request_id")
        path = "/openings/assign" if action == "assign" else f"/openings/cards/{action}"
        r = await call("POST", path, json=values, request_id=request_id)
        rows = r.data.get("results") or ([r.data["result"]] if r.data.get("result") else None)
        if not r.data.get("operation_id"):
            return {"ok": False, "saved": False, "results": rows, "next": "Nothing was saved. Ask the user what the results ask, then name opening_id"}
        return changed(r, f"{action} cards", results=rows, pull_ids=r.data.get("pull_ids"))


def add_keeping_tools(tool: Callable[..., Any], call: Call) -> None:
    """Collections, storages and decks."""

    @tool(destructive=True, needs=("POST", "/collections/{filename}/rename", "collection details"))
    async def collection_change(
        collection: COLLECTION,
        name: Annotated[Optional[str], Field(description="Shown name")] = None,
        description: Optional[str] = None,
        new_file: Annotated[Optional[str], Field(description="New file name, without ending. Not together with description")] = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (overwrites name or description): rename or describe a collection. Its cards stay."""
        if name is None and description is None and new_file is None:
            raise ToolError("Give name, description or new_file")
        if description is not None and new_file is not None:  # two changes; one of them could fail
            raise ToolError("Nothing was changed. Rename the file first, then change the description of the new file in a second call")
        before = (await call("GET", f"/collections/{seg(collection)}")).data
        before = {"name": before.get("name"), "description": before.get("description"), "file": collection}
        if new_file is not None:
            r = await call("POST", f"/collections/{seg(collection)}/rename", json=given(new_name=new_file, display_name=name or before["name"]))
        else:
            r = await call("PATCH", f"/collections/{seg(collection)}", json=given(name=name, description=description), params={"response": "summary"})
        return changed(r, f"Changed {collection}", previous=before, undo="collection_change with the previous values")

    @tool(foreign=True, needs=("POST", "/recovery/{name}/restore", "edits that were not saved"))
    async def collection_kept_edits(
        restore: Annotated[Optional[str], Field(description="`name` of the one to save; without it: the list")] = None,
        answers: Annotated[Optional[Dict[str, Any]], Field(description="The user's answers after a refusal: maybe_saved, overwrite")] = None,
    ) -> Dict[str, Any]:
        """Edits of a collection that could not be saved (full disk, crash): list them, or save one. The user decides."""
        if restore is None:
            return (await call("GET", "/recovery")).data
        r = await call("POST", f"/recovery/{seg(restore)}/restore", json=answers or {})
        return changed(r, f"Saved the kept edits into {named(r.data['collection'])}", left_over=r.data["left_over"] or None)

    @tool(destructive=True, needs=("PATCH", "/collections/{filename}/storage/{name}", "storages"))
    async def storage_change(
        collection: COLLECTION, name: str,
        changes: Annotated[Dict[str, Any], Field(description="name, type, description, set_code, layout_type (none|binder|box), pages, rows, cols, dividers")],
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (overwrites these details): rename or describe a box or binder. Its cards follow a new name."""
        path = f"/collections/{seg(collection)}/storage/{seg(name)}"
        before = (await call("GET", path)).data
        r = await call("PATCH", path, json=changes)
        return changed(r, f"Changed storage {named(name)}", previous={k: before.get(k) for k in changes}, storage=r.data,
                       undo="storage_change with the previous values")

    @tool(destructive=True, needs=("DELETE", "/collections/{filename}/storage/{name}", "storages"))
    async def storage_delete(
        collection: COLLECTION, name: str,
        move_cards_to: Annotated[Optional[str], Field(description="Storage for its cards; default: none")] = None,
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE: remove a box or binder. Its cards stay in the collection. Ask the user first."""
        path = f"/collections/{seg(collection)}/storage/{seg(name)}"
        try:
            before = (await call("GET", path)).data
        except ApiError as exc:
            if exc.status != 404 or not request_id:
                raise
            before = {}  # perhaps deleted by the first call with this id, whose answer got lost: then the server gives it again
        r = await call("DELETE", path, params={"remap_to": move_cards_to, "response": "summary"}, request_id=request_id)
        return changed(r, f"Removed storage {named(name)}", copies_moved=before.get("card_count"), to=move_cards_to or "no storage")

    # ------------------------------------------------------------------ decks

    @tool(destructive=True, needs=("POST", "/decks/{filename}/rename", "deck library"))
    async def deck_change(
        name: str,
        action: Annotated[Literal["rename", "move", "duplicate", "details"], Field(description=(
            "rename: new_name. move: destination_folder. duplicate: new_name, target_folder. "
            "details: favorite, tags, notes, format_label, cover_card_id, banlist"))],
        values: Dict[str, Any],
        folder: FOLDER = "main",
        request_id: REQUEST_ID = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE for details (overwrites them): rename, move, copy or describe a deck. For its cards use deck_save."""
        path = f"/decks/{seg(name)}"
        if action == "details":
            before = (await call("GET", path, params={"folder": folder})).data.get("metadata") or {}
            r = await call("PATCH", f"{path}/metadata", json=values, params={"folder": folder}, request_id=request_id)
            # the cover shown may only be a default, which must not become a choice
            old = {k: before.get("chosen_cover_id" if k == "cover_card_id" else k) for k in values}
            return changed(r, f"Changed details of {named(name)}", previous=old, undo="deck_change(action='details') with the previous values")
        r = await call("POST", f"{path}/{action}", json=values, params={"folder": folder}, request_id=request_id)
        now = {"name": r.data.get("name"), "folder": r.data.get("folder")}
        back = {"rename": "rename it back", "move": f"move it back to {folder}", "duplicate": f"{NO_DECK} (the copy)"}[action]
        return changed(r, f"{action} {named(name)}", deck=now, undo=back)

    @tool(destructive=True, needs=("POST", "/decks/bulk-delete", "deck library"))
    async def deck_delete(
        decks: Annotated[List[Dict[str, str]], Field(description="[{folder, filename}]", min_length=1, max_length=100)],
    ) -> Dict[str, Any]:
        """DESTRUCTIVE: delete decks (admin key). Ask the user first. deck_restore brings them back."""
        r = await call("POST", "/decks/bulk-delete", json={"decks": decks})
        return changed(r, f"Deleted {len(r.data['done'])} decks", errors=r.data["errors"] or None, undo=f"deck_restore(undo={r.data['undo']})")

    @tool(needs=("POST", "/decks/restore", "deck library"))
    async def deck_restore(undo: Annotated[List[str], Field(description="From the answer of deck_delete or deck_folders", min_length=1)]) -> Dict[str, Any]:
        """Bring deleted decks back as they were, with folder, tags and notes."""
        r = await call("POST", "/decks/restore", json={"undo": undo})
        return changed(r, f"Brought back {len(r.data['done'])} decks", decks=r.data["done"], errors=r.data["errors"] or None, undo=NO_DECK)

    @tool(destructive=True, needs=("POST", "/deck-folders", "deck library"))
    async def deck_folders(
        action: Annotated[Literal["list", "create", "style", "rename", "delete"], Field(description=(
            "create and style: path, color, icon, description. rename: path, new_path (another parent moves it). "
            "delete (admin key): path, mode move_to_main (decks stay) or delete_contents"))] = "list",
        values: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE for delete: list deck folders with their number of decks, or change them."""
        if action == "list":
            return {"folders": (await call("GET", "/decks/tree")).data}
        body = values or {}
        if action == "delete":
            r = await call("DELETE", "/deck-folders", params=body)
            back = [f"deck_restore(undo={r.data['undo']})"] if r.data["undo"] else []
            back += ["deck_change(action='move') for each of `moved`"] if r.data["moved"] else []
            return changed(r, f"Deleted folder {named(body.get('path'))}", moved=r.data["moved"] or None, left=r.data["left"] or None,
                           errors=r.data["errors"] or None, undo=" and ".join(back) or "deck_folders(action='create')")
        old = None
        if action == "style":
            now = _find_folder((await call("GET", "/decks/tree")).data, body.get("path"))
            old = {k: now.get(k) or "" for k in body if k != "path"} if now else None
        method, tail = {"create": ("POST", ""), "style": ("PATCH", ""), "rename": ("POST", "/rename")}[action]
        r = await call(method, f"/deck-folders{tail}", json=body)
        return changed(r, f"{action} folder {named(body.get('path'))}", folder=_filled({k: v for k, v in r.data.items() if k != "children"}), previous=old,
                       undo={"create": "deck_folders(action='delete'), with an admin key", "style": "deck_folders(action='style') with the previous values",
                             "rename": f"deck_folders(action='rename', values={{'path': {body.get('new_path')!r}, 'new_path': {body.get('path')!r}}})"}[action])

def add_catalog_tools(tool: Callable[..., Any], call: Call) -> None:
    """Questions of the card database, its automatic updates and repairs, prices."""
    UPDATES = "automatic updates"

    @tool(read_only=True, needs=("GET", "/updates/catalog/questions", UPDATES))
    async def catalog_questions(
        what: Annotated[Literal["questions", "repair", "doubts", "announced"], Field(description=(
            "questions: the sources disagree. repair: faults of existing entries only the user can decide. "
            "doubts: codes whose rarities may not all be known. announced: printings that are not out yet"))] = "questions",
        kind: Annotated[Optional[str], Field(description="Of questions: printing, artwork, field, rarity, unlisted, renumbered, many_changes")] = None,
        topic: Annotated[Optional[str], Field(description="Of repair: show the entries of this topic")] = None,
        limit: LIMIT = 30, offset: OFFSET = 0,
    ) -> Dict[str, Any]:
        """What the card database is not sure about. Show the user the reason and both values."""
        if what == "questions":
            return (await call("GET", "/updates/catalog/questions", params={"kind": kind, "limit": limit, "offset": offset})).data
        data = (await call("GET", f"/updates/catalog/{what}")).data
        if what != "repair":
            return page(data, what, limit, offset)
        groups = [g for g in data["groups"] if topic in (None, g["topic"])]
        if topic is not None and not groups:
            raise ToolError(f"No open topic {topic!r}. Call without topic for the list")
        shown = [{**{k: v for k, v in g.items() if k != "entries"}, **page(g["entries"], "entries", limit if topic else 3, offset if topic else 0)} for g in groups]
        return {"last": data["last"], "topics": shown}

    @tool(destructive=True, needs=("POST", "/updates/catalog/questions", UPDATES))
    async def catalog_answer(
        what: Literal["questions", "repair"],
        answers: Annotated[List[Dict[str, Any]], Field(min_length=1, max_length=500, description=(
            "questions: [{id, decision: accept|dismiss, image_ids (for artwork)}]. repair: [{topic, decision: fix|keep, ids (default: all of the topic), "
            "choice (number of the option)}]"))],
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (changes the card database; a repair also corrects owned cards and their purchases): the user's answers
        (admin key). A dismissed question does not come back. Never answer for the user."""
        r = await call("POST", "/updates/catalog/questions" if what == "questions" else "/updates/catalog/repair/answers", json={"answers": answers})
        undo = "catalog_runs(what='repairs'), then catalog_undo(what='repair')" if what == "repair" else \
            "catalog_undo(what='edits') for each card; none for a dismissed question"
        return changed(r, f"Answered {len(answers)}", result=r.data, undo=undo)

    @tool(read_only=True, needs=("GET", "/updates/catalog/runs", UPDATES))
    async def catalog_runs(
        what: Literal["updates", "repairs", "duplicates"] = "updates",
        run_id: Annotated[Optional[str], Field(description="Show the changes of this one")] = None,
        limit: LIMIT = 30, offset: OFFSET = 0, language: LANGUAGE = "en",
    ) -> Dict[str, Any]:
        """What automatic updates and repairs of the card database changed, newest first; or cards listed twice (duplicates)."""
        if what == "duplicates":
            return (await call("GET", "/db/duplicates", params={"language": language})).data
        path = "/updates/catalog/runs" if what == "updates" else "/updates/catalog/repairs"
        if run_id is not None:
            return (await call("GET", f"{path}/{seg(run_id)}", params={"limit": limit, "offset": offset})).data
        return page((await call("GET", path)).data, what, limit, offset)

    @tool(destructive=True, needs=("POST", "/updates/catalog/runs/{update_id}/undo", UPDATES))
    async def catalog_undo(
        what: Annotated[Literal["update", "repair", "edits", "reviewed_update", "merge"], Field(description=(
            "update, repair: id from catalog_runs. edits: card_id, local edits of one card (part fields|variants|all, or variant_id). "
            "reviewed_update: the last catalog_update_apply. merge: the last catalog_merge_duplicates, or id"))],
        id: Optional[str] = None, card_id: Optional[int] = None, variant_id: Optional[str] = None,
        part: Literal["fields", "variants", "all"] = "fields", language: LANGUAGE = "en",
    ) -> Dict[str, Any]:
        """DESTRUCTIVE: take back changes of the card database (admin key). What is in use or was changed since stays and is
        named in `kept`. Ask the user first."""
        if what in ("update", "repair"):
            if not id:
                raise ToolError(f"{what} needs id, see catalog_runs")
            r = await call("POST", f"/updates/catalog/{'runs' if what == 'update' else 'repairs'}/{seg(id)}/undo")
        elif what == "edits":
            if card_id is None:
                raise ToolError("edits needs card_id")
            r = await call("DELETE", f"/db/cards/{seg(card_id)}/edits", params={"part": part, "variant_id": variant_id, "language": language})
        elif what == "merge":
            r = await call("POST", "/db/duplicates/undo", json=given(merge_id=id, language=language))
        else:
            r = await call("POST", "/db/update/undo", json={})
        kept = (r.data or {}).get("kept")
        return changed(r, f"Took back: {what}", kept=page(kept, "items", 30, 0) if kept else None, undo="none; make the change again")

    @tool(destructive=True, needs=("POST", "/db/duplicates/merge", "catalog administration"))
    async def catalog_merge_duplicates(card_ids: Annotated[Optional[List[int]], Field(description="Default: all")] = None,
                                       dry_run: bool = True, language: LANGUAGE = "en") -> Dict[str, Any]:
        """DESTRUCTIVE with dry_run=false (admin key): join cards that the card database lists twice. No printing is lost."""
        r = await call("POST", "/db/duplicates/merge", json={"language": language, "dry_run": dry_run, **given(ids=card_ids)})
        return r.data if dry_run else changed(r, "Joined duplicates", result=r.data, undo="catalog_undo(what='merge')")

    @tool(read_only=True, needs=("GET", "/updates", UPDATES))
    async def updates_status() -> Dict[str, Any]:
        """Automatic updates: switched on or not, sources, open questions, and what runs right now."""
        state = (await call("GET", "/updates")).data
        return {**state, "catalog_state": (await call("GET", "/updates/catalog")).data, "running_jobs": (await call("GET", "/jobs")).data["jobs"]}

    @tool(needs=("POST", "/updates/run", UPDATES))
    async def updates_run(
        jobs: Annotated[Optional[List[str]], Field(description="Keys of `jobs` in updates_status; default: all that are switched on")] = None,
        cancel: Annotated[Optional[str], Field(description="Instead: id of a running job to stop after its present step")] = None,
    ) -> Dict[str, Any]:
        """Fetch card data and prices now, or stop a running job (admin key). Look at the result with updates_status."""
        if cancel is not None:
            r = await call("POST", f"/jobs/{seg(cancel)}/cancel")
            return changed(r, f"Asked {cancel} to stop", job=r.data, undo="updates_run")
        r = await call("POST", "/updates/run", json=given(jobs=jobs))
        return changed(r, "Started", queued=r.data["queued"], undo="catalog_undo(what='update') for changes of the card database")

    @tool(read_only=True, needs=("GET", "/prices/chart", "price charts"))
    async def prices_chart(
        card_id: int, set_code: str, rarity: str, since: DAY = None, until: DAY = None,
        points: Annotated[int, Field(ge=2, le=400, description="Most points per line; peaks are kept")] = 60,
    ) -> Dict[str, Any]:
        """The price of one printing over time and what was paid for it. Say when its confidence is low."""
        params = {"card_id": card_id, "set_code": set_code, "rarity": rarity, "from": since, "to": until, "max_points": points}
        return (await call("GET", "/prices/chart", params=params)).data

    @tool(destructive=True, needs=("PUT", "/prices/links", "price links"))
    async def prices_link(
        item: Annotated[str, Field(description="card:<card id>/<variant id> or sealed:cm-<product number>")],
        product: Annotated[Optional[Dict[str, Any]], Field(description=(
            "cardmarket_product or tcgplayer_product (numbers from prices_value with products=true), source, source_url, note. Without it: the estimate"))] = None,
    ) -> Dict[str, Any]:
        """DESTRUCTIVE (replaces the one before): state which market product a printing is.
        Only what the user or a source confirms."""
        before = (await call("GET", "/prices/links", params={"item": item})).data
        if product is None:
            r = await call("DELETE", "/prices/links", params={"item": item})
        else:
            r = await call("PUT", "/prices/links", json={**product, "item": item})
        return changed(r, f"{'Took back' if product is None else 'Stated'} the product of {item}", previous=before,
                       undo="prices_link without product, or with the product stated before")
