"""R1-04 / D1: an edited card database is migrated into the overlay without losing anything."""

import asyncio
import json
from unittest.mock import patch

import pytest

import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.core.utils import generate_variant_id

SETS = {code: {"name": code, "code": code, "date": date} for code, date in {
    "LOB": "2002-03-08", "SDK": "2002-03-29", "MRD": "2002-06-26", "SYE": "2002-10-20",
    "PSV": "2002-10-20", "RA04": "2026-11-01", "NEWS": "2026-12-15",
}.items()}


def _card(card_id, name, sets, desc="Upstream text."):
    return {
        "id": card_id, "name": name, "type": "Normal Monster", "frameType": "normal", "desc": desc,
        "card_images": [{"id": card_id, "image_url": "u", "image_url_small": "s"}],
        "card_sets": [{"set_name": code.split("-")[0], "set_code": code, "set_rarity": rarity, "set_price": "1"}
                      for code, rarity in sets],
    }


UPSTREAM = [
    _card(1, "Blue-Eyes", [("LOB-EN001", "Ultra Rare"), ("SDK-001", "Ultra Rare"), ("RA04-EN001", "Secret Rare")]),
    _card(2, "Dark Magician", [("LOB-EN005", "Ultra Rare"), ("SYE-001", "Super Rare")]),
    _card(3, "Kuriboh", [("MRD-EN071", "Common")]),
    _card(4, "Old Card", [("PSV-EN001", "Common")]),           # deleted locally before the upgrade
    _card(5, "Brand New", [("NEWS-EN001", "Common")]),         # released after the local DB was refreshed
    _card(6, "Celtic Guardian", [("LOB-EN007", "Common"), ("NEWS-EN002", "Common")]),
]


def _with_ids(card):
    for s in card["card_sets"]:
        s["card_image_id"] = card["id"]
        s["variant_id"] = generate_variant_id(card["id"], s["set_code"], s["set_rarity"], card["id"])
    return card


def _local_db():
    """The owner's database as an old version left it: refreshed in Nov 2026, then edited."""
    local = [_with_ids(json.loads(json.dumps(c))) for c in UPSTREAM if c["id"] not in (4, 5)]
    by_id = {c["id"]: c for c in local}
    by_id[1]["desc"] = "Owner's corrected text."                                   # text edit
    by_id[1]["card_sets"] = [s for s in by_id[1]["card_sets"] if s["set_code"] != "SDK-001"]  # variant deleted
    by_id[2]["card_sets"][1]["set_code"] = "SYE-EN001"                              # variant edited
    by_id[3]["card_sets"].append({"set_name": "Promo", "set_code": "PRO-EN001", "set_rarity": "Ultra Rare",
                                  "card_image_id": 3, "variant_id": "0b5e-custom-variant"})  # added variant
    by_id[6]["card_sets"] = [s for s in by_id[6]["card_sets"] if not s["set_code"].startswith("NEWS")]
    local.append({"id": 950000001, "name": "Homebrew Dragon", "type": "Normal Monster", "frameType": "normal",
                  "desc": "Mine.", "card_images": [],
                  "card_sets": [{"set_name": "Home", "set_code": "HOME-001", "set_rarity": "Common",
                                 "variant_id": "home-1"}]})                         # custom card
    return local


class _Response:
    status_code = 200

    def __init__(self, cards):
        self._cards = cards

    def json(self):
        return {"data": json.loads(json.dumps(self._cards))}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(ygo_api, "SETS_FILE", str(tmp_path / "db" / "sets.json"))
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "card_db.json").write_text(json.dumps(_local_db()))
    service = ygo_api.YugiohService()
    service._sets_cache = dict(SETS)
    yield service, tmp_path / "db"
    audit.set_directory(None)


def _migrate(service, upstream=UPSTREAM):
    with patch.object(ygo_api.requests, "get", return_value=_Response(upstream)) as get:
        result = asyncio.run(service.migrate_language("en"))
    return result, get


def _codes(card):
    return sorted((s.set_code, s.set_rarity) for s in card.card_sets)


def _refresh(service, upstream=UPSTREAM):
    with patch.object(ygo_api.requests, "get", return_value=_Response(upstream)):
        asyncio.run(service.fetch_card_database("en"))
    service._cards_cache.clear()
    return {c.id: c for c in asyncio.run(service.load_card_database("en"))}


def _delete_ops(service):
    cards = service.get_overlay()["languages"]["en"]["cards"]
    return {(cid, vid) for cid, entry in cards.items()
            for vid, op in (entry.get("variants") or {}).items() if op["op"] == "delete"}


