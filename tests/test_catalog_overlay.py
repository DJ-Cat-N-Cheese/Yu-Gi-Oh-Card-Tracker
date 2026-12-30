"""Catalog overlay (#570): local card database edits survive refreshes; catalog admin API."""

import os
import asyncio
import contextvars
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.core.models import ApiCard, ApiCardImage, ApiCardSet
from src.core.utils import generate_variant_id
from src.services import catalog_overlay


def _api_card(card_id, name, sets, desc="Original text."):
    return {
        "id": card_id, "name": name, "type": "Normal Monster", "frameType": "normal", "desc": desc,
        "card_images": [{"id": card_id, "image_url": "https://example.test/a.jpg",
                         "image_url_small": "https://example.test/s.jpg"}],
        "card_sets": [{"set_name": "Legend", "set_code": code, "set_rarity": rarity, "set_price": price}
                      for code, rarity, price in sets],
        "card_prices": [{"cardmarket_price": "1.00"}],
    }


API_V1 = [
    _api_card(1, "Blue-Eyes", [("LOB-EN001", "Ultra Rare", "10"), ("SDK-001", "Ultra Rare", "5")]),
    _api_card(2, "Dark Magician", [("LOB-EN005", "Ultra Rare", "8"), ("SYE-001", "Ultra Rare", "3")]),
    _api_card(3, "Kuriboh", [("MRD-EN071", "Common", "1")]),
]


SET_DATES = {code: {"name": code, "code": code, "date": date} for code, date in {
    "LOB": "2002-03-08", "SDK": "2002-03-29", "MRD": "2002-06-26", "SYE": "2002-10-20",
    "PRO": "2010-01-01", "NEW": "2030-01-01",
}.items()}


class _Response:
    status_code = 200

    def __init__(self, cards):
        self._cards = cards

    def json(self):
        return {"data": json.loads(json.dumps(self._cards))}


@pytest.fixture
def audit_dir(tmp_path):
    audit.set_directory(str(tmp_path / "audit"))
    yield tmp_path / "audit"
    audit.set_directory(None)


@pytest.fixture
def svc(tmp_path, monkeypatch, audit_dir):
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(ygo_api, "SETS_FILE", str(tmp_path / "db" / "sets.json"))
    service = ygo_api.YugiohService()

    async def no_set_info(prefix):
        return None

    monkeypatch.setattr(service, "get_set_info", no_set_info)
    service._sets_cache = dict(SET_DATES)

    def refresh(cards=API_V1, language="en"):
        with patch.object(ygo_api.requests, "get", return_value=_Response(cards)):
            return asyncio.run(service.fetch_card_database(language))

    service.test_refresh = refresh
    refresh()
    return service


def _cards(service, language="en"):
    return {c.id: c for c in asyncio.run(service.load_card_database(language))}


def _codes(card):
    return sorted((s.set_code, s.set_rarity) for s in card.card_sets)


def _reload(service):
    """Drop the in-memory cache so the next load reads the files again."""
    service._cards_cache.clear()


def test_edits_survive_refresh_without_duplicates(svc):
    cards = _cards(svc)
    lob = next(s for s in cards[1].card_sets if s.set_code == "SDK-001")
    # Edit text, delete a variant, rename a prefix, add a custom card with a variant, add a custom variant.
    asyncio.run(svc.update_card_fields(1, {"desc": "My edited text."}))
    asyncio.run(svc.delete_card_variant(1, lob.variant_id))
    assert asyncio.run(svc.bulk_update_set_prefix("LOB", "LOB2")) == 2
    custom = asyncio.run(svc.create_custom_card({"name": "Homebrew Dragon", "type": "Normal Monster", "atk": 3000}))
    asyncio.run(svc.add_card_variant(custom.id, "Home Set", "HOME-001", "Secret Rare"))
    asyncio.run(svc.add_card_variant(3, "Promo", "PRO-EN001", "Super Rare"))
    before = {cid: (c.desc, _codes(c)) for cid, c in _cards(svc).items()}

    svc.test_refresh()
    _reload(svc)
    after = _cards(svc)
    assert {cid: (c.desc, _codes(c)) for cid, c in after.items()} == before
    assert after[1].desc == "My edited text."
    assert _codes(after[1]) == [("LOB2-EN001", "Ultra Rare")]
    assert _codes(after[2]) == [("LOB2-EN005", "Ultra Rare"), ("SYE-001", "Ultra Rare")]
    assert after[custom.id].atk == 3000 and _codes(after[custom.id]) == [("HOME-001", "Secret Rare")]
    assert _codes(after[3]) == [("MRD-EN071", "Common"), ("PRO-EN001", "Super Rare")]
    # Variant ids collections use are unchanged by the refresh.
    assert after[1].card_sets[0].variant_id == generate_variant_id(1, "LOB-EN001", "Ultra Rare", 1)


def test_rename_and_variant_edit_are_reapplied_when_the_database_is_rebuilt_from_scratch(svc, tmp_path):
    cards = _cards(svc)
    sye = next(s for s in cards[2].card_sets if s.set_code == "SYE-001")
    asyncio.run(svc.update_card_variant(2, sye.variant_id, "SYE-EN001", "Secret Rare", 2))
    asyncio.run(svc.bulk_update_set_prefix("LOB", "LOB2"))
    # Lose the materialized database: the overlay alone restores the edits.
    (tmp_path / "db" / "card_db.json").unlink()
    _reload(svc)
    svc.test_refresh()
    after = _cards(svc)
    assert _codes(after[2]) == [("LOB2-EN005", "Ultra Rare"), ("SYE-EN001", "Secret Rare")]
    edited = next(s for s in after[2].card_sets if s.set_code == "SYE-EN001")
    assert edited.variant_id == sye.variant_id


def test_rename_into_existing_printing_is_refused_and_changes_nothing(svc, tmp_path):
    """R1-03: no variant id may vanish because a rename made two printings identical."""
    extra = asyncio.run(svc.add_card_variant(1, "Legend", "LOB2-EN001", "Ultra Rare", image_id=1))
    overlay_before = (tmp_path / "db" / "overlay.json").read_text()
    with pytest.raises(ygo_api.VariantConflict) as raised:
        asyncio.run(svc.bulk_update_set_prefix("LOB", "LOB2"))
    assert raised.value.conflicts[0]["conflicts_with"] == extra.variant_id
    assert (tmp_path / "db" / "overlay.json").read_text() == overlay_before
    ids_before = {s.variant_id for s in _cards(svc)[1].card_sets}
    svc.test_refresh()
    assert {s.variant_id for s in _cards(svc)[1].card_sets} == ids_before


def test_variant_edit_into_existing_printing_is_refused(svc):
    """R1-03: editing Super Rare into an existing Starlight Rare would merge two variant ids."""
    star = asyncio.run(svc.add_card_variant(3, "X", "MRD-EN071", "Starlight Rare", image_id=3))
    common = next(s for s in _cards(svc)[3].card_sets if s.set_rarity == "Common")
    with pytest.raises(ygo_api.VariantConflict):
        asyncio.run(svc.update_card_variant(3, common.variant_id, "MRD-EN071", "Starlight Rare", 3))
    svc.test_refresh()
    assert {common.variant_id, star.variant_id} <= {s.variant_id for s in _cards(svc)[3].card_sets}


def test_new_upstream_printings_follow_the_rename_rule(svc):
    asyncio.run(svc.bulk_update_set_prefix("LOB", "LOB2"))
    upstream = json.loads(json.dumps(API_V1))
    upstream[2]["card_sets"].append({"set_name": "Legend", "set_code": "LOB-EN010", "set_rarity": "Common"})
    svc.test_refresh(upstream)
    after = _cards(svc)
    assert _codes(after[1]) == [("LOB2-EN001", "Ultra Rare"), ("SDK-001", "Ultra Rare")]
    assert ("LOB2-EN010", "Common") in _codes(after[3])


def test_deleted_set_and_card_stay_deleted(svc):
    assert asyncio.run(svc.bulk_delete_set("MRD")) == 1  # Kuriboh's only printing: card removed
    assert asyncio.run(svc.delete_card(2))
    svc.test_refresh()
    _reload(svc)
    after = _cards(svc)
    assert set(after) == {1}


def test_custom_card_deleted_with_its_last_variant_is_forgotten(svc):
    custom = asyncio.run(svc.create_custom_card({"name": "Temp", "type": "Spell Card"}))
    variant = asyncio.run(svc.add_card_variant(custom.id, "X", "TMP-001", "Common"))
    asyncio.run(svc.delete_card_variant(custom.id, variant.variant_id))
    assert custom.id not in _cards(svc)
    assert str(custom.id) not in svc.get_overlay()["languages"]["en"]["cards"]
    svc.test_refresh()
    assert custom.id not in _cards(svc)


