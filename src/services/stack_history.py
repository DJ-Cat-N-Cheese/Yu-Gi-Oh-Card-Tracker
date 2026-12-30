"""What the recorded history says about the stacks of a collection: where the copies of an order are today."""

from __future__ import annotations

import itertools
import logging
import threading
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from src.core.audit import audit

logger = logging.getLogger(__name__)
Change = Dict[str, Any]
Printing = Tuple[Any, Any]  # card_id, variant_id
Stack = Tuple[Any, ...]  # condition, language, first edition, storage, position


def row_stack(row: Dict[str, Any]) -> Stack:
    return (row.get("condition"), row.get("language"), bool(row.get("first_edition")), row.get("storage_location") or None, row.get("storage_position") or None)


def moment_of(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def changes_since(files: Set[Any], at: str) -> List[Change]:
    """The recorded changes of these collection files since then, oldest first."""
    out, since = [], moment_of(at)
    for entry in audit.iter_entries():
        if moment_of(entry["timestamp"]) < since:
            break
        if entry.get("entity_type") == "collection" and entry.get("entity_id") in files:
            out.append(_whole(entry))
    return out[::-1]


class FileNames:
    """What the collection was called over time that had this name at that moment. Another one may have the name since.
    The history is read only if somebody asks."""

    def __init__(self, name: str, at: str) -> None:
        self._first, self._since = name, moment_of(at)
        self._names: List[Tuple[datetime, Optional[str]]] = []  # from when on; None: it was deleted

    def _all(self) -> List[Tuple[datetime, Optional[str]]]:
        if not self._names:
            newer = itertools.takewhile(lambda entry: moment_of(entry["timestamp"]) >= self._since, audit.iter_entries())
            names: List[Tuple[datetime, Optional[str]]] = [(self._since, self._first)]
            last = self._first
            for entry in reversed([one for one in newer if one.get("entity_type") == "collection"]):
                about, now = entry.get("metadata") or {}, names[-1][1]
                if now is None and about.get("restores") and (about.get("was") or entry["entity_id"]) == last:
                    now = entry["entity_id"]
                elif now is not None and entry["entity_id"] == now:
                    now = None if entry.get("action") == "delete" else about.get("renamed_to") or now
                if now != names[-1][1]:
                    names.append((moment_of(entry["timestamp"]), now))
                last = now or last
            self._names = names
        return self._names

    def at(self, moment: datetime) -> Optional[str]:
        return next((name for since, name in reversed(self._all()) if since <= moment), None)

    def now(self) -> Optional[str]:
        return self._all()[-1][1]

    def every(self) -> Set[str]:
        return {name for _, name in self._all() if name}


def changes_of(file: str, at: str) -> List[Change]:
    """As :func:`changes_since`, of the one collection that is called ``file`` today, under each name it had. Another collection
    that has or had one of these names at another time is not meant."""
    out, names, since = [], {file}, moment_of(at)
    for entry in audit.iter_entries():
        if moment_of(entry["timestamp"]) < since:
            break
        if entry.get("entity_type") != "collection":
            continue
        about, name = entry.get("metadata") or {}, entry.get("entity_id")
        if about.get("renamed_to") in names and name != about["renamed_to"]:
            names = names - {about["renamed_to"]} | {name}
        elif about.get("merged_into") in names:
            names = names | {name}
        if name in names:
            out.append(_whole(entry))
        if about.get("was") and name in names:  # it was deleted, and brought back under another name
            names = names - {name} | {about["was"]}
    return out[::-1]


class Departures:
    """When copies of a printing left a collection file. Reads the history once and then only what was added."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: Any = None
        self.left: List[Tuple[datetime, str, Printing, Any]] = []  # moment, file, printing, correlation id; oldest first
        self.renamed: List[Tuple[datetime, str, str, Any]] = []  # files: moment, old name, new name, correlation id; also those merged into another

    def read(self) -> None:
        with self._lock:
            new, known = [], False
            for entry in audit.iter_entries():
                if entry.get("id") == self._last:
                    known = True
                    break
                new.append(entry)
            if not known:  # the first time, or another history was put in place
                self.left, self.renamed = [], []
            if new:
                self._last = new[0].get("id")
            left, renamed = [], []
            for entry in reversed(new):
                if entry.get("entity_type") != "collection":
                    continue
                moment, about = moment_of(entry["timestamp"]), entry.get("metadata") or {}
                to = about.get("renamed_to") or about.get("merged_into")
                if to:
                    renamed.append((moment, entry["entity_id"], to, entry.get("correlation_id")))
                if about.get("restores"):  # it was deleted, and brought back
                    self.renamed, renamed = ([one for one in rows if one[1] != (about.get("was") or entry["entity_id"]) or one[3] != about["restores"]]
                                             for rows in (self.renamed, renamed))
                    self.left, left = ([one for one in rows if one[1] != (about.get("was") or entry["entity_id"]) or one[3] != about["restores"]]
                                       for rows in (self.left, left))  # its copies did not leave either
                    if about.get("was"):  # under another name: from the deletion on, for its old one may be another collection's
                        renamed.append((moment_of(about["until"]), about["was"], entry["entity_id"], entry.get("correlation_id")))
                if about.get("merged_into"):  # its copies did not leave, they are in the other file
                    continue
                if not (entry.get("before") or {}).get("cards"):
                    continue
                copies: Counter = Counter()
                for sign, side in ((-1, "before"), (1, "after")):
                    for row in ((_whole(entry).get(side) or {}).get("cards") or {}).values():
                        copies[row.get("card_id"), row.get("variant_id")] += sign * (row.get("quantity") or 0)
                left += [(moment, entry["entity_id"], printing, entry.get("correlation_id")) for printing, step in copies.items() if step < 0]
            self.left, self.renamed = self.left + left, sorted(self.renamed + renamed, key=lambda one: one[0])

    def file_now(self, name: str, at: datetime) -> str:
        """What a file of this name at that moment is called today, if OpenYuGi renamed it."""
        for moment, old, new, _ in self.renamed:
            if moment >= at and old == name:
                name = new
        return name

    def by_hand(self, operations: List[Dict[str, Any]]) -> Dict[Tuple[str, Printing], datetime]:
        """``{(file, printing): when copies last left it otherwise than by one of these operations}``, all as named today."""
        own, names = {row["group"] for row in operations}, {}  # type: Set[Any], Dict[str, Renames]
        out: Dict[Tuple[str, Printing], datetime] = {}
        for moment, file, printing, group in self.left:
            if group not in own:
                names[file] = names[file] if file in names else renames(operations, {file})
                out[self.file_now(file, moment), printing_now(printing, moment, names[file])] = moment
        return out


departures = Departures()  # one for all: reading a long history the first time takes a while


def _whole(entry: Change) -> Change:
    if (entry.get("metadata") or {}).get("blob"):  # a large change: the entry itself lists only a part
        try:
            return {**entry, **(audit.load_blob(entry) or {})}
        except (OSError, ValueError):
            logger.warning("History: the details of the change %s cannot be read", entry.get("id"))
    return entry


def without_undone(changes: List[Change], operations: Iterable[Dict[str, Any]]) -> List[Change]:
    """Leaves out what was undone, and the undoing. ``operations``: as :meth:`Operations.list` gives them."""
    rows = {row["id"]: row for row in operations}
    gone = {row["group"] for r in rows.values() if r["undoes"] in rows for row in (r, rows[r["undoes"]])}
    return [change for change in changes if change.get("correlation_id") not in gone]


Renames = List[Tuple[datetime, Dict[Printing, Any], Any]]


def renames(operations: Iterable[Dict[str, Any]], files: Set[Any]) -> Renames:
    """When printings of these collections got another id because the catalog was corrected, or got the old one back:
    ``[(moment, {printing: its id from then on}, correlation id)]``, oldest first. ``operations``: newest first, as :meth:`Operations.list`."""
    rows = {row["id"]: row for row in operations if row["state"] == "done"}
    out: Renames = []
    for row in rows.values():
        source = rows.get(row["undoes"]) if row["undoes"] else row
        if source and source["collection"] in files and source["result"].get("printings"):
            old, new = ("to", "from") if row["undoes"] else ("from", "to")
            out.append((moment_of(row["at"]), {(one["card_id"], one[old]): one[new] for one in source["result"]["printings"]}, row["group"]))
    return sorted(out, key=lambda one: one[0])


def printing_now(printing: Printing, at: datetime, renamed: Renames) -> Printing:
    """What a printing that was noted at this moment is called today."""
    for moment, names, _ in renamed:
        if moment >= at:
            printing = (printing[0], names.get(printing, printing[1]))
    return printing


def as_named_now(changes: List[Change], renamed: Renames) -> List[Change]:
    """The changes with the printings as they are called today; a correction of the catalog itself is then no change."""
    def side(change: Change, name: str, at: datetime) -> Dict[str, Any]:
        rows = ((change.get(name) or {}).get("cards") or {}).items()
        return {"cards": {key: {**row, "variant_id": printing_now((row.get("card_id"), row.get("variant_id")), at, renamed)[1]} for key, row in rows}}

    if not renamed:
        return changes
    corrected = {group: moment for moment, _, group in renamed}  # the save is written a little later than this
    out = []
    for change in changes:
        at = moment_of(change["timestamp"])
        out.append({**change, "before": side(change, "before", corrected.get(change.get("correlation_id"), at)), "after": side(change, "after", at)})
    return out


def own_copies_only(operations: Iterable[Dict[str, Any]]) -> Set[Any]:
    """Changes by which one scanned card was saved, corrected or taken out, cards were ticked off, or an order left with its cards. Each
    names its own copies, so they are no others."""
    return {row["group"] for row in operations if row["result"].get("source_ref") or row["result"].get("copies") or row["result"].get("cards_removed")}


def refilled(printing: Printing, changes: List[Change], others: Set[Any]) -> Set[Stack]:
    """Stacks that got copies after some had left: nobody can say whether those of an order left or came."""
    left, out = set(), set()
    for change in changes:
        if change.get("correlation_id") in others:
            continue
        for stack, step in _steps(change, printing)[2].items():
            if step < 0:
                left.add(stack)
            elif step > 0 and stack in left:
                out.add(stack)
    return out


def _steps(change: Change, printing: Printing) -> Tuple[Dict[Stack, int], Dict[Stack, int], Dict[Stack, int]]:
    before, after = ({row_stack(row): row.get("quantity") or 0 for row in ((change.get(side) or {}).get("cards") or {}).values()
                      if (row.get("card_id"), row.get("variant_id")) == printing} for side in ("before", "after"))
    return before, after, {stack: after.get(stack, 0) - before.get(stack, 0) for stack in {**before, **after}}


def languages_in(changes: Iterable[Change], printing: Printing) -> List[str]:
    """The languages of the stacks of this printing that these changes are about, as each is spelled."""
    return [row.get("language") or "" for change in changes for side in ("before", "after") for row in ((change.get(side) or {}).get("cards") or {}).values()
            if (row.get("card_id"), row.get("variant_id")) == printing]


def only_cards(changes: Iterable[Change], card_ids: Set[Any]) -> List[Change]:
    """The changes with the rows of these cards alone; a long history is then read once, not once per card."""
    return [{**change, **{side: {"cards": {key: row for key, row in ((change.get(side) or {}).get("cards") or {}).items()
                                           if row.get("card_id") in card_ids}} for side in ("before", "after")}} for change in changes]


def intact_stack(stack: Stack, quantity: int, printing: Printing, changes: List[Change], *, priced: Optional[int] = None,
                 each: Optional[Callable[[Change, Stack], None]] = None) -> Optional[Stack]:
    """Follow a whole stack to an empty place. A split, a merge or two possible sources prove no such move.
    ``each``: told every change on the way, with the place where the stack is just before it."""
    for change in changes:
        if each:
            each(change, stack)
        before, after, steps = _steps(change, printing)
        if not steps.get(stack):
            continue
        # Unpriced copies may join or leave a stack whose priced copies the caller checks separately.
        if priced is not None and before.get(stack) == quantity and after.get(stack, 0) >= max(1, priced) and sum(step != 0 for step in steps.values()) == 1:
            quantity = after[stack]
            continue
        if before.get(stack) != quantity or after.get(stack):
            return None
        destinations = [place for place, step in steps.items() if step > 0]
        if len(destinations) != 1 or sum(step != 0 for step in steps.values()) != 2:
            return None
        target = destinations[0]
        if before.get(target) or after.get(target) != quantity or target[:3] != stack[:3]:
            return None
        stack = target
    return stack


def certain_copies(copies: Dict[Stack, int], printing: Printing, changes: List[Change], others: Set[Any]) -> Dict[Stack, int]:
    """Where at least how many of ``copies`` (put there before the changes) are today.

    Copies of one stack cannot be told apart. So of each change the least favourable is taken: what may have been a
    copy of somebody else's is not counted. ``others``: changes that are known to concern other copies only."""
    there = {stack: count for stack, count in copies.items() if count > 0}
    for change in changes:
        before, after, steps = _steps(change, printing)
        less = [stack for stack, step in steps.items() if step < 0]
        moved = {stack: step for stack, step in steps.items() if step > 0} if len(less) == 1 and not sum(steps.values()) else {}
        if change.get("correlation_id") in others:
            there.update({stack: min(there[stack], after.get(stack, 0)) for stack in less if stack in there})
            continue
        for stack in less:
            count = there.pop(stack, 0)
            for place, arrived in ((stack, after.get(stack, 0)), *moved.items()):
                sure = count - (before[stack] - arrived)  # so many of them fit nowhere else
                if sure > 0:
                    there[place] = there.get(place, 0) + sure
    return {stack: count for stack, count in there.items() if count > 0}
