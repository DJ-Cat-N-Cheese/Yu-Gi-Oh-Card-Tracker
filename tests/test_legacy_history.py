"""Legacy changelog conversion into audit history (#572)."""
import json
import os

import pytest

from src.core.audit import AuditLog
from src.services.legacy_history import convert_legacy_history


def _write(path, content, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as handle:
        handle.write(content)


def _collection(cards):
    return json.dumps({"name": "Main", "cards": [
        {"card_id": cid, "name": f"Card {cid}", "variants": [{"variant_id": f"v{cid}", "set_code": "LOB-001",
                                                           "rarity": "Common", "entries": [{"quantity": qty}]}]}
        for cid, qty in cards]})


LEGACY_MAIN = [
    # oldest format: line-number id, float seconds, no type
    {"id": 1, "timestamp": 1700000000.5, "action": "ADD", "quantity": 3,
     "card_data": {"card_id": 1, "name": "Blue-Eyes", "set_code": "LOB-001", "rarity": "Ultra Rare"}},
    # typed single with a clock id
    {"id": 1700000100000000000, "timestamp": 1700000100.0, "action": "REMOVE", "quantity": 1,
     "card_data": {"card_id": 1, "name": "Blue-Eyes"}, "type": "single"},
    # batch
    {"id": 42, "timestamp": 1702000000.0, "action": "BATCH", "description": "Moved Blue-Eyes", "type": "batch",
     "changes": [{"action": "REMOVE", "quantity": 1, "card_data": {"card_id": 1}},
                 {"action": "ADD", "quantity": 1, "card_data": {"card_id": 1, "storage_location": "Box A"}}]},
    # current undo marker
    {"id": 43, "timestamp": 1702000001.0, "action": "UNDO", "type": "undo", "undoes": 42},
]


@pytest.fixture
def instance(tmp_path):
    data = tmp_path / "data"
    _write(str(data / "collections" / "Main.json"), "{}")
    _write(str(data / "collections" / "storage" / "box.jpg"), b"\xff\xd8photo", "wb")
    _write(str(data / "decks" / "Folder" / "Blue.ydk"), "#main\n1\n1\n")
    _write(str(data / "decks" / ".deck_library.json"), json.dumps({"decks": {"Folder/Blue.ydk": {"favorite": True}}}))
    _write(str(data / "db" / "card_db.json"), json.dumps([{"id": 1, "name": "Blue-Eyes"}]))
    _write(str(data / "db" / "overlay.json"), json.dumps({"languages": {"en": {"migrated_at": "2026-12-01"}}}))
    _write(str(data / "db" / "overlay.last-good.json"), "{}")
    _write(str(data / "db" / "pre_overlay" / "card_db.json"), "[]")
    _write(str(data / "prices" / "daily_card_pricing.json"), json.dumps({"1": {"v1": {"cardmarket": {"2026-12-01": 1.5}}}}))
    _write(str(data / "banlists" / "TCG.json"), "{}")
    _write(str(data / "images" / "1.jpg"), b"\xff\xd8image", "wb")
    _write(str(data / "audit" / "2026-12.jsonl"), json.dumps({"id": "x", "timestamp": "2026-12-01T00:00:00.000Z"}) + "\n")
    _write(str(data / "changelogs" / "Main.json.log"),
           "\n".join(json.dumps(line) for line in LEGACY_MAIN) + "\n\nnot json\n")
    _write(str(data / "changelogs" / "decks" / "Blue.ydk.log"),
           json.dumps({"id": 7, "timestamp": 1701000000, "action": "MOVE", "quantity": 1,
                       "card_data": {"card_id": 1, "target_zone": "side", "from_zone": "main"}, "type": "single"}) + "\n")
    # secrets and local-only state
    _write(str(data / ".storage_secret"), "S" * 64)
    _write(str(data / "api_keys.json"), json.dumps([{"id": "k", "hash": "h", "salt": "s"}]))
    _write(str(data / ".api_keys.json.lock"), "")
    _write(str(data / ".nicegui" / "storage-user-x.json"), "{}")
    _write(str(data / "config.json"), json.dumps({"auth_password_hash": "secret-hash"}))
    _write(str(data / "backups" / "old.zip"), "old")
    return data


def test_legacy_changelogs_convert_once_with_every_line_accounted_for(instance, tmp_path):
    log = AuditLog(str(tmp_path / "audit"))
    original = (instance / "changelogs" / "Main.json.log").read_bytes()
    report = convert_legacy_history(str(instance), audit_log=log)
    assert report["ok"]
    assert report["totals"] == {"files": 2, "lines": 7, "converted": 5, "already_present": 0, "blank": 1, "invalid": 1}
    main = next(f for f in report["files"] if f["entity_id"] == "Main.json")
    assert main["invalid"] == [{"line": 6, "reason": main["invalid"][0]["reason"]}]

    entries = list(log.iter_entries(newest_first=False))
    assert {e["source"] for e in entries} == {"legacy"}
    by_line = {e["metadata"]["legacy"]["line"]: e for e in entries if e["entity_id"] == "Main.json"}
    assert by_line[1]["timestamp"] == "2023-11-14T22:13:20.500Z"
    assert by_line[1]["metadata"]["quantity_delta"] == 3 and by_line[2]["metadata"]["quantity_delta"] == -1
    assert by_line[3]["action"] == "bulk_update" and by_line[3]["metadata"]["changes"] == 2
    assert by_line[4]["action"] == "undo" and by_line[4]["before"]["description"] == "Moved Blue-Eyes"
    assert len({e["correlation_id"] for e in entries}) == 2  # one per legacy file
    deck = next(e for e in entries if e["entity_type"] == "deck")
    assert deck["entity_id"] == "Blue.ydk" and "main → side" in deck["summary"]
    # Entries land in the month file of their own timestamp.
    assert sorted(os.listdir(tmp_path / "audit")) == ["2023-11.jsonl", "2023-12.jsonl", "legacy_import_report.json"]

    again = convert_legacy_history(str(instance), audit_log=log)
    assert again["totals"]["converted"] == 0 and again["totals"]["already_present"] == 5 and again["ok"]
    assert len(list(log.iter_entries())) == 5
    assert (instance / "changelogs" / "Main.json.log").read_bytes() == original


def test_legacy_dry_run_writes_nothing(instance, tmp_path):
    log = AuditLog(str(tmp_path / "audit"))
    report = convert_legacy_history(str(instance), audit_log=log, dry_run=True)
    assert report["totals"]["converted"] == 5 and report["dry_run"]
    assert not (tmp_path / "audit").exists() or not os.listdir(tmp_path / "audit")
