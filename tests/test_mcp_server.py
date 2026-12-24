"""MCP server (#576): every tool, through an MCP client, against an in-process OpenYuGi.

The real app (auth middleware, scopes, history) runs in-process behind
``httpx.ASGITransport`` with test API keys. Routes from open PRs (catalog
administration #591, prices/purchases #603, scan #575, backup #602) are checked
against a fake API that records the requests, plus the "not available" path on
the real app.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Any, Dict, List
from unittest.mock import patch

import httpx
import pytest
from mcp import Client

from tests.api_coverage_helpers import build_env

from src.api import auth_routes, common
from src.core.audit import audit
from src.core.models import ApiCard, Collection, StorageDefinition
from src.mcp import client as mcp_client
from src.mcp.__main__ import main as mcp_main
from src.mcp.client import OpenYuGiApi
from src.mcp.server import build_server
from src.services import auth_middleware
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter
from src.services.async_utils import io_bound


def _data(result) -> Any:
    assert not result.is_error, result.content[0].text
    assert len(result.content) == 1, result.content
    data = json.loads(result.content[0].text)
    assert isinstance(data, dict), data
    return data["items"] if set(data) == {"items"} else data


def _error(result) -> str:
    assert result.is_error, result
    return result.content[0].text


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    import main

    env = build_env(tmp_path, monkeypatch)
    env.pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Binder A")]), "main.json")
    keys_service = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", keys_service)
    monkeypatch.setattr(auth_routes, "api_key_service", keys_service)
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=1000))
    env.keys = {scope: keys_service.create_key(f"agent-{scope}", scope).key for scope in ("suggest", "read", "write", "admin")}
    # Like a real server: an app error is a 500 response, not an exception in the client.
    transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)

    def api(scope: str) -> OpenYuGiApi:
        return OpenYuGiApi(base_url="http://testserver", api_key=env.keys[scope], transport=transport)

    env.api = api
    yield env
    audit.set_directory(None)


async def _call(api: OpenYuGiApi, name: str, args: Dict[str, Any] | None = None, output_dir: str = ""):
    async with Client(build_server(api, output_dir=output_dir)) as client:
        return await client.call_tool(name, args or {})


async def _calls(api: OpenYuGiApi, *calls, output_dir: str = ""):
    out = []
    async with Client(build_server(api, output_dir=output_dir)) as client:
        for name, args in calls:
            out.append(await client.call_tool(name, args))
    return out


# ----------------------------------------------------------------------------- tool listing


def test_tools_are_grouped_described_and_flag_destructive_ones():
    async def listing():
        async with Client(build_server(OpenYuGiApi("http://unused", "oyk_test_x"))) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in run(listing())}
    prefixes = {"info", "catalog", "collection", "storage", "deck", "history", "settings", "keys", "prices",
                "purchases", "scan", "backup", "images", "ledger", "sealed", "opening", "undo", "import", "updates"}
    assert {name.split("_")[0] for name in tools} == prefixes
    for name, t in tools.items():
        assert t.description and len(t.description) > 30, name
        assert t.input_schema["type"] == "object", name
        if "DESTRUCTIVE" in t.description:
            assert t.annotations.destructive_hint, name
    # R1-06: every tool that can delete or overwrite says so, in the hint and the description.
    can_delete_or_overwrite = {
        "catalog_delete_card", "catalog_delete_variant", "catalog_delete_set", "catalog_update_apply",
        "catalog_resolve_possible_deletions", "collection_remove_card", "collection_set_quantity",
        "collection_edit_entry", "collection_batch", "deck_save", "deck_import", "settings_update", "backup_export",
        "ledger_correct", "ledger_remove", "purchases_change", "opening_take_out_card", "opening_cancel", "undo_apply",
        "import_save", "import_discard", "ledger_decide", "sealed_change", "sealed_remove", "collection_change", "storage_change",
        "storage_delete", "deck_change", "deck_delete", "deck_folders", "catalog_answer", "catalog_undo", "catalog_merge_duplicates", "prices_link",
        "scan_session",
    }
    assert {name for name, t in tools.items() if t.annotations.destructive_hint} == can_delete_or_overwrite
    for name in can_delete_or_overwrite:
        assert tools[name].description.startswith("DESTRUCTIVE"), name
    assert tools["history_query"].annotations.read_only_hint
    assert not tools["collection_add_card"].annotations.read_only_hint


# ----------------------------------------------------------------------------- against the real app


def test_collection_storage_and_history_tools_act_as_the_key_with_source_mcp(app_env):
    api = app_env.api("write")
    listing, added, summary, cards, storage, created, moved, edited, qty, batch, removed = run(_calls(
        api,
        ("collection_list", {}),
        ("collection_add_card", {"collection": "main.json", "card_id": 1, "set_code": "LOB-001",
                                 "rarity": "Ultra Rare", "quantity": 3}),
        ("collection_summary", {"collection": "main.json"}),
        ("collection_list_cards", {"collection": "main.json", "name": "blue"}),
        ("storage_list", {"collection": "main.json"}),
        ("storage_create", {"collection": "main.json", "name": "Box 1", "type": "Box"}),
        ("collection_move_entry", {"collection": "main.json", "entry": {"card_id": 1, "set_code": "LOB-001",
                                   "rarity": "Ultra Rare"}, "to_storage": "Box 1", "quantity": 1}),
        ("collection_edit_entry", {"collection": "main.json", "entry": {"card_id": 1, "set_code": "LOB-001",
                                   "rarity": "Ultra Rare"}, "changes": {"condition": "Excellent"}}),
        ("collection_set_quantity", {"collection": "main.json", "card_id": 2, "set_code": "SDY-006",
                                     "rarity": "Ultra Rare", "quantity": 2}),
        ("collection_batch", {"collection": "main.json", "operations": [
            {"op": "add", "card_id": 2, "set_code": "SDY-006", "rarity": "Ultra Rare", "quantity": 1}]}),
        ("collection_remove_card", {"collection": "main.json", "card_id": 2}),
    ))
    assert _data(listing)["collections"] == ["main.json"]
    added = _data(added)
    assert added["ok"] and added["collection"] == {"name": "Main", "distinct_cards": 1, "copies": 3}
    assert _data(summary)["copies"] == 3
    assert _data(cards)["cards"][0]["name"] == "Blue-Eyes White Dragon"
    assert {s["name"] for s in _data(storage)} == {"Binder A"}
    assert _data(created)["ok"]
    assert _data(moved)["collection"]["copies"] == 3
    assert _data(edited)["fields"] == ["condition"]
    assert _data(qty)["collection"]["copies"] == 5
    assert _data(batch)["changed"].startswith("Applied 1")
    assert _data(removed)["collection"] == {"name": "Main", "distinct_cards": 1, "copies": 3}

    # The add is in the history under its correlation id, as the key with source mcp.
    entries = _data(run(_call(api, "history_query", {"correlation_id": added["correlation_id"]})))["items"]
    assert entries and all(e["actor"]["name"] == "agent-write" and e["source"] == "mcp" for e in entries)
    one = _data(run(_call(api, "history_get_entry", {"entry_id": entries[0]["id"]})))
    assert one["id"] == entries[0]["id"]
    assert _data(run(_call(api, "history_get_entry", {"entry_id": entries[0]["id"], "full": True})))
    assert "pending" in json.dumps(_data(run(_call(api, "history_status"))))
    assert _data(run(_call(api, "history_query", {"source": "mcp", "limit": 50})))["items"]


def test_single_copies_are_taken_out_and_put_back(app_env):  # noqa: F811
    entry = {"card_id": 2, "set_code": "SDY-006", "rarity": "Ultra Rare", "storage_location": "Binder A"}
    take = lambda copies: ("collection_batch", {"collection": "main.json", "operations": [{"op": "remove", "entry": entry, "quantity": copies}]})  # noqa: E731
    api = app_env.api("write")
    added, one, back, too_many = run(_calls(
        api, ("collection_add_card", {"collection": "main.json", **entry, "quantity": 3}), take(1),
        ("collection_add_card", {"collection": "main.json", **entry, "quantity": 1}), take(9)))
    copies = _data(added)["collection"]["copies"]
    assert _data(one)["collection"]["copies"] == copies - 1 and _data(one)["undo"]
    assert _data(back)["collection"]["copies"] == copies
    assert "Only 3 copies" in _error(too_many)

    async def listing():
        async with Client(build_server(api, output_dir="")) as client:
            return {t.name: t.description for t in (await client.list_tools()).tools}

    assert "collection_batch" in run(listing())["collection_remove_card"]  # it takes all copies itself



def test_deck_tools(app_env):
    api = app_env.api("write")
    created, got, saved, listed, owned, imported = run(_calls(
        api,
        ("deck_create", {"name": "Dragons", "main": [1, 1, 2]}),
        ("deck_get", {"name": "Dragons"}),
        ("deck_save", {"name": "Dragons", "main": [1, 2, 2]}),
        ("deck_list", {"query": "drag"}),
        ("deck_ownership", {"name": "Dragons", "collection": "main.json"}),
        ("deck_import", {"ydk": "#main\n1\n2\n#extra\n!side\n", "name": "Imported"}),
    ))
    assert _data(created)["ok"] and _data(created)["correlation_id"]
    assert sorted(_data(got)["main"]) == [1, 1, 2]
    assert sorted(_data(saved)["deck"]["main"]) == [1, 2, 2]
    assert [d["display_name"] for d in _data(listed)] == ["Dragons"]
    assert _data(owned)
    assert _data(imported)["changed"].startswith("Imported deck")
    assert "Give url or ydk" in _error(run(_call(api, "deck_import", {})))


def test_an_assistant_can_look_check_and_propose_but_not_decide(app_env):
    api = app_env.api("write")
    run(_call(api, "deck_create", {"name": "Dragons", "main": [1, 1, 2]}))
    free, own, checked, unsaved, suggested, there, proposed, waiting, decks = run(_calls(
        api,
        ("deck_free_copies", {"collection": "main.json", "card_ids": [1, 2]}),
        ("deck_free_copies", {"collection": "main.json", "card_ids": [1, 2], "for_deck": "Dragons"}),
        ("deck_check", {"name": "Dragons", "collection": "main.json"}),
        ("deck_check", {"main": [1, 1, 1, 1]}),
        ("deck_suggest", {"name": "Dragons", "suggestions": [{"reason": "One is enough", "changes": [{"card_id": 1, "from_section": "main"}]}]}),
        ("deck_suggestions", {"name": "Dragons"}),
        ("deck_propose", {"name": "Wave", "reason": "Two cards you own", "main": [1, 2]}),
        ("deck_proposals", {}),
        ("deck_list", {}),
    ))
    rows = {row["card_id"]: row for row in _data(free)["cards"]}
    assert rows[1]["in_decks"] == 2 and rows[1]["free"] == max(0, rows[1]["owned"] - 2)
    assert {row["in_decks"] for row in _data(own)["cards"]} == {0}
    assert [card["name"] for card in _data(checked)["cards"]] and _data(checked)["owned"]["needed"] == 3
    assert "too_many" in {problem["code"] for problem in _data(unsaved)["legality"]["problems"]}
    assert _data(suggested)["ok"] and _data(there)["suggestions"][0]["state"] == "open"
    assert _data(proposed)["ok"] and _data(waiting)["proposals"][0]["main"] == [1, 2]
    assert [deck["display_name"] for deck in _data(decks)] == ["Dragons"] and _data(decks)[0]["total_count"] == 3
    assert "either name or cards" in _error(run(_call(api, "deck_check", {})))
    assert "scope" in _error(run(_call(app_env.api("read"), "deck_propose", {"name": "Wave", "reason": "r", "main": [1]})))


def test_an_assistant_that_only_suggests_can_do_that_and_nothing_else(app_env, monkeypatch):
    async def catalog(*_, **__):  # the real one would be fetched, and stay for the tests after this
        return [ApiCard(id=one, name=f"Card {one}", type="Normal Monster", frameType="normal", desc="") for one in (1, 2)]

    monkeypatch.setattr(common.ygo_service, "load_card_database", catalog)

    run(_call(app_env.api("write"), "deck_create", {"name": "Dragons", "main": [1, 1, 2]}))
    api, one = app_env.api("suggest"), {"reason": "One is enough", "changes": [{"card_id": 1, "from_section": "main"}]}
    allowed = [
        ("info_whoami", {}), ("catalog_search_cards", {"name": "a"}), ("catalog_banlists", {}), ("collection_list", {}), ("deck_list", {}),
        ("deck_get", {"name": "Dragons"}), ("deck_ownership", {"name": "Dragons", "collection": "main.json"}), ("deck_free_copies", {"collection": "main.json"}),
        ("deck_check", {"name": "Dragons"}), ("deck_check", {"main": [1]}), ("deck_suggest", {"name": "Dragons", "suggestions": [one]}),
        ("deck_suggestions", {"name": "Dragons"}), ("deck_propose", {"name": "Wave", "reason": "r", "main": [1]}), ("deck_proposals", {}),
    ]
    for (name, _), answer in zip(allowed, run(_calls(api, *allowed))):
        assert not answer.is_error, (name, answer)
    refused = [
        ("deck_save", {"name": "Dragons", "main": [2]}), ("deck_create", {"name": "Mine", "main": [1]}), ("deck_import", {"ydk": "#main\n1\n", "name": "Dragons", "overwrite": True}),
        ("collection_list_cards", {"collection": "main.json"}), ("collection_create", {"name": "Mine"}), ("history_query", {}), ("settings_get", {}), ("keys_list", {}),
    ]
    for (name, _), answer in zip(refused, run(_calls(api, *refused))):
        assert "scope" in _error(answer), name
    assert sorted(_data(run(_call(api, "deck_get", {"name": "Dragons"})))["main"]) == [1, 1, 2]


def test_catalog_read_tools_and_feature_detection_on_the_real_app(app_env, monkeypatch):
    from src.services import ygo_api

    # Catalog administration (#591) is merged: edits go to this test's overlay, not data/db.
    monkeypatch.setattr(ygo_api, "DB_DIR", str(app_env.tmp / "db"))
    monkeypatch.setattr(ygo_api.ygo_service, "_sets_cache", {"SDY": {"name": "Test Deck", "code": "SDY"}})

    async def no_internet(*args, **kwargs):
        return None

    monkeypatch.setattr(ygo_api.ygo_service, "fetch_all_sets", no_internet)
    api = app_env.api("admin")
    found, card, sets, whoami, edit = run(_calls(
        api,
        ("catalog_search_cards", {"name": "magician"}),
        ("catalog_get_card", {"card_id": 2}),
        ("catalog_list_sets", {}),
        ("info_whoami", {}),
        ("catalog_edit_card", {"card_id": 1, "fields": {"desc": "x"}}),
    ))
    assert [c["name"] for c in _data(found)["cards"]] == ["Dark Magician"]
    assert _data(card)["card_sets"][0]["set_code"] == "SDY-006"
    assert isinstance(_data(sets)["sets"], list)
    me = _data(whoami)
    assert me["me"]["name"] == "agent-admin" and me["me"]["scope"] == "admin"
    assert set(me["features"]) == {"catalog_admin", "prices", "purchases", "ledger", "sealed", "openings", "undo", "scan", "backup", "images",
                                   "imports", "updates"}
    assert not edit.is_error, edit.content[0].text  # the route exists now; the tool finds it
    assert "at least one filter" in _error(run(_call(api, "catalog_search_cards", {})))
    described = _data(run(_call(api, "info_describe_route", {"method": "POST", "path": "/collections/{filename}/cards"})))
    assert "CardAddRequest" in described["schemas"]


def test_settings_and_keys_need_an_admin_key_and_never_show_key_values(app_env):
    admin = app_env.api("admin")
    settings, updated, keys = run(_calls(
        admin,
        ("settings_get", {}),
        ("settings_update", {"area": "app", "changes": {"language": "en"}}),
        ("keys_list", {}),
    ))
    assert isinstance(_data(settings), dict)
    assert _data(updated)["ok"]
    listing = json.dumps(_data(keys))
    assert "agent-write" in listing and all(key not in listing for key in app_env.keys.values())
    denied = _error(run(_call(app_env.api("write"), "settings_get")))
    assert "403" in denied and "scope" in denied
    assert all(key not in denied for key in app_env.keys.values())


def test_read_key_cannot_change_anything(app_env):
    message = _error(run(_call(app_env.api("read"), "collection_create", {"name": "Nope"})))
    assert "403" in message
    assert app_env.pm.list_collections() == ["main.json"]


def test_invalid_key_is_reported_without_echoing_it(app_env, caplog):
    bad = OpenYuGiApi(base_url="http://testserver", api_key="oyk_bad_secretvalue",
                      transport=app_env.api("read").transport)
    with caplog.at_level(logging.DEBUG):
        message = _error(run(_call(bad, "collection_list")))
    assert "401" in message and "secretvalue" not in message
    assert "secretvalue" not in caplog.text and "secretvalue" not in repr(bad)


# ----------------------------------------------------------------------------- routes from open PRs (fake API)


OPTIONAL_ROUTES = {
    "/api/v1/db/cards": ["get", "post"],
    "/api/v1/db/cards/{card_id}": ["get", "patch", "delete"],
    "/api/v1/db/cards/{card_id}/variants": ["post"],
    "/api/v1/db/cards/{card_id}/variants/{variant_id}": ["patch", "delete"],
    "/api/v1/db/sets/{set_code}/products": ["get"],
    "/api/v1/db/sets/{prefix}/rename": ["post"],
    "/api/v1/db/sets/{prefix}/rarities": ["post"],
    "/api/v1/db/sets/{prefix}": ["delete"],
    "/api/v1/db/update/check": ["post"],
    "/api/v1/db/update/items": ["get"],
    "/api/v1/db/update/apply": ["post"],
    "/api/v1/db/overlay/summary": ["get"],
    "/api/v1/db/overlay/migration/report": ["get"],
    "/api/v1/db/overlay/migration/possible-deletions": ["post"],
    "/api/v1/banlists": ["get"],
    "/api/v1/banlists/{name}": ["get"],
    "/api/v1/prices/points": ["post"],
    "/api/v1/prices/points/batch": ["post"],
    "/api/v1/prices/history": ["get"],
    "/api/v1/prices/latest": ["get"],
    "/api/v1/prices/value": ["get"],
    "/api/v1/prices/links": ["get", "put", "delete"],
    "/api/v1/purchases": ["get", "post"],
    "/api/v1/scan": ["post"],
    "/api/v1/scan/{scan_id}/commit": ["post"],
    "/api/v1/backup/export": ["get"],
}
CARD = {"id": 7, "name": "Custom", "type": "Spell Card", "card_sets": []}
COLLECTION = {"name": "Main", "cards": [{"variants": [{"entries": [{"quantity": 1}]}]}]}


@pytest.fixture
def fake():
    seen: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path, method = request.url.path, request.method
        headers = {"X-OpenYuGi-Correlation-Id": "c0ffee00"} if method != "GET" else {}
        if path == "/api/openapi.json":
            return httpx.Response(200, json={"paths": {p: {m: {} for m in ms} for p, ms in OPTIONAL_ROUTES.items()}})
        if path == "/api/v1/backup/export":
            return httpx.Response(200, content=b"PK\x03\x04zip")
        if path.startswith("/api/v1/scan/") and path.endswith("/commit"):
            return httpx.Response(201, json={"modified": True, "collection": COLLECTION}, headers=headers)
        if path == "/api/v1/scan":
            return httpx.Response(200, json={"scan_id": "s1", "candidates": [{"rank": 0, "card_id": 1}]})
        if path == "/api/v1/db/overlay/migration/report":
            return httpx.Response(200, json={"language": "en", "items": {"possible_deletions": [
                {"id": "c:4", "state": "pending", "card": {"big": True}}, {"id": "c:5", "state": "applied"}]}})
        if path == "/api/v1/db/overlay/migration/possible-deletions":
            return httpx.Response(200, json={"changed": 1, "ids": ["c:4"]}, headers=headers)
        if path.startswith("/api/v1/db/cards") and "variants" in path:
            return httpx.Response(200, json={"variant_id": "v1"}, headers=headers)
        if path.startswith("/api/v1/db/cards") and method in ("POST", "PATCH"):
            return httpx.Response(200, json=CARD, headers=headers)
        if path.startswith("/api/v1/db/sets") or method == "DELETE":
            return httpx.Response(200, json={"count": 2, "message": "ok"}, headers=headers)
        if path.startswith("/api/v1/prices/points"):
            return httpx.Response(201, json={"accepted": 1, "unchanged": 0, "rejected": []}, headers=headers)
        if path in ("/api/v1/prices/value", "/api/v1/prices/links"):
            return httpx.Response(200, json={"asked": path.rsplit("/", 1)[1], **dict(request.url.params)})
        if path.startswith("/api/v1/db/update"):
            return httpx.Response(200, json={"report": {"counts": {"rename": 1}}, "items": [], "total": 0,
                                             "dry_run": True, "would_apply": 0}, headers=headers)
        if method == "POST":
            return httpx.Response(201, json={"id": "p1"}, headers=headers)
        return httpx.Response(200, json=[{"ok": True}] if "prices" in path or "purchases" in path else {"ok": True})

    api = OpenYuGiApi("http://fake", "oyk_test_key", transport=httpx.MockTransport(handler))
    return api, seen


def _sent(seen, method, path):
    matches = [r for r in seen if r.method == method and r.url.path == path]
    assert matches, (method, path, [(r.method, r.url.path) for r in seen])
    request = matches[-1]
    assert request.headers["x-openyugi-source"] == "mcp"
    assert request.headers["authorization"] == "Bearer oyk_test_key"
    return json.loads(request.content) if request.content else None, dict(request.url.params)


def test_catalog_admin_tools_call_the_catalog_api(fake):
    api, seen = fake
    results = run(_calls(
        api,
        ("catalog_edit_card", {"card_id": 7, "fields": {"desc": "New"}}),
        ("catalog_create_custom_card", {"name": "Custom", "type": "Spell Card", "fields": {"desc": "x"}}),
        ("catalog_delete_card", {"card_id": 7}),
        ("catalog_add_variant", {"card_id": 7, "set_code": "CUS-001", "set_rarity": "Common"}),
        ("catalog_edit_variant", {"card_id": 7, "variant_id": "v1", "set_rarity": "Rare"}),
        ("catalog_delete_variant", {"card_id": 7, "variant_id": "v1"}),
        ("catalog_rename_set_prefix", {"prefix": "WC08", "new_prefix": "WC8X"}),
        ("catalog_add_set_rarity", {"prefix": "LOB", "rarity": "Secret Rare"}),
        ("catalog_delete_set", {"prefix": "LOB"}),
        ("catalog_update_check", {"max_requests": 0}),
        ("catalog_local_edits_summary", {}),
        ("catalog_migration_report", {"kind": "possible_deletions", "state": "pending"}),
        ("catalog_resolve_possible_deletions", {"action": "apply", "ids": ["c:4"]}),
        ("catalog_banlists", {}),
        ("catalog_banlists", {"name": "TCG"}),
        ("catalog_import_from_yugipedia", {"url": "https://yugipedia.com/wiki/X", "kind": "set"}),
    ))
    for result in results:
        _data(result)
    assert _data(results[0])["correlation_id"] == "c0ffee00"
    assert _sent(seen, "PATCH", "/api/v1/db/cards/7") == ({"desc": "New"}, {"language": "en"})
    assert _sent(seen, "POST", "/api/v1/db/cards")[0] == {"desc": "x", "name": "Custom", "type": "Spell Card"}
    assert _sent(seen, "POST", "/api/v1/db/cards/7/variants")[0] == {"set_code": "CUS-001", "set_rarity": "Common"}
    assert _sent(seen, "PATCH", "/api/v1/db/cards/7/variants/v1")[0] == {"set_rarity": "Rare"}
    _sent(seen, "DELETE", "/api/v1/db/cards/7/variants/v1")
    _sent(seen, "DELETE", "/api/v1/db/cards/7")
    assert _sent(seen, "POST", "/api/v1/db/sets/WC08/rename")[0] == {"new_prefix": "WC8X"}
    assert _sent(seen, "POST", "/api/v1/db/sets/LOB/rarities")[0] == {"rarity": "Secret Rare"}
    _sent(seen, "DELETE", "/api/v1/db/sets/LOB")
    assert _sent(seen, "POST", "/api/v1/db/update/check")[0] == {"refresh": False, "wait": True, "max_requests": 0}
    update = run(_calls(api, ("catalog_update_items", {"category": "field:def", "language": "en"}),
                        ("catalog_update_apply", {"categories": ["rename"]})))
    assert _data(update[1])["dry_run"] is True
    assert _sent(seen, "GET", "/api/v1/db/update/items")[1] == {"kind": "items", "limit": "50", "offset": "0",
                                                                "category": "field:def", "language": "en"}
    assert _sent(seen, "POST", "/api/v1/db/update/apply")[0] == {"include_flagged": False, "dry_run": True,
                                                                 "categories": ["rename"]}
    report = _data(results[11])
    assert report["possible_deletions"]["total"] == 1 and "card" not in report["possible_deletions"]["rows"][0]
    assert _sent(seen, "POST", "/api/v1/db/overlay/migration/possible-deletions")[0] == {"action": "apply", "ids": ["c:4"]}
    _sent(seen, "GET", "/api/v1/banlists/TCG")
    assert _sent(seen, "POST", "/api/v1/db/import/set")[0] == {"url": "https://yugipedia.com/wiki/X"}
    assert "Nothing to change" in _error(run(_call(api, "catalog_edit_variant", {"card_id": 7, "variant_id": "v1"})))


def test_price_purchase_scan_and_backup_tools(fake, tmp_path):
    api, seen = fake
    point = {"subject": {"kind": "variant", "card_id": "1", "variant_id": "v"}, "source": "cardmarket-priceguide",
             "currency": "EUR", "price": 1.5, "observed_at": "2026-12-01", "source_url": "https://example.test/p"}
    photo = base64.b64encode(b"\xff\xd8fakejpeg").decode()
    one, many, latest, history, order, orders, scan, commit = run(_calls(
        api,
        ("prices_record", {"points": [point]}),
        ("prices_record", {"points": [point, point]}),
        ("prices_query", {"card_id": "1"}),
        ("prices_query", {"card_id": "1", "latest": False, "since": "2026-01-01"}),
        ("purchases_record", {"order": {"seller": "S", "items": []}}),  # request_id can be left out, as always
        ("purchases_list", {"params": {"seller": "S"}}),
        ("scan_photo", {"image_base64": photo}),
        ("scan_commit", {"scan_id": "s1", "choice": {"rank": 0, "collection": "main.json"}}),
    ))
    assert _data(one)["result"]["accepted"] == 1
    assert _sent(seen, "POST", "/api/v1/prices/points")[0] == point
    assert _sent(seen, "POST", "/api/v1/prices/points/batch")[0] == {"points": [point, point]}
    assert _data(latest) and _sent(seen, "GET", "/api/v1/prices/latest")[1] == {"card_id": "1"}
    assert _data(history) and _sent(seen, "GET", "/api/v1/prices/history")[1]["since"] == "2026-01-01"
    assert _data(order)["correlation_id"] == "c0ffee00"
    assert _data(orders) and _sent(seen, "GET", "/api/v1/purchases")[1] == {"seller": "S"}
    assert _data(scan)["scan_id"] == "s1"
    assert _sent(seen, "POST", "/api/v1/scan")[0] == {"image_base64": photo}
    assert _data(commit)["collection"]["copies"] == 1
    assert _data(run(_call(api, "prices_query", {"card_id": 1})))  # R1-07: an integer id works too
    assert _sent(seen, "GET", "/api/v1/prices/latest")[1] == {"card_id": "1"}
    assert "not valid base64" in _error(run(_call(api, "scan_photo", {"image_base64": "***"})))


@pytest.fixture
def scan_list(app_env, tmp_path, monkeypatch):
    from src.services import scanning
    from tests.scan_helpers import Scanner

    scanner = Scanner(tmp_path / "scans")
    monkeypatch.setattr(scanning, "scan_session", scanner.session)
    return scanner


def test_an_assistant_reads_and_empties_the_scan_list(app_env, scan_list):
    from tests.scan_helpers import seen, shows

    api, session = app_env.api("write"), scan_list.session

    async def story():
        async with Client(build_server(api, output_dir="")) as client:
            async def use(**args):
                return await client.call_tool("scan_session", args)

            def names():
                return sorted(i.id for i in session.state.items.values() if i.state != "removed")

            for name, asks in (("a", {}), ("b", {"reason": "rarity"}), ("c", {"card_id": 2})):
                scan_list.scan(shows(seen(name, **asks)))
            first = _data(await use(action="list", limit=2))
            assert (first["total"], first["next_offset"], len(first["cards"])) == (3, 2, 2)
            cards = first["cards"] + _data(await use(action="list", offset=2))["cards"]
            assert {c["id"]: (c["state"], c.get("question")) for c in cards} == {"a": ("ready", None), "b": ("needs_review", "rarity"), "c": ("ready", None)}
            assert "remove needs items" in _error(await use(action="remove")) and names() == ["a", "b", "c"]
            assert "undo needs" in _error(await use(action="undo"))
            _error(await use(action="remove", items=[{"id": "a", "revision": 0}]))  # changed since it was read

            gone = _data(await use(action="remove", items=[c for c in cards if c["id"] == "a"]))
            assert names() == ["b", "c"] and gone["undo_id"] in gone["undo"] and "undo_apply" not in gone["undo"]
            scan_list.send()  # a picture that nobody has read yet
            everything = _data(await use(action="delete_all"))
            assert names() == [] and not session.state.captures and everything["questions_left"] == 0 and "Took 2 cards" in everything["changed"]
            assert _data(await use(action="undo", undo_id=everything["undo_id"]))["ok"]
            assert names() == ["b", "c"] and len(session.state.captures) == 1

    run(story())


def test_a_reading_key_can_only_list_the_scan_list(app_env, scan_list):
    api = app_env.api("read")
    listed, refused = run(_calls(api, ("scan_session", {"action": "list"}), ("scan_session", {"action": "delete_all"})))
    assert _data(listed) == {"total": 0, "cards": []} and "write" in _error(refused)


def test_prices_value_reads_only(fake):
    api, seen = fake
    item = "card:1/v1"
    value, both = run(_calls(api, ("prices_value", {"item": item, "day": "2026-12-01"}),
                             ("prices_value", {"item": item, "products": True})))
    assert _data(value) == {"asked": "value", "item": item, "day": "2026-12-01"}
    assert _data(both)["products"] == {"asked": "links", "item": item}
    assert {r.method for r in seen} == {"GET"}


def test_optional_tools_say_when_the_server_lacks_the_feature():
    def handler(request):
        return httpx.Response(200, json={"paths": {}})

    api = OpenYuGiApi("http://old", "oyk_test_key", transport=httpx.MockTransport(handler))
    for name, args in (("prices_query", {"card_id": "1"}), ("purchases_list", {}), ("scan_photo", {"image_base64": "aGk="}),
                       ("backup_export", {}), ("catalog_delete_set", {"prefix": "X"})):
        assert "has no" in _error(run(_call(api, name, args))), name


def test_entry_point_needs_a_key(monkeypatch, capsys):
    monkeypatch.delenv(mcp_client.KEY_ENV, raising=False)
    assert mcp_main([]) == 2
    assert "OPENYUGI_API_KEY" in capsys.readouterr().err


def test_key_mutations_get_one_correlation_id_in_a_response_header(app_env):
    """The middleware runs a key's mutating request in one history batch and returns its id."""
    async def scenario():
        transport = app_env.api("write").transport
        headers = {"Authorization": f"Bearer {app_env.keys['write']}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            read = await http.get("/api/v1/collections", headers=headers)
            proposed = await http.post("/api/v1/collections", json={"name": "A"},
                                       headers={**headers, "X-OpenYuGi-Correlation-Id": "abcdef1234"})
            bogus = await http.post("/api/v1/collections", json={"name": "B"},
                                    headers={**headers, "X-OpenYuGi-Correlation-Id": "bad id!"})
        return read, proposed, bogus

    read, proposed, bogus = run(scenario())
    assert "x-openyugi-correlation-id" not in read.headers
    assert proposed.headers["x-openyugi-correlation-id"] == "abcdef1234"
    assert audit.query(correlation_id="abcdef1234")["items"]
    generated = bogus.headers["x-openyugi-correlation-id"]
    assert generated != "bad id!" and len(generated) == 32
    assert audit.query(correlation_id=generated)["items"]


def test_backup_export_writes_nothing_without_an_output_folder(fake, tmp_path):
    """D1: no file writes by default; only inside OPENYUGI_MCP_OUTPUT_DIR, no overwrite unless asked."""
    api, seen = fake
    info = _data(run(_call(api, "backup_export", {"images": False})))
    assert info["saved"] is False and info["download"]["url"] == "http://fake/api/v1/backup/export?images=false"
    assert "oyk_test_key" not in json.dumps(info) and "$OPENYUGI_API_KEY" in info["curl"]
    assert not [r for r in seen if r.url.path == "/api/v1/backup/export"]

    folder = tmp_path / "out"
    folder.mkdir()
    first = _data(run(_call(api, "backup_export", {"filename": "b.zip"}, output_dir=str(folder))))
    assert first["saved"] and first["bytes"] == 7 and (folder / "b.zip").read_bytes() == b"PK\x03\x04zip"
    assert "already exists" in _error(run(_call(api, "backup_export", {"filename": "b.zip"}, output_dir=str(folder))))
    assert _data(run(_call(api, "backup_export", {"filename": "b.zip", "overwrite": True}, output_dir=str(folder))))
    for bad in ("../b.zip", "sub/b.zip", "..", "/tmp/b.zip"):
        assert "plain file name" in _error(run(_call(api, "backup_export", {"filename": bad}, output_dir=str(folder))))
    assert sorted(p.name for p in folder.iterdir()) == ["b.zip"]  # no leftovers
    assert "not an existing folder" in _error(run(_call(api, "backup_export", {}, output_dir=str(tmp_path / "nope"))))


PATH_ATTACKS = ["../keys?", "a/b", "x#y", "x%2Fy", "x?scope=admin"]


@pytest.mark.parametrize("value", PATH_ATTACKS)
def test_path_parameters_are_encoded_and_stay_in_their_route(fake, value):
    """R1-02: an argument is always one path segment of the tool's own route."""
    api, seen = fake
    calls = [
        ("storage_list", {"collection": value}, "GET", "/api/v1/collections/{}/storage"),
        ("collection_remove_card", {"collection": value, "card_id": 1}, "DELETE", "/api/v1/collections/{}/cards/1"),
        ("deck_get", {"name": value}, "GET", "/api/v1/decks/{}"),
        ("catalog_get_set", {"set_code": value}, "GET", "/api/v1/db/sets/{}"),
        ("catalog_get_set", {"set_code": value, "sealed": True}, "GET", "/api/v1/db/sets/{}/products"),
        ("catalog_delete_variant", {"card_id": 7, "variant_id": value}, "DELETE", "/api/v1/db/cards/7/variants/{}"),
        ("catalog_delete_set", {"prefix": value}, "DELETE", "/api/v1/db/sets/{}"),
        ("catalog_banlists", {"name": value}, "GET", "/api/v1/banlists/{}"),
        ("history_get_entry", {"entry_id": value}, "GET", "/api/v1/history/{}"),
        ("scan_commit", {"scan_id": value, "choice": {}}, "POST", "/api/v1/scan/{}/commit"),
    ]
    from urllib.parse import quote

    for name, args, method, template in calls:
        seen.clear()
        run(_call(api, name, args))
        sent = [r for r in seen if r.url.path != "/api/openapi.json"]
        assert len(sent) == 1, name
        request = sent[0]
        assert request.method == method, name
        assert request.url.raw_path.decode().split("?")[0] == template.format(quote(value, safe="")), name
        assert not request.url.query or "scope" not in request.url.query.decode(), name


@pytest.mark.parametrize("value", [".", "..", " "])
def test_dot_segments_are_refused(fake, value):
    api, seen = fake
    assert "Invalid name or id" in _error(run(_call(api, "storage_list", {"collection": value})))
    assert not [r for r in seen if r.url.path != "/api/openapi.json"]


def test_traversal_through_a_tool_cannot_reach_other_routes(app_env):
    """R1-02 on the real app: an admin key's storage_list cannot be turned into a key listing."""
    message = _error(run(_call(app_env.api("admin"), "storage_list", {"collection": "../keys?"})))
    assert "failed with" in message and "/api/v1/collections/..%2Fkeys%3F/storage" in message
    assert "agent-read" not in message and "oyk_" not in message


def test_unreachable_server_gives_a_clear_error_without_the_key():
    """R1-05"""
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    api = OpenYuGiApi("http://127.0.0.1:9", "oyk_test_secretvalue", transport=httpx.MockTransport(handler))
    message = _error(run(_call(api, "collection_list")))
    assert "http://127.0.0.1:9 is not reachable" in message and "running" in message
    assert "secretvalue" not in message


def test_a_key_cannot_join_another_keys_correlation_id(app_env):
    """R1-03: a proposed id is accepted only if unused or already this key's."""
    async def post(scope, name, correlation):
        headers = {"Authorization": f"Bearer {app_env.keys[scope]}", "X-OpenYuGi-Correlation-Id": correlation}
        async with httpx.AsyncClient(transport=app_env.api(scope).transport, base_url="http://testserver") as http:
            return await http.post("/api/v1/collections", json={"name": name}, headers=headers)

    first = run(post("write", "One", "shared-id-123"))
    assert first.headers["x-openyugi-correlation-id"] == "shared-id-123"
    retry = run(post("write", "Two", "shared-id-123"))
    assert retry.headers["x-openyugi-correlation-id"] == "shared-id-123"  # same key may reuse
    other = run(post("admin", "Three", "shared-id-123"))
    assert other.headers["x-openyugi-correlation-id"] != "shared-id-123"
    actors = {e["actor"]["name"] for e in audit.query(correlation_id="shared-id-123")["items"]}
    assert actors == {"agent-write"}


def test_after_a_restart_the_history_knows_whose_correlation_id_it_is(app_env):
    """#610: the ids in memory are gone, the entries are not."""
    async def post(scope, name, correlation):
        headers = {"Authorization": f"Bearer {app_env.keys[scope]}", "X-OpenYuGi-Correlation-Id": correlation}
        async with httpx.AsyncClient(transport=app_env.api(scope).transport, base_url="http://testserver") as http:
            answer = await http.post("/api/v1/collections", json={"name": name}, headers=headers)
            assert answer.status_code == 201, answer.text
            return answer.headers["x-openyugi-correlation-id"]

    assert run(post("write", "One", "kept-id-1234")) == "kept-id-1234"
    with audit.batch(correlation_id="by-the-person"):
        audit.record("settings", "x", "update", before={"a": 1}, after={"a": 2}, summary="A person's change")
    auth_middleware._CORRELATION_OWNERS.clear()  # as after a restart
    assert run(post("admin", "Two", "kept-id-1234")) != "kept-id-1234"
    assert run(post("admin", "Three", "by-the-person")) != "by-the-person"
    assert run(post("admin", "Four", "kept-id-12345")) == "kept-id-12345"  # only contains the other one
    assert run(post("write", "Five", "kept-id-1234")) == "kept-id-1234"
    assert {e["actor"]["name"] for e in audit.query(correlation_id="kept-id-1234")["items"]} == {"agent-write"}

    auth_middleware._CORRELATION_OWNERS.clear()
    with patch.object(audit, "keys_of", side_effect=OSError("unreadable")):
        assert run(post("write", "Six", "kept-id-1234")) != "kept-id-1234"


def test_price_and_purchase_tools_against_the_real_routes(app_env, tmp_path, monkeypatch):
    """#603: the prices_/purchases_ tools find the real routes via openapi.json and work end to end."""
    from src.api import routes_prices, routes_purchases
    from src.services.price_history import PriceHistoryStore
    from src.services.purchases_service import PurchasesService

    history = PriceHistoryStore(path=str(tmp_path / "ph.json"), legacy_daily_path=str(tmp_path / "x1"),
                                legacy_offers_path=str(tmp_path / "x2"))
    monkeypatch.setattr(routes_prices.pricing_service, "history", history)
    monkeypatch.setattr(routes_purchases, "purchases_service", PurchasesService(str(tmp_path / "purchases")))
    monkeypatch.setattr(routes_prices, "io_bound", io_bound)
    monkeypatch.setattr(routes_purchases, "io_bound", io_bound)
    point = {"subject": {"kind": "variant", "card_id": "1", "variant_id": "v1"}, "source": "agent:scout",
             "currency": "EUR", "price": 12.5, "observed_at": "2026-12-01", "price_type": "low"}
    order = {"platform": "cardmarket", "external_order_id": "MCP-1", "seller": "FictionalShop",
             "order_date": "2026-12-01", "currency": "EUR",
             "items": [{"kind": "card", "card_id": 1, "card_name": "Blue-Eyes White Dragon", "quantity": 1,
                        "unit_price": 9.5, "collection": "main.json"}]}
    whoami, recorded, latest, bought, orders = run(_calls(
        app_env.api("write"),
        ("info_whoami", {}),
        ("prices_record", {"points": [point]}),
        ("prices_query", {"card_id": "1"}),
        ("purchases_record", {"order": order, "request_id": "p2"}),
        ("purchases_list", {"params": {"seller": "fictional"}}),
    ))
    assert _data(whoami)["features"]["prices"] is True and _data(whoami)["features"]["purchases"] is True
    assert _data(recorded)["result"]["accepted"] == 1 and _data(recorded)["correlation_id"]
    assert _data(latest)[0]["point"]["p"] == 12.5
    assert _data(bought)["purchase"]["external_order_id"] == "MCP-1"
    assert [o["external_order_id"] for o in _data(orders)["orders"]] == ["MCP-1"]
    entries = [e for e in audit.iter_entries() if e["entity_type"] in ("price", "purchase")]
    assert entries and all(e["actor"]["name"] == "agent-write" and e.get("via") == "mcp" for e in entries)


def test_backup_export_against_the_real_backup_routes(app_env, tmp_path, monkeypatch):
    """#602 merged: the tool finds GET /api/v1/backup/export in the app's OpenAPI and saves a
    verified bundle in OPENYUGI_MCP_OUTPUT_DIR only; write keys are refused by the API."""
    import hashlib as _hashlib

    from src.api import backup_routes
    from src.services import backup_service, ygo_api

    monkeypatch.setattr(backup_routes, "DATA_DIR", str(app_env.tmp))
    monkeypatch.setattr(ygo_api, "DB_DIR", str(app_env.tmp / "db"))  # no catalog: nothing to migrate
    folder = tmp_path / "mcp-out"
    folder.mkdir()
    monkeypatch.setenv("OPENYUGI_MCP_OUTPUT_DIR", str(folder))
    api = app_env.api("admin")
    whoami = _data(run(_call(api, "info_whoami")))
    assert "backup" in whoami["features"]

    async def call_with_env_folder():
        async with Client(build_server(api)) as client:  # output folder from the environment
            return await client.call_tool("backup_export", {"images": False})

    saved = _data(run(call_with_env_folder()))
    assert saved["saved"] and os.path.dirname(saved["saved_to"]) == os.path.realpath(folder)
    assert os.path.basename(saved["saved_to"]).startswith("openyugi-backup-")
    assert _hashlib.sha256(open(saved["saved_to"], "rb").read()).hexdigest() == saved["sha256"]
    verified = backup_service.verify_bundle(saved["saved_to"])
    assert "collections/main.json" in {item["path"] for item in verified["manifest"]["files"]}
    assert not any(name.startswith(".openyugi-backup-") for name in os.listdir(folder))

    denied = run(_call(app_env.api("write"), "backup_export", {"filename": "w.zip"}, output_dir=str(folder)))
    assert "403" in _error(denied) or "admin" in _error(denied).lower()
    assert not (folder / "w.zip").exists()