def test_a_printing_from_a_scan_stays_marked_until_it_is_edited(svc):
    new = asyncio.run(svc.add_card_variant(1, "LOB", "LOB-DE001", "Ultra Rare", image_id=1, origin="scan"))

    def mark():
        op = svc.overlay.language("en")["cards"]["1"]["variants"][new.variant_id]
        return op["op"], op.get("origin"), op.get("confirmed")

    assert mark() == ("add", "scan", False)
    _reload(svc)
    svc.test_refresh()
    assert mark() == ("add", "scan", False) and ("LOB-DE001", "Ultra Rare") in _codes(_cards(svc)[1])
    asyncio.run(svc.update_card_variant(1, new.variant_id, "LOB-DE001", "Super Rare", 1))
    assert mark() == ("add", None, None)
    doc = svc.overlay.load()
    marked = doc["languages"]["en"]["cards"]["1"]["variants"][new.variant_id]
    for marks in ({"origin": "repair"}, {"origin": "scan", "confirmed": True}):  # what the repair of the catalog writes
        marked.update(marks)
        assert catalog_overlay.validate_overlay(doc)["languages"]["en"]["cards"]["1"]["variants"][new.variant_id].items() >= marks.items()
    marked["confirmed"] = "no"
    with pytest.raises(catalog_overlay.OverlayError):
        catalog_overlay.validate_overlay(doc)


def test_overlay_apply_is_idempotent():
    cards = [ApiCard(**c) for c in json.loads(json.dumps(API_V1))]
    for card in cards:
        for s in card.card_sets:
            s.image_id = card.id
            s.variant_id = generate_variant_id(card.id, s.set_code, s.set_rarity, card.id)
    lang = catalog_overlay.empty_language()
    catalog_overlay.record_prefix_rename(lang, "LOB", "X")
    catalog_overlay.record_card_fields(lang, 1, {"name": "Renamed"})
    catalog_overlay.record_variant_delete(lang, 2, cards[1].card_sets[1])
    catalog_overlay.apply_overlay(cards, lang)
    snapshot = [c.model_dump() for c in cards]
    _, stats = catalog_overlay.apply_overlay(cards, lang)
    assert [c.model_dump() for c in cards] == snapshot
    assert not any(stats.values())


def test_migration_derives_custom_cards_variants_and_edits(tmp_path, monkeypatch, audit_dir):
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    local = json.loads(json.dumps(API_V1))
    for card in local:
        for s in card["card_sets"]:
            s["card_image_id"] = card["id"]
            s["variant_id"] = generate_variant_id(card["id"], s["set_code"], s["set_rarity"], card["id"])
    local[0]["card_sets"][0]["set_code"] = "LOB2-EN001"  # edited before overlays existed
    local[2]["card_sets"].append({"set_name": "P", "set_code": "PRO-1", "set_rarity": "Common",
                                  "variant_id": "6f1c2a8e-custom", "card_image_id": 3})
    local.append(_api_card(950000000, "Homebrew", [("HOME-001", "Common", "0")]))
    local[-1]["card_sets"][0]["variant_id"] = "home-variant"
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "card_db.json").write_text(json.dumps(local))
    service = ygo_api.YugiohService()
    with patch.object(ygo_api.requests, "get", return_value=_Response(API_V1)):
        asyncio.run(service.fetch_card_database("en"))
    lang = service.get_overlay()["languages"]["en"]
    assert lang["migrated_at"]
    assert lang["cards"]["950000000"]["card"]["name"] == "Homebrew"
    assert lang["cards"]["3"]["variants"]["6f1c2a8e-custom"]["op"] == "add"
    assert [op["op"] for op in lang["cards"]["1"]["variants"].values()] == ["edit"]
    cards = _cards(service)
    assert _codes(cards[1]) == [("LOB2-EN001", "Ultra Rare"), ("SDK-001", "Ultra Rare")]
    assert 950000000 in cards and ("PRO-1", "Common") in _codes(cards[3])


def test_migration_skips_variants_explained_by_existing_rules(tmp_path, monkeypatch, audit_dir):
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    service = ygo_api.YugiohService()
    with patch.object(ygo_api.requests, "get", return_value=_Response(API_V1)):
        asyncio.run(service.fetch_card_database("en"))
    # Simulate an upgrade: no migration yet, then a rename before the first refresh.
    service.overlay.update("en", lambda doc: doc.update({"migrated_at": None}))
    asyncio.run(service.bulk_update_set_prefix("LOB", "LOB2"))
    with patch.object(ygo_api.requests, "get", return_value=_Response(API_V1)):
        asyncio.run(service.fetch_card_database("en"))
    lang = service.get_overlay()["languages"]["en"]
    assert lang["migrated_at"] and lang["cards"] == {}
    assert _codes(_cards(service)[1]) == [("LOB2-EN001", "Ultra Rare"), ("SDK-001", "Ultra Rare")]


def test_overlay_validation_and_import(svc):
    with pytest.raises(catalog_overlay.OverlayError):
        catalog_overlay.validate_overlay({"schema_version": 99, "languages": {}})
    with pytest.raises(catalog_overlay.OverlayError):
        catalog_overlay.validate_overlay({"schema_version": 1, "languages": {"en": {"cards": {"x": {}}}}})
    doc = {"schema_version": 1, "languages": {"en": {"cards": {"3": {"fields": {"desc": "Imported."}}},
                                                       "set_rules": [{"op": "rename", "old": "MRD", "new": "MRD2"}]}}}
    summary = asyncio.run(svc.import_overlay(doc))
    assert summary["en"]["cards_with_field_edits"] == 1 and summary["en"]["set_renames"] == 1
    card = _cards(svc)[3]
    assert card.desc == "Imported." and _codes(card) == [("MRD2-EN071", "Common")]


def test_refresh_history_is_a_compact_diff(svc):
    asyncio.run(svc.update_card_fields(1, {"desc": "Edited."}))
    upstream = json.loads(json.dumps(API_V1))
    for i in range(4, 40):
        upstream.append(_api_card(i, f"Card {i}", [(f"NEW-{i:03d}", "Common", "1")]))
    for card in upstream[:3]:
        card["card_prices"] = [{"cardmarket_price": "9.99"}]
    svc.test_refresh(upstream)
    entry = audit.query(entity_type="catalog", action="bulk_update")["items"][0]
    stats = entry["metadata"]["stats"]
    assert stats["added"] == 36 and stats["price_only"] == 3
    full = audit.load_blob(entry)
    assert "card_prices" not in json.dumps(full)
    assert "1" not in (full["after"] or {})  # text edit re-applied: card 1 unchanged apart from prices
    status = audit.status()["storage"]
    assert status["blob_files"] >= 1 and status["blob_bytes"] > 0 and status["log_bytes"] > 0


def test_catalog_changes_are_in_the_history(svc):
    asyncio.run(svc.update_card_fields(2, {"name": "Dark Magician (edited)"}))
    entries = audit.query(correlation_id=None, entity_type="card")["items"]
    edit = next(e for e in entries if e["entity_id"] == "2")
    assert edit["before"] == {"name": "Dark Magician"} and edit["after"] == {"name": "Dark Magician (edited)"}
    overlay_entry = audit.query(entity_type="catalog_overlay")["items"][0]
    assert overlay_entry["correlation_id"] == edit["correlation_id"]


# --------------------------------------------------------------------------- API


@pytest.fixture
def api(tmp_path, monkeypatch, svc):
    import main
    from src.api import auth_routes, common, routes_catalog, routes_db
    from src.services import auth_middleware, banlist_service as banlist_module
    from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter
    from src.services.catalog_printings import PrintingStore
    from src.services.catalog_updates import CatalogUpdates

    key_service = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", key_service)
    monkeypatch.setattr(auth_routes, "api_key_service", key_service)
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=50))
    for module in (common, routes_catalog, routes_db):
        monkeypatch.setattr(module, "ygo_service", svc)
    monkeypatch.setattr(routes_catalog.updates, "catalog_updates", CatalogUpdates(None, svc, PrintingStore(str(tmp_path / "catalog")), lambda: ""))
    monkeypatch.setattr(banlist_module, "BANLIST_DIR", str(tmp_path / "banlists"))
    (tmp_path / "banlists").mkdir()

    client = TestClient(main.app, follow_redirects=False)
    keys = {scope: key_service.create_key(f"{scope}-key", scope).key for scope in ("read", "write", "admin")}
    yield SimpleNamespace(client=client, keys=keys, svc=svc)
    client.close()


def _h(key, **extra):
    return {"Authorization": f"Bearer {key}", **extra}


