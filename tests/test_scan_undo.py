"""Undo over long random sequences, compared with a simple model.

The model keeps, for every step, what the cards it touched were like before and after. A step can be undone exactly if
its cards are still as it left them, and then they are as they were before it.
"""

from __future__ import annotations

import random
from typing import Any, Dict, List, Optional, Tuple

import pytest

from src.services.review_desk import Answer
from src.services.scan_session import PictureKept, SessionError
from tests.scan_helpers import Scanner, seen, shows, value

SHOWN = ("state", "set_code", "rarity", "language", "first_edition", "condition", "storage", "position", "skipped", "quantity")
Card = Optional[Tuple[Any, ...]]


class Checked:
    """A session and its model."""

    def __init__(self, folder: Any, seed: int) -> None:
        self.random, self.scanner = random.Random(seed), Scanner(folder)
        self.session, self.desk = self.scanner.session, self.scanner.desk
        self.steps: Dict[str, Dict[str, Tuple[Card, Card]]] = {}  # in order
        self.saves: List[Tuple[str, List[Any]]] = []
        self.count = 0
        self.session.update_settings({"auto_slot": {"enabled": True}})

    def cards(self) -> Dict[str, Card]:
        """A removed card and one that never was look the same, except where Review can open it again."""
        return {i.id: tuple(getattr(i, name) for name in SHOWN) for i in self.scanner.items() if i.state != "removed"}

    def choose(self, *states: str) -> List[Any]:
        found = [i for i in self.scanner.items() if i.state in states]
        return self.random.sample(found, min(len(found), self.random.randint(1, 3)))

    def do(self, work: Any) -> None:
        """A step, whose cards the model compares before and after."""
        known, before = {e["id"] for e in self.session.undo_list(limit=999) if not e["operation_id"]}, self.cards()
        work()
        after = self.cards()
        added = [e["id"] for e in self.session.undo_list(limit=999) if e["id"] not in known and not e["operation_id"]]
        changed = {i: (before.get(i), after.get(i)) for i in {**before, **after} if before.get(i) != after.get(i)
                   and (before.get(i) or [""])[0] != "saved"}  # clearing the list of a saved card is no step
        if changed:
            assert len(added) == 1
            self.steps[added[0]] = changed

    # -- what can happen
    def scan(self) -> None:
        self.count += 1
        unclear = self.random.random() < 0.5
        self.do(lambda: self.scanner.scan(shows(seen(f"card{self.count}", **(dict(reason="rarity", rarity=value(None)) if unclear else {}))), began="laid"))

    def edit(self) -> None:
        if cards := self.choose("ready", "needs_review"):
            what = self.random.choice([{"condition": self.random.choice(["Good", "Poor", "Played"])}, {"storage": f"Box {self.random.randint(1, 9)}"}])
            self.do(lambda: self.session.edit([c.id for c in cards], what))

    def copy(self) -> None:
        for card in self.choose("ready", "needs_review")[:1]:
            self.do(lambda: self.session.add_copy(card.id))

    def remove(self) -> None:
        if cards := self.choose("ready", "needs_review"):
            self.do(lambda: self.session.remove([c.id for c in cards]))

    def clear(self) -> None:
        if self.random.random() < 0.3:
            self.do(self.session.clear)

    def skip(self) -> None:
        for card in self.choose("needs_review")[:1]:
            self.do(lambda: self.desk.skip(card.id))

    def answer(self) -> None:
        if cards := self.choose("needs_review"):
            said = Answer(rarity=self.random.choice(["Common", "Ultra Rare"]), image_id=1, quantity=self.random.choice([None, 1, 2, 3]))
            self.do(lambda: self.desk.resolve([c.id for c in cards], said))

    def save(self) -> None:
        ready = self.session.ready()
        if ready and self.random.random() < 0.5:
            self.count += 1
            operation, before = f"op{self.count}", self.cards()
            for card in self.session.mark_saved([c.id for c in ready], operation, "main.json"):
                self.session.pictures_stored({card.id: PictureKept()}, [card])
            self.saves.append((operation, [ready, {c.id: before[c.id] for c in ready}]))

    def unsave(self) -> None:
        if self.saves:
            operation, (ready, before) = self.saves.pop(self.random.randrange(len(self.saves)))
            self.session.mark_unsaved(ready, operation)
            now = self.cards()
            assert {i: now[i] for i in before} == before

    def better_picture(self) -> None:
        """Never changes what a person said, and never blocks a step."""
        for card in self.choose("needs_review")[:1]:
            if card.edited or not card.id.startswith("card"):
                return
            fields = ("state", "rarity")
            self.scanner.scan(shows(seen(card.id)), began="laid")
            now = dict(zip(SHOWN, self.cards()[card.id] or ()))
            for step in self.steps.values():  # what the scanner found out counts for the earlier steps too
                if card.id in step:
                    step[card.id] = tuple(None if c is None else tuple(now[n] if n in fields else v for n, v in zip(SHOWN, c))  # type: ignore[assignment]
                                          for c in step[card.id])

    def possible(self, step: str) -> bool:
        """No later step that was not undone touched one of its cards, and none of them is saved."""
        order = list(self.steps)
        later = {i for other in order[order.index(step) + 1:] for i in self.steps[other]}
        saved = {i for _, (_, before) in self.saves for i in before}
        return not (self.steps[step].keys() & (later | saved))

    def undo(self) -> None:
        listed = {e["id"]: e["possible"] for e in self.session.undo_list(limit=999) if not e["operation_id"]}
        assert list(listed) == list(reversed(self.steps))
        assert listed == {step: self.possible(step) for step in self.steps}
        if not self.steps:
            return
        step = self.random.choice([next(reversed(self.steps)), self.random.choice(list(self.steps))])
        before = self.cards()
        if not listed[step]:
            with pytest.raises(SessionError):
                self.session.undo(step)
            assert self.cards() == before
            return
        self.session.undo(step)
        for item_id, (was, _) in self.steps.pop(step).items():
            before.pop(item_id, None)
            if was is not None:
                before[item_id] = was
        assert self.cards() == before


@pytest.mark.parametrize("seed", range(25))
def test_any_sequence_of_steps_can_be_undone(tmp_path, seed):
    checked = Checked(tmp_path, seed)
    for _ in range(90):
        if len(checked.steps) > 40:  # of more steps the oldest are forgotten, which another test looks at
            break
        checked.random.choice([checked.scan, checked.scan, checked.edit, checked.edit, checked.copy, checked.remove, checked.clear, checked.skip,
                               checked.answer, checked.save, checked.unsave, checked.better_picture, checked.undo, checked.undo, checked.undo])()
    while checked.saves:
        checked.unsave()
    for _ in range(2000):  # and all the way back
        if checked.steps:
            checked.undo()
    assert not checked.cards()
