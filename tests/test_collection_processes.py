"""Two OpenYuGi processes on one data folder: collection files are changed by one at a time, and nobody hangs."""

import errno
import multiprocessing
import os
import shutil
import threading
import time
import types
import zipfile

import pytest

from src.core import persistence as module, process_lock
from src.core.audit import audit
from src.core.models import ApiCard, Collection, Deck, StorageDefinition
from src.core.persistence import CollectionBusyError, PersistenceManager
from src.services import backup_service, deck_summary
from src.services.deck_library import DeckLibraryService
from src.services.deck_proposals import DeckProposals
from src.services.deck_suggestions import DeckChange, DeckSuggestions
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


def test_a_rename_that_only_changes_case_never_hides_the_collection(store, monkeypatch):
    """A page that finds neither name in the list opens another collection."""
    seen = []

    def watched(real):
        def step(*args, **kwargs):
            seen.append(store.list_collections())
            result = real(*args, **kwargs)
            seen.append(store.list_collections())
            return result
        return step

    for name in ("rename", "replace", "link", "remove", "fsync"):
        monkeypatch.setattr(module.os, name, watched(getattr(os, name)))
    store.rename_collection("main.json", "MAIN.json", "MAIN")
    monkeypatch.undo()
    assert seen and all(files in (["main.json"], ["MAIN.json"]) for files in seen), seen
    assert store.load_collection("MAIN.json").name == "MAIN" and store.list_collections() == ["MAIN.json"]


def test_a_rename_that_only_changes_case_works_where_the_first_try_does_nothing(store, monkeypatch):
    real, names = os.rename, []

    def rename(old, new):  # Linux on a folder of macOS: both names are one file
        names.append(os.path.basename(new))
        if module.same_name(os.path.basename(old)) != module.same_name(os.path.basename(new)):
            real(old, new)

    monkeypatch.setattr(module.os, "rename", rename)
    store.rename_collection("main.json", "Main.json", "Main")
    assert names == ["Main.json", "main.json.renaming", "Main.json"]
    assert os.listdir(store.data_dir).count("Main.json") == 1 and store.list_collections() == ["Main.json"]


def test_a_rename_that_cannot_be_written_leaves_the_old_name_and_content(store, monkeypatch):
    before = store.collection_revision("main.json")

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "no space")
    monkeypatch.setattr(store, "_atomic_write_text", full)
    with pytest.raises(OSError, match="no space"):
        store.rename_collection("main.json", "Main.json", "Main")
    assert store.list_collections() == ["main.json"] and store.collection_revision("main.json") == before


def _refusing(monkeypatch, number):
    def refuse(_fd, how):
        raise OSError(number, os.strerror(number))
    monkeypatch.setattr(process_lock.fcntl, "flock", refuse)


REFUSALS = [errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK, errno.ENOSYS, errno.EINVAL, errno.EPERM, errno.EACCES, errno.EIO]


@pytest.mark.skipif(process_lock.fcntl is None, reason="locks of Linux and macOS")
@pytest.mark.parametrize("number", REFUSALS, ids=lambda n: errno.errorcode[n])
def test_a_drive_that_refuses_locks_saves_and_backs_up_at_once(store, tmp_path, monkeypatch, number):
    for folder in ("operations", "imports", "ledger"):  # purchases are in use
        (tmp_path / folder).mkdir()
    _refusing(monkeypatch, number)
    # Only the pauses of the locks count: ``git`` is asked for the version, and waiting for its answer sleeps too.
    clock = types.SimpleNamespace(monotonic=time.monotonic, sleep=lambda _s: pytest.fail("waited for a lock that nobody holds"))
    monkeypatch.setattr(process_lock, "time", clock)
    store.update_collection("main.json", lambda c: c.storage_definitions.append(StorageDefinition(name="Box")) or True)
    assert len(store.load_collection("main.json").storage_definitions) == 1
    out = tmp_path / "out" / "b.zip"
    backup_service.export_bundle(str(out), str(tmp_path), check_overlay=False)
    assert "data/collections/main.json" in zipfile.ZipFile(out).namelist()


