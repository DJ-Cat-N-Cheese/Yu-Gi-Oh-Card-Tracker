"""Audit history: coverage of every mutating path, undo, durability, query and API."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import common, routes, routes_collections
from src.core import audit as audit_module
from src.core.actor_context import Actor, acting_as
from src.core.audit import AuditLog, audit
from src.core.changelog_manager import ChangelogManager
from src.core.config import ConfigManager
from src.core.models import ApiCard, ApiCardImage, ApiCardSet, Collection, Deck
from src.core.persistence import PersistenceManager
from src.services.collection_editor import CollectionEditor
from src.services.deck_library import DeckLibraryService
from src.services.pricing_service import PricingService
from src.services.storage import StorageService


def _card(card_id: int = 1, name: str = "Blue-Eyes White Dragon") -> ApiCard:
    return ApiCard(
        id=card_id,
        name=name,
        type="Normal Monster",
        frameType="normal",
        desc="Legendary dragon.",
        card_images=[ApiCardImage(id=card_id, image_url="https://example.test/c.jpg",
                                  image_url_small="https://example.test/s.jpg")],
        card_sets=[ApiCardSet(set_name="Legend", set_code="LOB-001", set_rarity="Ultra Rare",
                              card_image_id=card_id)],
    )


OWNER = "owner-test"


@pytest.fixture(autouse=True)
def configured_owner(monkeypatch):
    from src.core.config import config_manager

    monkeypatch.setattr(config_manager, "get_auth_username", lambda: OWNER)


@pytest.fixture
def audit_dir(tmp_path):
    directory = tmp_path / "audit"
    audit.set_directory(str(directory))
    yield directory
    audit.set_directory(None)


@pytest.fixture
def pm(tmp_path, audit_dir):
    return PersistenceManager(data_dir=str(tmp_path / "collections"), decks_dir=str(tmp_path / "decks"))


def _all_entries() -> List[Dict[str, Any]]:
    return list(audit.iter_entries(newest_first=False))


def _add(collection: Collection, qty: int = 1, storage: str | None = None) -> None:
    assert CollectionEditor.apply_change(
        collection=collection, api_card=_card(), set_code="LOB-001", rarity="Ultra Rare",
        language="EN", quantity=qty, condition="Near Mint", first_edition=False,
        mode="ADD", storage_location=storage,
    )


# --------------------------------------------------------------------------- coverage table


def _scenarios(tmp_path, pm: PersistenceManager, monkeypatch) -> Dict[str, Callable[[], None]]:
    """Each mutating service operation, set up so it performs a real change."""
    storage_service = StorageService.__new__(StorageService)
    library = DeckLibraryService(pm)

    def collection_with_card() -> Collection:
        col = Collection(name="Main")
        _add(col, 2)
        pm.save_collection(col, "main.json")
        return pm.load_collection("main.json")

    def card_add():
        col = collection_with_card()
        _add(col, 1)
        pm.save_collection(col, "main.json")

    def card_remove():
        col = collection_with_card()
        _add(col, -1)
        pm.save_collection(col, "main.json")

    def storage_create():
        col = collection_with_card()
        assert storage_service.add_storage(col, "Binder A", "Binder")
        pm.save_collection(col, "main.json")

    def storage_update():
        col = collection_with_card()
        storage_service.add_storage(col, "Binder A", "Binder")
        pm.save_collection(col, "main.json")
        col = pm.load_collection("main.json")
        assert storage_service.update_storage(col, "Binder A", "Binder A", "Binder", "Holos", None, None)
        pm.save_collection(col, "main.json")

    def storage_delete():
        col = collection_with_card()
        storage_service.add_storage(col, "Binder A", "Binder")
        pm.save_collection(col, "main.json")
        col = pm.load_collection("main.json")
        storage_service.delete_storage(col, "Binder A")
        pm.save_collection(col, "main.json")

    def storage_move():
        col = collection_with_card()
        assert CollectionEditor.move_card(
            collection=col, api_card=_card(), set_code="LOB-001", rarity="Ultra Rare", language="EN",
            condition="Near Mint", first_edition=False, from_storage=None, to_storage="Box B", quantity=1,
        )
        pm.save_collection(col, "main.json")

    def deck_update():
        pm.save_deck(Deck(name="D", main=[1, 2]), "d.ydk")
        pm.save_deck(Deck(name="D", main=[1, 2, 3]), "d.ydk")

    def deck_favorite():
        pm.save_deck(Deck(name="D", main=[1]), "d.ydk")
        library.toggle_favorite("d.ydk")

    def deck_tags():
        pm.save_deck(Deck(name="D", main=[1]), "d.ydk")
        library.set_tags("d.ydk", ["meta"])

    def folder_style():
        pm.create_deck_group("Tournament")
        library.set_folder_style("Tournament", color="red")

    def catalog_edit():
        import src.services.ygo_api as ygo_api

        monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
        service = ygo_api.YugiohService.__new__(ygo_api.YugiohService)
        service.__init__()
        asyncio.run(service.save_card_database([_card(1), _card(2, "Dark Magician")]))
        edited = _card(2, "Dark Magician (edited)")
        asyncio.run(service.save_card_database([_card(1), edited]))

    def price_write():
        service = PricingService(str(tmp_path / "prices" / "daily.json"), str(tmp_path / "prices" / "offers.json"))
        service.save_pricing_data("1", "v1", "2026-12-01", {"prices": [("01.12.2026", 1.5)]}, True, False)
        service.save_pricing_data("1", "v1", "2026-12-02", {"prices": [("02.12.2026", 1.7)]}, True, False)

    def banlist_save():
        import src.services.banlist_service as banlist_module

        monkeypatch.setattr(banlist_module, "BANLIST_DIR", str(tmp_path / "banlists"))
        os.makedirs(tmp_path / "banlists", exist_ok=True)

        service = banlist_module.BanlistService.__new__(banlist_module.BanlistService)
        asyncio.run(service.save_banlist("Custom", {"1": "Banned"}))
        asyncio.run(service.save_banlist("Custom", {"1": "Limited"}))

    def settings_save():
        manager = ConfigManager(str(tmp_path / "config.json"))
        manager.set_language("de")

    def scanner_settings_save():
        import src.core.config_manager as scanner_config

        monkeypatch.setattr(scanner_config, "CONFIG_PATH", str(tmp_path / "scanner_config.json"))
        scanner_config.save_config({"rotation": 0})
        scanner_config.save_config({"rotation": 90})

    def undo():
        manager = ChangelogManager(str(tmp_path / "changelogs"))
        manager.log_change("main.json", "ADD", {"card_id": 1, "name": "Blue-Eyes"}, 1)
        manager.undo_last_change("main.json")

    return {
        # PersistenceManager collection methods
        "save_collection:create": lambda: pm.save_collection(Collection(name="New"), "new.json"),
        "create_collection": lambda: pm.create_collection(Collection(name="New"), "new.json"),
        "save_collection:card_add": card_add,
        "save_collection:card_remove": card_remove,
        "save_collection:storage_create": storage_create,
        "save_collection:storage_update": storage_update,
        "save_collection:storage_delete": storage_delete,
        "save_collection:storage_move": storage_move,
        "rename_collection": lambda: (pm.save_collection(Collection(name="R"), "r.json"),
                                      pm.rename_collection("r.json", "r2.json", "R2")),
        "delete_collection": lambda: (pm.save_collection(Collection(name="X"), "x.json"),
                                      pm.delete_collection("x.json")),
        # PersistenceManager deck methods
        "save_deck:create": lambda: pm.save_deck(Deck(name="D", main=[1]), "d.ydk"),
        "save_deck:update": deck_update,
        "save_deck_content": lambda: pm.save_deck_content("#main\n1\n2\n#extra\n!side\n", "imp.ydk"),
        "delete_deck": lambda: (pm.save_deck(Deck(main=[1]), "d.ydk"), pm.delete_deck("d.ydk")),
        "rename_deck": lambda: (pm.save_deck(Deck(main=[1]), "d.ydk"), pm.rename_deck("d.ydk", "e.ydk")),
        "duplicate_deck": lambda: (pm.save_deck(Deck(main=[1]), "d.ydk"), pm.duplicate_deck("d.ydk")),
        "move_deck": lambda: (pm.save_deck(Deck(main=[1]), "d.ydk"), pm.create_deck_group("F"),
                              pm.move_deck("d.ydk", "main", "F")),
        "create_deck_group": lambda: pm.create_deck_group("Tournament"),
        "rename_deck_group": lambda: (pm.create_deck_group("A"), pm.rename_deck_group("A", "B")),
        "delete_deck_group": lambda: (pm.create_deck_group("A"), pm.save_deck(Deck(main=[5]), "x.ydk", "A"),
                                      pm.delete_deck_group("A", mode="delete_contents")),
        # Deck library metadata
        "deck_library:favorite": deck_favorite,
        "deck_library:tags": deck_tags,
        "deck_library:folder_style": folder_style,
        # Other services
        "catalog:save_card_database": catalog_edit,
        "pricing:save_pricing_data": price_write,
        "banlist:save_banlist": banlist_save,
        "settings:save_config": settings_save,
        "settings:scanner_config": scanner_settings_save,
        "changelog:undo_last_change": undo,
    }


EXPECTED = {
    "save_collection:create": ("collection", "create"),
    "create_collection": ("collection", "create"),
    "save_collection:card_add": ("collection", "update"),
    "save_collection:card_remove": ("collection", "update"),
    "save_collection:storage_create": ("storage", "create"),
    "save_collection:storage_update": ("storage", "update"),
    "save_collection:storage_delete": ("storage", "delete"),
    "save_collection:storage_move": ("collection", "move"),
    "delete_collection": ("collection", "delete"),
    "rename_collection": ("collection", "rename"),
    "save_deck:create": ("deck", "create"),
    "save_deck:update": ("deck", "update"),
    "save_deck_content": ("deck", "import"),
    "delete_deck": ("deck", "delete"),
    "rename_deck": ("deck", "rename"),
    "duplicate_deck": ("deck", "create"),
    "move_deck": ("deck", "move"),
    "create_deck_group": ("deck_folder", "create"),
    "rename_deck_group": ("deck_folder", "rename"),
    "delete_deck_group": ("deck_folder", "delete"),
    "deck_library:favorite": ("deck", "update"),
    "deck_library:tags": ("deck", "update"),
    "deck_library:folder_style": ("deck_folder", "update"),
    "catalog:save_card_database": ("card", "update"),
    "pricing:save_pricing_data": ("price", "update"),
    "banlist:save_banlist": ("banlist", "update"),
    "settings:save_config": ("settings", "update"),
    "settings:scanner_config": ("settings", "update"),
    "changelog:undo_last_change": ("collection", "undo"),
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_every_mutating_path_writes_an_entry_with_before_and_after(name, tmp_path, pm, monkeypatch):
    scenarios = _scenarios(tmp_path, pm, monkeypatch)
    scenarios[name]()
    entity_type, action = EXPECTED[name]
    matches = [e for e in _all_entries() if e["entity_type"] == entity_type and e["action"] == action]
    assert matches, f"{name}: no {entity_type}/{action} entry in {[(e['entity_type'], e['action']) for e in _all_entries()]}"
    entry = matches[-1]
    assert "before" in entry and "after" in entry
    if action in {"update", "rename", "move", "undo"}:
        assert entry["before"] is not None and entry["after"] is not None, entry
    elif action in {"create", "import"}:
        assert entry["after"] is not None
    elif action == "delete":
        assert entry["before"] is not None
    assert entry["actor"]["name"] == OWNER
    assert entry["schema_version"] == 1
    assert entry["timestamp"].endswith("Z")


def test_coverage_table_lists_every_mutating_persistence_method():
    """New PersistenceManager mutators must be added to the coverage table above."""
    mutating_prefixes = ("save_", "delete_", "rename_", "move_", "duplicate_", "create_")
    methods = {
        name for name, _ in inspect.getmembers(PersistenceManager, inspect.isfunction)
        if name.startswith(mutating_prefixes) and name != "save_ui_state"
    }
    covered = {key.split(":")[0] for key in EXPECTED}
    assert methods <= covered, f"Not covered by an audit test: {sorted(methods - covered)}"


def test_no_change_save_writes_nothing(pm):
    col = Collection(name="Same")
    _add(col)
    pm.save_collection(col, "same.json")
    count = len(_all_entries())
    pm.save_collection(pm.load_collection("same.json"), "same.json")
    pm.save_deck(Deck(main=[1]), "d.ydk")
    count = len(_all_entries())
    pm.save_deck(Deck(main=[1]), "d.ydk")
    assert len(_all_entries()) == count


def test_collection_update_records_only_changed_entries_with_quantities(pm):
    col = Collection(name="Main")
    _add(col, 2, storage="Box A")
    pm.save_collection(col, "main.json")
    col = pm.load_collection("main.json")
    _add(col, 1, storage="Box A")
    pm.save_collection(col, "main.json")
    entry = _all_entries()[-1]
    (key,) = entry["after"]["cards"].keys()
    assert entry["before"]["cards"][key]["quantity"] == 2
    assert entry["after"]["cards"][key]["quantity"] == 3
    assert entry["metadata"]["quantity_delta"] == 1
    assert "+1 Blue-Eyes White Dragon" in entry["summary"]


def test_external_file_edit_is_detected_instead_of_stale_snapshot(pm, tmp_path):
    col = Collection(name="Main")
    _add(col, 1)
    pm.save_collection(col, "main.json")
    # Someone edits the file outside the app: quantity 1 -> 5.
    path = tmp_path / "collections" / "main.json"
    data = json.loads(path.read_text())
    data["cards"][0]["variants"][0]["entries"][0]["quantity"] = 5
    path.write_text(json.dumps(data))
    os.utime(path, ns=(1, 1))
    col = Collection(name="Main")
    _add(col, 6)
    pm.save_collection(col, "main.json")
    entry = _all_entries()[-1]
    (key,) = entry["after"]["cards"].keys()
    assert entry["before"]["cards"][key]["quantity"] == 5


def test_settings_secrets_are_redacted(tmp_path, audit_dir):
    manager = ConfigManager(str(tmp_path / "config.json"))
    manager.set_auth_credentials("admin", "pbkdf2:sha256:secret-hash")
    raw = "".join(p.read_text() for p in audit_dir.iterdir())
    assert "secret-hash" not in raw
    assert "[redacted]" in raw


def test_api_key_lifecycle_hook_redacts_key_material(audit_dir):
    """Hook for API keys: record create/revoke with the key's metadata only."""
    with acting_as(Actor(kind="user", name="local-user", source="ui")):
        created = audit.record("api_key", "key_1", "create", before=None,
                               after={"name": "mcp", "scopes": ["read"], "key_hash": "abc", "salt": "s"})
        revoked = audit.record("api_key", "key_1", "revoke", before={"name": "mcp", "revoked": False},
                               after={"name": "mcp", "revoked": True})
    assert created["after"] == {"name": "mcp", "scopes": ["read"], "key_hash": "[redacted]", "salt": "[redacted]"}
    assert revoked["action"] == "revoke"
    assert audit.query(entity_type="api_key")["total"] == 2


