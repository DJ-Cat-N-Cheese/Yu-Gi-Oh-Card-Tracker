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
    assert report["totals"] == {"files": 2, "lines": 7, "converted": 5, "already_present": 0, "superseded": 0,
                                "blank": 1, "invalid": 1}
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


# --------------------------------------------------------------------------- VPS-shaped logs


T0 = 1760000000.0


def _vps_card(i, early):
    card = {"card_id": 4731783 + i, "name": f"Card {i}", "set_code": f"LOB-{'DE' if i % 5 == 0 else 'EN'}{i % 100:03d}",
            "rarity": "Common", "language": "DE" if i % 5 == 0 else "EN", "condition": "Near Mint",
            "first_edition": False, "variant_id": None if i % 3 == 0 else f"v{i}",
            "image_id": 970559819 if i % 7 == 0 else 4731783 + i}
    if not early:  # older lines have no storage_location at all
        card["storage_location"] = None if i % 2 else "Big Bulk Box #4 (Ocean)"
    return card


def _vps_main_log():
    """Main.json.log in the VPS shape: 1,230 lines (BATCH 1025 incl. UPDATE, ADD 99, REMOVE 103,
    SET 3 with quantity 0); the last 6 ids are counter ids around 3.5e15."""
    import random

    rng = random.Random(7)
    actions = ["BATCH"] * 1025 + ["ADD"] * 99 + ["REMOVE"] * 103 + ["SET"] * 3
    rng.shuffle(actions)
    lines = []
    for n, action in enumerate(actions, 1):
        legacy_id = n if n <= 1224 else 3524813260775281 + n
        ts = T0 + n * 37.5
        if action == "BATCH":
            changes = []
            for k in range(rng.randint(1, 4)):
                kind = rng.choice(["ADD", "REMOVE", "UPDATE"])
                change = {"action": kind, "quantity": rng.randint(1, 3), "card_data": _vps_card(n * 10 + k, n < 300)}
                if kind == "UPDATE":
                    change["old_data"] = {**change["card_data"], "condition": "Played", "storage_location": None}
                changes.append(change)
            lines.append({"action": "BATCH", "description": "Bulk Updated 97 stacks", "changes": changes,
                          "type": "batch", "id": legacy_id, "timestamp": ts})
        else:
            lines.append({"action": action, "quantity": 0 if action == "SET" else rng.randint(1, 3),
                          "card_data": _vps_card(n, n < 300), "type": "single", "id": legacy_id, "timestamp": ts})
    return lines


def _vps_scan_log():
    import random

    rng = random.Random(8)
    actions = ["ADD"] * 7982 + ["REMOVE"] * 325 + ["BATCH"] * 53
    rng.shuffle(actions)
    out = []
    for n, action in enumerate(actions, 1):
        ts = T0 + 200000 + n * 3.1
        if action == "BATCH":
            out.append({"action": "BATCH", "description": "Add scanned cards", "type": "batch", "id": n, "timestamp": ts,
                        "changes": [{"action": "ADD", "quantity": 1, "card_data": _vps_card(n, False)}]})
        else:
            out.append({"action": action, "quantity": 1, "card_data": _vps_card(n, False), "type": "single",
                        "id": n, "timestamp": ts})
    return out


def _vps_deck_log(count, start=1770864948.15):
    lines = []
    for n in range(1, count + 1):
        action = ("ADD", "REMOVE", "MOVE")[n % 3]
        card = {"card_id": 35726888 + n, "target_zone": ("main", "extra", "side")[n % 3]}
        if action == "MOVE":
            card["from_zone"] = "main"
        lines.append({"action": action, "quantity": 1, "card_data": card, "type": "single", "id": n,
                      "timestamp": start + n})
    return lines


def _write_log(path, lines):
    _write(path, "".join(json.dumps(line) + "\n" for line in lines))


def _iso(ts):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _native(entity_type, entity_id, ts, n):
    return {"schema_version": 1, "id": f"{int(ts * 1000):013x}-native{n:08d}", "timestamp": _iso(ts),
            "actor": {"kind": "user", "name": "admin", "key_id": None}, "source": "ui", "via": "ui",
            "entity_type": entity_type, "entity_id": entity_id, "action": "update", "summary": "native",
            "reason": None, "operation": None, "correlation_id": None, "before": None, "after": None}


