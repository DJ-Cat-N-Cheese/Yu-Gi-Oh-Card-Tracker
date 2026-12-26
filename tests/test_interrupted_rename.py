"""The server is stopped while a collection gets another name: at the next start it is there, and once."""

import builtins
import json
import multiprocessing
import os
import shutil
import threading

import pytest

from src.core import persistence as module
from src.core.audit import audit
from src.core.changelog_manager import changelog_manager
from src.core.models import Collection, CollectionCard
from src.core.persistence import PersistenceManager
from src.services import preferences, scan_journal
from src.services.collection_merges import CollectionMerges
from src.services.scan_filing import follow_rename
from tests.scan_helpers import Scanner

SPAWN = multiprocessing.get_context("spawn")


class Stopped(BaseException):
    pass


@pytest.fixture
def store(tmp_path):
    store = PersistenceManager(str(tmp_path / "collections"), str(tmp_path / "decks"))
    store.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name="Test Dragon")]), "Main.json")
    return store


def ids(store, name):
    return [card.card_id for card in store.load_collection(name).cards]


def leftover(store):
    path = os.path.join(store.data_dir, "Main.json")
    os.rename(path, path + ".renaming")


def test_a_leftover_gets_its_old_name_back(store):
    leftover(store)
    assert store.list_collections() == []
    store.finish_renames()
    assert store.list_collections() == ["Main.json"] and ids(store, "Main.json") == [1]
    assert not [name for name in os.listdir(store.data_dir) if "renaming" in name]


def test_a_stop_while_the_new_file_is_written(store, monkeypatch):
    def stopped(*_, **__):
        raise Stopped

    with monkeypatch.context() as patch:
        patch.setattr(store, "_atomic_write_text", stopped)
        with pytest.raises(Stopped):
            store.rename_collection("Main.json", "MAIN.json", "MAIN")
    PersistenceManager(store.data_dir, store.decks_dir).finish_renames()
    [there] = store.list_collections()
    assert module.same_name(there) == "main.json" and ids(store, there) == [1]


@pytest.mark.parametrize("taken", ["Main.json", "MAIN.json"])
def test_a_name_that_is_taken_is_left_alone_and_nothing_is_lost_or_comes_back(store, taken):
    leftover(store)
    store.save_collection(Collection(name="Newer", cards=[CollectionCard(card_id=2, name="Test Knight")]), taken)
    store.finish_renames()
    assert store.list_collections() == [taken] and ids(store, taken) == [2]
    [kept] = [name for name in os.listdir(store.data_dir) if name.startswith("Main.json.before-")]
    with open(os.path.join(store.data_dir, kept), encoding="utf-8") as file:
        assert "Test Dragon" in file.read()
    store.delete_collection(taken)
    store.finish_renames()
    assert store.list_collections() == []


def test_a_rename_that_is_under_way_is_not_taken_for_an_interrupted_one(store):
    path = os.path.join(store.data_dir, "Main.json")
    other = threading.Thread(target=store.finish_renames, daemon=True)
    with module.exclusive_files(path):  # as rename_collection holds it
        leftover(store)
        other.start()
        other.join(0.5)
        assert other.is_alive() and os.listdir(store.data_dir).count("Main.json.renaming") == 1, "it waits"
        os.rename(path + ".renaming", os.path.join(store.data_dir, "MAIN.json"))
    other.join(10)
    assert not other.is_alive() and store.list_collections() == ["MAIN.json"]
    assert not [name for name in os.listdir(store.data_dir) if ".before-" in name]


def test_one_that_cannot_be_moved_does_not_stop_the_others(store, monkeypatch):
    leftover(store)
    store.save_collection(Collection(name="Second"), "Second.json")
    second = os.path.join(store.data_dir, "Second.json")
    os.rename(second, second + ".renaming")
    real = module.move_to_new

    def move(source, target):
        if "Main" in source:
            raise PermissionError(source)
        real(source, target)

    monkeypatch.setattr(module, "move_to_new", move)
    store.finish_renames()
    assert store.list_collections() == ["Second.json"]
    monkeypatch.undo()
    store.finish_renames()
    assert store.list_collections() == ["Main.json", "Second.json"]


# --------------------------------------------------------------------------- stopped before each single write