def test_deck_named_like_a_secret_is_not_redacted(pm):
    pm.save_deck(Deck(main=[1]), "Token.ydk")
    DeckLibraryService(pm).set_notes("Token.ydk", "Uses token cards")
    entry = _all_entries()[-1]
    assert entry["after"] == {"notes": "Uses token cards"}


# --------------------------------------------------------------------------- undo


def test_undo_keeps_original_and_appends_compensating_entry(tmp_path, audit_dir):
    manager = ChangelogManager(str(tmp_path / "changelogs"))
    manager.log_change("main.json", "ADD", {"card_id": 1, "name": "Blue-Eyes"}, 2)
    manager.log_batch_change("main.json", "Moved", [{"action": "REMOVE", "quantity": 1, "card_data": {"card_id": 1}},
                                                    {"action": "ADD", "quantity": 1, "card_data": {"card_id": 1}}])
    undone = manager.undo_last_change("main.json")

    assert undone["type"] == "batch"
    raw = manager.load_raw_history("main.json")
    assert [e["type"] for e in raw] == ["single", "batch", "undo"]
    assert raw[2]["undoes"] == raw[1]["id"]
    assert [e["type"] for e in manager.load_history("main.json")] == ["single"]
    assert manager.get_last_change("main.json")["type"] == "single"

    undo_entries = audit.query(action="undo")["items"]
    assert len(undo_entries) == 1
    assert undo_entries[0]["before"]["id"] == raw[1]["id"]
    assert undo_entries[0]["after"]["changes"][0]["action"] == "REMOVE"  # inverse of the last ADD

    # Undo again undoes the earlier change; nothing is ever removed from the file.
    manager.undo_last_change("main.json")
    assert manager.load_history("main.json") == []
    assert len(manager.load_raw_history("main.json")) == 4
    assert manager.undo_last_change("main.json") is None


