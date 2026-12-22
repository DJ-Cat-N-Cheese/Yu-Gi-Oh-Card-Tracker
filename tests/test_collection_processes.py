"""Two OpenYuGi processes on one data folder: collection files are changed by one at a time, and nobody hangs."""

import multiprocessing
import os
import threading
import time

import pytest

from src.core import persistence as module
from src.core.models import Collection, StorageDefinition
from src.core.persistence import CollectionBusyError, PersistenceManager
from src.services import backup_service
from tests.test_ledger_api import api  # noqa: F401
from tests.ledger_helpers import world  # noqa: F401

SPAWN = multiprocessing.get_context("spawn")
ROUNDS = 12


def _manager(folder):
    return PersistenceManager(os.path.join(folder, "collections"), os.path.join(folder, "decks"))


def _add(folder, number, begin):
    store = _manager(folder)
    begin.wait(60)
    for n in range(ROUNDS):
        store.update_collection("main.json", lambda c: c.storage_definitions.append(StorageDefinition(name=f"{number}-{n}")) or True)


def _hold(folder, seconds, ready):
    with _manager(folder).collection_lock("main.json"):
        ready.set()
        time.sleep(seconds)


@pytest.fixture
def store(tmp_path):
    store = _manager(str(tmp_path))
    store.save_collection(Collection(name="main"), "main.json")
    return store


@pytest.fixture
def busy(store, tmp_path):
    ready = SPAWN.Event()
    other = SPAWN.Process(target=_hold, args=(str(tmp_path), 60, ready))
    other.start()
    assert ready.wait(60)
    yield other
    other.kill()
    other.join()


def test_changes_of_several_processes_are_all_kept(store, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "BUSY_SECONDS", 60.0)
    begin = SPAWN.Event()
    others = [SPAWN.Process(target=_add, args=(str(tmp_path), n, begin)) for n in range(3)]
    for other in others:
        other.start()
    begin.set()
    for other in others:
        other.join(120)
        assert other.exitcode == 0
    names = {s.name for s in store.load_collection("main.json").storage_definitions}
    assert names == {f"{p}-{n}" for p in range(3) for n in range(ROUNDS)}


def test_nobody_waits_long_and_reading_does_not_wait_at_all(store, busy, monkeypatch):
    monkeypatch.setattr(module, "BUSY_SECONDS", 0.5)
    collection = store.load_collection("main.json")
    assert store.load_with_revision("main.json")[1]
    began, refused = time.monotonic(), []

    def save():
        try:
            store.save_collection(collection, "main.json")
        except CollectionBusyError as exc:
            refused.append(str(exc))

    threads = [threading.Thread(target=save) for _ in range(8)]  # they queue, but do not wait one after the other
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(refused) == 8 and "Try again" in refused[0] and time.monotonic() - began < 8 * 0.5
    store.save_collection(Collection(name="other"), "other.json")  # another collection is free
    for change in (lambda: store.rename_collection("main.json", "new.json"), lambda: store.delete_collection("main.json")):
        with pytest.raises(CollectionBusyError):
            change()
    busy.kill()
    busy.join()
    store.save_collection(collection, "main.json")  # a process that died leaves no lock


def test_locks_nest_and_a_rename_that_only_changes_case_works(store):
    with store.collection_lock("main.json"), store.collection_lock("main.json"):
        store.update_collection("main.json", lambda c: True)
    store.rename_collection("main.json", "Main.json")
    assert store.list_collections() == ["Main.json"] and not module._held


def test_a_file_system_without_locks_still_saves(store, monkeypatch):
    def refuse(*_args):
        raise OSError(45, "Operation not supported")
    monkeypatch.setattr("src.core.process_lock._try_lock", refuse)
    store.update_collection("main.json", lambda c: c.storage_definitions.append(StorageDefinition(name="Box")) or True)
    assert len(store.load_collection("main.json").storage_definitions) == 1


def test_the_api_says_busy(api, monkeypatch):  # noqa: F811
    import main  # noqa: F401
    from src.api import common, routes_collections

    def busy_now(*_args, **_more):
        raise CollectionBusyError("main.json")
    monkeypatch.setattr(routes_collections, "_locked_apply", busy_now)
    monkeypatch.setattr(common.persistence_manager(), "load_with_revision", busy_now, raising=False)
    answer = api("GET", "/collections/main.json")
    assert answer.status_code == 503 and "Try again" in answer.json()["detail"] and answer.headers["Retry-After"]


def test_a_backup_does_not_start_while_something_is_saved(store, busy, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "BUSY_SECONDS", 0.2)
    with pytest.raises(backup_service.BackupError, match="try again"):
        backup_service.export_bundle(str(tmp_path / "out" / "b.zip"), str(tmp_path), check_overlay=False)
    assert os.listdir(tmp_path / "out") == []