@pytest.fixture
def vps(tmp_path):
    data = tmp_path / "data"
    logs = data / "changelogs"
    _write_log(str(logs / "Main.json.log"), _vps_main_log())
    _write_log(str(logs / "scan_temp.log"), _vps_scan_log())
    _write_log(str(logs / "decks" / "Ojama (theonlyrealTrex).log"), _vps_deck_log(40))
    _write_log(str(logs / "decks" / "main_Blue (x).ydk.log"), _vps_deck_log(7))
    _write(str(logs / "decks" / "main_my Unchained Yubel V1.log"), "")
    return data


def test_vps_shaped_logs_convert_completely_and_idempotently(vps, tmp_path):
    log = AuditLog(str(tmp_path / "audit"))
    report = convert_legacy_history(str(vps), audit_log=log)
    assert report["ok"]
    assert report["totals"] == {"files": 5, "lines": 1230 + 8360 + 40 + 7, "converted": 9637, "already_present": 0,
                                "superseded": 0, "blank": 0, "invalid": 0}
    entries = list(log.iter_entries(newest_first=False))
    assert len({e["id"] for e in entries}) == 9637
    huge = [e for e in entries if (e["metadata"]["legacy"]["id"] or 0) > 10 ** 15]
    assert len(huge) == 6
    again = convert_legacy_history(str(vps), audit_log=log)
    assert again["totals"]["already_present"] == 9637 and again["totals"]["converted"] == 0


def test_changes_already_in_native_history_are_superseded_not_doubled(vps, tmp_path):
    """The VPS after its update to the audit version: the changelog keeps being written
    next to the audit log, so lines from then on are already native history (D1)."""
    log = AuditLog(str(tmp_path / "audit"))
    main = _vps_main_log()
    cutoff = main[999]["timestamp"]  # the audit version went live at line 1000
    adds = [{"action": "ADD", "quantity": 1, "card_data": _vps_card(90000 + k, False), "type": "single",
             "id": 4000000000000000 + k, "timestamp": main[-1]["timestamp"] + 60 * (k + 1)} for k in range(3)]
    _write_log(str(vps / "changelogs" / "Main.json.log"), main + adds)
    deck = _vps_deck_log(7)
    natives = [_native("collection", "Main.json", cutoff, 0)]
    natives += [_native("collection", "Main.json", add["timestamp"], k + 1) for k, add in enumerate(adds)]
    natives.append(_native("deck", "main/Blue (x).ydk", deck[4]["timestamp"], 9))
    log.import_entries(natives)

    report = convert_legacy_history(str(vps), audit_log=log)
    assert report["ok"]
    files = {f["entity_id"]: f for f in report["files"]}
    assert files["Main.json"]["converted"] == 999 and files["Main.json"]["superseded"] == 231 + 3
    assert files["main_Blue (x).ydk"]["converted"] == 4 and files["main_Blue (x).ydk"]["superseded"] == 3
    assert files["scan_temp"]["superseded"] == 0 and files["scan_temp"]["converted"] == 8360  # no native history
    assert files["Ojama (theonlyrealTrex)"]["converted"] == 40

    entries = list(log.iter_entries(newest_first=False))
    for add in adds:
        same = [e for e in entries if e["entity_id"] == "Main.json" and e["timestamp"] == _iso(add["timestamp"])]
        assert len(same) == 1 and same[0]["source"] == "ui"
    assert not [e for e in entries if e["source"] == "legacy" and e["entity_id"] == "Main.json"
                and e["timestamp"] >= _iso(cutoff)]
    again = convert_legacy_history(str(vps), audit_log=log)
    assert again["totals"]["converted"] == 0 and again["ok"]


def test_batch_with_updates_gets_a_delta_and_the_changed_properties(tmp_path):
    data = tmp_path / "data"
    old = {"card_id": 1, "name": "Blue-Eyes", "condition": "Played", "storage_location": None}
    new = {**old, "condition": "Near Mint", "storage_location": "Box A"}
    _write_log(str(data / "changelogs" / "Main.json.log"), [
        {"action": "BATCH", "description": "Bulk Updated 2 stacks", "type": "batch", "id": 1, "timestamp": T0,
         "changes": [{"action": "UPDATE", "quantity": 2, "card_data": new, "old_data": old},
                     {"action": "UPDATE", "quantity": 1, "card_data": {"card_id": 2}},
                     {"action": "ADD", "quantity": 3, "card_data": {"card_id": 3}}]},
    ])
    log = AuditLog(str(tmp_path / "audit"))
    convert_legacy_history(str(data), audit_log=log)
    (entry,) = list(log.iter_entries())
    assert entry["action"] == "bulk_update" and len(entry["after"]["changes"]) == 3
    assert entry["metadata"]["quantity_delta"] == 3
    assert entry["metadata"]["updates"] == [{"card_id": 1, "quantity": 2, "changed": {
        "condition": ["Played", "Near Mint"], "storage_location": [None, "Box A"]}}]


