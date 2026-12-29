"""What the copies in one stack (collection entry) cost.

A stack holds one average purchase price, but its copies can come from
different sources: some with a known price, some without. ``purchase_price`` is
the average of the *priced* copies only and ``priced_quantity`` says how many
copies that covers:

* ``priced_quantity`` is ``None`` (every file written before the field existed):
  the price covers all copies, or none if there is no price;
* no price (``None``, or the ``0.0`` older versions wrote) means "unknown",
  never "free".

Known cost = priced copies x price. Every operation here conserves the number
of copies and the known cost, and never gives an unpriced copy a price. The
functions take entries (attributes) or plain values, and have no dependencies,
so persistence, services and the save merge share one rule.
"""

from __future__ import annotations

from typing import Any, NamedTuple, Optional, Tuple

from src.core import stack_origin

_PRECISION = 10  # hides float noise (3 x 3.3333333333 = 10); display rounds further


class Cost(NamedTuple):
    """``priced`` copies that cost ``total`` together."""

    priced: int = 0
    total: float = 0.0

    @property
    def unit(self) -> Optional[float]:
        return round(self.total / self.priced, _PRECISION) if self.priced > 0 else None


UNKNOWN = Cost()


def cost_from(quantity: int, price: Optional[float], priced_quantity: Optional[int] = None) -> Cost:
    """Known cost of ``quantity`` copies stored with these two fields."""
    if not price or price <= 0 or quantity <= 0:
        return UNKNOWN
    priced = quantity if priced_quantity is None else max(0, min(int(priced_quantity), quantity))
    return Cost(priced, priced * price) if priced else UNKNOWN


def cost_fields(quantity: int, cost: Cost) -> Tuple[Optional[float], Optional[int]]:
    """``(purchase_price, priced_quantity)`` to store for ``cost``."""
    if cost.priced <= 0 or cost.total <= 0:
        return None, None
    return cost.unit, (None if cost.priced >= quantity else cost.priced)


def entry_cost(entry: Any) -> Cost:
    return cost_from(entry.quantity, entry.purchase_price, entry.priced_quantity)


def set_cost(entry: Any, cost: Cost) -> None:
    """Store ``cost``; the entry's quantity must already be the new one."""
    price, priced = cost_fields(entry.quantity, cost)
    if price is None and not entry.purchase_price:
        price = entry.purchase_price  # keep an old file's 0.0: both mean unknown
    entry.purchase_price, entry.priced_quantity = price, priced


def set_price(entry: Any, price: Optional[float]) -> None:
    """The user states the price of every copy in the stack (``None``: unknown)."""
    entry.purchase_price, entry.priced_quantity = price, None


MAX_STACK = 99_999
TOO_MANY = f"At most {MAX_STACK:,} copies of one stack."


class EditError(ValueError):
    """The edit is not possible as asked; the message is for the user, nothing was changed."""


def check_stack(before: int, after: int) -> None:
    """Refuse a stack that grows past the limit. A file that holds more is read and can be reduced."""
    if after > max(before, MAX_STACK):
        raise EditError(TOO_MANY)


def add_copies(entry: Any, quantity: int, cost: Cost = UNKNOWN) -> None:
    """Add copies; without a known ``cost`` they stay unpriced."""
    old = entry_cost(entry)
    check_stack(entry.quantity, entry.quantity + quantity)
    entry.quantity += quantity
    set_cost(entry, Cost(old.priced + cost.priced, old.total + cost.total))


def take_copies(entry: Any, quantity: int, unit_price: Optional[float] = None) -> Cost:
    """Remove copies and return the known cost that left with them.

    Unpriced copies leave first, so a known cost is kept as long as possible.
    With ``unit_price`` the copies bought at that price are meant: priced copies
    leave first and take that price with them (the average, if that is not possible).
    """
    quantity = max(0, min(quantity, entry.quantity))
    old = entry_cost(entry)
    if unit_price is not None and unit_price > 0:
        priced = min(quantity, old.priced)
        total = priced * unit_price
        if priced == old.priced:
            total = old.total
        elif total >= old.total:  # the price was corrected since: use the average
            total = old.total * priced / old.priced
    else:
        priced = max(0, quantity - (entry.quantity - old.priced))
        total = old.total * priced / old.priced if priced else 0.0
    entry.quantity -= quantity
    set_cost(entry, Cost(old.priced - priced, old.total - total))
    return Cost(priced, total)



def merge_stack(target: Any, moved: Any) -> None:
    """Merge the stack ``moved`` into ``target``: copies and known cost add up,
    the earliest purchase date and the latest scan time stay, and ``target``
    keeps its own market value if it has one."""
    add_copies(target, moved.quantity, entry_cost(moved))
    stack_origin.merge(target, moved)
    if not target.market_value and moved.market_value:
        target.market_value = moved.market_value
    dates = [d for d in (target.purchase_date, moved.purchase_date) if d]
    target.purchase_date = min(dates) if dates else None
    scans = [s for s in (target.scanned_at, moved.scanned_at) if s]
    target.scanned_at = max(scans) if scans else None
