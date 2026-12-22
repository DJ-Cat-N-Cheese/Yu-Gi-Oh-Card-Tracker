"""Which stack of the file the copies in a loaded collection came from.

Comparing a file before and after a save cannot tell a move from a sale and a purchase. So every stack carries marks:
it gets one when it is loaded, moving and editing keep it, merging adds up the marks, and a part that is split off
gets a new one that names the stack it came from. New copies have none. After a save :func:`moves` says where each
stack of the file went, from what was really done and not from what it looks like.

Used for links to stacks (``src/services/card_scans.py``). Marks are never stored in a file.
"""

from __future__ import annotations

from itertools import count
from typing import Any, Dict, FrozenSet, Iterator, List, Mapping, Optional, Tuple

Rows = Mapping[str, Mapping[str, Any]]
_new_mark = count(1)  # unique in this process, also between copies of one collection
_FROM_NOTHING: FrozenSet[int] = frozenset()


def stack_key(card_id: Any, variant_id: Any, entry: Mapping[str, Any]) -> str:
    """What makes a stack unique in a collection, as text."""
    return "|".join(
        str(part if part is not None else "")
        for part in (
            card_id,
            variant_id,
            entry.get("condition"),
            entry.get("language"),
            "1st" if entry.get("first_edition") else "unl",
            entry.get("storage_location"),
            entry.get("storage_position"),
        )
    )


def _entries(collection: Any) -> Iterator[Tuple[str, Any]]:
    for card in collection.cards:
        for variant in card.variants:
            for entry in variant.entries:
                yield stack_key(card.card_id, variant.variant_id, vars(entry)), entry


def remember(collection: Any) -> None:
    """From now on the stacks count as those of the file. Call it after loading and after saving."""
    keys: Dict[int, str] = {}
    for key, entry in _entries(collection):
        if not entry._marks:
            entry._marks = {next(_new_mark): _FROM_NOTHING}
        keys.update(dict.fromkeys(entry._marks, key))
    collection._stack_keys = keys


def split(entry: Any, part: Any) -> None:
    """``part`` was taken out of ``entry``, which already has its new number of copies."""
    if entry.quantity > 0:
        part._marks = {next(_new_mark): frozenset(entry._marks)}
    else:  # nothing stays behind: it is the same stack
        part._marks, entry._marks = entry._marks, {}


def merge(target: Any, moved: Any) -> None:
    target._marks = {**target._marks, **moved._marks}


def copy_marks(source: Any, copy: Any) -> None:
    """``copy`` is a fresh copy of ``source`` with the same stacks in the same order."""
    for (_, one), (_, other) in zip(_entries(source), _entries(copy)):
        other._marks = one._marks


def moves(collection: Any, base: Optional[Rows], before: Rows, after: Rows) -> Tuple[Dict[str, Optional[str]], List[str]]:
    """What a save did to the stacks of the file: ``(moved, unclear)``.

    ``moved``: key before -> key after, or ``None`` if the copies left the collection. A stack that is not named
    stayed. ``unclear``: it cannot be told. ``collection`` is what was handed to the save, ``base`` the file it was
    loaded from; ``before`` differs from it if somebody else saved meanwhile.
    """
    known = collection._stack_keys
    if known is None or base is None:
        return {}, _unproven(before, after, {row["card_id"] for row in before.values()})
    theirs = _changed_cards(base, before) if base is not before else set()  # changes of others were merged in
    mixed = theirs & _changed_cards(before, after) if theirs else theirs
    now: Dict[str, set] = {}
    parted = set()
    for key, entry in _entries(collection):
        for mark, whole in entry._marks.items():
            if mark in known:
                now.setdefault(known[mark], set()).add(key)
            else:  # a part from before the last save is a stack of its own by now
                parted.update(known[one] for one in whole if one in known)
    moved: Dict[str, Optional[str]] = {}
    unclear: List[str] = []
    for key, row in before.items():
        places = now.get(key)
        if row["card_id"] in theirs or places and key in places:
            continue
        if places and (len(places) > 1 or key in parted):
            unclear.append(key)
        else:
            moved[key] = next(iter(places)) if places else None
    return moved, unclear + _unproven(before, after, mixed)


def _changed_cards(one: Rows, other: Rows) -> set:
    return {(one.get(key) or other[key])["card_id"] for key in {**one, **other} if one.get(key) != other.get(key)}


def _unproven(before: Rows, after: Rows, cards: set) -> List[str]:
    """Without marks: a stack only surely stayed if it is still there and no other one of its card lost copies."""
    left = {key: row["quantity"] for key, row in after.items()}
    lost: Dict[Any, List[str]] = {}
    for key, row in before.items():
        if row["card_id"] in cards and left.get(key, 0) < row["quantity"]:
            lost.setdefault(row["card_id"], []).append(key)
    return [key for key, row in before.items() if row["card_id"] in lost
            and (key not in after or lost[row["card_id"]] != [key])]
