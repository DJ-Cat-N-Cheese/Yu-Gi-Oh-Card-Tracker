"""Undo reverts what a save did to the file, never what a page had wanted to do."""

import asyncio
import json
import random

import pytest

from src.services import collection_operations as ops
from src.services.collection_editor import CollectionEditor
from src.services.undo_service import UndoError, UndoService, record_change, save_and_log
from src.ui import save_conflict
from tests.page_env import CODE, VARIANT, api_card, copies, make, owned, pages, stacks  # noqa: F401
from tests.test_collection_file_guard import files  # noqa: F401

ARGS = dict(set_code=CODE, rarity="Common", image_id=1, variant_id=VARIANT)
KEY = dict(language="EN", condition="Near Mint", first_edition=False)


def change(tab, action):
    col, name = tab.page.editing()
    tab.page.record(col, name, [1], lambda: action(col), "Changed")
    tab.page.schedule_collection_save(col, name)


def remove_all(col):
    CollectionEditor.remove_from_storage(col, 1, VARIANT, **KEY, storage_location=stacks(col)[0].storage_location)


def move_one(col):
    assert CollectionEditor.move_card(col, api_card(), CODE, "Common", "EN", "Near Mint", False, None, "Box",
                                      quantity=1, image_id=1, variant_id=VARIANT)


def test_the_same_removal_on_two_tabs_is_undone_once(files):  # noqa: F811
    async def go():
        a, b = await files.open("bulk_add", "b.json"), await files.open("storage", "b.json")
        change(a, remove_all)
        change(b, remove_all)
        assert await a.page.flush_pending_save() and await b.page.flush_pending_save()
        assert copies(files.on_disk("b.json")) == 0
        assert len(files.log.load_history("b.json")) == 1  # the second save changed nothing
        tab = await files.open("bulk_add", "b.json")
        await tab.undo()
        await tab.undo()
        assert copies(files.on_disk("b.json")) == 9

    asyncio.run(go())


