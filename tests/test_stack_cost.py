"""Purchase cost of stacks: unknown stays unknown, and copies and known cost are
conserved by adding, moving, merging, editing and undoing (#608)."""

import itertools
import random

import pytest

from src.core.models import CollectionEntry
from src.core.stack_cost import Cost, entry_cost, merge_stack, take_copies
from src.services.collection_editor import CollectionEditor
from src.services.undo_service import UndoError, UndoService, record_change
from tests.page_env import CODE, VARIANT, api_card, copies, known_cost, make, owned, pages, stacks  # noqa: F401

ARGS = dict(set_code=CODE, rarity="Common", image_id=1, variant_id=VARIANT)


def add(col, quantity, storage=None, mode="ADD", **kwargs):
    return CollectionEditor.apply_change(col, api_card(), quantity=quantity, language="EN", condition="Near Mint",
                                         first_edition=False, mode=mode, storage_location=storage, **ARGS, **kwargs)


def move(col, source, target, quantity):
    return CollectionEditor.move_card(col, api_card(), CODE, "Common", "EN", "Near Mint", False, source, target,
                                      image_id=1, variant_id=VARIANT, quantity=quantity)


def test_a_priced_copy_does_not_price_the_unknown_ones():
    col = make("A", owned(1, {"quantity": 10}))
    add(col, 1, purchase_price=5.0)
    (entry,) = stacks(col)
    assert (entry.quantity, entry.priced_quantity, entry.purchase_price) == (11, 1, 5.0)


def test_unknown_copies_do_not_dilute_or_take_the_known_price():
    col = make("A", owned(1, {"quantity": 2, "purchase_price": 4.0}))
    add(col, 3)
    assert known_cost(col) == 8.0
    add(col, 2, purchase_price=10.0)
    (entry,) = stacks(col)
    assert (known_cost(col), entry.priced_quantity, entry.purchase_price) == (28.0, 4, 7.0)


def test_the_zero_written_by_older_versions_means_unknown():
    col = make("A", owned(1, {"quantity": 2, "purchase_price": 0.0}))
    add(col, 1, purchase_price=6.0)
    assert entry_cost(stacks(col)[0]) == Cost(1, 6.0)


def test_a_new_stack_has_an_unknown_price_not_zero():
    col = make("A")
    add(col, 2)
    assert stacks(col)[0].purchase_price is None


def test_merging_storages_keeps_the_total_cost():
    col = make("A", owned(1, {"quantity": 1, "storage_location": "A", "purchase_price": 10.0},
                          {"quantity": 1, "storage_location": "B", "purchase_price": 2.0},
                          {"quantity": 2, "storage_location": None}))
    CollectionEditor.clear_storage_location(col, "B", remap_to="A")
    CollectionEditor.clear_storage_location(col, "A")
    (entry,) = stacks(col)
    assert entry.quantity == 4 and entry_cost(entry) == Cost(2, 12.0)


def test_moving_keeps_cost_dates_and_scan_time():
    col = make("A", owned(1, {"quantity": 3, "storage_location": "A", "purchase_price": 7.5,
                              "purchase_date": "2026-01-01", "scanned_at": "2026-01-02T00:00:00"}))
    move(col, "A", "B", 1)
    assert sorted((e.storage_location, e.quantity, e.purchase_price, e.purchase_date, e.scanned_at)
                  for e in stacks(col)) == [
        ("A", 2, 7.5, "2026-01-01", "2026-01-02T00:00:00"), ("B", 1, 7.5, "2026-01-01", "2026-01-02T00:00:00")]