ADMIN_CALLS = [
    ("PUT", "/api/v1/db/overlay", {"schema_version": 1, "languages": {}}),
    ("POST", "/api/v1/db/refresh", {}),
    ("POST", "/api/v1/db/cards", {"name": "X", "type": "Spell Card"}),
    ("PATCH", "/api/v1/db/cards/1", {"desc": "x"}),
    ("DELETE", "/api/v1/db/cards/1", None),
    ("POST", "/api/v1/db/cards/1/undo", {"changed": {"desc": "x"}, "before": {"desc": "y"}, "corrected": []}),
    ("POST", "/api/v1/db/cards/1/variants", {"set_code": "A-1", "set_rarity": "Common"}),
    ("PATCH", "/api/v1/db/cards/1/variants/v", {"set_rarity": "Common"}),
    ("DELETE", "/api/v1/db/cards/1/variants/v", None),
    ("POST", "/api/v1/db/sets/LOB/rename", {"new_prefix": "X"}),
    ("POST", "/api/v1/db/sets/LOB/rarities", {"rarity": "Common"}),
    ("DELETE", "/api/v1/db/sets/LOB", None),
    ("PATCH", "/api/v1/db/sets/LOB", {"set_name": "x", "name": "y"}),
    ("POST", "/api/v1/db/sets/LOB/picture", None),
    ("PUT", "/api/v1/banlists/TCG", {"cards": {}}),
    ("POST", "/api/v1/banlists/refresh", None),
    ("POST", "/api/v1/db/overlay/migration", None),
    ("POST", "/api/v1/db/overlay/migration/possible-deletions", {"action": "apply"}),
    ("GET", "/api/v1/db/overlay/migration/report", None),
    ("GET", "/api/v1/db/overlay/migration/possible-deletions", None),
    ("GET", "/api/v1/db/overlay/migration/kept", None),
    ("POST", "/api/v1/db/overlay/last-good", None),
    ("POST", "/api/v1/db/overlay/last-good/keep-file", {"lost": 1}),
    ("POST", "/api/v1/db/overlay/last-good/undo", {"kept": "overlay.damaged-20261222-100000-000000.json", "used_at": "x"}),
    ("DELETE", "/api/v1/db/cards/1/edits", None),
    ("POST", "/api/v1/db/edits/ce-0/undo", None),
    ("POST", "/api/v1/db/cards/1/pictures", None),
    ("POST", "/api/v1/db/cards/1/artwork", {"variant_ids": ["v"], "image_id": 1}),
    ("POST", "/api/v1/db/update/check", {"max_requests": 0, "wait": True}),
    ("POST", "/api/v1/db/update/apply", {"dry_run": True}),
    ("POST", "/api/v1/db/update/undo", {}),
    ("POST", "/api/v1/db/duplicates/merge", {"dry_run": True}),
    ("POST", "/api/v1/db/duplicates/undo", {}),
    ("GET", "/api/v1/db/unreleased", None),
    ("POST", "/api/v1/db/unreleased/remove", {"variant_ids": ["v"]}),
]
READ_CALLS = [
    ("GET", "/api/v1/db/overlay"), ("GET", "/api/v1/db/overlay/summary"), ("GET", "/api/v1/db/overlay/baked"), ("GET", "/api/v1/db/overlay/migration"),
    ("GET", "/api/v1/db/edits"), ("GET", "/api/v1/db/cards/1/entry"),
    ("GET", "/api/v1/banlists"), ("GET", "/api/v1/banlists/TCG"),
    ("GET", "/api/v1/db/update"), ("GET", "/api/v1/db/update/items"), ("GET", "/api/v1/db/duplicates"),
]


def _template(path: str) -> str:
    for concrete, template in (("/cards/1", "/cards/{card_id}"), ("/variants/v", "/variants/{variant_id}"),
                               ("/sets/LOB", "/sets/{prefix}"), ("/edits/ce-0", "/edits/{edit_id}"), ("/banlists/TCG", "/banlists/{name}")):
        path = path.replace(concrete, template)
    return path


# Read by tests/test_api_storage_settings_coverage.py: the catalog area's scope table.
CATALOG_SCOPE_TABLE = {(m, _template(p)): "admin" for m, p, _ in ADMIN_CALLS} | {
    (m, _template(p)): "read" for m, p in READ_CALLS}


def test_catalog_scope_table_names_every_catalog_route():
    """R1-09: routes_catalog is an AREA_ROUTERS area; each of its routes is scope-tested here."""
    from src.api import routes_catalog
    from src.api.auth import iter_routes
    from src.api.routes import AREA_ROUTERS

    assert routes_catalog.router in AREA_ROUTERS
    present = {(m, r.path) for r in iter_routes(routes_catalog.router.routes) for m in r.methods}
    assert present == set(CATALOG_SCOPE_TABLE)


def test_catalog_reads_need_only_read_scope(api):
    for method, path in READ_CALLS:
        assert api.client.request(method, path, headers=_h(api.keys["read"])).status_code in (200, 404), path
        assert api.client.request(method, path).status_code == 401


@pytest.mark.parametrize("scope", ["read", "write"])
def test_catalog_changes_need_admin_scope(api, scope):
    for method, path, body in ADMIN_CALLS:
        response = api.client.request(method, path, headers=_h(api.keys[scope]), json=body)
        assert response.status_code == 403, (scope, method, path, response.text)
    # Nothing changed.
    assert _cards(api.svc)[1].desc == "Original text."


def test_read_key_can_read_overlay_and_banlists(api):
    headers = _h(api.keys["read"])
    assert api.client.get("/api/v1/db/overlay", headers=headers).json()["schema_version"] == 1
    assert "en" in api.client.get("/api/v1/db/overlay/summary", headers=headers).json()["languages"]
    assert api.client.get("/api/v1/banlists", headers=headers).json() == []
    assert api.client.get("/api/v1/banlists/Nope", headers=headers).status_code == 404


def test_admin_api_round_trip_survives_refresh(api):
    h = _h(api.keys["admin"], **{"X-OpenYuGi-Source": "mcp"})
    c = api.client
    r = c.patch("/api/v1/db/cards/1", headers=h, json={"desc": "API text", "atk": 3000})
    assert r.status_code == 200 and r.json()["desc"] == "API text"
    assert c.patch("/api/v1/db/cards/1", headers=h, json={"card_sets": []}).status_code == 422
    assert c.patch("/api/v1/db/cards/999", headers=h, json={"desc": "x"}).status_code == 404
    created = c.post("/api/v1/db/cards", headers=h, json={"name": "Agent Card", "type": "Spell Card"})
    assert created.status_code == 201
    cid = created.json()["id"]
    assert c.post("/api/v1/db/cards", headers=h, json={"id": cid, "name": "Dup", "type": "Spell Card"}).status_code == 409
    v = c.post(f"/api/v1/db/cards/{cid}/variants", headers=h, json={"set_code": "AGT-001", "set_rarity": "Common"})
    assert v.status_code == 201
    assert c.post(f"/api/v1/db/cards/{cid}/variants", headers=h,
                  json={"set_code": "AGT-001", "set_rarity": "Common"}).status_code == 409
    sdk = next(s for s in _cards(api.svc)[1].card_sets if s.set_code == "SDK-001")
    assert c.delete(f"/api/v1/db/cards/1/variants/{sdk.variant_id}", headers=h).status_code == 200
    assert c.delete(f"/api/v1/db/cards/1/variants/{sdk.variant_id}", headers=h).status_code == 404
    edited = c.patch(f"/api/v1/db/cards/{cid}/variants/{v.json()['variant_id']}", headers=h,
                     json={"set_rarity": "Secret Rare"})
    assert edited.status_code == 200 and edited.json()["set_rarity"] == "Secret Rare"
    assert c.post("/api/v1/db/sets/LOB/rename", headers=h, json={"new_prefix": "LOB2"}).json()["count"] == 2
    assert c.post("/api/v1/db/sets/NOPE/rename", headers=h, json={"new_prefix": "X"}).status_code == 404
    assert c.post("/api/v1/db/sets/LOB2/rarities", headers=h, json={"rarity": "Starlight Rare"}).json()["count"] == 2
    assert c.delete("/api/v1/db/sets/MRD", headers=h).json()["count"] == 1

    with patch.object(ygo_api.requests, "get", return_value=_Response(API_V1)):
        refreshed = c.post("/api/v1/db/refresh", headers=h, json={"language": "en"})
    assert refreshed.status_code == 200
    _reload(api.svc)
    cards = _cards(api.svc)
    assert cards[1].desc == "API text" and cards[1].atk == 3000
    assert _codes(cards[1]) == [("LOB2-EN001", "Starlight Rare"), ("LOB2-EN001", "Ultra Rare")]
    assert _codes(cards[cid]) == [("AGT-001", "Secret Rare")]
    assert 3 not in cards
    # Recorded as the key, through MCP.
    entries = audit.query(entity_type="card", entity_id="1")["items"]
    assert any(e["actor"]["name"] == "admin-key" and e["source"] == "mcp" for e in entries)


def test_banlist_save_and_read(api):
    h = _h(api.keys["admin"])
    saved = api.client.put("/api/v1/banlists/House", headers=h, json={"cards": {"1": "Forbidden"}, "date": "2026-12-01"})
    assert saved.status_code == 200 and saved.json()["cards"] == {"1": "Forbidden"}
    assert api.client.get("/api/v1/banlists", headers=h).json() == ["House_2026-12-01"]
    assert api.client.get("/api/v1/banlists/House_2026-12-01", headers=h).json()["date"] == "2026-12-01"
    assert api.client.put("/api/v1/banlists/bad$name", headers=h, json={"cards": {}}).status_code == 400


# --------------------------------------------------------------------------- round 2


def _doc(lang_doc=None, version=1):
    return {"schema_version": version, "languages": {} if lang_doc is None else {"en": lang_doc}}


def _card_entry(entry):
    return _doc({"cards": {"1": entry}})