def test_undo_after_overwrite_with_mine(files, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(save_conflict, "_ask", lambda *args, **_kw: asked.append(args))

    async def go():
        mine, theirs = await files.open("bulk_add", "b.json"), await files.open("storage", "b.json")
        change(theirs, move_one)
        assert await theirs.page.flush_pending_save()
        change(mine, remove_all)
        assert not await mine.page.flush_pending_save()
        collection, name, conflict, pending = asked[0][:4]
        entries = pending.take(name)
        await save_conflict._save_frozen(collection, name, pending.manager, entries, force=True, confirmed=conflict)
        assert copies(files.on_disk("b.json")) == 0
        tab = await files.open("bulk_add", "b.json")
        await tab.undo()
        assert sorted((e.storage_location, e.quantity) for e in stacks(files.on_disk("b.json")) if e.storage_location) \
            == [("Box", 1)] and copies(files.on_disk("b.json")) == 9
        await tab.undo()
        assert [(e.storage_location, e.quantity) for e in stacks(files.on_disk("b.json"))] == [(None, 9)]
        assert not await tab.undo() and copies(files.on_disk("b.json")) == 9

    asyncio.run(go())


def test_separate_edits_stay_separate_undo_steps(files):  # noqa: F811
    async def go():
        tab = await files.open("collection", "a.json")
        tab.edit(quantity=3)
        tab.edit(quantity=7)
        assert await tab.page.flush_pending_save()
        await tab.undo()
        assert copies(files.on_disk("a.json")) == 3
        await tab.undo()
        assert copies(files.on_disk("a.json")) == 1

    asyncio.run(go())


def test_save_and_log_works_without_a_page(files):  # noqa: F811
    mine, theirs = files.pm.load_collection("a.json"), files.pm.load_collection("a.json")
    stacks(theirs)[0].quantity = 3
    files.pm.save_collection(theirs, "a.json")
    stacks(mine)[0].quantity = 2
    assert len(save_and_log(files.pm, files.log, mine, "a.json", description="Opened a pack")) == 1
    entry = files.log.get_last_change("a.json")
    assert entry["description"] == "Opened a pack"
    stack = entry["changes"][0]["stacks"][0]
    assert (stack["before"]["quantity"], stack["after"]["quantity"]) == (3, 4)  # the file, not the caller's 1 -> 2
    assert save_and_log(files.pm, files.log, mine, "a.json", description="Nothing") == []


@pytest.mark.parametrize("action, now, reason", [
    (dict(quantity=5), 3, "no longer there"),           # added 2, meanwhile removed elsewhere
    (dict(quantity=1), 3, "may be back already"),       # removed 2, meanwhile overwritten with the old state
    (dict(quantity=0), 3, "may be back already"),
])
def test_undo_refuses_an_effect_that_is_not_in_the_file(files, action, now, reason):  # noqa: F811
    col = make("X", owned(1, {"quantity": 3}))
    files.pm.save_collection(col, "x.json")
    ops.edit_entry(col, ops.EntryRef(card_id=1, variant_id=VARIANT), action)
    save_and_log(files.pm, files.log, col, "x.json")
    files.pm.save_collection(make("X", owned(1, {"quantity": now})), "x.json")  # not logged
    with pytest.raises(UndoError, match=reason):
        UndoService.undo_last(files.pm, files.log, "x.json")
    assert copies(files.on_disk("x.json")) == now and len(files.log.load_history("x.json")) == 1


def test_undo_refuses_an_edit_that_was_changed_again(files):  # noqa: F811
    col = make("X", owned(1, {"quantity": 3, "purchase_price": 2.0}))
    files.pm.save_collection(col, "x.json")
    stacks(col)[0].purchase_price = 4.0
    save_and_log(files.pm, files.log, col, "x.json")
    stacks(col)[0].purchase_price = 6.0
    files.pm.save_collection(col, "x.json")
    with pytest.raises(UndoError, match="changed again"):
        UndoService.undo_last(files.pm, files.log, "x.json")


# --------------------------------------------------------------------------- entries of older versions

OLD = dict(card_id=1, name="Card 1", set_code=CODE, rarity="Common", image_id=1, variant_id=VARIANT, **KEY)


def rows(col):
    return sorted((str(e.storage_location), e.condition, e.quantity, e.purchase_price) for e in stacks(col))


def test_old_entries_name_one_of_several_storages():
    col = make("A", owned(1, {"quantity": 10}, {"quantity": 5, "storage_location": "Box", "purchase_price": 3.0}))
    UndoService.apply_inverse(col, dict(type="single", action="ADD", quantity=2,
                                        card_data={**OLD, "storage_location": "Box"}))
    assert rows(col) == [("Box", "Near Mint", 3, 3.0), ("None", "Near Mint", 10, None)]


def test_old_moves_updates_and_imports_can_be_undone():
    col = make("A", owned(1, {"quantity": 2, "storage_location": "Box"}, {"quantity": 1}))
    UndoService.apply_inverse(col, dict(type="batch", changes=[
        dict(action="REMOVE", quantity=1, card_data={**OLD, "storage_location": "Box", "storage_position": "P1"}),
        dict(action="ADD", quantity=1, card_data={**OLD, "storage_location": None, "storage_position": None})]))
    assert copies(col) == 3

    col = make("A", owned(1, {"quantity": 3, "condition": "Played", "storage_location": "Box", "purchase_price": 4.0}))
    UndoService.apply_inverse(col, dict(type="batch", changes=[dict(
        action="UPDATE", quantity=3, card_data={**OLD, "condition": "Played", "storage_location": "Box"},
        old_data=dict(**KEY, storage_location=None))]))
    assert rows(col) == [("None", "Near Mint", 3, 4.0)]

    col = make("A", owned(1, {"quantity": 3}))
    UndoService.apply_inverse(col, dict(type="batch", changes=[
        dict(action="ADD", quantity=3, card_data={**OLD, "variant_id": None})]))
    assert copies(col) == 0


def test_an_old_entry_without_the_position_is_refused():
    col = make("A", owned(1, {"quantity": 3, "storage_location": "Box", "storage_position": "P1"}))
    with pytest.raises(UndoError):
        UndoService.apply_inverse(col, dict(type="single", action="ADD", quantity=1,
                                            card_data={**OLD, "storage_location": "Box"}))


# --------------------------------------------------------------------------- random histories, fixed seeds


def state(col):
    return sorted((str(e.storage_location), str(e.storage_position), e.condition, e.quantity,
                   round(e.purchase_price or 0, 5), e.priced_quantity or 0, e.purchase_date or "") for e in stacks(col))


def random_start(rng):
    entries = []
    for place, position in ((None, None), ("A", None), ("A", "P1"), ("B", None), ("B", "P1")):
        if rng.random() < .6:
            entry = dict(quantity=rng.randint(1, 4), storage_location=place, storage_position=position,
                         purchase_price=rng.choice([None, 0.0, 2.0, 7.0]))
            if entry["purchase_price"] and rng.random() < .5:
                entry["priced_quantity"] = rng.randint(1, entry["quantity"])
            entries.append(entry)
    return make("A", *([owned(1, *entries)] if entries else []), storages=["A", "B"])


def random_step(rng, col):
    held, kind = stacks(col), rng.choice(["add", "remove", "set", "move", "edit", "price"])
    if kind == "add" or not held:
        CollectionEditor.apply_change(col, api_card(), quantity=rng.randint(1, 3), mode="ADD", **KEY, **ARGS,
                                      storage_location=rng.choice([None, "A", "B"]),
                                      purchase_price=rng.choice([None, 1.0, 3.0]))
        return
    entry = rng.choice(held)
    at = dict(language="EN", condition=entry.condition, first_edition=False, storage_location=entry.storage_location,
              storage_position=entry.storage_position)
    if kind == "remove":
        CollectionEditor.apply_change(col, api_card(), quantity=-rng.randint(1, entry.quantity), mode="ADD", **at, **ARGS)
    elif kind == "set":
        CollectionEditor.apply_change(col, api_card(), quantity=rng.randint(0, 5), mode="SET", **at, **ARGS)
    elif kind == "move":
        CollectionEditor.move_card(col, api_card(), CODE, "Common", "EN", entry.condition, False,
                                   entry.storage_location, rng.choice([None, "A", "B"]),
                                   quantity=rng.randint(1, entry.quantity), image_id=1, variant_id=VARIANT,
                                   from_position=entry.storage_position, to_position=None)
    elif kind == "edit":
        CollectionEditor.update_stack(col, 1, VARIANT, **at, changes=rng.choice(
            [{"condition": "Played"}, {"condition": "Near Mint"}, {"storage_location": "B"}]))
    else:
        ops.edit_entry(col, ops.EntryRef(card_id=1, variant_id=VARIANT, **at),
                       {"purchase_price": rng.choice([4.0, None])})


def test_undoing_a_random_history_backwards_restores_every_state():
    for seed in range(400):
        rng = random.Random(seed)
        col, history = random_start(rng), []
        for _ in range(rng.randint(1, 8)):
            before = state(col)
            _, records = record_change(col, [1], lambda: random_step(rng, col))
            if records:
                history.append((before, json.loads(json.dumps({"type": "batch", "changes": records}))))
        for before, entry in reversed(history):
            UndoService.apply_inverse(col, entry)
            assert state(col) == before, seed


def test_undo_after_unlogged_changes_is_exact_or_refused():
    refused = 0
    for seed in range(800):
        rng = random.Random(seed)
        col = random_start(rng)
        start = copies(col)
        _, records = record_change(col, [1], lambda: random_step(rng, col))
        logged = copies(col) - start
        for _ in range(rng.randint(1, 3)):
            random_step(rng, col)
        undone = col.working_copy()
        try:
            UndoService.apply_inverse(undone, {"type": "batch", "changes": records})
        except UndoError:
            refused += 1
            continue
        assert copies(undone) == copies(col) - logged, seed
        assert all(0 < e.quantity and (e.priced_quantity or 0) <= e.quantity for e in stacks(undone)), seed
    assert 0 < refused < 800
