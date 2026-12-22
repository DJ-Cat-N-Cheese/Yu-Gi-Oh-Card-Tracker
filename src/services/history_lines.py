"""What happened to copies between two states of a collection: added, removed, moved to another place or changed.

The log keeps the stacks before and after a change. A copy that left one stack and came to another of the same
card is the same copy: it was moved if only its place is another one, else it was changed.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple

KINDS = ("added", "removed", "moved", "changed")
Row = Mapping[str, Any]
_Way = Tuple[str, Callable[[Row], Tuple[Any, ...]]]
_Open = List[Any]  # [copies that are not explained yet, their stack]


class Line(NamedTuple):
    kind: str
    copies: int
    row: Row  # the stack as it is now; of removed copies as it was
    before: Optional[Row] = None  # of moved and changed copies


def number(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _printing(row: Row) -> Tuple[Any, ...]:
    return row.get("variant_id"), row.get("set_code"), row.get("rarity"), row.get("image_id")


def _traits(row: Row) -> Tuple[Any, ...]:
    return row.get("condition"), row.get("language"), bool(row.get("first_edition"))


def _place(row: Row) -> Tuple[Any, ...]:
    return row.get("storage_location"), row.get("storage_position")


# What has to be the same for two stacks to hold the same copies, the surest first.
_SAME: Tuple[_Way, ...] = (
    ("moved", lambda row: (_printing(row), _traits(row))),
    ("changed", lambda row: (_printing(row), _place(row))),
    ("changed", _printing),
)
# In a correction the same copies get another printing. Anywhere else those are other copies.
_CORRECTED: Tuple[_Way, ...] = (
    *_SAME,
    ("changed", lambda row: (_traits(row), _place(row))),
    ("changed", _place),  # the language changed with the code
    ("changed", lambda row: ()),
)


def lines_between(before: Mapping[str, Row], after: Mapping[str, Row], corrected: bool = False) -> List[Line]:
    """One line per stack, what is new first. Stacks with as many copies as before have none.
    ``corrected``: it was a correction of printings, or takes one back."""
    gained: List[_Open] = []
    lost: List[_Open] = []
    for key, row in after.items():
        copies = number(row.get("quantity")) - number(before[key].get("quantity") if key in before else 0)
        if copies:
            (gained if copies > 0 else lost).append([abs(copies), row])
    for key, row in before.items():
        if key not in after and number(row.get("quantity")):
            lost.append([number(row.get("quantity")), row])
    same = list(_same_copies(gained, lost, _CORRECTED if corrected else _SAME)) if gained and lost else []
    return [*(Line("added", copies, row) for copies, row in gained if copies), *(Line("removed", copies, row) for copies, row in lost if copies), *same]


def _same_copies(gained: List[_Open], lost: List[_Open], ways: Sequence[_Way]) -> Iterator[Line]:
    for kind, sameness in ways:
        left: Dict[Tuple[Any, ...], List[_Open]] = {}
        for one in lost:
            if one[0]:
                left.setdefault((one[1].get("card_id"), sameness(one[1])), []).append(one)
        for one in gained:
            for other in left.get((one[1].get("card_id"), sameness(one[1])), ()):
                copies = min(one[0], other[0])
                if copies:
                    one[0] -= copies
                    other[0] -= copies
                    yield Line(kind, copies, one[1], other[1])


def lines_of_old(after: Any) -> List[Line]:
    """The same for a line of the changelogs from before this history. Some of them know little of the card."""
    found = []
    for change in (after.get("changes") or [after]) if isinstance(after, Mapping) else ():
        card = change.get("card_data") if isinstance(change, Mapping) else None
        if not isinstance(card, Mapping):
            continue
        kind = {"ADD": "added", "REMOVE": "removed"}.get(str(change.get("action")).upper(), "changed")
        old = change.get("old_data") if kind == "changed" else None
        old = {**card, **old} if isinstance(old, Mapping) else None
        if old and _place(old) != _place(card) and (_printing(old), _traits(old)) == (_printing(card), _traits(card)):
            kind = "moved"
        found.append(Line(kind, number(change.get("quantity")), card, old))
    return found


def joined(lines: List[Line], most: int) -> List[Line]:
    """Equal lines as one, at most ``most`` of each kind: added, removed, moved, changed."""
    found: Dict[str, Dict[Tuple[Any, ...], Line]] = {kind: {} for kind in KINDS}
    for line in lines:
        same = found[line.kind]
        key = tuple((row.get("card_id"), _printing(row), _traits(row), _place(row)) if row else None for row in (line.row, line.before))
        known = same.get(key)
        if known:
            same[key] = known._replace(copies=known.copies + line.copies)
        elif line.copies and len(same) < most:
            same[key] = line
    return [line for kind in KINDS for line in found[kind].values()]