BAD_OVERLAYS = [
    _doc(version=True),
    _card_entry({"variants": {"v": {"op": "delete", "match": "x"}}}),
    _card_entry({"fields": {"atk": {"x": 1}}}),
    _card_entry({"fields": {"atk": "12"}}),
    _card_entry({"variants": {"v": {"op": "edit", "match": {"set_code": "LOB-EN001", "set_rarity": "Ultra Rare"},
                                    "data": {"set_code": 123}}}}),
    _card_entry({"variants": {"v": {"op": "add", "data": {"set_code": "A"}}}}),
    _card_entry({"deleted": "yes"}),
    _card_entry({"surprise": 1}),
    _doc({"set_rules": [{"op": "rename", "old": 1, "new": "X"}]}),
    _doc({"cards": {"5": {"card": {"id": 6, "name": "x", "type": "x", "frameType": "x", "desc": ""}}}}),
]


@pytest.mark.parametrize("doc", BAD_OVERLAYS)
def test_import_rejects_overlays_that_cannot_be_applied(api, tmp_path, doc):
    """R1-01: 400, and overlay.json is left as it was."""
    path = tmp_path / "db" / "overlay.json"
    before = path.read_text()
    response = api.client.put("/api/v1/db/overlay", headers=_h(api.keys["admin"]), json=doc)
    assert response.status_code == 400, response.text
    assert path.read_text() == before
    _reload(api.svc)
    assert len(_cards(api.svc)) == 3


def test_damaged_overlay_file_falls_back_to_last_good_copy_on_load(svc, tmp_path):
    """R1-01: a damaged overlay.json never breaks loading; the last good copy is used."""
    asyncio.run(svc.update_card_fields(1, {"desc": "Kept."}))
    (tmp_path / "db" / "overlay.json").write_text('{"schema_version": 1, "languages": {"en": {"cards": {"1": {"variants": {"v": {"op": "delete", "match": "x"}}}}}}}')
    (tmp_path / "db" / "card_db.json").write_text(json.dumps(API_V1))  # e.g. an old copy restored
    _reload(svc)
    cards = _cards(svc)
    assert cards[1].desc == "Kept." and svc.overlay_error
    assert svc.migration_status("en")["overlay_error"]


def test_refresh_with_a_damaged_overlay_and_no_copy_stops_and_changes_nothing(svc, tmp_path):
    """R1-02: local edits are never dropped silently."""
    asyncio.run(svc.update_card_fields(1, {"desc": "Local text."}))
    db = tmp_path / "db" / "card_db.json"
    before = db.read_bytes()
    (tmp_path / "db" / "overlay.json").write_text('{"schema_version": 1, "languages": {"en": {')
    (tmp_path / "db" / "overlay.last-good.json").unlink()
    with pytest.raises(catalog_overlay.OverlayError):
        svc.test_refresh()
    assert db.read_bytes() == before
    failed = audit.query(entity_type="catalog", action="refresh_failed")["items"]
    assert failed and "cannot be read" in failed[0]["summary"]


def test_the_last_good_copy_takes_the_place_of_a_damaged_file_and_back(api, tmp_path, monkeypatch):
    checked = []
    monkeypatch.setattr("src.services.updates.update_scheduler.run_now", lambda jobs, again: checked.append(jobs))
    h, path = _h(api.keys["admin"]), tmp_path / "db" / "overlay.json"
    post = lambda url, body=None: api.client.post(f"/api/v1/db/overlay/last-good{url}", headers=h, json=body)  # noqa: E731
    status = lambda: api.client.get("/api/v1/db/overlay/migration", headers=h).json()  # noqa: E731
    asyncio.run(api.svc.update_card_fields(1, {"desc": "Kept."}))
    assert "good_copy" not in status() and post("").status_code == 409  # it can be read
    good = json.loads(path.read_text())
    path.write_text('{"schema_version": 1, "languages": {"en"')
    copy = status()["good_copy"]
    assert copy == {"at": good["updated_at"], "missing": 0, "cards": 1, "lost": None}
    used = post("")
    assert used.status_code == 200, used.text
    assert (tmp_path / "db" / used.json()["kept"]).read_text() == '{"schema_version": 1, "languages": {"en"'
    assert json.loads(path.read_text())["languages"] == good["languages"] and not status()["overlay_error"]
    assert checked == [["catalog"]] and _cards(api.svc)[1].desc == "Kept."
    with patch.object(ygo_api.requests, "get", return_value=_Response(API_V1)):
        assert api.client.post("/api/v1/db/refresh", headers=h, json={}).status_code == 200
    assert _cards(api.svc)[1].desc == "Kept."

    assert post("/undo", used.json()).status_code == 200
    assert path.read_text() == '{"schema_version": 1, "languages": {"en"' and status()["overlay_error"]
    assert post("/undo", used.json()).status_code == 409  # not twice
    again = post("").json()
    asyncio.run(api.svc.update_card_fields(1, {"desc": "Later."}))
    refused = post("/undo", again)
    assert refused.status_code == 409 and "since" in refused.json()["detail"]
    assert _cards(api.svc)[1].desc == "Later."
    for name in ("../overlay.json", "card_db.json"):
        assert post("/undo", {"kept": name, "used_at": again["used_at"]}).status_code == 409


def test_a_file_that_came_with_a_backup_has_a_good_copy_as_soon_as_it_is_read(svc, tmp_path):
    asyncio.run(svc.update_card_fields(1, {"desc": "Kept."}))
    good, path = tmp_path / "db" / "overlay.last-good.json", tmp_path / "db" / "overlay.json"
    good.unlink()
    svc.overlay._kept = None  # as after a restart
    svc.overlay.load()
    assert json.loads(good.read_text())["languages"] == json.loads(path.read_text())["languages"]
    changed = path.read_text().replace("Kept.", "By hand.")
    path.write_text(changed)
    svc.overlay.load()
    path.write_text("damaged")
    assert svc.overlay.load_with_fallback()[0]["languages"]["en"]["cards"]["1"]["fields"]["desc"] == "By hand."
    svc.overlay.damage()
    assert "By hand." in good.read_text()  # a damaged file is never copied


def _changed(text, change):
    doc = json.loads(text)
    change(doc)
    return json.dumps(doc)


def _in_en(**values):
    return lambda text: _changed(text, lambda doc: doc["languages"]["en"].update(values))


def _in_card(**values):
    return lambda text: _changed(text, lambda doc: doc["languages"]["en"]["cards"]["1"].update(values))