class World:
    """All that follows the name of a collection, in a folder of its own, as one server after the other finds it."""

    def __init__(self, folder, monkeypatch):
        self.root, self.data, self.patch = folder, folder / "data", monkeypatch
        for name in ("collections", "decks", "changelogs", "scans/cards"):
            (self.data / name).mkdir(parents=True)
        self.start()
        self.store.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name="Test Dragon")]), "main.json")
        self.store.save_collection(Collection(name="Other"), "other.json")
        (self.data / "changelogs" / "main.json.log").write_text('{"id": "a"}\n')
        self.log = changelog_manager._get_filepath
        preferences.update_preferences({"collection": "main.json"})
        self.scans.update_settings({"collection": "main.json"})
        self.merges = CollectionMerges(self.store)
        self.merges.add("main.json", {"other.json": {}})

    def start(self):
        self.patch.setattr(module, "DATA_DIR", str(self.data))
        self.patch.setattr(changelog_manager, "data_dir", str(self.data / "changelogs"))
        audit.set_directory(str(self.data / "audit"))
        self.patch.setattr(scan_journal, "_unwritten", {})  # it is only in memory
        self.store = PersistenceManager(str(self.data / "collections"), str(self.data / "decks"))
        self.scans = Scanner(self.root / "scan").session
        self.patch.setattr(module, "locks_before_moving", [lambda: self.scans.lock])
        self.store.rename_listeners += [preferences.collection_renamed, lambda *names: follow_rename(self.scans, *names)]

    def stopped_before(self, number, step):
        """Run ``step`` until it wants to write for the ``number``-th time. Whether that came."""
        count = [0]

        def watched(real, writes=lambda *_, **__: True):
            def call(*args, **kwargs):
                if writes(*args, **kwargs):
                    count[0] += 1
                    if count[0] >= number:  # nothing is cleaned up either
                        raise Stopped
                return real(*args, **kwargs)
            return call

        with self.patch.context() as patch:
            for name in ("replace", "link", "remove", "rename"):
                patch.setattr(os, name, watched(getattr(os, name)))
            patch.setattr(builtins, "open", watched(open, lambda _file, mode="r", *_, **__: isinstance(mode, str) and mode[0] in "wax"))
            try:
                step()
            except Stopped:
                return True
        return False

    def check(self, new):
        files = [name for name in self.store.list_collections() if name != "other.json"]
        assert files in (["main.json"], [new]), files
        [name] = files
        assert ids(self.store, name) == [1] and self.store.load_collection(name).name == ("Main" if name == "main.json" else "New")
        assert preferences.load_preferences()["collection"] == self.scans.state.settings.collection == name
        assert open(self.log(name)).read() == '{"id": "a"}\n'
        assert self.merges._all()[0]["file"] == name
        renamed = [entry["entity_id"] for entry in audit.iter_entries() if entry["action"] == "rename"]
        assert sorted(renamed) == (sorted(["main.json", new]) if name == new else [])
        journal = self.data / "scans" / "moved_copies.jsonl"
        assert journal.read_text().count(f'"renamed_to":"{new}"') == (name == new)
        assert not [left for left in os.listdir(self.store.data_dir) if "renaming" in left or "before" in left]
        assert not list((self.data / "collections" / ".renames").glob("*.json"))
        return name


@pytest.mark.parametrize("new", ["new.json", "MAIN.json"])
def test_stopped_before_any_write_the_collection_is_there_once_and_everything_follows_it(tmp_path, monkeypatch, new):
    """Also if the next start is stopped before any of its writes."""
    seen, forward, stopped = set(), 0, True
    while stopped:
        forward, start, again = forward + 1, 0, True
        while again:
            start += 1
            world = World(tmp_path / f"{forward}-{start}", monkeypatch)
            stopped = world.stopped_before(forward, lambda: world.store.rename_collection("main.json", new, "New"))
            world.start()
            again = world.stopped_before(start, world.store.finish_renames)
            if again:
                world.start()
                world.store.finish_renames()
            seen.add(world.check(new))
            shutil.rmtree(world.root)
    assert forward > 10 and seen == {"main.json", new}