def test_edited_database_migrates_fully_with_copy_report_and_status(setup):
    service, db = setup
    original = (db / "card_db.json").read_bytes()
    status, _ = _migrate(service)
    assert status["status"] == "done" and status["report_available"]
    assert (db / "pre_overlay" / "card_db.json").read_bytes() == original

    lang = service.get_overlay()["languages"]["en"]
    cards = lang["cards"]
    assert cards["1"]["fields"] == {"desc": "Owner's corrected text."}
    assert [op["op"] for op in cards["2"]["variants"].values()] == ["edit"]
    assert cards["3"]["variants"]["0b5e-custom-variant"]["op"] == "add"
    assert cards["950000001"]["card"]["name"] == "Homebrew Dragon"
    assert _delete_ops(service) == set()  # D2: deletions are never applied by the migration

    report = service.migration_report("en")
    assert report["counts"]["field_edits"] == 1 and report["items"]["field_edits"][0]["review"]
    assert report["counts"]["custom_cards"] == 1 and report["counts"]["variant_adds"] == 1
    assert report["counts"]["variant_edits"] == 1
    possible = {row["id"]: row for row in report["items"]["possible_deletions"]}
    sdk = generate_variant_id(1, "SDK-001", "Ultra Rare", 1)
    assert set(possible) == {f"v:1:{sdk}", "c:4", "c:5", f"v:6:{generate_variant_id(6, 'NEWS-EN002', 'Common', 6)}"}
    assert all(row["state"] == "pending" and row["reason"] for row in possible.values())
    assert possible[f"v:1:{sdk}"]["set_date"] == "2002-03-29"
    assert report["pre_migration_copy"] == "db/pre_overlay/card_db.json"
    assert status["needs_review"] == 5 and status["review"] == {"field_edits": 1, "possible_deletions": 4, "total": 5}

    # Everything the owner changed survives the next refresh; nothing upstream is hidden.
    after = _refresh(service)
    assert after[1].desc == "Owner's corrected text."
    assert _codes(after[1]) == [("LOB-EN001", "Ultra Rare"), ("RA04-EN001", "Secret Rare"), ("SDK-001", "Ultra Rare")]
    assert _codes(after[2]) == [("LOB-EN005", "Ultra Rare"), ("SYE-EN001", "Super Rare")]
    assert ("PRO-EN001", "Ultra Rare") in _codes(after[3])
    assert {950000001, 4, 5} <= set(after) and ("NEWS-EN002", "Common") in _codes(after[6])

    # The owner applies the two real deletions: exactly those are hidden, also after a refresh.
    result = asyncio.run(service.resolve_possible_deletions([f"v:1:{sdk}", "c:4"], "apply", "en"))
    assert result["changed"] == 2
    for cards_now in (_refresh(service), {c.id: c for c in asyncio.run(service.load_card_database("en"))}):
        assert _codes(cards_now[1]) == [("LOB-EN001", "Ultra Rare"), ("RA04-EN001", "Secret Rare")]
        assert 4 not in cards_now and 5 in cards_now
    assert service.migration_status("en")["review"]["possible_deletions"] == 2
    asyncio.run(service.resolve_possible_deletions(["c:5"], "dismiss", "en"))
    assert service.migration_status("en")["review"]["possible_deletions"] == 1

    # Bulk undo puts the applied ones back at once (no refresh needed) and reopens nothing else.
    applied = [r["id"] for r in service.migration_report("en")["items"]["possible_deletions"] if r["state"] == "applied"]
    asyncio.run(service.resolve_possible_deletions(applied, "undo", "en"))
    service._cards_cache.clear()
    restored = {c.id: c for c in asyncio.run(service.load_card_database("en"))}
    assert ("SDK-001", "Ultra Rare") in _codes(restored[1]) and _codes(restored[4]) == [("PSV-EN001", "Common")]
    assert _delete_ops(service) == set()
    states = {r["id"]: r["state"] for r in service.migration_report("en")["items"]["possible_deletions"]}
    assert states["c:5"] == "dismissed" and states["c:4"] == "pending"
    history = audit.query(entity_type="catalog_overlay")["items"]
    assert any("possible deletions" in (e.get("summary") or "") for e in history)