def test_random_moves_conserve_copies_and_cost_and_undo_returns_to_every_state():
    places = [None, "A", "B", "C"]

    def state(col):
        return sorted((str(e.storage_location), e.quantity, round(e.purchase_price or 0, 6), e.priced_quantity or 0)
                      for e in stacks(col))

    for seed in range(40):
        rng = random.Random(seed)
        col = make("A", owned(1, *[{"quantity": rng.randint(1, 5), "storage_location": place,
                                    "purchase_price": rng.choice([None, 0.0, 2.5, 7.0])} for place in places]))
        total, history = copies(col), []
        for _ in range(12):
            source, target = rng.sample(places, 2)
            held = sum(e.quantity for e in stacks(col) if e.storage_location == source)
            if not held:
                continue
            cost, before, quantity = known_cost(col), state(col), rng.randint(1, held)
            _, records = record_change(col, [1], lambda: move(col, source, target, quantity))
            assert copies(col) == total and known_cost(col) == pytest.approx(cost)
            history.append((before, {"type": "batch", "changes": records}))
        for before, change in reversed(history):
            UndoService.apply_inverse(col, change)
            assert state(col) == before


@pytest.mark.parametrize("a, b", list(itertools.product([None, 2.0], [None, 3.0])))
def test_merge_and_split_conserve_the_cost(a, b):
    one, two = CollectionEntry(quantity=2, purchase_price=a), CollectionEntry(quantity=3, purchase_price=b)
    total = entry_cost(one).total + entry_cost(two).total
    merge_stack(one, two)
    assert one.quantity == 5 and entry_cost(one).total == pytest.approx(total)
    taken = take_copies(one, 3)
    assert one.quantity == 2 and taken.total + entry_cost(one).total == pytest.approx(total)


# ------------------------------------------------------------------ undo (#608)


def recorded(col, change):
    _, records = record_change(col, [1], change)
    return {"type": "batch", "changes": records}


def test_undo_of_a_removal_brings_back_price_date_and_slot():
    known = {"quantity": 2, "purchase_price": 7.5, "purchase_date": "2026-01-01", "market_value": 9.0,
             "scanned_at": "2026-01-02T00:00:00", "storage_location": "A", "storage_position": "P1-S1"}
    col = make("A", owned(1, known))
    before = col.model_dump()
    change = recorded(col, lambda: add(col, 0, "A", mode="SET", storage_position="P1-S1"))
    assert not col.cards
    UndoService.apply_inverse(col, change)
    assert col.model_dump() == before


def test_undo_of_an_added_copy_takes_out_its_own_cost():
    col = make("A", owned(1, {"quantity": 2, "purchase_price": 4.0}))
    change = recorded(col, lambda: add(col, 1, purchase_price=10.0))
    add(col, 1, purchase_price=1.0)  # a later purchase stays
    UndoService.apply_inverse(col, change)
    assert (copies(col), known_cost(col)) == (3, 9.0)


def test_undo_refuses_when_the_copies_are_gone():
    col = make("A")
    change = recorded(col, lambda: add(col, 2, "A"))
    move(col, "A", "B", 2)
    with pytest.raises(UndoError, match="no longer there"):
        UndoService.apply_inverse(col, change)


def test_undo_of_an_entry_of_an_older_version_leaves_the_price_unknown():
    col = make("A")
    UndoService.apply_inverse(col, {"action": "REMOVE", "quantity": 2, "card_data": {
        "card_id": 1, "name": "Card 1", "language": "EN", "condition": "Near Mint", "first_edition": False, **ARGS}})
    (entry,) = stacks(col)
    assert (entry.quantity, entry.purchase_price) == (2, None)


def test_undo_through_the_file_restores_the_price_and_reverts_only_once(pages):  # noqa: F811
    pages.pm.save_collection(make("A", owned(1, {"quantity": 2, "purchase_price": 7.5})), "a.json")
    col = pages.pm.load_collection("a.json")
    _, (record,) = record_change(col, [1], lambda: add(col, 0, mode="SET"))
    pages.pm.save_collection(col, "a.json")
    pages.log.log_change("a.json", record["action"], record["card_data"], record["quantity"], record["stacks"])
    assert UndoService.undo_last(pages.pm, pages.log, "a.json")
    assert known_cost(pages.on_disk("a.json")) == 15.0
    assert UndoService.undo_last(pages.pm, pages.log, "a.json") is None
    assert copies(pages.on_disk("a.json")) == 2