@pytest.mark.parametrize("changed", [False, True])
def test_an_old_note_does_not_move_a_new_collection_of_the_old_name(tmp_path, monkeypatch, changed):
    world = World(tmp_path / "reused", monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(world.store, "_forget_rename", lambda _: None)
        world.store.rename_collection("main.json", "new.json", "New")
    folder = world.data / "collections"
    shutil.copyfile(folder / "new.json", folder / "main.json")
    if changed:
        world.store.update_collection("main.json", lambda c: c.cards.append(CollectionCard(card_id=2, name="Test Knight")) or True)
    (world.data / "changelogs" / "main.json.log").write_text('{"id": "b"}\n')
    preferences.update_preferences({"collection": "main.json"})
    world.scans.update_settings({"collection": "main.json"})
    before = {name: (folder / name).read_bytes() for name in ("main.json", "new.json")}
    journal = world.data / "scans" / "moved_copies.jsonl"
    movements = journal.read_bytes()
    for _ in range(2):
        world.start()
        world.store.finish_renames()
        assert {name: (folder / name).read_bytes() for name in before} == before
        assert open(world.log("main.json")).read() == '{"id": "b"}\n'
        assert open(world.log("new.json")).read() == '{"id": "a"}\n'
        assert preferences.load_preferences()["collection"] == world.scans.state.settings.collection == "main.json"
        assert journal.read_bytes() == movements
        assert sorted(entry["entity_id"] for entry in audit.iter_entries() if entry["action"] == "rename") == ["main.json", "new.json"]
        assert not list((folder / ".renames").glob("*.json"))


@pytest.mark.parametrize("other", ["entity", "target", "operation"])
def test_a_different_rename_does_not_stop_recovery(tmp_path, monkeypatch, other):
    world = World(tmp_path / "other", monkeypatch)
    assert world.stopped_before(5, lambda: world.store.rename_collection("main.json", "new.json", "New"))
    note = json.loads(next((world.data / "collections" / ".renames").glob("*.json")).read_text())
    target = "other.json" if other == "target" else "new.json"
    audit.record("deck" if other == "entity" else "collection", "main.json", "rename",
                 before=note["before"], after={**note["after"], "filename": target}, metadata={"renamed_to": target},
                 correlation_id="different" if other == "operation" else note["change"])
    world.start()
    world.store.finish_renames()
    assert world.store.list_collections() == ["new.json", "other.json"]
    assert sum(entry["action"] == "rename" for entry in audit.iter_entries()) == 3


def test_if_both_were_changed_since_both_stay(tmp_path, monkeypatch):
    world = World(tmp_path / "both", monkeypatch)
    assert world.stopped_before(5, lambda: world.store.rename_collection("main.json", "new.json", "New"))
    assert world.store.list_collections() == ["main.json", "new.json", "other.json"]
    world.store.update_collection("new.json", lambda c: c.cards.append(CollectionCard(card_id=2, name="Test Knight")) or True)
    world.start()
    world.store.finish_renames()
    assert (ids(world.store, "main.json"), ids(world.store, "new.json")) == ([1], [1, 2])
    assert "so both were kept" in next(audit.iter_entries())["summary"]
    assert preferences.load_preferences()["collection"] == "main.json"
    world.store.finish_renames()
    assert world.store.list_collections() == ["main.json", "new.json", "other.json"]


def test_an_old_file_that_cannot_be_removed_leaves_no_second_collection(store, monkeypatch):
    real = os.remove

    def remove(path):
        if os.path.basename(path) == "Main.json":
            raise PermissionError(path)
        real(path)

    monkeypatch.setattr(module.os, "remove", remove)
    with pytest.raises(PermissionError):
        store.rename_collection("Main.json", "new.json")
    monkeypatch.undo()
    store.finish_renames()
    assert store.list_collections() == ["Main.json"] and ids(store, "Main.json") == [1]


def _killed_while_renaming(folder):
    store = PersistenceManager(os.path.join(folder, "collections"), os.path.join(folder, "decks"))
    store._write_renamed = lambda old, new, write, same: (store._atomic_write_text(new, write, new=True), os._exit(9))
    store.rename_collection("Main.json", "new.json", "New")


def _slow_rename(folder, there, go_on):
    store = PersistenceManager(os.path.join(folder, "collections"), os.path.join(folder, "decks"))
    write = store._write_renamed

    def slow(*args):
        there.set()
        go_on.wait(60)
        write(*args)

    store._write_renamed = slow
    store.rename_collection("Main.json", "new.json", "New")


def test_a_process_that_was_killed_leaves_one_collection_after_the_start_of_the_next(store, tmp_path):
    other = SPAWN.Process(target=_killed_while_renaming, args=(str(tmp_path),))
    other.start()
    other.join(60)
    assert other.exitcode == 9 and store.list_collections() == ["Main.json", "new.json"]
    store.finish_renames()
    assert store.list_collections() == ["new.json"] and ids(store, "new.json") == [1]


def test_a_start_leaves_a_rename_of_another_process_alone(store, tmp_path):
    there, go_on = SPAWN.Event(), SPAWN.Event()
    other = SPAWN.Process(target=_slow_rename, args=(str(tmp_path), there, go_on))
    other.start()
    assert there.wait(60)
    start = threading.Thread(target=store.finish_renames, daemon=True)
    start.start()
    start.join(0.5)
    assert start.is_alive() and os.listdir(os.path.join(store.data_dir, ".renames")), "it waits"
    go_on.set()
    other.join(60)
    start.join(20)
    assert other.exitcode == 0 and not start.is_alive() and store.list_collections() == ["new.json"] and ids(store, "new.json") == [1]
