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


def test_edited_database_migrates_fully_with_copy_report_and_status(setup):
    service, db = setup
    original = (db / "card_db.json").read_bytes()
    status, _ = _migrate(service)
    assert status["status"] == "done" and status["report_available"]
    assert (db / "pre_overlay" / "card_db.json").read_bytes() == original

    lang = service.get_overlay()["languages"]["en"]
    cards = lang["cards"]
    assert cards["1"]["fields"] == {"desc": "Owner's corrected text."}
    sdk = generate_variant_id(1, "SDK-001", "Ultra Rare", 1)
    assert cards["1"]["variants"][sdk]["op"] == "delete"
    assert [op["op"] for op in cards["2"]["variants"].values()] == ["edit"]
    assert cards["3"]["variants"]["0b5e-custom-variant"]["op"] == "add"
    assert cards["950000001"]["card"]["name"] == "Homebrew Dragon"
    assert {op["op"] for op in cards["4"]["variants"].values()} == {"delete"}       # deleted before upgrade
    assert "5" not in cards                                                         # new upstream card
    assert "6" not in cards                                                         # new printing, not a deletion

    report = service.migration_report("en")
    assert report["counts"]["field_edits"] == 1 and report["items"]["field_edits"][0]["review"]
    assert report["counts"]["custom_cards"] == 1 and report["counts"]["variant_adds"] == 1
    assert report["counts"]["variant_edits"] == 1 and report["counts"]["variant_deletes"] == 1
    assert report["counts"]["card_deletes"] == 1
    not_applied = {(r["card_id"], r.get("set_code")) for r in report["items"]["not_applied_possible_deletions"]}
    assert (5, None) in not_applied and (6, "NEWS-EN002") in not_applied
    assert report["pre_migration_copy"] == "db/pre_overlay/card_db.json"
    assert status["needs_review"] == report["needs_review"] > 0

    # Everything the owner changed survives the next refresh; new upstream printings appear.
    with patch.object(ygo_api.requests, "get", return_value=_Response(UPSTREAM)):
        asyncio.run(service.fetch_card_database("en"))
    service._cards_cache.clear()
    after = {c.id: c for c in asyncio.run(service.load_card_database("en"))}
    assert after[1].desc == "Owner's corrected text."
    assert _codes(after[1]) == [("LOB-EN001", "Ultra Rare"), ("RA04-EN001", "Secret Rare")]
    assert _codes(after[2]) == [("LOB-EN005", "Ultra Rare"), ("SYE-EN001", "Super Rare")]
    assert ("PRO-EN001", "Ultra Rare") in _codes(after[3])
    assert 950000001 in after and 4 not in after
    assert 5 in after and ("NEWS-EN002", "Common") in _codes(after[6])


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


def test_migration_api_status_and_report_scopes(setup, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from nicegui import run as nicegui_run
    from nicegui.storage import set_storage_secret

    import main
    from src.api import routes_catalog
    from src.services import auth_middleware
    from src.services.api_key_service import ApiKeyService

    service, _ = setup
    set_storage_secret("test-storage-secret-that-is-at-least-32-characters")
    keys = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", keys)
    monkeypatch.setattr(routes_catalog, "ygo_service", service)

    async def threaded(func, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: func(*args, **kwargs))

    monkeypatch.setattr(nicegui_run, "io_bound", threaded, raising=False)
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
        summary = client.get("/api/v1/db/overlay/summary", headers=read).json()
        assert summary["languages"]["en"]["migration"] == "done"
    finally:
        client.close()
