"""The server is stopped while the old collections of a merge are deleted or come back: the next start completes it."""

import shutil

import pytest

from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core import persistence
from src.services.collection_merges import CollectionMerges
from src.services.importers.merger import CollectionMerger
from src.web import app as web_app
from tests.test_interrupted_rename import World
from tests.web_helpers import server  # noqa: F401

OLD = ["one.json", "two.json"]


@pytest.fixture
def merged(tmp_path, monkeypatch):
    def make(name):
        world = World(tmp_path / name, monkeypatch)
        world.store.delete_collection("other.json")
        for file in OLD:
            entry = CollectionEntry(quantity=1, storage_location=file)
            world.store.save_collection(Collection(name=file, cards=[CollectionCard(card_id=2, name="Test Knight", variants=[
                CollectionVariant(variant_id="v", set_code="TDE-EN002", rarity="Common", entries=[entry])])]), file)
        moved = ({}, {})
        world.store.save_collection(CollectionMerger.merge(*map(world.store.load_collection, OLD), name="both", moved=moved), "both.json")
        world.before = contents(world)
        world.id = CollectionMerges(world.store).add("both.json", dict(zip(OLD, moved)))
        return world
    return make


def contents(world):
    return {name: (world.data / "collections" / name).read_bytes() for name in world.store.list_collections()}


def finish(world):
    CollectionMerges(world.store).finish()


@pytest.mark.parametrize("what", ["delete_sources", "restore_sources"])
def test_stopped_before_any_write_both_are_gone_or_both_are_back(merged, what):
    """Also if the next start is stopped before any of its writes."""
    seen, forward, stopped = set(), 0, True
    while stopped:
        forward, start, again = forward + 1, 0, True
        while again:
            start += 1
            world = merged(f"{forward}-{start}")
            if what == "restore_sources":
                CollectionMerges(world.store).delete_sources(world.id)
            stopped = world.stopped_before(forward, lambda: getattr(CollectionMerges(world.store), what)(world.id))
            world.start()
            again = world.stopped_before(start, lambda: finish(world))
            if again:
                world.start()
                finish(world)
            there = contents(world)
            old = [name for name in OLD if name in there]
            assert old in ([], OLD), (forward, start, old)
            seen.add(bool(old))
            assert there == {name: text for name, text in world.before.items() if name not in OLD or old}, "byte for byte"
            record = CollectionMerges(world.store)._get(world.id)
            assert not {"deleting", "restoring"} & {name for name, value in record.items() if value}
            if not old:  # it can still be undone
                CollectionMerges(world.store).restore_sources(world.id)
                assert contents(world) == world.before
            shutil.rmtree(world.root)
    assert forward > 10 and seen == {True, False}


def test_a_deletion_that_failed_or_was_given_up_is_not_done_at_the_next_start(merged, monkeypatch):
    world = merged("failed")
    merges = CollectionMerges(world.store)

    def full(*_):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(persistence.os, "remove", full)
        with pytest.raises(PermissionError):
            merges.delete_sources(world.id)
    finish(world)
    assert contents(world) == world.before
    number = 0
    while not merges._get(world.id).get("deleting"):  # stopped after it was noted, before the first one is gone
        number += 1
        world.stopped_before(number, lambda: merges.delete_sources(world.id))
    assert contents(world) == world.before
    with pytest.raises(ValueError, match="already"):
        merges.restore_sources(world.id)
    finish(world)
    assert contents(world) == world.before


def test_the_start_of_the_app_completes_it(server, merged, monkeypatch):  # noqa: F811
    world = merged("app")
    CollectionMerges(world.store).delete_sources(world.id)
    number = 0
    while "one.json" not in world.store.list_collections():
        number += 1
        world.stopped_before(number, lambda: CollectionMerges(world.store).restore_sources(world.id))
        world.start()
    assert "two.json" not in world.store.list_collections()
    monkeypatch.setattr(web_app, "persistence", world.store)
    with server.browser():
        pass
    assert contents(world) == world.before
