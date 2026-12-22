"""The server is stopped while a collection gets the same name in capitals: at the next start it is there again."""

import os
import threading

import pytest

from src.core import persistence as module
from src.core.models import Collection, CollectionCard
from src.core.persistence import PersistenceManager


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