def test_stale_database_with_an_announced_set_hides_nothing(setup, tmp_path):
    """Reviewer's R2-01 case: the local file is weeks old but already lists a future set,
    so a date cutoff would tombstone every newer printing. D2: nothing is hidden."""
    service, db = setup
    service._sets_cache.update({code: {"name": code, "code": code, "date": date} for code, date in {
        "MAMO": "2026-09-04", "UP02": "2026-11-05", "FUT": "2027-03-19"}.items()})
    upstream = json.loads(json.dumps(UPSTREAM))
    for n in range(40):  # newly revealed cards, not in the stale file
        upstream.append(_card(1000 + n, f"Revealed {n}", [(f"MAMO-EN{n:03d}", "Common")]))
    for card in upstream[:3]:  # new printings of old cards
        card["card_sets"].append({"set_name": "UP02", "set_code": f"UP02-EN{card['id']:03d}",
                                  "set_rarity": "Ultra Rare", "set_price": "1"})
    upstream.append(_card(2000, "Announced", [("FUT-EN001", "Secret Rare")]))
    local = _local_db() + [_with_ids(_card(2000, "Announced", [("FUT-EN001", "Secret Rare")]))]
    (db / "card_db.json").write_text(json.dumps(local))

    _migrate(service, upstream)
    assert _delete_ops(service) == set()
    report = service.migration_report("en")
    assert report["local_latest_set_date"] == "2027-03-19"
    assert report["counts"]["possible_deletions"] >= 40 + 3
    after = _refresh(service, upstream)
    for card in upstream:
        if card["id"] == 4:
            continue
        assert card["id"] in after
        expected = {s["set_code"] for s in card["card_sets"]} - {"SYE-001"}  # the owner's edit to SYE-EN001
        assert expected <= {s.set_code for s in after[card["id"]].card_sets}


def test_possible_deletion_actions_validate_ids_and_states(setup):
    service, _ = setup
    _migrate(service)
    with pytest.raises(KeyError):
        asyncio.run(service.resolve_possible_deletions(["v:nope"], "apply", "en"))
    with pytest.raises(ValueError):
        asyncio.run(service.resolve_possible_deletions(None, "explode", "en"))
    assert asyncio.run(service.resolve_possible_deletions(None, "undo", "en"))["changed"] == 0  # nothing applied
    assert asyncio.run(service.resolve_possible_deletions(None, "dismiss", "en"))["changed"] == 4
    dismissed = audit.query(entity_type="catalog_overlay", action="possible_deletions_dismiss")["items"]
    assert dismissed and dismissed[0]["metadata"]["count"] == 4  # R3-01: a dismissal is in the history
    assert asyncio.run(service.resolve_possible_deletions(None, "apply", "en"))["changed"] == 4
    assert asyncio.run(service.resolve_possible_deletions(None, "undo", "en"))["changed"] == 4


def test_forgetting_a_migrated_text_edit_updates_the_review_count(setup):
    """R2-03"""
    service, _ = setup
    status, _ = _migrate(service)
    assert status["review"]["field_edits"] == 1
    asyncio.run(service.forget_card_edits(1, "fields", "en"))
    assert service.migration_status("en")["review"]["field_edits"] == 0


def test_forget_edits_keeps_custom_cards_and_can_target_one_variant(setup):
    """R2-04: a custom card never drops out of the overlay; one variant can be undone alone."""
    service, _ = setup
    _migrate(service)
    for part in ("fields", "variants", "all"):
        with pytest.raises(ValueError, match="custom card"):
            asyncio.run(service.forget_card_edits(950000001, part, "en"))
    assert "card" in service.get_overlay()["languages"]["en"]["cards"]["950000001"]
    asyncio.run(service.resolve_possible_deletions(None, "apply", "en"))
    sdk = generate_variant_id(1, "SDK-001", "Ultra Rare", 1)
    entry_before = service.get_overlay()["languages"]["en"]["cards"]["1"]
    assert sdk in entry_before["variants"] and entry_before["fields"]
    assert asyncio.run(service.forget_card_edits(1, "variants", "en", variant_id=sdk))
    entry = service.get_overlay()["languages"]["en"]["cards"]["1"]
    assert sdk not in (entry.get("variants") or {}) and entry["fields"]
    assert not asyncio.run(service.forget_card_edits(1, "variants", "en", variant_id=sdk))


def test_running_the_migration_twice_is_a_no_op(setup):
    service, db = setup
    _migrate(service)
    overlay = (db / "overlay.json").read_text()
    report = (db / "pre_overlay" / "migration_report_en.json").read_text()
    (db / "card_db.json").write_text("[]")  # the copy must never be overwritten
    status, get = _migrate(service)
    assert status["status"] == "done" and not get.called
    assert (db / "overlay.json").read_text() == overlay
    assert (db / "pre_overlay" / "migration_report_en.json").read_text() == report
    assert json.loads((db / "pre_overlay" / "card_db.json").read_text()) == _local_db()


