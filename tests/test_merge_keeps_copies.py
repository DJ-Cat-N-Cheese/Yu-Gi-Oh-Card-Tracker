"""Merging two people's changes never doubles or loses a card (rule: docs/History.md, "Concurrent edits")."""

import random
from collections import Counter

import pytest

from src.core.save_merge import SaveConflictError
from src.services import collection_operations as ops
from src.services.collection_editor import CollectionEditor
from tests.page_env import CODE, VARIANT, api_card, copies, make, owned, pages, stacks  # noqa: F401

ARGS = dict(set_code=CODE, rarity="Common", image_id=1, variant_id=VARIANT)


def edit(**changes):
    return lambda col: ops.edit_entry(col, ops.EntryRef(card_id=1, variant_id=VARIANT, storage_location="A"), changes)


def on_file(col):
    return Counter({(e.storage_location, e.condition, e.language): e.quantity for e in stacks(col)})


def both(env, start, mine, theirs):
    """``(my copy, their copy)`` of one file; theirs is saved, mine is not yet."""
    env.pm.save_collection(start, "x.json", save_as=True)
    m, t = env.pm.load_collection("x.json"), env.pm.load_collection("x.json")
    mine(m)
    theirs(t)
    env.pm.save_collection(t, "x.json")
    return m, t


UNCLEAR = {
    "condition and move": (edit(condition="Played"), edit(storage_location="B")),
    "condition and language": (edit(condition="Played"), edit(language="DE")),
    "two conditions": (edit(condition="Played"), edit(condition="Damaged")),
    "two moves": (edit(storage_location="C"), edit(storage_location="B")),
    "condition and removal": (edit(condition="Played"), edit(quantity=0)),
    "move and removal": (edit(storage_location="B"), edit(quantity=0)),
    "condition and part removed": (edit(condition="Played"), edit(quantity=1)),
    "one copy removed on both sides": (edit(quantity=1), edit(quantity=1)),
    "move and new price": (edit(storage_location="B"), edit(purchase_price=7.0)),
    "removal and new price": (edit(quantity=0), edit(purchase_price=7.0)),
}


@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("case", UNCLEAR)
def test_two_changes_to_the_same_copies_are_a_conflict(pages, case, swap):  # noqa: F811
    mine, theirs = UNCLEAR[case][::-1] if swap else UNCLEAR[case]
    start = make("X", owned(1, {"quantity": 2, "storage_location": "A", "purchase_price": 5.0}), storages=["A", "B", "C"])
    m, t = both(pages, start, mine, theirs)
    wanted = m.model_dump()
    with pytest.raises(SaveConflictError) as conflict:
        pages.pm.save_collection(m, "x.json")
    assert pages.on_disk("x.json").model_dump() == t.model_dump() and m.model_dump() == wanted
    pages.pm.save_collection(m, "x.json", force=True, confirmed=conflict.value)
    assert pages.on_disk("x.json").model_dump() == wanted  # exactly what the user saw and confirmed


def test_the_same_change_on_two_pages_counts_once(pages):  # noqa: F811
    for change, left in ((edit(quantity=0), {}), (edit(storage_location="B"), {("B", "Near Mint", "EN"): 2}),
                         (edit(condition="Played"), {("A", "Played", "EN"): 2})):
        start = make("X", owned(1, {"quantity": 2, "storage_location": "A"}), storages=["A", "B"])
        m, _t = both(pages, start, change, change)
        pages.pm.save_collection(m, "x.json")
        assert on_file(pages.on_disk("x.json")) == left


def test_overwrite_with_mine_keeps_changes_to_other_cards(pages):  # noqa: F811
    start = make("X", owned(1, {"quantity": 8, "storage_location": "A"}),
                 owned(2, {"quantity": 1}, code="TST-EN002"), storages=["A", "B"])

    def theirs(col):
        edit(quantity=6)(col)
        stacks(col)[1].quantity = 4

    m, _t = both(pages, start, edit(storage_location="B"), theirs)
    with pytest.raises(SaveConflictError) as conflict:
        pages.pm.save_collection(m, "x.json")
    assert "your version has 8 copies" in str(conflict.value) and "the saved one 6" in str(conflict.value)
    pages.pm.save_collection(m, "x.json", force=True, confirmed=conflict.value)
    saved = pages.on_disk("x.json")
    assert {(e.storage_location, e.quantity) for e in stacks(saved)} == {("B", 8), (None, 4)}


def test_overwrite_is_only_valid_for_the_state_the_user_was_asked_about(pages):  # noqa: F811
    start = make("X", owned(1, {"quantity": 2, "storage_location": "A"}), storages=["A", "B"])
    m, t = both(pages, start, edit(storage_location="B"), edit(quantity=1))
    with pytest.raises(SaveConflictError) as first:
        pages.pm.save_collection(m, "x.json")
    edit(condition="Damaged")(t)
    pages.pm.save_collection(t, "x.json")
    with pytest.raises(SaveConflictError) as second:
        pages.pm.save_collection(m, "x.json", force=True, confirmed=first.value)
    assert [(e.condition, e.quantity) for e in stacks(pages.on_disk("x.json"))] == [("Damaged", 1)]
    pages.pm.save_collection(m, "x.json", force=True, confirmed=second.value)
    assert copies(pages.on_disk("x.json")) == 2