@pytest.mark.skipif(process_lock.fcntl is None, reason="locks of Linux and macOS")
@pytest.mark.parametrize("number", REFUSALS, ids=lambda n: errno.errorcode[n])
def test_decks_are_changed_undone_and_backed_up_on_such_a_drive(tmp_path, monkeypatch, number):
    _refusing(monkeypatch, number)
    library = DeckLibraryService(_manager(tmp_path))
    library.add_deck(Deck(name="Tide", main=[1]), "Tide.ydk", "main")
    with library.undo.operation() as change:
        library.save_cards(Deck(name="Tide", main=[1, 2]), "Tide.ydk", "main")
    library.undo.undo(change.id)
    deck = library.persistence.load_deck("Tide.ydk", "main")
    assert deck.main == [1]
    suggestions, proposals = DeckSuggestions(library), DeckProposals(library)
    catalog = deck_summary.catalog_of([ApiCard(id=1, name="Wave", type="Spell Card", frameType="spell", desc="", race="Normal")])
    suggestions.add("main", "Tide.ydk", "", [("more", [DeckChange(card_id=1, copies=1, to_section="main")])], catalog)
    proposals.add("New", "", "all new", {"main": [1], "extra": [], "side": []}, catalog)
    proposals.apply(proposals.all()[0].id, "New.ydk", "main")
    assert not audit._pending and audit.query(entity_type="deck"), "the history is on the drive too"
    out = tmp_path / "out" / "b.zip"
    backup_service.export_bundle(str(out), str(tmp_path), check_overlay=False)
    assert {"data/decks/Tide.ydk", "data/decks/New.ydk"} <= set(zipfile.ZipFile(out).namelist())


@pytest.mark.skipif(process_lock.fcntl is None, reason="locks of Linux and macOS")
@pytest.mark.parametrize("number", [errno.EAGAIN, errno.EWOULDBLOCK])
def test_a_lock_somebody_holds_is_busy(store, tmp_path, monkeypatch, number):
    monkeypatch.setattr(module, "BUSY_SECONDS", 0.1)
    _refusing(monkeypatch, number)
    with pytest.raises(CollectionBusyError):
        store.update_collection("main.json", lambda c: True)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs rights that hold")
@pytest.mark.parametrize("used", [False, True], ids=["never locked", "locked before"])
def test_a_read_only_data_folder_can_be_backed_up(store, tmp_path_factory, tmp_path, used):
    data = tmp_path_factory.mktemp("all") / "data"
    shutil.copytree(tmp_path / "collections", data / "collections")
    for name in ("operations", "imports", "ledger"):
        (data / name).mkdir()
    (data / "ledger" / "journal.jsonl").write_text("")
    if not used:
        shutil.rmtree(data / "collections" / ".locks")
    paths = [data, *data.rglob("*")]
    for path in paths:
        path.chmod(0o555 if path.is_dir() else 0o444)
    out = tmp_path / "out" / "b.zip"
    try:
        backup_service.export_bundle(str(out), str(data), check_overlay=False)
    finally:
        for path in paths:
            path.chmod(0o755 if path.is_dir() else 0o644)
    assert {"data/collections/main.json", "data/ledger/journal.jsonl"} <= set(zipfile.ZipFile(out).namelist())


def test_a_backup_leaves_nothing_behind_without_purchases(store, tmp_path):
    before = sorted(os.listdir(tmp_path))
    backup_service.export_bundle(str(tmp_path / "out" / "b.zip"), str(tmp_path), check_overlay=False)
    assert sorted(os.listdir(tmp_path)) == sorted([*before, "out"])


def test_reading_does_not_wait_for_a_save_in_the_same_server(store, busy, monkeypatch):
    monkeypatch.setattr(module, "BUSY_SECONDS", 5.0)
    saving = threading.Thread(target=lambda: pytest.raises(CollectionBusyError, store.update_collection, "main.json", lambda c: True))
    saving.start()
    time.sleep(0.3)
    collection, revision = store.load_with_revision("main.json")
    assert saving.is_alive() and collection.name == "main" and revision
    saving.join()


def test_the_api_says_busy(api, monkeypatch):  # noqa: F811
    import main  # noqa: F401
    from src.api import common, routes_collections

    def busy_now(*_args, **_more):
        raise CollectionBusyError("main.json")
    monkeypatch.setattr(routes_collections, "_locked_apply", busy_now)
    monkeypatch.setattr(common.persistence_manager(), "load_with_revision", busy_now, raising=False)
    answer = api("GET", "/collections/main.json")
    assert answer.status_code == 503 and "Try again" in answer.json()["detail"] and answer.headers["Retry-After"]
    assert answer.headers["X-OpenYuGi-Nothing-Saved"] == "true"


def test_a_backup_does_not_start_while_something_is_saved(store, busy, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "BUSY_SECONDS", 0.2)
    with pytest.raises(backup_service.BackupError, match="try again"):
        backup_service.export_bundle(str(tmp_path / "out" / "b.zip"), str(tmp_path), check_overlay=False)
    assert os.listdir(tmp_path / "out") == []