def test_first_change_before_a_debounced_native_save_is_superseded_only_when_it_matches(tmp_path):
    """The changelog line is written at once, the audit entry after the debounced save
    (deck 0.25 s), so the first change after the update is stamped before the cutoff (R2-01)."""
    data = tmp_path / "data"
    deck = _vps_deck_log(10)
    _write_log(str(data / "changelogs" / "decks" / "main_Blue (x).ydk.log"), deck)
    line10 = deck[9]  # card 35726898, the debounced first change
    line9 = deck[8]   # 1 s earlier, a different card the save does not contain
    native = _native("deck", "main/Blue (x).ydk", line10["timestamp"] + 0.25, 1)
    native["before"] = {"main": [35726880], "extra": [], "side": []}
    native["after"] = {"main": [35726880, 35726898], "extra": [], "side": []}
    log = AuditLog(str(tmp_path / "audit"))
    log.import_entries([native])

    report = convert_legacy_history(str(data), audit_log=log)
    (stats,) = report["files"]
    assert report["ok"] and stats["superseded"] == 1 and stats["superseded_in_grace"] == [10]
    assert stats["converted"] == 9  # line 9 is in the window but names another card
    legacy_lines = {e["metadata"]["legacy"]["line"] for e in log.iter_entries() if e["source"] == "legacy"}
    assert 10 not in legacy_lines and 9 in legacy_lines


def test_a_line_in_the_grace_window_without_a_matching_native_entry_is_imported(tmp_path):
    data = tmp_path / "data"
    _write_log(str(data / "changelogs" / "Main.json.log"), [
        {"action": "ADD", "quantity": 1, "card_data": {"card_id": 111}, "type": "single", "id": 1, "timestamp": T0},
    ])
    native = _native("collection", "Main.json", T0 + 2, 1)
    native["after"] = {"cards": {"222|v|Near Mint|EN|unl||": {"quantity": 1}}}
    log = AuditLog(str(tmp_path / "audit"))
    log.import_entries([native])
    report = convert_legacy_history(str(data), audit_log=log)
    assert report["totals"]["converted"] == 1 and report["totals"]["superseded"] == 0


def test_old_set_lines_and_new_set_as_difference_lines_both_convert(tmp_path):
    """Before #604 a quantity set was logged as SET (no previous quantity); since then as the
    ADD/REMOVE of the difference, in the same line format."""
    data = tmp_path / "data"
    card = {"card_id": 89631139, "name": "Blue-Eyes White Dragon", "set_code": "LOB-001", "rarity": "Ultra Rare"}
    _write_log(str(data / "changelogs" / "Main.json.log"), [
        {"action": "SET", "quantity": 0, "card_data": card, "type": "single", "id": 1, "timestamp": T0},
        {"action": "SET", "quantity": 5, "card_data": card, "type": "single", "id": 2, "timestamp": T0 + 1},
        {"action": "ADD", "quantity": 5, "card_data": card, "type": "single", "id": 3, "timestamp": T0 + 2},
        {"action": "REMOVE", "quantity": 3, "card_data": card, "type": "single", "id": 4, "timestamp": T0 + 3},
    ])
    log = AuditLog(str(tmp_path / "audit"))
    report = convert_legacy_history(str(data), audit_log=log)
    assert report["ok"] and report["totals"]["converted"] == 4
    by_line = {e["metadata"]["legacy"]["line"]: e for e in log.iter_entries()}
    assert by_line[1]["metadata"] == {"legacy": by_line[1]["metadata"]["legacy"], "legacy_action": "SET"}
    assert by_line[2]["summary"].startswith("SET 5 Blue-Eyes") and "quantity_delta" not in by_line[2]["metadata"]
    assert by_line[3]["metadata"]["quantity_delta"] == 5 and by_line[4]["metadata"]["quantity_delta"] == -3