def test_offline_defers_keeps_the_copy_and_writes_no_partial_overlay(setup):
    service, db = setup
    with patch.object(ygo_api.requests, "get", side_effect=OSError("network down")):
        with pytest.raises(ygo_api.CatalogMigrationDeferred):
            asyncio.run(service.migrate_language("en"))
    assert (db / "pre_overlay" / "card_db.json").exists()
    status = service.migration_status("en")
    assert status["status"] == "deferred" and status["attempts"] == 1 and "network down" in status["last_error"]
    assert service.get_overlay()["languages"]["en"]["cards"] == {}
    # Back online: the retry completes it.
    status, _ = _migrate(service)
    assert status["status"] == "done" and status["attempts"] == 2


def test_startup_worker_retries_until_upstream_is_reachable(setup, monkeypatch):
    service, _ = setup
    monkeypatch.setattr(service, "MIGRATION_RETRY_SECONDS", 0)
    responses = [OSError("offline"), _Response(UPSTREAM)]

    def fake_get(*args, **kwargs):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def scenario():
        with patch.object(ygo_api.requests, "get", side_effect=fake_get):
            await service.start_overlay_migration()
            await asyncio.gather(*service._migration_tasks.values())

    asyncio.run(scenario())
    assert service.migration_status("en")["status"] == "done"
    entry = audit.query(entity_type="catalog_overlay")["items"][0]
    assert entry["actor"]["kind"] == "system" and entry["actor"]["name"] == "overlay-migration"  # R2-05


def test_migration_api_status_and_report_scopes(setup, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import main
    from src.api import routes_catalog
    from src.services import auth_middleware
    from src.services.api_key_service import ApiKeyService

    service, _ = setup
    keys = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", keys)
    monkeypatch.setattr(routes_catalog, "ygo_service", service)

    read = {"Authorization": f"Bearer {keys.create_key('r', 'read').key}"}
    admin = {"Authorization": f"Bearer {keys.create_key('a', 'admin').key}"}
    client = TestClient(main.app, follow_redirects=False)  # no startup hooks
    try:
        assert client.get("/api/v1/db/overlay/migration", headers=read).json()["status"] == "pending"
        assert client.post("/api/v1/db/overlay/migration", headers=read).status_code == 403
        with patch.object(ygo_api.requests, "get", side_effect=OSError("down")):
            assert client.post("/api/v1/db/overlay/migration", headers=admin).status_code == 503
        with patch.object(ygo_api.requests, "get", return_value=_Response(UPSTREAM)):
            assert client.post("/api/v1/db/overlay/migration", headers=admin).json()["status"] == "done"
        assert client.get("/api/v1/db/overlay/migration/report", headers=read).status_code == 403
        assert client.get("/api/v1/db/overlay/migration/report", headers=admin).json()["counts"]["custom_cards"] == 1
        assert client.get("/api/v1/db/overlay/migration/kept", headers=read).status_code == 403
        kept = client.get("/api/v1/db/overlay/migration/kept", headers=admin).json()["items"]
        mine = next(one for one in kept if one["kind"] == "field_edits")
        assert {one["kind"] for one in kept} >= {"field_edits", "custom_cards"} and mine["is_kept"] and mine["fields"][0]["mine"] != mine["fields"][0]["source"]
        assert client.delete(f"/api/v1/db/cards/{mine['card_id']}/edits", headers=admin).status_code == 200
        kept = client.get("/api/v1/db/overlay/migration/kept", headers=admin).json()["items"]
        assert not next(one for one in kept if (one["kind"], one["card_id"]) == ("field_edits", mine["card_id"]))["is_kept"]
        path = "/api/v1/db/overlay/migration/possible-deletions"
        assert client.post(path, headers=read, json={"action": "apply"}).status_code == 403
        assert client.post(path, headers=admin, json={"action": "apply", "ids": ["x"]}).status_code == 404
        assert client.post(path, headers=admin, json={"action": "apply", "ids": ["c:4"]}).json()["changed"] == 1
        assert client.post(path, headers=admin, json={"action": "undo"}).json()["ids"] == ["c:4"]
        assert client.delete("/api/v1/db/cards/950000001/edits", headers=admin).status_code == 400
        summary = client.get("/api/v1/db/overlay/summary", headers=read).json()
        assert summary["languages"]["en"]["migration"] == "done"
    finally:
        client.close()