def test_a_failed_write_after_a_merge_can_be_repeated(pages, monkeypatch):  # noqa: F811
    start = make("X", owned(1, {"quantity": 1, "storage_location": "A"}), storages=["A"])
    m, _t = both(pages, start, edit(quantity=3), edit(quantity=2))

    def full(*_args):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(pages.pm, "_atomic_write_text", full)
        with pytest.raises(OSError):
            pages.pm.save_collection(m, "x.json")
    assert copies(m) == 3
    pages.pm.save_collection(m, "x.json")
    assert copies(pages.on_disk("x.json")) == copies(m) == 4


# --------------------------------------------------------------------------- random changes against a model
#
# The model knows nothing about the merge. It is a counter of copies per
# (storage, condition) and notes, for every step, which copies really came,
# went or changed place. From two such notes it says what must be in the file.

PLACES = [None, "A", "B"]
CONDITIONS = ["Near Mint", "Played"]


class Side:
    def __init__(self, rng, col, start):
        self.rng, self.col, self.copies, self.added, self.removed = rng, col, Counter(start), 0, 0

    def step(self):
        held = sorted((key for key, n in self.copies.items() if n), key=str)
        kind = self.rng.choice(["add", "remove", "move", "edit"]) if held else "add"
        if kind == "add":
            key, n = (self.rng.choice(PLACES), self.rng.choice(CONDITIONS)), self.rng.randint(1, 3)
            self._change(key, n)
            self.copies[key] += n
            self.added += n
            return
        key = place, condition = self.rng.choice(held)
        n = self.rng.randint(1, self.copies[key])
        if kind == "remove":
            self._change(key, -n)
            self.removed += n
            target = None
        elif kind == "move":
            target = (self.rng.choice([p for p in PLACES if p != place]), condition)
            assert CollectionEditor.move_card(self.col, api_card(), CODE, "Common", "EN", condition, False, place,
                                              target[0], quantity=n, image_id=1, variant_id=VARIANT)
        else:
            n = self.copies[key]
            target = (place, next(c for c in CONDITIONS if c != condition))
            ops.edit_entry(self.col, ops.EntryRef(card_id=1, variant_id=VARIANT, storage_location=place,
                                                  condition=condition), {"condition": target[1]})
        self.copies[key] -= n
        if target:
            self.copies[target] += n

    def _change(self, key, n):
        CollectionEditor.apply_change(self.col, api_card(), quantity=n, language="EN", condition=key[1],
                                      first_edition=False, mode="ADD", storage_location=key[0], **ARGS)

    def result(self):
        return +self.copies


def counted(col):
    return +Counter({(e.storage_location, e.condition): e.quantity for e in stacks(col)})


def test_random_changes_on_two_sides_match_an_independent_model(pages):  # noqa: F811
    seen = Counter()
    for seed in range(600):
        rng = random.Random(seed)
        start = Counter({(place, "Near Mint"): rng.randint(0, 4) for place in PLACES})
        entries = [{"quantity": n, "storage_location": place} for (place, _c), n in start.items() if n]
        pages.pm.save_collection(make("X", *([owned(1, *entries)] if entries else []), storages=["A", "B"]), "x.json",
                                 save_as=True)
        mine, theirs = (Side(rng, pages.pm.load_collection("x.json"), start) for _ in range(2))
        for side in (mine, theirs):
            for _ in range(rng.randint(1, 3)):
                side.step()
            assert counted(side.col) == side.result(), seed  # model and services agree on one side
        pages.pm.save_collection(theirs.col, "x.json")

        both_took = [k for k, n in start.items() if mine.copies[k] < n and theirs.copies[k] < n]
        same = mine.result() == theirs.result()
        emptied = both_took and same and sum(mine.result().values()) <= sum(start.values()) and not any(
            mine.copies[k] for k in both_took)
        try:
            pages.pm.save_collection(mine.col, "x.json")
        except SaveConflictError as conflict:
            assert both_took and not emptied, seed  # asked only if both took copies out of one stack
            assert counted(pages.on_disk("x.json")) == theirs.result(), seed
            pages.pm.save_collection(mine.col, "x.json", force=True, confirmed=conflict)
            assert counted(pages.on_disk("x.json")) == mine.result(), seed
            seen["conflict"] += 1
            continue
        saved = counted(pages.on_disk("x.json"))
        if emptied:
            assert saved == mine.result(), seed
            seen["same change"] += 1
            continue
        assert not both_took, seed
        assert sum(saved.values()) == (sum(start.values()) + mine.added - mine.removed
                                       + theirs.added - theirs.removed), seed
        assert saved == +Counter({k: mine.copies[k] + theirs.copies[k] - start[k]
                                  for k in {*start, *mine.copies, *theirs.copies}}), seed
        seen["merged"] += 1
    assert min(seen["merged"], seen["conflict"]) > 100 and seen["same change"], seen
