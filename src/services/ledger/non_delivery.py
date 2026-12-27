"""Reallocate known order costs when some copies never came. No journal records change.

Consecutive copies at the same price stay together. Even a line of a million items usually
needs only one or two runs. Splitting a run never changes the order of its copies.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby
from typing import Dict, List, Optional, Tuple

from .money import portion, split


@dataclass(frozen=True)
class Copies:
    lot: str
    count: int
    principal: int
    cost: int
    missing: bool


def _range(lot: str, quantity: int, principal: int, basis: int, start: int, end: int,
           postage: int = 0, missing: bool = False) -> List[Copies]:
    """The first few copies may have one cent more of any amount."""
    if start == end:
        return []
    cuts = {start, end, principal % quantity, basis % quantity, start + postage % (end - start)}
    cuts = sorted(i for i in cuts if start <= i <= end)
    return [Copies(lot, stop - i, portion(principal, quantity, i, i + 1),
                   portion(basis, quantity, i, i + 1) + portion(postage, end - start, i - start, i - start + 1), missing)
            for i, stop in zip(cuts, cuts[1:])]


def _spread(rows: List[Copies], cents: int, *, refund: bool, missing: Optional[bool]) -> List[Copies]:
    """money.split over individual copies, using stable purchase order to break equal remainders."""
    if not cents:
        return rows
    weights = [(row.cost if refund else row.principal) if missing is None or row.missing == missing else 0 for row in rows]
    if not any(weights):
        weights = [int(row.missing == missing) for row in rows]
    shares = split(cents, weights, counts=[row.count for row in rows])
    out = []
    for row, share in zip(rows, shares):
        cut = share % row.count
        for start, stop in ((0, cut), (cut, row.count)):
            if stop > start:
                value = portion(share, row.count, start, start + 1)
                out.append(replace(row, count=stop - start, cost=row.cost - value if refund else row.cost + value))
    return out


def allocate(lines: List[Tuple[str, int, int, int]], postage: int,
             missing: Dict[str, List[Tuple[int, int]]], named: Dict[str, int], shared: int) -> Tuple[List[Copies], Dict[str, int]]:
    """Lines contain lot, quantity, principal and cost before postage. Money is already in base cents."""
    rows: List[Copies] = []
    for lot, quantity, principal, basis in lines:
        end = quantity
        gone = []
        for count, proceeds in missing.get(lot, []):
            start = end - count
            recovered = min(postage, max(0, proceeds - portion(principal, quantity, start, end)))
            postage -= recovered
            gone.append(_range(lot, quantity, principal, basis, start, end, recovered, True))
            end = start
        rows.extend(_range(lot, quantity, principal, basis, 0, end))
        for group in reversed(gone):
            rows.extend(group)
    rows = _spread(rows, postage, refund=False, missing=all(row.missing for row in rows))
    gross = {lot: 0 for lot, *_ in lines}
    for row in rows:
        gross[row.lot] += row.cost * row.count
    # A named credit belongs to the whole line, regardless of which copies stayed.
    after = []
    for lot, group in groupby(rows, key=lambda row: row.lot):
        group = list(group)
        amount = named.get(lot, 0)
        if amount > sum(row.cost * row.count for row in group):
            raise ValueError(f"{lot}: refunds are higher than its cost")
        after.extend(_spread(group, amount, refund=True, missing=None))
    for lost in (False, True):
        part = min(shared, sum(row.cost * row.count for row in after if row.missing == lost))
        after = _spread(after, part, refund=True, missing=lost)
        shared -= part
    if shared:
        raise ValueError("Refunds are higher than the cost of the order")
    return after, gross
