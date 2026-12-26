"""The server is stopped while the old collections of a merge are deleted or come back. Its next start changes nothing by
itself: the merge page shows what is there, and offers to bring back the rest."""

import shutil

import pytest

from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.services.collection_merges import CollectionMerges
from src.services.importers.merger import CollectionMerger
from src.web import app as web_app
from tests.test_interrupted_rename import World
from tests.web_helpers import server  # noqa: F401

OLD = ["one.json", "two.json"]


@pytest.fixture
def merged(tmp_path, monkeypatch):
    def make(name, sources=OLD):
        world = World(tmp_path / name, monkeypatch)
        for file in ("main.json", "other.json"):
            world.store.delete_collection(file)
        for file in sources:
            entry = CollectionEntry(quantity=1, storage_location=file)
            world.store.save_collection(Collection(name=file, cards=[CollectionCard(card_id=2, name="Test Knight", variants=[
                CollectionVariant(variant_id="v", set_code="TDE-EN002", rarity="Common", entries=[entry])])]), file)
        moved = ({}, {})
        world.store.save_collection(CollectionMerger.merge(*map(world.store.load_collection, sources), name="both", moved=moved), "both.json")
        world.before = contents(world)
        world.id = CollectionMerges(world.store).add("both.json", dict(zip(sources, moved)))
        return world
    return make


def contents(world):
    return {name: (world.data / "collections" / name).read_bytes() for name in world.store.list_collections()}


def offered(world):
    return next((one for one in CollectionMerges(world.store).still_there() if one["merge_id"] == world.id), None)


@pytest.mark.parametrize("press", ["restore_sources", "delete_sources"])
@pytest.mark.parametrize("what", ["delete_sources", "restore_sources"])
def test_as_long_as_only_one_is_there_the_page_offers_both_ways(merged, what, press):
    number, halves, stopped = 0, 0, True
    while stopped:
        number += 1
        world = merged(f"{number}")
        if what == "restore_sources":
            CollectionMerges(world.store).delete_sources(world.id)
        stopped = world.stopped_before(number, lambda: getattr(CollectionMerges(world.store), what)(world.id))
        world.start()
        there = [name for name in OLD if name in contents(world)]
        offer = offered(world)
        assert bool(offer) == bool(there), number  # both gone: it is the end of a deletion, or its Undo had not begun
        if len(there) == 1:
            halves += 1
            assert set(OLD) - set(there) <= set(offer["back"]) and not set(offer["left"]) - set(there)
            getattr(CollectionMerges(world.store), press)(world.id)
            if press == "restore_sources":
                assert contents(world) == world.before and offered(world)["back"] == [] and offered(world)["left"] == OLD
            else:
                assert list(contents(world)) == ["both.json"] and offered(world) is None
        shutil.rmtree(world.root)
    assert number > 5 and halves > 1


@pytest.mark.parametrize("old, taken", [("one.json", "ONE.json"), ("Straße.json", "STRASSE.json")])
def test_a_name_that_differs_only_in_case_blocks_bringing_back_the_old_collection(merged, old, taken):
    world = merged("collision", [old, "two.json"])
    merges = CollectionMerges(world.store)
    merges.delete_sources(world.id)
    second = merges._get(world.id)["sources"][1]
    world.store.bring_back_collection("two.json", second["content"], second["gone"])
    assert offered(world)["back"] == [old]
    world.store.save_collection(Collection(name="Another"), taken)
    assert offered(world)["back"] == [] and offered(world)["left"] == ["two.json"]


def test_only_what_can_come_back_is_offered(merged):
    world = merged("offer")
    merges = CollectionMerges(world.store)
    assert (offered(world)["left"], offered(world)["back"]) == (OLD, [])
    world.store.delete_collection("one.json")  # by hand: it comes back from the list of deleted collections
    assert (offered(world)["left"], offered(world)["back"]) == (["two.json"], [])
    number, world = 0, merged("taken")
    merges = CollectionMerges(world.store)
    while "one.json" in contents(world):
        number += 1
        world.stopped_before(number, lambda: merges.delete_sources(world.id))
    assert offered(world)["back"] == ["one.json"]
    world.store.save_collection(Collection(name="Another"), "one.json")
    assert offered(world)["back"] == []


@pytest.mark.parametrize("gone", [[], ["one.json"], OLD])
@pytest.mark.parametrize("mark", [{"deleting": "earlier"}, {"restoring": True}, {"undoing": "both.json"}, {"undoing": "earlier.json"}])
def test_a_start_of_the_app_ignores_notes_that_were_left_behind(server, merged, monkeypatch, mark, gone):  # noqa: F811
    world = merged("notes")
    merges = CollectionMerges(world.store)
    if gone:
        merges.delete_sources(world.id)
    for file in OLD if gone == ["one.json"] else ():
        if file not in gone:
            source = next(one for one in merges._get(world.id)["sources"] if one["file"] == file)
            world.store.bring_back_collection(file, source["content"], source["gone"])
    record = merges._get(world.id)
    for source in record["sources"]:
        source["content"] = source["content"] or world.before[source["file"]].decode()
    merges._write({**record, **mark})
    there, note = contents(world), merges._path(world.id)
    written = open(note).read()
    world.start()
    monkeypatch.setattr(web_app, "persistence", world.store)
    with server.browser():
        pass
    assert contents(world) == there and open(note).read() == written
    assert sorted(there) == sorted({"both.json", *OLD} - set(gone))


@pytest.mark.parametrize("new", ["all.json", "BOTH.json"])
@pytest.mark.parametrize("changed", [False, True])
def test_an_undo_that_was_stopped_does_not_say_that_a_renamed_collection_is_gone(merged, new, changed):
    world = merged("undo")
    merges, number = CollectionMerges(world.store), 0
    while not merges._get(world.id).get("undoing"):
        number += 1
        assert world.stopped_before(number, lambda: merges.undo(world.id))
    assert contents(world) == world.before, "nothing is deleted yet"
    world.start()
    merges = CollectionMerges(world.store)
    world.store.rename_collection("both.json", new, "All")
    if changed:
        world.store.update_collection(new, lambda one: one.cards.append(CollectionCard(card_id=3, name="Test Dragon")) or True)
    there = contents(world)
    for _ in range(2):
        with pytest.raises(ValueError, match=f"^{new.removesuffix('.json')} is still there"):
            merges.undo(world.id)
        assert contents(world) == there and sorted(there) == sorted([new, *OLD])
        assert offered(world)["file"] == new and offered(world)["left"] == OLD