# How a file with two changed cards can be damaged.
SHAPES = {
    "cut off at the start": lambda text: text[:40], "cut off in the middle": lambda text: text[:len(text) // 2],
    "cut off at the end": lambda text: text.rstrip()[:-1], "empty": lambda text: "", "only spaces": lambda text: " \n",
    "null bytes": lambda text: "\0" * len(text), "not JSON": lambda text: "not json", "twice": lambda text: text + text,
    "not text": lambda text: b"\xff\xfe" + text.encode(), "null": lambda text: "null", "list": lambda text: "[]",
    "empty object": lambda text: "{}", "text": lambda text: '"overlay"',
    "other version": lambda text: text.replace('"schema_version": 1', '"schema_version": 2'),
    "version as text": lambda text: text.replace('"schema_version": 1', '"schema_version": "1"'),
    "no languages": lambda text: '{"schema_version": 1}', "languages null": lambda text: '{"schema_version": 1, "languages": null}',
    "language null": lambda text: '{"schema_version": 1, "languages": {"en": null}}',
    "cards null": _in_en(cards=None), "cards a list": _in_en(cards=[]), "cards misspelt": lambda text: text.replace('"cards"', '"card"'),
    "languages empty": lambda text: '{"schema_version": 1, "languages": {}}',
    "cards empty": _in_en(cards={}), "rules null": _in_en(set_rules=None), "rules an object": _in_en(set_rules={}),
    "card null": lambda text: _changed(text, lambda doc: doc["languages"]["en"]["cards"].update({"1": None})),
    "fields null": _in_card(fields=None), "fields a list": _in_card(fields=[]), "variants a list": _in_card(variants=[]),
    "wrong type in a card": _in_card(fields={"atk": "12"}), "gone": lambda text: None,
}


LOST = ("languages empty", "cards empty")  # it could also be meant


@pytest.mark.parametrize("restarted", [False, True], ids=["read", "restarted"])
@pytest.mark.parametrize("shape", SHAPES)
def test_a_damaged_file_never_reaches_the_good_copy(api, tmp_path, shape, restarted):
    h, path, good = _h(api.keys["admin"]), tmp_path / "db" / "overlay.json", tmp_path / "db" / "overlay.last-good.json"
    for card in (1, 2):
        asyncio.run(api.svc.update_card_fields(card, {"desc": f"Mine {card}."}))
    kept, damaged = good.read_bytes(), SHAPES[shape](path.read_text())
    if damaged is None:
        path.unlink()
    else:
        path.write_bytes(damaged if isinstance(damaged, bytes) else damaged.encode())
    if restarted:
        api.svc.overlay._kept = None
        _reload(api.svc)
    for url in ("/api/v1/db/overlay/migration", "/api/v1/db/overlay/summary", "/api/v1/db/overlay/migration"):
        assert api.client.get(url, headers=h).json()["overlay_error"], url
    assert good.read_bytes() == kept
    assert [_cards(api.svc)[card].desc for card in (1, 2)] == ["Mine 1.", "Mine 2."]
    for answer in (api.client.patch("/api/v1/db/cards/1", headers=h, json={"desc": "x"}), api.client.get("/api/v1/db/duplicates", headers=h),
                   api.client.get("/api/v1/db/edits", headers=h), api.client.get("/api/v1/db/cards/1/entry", headers=h),
                   api.client.get("/api/v1/db/overlay", headers=h)):
        assert answer.status_code == 409 and answer.json()["code"] == "own_changes_damaged", answer.text
        said = "2 of your own changes are missing in " if shape in LOST else "The file with your own catalog changes is damaged."
        assert answer.json()["detail"].startswith(said) and "Error" not in answer.json()["detail"]
    assert good.read_bytes() == kept
    assert api.client.post("/api/v1/db/overlay/last-good", headers=h).status_code == 200
    assert [json.loads(path.read_text())["languages"]["en"]["cards"][card]["fields"]["desc"] for card in "12"] == ["Mine 1.", "Mine 2."]


def _texts(folder):
    """The own card texts in every copy."""
    return [{cid: entry["fields"]["desc"] for cid, entry in json.loads(one.read_text())["languages"].get("en", {}).get("cards", {}).items()}
            for one in sorted(folder.glob("overlay.last-good*.json")) if ".info." not in one.name]


def _lack(*keys):
    def change(doc):
        for key in keys:
            place = doc["languages"]["en"]
            for step in key[:-1]:
                place = place[step]
            del place[key[-1]]
    return change


# How a file that can be read lacks something: how many changes.
SMALLER = {"no cards, one rule left": (3, _lack(["cards"])), "one card": (1, _lack(["cards", "2"])), "one field": (1, _lack(["cards", "3", "fields"])),
           "two cards": (2, _lack(["cards", "2"], ["cards", "3"])), "the rule": (1, _lack(["set_rules", 0]))}


def test_without_internet_and_card_database_the_answer_says_so(api, monkeypatch):
    from src.services import image_sync

    def offline(*_, **__):
        raise ygo_api.requests.ConnectionError("no route to 203.0.113.7")

    async def inputs(*_, **__):
        await api.svc.load_card_database()

    for file in Path(ygo_api.DB_DIR).glob("card_db*"):
        file.unlink()
    api.svc._cards_cache.clear()
    monkeypatch.setattr(ygo_api.requests, "get", offline)
    monkeypatch.setattr(image_sync.sync_job, "load_inputs", inputs)
    ask = lambda method, path, **more: api.client.request(method, f"/api/v1{path}", headers=_h(api.keys["admin"]), **more)  # noqa: E731
    for answer in (ask("GET", "/db/duplicates"), ask("POST", "/db/duplicates/merge", json={"dry_run": True}),
                   ask("POST", "/images/sync", json={"wait": True})):
        assert (answer.status_code, answer.json()["code"]) == (503, "unavailable"), answer.text
        assert "internet" in answer.json()["detail"] and "203.0.113.7" not in answer.text
    assert ask("GET", "/images/sync").json()["status"]["error"] == "No answer"


@pytest.mark.parametrize("way", ["import", "undo"])
def test_taking_over_own_changes_waits_for_every_language(svc, monkeypatch, way):
    asyncio.run(svc.update_card_fields(1, {"desc": "Mine 1."}))
    svc._cards_cache["de"] = []
    doc, order = svc.overlay.load(), []
    replaced = {"import": "save", "undo": "put_damaged_back"}[way]
    monkeypatch.setattr(svc.overlay, replaced, lambda *_, **__: order.append("written"))

    async def main():
        change = svc.import_overlay(doc) if way == "import" else svc.undo_good_overlay("kept", "then")
        async with svc._catalog_write("en"):
            waiting = asyncio.create_task(change, context=contextvars.Context())  # as another request
            await asyncio.sleep(0.2)
            async with svc._catalog_write("en"):  # what a task holds already does not make it wait
                order.append("English done")
        await asyncio.wait_for(waiting, 10)

    asyncio.run(main())
    assert order == ["English done", "written"]


def _partly(api, tmp_path, shape):
    """A renamed set and three changed cards, then the file lacks a part of it."""
    asyncio.run(api.svc.bulk_update_set_prefix("LOB", "LOB2"))
    for card in (1, 2, 3):
        asyncio.run(api.svc.update_card_fields(card, {"desc": f"Mine {card}."}))
    path = tmp_path / "db" / "overlay.json"
    path.write_text(_changed(path.read_text(), SMALLER[shape][1]))
    api.svc.overlay._kept = None  # as after a restart
    _reload(api.svc)
    status = lambda: api.client.get("/api/v1/db/overlay/migration", headers=_h(api.keys["admin"])).json()  # noqa: E731
    return path, tmp_path / "db" / "overlay.last-good.json", status


@pytest.mark.parametrize("shape", SMALLER)
def test_a_partly_damaged_file_is_named_and_ordinary_edits_never_push_the_copy_out(api, tmp_path, shape):
    """V2-01: with one rule left there was no word, and after six edits no copy had the three texts."""
    path, good, status = _partly(api, tmp_path, shape)
    lost, whole, smaller = SMALLER[shape][0], good.read_bytes(), path.read_bytes()
    assert status()["good_copy"]["lost"] == lost and status()["overlay_error"].startswith(f"{lost} of your own changes ")
    h = _h(api.keys["admin"])
    for number in range(8):
        answer = api.client.patch("/api/v1/db/cards/1", headers=h, json={"desc": f"New {number}."})
        assert answer.status_code == 409 and answer.json()["code"] == "own_changes_damaged" and "missing" in answer.json()["detail"]
    with patch.object(ygo_api.requests, "get", return_value=_Response(API_V1)):
        assert api.client.post("/api/v1/db/refresh", headers=h, json={}).status_code in (200, 202)  # with the good copy
    assert good.read_bytes() == whole and path.read_bytes() == smaller
    assert [_cards(api.svc)[card].desc for card in (1, 2, 3)] == ["Mine 1.", "Mine 2.", "Mine 3."]
    assert api.client.post("/api/v1/db/overlay/last-good", headers=h).status_code == 200
    assert json.loads(path.read_text())["languages"] == json.loads(whole)["languages"] and not status()["overlay_error"]
    assert api.client.patch("/api/v1/db/cards/1", headers=h, json={"desc": "New."}).status_code == 200


def test_home_names_the_missing_changes_until_each_decision_and_every_page_hears_of_it(api, tmp_path, monkeypatch):
    """V3-01: only Updates and the card catalog said so."""
    from src.api import routes_home
    from src.web.live import _AREAS

    monkeypatch.setattr(routes_home, "ygo_service", api.svc)
    path, _good, _status = _partly(api, tmp_path, "two cards")
    told, h = [], _h(api.keys["admin"])
    listener = lambda entry: told.append(_AREAS.get(entry["entity_type"]))  # noqa: E731
    audit.add_listener(listener)
    home = lambda: routes_home._own_changes().model_dump()  # noqa: E731
    try:
        for url, body in (("last-good/keep-file", {"lost": 2}), ("last-good", None)):
            assert home() == {"missing": 2, "damaged": False}
            used = api.client.post(f"/api/v1/db/overlay/{url}", headers=h, json=body)
            assert used.status_code == 200 and home() == {"missing": 0, "damaged": False} and "app" in told, url
            told.clear()
            assert api.client.post("/api/v1/db/overlay/last-good/undo", headers=h, json=used.json()).status_code == 200 and "app" in told, url
            told.clear()
    finally:
        audit.remove_listener(listener)
    path.write_text("{")
    assert home() == {"missing": 0, "damaged": True}


def test_a_file_that_somebody_made_smaller_on_purpose_is_kept_after_one_question_with_undo(api, tmp_path):
    path, good, status = _partly(api, tmp_path, "two cards")
    h, whole = _h(api.keys["admin"]), good.read_bytes()
    post = lambda url, body=None, key="admin": api.client.post(f"/api/v1/db/overlay/last-good/{url}", headers=_h(api.keys[key]), json=body)  # noqa: E731
    assert post("keep-file", {"lost": 2}, "write").status_code == 403 and post("keep-file", {"lost": 1}).status_code == 409
    used = post("keep-file", {"lost": 2})
    assert used.status_code == 200, used.text
    assert (tmp_path / "db" / used.json()["kept"]).read_bytes() == whole and not status()["overlay_error"]
    assert [_cards(api.svc)[card].desc for card in (1, 2, 3)] == ["Mine 1.", "Original text.", "Original text."]
    said = audit.query(entity_type="catalog_overlay")["items"][0]
    assert said["summary"] == "File with fewer own card changes kept as it is" and "Mine 2." in json.dumps(said["before"])
    assert post("keep-file", {"lost": 2}).status_code == 409  # not twice

    assert post("undo", used.json()).status_code == 200
    assert good.read_bytes() == whole and status()["good_copy"]["lost"] == 2 and status()["good_copy"]["missing"] == 0
    assert [_cards(api.svc)[card].desc for card in (1, 2, 3)] == ["Mine 1.", "Mine 2.", "Mine 3."]

    again = post("keep-file", {"lost": 2}).json()
    api.svc.overlay._kept = None
    assert not status()["overlay_error"]
    assert api.client.patch("/api/v1/db/cards/2", headers=h, json={"desc": "New."}).status_code == 200
    assert post("undo", again).status_code == 409
    assert _texts(tmp_path / "db")[-1] == {"1": "Mine 1.", "2": "New."} and {"1": "Mine 1.", "2": "Mine 2.", "3": "Mine 3."} in _texts(tmp_path / "db")


def _backup(tmp_path, name="b.zip"):
    from src.services import backup_service

    backup_service.export_bundle(str(tmp_path / "out" / name), str(tmp_path))
    return str(tmp_path / "out" / name)


@pytest.mark.parametrize("mode, here", [("replace", None), ("replace", "own"), ("merge", None), ("merge", "own")])
@pytest.mark.parametrize("how", ["one card", "cut off", "gone"])
def test_a_backup_made_while_own_changes_are_missing_asks_the_same_question_again(api, tmp_path, tmp_path_factory, how, mode, here):
    """V3-02: it had only the smaller file, so the restored data had lost the rest without a word."""
    from src.services import backup_service

    path, good, _status = _partly(api, tmp_path, "one card")
    if how == "cut off":
        path.write_text("{cut")
    elif how == "gone":
        path.unlink()
    api.svc.overlay._kept = None
    said, smaller = api.svc.overlay.damage(), path.read_bytes() if path.exists() else None
    before = {one.name: one.read_bytes() for one in (tmp_path / "db").glob("*.json")}
    bundle = _backup(tmp_path)
    assert {one.name: one.read_bytes() for one in (tmp_path / "db").glob("*.json")} == before  # it only looks
    data = tmp_path_factory.mktemp("new") / "data"
    if here:  # with own changes, which "only add missing files" keeps
        (data / "db").mkdir(parents=True)
        (data / "db" / "overlay.json").write_text(json.dumps(catalog_overlay.empty_overlay()))
        mine = (data / "db" / "overlay.json").read_bytes()
    report = backup_service.restore_bundle(bundle, str(data), mode=mode, convert_legacy=False)
    assert report["verified"] and not (data / "db" / "overlay.missing.json").exists()
    store = catalog_overlay.OverlayStore(lambda: str(data / "db" / "overlay.json"))
    if here and mode == "merge":
        assert (data / "db" / "overlay.json").read_bytes() == mine and store.damage() is None and store.good_copy() == store.load()
        return
    assert (data / "db" / "overlay.last-good.json").read_bytes() == good.read_bytes()
    assert ((data / "db" / "overlay.json").read_bytes() if smaller else None) == smaller and store.damage() == said
    if how == "one card":  # the one choice
        kept = store.keep_smaller(store.smaller().doc)
        assert store.damage() is None and "2" not in store.load()["languages"]["en"]["cards"]
        store.put_damaged_back(kept["kept"], kept["used_at"])
        assert store.damage() == said
    store.put_good_back()  # the other one
    assert store.load()["languages"] == json.loads(good.read_bytes())["languages"] and set(store.load()["languages"]["en"]["cards"]) >= {"1", "2", "3"}
    assert store.open_question() is None


def test_a_backup_has_no_copy_without_a_question_and_a_useless_one_changes_nothing(api, tmp_path, tmp_path_factory):
    import zipfile
    from src.services import backup_service

    _path, _good, _status = _partly(api, tmp_path, "one card")
    asked = _backup(tmp_path, "asked.zip")
    asyncio.run(api.svc.use_good_overlay())
    (tmp_path / "db" / "overlay.missing.json").write_text("left by an earlier version")
    whole = _backup(tmp_path, "whole.zip")
    assert "data/db/overlay.missing.json" in zipfile.ZipFile(asked).namelist() and "data/db/overlay.missing.json" not in zipfile.ZipFile(whole).namelist()
    data = tmp_path_factory.mktemp("new") / "data"
    backup_service.restore_bundle(whole, str(data), convert_legacy=False)
    store = catalog_overlay.OverlayStore(lambda: str(data / "db" / "overlay.json"))
    assert not (data / "db" / "overlay.last-good.json").exists() and store.damage() is None and store.good_copy() == store.load()
    for nonsense in (None, {}, {"good": {"languages": 3}, "info": {}}):
        assert store.take_question(nonsense) is False and store.damage() is None


def test_what_another_device_took_back_is_no_damage_if_the_history_says_so(svc, tmp_path):
    """V2-02: a synchronized folder, copies per device."""
    path, good, info = (tmp_path / "db" / f"overlay{name}.json" for name in ("", ".last-good", ".last-good.info"))
    asyncio.run(svc.update_card_fields(1, {"desc": "Mine."}))
    here = [(one, one.read_bytes()) for one in (good, info)]
    asyncio.run(svc.forget_card_edits(1, "fields"))  # the other device, with a file that says nothing about itself
    catalog_overlay._atomic_write_json(str(path), {k: v for k, v in json.loads(path.read_text()).items() if k != "written"})
    for one, body in here:
        one.write_bytes(body)
    log = [(one, one.read_bytes()) for one in (tmp_path / "audit").glob("*.jsonl")]
    for one, body in log:  # the history has not come yet
        one.write_text("".join(line for line in body.decode().splitlines(True) if json.loads(line)["id"] <= json.loads(here[1][1])["history"]))
    svc.overlay._kept = None
    assert svc.overlay.damage() == "1 of your own changes is missing"
    for one, body in log:
        one.write_bytes(body)
    assert svc.overlay.damage() is None and good.read_bytes() == path.read_bytes()
    path.write_bytes(here[0][1])  # and the other way round
    assert svc.overlay.damage() is None


def test_a_sound_file_is_never_compared_with_an_older_copy(svc, tmp_path):
    """V2-02: everything was taken back, then only the copy is damaged."""
    for text in ("a", "b"):
        asyncio.run(svc.update_card_fields(1, {"desc": text}))
    asyncio.run(svc.forget_card_edits(1, "fields"))
    good = tmp_path / "db" / "overlay.last-good.json"
    for info_there in (True, False):
        good.write_text("cut")
        if not info_there:
            (tmp_path / "db" / "overlay.last-good.info.json").unlink()
        svc.overlay._kept = None
        assert svc.overlay.damage() is None and svc.overlay.load()["languages"]["en"]["cards"] == {}
        assert json.loads(good.read_text())["languages"]["en"]["cards"] == {}


def test_only_the_last_few_former_copies_stay(svc, tmp_path):
    for number in range(9):
        asyncio.run(svc.update_card_fields(1, {"desc": f"Text {number}."}))
    former = sorted((tmp_path / "db").glob("overlay.last-good-*.json"))
    assert [json.loads(one.read_text())["languages"]["en"]["cards"]["1"]["fields"]["desc"] for one in former] == [f"Text {n}." for n in range(3, 8)]
    (tmp_path / "db" / "overlay.last-good.json").write_text("damaged")
    (tmp_path / "db" / "overlay.json").write_text("damaged")
    assert svc.overlay.load_with_fallback()[0]["languages"]["en"]["cards"]["1"]["fields"]["desc"] == "Text 7."


def _refuses(*_):
    raise OSError("no space")


def test_the_last_own_change_can_be_taken_back_even_if_openyugi_stops_then(svc, monkeypatch):
    asyncio.run(svc.update_card_fields(1, {"desc": "Mine."}))
    with monkeypatch.context() as stopped:
        stopped.setattr(svc.overlay, "_write_good", _refuses)
        asyncio.run(svc.forget_card_edits(1, "fields"))
    svc.overlay._kept = None
    assert svc.overlay.damage() is None and svc.overlay.load()["languages"]["en"]["cards"] == {}


def test_the_number_of_changes_that_the_good_copy_lacks(svc, tmp_path, monkeypatch):
    path = tmp_path / "db" / "overlay.json"

    def missing():
        whole = path.read_text()
        path.write_text("damaged")
        found = svc.migration_status()["good_copy"]["missing"]
        path.write_text(whole)
        return found

    asyncio.run(svc.update_card_fields(1, {"desc": "Mine."}))
    monkeypatch.setattr(catalog_overlay, "utc_now", lambda: "2020-01-01T00:00:00.000Z")  # as if the entry came long after it
    asyncio.run(svc.update_card_fields(2, {"desc": "Mine."}))
    assert missing() == 0
    with svc.overlay.lock():  # as the repair of the catalog does it
        doc = svc.overlay.load()
        doc["languages"]["en"]["cards"]["2"]["fields"]["desc"] = "Repaired."
        svc.overlay.save(doc, updated_at=doc["updated_at"])
    assert missing() == 0
    monkeypatch.setattr(svc.overlay, "_write_good", _refuses)
    for number in range(3):
        asyncio.run(svc.update_card_fields(1, {"desc": f"Text {number}."}))
    assert missing() == 3


def test_refresh_api_reports_a_damaged_overlay_without_a_copy(api, tmp_path):
    (tmp_path / "db" / "overlay.last-good.json").unlink(missing_ok=True)
    (tmp_path / "db" / "overlay.json").write_text("not json")
    with patch.object(ygo_api.requests, "get", return_value=_Response(API_V1)):
        response = api.client.post("/api/v1/db/refresh", headers=_h(api.keys["admin"]), json={})
    assert response.status_code == 409 and "overlay" in response.json()["detail"]
    summary = api.client.get("/api/v1/db/overlay/summary", headers=_h(api.keys["read"]))
    assert summary.status_code == 200 and summary.json()["overlay_error"]


def test_variant_conflicts_are_409_in_the_api(api):
    h = _h(api.keys["admin"])
    c = api.client
    star = c.post("/api/v1/db/cards/3/variants", headers=h, json={"set_code": "MRD-EN071", "set_rarity": "Starlight Rare", "image_id": 3})
    assert star.status_code == 201
    common = next(s for s in _cards(api.svc)[3].card_sets if s.set_rarity == "Common")
    clash = c.patch(f"/api/v1/db/cards/3/variants/{common.variant_id}", headers=h, json={"set_rarity": "Starlight Rare"})
    assert clash.status_code == 409 and clash.json()["detail"]["conflicts"][0]["variant_id"] == star.json()["variant_id"]
    c.post("/api/v1/db/cards/1/variants", headers=h, json={"set_code": "LOB2-EN001", "set_rarity": "Ultra Rare", "image_id": 1})
    assert c.post("/api/v1/db/sets/LOB/rename", headers=h, json={"new_prefix": "LOB2"}).status_code == 409


@pytest.mark.parametrize("body", [{"set_code": "   ", "set_rarity": "Common"}, {"set_code": "A-1", "set_rarity": " "}])
def test_blank_set_code_or_rarity_is_rejected(api, body):
    """R1-07"""
    h = _h(api.keys["admin"])
    assert api.client.post("/api/v1/db/cards/1/variants", headers=h, json=body).status_code == 422
    vid = _cards(api.svc)[1].card_sets[0].variant_id
    assert api.client.patch(f"/api/v1/db/cards/1/variants/{vid}", headers=h, json=body).status_code == 422
    assert api.client.post("/api/v1/db/sets/LOB/rarities", headers=h, json={"rarity": "  "}).status_code == 422


def test_cardmarket_url_on_a_renamed_variant_survives_refresh(svc):
    """R1-05: the local copy of a printing wins over the upstream copy."""
    asyncio.run(svc.bulk_update_set_prefix("LOB", "LOB2"))
    variant = next(s for s in _cards(svc)[1].card_sets if s.set_code == "LOB2-EN001")
    assert asyncio.run(svc.set_variant_cardmarket_url(1, variant.variant_id, "https://example.test/cm/1"))
    upstream = json.loads(json.dumps(API_V1))
    upstream[0]["card_sets"][0]["set_price"] = "99"
    svc.test_refresh(upstream)
    _reload(svc)
    after = next(s for s in _cards(svc)[1].card_sets if s.variant_id == variant.variant_id)
    assert after.cardmarket_url == "https://example.test/cm/1" and after.set_code == "LOB2-EN001"
    assert after.set_price == "99"


def test_cardmarket_url_update_waits_for_a_running_refresh(svc):
    """R1-06: the price tool's URL update and a refresh both land."""
    from src.services.pricing_service import pricing_service

    vid = _cards(svc)[2].card_sets[0].variant_id
    upstream = json.loads(json.dumps(API_V1))
    upstream.append(_api_card(77, "Fresh Card", [("SDK-077", "Common", "1")]))

    async def scenario():
        with patch.object(ygo_api.requests, "get", return_value=_Response(upstream)):
            await asyncio.gather(svc.fetch_card_database("en"),
                                 pricing_service._update_cardmarket_url("2", vid, "https://example.test/cm/2", svc))

    asyncio.run(scenario())
    _reload(svc)
    cards = _cards(svc)
    assert 77 in cards
    assert next(s for s in cards[2].card_sets if s.variant_id == vid).cardmarket_url == "https://example.test/cm/2"


def test_forget_card_edits_restores_upstream_at_next_refresh(api):
    h = _h(api.keys["admin"])
    api.client.patch("/api/v1/db/cards/1", headers=h, json={"desc": "Mine"})
    assert api.client.delete("/api/v1/db/cards/1/edits", headers=h).status_code == 200
    assert api.client.delete("/api/v1/db/cards/1/edits", headers=h).status_code == 404
    with patch.object(ygo_api.requests, "get", return_value=_Response(API_V1)):
        assert api.client.post("/api/v1/db/refresh", headers=h, json={}).status_code == 200
    assert _cards(api.svc)[1].desc == "Original text."
    assert api.client.delete("/api/v1/db/cards/1/edits", headers=_h(api.keys["write"])).status_code == 403


def test_blgg_preview_load_and_refresh_preserve_inventory_and_edits(svc):
    bear = _api_card(21501961, "Pair Bear Scare!!", [("BLGG-EN047", "New", "0")])
    printing = bear["card_sets"][0]
    printing.update(variant_id="owner-id", card_image_id=21501961, set_rarity_code="")
    with open(svc._get_db_file(), "w") as f:
        json.dump([bear], f)
    _reload(svc)
    current, = _cards(svc)[21501961].card_sets
    assert (current.variant_id, current.set_rarity, current.set_rarity_code) == (
        "owner-id", "Ultra Rare", "(UR)")
    upstream = _api_card(21501961, "Pair Bear Scare!!", [("BLGG-EN047", "New", "1")])
    svc.test_refresh([upstream])
    _reload(svc)
    refreshed, = _cards(svc)[21501961].card_sets
    assert (refreshed.variant_id, refreshed.set_rarity) == ("owner-id", "Ultra Rare")
    asyncio.run(svc.update_card_variant(21501961, "owner-id", "BLGG-EN047", "Secret Rare", 21501961))
    svc.test_refresh([upstream])
    _reload(svc)
    assert _codes(_cards(svc)[21501961]) == [("BLGG-EN047", "Secret Rare")]


def test_preview_correction_requires_verified_passcode_code_and_placeholder():
    bear = _api_card(21501961, "Preview title", [
        ("BLGG-EN047", "New", "0"), ("BLGG-EN047", "Secret Rare", "1"),
        ("BLGG-EN046", "New", "0"), ("BLGG-DE047", "New", "0")])
    other = _api_card(1, "Pair Bear Scare!!", [("BLGG-EN047", "New", "0")])
    dragunity = _api_card(8039562, "Dragunity Falchion", [("BLGG-EN012", "New", "0")])
    parsed = ygo_api.parse_cards_data([bear, other, dragunity])
    assert [[v.set_rarity for v in c.card_sets] for c in parsed] == [
        ["Ultra Rare", "Secret Rare", "New", "New"], ["New"], ["Ultra Rare"]]
    assert bear["card_sets"][0]["set_rarity"] == "New"


def test_a_card_edit_can_be_taken_back(api):
    h, c = _h(api.keys["admin"]), api.client
    local = lambda: api.svc.get_overlay()["languages"].get("en", {}).get("cards", {}).get("1", {}).get("fields", {})  # noqa: E731
    first = c.patch("/api/v1/db/cards/1", headers=h, json={"desc": "One"}).json()
    second = c.patch("/api/v1/db/cards/1", headers=h, json={"desc": "Two", "atk": 7}).json()
    assert c.patch("/api/v1/db/cards/1", headers=h, json={"desc": "Two"}).json()["undo"] is None
    late = c.post("/api/v1/db/cards/1/undo", headers=h, json=first["undo"])
    assert late.status_code == 409 and "corrected again" in late.json()["detail"]
    back = c.post("/api/v1/db/cards/1/undo", headers=h, json=second["undo"]).json()
    assert back["desc"] == "One" and local() == {"desc": "One"}  # it was a correction before, the attack was not
    assert c.post("/api/v1/db/cards/1/undo", headers=h, json=first["undo"]).json()["desc"] == "Original text."
    assert local() == {} and _cards(api.svc)[1].desc == "Original text."


@pytest.mark.parametrize("method, path, body", [
    ("PATCH", "/api/v1/db/cards/1", {"level": -5}), ("PATCH", "/api/v1/db/cards/1", {"atk": -2}),
    ("PATCH", "/api/v1/db/cards/1", {"def": -2}), ("PATCH", "/api/v1/db/cards/1", {"linkval": 9}),
    ("PATCH", "/api/v1/db/cards/1/variants/v", {"cardmarket_url": "javascript:alert(1)"}),
    ("PATCH", "/api/v1/db/cards/1/variants/v", {"cardmarket_url": "http://www.example.com/a"}),
    ("PATCH", "/api/v1/db/cards/1/variants/v", {"cardmarket_url": "https://user@www.example.com/a"}),
    ("POST", "/api/v1/db/cards", {"name": "X", "type": "Spell Card", "card_images": [{"id": 5, "image_url": "javascript:alert(1)", "image_url_small": ""}]}),
])
def test_impossible_values_and_unsafe_addresses_are_refused(method, path, body):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import routes_catalog
    from src.api.auth import Principal, get_principal

    app = FastAPI()
    app.include_router(routes_catalog.router)
    app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")
    assert TestClient(app).request(method, path, json=body).status_code == 422


@pytest.mark.parametrize("address", [None, "", "https://www.cardmarket.com/en/YuGiOh/Products/Singles/A/B?language=1", "https://example.com"])
def test_ordinary_addresses_pass(address):
    from src.api.routes_catalog import VariantUpdate

    assert VariantUpdate(cardmarket_url=address).cardmarket_url == address


def _second_device(svc, tmp_path, change, history):
    """The good copy of this device is from before ``change``, which another one made. Returns the file and its parts."""
    path, good, info = (tmp_path / "db" / f"overlay{name}.json" for name in ("", ".last-good", ".last-good.info"))
    for card in (1, 2):
        asyncio.run(svc.update_card_fields(card, {"desc": f"Mine {card}."}))
    here = {one: one.read_bytes() for one in (good, info, *(tmp_path / "audit").glob("*.jsonl"))}
    change()
    for one, body in here.items():
        if one.suffix == ".json" or not history:
            one.write_bytes(body)
    svc.overlay._kept = None
    return path, good


def _old_version(svc, monkeypatch, tmp_path, copies=True):
    """How 969e30f7 saves: no checksum, neither in the file nor in the history, and the copy without its notes."""
    def save(doc, *, summary=None, action=None, updated_at=None):
        from src.core import audit_snapshots

        before = audit_snapshots.read_json_document(svc.overlay.path)
        doc = {**doc, "schema_version": 1, "updated_at": catalog_overlay.utc_now()}
        catalog_overlay._atomic_write_json(svc.overlay.path, doc)
        if copies:
            catalog_overlay._atomic_write_json(svc.overlay.last_good_path, doc)
        catalog_overlay.record_overlay_change(before, doc, summary=summary, action=action)

    monkeypatch.setattr(svc.overlay, "save", save)


def test_another_device_without_the_history_is_no_false_alarm(svc, tmp_path):
    """V2-05: the file itself says that it follows the copy, also several changes later."""
    def change():
        for text in ("a", "b"):
            asyncio.run(svc.update_card_fields(3, {"desc": text}))
        asyncio.run(svc.forget_card_edits(1, "fields"))

    path, good = _second_device(svc, tmp_path, change, history=False)
    whole, kept = path.read_text(), good.read_bytes()
    path.write_text(_changed(whole, _lack(["cards", "2"])))  # what lost a part no longer has its checksum
    assert svc.overlay.damage() == "2 of your own changes are missing" and good.read_bytes() == kept
    path.write_text(whole)
    assert svc.overlay.damage() is None and good.read_bytes() == path.read_bytes()


def test_two_devices_that_both_changed_something_are_asked_about(svc, tmp_path):
    asyncio.run(svc.update_card_fields(1, {"desc": "Both have this."}))
    path = tmp_path / "db" / "overlay.json"
    common = path.read_bytes()
    asyncio.run(svc.update_card_fields(2, {"desc": "The other device."}))
    theirs = path.read_bytes()
    path.write_bytes(common)
    svc.overlay.save(json.loads(common) | {"written": None}, summary="here", action="import")
    asyncio.run(svc.update_card_fields(3, {"desc": "Here."}))
    path.write_bytes(theirs)
    svc.overlay._kept = None
    assert svc.overlay.damage() == "1 of your own changes is missing"


@pytest.mark.parametrize("take", ["fields", "set"])
def test_another_device_with_the_old_version_is_no_false_alarm(svc, tmp_path, monkeypatch, take):
    asyncio.run(svc.bulk_update_set_prefix("LOB", "LOB2"))

    def change():
        with monkeypatch.context() as old:
            _old_version(svc, old, tmp_path)
            asyncio.run(svc.forget_card_edits(1, "fields") if take == "fields" else svc.bulk_update_set_prefix("LOB2", "LOB"))

    path, good = _second_device(svc, tmp_path, change, history=True)
    whole, kept = path.read_text(), good.read_bytes()
    path.write_text(_changed(whole, _lack(["cards", "2"])))  # the history says nothing about this one
    assert svc.overlay.damage() and good.read_bytes() == kept
    path.write_text(whole)
    assert svc.overlay.damage() is None and good.read_bytes() == path.read_bytes()


def test_an_old_version_that_could_not_write_its_copy_is_no_false_alarm(svc, tmp_path, monkeypatch):
    asyncio.run(svc.update_card_fields(1, {"desc": "Mine."}))
    (tmp_path / "db" / "overlay.last-good.info.json").unlink()
    with monkeypatch.context() as old:
        _old_version(svc, old, tmp_path, copies=False)
        asyncio.run(svc.forget_card_edits(1, "fields"))
    svc.overlay._kept = None
    assert svc.overlay.damage() is None and svc.overlay.load()["languages"]["en"]["cards"] == {}


def test_external_edits_have_their_own_five_copies_after_restart(svc, tmp_path):
    path = tmp_path / "db" / "overlay.json"
    asyncio.run(svc.update_card_fields(1, {"desc": "Initial"}))
    for number in range(7):
        doc = json.loads(path.read_text())
        doc["languages"]["en"]["cards"]["1"]["fields"]["desc"] = f"By hand {number}"
        path.write_text(json.dumps(doc))
        svc.overlay.load()
    for number in range(7):
        svc.overlay._kept = None
        asyncio.run(svc.update_card_fields(1, {"desc": f"Ordinary {number}"}))
    store = catalog_overlay.OverlayStore(lambda: str(path))
    texts = [store._read_copy(name)["languages"]["en"]["cards"]["1"]["fields"]["desc"] for name in store._former()]
    assert texts == [f"Ordinary {n}" for n in range(5, 0, -1)] + [f"By hand {n}" for n in range(6, 1, -1)]
    for name in [store.last_good_path, *store._former()[:5]]:
        Path(name).write_text("damaged")
    path.write_text("damaged")
    assert store.load_with_fallback()[0]["languages"]["en"]["cards"]["1"]["fields"]["desc"] == "By hand 6"
    undo = store.put_good_back()
    assert store.load()["languages"]["en"]["cards"]["1"]["fields"]["desc"] == "By hand 6"
    store.put_damaged_back(**undo)
    assert path.read_text() == "damaged"


def test_external_edit_is_still_kept_after_an_interrupted_info_write_and_an_unrelated_addition(svc, tmp_path, monkeypatch):
    folder = tmp_path / "db"
    path = folder / "overlay.json"
    asyncio.run(svc.update_card_fields(1, {"desc": "Initial"}))
    doc = json.loads(path.read_text())
    doc["languages"]["en"]["cards"]["1"]["fields"]["desc"] = "My correction"
    doc.pop("written")
    path.write_text(json.dumps(doc))
    with monkeypatch.context() as stopped:
        stopped.setattr(svc.overlay, "_write_info", _refuses)
        svc.overlay.load()
    store = catalog_overlay.OverlayStore(lambda: str(path))
    with store.lock():
        store.save(store.load())  # a normal save of the same content
    asyncio.run(svc.update_card_fields(2, {"desc": "New card"}))
    for number in range(7):
        asyncio.run(svc.update_card_fields(1, {"desc": f"Ordinary {number}"}))
    corrected = [store._read_copy(name) for name in store._former() if name.endswith("-external.json")]
    assert len(corrected) == 1
    assert corrected[0]["languages"] == doc["languages"]


def test_a_stale_checksum_also_identifies_a_hand_edit_on_first_read(svc, tmp_path):
    asyncio.run(svc.update_card_fields(1, {"desc": "Initial"}))
    path = tmp_path / "other" / "overlay.json"
    doc = json.loads((tmp_path / "db" / "overlay.json").read_text())
    doc["languages"]["en"]["cards"]["1"]["fields"]["desc"] = "Edited on another device"
    catalog_overlay._atomic_write_json(str(path), doc)
    store = catalog_overlay.OverlayStore(lambda: str(path))
    for number in range(7):
        store.update("en", lambda language: language["cards"]["1"]["fields"].update(desc=f"Ordinary {number}"))
    assert [store._read_copy(name)["languages"] for name in store._former() if name.endswith("-external.json")] == [doc["languages"]]


@pytest.mark.parametrize("part", ["fields", "all"])
def test_forgetting_what_was_never_changed_writes_nothing(api, svc, part):
    _cards(svc)
    folder = os.path.dirname(svc.overlay.path)
    for name in os.listdir(folder):  # an installation without own changes
        if name.startswith("overlay"):
            os.remove(os.path.join(folder, name))
    before = audit.query(limit=500)["items"]
    r = api.client.delete(f"/api/v1/db/cards/1/edits?part={part}", headers=_h(api.keys["admin"]))
    assert r.status_code == 404
    assert not svc.overlay.exists() and audit.query(limit=500)["items"] == before
