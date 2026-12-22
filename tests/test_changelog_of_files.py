"""An undo finds the collection that a change was made in, also when files were renamed, deleted or made again.
All cards and orders are invented."""

import json
from collections import Counter
from pathlib import Path

import pytest

from src.core import changelog_manager as changelogs
from src.core.changelog_manager import ChangelogManager
from src.core.models import Collection, CollectionCard
from src.core.persistence import PersistenceManager
from src.services.ledger.service import ConflictError, LedgerService
from src.services.operations import Operations
from src.services.undo_service import UndoService, save_and_log


def cards(quantity, card_id=1):
    entry = {"condition": "Near Mint", "language": "EN", "first_edition": False, "quantity": quantity, "storage_location": "Box"}
    variant = {"variant_id": str(card_id) * 32, "set_code": f"ABC-EN00{card_id}", "rarity": "Common", "image_id": card_id, "entries": [entry]}
    return [CollectionCard(card_id=card_id, name=f"Card {card_id}", variants=[variant])]


@pytest.fixture
def world(tmp_path, monkeypatch):
    log = ChangelogManager(str(tmp_path / "changelogs"))
    monkeypatch.setattr(changelogs, "changelog_manager", log)
    store = PersistenceManager(data_dir=str(tmp_path / "collections"), decks_dir=str(tmp_path / "decks"))
    return Operations(str(tmp_path / "operations"), ledger=LedgerService(str(tmp_path / "ledger" / "journal.jsonl")), store=store, changelog=log)


def make(world, name, quantity, card_id=1):
    world.store.create_collection(Collection(name=name, cards=cards(quantity, card_id)), name)


def held(world, name):
    return dict(Counter({c.card_id: sum(v.total_quantity for v in c.variants) for c in world.store.load_collection(name).cards}))


def take_all(world, name):
    """One operation that removes every card."""
    from src.services.operations import Parts

    def prepare(collection):
        collection.cards = []
        return Parts({}, "Took all")
    return world.run("take", prepare, collection=name).operation_id


@pytest.mark.parametrize("new", [(2, 1), (2, 2), None])
def test_the_old_name_can_be_another_file(world, new):
    make(world, "x.json", 2)
    gone = take_all(world, "x.json")
    world.store.rename_collection("x.json", "old.json")
    if new:
        make(world, "x.json", *new)
    before = held(world, "x.json") if new else None
    world.undo(gone)
    assert held(world, "old.json") == {1: 2} and (not new or held(world, "x.json") == before)


def test_two_files_swapped_their_names(world):
    make(world, "a.json", 2)
    make(world, "b.json", 3)
    first, second = take_all(world, "a.json"), take_all(world, "b.json")
    for old, new in (("a.json", "t.json"), ("b.json", "a.json"), ("t.json", "b.json")):
        world.store.rename_collection(old, new)
    world.undo(first)
    world.undo(second)
    assert held(world, "b.json") == {1: 2} and held(world, "a.json") == {1: 3}


def test_the_name_counts_if_no_changelog_knows_the_change(world):
    make(world, "x.json", 2)
    gone = take_all(world, "x.json")
    open(world.changelog._get_filepath("x.json"), "w").close()
    world.undo(gone)
    assert held(world, "x.json") == {1: 2}


@pytest.mark.parametrize("how", ["made", "renamed", "imported"])
def test_a_new_file_of_a_deleted_name_has_its_own_changes(world, how):
    make(world, "x.json", 2)
    gone = take_all(world, "x.json")
    world.store.delete_collection("x.json")
    if how == "renamed":
        make(world, "y.json", 5, 2)
        world.store.rename_collection("y.json", "x.json")
    elif how == "made":
        make(world, "x.json", 5, 2)
    else:
        world.store.save_collection(Collection(name="x", cards=cards(5, 2)), "x.json")
    assert world.changelog.load_raw_history("x.json") == []
    with pytest.raises(ConflictError, match="does not exist any more"):
        world.undo(gone)
    assert held(world, "x.json") == {2: 5}


@pytest.mark.parametrize("how", ["made", "brought back"])
def test_the_undo_of_a_deletion_brings_the_changes_back(world, how):
    make(world, "x.json", 2)
    collection = world.store.load_collection("x.json")
    collection.cards[0].variants[0].entries[0].quantity = 3
    save_and_log(world.store, world.changelog, collection, "x.json")
    held_then = world.store.load_collection("x.json")
    text = Path(world.store.data_dir, "x.json").read_text()
    world.store.delete_collection("x.json")
    make(world, "x.json", 1, 2)  # another one in between, with a change of its own
    other = world.store.load_collection("x.json")
    other.cards[0].variants[0].entries[0].quantity = 2
    save_and_log(world.store, world.changelog, other, "x.json")
    world.store.delete_collection("x.json")
    if how == "made":
        world.store.create_collection(Collection(**json.loads(held_then.model_dump_json())), "x.json")
    else:
        world.store.bring_back_collection("x.json", text, "the deletion")
    assert UndoService.undo_last(world.store, world.changelog, "x.json") is not None
    assert held(world, "x.json") == {1: 2}