def test_undo_in_collection_flow_leaves_original_save_and_compensating_entries(tmp_path, pm):
    manager = ChangelogManager(str(tmp_path / "changelogs"))
    col = Collection(name="Main")
    pm.save_collection(col, "main.json")
    col = pm.load_collection("main.json")
    _add(col, 1)
    pm.save_collection(col, "main.json")
    manager.log_change("main.json", "ADD", {"card_id": 1, "name": "Blue-Eyes White Dragon", "set_code": "LOB-001",
                                            "rarity": "Ultra Rare", "language": "EN", "condition": "Near Mint",
                                            "first_edition": False}, 1)
    last = manager.undo_last_change("main.json")
    _add(col, -last["quantity"])
    pm.save_collection(col, "main.json")

    actions = [(e["entity_type"], e["action"]) for e in _all_entries()]
    assert actions == [("collection", "create"), ("collection", "update"), ("collection", "undo"),
                       ("collection", "update")]
    _, first_update, _, compensating = _all_entries()
    assert first_update["metadata"]["quantity_delta"] == 1
    assert compensating["metadata"]["quantity_delta"] == -1


# --------------------------------------------------------------------------- durability


def test_clock_rollback_keeps_the_order_after_restart_and_spool_recovery(audit_dir, monkeypatch):
    stamp = datetime(2030, 5, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(audit_module, "_utc_now", lambda: stamp)
    first = audit.record("deck", "one", "create")
    stamp = datetime(2030, 4, 1, tzinfo=timezone.utc)
    fresh = AuditLog(str(audit_dir))
    append = fresh._append_line

    def pending(path, entry):
        if not path.endswith("pending.jsonl"):
            raise PermissionError("busy")
        append(path, entry)

    monkeypatch.setattr(fresh, "_append_line", pending)
    second = fresh.record("deck", "two", "create")
    third = fresh.record("deck", "three", "create")
    assert second["pending"] and third["pending"]
    fourth = AuditLog(str(audit_dir)).record("deck", "four", "create")
    entries = _all_entries()
    assert [entry["entity_id"] for entry in entries] == ["one", "two", "three", "four"]
    assert entries[0] == first
    assert [entry["id"] for entry in entries] == [first["id"], second["id"], third["id"], fourth["id"]]
    assert first["timestamp"] < second["timestamp"] < third["timestamp"] < fourth["timestamp"]
    assert all(audit_module._month_from_id(entry["id"]) == entry["timestamp"][:7] == "2030-05" for entry in entries)


def test_each_entry_is_fsynced(audit_dir, monkeypatch):
    calls = []
    real_fsync = os.fsync
    monkeypatch.setattr(audit_module.os, "fsync", lambda fd: (calls.append(fd), real_fsync(fd)))
    audit.record("deck", "main/a.ydk", "update", before={"main": []}, after={"main": [1]})
    assert calls  # the log file (and directory on creation) were fsynced


def test_torn_last_line_after_crash_is_skipped_and_next_entry_is_readable(audit_dir):
    first = audit.record("deck", "a", "create", after={"main": [1]})
    path = audit_dir / f"{first['timestamp'][:7]}.jsonl"
    with open(path, "ab") as handle:
        handle.write(b'{"schema_version":1,"id":"torn","entity_type":"de')  # crash mid-write
    second = audit.record("deck", "b", "create", after={"main": [2]})
    ids = [e["id"] for e in audit.iter_entries(newest_first=False)]
    assert ids == [first["id"], second["id"]]


def test_concurrent_writers_never_interleave_lines(audit_dir):
    other_instance = AuditLog(str(audit_dir))  # separate lock: relies on O_APPEND + flock
    payload = "x" * 20_000  # larger than a pipe buffer / typical page

    def writer(log: AuditLog, n: int):
        for i in range(40):
            log.record("deck", f"{n}-{i}", "update", before={"p": payload}, after={"p": payload + str(i)})

    threads = [threading.Thread(target=writer, args=(audit if n % 2 else other_instance, n)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    lines = []
    for path in audit_dir.iterdir():
        lines.extend(path.read_text().splitlines())
    assert len(lines) == 320
    parsed = [json.loads(line) for line in lines]
    assert len({e["id"] for e in parsed}) == 320


def test_audit_write_failure_does_not_break_the_users_change(pm, monkeypatch):
    def boom(path, entry):
        raise OSError("disk full")

    monkeypatch.setattr(audit, "_append_line", boom)
    pm.save_collection(Collection(name="Kept"), "kept.json")
    assert pm.load_collection("kept.json").name == "Kept"


def test_failed_write_is_spooled_reported_and_recovered_in_order(pm, audit_dir, monkeypatch):
    """R1-02 / D1: nothing is lost silently."""
    real_append = AuditLog._append_line
    broken = {"on": True}

    def flaky(self, path, entry):
        if broken["on"] and not path.endswith("pending.jsonl"):
            raise PermissionError("read-only audit file")
        return real_append(self, path, entry)

    monkeypatch.setattr(AuditLog, "_append_line", flaky)
    col = Collection(name="Main")
    _add(col, 2)
    pm.save_collection(col, "main.json")
    col = pm.load_collection("main.json")
    _add(col, 1)
    pm.save_collection(col, "main.json")

    status = audit.status()
    assert status["healthy"] is False and status["pending"] == 2 and status["failures"] >= 2
    assert "read-only" in status["last_error"]
    assert (audit_dir / "pending.jsonl").exists()
    assert audit.query()["total"] == 0

    # Restart while still broken: the spool is reloaded from disk.
    audit.set_directory(str(audit_dir))
    assert audit.status()["pending"] == 2

    broken["on"] = False
    assert audit.recover()["healthy"] is True
    entries = _all_entries()
    assert [(e["action"], e["metadata"].get("quantity_delta")) for e in entries] == [("create", None), ("update", 1)]
    assert entries[0]["timestamp"] <= entries[1]["timestamp"]
    assert (audit_dir / "pending.jsonl").read_text() == ""

    # A later write drains first and never duplicates already-written entries.
    audit.record("deck", "x", "update", before={}, after={"a": 1})
    assert len(_all_entries()) == 3


def test_spooled_entry_already_written_before_a_crash_is_not_duplicated(audit_dir):
    entry = audit.record("deck", "a", "create", after={"main": [1]})
    spool = audit_dir / "pending.jsonl"
    spool.write_text(json.dumps({k: v for k, v in entry.items()}) + "\n")
    audit.set_directory(str(audit_dir))
    audit.recover()
    assert [e["id"] for e in _all_entries()] == [entry["id"]]


def test_io_bound_runs_a_raising_function_once():
    """R1-03: a RuntimeError raised by the function is not retried."""
    calls = []

    def fails():
        calls.append(1)
        raise RuntimeError("boom")

    async def scenario():
        with pytest.raises(RuntimeError):
            await audit_module.io_bound(fails)

    asyncio.run(scenario())
    assert len(calls) == 1


def test_api_key_record_and_key_shaped_text_are_redacted(audit_dir):
    """R1-04: #581's ApiKeyRecord stores the HMAC in ``hash``."""
    record = {"id": "ab12", "name": "mcp", "scope": "read", "salt": "00ff", "hash": "deadbeef",
              "created_at": "2026-12-18T00:00:00+00:00", "expires_at": None, "last_used_at": None,
              "revoked_at": None}
    key = "oyk_ab12_" + "S" * 43
    entry = audit.record("api_key", "ab12", "create", after=record,
                         summary=f"Created key {key}", reason=f"Authorization: Bearer {key}",
                         metadata={"note": f"token {key}", "private_key": "x", "Cookie": "c",
                                   "credentials": "c", "passwd": "p", "digest": "d"})
    raw = "".join(p.read_text() for p in audit_dir.glob("*.jsonl"))
    for secret in ("deadbeef", "00ff", "S" * 43):
        assert secret not in raw
    assert entry["after"]["hash"] == "[redacted]" and entry["after"]["salt"] == "[redacted]"
    assert entry["after"]["name"] == "mcp"
    assert "[redacted]" in entry["summary"] and "[redacted]" in entry["reason"]
    assert all(entry["metadata"][k] == "[redacted]" for k in ("private_key", "Cookie", "credentials", "passwd", "digest"))


# --------------------------------------------------------------------------- query


@pytest.fixture
def seeded(audit_dir):
    with acting_as(Actor(kind="api_key", name="agent", key_id="k1", source="api")):
        audit.record("collection", "main.json", "update", before={"a": 1}, after={"a": 2}, summary="Blue-Eyes added")
        audit.record("storage", "main.json/Binder A", "create", after={"name": "Binder A"})
    with audit.batch("Yugipedia set import", source="import") as cid:
        audit.record("card", "42", "update", before={"name": "Old"}, after={"name": "New"})
        audit.record("card", "43", "create", after={"name": "Fresh"})
    audit.record("deck", "main/a.ydk", "delete", before={"main": [1]})
    return cid


def test_query_filters(seeded):
    assert audit.query()["total"] == 5
    assert [e["entity_id"] for e in audit.query(entity_type="card")["items"]] == ["43", "42"]
    assert audit.query(entity_id="main.json")["total"] == 2  # prefix covers storage inside the collection
    names = {e["entity_id"] for e in audit.query(entity_id="main")["items"]}
    assert any(name.startswith("main.json") for name in names)  # the name people know
    assert audit.query(entity_id="mai")["total"] == 0
    assert audit.query(actor="agent")["total"] == 2
    assert audit.query(actor="k1")["total"] == 2
    assert audit.query(source="import")["total"] == 2
    assert audit.query(source="ui")["total"] == 1
    assert audit.query(action="delete")["items"][0]["entity_type"] == "deck"
    assert audit.query(text="blue-eyes")["total"] == 1
    assert audit.query(correlation_id=seeded)["total"] == 2
    assert all(e["operation"] == "Yugipedia set import" for e in audit.query(correlation_id=seeded)["items"])
    assert audit.query(since="2000-01-01", until="2999-12-31")["total"] == 5
    assert audit.query(until="2000-01-01")["total"] == 0
    assert audit.query(since="2999-01-01T00:00:00+02:00")["total"] == 0
    with pytest.raises(ValueError):
        audit.query(since="yesterday")


def test_query_pagination_is_newest_first(seeded):
    page1 = audit.query(limit=2)
    page2 = audit.query(limit=2, offset=2)
    page3 = audit.query(limit=2, offset=4)
    ids = [e["id"] for e in page1["items"] + page2["items"] + page3["items"]]
    assert len(set(ids)) == 5
    assert page1["items"][0]["entity_type"] == "deck"
    assert page1["has_more"] and page2["has_more"] and not page3["has_more"]
    assert ids == sorted(ids, reverse=True)


# --------------------------------------------------------------------------- API


@pytest.fixture
def api_client(tmp_path, pm, monkeypatch):
    monkeypatch.setattr(common, "persistence", pm)
    monkeypatch.setattr(common.changelog_manager, "data_dir", str(tmp_path / "changelogs"))

    async def load_card_database(language: str = "en"):
        return [_card()]

    monkeypatch.setattr(common.ygo_service, "load_card_database", load_card_database)

    from src.api.auth import Principal, get_principal

    app = FastAPI()

    @app.middleware("http")
    async def actor_from_header(request, call_next):
        # Stands in for the auth middleware: sets the request actor.
        if request.headers.get("x-test-key"):
            with acting_as(Actor(kind="api_key", name="agent", key_id="k9", source="api")):
                return await call_next(request)
        with acting_as(Actor(kind="user", name="local-user", source="api")):
            return await call_next(request)

    app.include_router(routes.router)
    # Scope checks are covered by test_api_keys.py; here the request acts with admin scope.
    app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")
    return TestClient(app)


def test_api_mutations_are_audited_with_request_actor(api_client):
    assert api_client.post("/api/v1/collections", json={"name": "Main"}).status_code == 201
    body = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 2}
    assert api_client.post("/api/v1/collections/Main.json/cards", json=body,
                           headers={"x-test-key": "1"}).status_code in (200, 201)
    assert api_client.delete("/api/v1/collections/Main.json").status_code == 200

    entries = _all_entries()
    assert [(e["entity_type"], e["action"]) for e in entries] == [
        ("collection", "create"), ("collection", "update"), ("collection", "delete")]
    assert entries[1]["actor"] == {"kind": "api_key", "name": "agent", "key_id": "k9"}
    assert all(e["source"] == "api" for e in entries)


def test_history_endpoint_filters_and_paginates(api_client, seeded):
    response = api_client.get("/api/v1/history", params={"entity_type": "card"})
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2 and [e["entity_id"] for e in data["items"]] == ["43", "42"]

    assert api_client.get("/api/v1/history", params={"source": "import", "q": "fresh"}).json()["total"] == 1
    assert api_client.get("/api/v1/history", params={"actor": "agent"}).json()["total"] == 2
    page = api_client.get("/api/v1/history", params={"limit": 2, "offset": 2}).json()
    assert len(page["items"]) == 2 and page["has_more"]
    assert api_client.get("/api/v1/history", params={"since": "nope"}).status_code == 400
    assert api_client.get("/api/v1/history", params={"source": "bogus"}).status_code == 400
    assert api_client.get("/api/v1/history/status").json()["healthy"] is True
    assert api_client.get("/api/v1/history", params={"limit": 0}).status_code == 422

    entry_id = data["items"][0]["id"]
    assert api_client.get(f"/api/v1/history/{entry_id}").json()["id"] == entry_id
    assert api_client.get("/api/v1/history/missing").status_code == 404


def test_actor_survives_the_thread_hop_of_io_bound(audit_dir, monkeypatch):
    """A plain executor does not copy context; audit.io_bound and ygo_service must."""
    import src.services.ygo_api as ygo_api

    async def executor_without_context(func, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: func(*args, **kwargs))

    actor = Actor(kind="api_key", name="agent", key_id="k2", source="mcp")

    async def scenario():
        with acting_as(actor), audit.batch("Threaded op"):
            await audit_module.io_bound(audit.record, "deck", "a", "update", before={}, after={"x": 1})
            service = ygo_api.YugiohService.__new__(ygo_api.YugiohService)
            await service._run_off_loop(audit.record, "deck", "b", "update", before={}, after={"x": 2})
        # Control: the plain executor loses the actor.
        with acting_as(actor):
            await executor_without_context(audit.record, "deck", "c", "update", before={}, after={"x": 3})

    asyncio.run(scenario())
    a, b, c = _all_entries()
    for entry in (a, b):
        assert entry["actor"] == {"kind": "api_key", "name": "agent", "key_id": "k2"}
        assert entry["source"] == "mcp" and entry["operation"] == "Threaded op"
    assert c["actor"]["name"] == OWNER


def test_default_actor_is_the_configured_username(audit_dir, monkeypatch):
    """UI handlers never pass the HTTP middleware: the owner still shows by username."""
    from src.core.config import ConfigManager, config_manager

    entry = audit.record("deck", "a", "update", before={}, after={"x": 1})
    assert entry["actor"] == {"kind": "user", "name": OWNER, "key_id": None}

    # Real lookup reads only the username, never the password hash.
    manager = ConfigManager.__new__(ConfigManager)
    manager.config = {"auth_username": "dj"}  # no auth_password_hash key at all
    monkeypatch.setattr(config_manager, "get_auth_username", manager.get_auth_username)
    monkeypatch.delenv("OPENYUGI_ADMIN_USERNAME", raising=False)
    assert audit.record("deck", "a", "update", before={}, after={"x": 2})["actor"]["name"] == "dj"

    # API keys and explicit actors keep their own name.
    with acting_as(Actor(kind="api_key", name="agent", key_id="k1", source="api")):
        assert audit.record("deck", "a", "update", before={}, after={"x": 3})["actor"]["name"] == "agent"


@pytest.mark.parametrize("lookup", [lambda: "", lambda: (_ for _ in ()).throw(KeyError("auth_username"))])
def test_default_actor_falls_back_to_local_user(audit_dir, monkeypatch, lookup):
    from src.core.config import config_manager

    monkeypatch.setattr(config_manager, "get_auth_username", lookup)
    assert audit.record("deck", "a", "update", before={}, after={"x": 1})["actor"]["name"] == "local-user"


def test_import_through_mcp_keeps_its_channel_in_via(audit_dir):
    """R1-10."""
    with acting_as(Actor(kind="api_key", name="agent", key_id="k1", source="mcp")):
        with audit.batch("Yugipedia set import", source="import"):
            entry = audit.record("card", "1", "update", before={"a": 1}, after={"a": 2})
    assert entry["source"] == "import" and entry["via"] == "mcp"
    assert audit.query(via="mcp")["total"] == 1
    assert audit.query(source="import", via="ui")["total"] == 0


def test_query_streams_and_stops_early_on_large_logs(audit_dir, monkeypatch):
    """R1-09: the first page reads only the end of the newest file."""
    month = audit_dir / "2026-12.jsonl"
    older = audit_dir / "2026-11.jsonl"
    audit_dir.mkdir(parents=True, exist_ok=True)
    line = lambda i, m: json.dumps({"id": f"{i:013x}-0", "timestamp": f"{m}-01T00:00:00.000Z",
                                    "entity_type": "deck", "entity_id": str(i), "action": "update",
                                    "source": "ui", "actor": {"name": "x"}}, separators=(",", ":"))
    older.write_text("\n".join(line(i, "2026-11") for i in range(5000)) + "\n")
    month.write_text("\n".join(line(i, "2026-12") for i in range(5000, 10000)) + "\n")

    opened = []
    real = audit_module._iter_lines_reverse
    monkeypatch.setattr(audit_module, "_iter_lines_reverse", lambda p: (opened.append(p), real(p))[1])
    page = audit.query(limit=50)
    assert [e["entity_id"] for e in page["items"]][:2] == ["9999", "9998"]
    assert page["has_more"] and page["total"] == 10000  # unfiltered: lines counted, not parsed
    assert opened == [str(month)]

    filtered = audit.query(entity_type="deck", limit=10)
    assert filtered["has_more"] and filtered["total"] is None
    assert audit.query(entity_type="deck", limit=10, with_total=True)["total"] == 10000
    assert audit.get("0000000000064-0")["entity_id"] == "100"


def test_query_edge_cases(audit_dir):
    """R1-11 / R1-12."""
    audit.record("collection", "main.json", "update", before={"q": 1}, after={"q": 2}, summary="Blue-Eyes")
    audit.record("storage", "main.json/Box", "create", after={"name": "Box"})
    with pytest.raises(ValueError):
        audit.query(source="bogus")
    assert audit.query(text="summary")["total"] == 0  # keys are not searched
    assert audit.query(text="blue-eyes")["total"] == 1
    assert audit.query(entity_id="main.json/")["total"] == 2  # trailing slash ignored
    ts = audit.query(entity_type="storage")["items"][0]["timestamp"]
    assert audit.query(until=ts[:19] + "Z", entity_type="storage")["total"] == 1  # whole second included
    assert audit.query(until=ts[:16], entity_type="storage")["total"] == 1  # whole minute included


def _big_collection(n_cards: int) -> Collection:
    from src.core.models import CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition

    cards = []
    for cid in range(1, n_cards + 1):
        entries = [CollectionEntry(quantity=2, storage_location="Box A", purchase_price=1.5),
                   CollectionEntry(condition="Played", language="DE", quantity=1)]
        cards.append(CollectionCard(card_id=cid, name=f"Card {cid}", variants=[
            CollectionVariant(variant_id=f"v{cid}", set_code=f"SET-{cid:05d}", rarity="Common", entries=entries)]))
    return Collection(name="Huge", description="big", cards=cards,
                      storage_definitions=[StorageDefinition(name="Box A", type="Box")])


def test_deleting_a_40000_entry_collection_can_be_rebuilt_from_history(pm):
    """R1-06 / D3."""
    from src.core.audit_snapshots import collection_from_full, collection_snapshot

    original = _big_collection(20_000)  # 40 000 entries
    pm.save_collection(original, "huge.json")
    pm.delete_collection("huge.json")
    entry = audit.query(action="delete", entity_type="collection")["items"][0]
    assert entry["metadata"]["stats"]["truncated"] == 1
    blob = entry["metadata"]["blob"]
    assert blob["path"].startswith("blobs/") and len(blob["sha256"]) == 64
    full = audit.load_blob(entry)
    rebuilt = collection_from_full(full["before"])
    assert collection_snapshot(rebuilt) == collection_snapshot(original)


def test_large_update_keeps_full_change_in_a_checked_blob(pm, audit_dir):
    original = _big_collection(300)
    pm.save_collection(original, "c.json")
    changed = pm.load_collection("c.json")
    for card in changed.cards:
        card.variants[0].entries[0].quantity += 1
    pm.save_collection(changed, "c.json")
    entry = audit.query(entity_type="collection", action="update")["items"][0]
    assert len(entry["after"]["cards"]) == 200  # inline stays small
    full = audit.load_blob(entry)
    assert len(full["after"]["cards"]) == 300
    assert sum(r["quantity"] for r in full["after"]["cards"].values()) - sum(
        r["quantity"] for r in full["before"]["cards"].values()) == 300

    blob_path = audit_dir / entry["metadata"]["blob"]["path"]
    blob_path.write_bytes(blob_path.read_bytes() + b"x")
    with pytest.raises(ValueError):
        audit.load_blob(entry)


def test_catalog_bulk_change_keeps_every_changed_card(tmp_path, monkeypatch, audit_dir):
    import src.services.ygo_api as ygo_api

    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    service = ygo_api.YugiohService.__new__(ygo_api.YugiohService)
    service.__init__()
    cards = [_card(i, f"Card {i}") for i in range(1, 101)]
    asyncio.run(service.save_card_database(cards))
    renamed = [_card(i, f"Card {i} (edited)") for i in range(1, 101)]
    asyncio.run(service.save_card_database(renamed))
    entry = audit.query(entity_type="catalog", action="bulk_update")["items"][0]
    full = audit.load_blob(entry)
    assert len(full["after"]) == 100 and full["after"]["57"]["name"] == "Card 57 (edited)"
    assert full["before"]["57"]["name"] == "Card 57"


def test_concurrent_api_adds_lose_nothing_and_history_matches_disk(api_client, pm):
    """R1-01 / D4: 20 concurrent adds give +20, and 20 entries summing to +20."""
    from src.api.models import CardAddRequest

    assert api_client.post("/api/v1/collections", json={"name": "Race"}).status_code == 201

    async def scenario():
        request = CardAddRequest(card_id=1, set_code="LOB-001", rarity="Ultra Rare", quantity=1)
        await asyncio.gather(*(routes_collections.add_collection_card("Race.json", request) for _ in range(20)))

    asyncio.run(scenario())
    final = pm.load_collection("Race.json")
    assert final.cards[0].variants[0].entries[0].quantity == 20
    updates = [e for e in _all_entries() if e["entity_id"] == "Race.json" and e["action"] == "update"]
    assert len(updates) == 20
    assert sum(e["metadata"]["quantity_delta"] for e in updates) == 20
    assert len(common.changelog_manager.load_history("Race.json")) == 20


def test_concurrent_stale_saves_are_recorded_exactly_as_written(pm, monkeypatch):
    """R1-01: replaying the recorded before/after in log order gives the file on disk."""
    import time

    from src.core.audit_snapshots import collection_snapshot

    real_write = pm._atomic_write_text

    def slow_write(path, writer):  # widen the window between "before" and the write
        time.sleep(0.002)
        return real_write(path, writer)

    monkeypatch.setattr(pm, "_atomic_write_text", slow_write)

    pm.save_collection(Collection(name="S"), "s.json")
    barrier = threading.Barrier(8)

    def writer(n: int):
        col = Collection(name="S")
        _add(col, n + 1, storage=f"Box {n % 3}")
        barrier.wait()
        for _ in range(5):
            pm.save_collection(col, "s.json")

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    state: Dict[str, Any] = {}
    for entry in _all_entries():
        if entry["entity_type"] != "collection" or entry["action"] not in ("update", "move"):
            continue
        for key in (entry["before"] or {}).get("cards", {}):
            state.pop(key, None)
        state.update((entry["after"] or {}).get("cards", {}))
    assert state == collection_snapshot(pm.load_collection("s.json"))["entries"]


def test_full_change_endpoint_returns_the_blob(api_client):
    assert api_client.post("/api/v1/collections", json={"name": "Gone"}).status_code == 201
    body = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 3}
    api_client.post("/api/v1/collections/Gone.json/cards", json=body)
    api_client.delete("/api/v1/collections/Gone.json")
    entry = api_client.get("/api/v1/history", params={"action": "delete"}).json()["items"][0]
    full = api_client.get(f"/api/v1/history/{entry['id']}/full").json()
    (row,) = full["before"]["cards"].values()
    assert row["quantity"] == 3 and full["after"] is None


def test_set_list_writes_are_recorded(tmp_path, monkeypatch, audit_dir):
    """R1-07: data/db/sets.json changes (set import name/date) are in the history."""
    import src.services.ygo_api as ygo_api

    monkeypatch.setattr(ygo_api, "SETS_FILE", str(tmp_path / "sets.json"))
    service = ygo_api.YugiohService.__new__(ygo_api.YugiohService)
    service._save_sets_file({"LOB": {"name": "Unknown Set", "date": None, "count": 1}})
    service._save_sets_file({"LOB": {"name": "Legend of Blue Eyes", "date": "2002-03-08", "count": 1}})
    entry = audit.query(entity_type="catalog_set")["items"][0]
    assert entry["entity_id"] == "LOB" and entry["action"] == "update"
    assert entry["before"] == {"name": "Unknown Set", "date": None}
    assert entry["after"] == {"name": "Legend of Blue Eyes", "date": "2002-03-08"}

    service._save_sets_file({f"S{i:03d}": {"name": f"Set {i}"} for i in range(50)})
    bulk = audit.query(entity_type="catalog_sets")["items"][0]
    assert bulk["metadata"]["stats"]["added"] == 50


def test_undo_and_its_compensating_save_share_a_correlation_id(tmp_path, pm):
    """R1-08: the UI undo handlers run in one batch and hand the save to a
    worker thread with ``in_current_context``."""
    from src.core.audit import audited, in_current_context

    manager = ChangelogManager(str(tmp_path / "changelogs"))
    col = Collection(name="Main")
    _add(col, 2)
    pm.save_collection(col, "main.json")
    manager.log_change("main.json", "ADD", {"card_id": 1, "name": "Blue-Eyes White Dragon"}, 2)

    async def thread_without_context(func, *args):
        return await asyncio.get_running_loop().run_in_executor(None, lambda: func(*args))

    @audited("Undo last change")
    async def undo_last_action():
        last = manager.undo_last_change("main.json")
        current = pm.load_collection("main.json")
        _add(current, -last["quantity"])
        await thread_without_context(in_current_context(pm.save_collection), current, "main.json")

    asyncio.run(undo_last_action())
    undo_entry, compensating = _all_entries()[-2:]
    assert undo_entry["action"] == "undo" and compensating["action"] == "update"
    assert undo_entry["correlation_id"] and undo_entry["correlation_id"] == compensating["correlation_id"]
    assert compensating["operation"] == "Undo last change"
    assert compensating["metadata"]["quantity_delta"] == -2


def test_background_retry_drains_the_spool_without_a_new_write(audit_dir, monkeypatch):
    """R2-02: once the disk recovers, the status turns healthy with no further change."""
    import time

    real_append = AuditLog._append_line
    broken = {"on": True}

    def flaky(self, path, entry):
        if broken["on"] and not path.endswith("pending.jsonl"):
            raise OSError("disk full")
        return real_append(self, path, entry)

    monkeypatch.setattr(AuditLog, "_append_line", flaky)
    audit.record("deck", "a", "create", after={"main": [1]})
    assert audit.status()["pending"] == 1

    worker = audit.start_retry_worker(interval=0.02)
    try:
        assert audit.start_retry_worker(interval=0.02) is worker  # only one worker
        time.sleep(0.1)
        assert audit.status()["pending"] == 1  # still broken: kept, retried again later
        broken["on"] = False
        deadline = time.monotonic() + 2
        while audit.status()["pending"] and time.monotonic() < deadline:
            time.sleep(0.02)
        assert audit.status()["healthy"] is True
        assert [e["entity_id"] for e in _all_entries()] == ["a"]
    finally:
        audit.stop_retry_worker()
    assert not worker.is_alive()


@pytest.mark.parametrize("operation", ["rename_deck", "move_deck", "duplicate_deck", "rename_folder", "delete_folder"])
def test_deck_rename_move_and_folder_operations_wait_for_the_deck_file_lock(pm, operation):
    """R2-04: a rename/move/folder change cannot slip between a save's before-snapshot
    and its history entry; it waits for the deck file's lock."""
    import threading
    import time

    from src.core.file_locks import lock_for

    pm.create_deck_group("Old")
    pm.save_deck(Deck(name="D", main=[1]), "D.ydk", "Old")
    deck_path = os.path.join(pm.decks_dir, "Old", "D.ydk")
    run_op = {
        "rename_deck": lambda: pm.rename_deck("D.ydk", "E.ydk", "Old"),
        "move_deck": lambda: pm.move_deck("D.ydk", "Old", "main"),
        "duplicate_deck": lambda: pm.duplicate_deck("D.ydk", "Copy.ydk", "Old"),
        "rename_folder": lambda: pm.rename_deck_group("Old", "New"),
        "delete_folder": lambda: pm.delete_deck_group("Old", mode="move_to_main"),
    }[operation]

    lock = lock_for(deck_path)
    lock.acquire()  # a save of Old/D.ydk is in progress
    try:
        worker = threading.Thread(target=run_op)
        worker.start()
        time.sleep(0.15)
        assert worker.is_alive(), f"{operation} did not wait for the deck's lock"
        assert os.path.exists(deck_path)
        # The in-progress save finishes and records under the old id.
        pm.save_deck(Deck(name="D", main=[1, 2]), "D.ydk", "Old")
    finally:
        lock.release()
    worker.join(5)
    assert not worker.is_alive()
    # History order equals disk order: the save is recorded before the rename/move.
    entries = _all_entries()
    save_index = max(i for i, e in enumerate(entries) if e["entity_id"] == "Old/D.ydk" and e["action"] == "update")
    assert save_index < len(entries) - 1


def test_a_text_search_finds_what_the_file_writes_with_a_backslash(audit_dir):
    audit.record("collection", "main.json", "update", summary='Filed in "Trade" binder')
    assert audit.query(text='in "trade"')["total"] == 1


def _large_log(directory) -> None:
    """100,000 entries in five months, with five rare ones among the oldest."""
    for month in range(1, 6):
        with open(directory / f"2026-{month:02}.jsonl", "w", encoding="utf-8") as handle:
            for i in range(20000):
                rare = month == 1 and i < 5
                entry = {"schema_version": 1, "actor": {"kind": "user", "name": "local-user", "key_id": None},
                         "source": "ui", "via": "ui", "entity_type": "banlist" if rare else "collection",
                         "entity_id": f"Main.json/{i}", "action": "update", "summary": "Changed an invented card",
                         "before": {"quantity": 1, "name": f"Invented Card {i}"}, "after": {"quantity": 2},
                         "id": f"{month}-{i}", "timestamp": f"2026-{month:02}-01T00:00:00.{i % 1000:03}Z"}
                handle.write(json.dumps(entry, separators=(",", ":")) + "\n")


def test_a_filtered_first_page_of_a_large_log_is_fast(tmp_path, monkeypatch):  # #582
    _large_log(tmp_path)
    parsed = []
    original = audit_module._parse_line
    monkeypatch.setattr(audit_module, "_parse_line", lambda raw, path: parsed.append(1) or original(raw, path))
    log = AuditLog(str(tmp_path))
    start = time.perf_counter()
    page = log.query(entity_type="banlist")
    took = time.perf_counter() - start
    assert page["total"] == 5 and len(page["items"]) == 5
    assert len(parsed) == 5  # the other 99,995 lines are not parsed
    # 200 ms on a developer's computer; a shared machine of GitHub is several times slower.
    assert took < (1.0 if os.environ.get("CI") else 0.2), took


def test_a_change_of_a_deck_s_ban_list_alone_is_named_so(tmp_path, monkeypatch):
    from src.services import deck_library

    said = []
    monkeypatch.setattr(deck_library.audit_snapshots, "record_document_change", lambda *_, **named: said.append(named["summary"]))
    deck = {"decks": {"main/A.ydk": {"banlist": None, "notes": ""}}, "folders": {}}
    deck_library._record_metadata_changes(deck, {"decks": {"main/A.ydk": {"banlist": "tcg", "notes": ""}}, "folders": {}})
    deck_library._record_metadata_changes(deck, {"decks": {"main/A.ydk": {"banlist": "tcg", "notes": "x"}}, "folders": {}})
    assert said == ["Updated the ban list of deck main/A.ydk", "Updated deck details of main/A.ydk"]


def test_the_log_says_what_was_undone_in_words():
    from src.core import changelog_manager

    change = {"action": "REMOVE", "quantity": 3, "card_data": {"name": "Iron Golem"}}
    assert changelog_manager._describe_change(change) == "removing 3x Iron Golem"
