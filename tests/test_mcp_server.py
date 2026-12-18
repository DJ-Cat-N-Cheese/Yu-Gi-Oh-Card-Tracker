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
from typing import Any, Dict, List

import httpx
import pytest
from mcp import Client
from nicegui import run as nicegui_run
from nicegui.storage import set_storage_secret

from tests.api_coverage_helpers import build_env

from src.api import auth_routes
from src.core.audit import audit
from src.core.models import Collection, StorageDefinition
from src.mcp import client as mcp_client
from src.mcp.__main__ import main as mcp_main
from src.mcp.client import OpenYuGiApi
from src.mcp.server import build_server
from src.services import auth_middleware
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter
from src.services.async_utils import io_bound


def _data(result) -> Any:
    assert not result.is_error, result.content[0].text
    data = result.structured_content
    assert isinstance(data, dict), result.content
    while isinstance(data, dict) and set(data) in ({"result"}, {"items"}):
        data = data["result"] if "result" in data else data["items"]
    return data


def _error(result) -> str:
    assert result.is_error, result
    return result.content[0].text


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    import main

    set_storage_secret("test-storage-secret-that-is-at-least-32-characters")
    env = build_env(tmp_path, monkeypatch)
    env.pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Binder A")]), "main.json")
    keys_service = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", keys_service)
    monkeypatch.setattr(auth_routes, "api_key_service", keys_service)
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=1000))
    monkeypatch.setattr(nicegui_run, "io_bound", io_bound, raising=False)
    env.keys = {scope: keys_service.create_key(f"agent-{scope}", scope).key for scope in ("read", "write", "admin")}
    transport = httpx.ASGITransport(app=main.app)

    def api(scope: str) -> OpenYuGiApi:
        return OpenYuGiApi(base_url="http://testserver", api_key=env.keys[scope], transport=transport)

    env.api = api
    yield env
    audit.set_directory(None)


async def _call(api: OpenYuGiApi, name: str, args: Dict[str, Any] | None = None):
    async with Client(build_server(api)) as client:
        return await client.call_tool(name, args or {})


async def _calls(api: OpenYuGiApi, *calls):
    out = []
    async with Client(build_server(api)) as client:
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
                "purchases", "scan", "backup"}
    assert {name.split("_")[0] for name in tools} == prefixes
    for name, t in tools.items():
        assert t.description and len(t.description) > 30, name
        assert t.input_schema["type"] == "object", name
        if "DESTRUCTIVE" in t.description:
            assert t.annotations.destructive_hint, name
    for name in ("catalog_delete_card", "catalog_delete_variant", "catalog_delete_set", "collection_remove_card"):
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


def test_catalog_read_tools_and_feature_detection_on_a_server_without_catalog_admin(app_env):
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
    assert set(me["features"]) == {"catalog_admin", "prices", "purchases", "scan", "backup"}
    assert "has no PATCH /api/v1/db/cards/{card_id}" in _error(edit)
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
    "/api/v1/db/sets/{prefix}/rename": ["post"],
    "/api/v1/db/sets/{prefix}/rarities": ["post"],
    "/api/v1/db/sets/{prefix}": ["delete"],
    "/api/v1/db/refresh": ["post"],
    "/api/v1/db/overlay/summary": ["get"],
    "/api/v1/db/overlay/migration/report": ["get"],
    "/api/v1/db/overlay/migration/possible-deletions": ["post"],
    "/api/v1/banlists": ["get"],
    "/api/v1/banlists/{name}": ["get"],
    "/api/v1/prices/points": ["post"],
    "/api/v1/prices/points/batch": ["post"],
    "/api/v1/prices/history": ["get"],
    "/api/v1/prices/latest": ["get"],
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
        if path == "/api/v1/db/refresh":
            return httpx.Response(200, json={"language": "en", "cards": 3}, headers=headers)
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
        ("catalog_refresh_database", {}),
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
    assert _sent(seen, "POST", "/api/v1/db/refresh")[0] == {"language": "en"}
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
    target = tmp_path / "backup.zip"
    one, many, latest, history, order, orders, scan, commit, backup = run(_calls(
        api,
        ("prices_record", {"points": [point]}),
        ("prices_record", {"points": [point, point]}),
        ("prices_query", {"card_id": "1"}),
        ("prices_query", {"card_id": "1", "latest": False, "since": "2026-01-01"}),
        ("purchases_record", {"order": {"seller": "S", "items": []}}),
        ("purchases_list", {"params": {"seller": "S"}}),
        ("scan_photo", {"image_base64": photo}),
        ("scan_commit", {"scan_id": "s1", "choice": {"rank": 0, "collection": "main.json"}}),
        ("backup_export", {"save_to": str(target)}),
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
    assert _data(backup)["bytes"] == 7 and target.read_bytes() == b"PK\x03\x04zip"
    assert "already exists" in _error(run(_call(api, "backup_export", {"save_to": str(target)})))
    assert "not valid base64" in _error(run(_call(api, "scan_photo", {"image_base64": "***"})))


def test_optional_tools_say_when_the_server_lacks_the_feature():
    def handler(request):
        return httpx.Response(200, json={"paths": {}})

    api = OpenYuGiApi("http://old", "oyk_test_key", transport=httpx.MockTransport(handler))
    for name, args in (("prices_query", {"card_id": "1"}), ("purchases_list", {}), ("scan_photo", {"image_base64": "aGk="}),
                       ("backup_export", {"save_to": "/nonexistent/x.zip"}), ("catalog_delete_set", {"prefix": "X"})):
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
