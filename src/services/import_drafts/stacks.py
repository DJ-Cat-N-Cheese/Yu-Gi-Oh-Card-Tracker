"""What becomes of a stack (one printing, condition, language, edition and storage) when an import replaces a collection or
fills in what its copies cost. The preview and the save use the same result. Pure functions; no given entry is changed.
"""

from __future__ import annotations

from datetime import date as date_type
from typing import Any, Dict, FrozenSet, Iterable, List, Literal, NamedTuple, Optional, Sequence, Tuple

from src.core.models import CollectionEntry
from src.core.stack_cost import Cost, add_copies, cost_from, entry_cost, merge_stack, set_cost, set_price, take_copies
from src.services.import_drafts.model import Draft, Row
from src.services.ledger.money import BASE_CURRENCY, convert

StackKey = Tuple[int, str, str, str, bool, Optional[str]]
EVERYTHING = frozenset({"price", "market", "date", "position", "scanned"})
VALUES = ("price", "market", "date", "position", "scanned")
WORDS = {"price": "price", "market": "market price", "date": "date", "position": "slot", "scanned": "time of the scan"}


# --------------------------------------------------------------------------- money of a row


RateBasis = Literal["typed", "day", "today", "market"]


class UsedRate(NamedTuple):
    """The exchange rate a price of a row is converted with."""

    currency: str
    eur: str
    # typed: somebody entered it for this import. day: that of the day of the purchase, or the last one before.
    # today: nobody knows the day. market: what the copy is worth is asked for now, not on the day it was bought.
    basis: RateBasis
    day: Optional[str]  # of the rate


def rate_of(draft: Draft, row: Row, what: str) -> Optional[UsedRate]:
    """``None``: not known. A recorded purchase has one day and one rate for all its rows, as the ledger has."""
    order, currency = draft.order, getattr(row, f"{what}_currency") or draft.order.currency
    bought = order.date if draft.options.record_purchase else row.purchase_date or order.date
    today = date_type.today().isoformat()
    day = today if what == "market" else bought or today
    eur, listed = order.rate(currency, day), order.listed(currency, day)
    if eur is None:
        return None
    if listed is None:
        return UsedRate(currency, eur, "typed", None)
    return UsedRate(currency, eur, "market" if what == "market" else "day" if bought else "today", listed.day)


def euros(draft: Draft, row: Row, what: str) -> Optional[float]:
    """``what``: "unit" or "market", of one copy. ``None``: not known, also while its currency has no exchange rate."""
    minor, currency = getattr(row, f"{what}_amount"), getattr(row, f"{what}_currency") or draft.order.currency
    used = rate_of(draft, row, what) if minor is not None else None
    if minor is None or used is None:
        return None
    rate = used.eur
    exact = getattr(row, f"{what}_exact")
    if exact is not None and f"{what}_amount" not in row.original:
        return exact if currency == BASE_CURRENCY else exact * float(rate)
    return convert(minor * 100, currency, rate) / 10_000  # two more digits than a price has


def without_rate(draft: Draft, row: Row, what: str) -> Optional[str]:
    """The currency for which a rate is missing, if this price is lost without it."""
    currency = getattr(row, f"{what}_currency") or draft.order.currency
    return currency if getattr(row, f"{what}_amount") is not None and rate_of(draft, row, what) is None else None


def cost_of(draft: Draft, row: Row, copies: int) -> Cost:
    price = euros(draft, row, "unit")
    return cost_from(copies, price, row.priced_quantity)


# --------------------------------------------------------------------------- replace


def said_by(draft: Draft) -> FrozenSet[str]:
    """What the source knows about a stack. Anything else stays as it is, also when everything is replaced."""
    if draft.csv is not None:
        columns = draft.csv.column_map
        return frozenset(name for name, field in (("price", "purchase_price"), ("market", "market_value"), ("date", "purchase_date")) if field in columns)
    return EVERYTHING if draft.kind in ("collection_backup", "scan_export") else frozenset()


def slot(entry: CollectionEntry) -> Optional[str]:
    return (entry.storage_position or "").strip() or None


def _values(entry: CollectionEntry) -> Dict[str, Any]:
    cost = entry_cost(entry)
    return {"price": (cost.priced, None if cost.unit is None else round(cost.unit, 6)), "market": round(entry.market_value or 0.0, 6),
            "date": entry.purchase_date or None, "position": slot(entry), "scanned": entry.scanned_at or None}


def differences(before: Sequence[CollectionEntry], after: Sequence[CollectionEntry]) -> List[str]:
    """In words, what is another value afterwards. The number of copies is not among them."""
    old, new = ([(e.quantity, _values(e)) for e in side] for side in (before, after))
    return [WORDS[name] for name in VALUES
            if sorted([(n, v[name]) for n, v in old], key=repr) != sorted([(n, v[name]) for n, v in new], key=repr)]


def entry_of(draft: Draft, row: Row, storage: Optional[str]) -> CollectionEntry:
    entry = CollectionEntry(
        condition=row.condition or "Near Mint", language=row.language or "EN", first_edition=row.first_edition, quantity=row.arrived,  # type: ignore[arg-type]
        storage_location=storage, storage_position=row.storage_position if storage == row.storage else None,
        market_value=euros(draft, row, "market"), scanned_at=row.scanned_at, purchase_date=bought_on(draft, row))
    set_cost(entry, cost_of(draft, row, row.arrived))
    return entry


def bought_on(draft: Draft, row: Row) -> Optional[str]:
    return row.purchase_date or (draft.order.date if draft.options.record_purchase else None)


def replaced(draft: Draft, present: Sequence[CollectionEntry], rows: Sequence[Row], storage: Optional[str]) -> List[CollectionEntry]:
    """The stack as the source says. ``present`` itself comes back if nothing is different."""
    wanted: List[CollectionEntry] = []
    for row in rows:
        entry = entry_of(draft, row, storage)
        same = next((other for other in wanted if slot(other) == slot(entry)), None)
        if entry.quantity < 1:
            continue
        if same is None:
            wanted.append(entry)
        else:
            merge_stack(same, entry)
    said = said_by(draft)
    if not present or not wanted:
        out = wanted
    elif said == EVERYTHING:
        out = wanted
    else:
        out = _adjusted(draft, present, rows, wanted, said)
    unchanged = sum(e.quantity for e in out) == sum(e.quantity for e in present) and not differences(present, out)
    return list(present) if unchanged else out


def _adjusted(draft: Draft, present: Sequence[CollectionEntry], rows: Sequence[Row], wanted: Sequence[CollectionEntry],
              said: FrozenSet[str]) -> List[CollectionEntry]:
    """The number of copies as in the source, and of the values only those it has."""
    out = [entry.model_copy() for entry in present]
    missing = sum(e.quantity for e in wanted) - sum(e.quantity for e in out)
    for entry in reversed(out):
        if missing < 0:
            part = min(-missing, entry.quantity)
            take_copies(entry, part)
            missing += part
    out = [entry for entry in out if entry.quantity > 0]
    if missing > 0:
        add_copies(out[-1], missing)
    # A price that could not be read, or has no exchange rate, does not take away the one that is there.
    unread = any(row.unit_amount is None and any(note.startswith("The price") for note in row.notes) for row in rows)
    if "price" in said and not unread and not any(without_rate(draft, row, "unit") for row in rows):
        costs = [entry_cost(entry) for entry in wanted]
        new = Cost(sum(c.priced for c in costs), sum(c.total for c in costs))
        old = [entry_cost(entry) for entry in out]
        if (new.priced, round(new.total, 6)) != (sum(c.priced for c in old), round(sum(c.total for c in old), 6)):
            left = new.priced
            for entry in out:
                part = min(left, entry.quantity)
                set_cost(entry, Cost(part, part * (new.unit or 0.0)))
                left -= part
    if "market" in said and not any(without_rate(draft, row, "market") for row in rows):
        value = next((e.market_value for e in reversed(wanted) if e.market_value), None)
        for entry in out:
            if (entry.market_value or None) != value:
                entry.market_value = value
    if "date" in said:
        day = min((e.purchase_date for e in wanted if e.purchase_date), default=None)
        for entry in out:
            entry.purchase_date = day
    return out


# --------------------------------------------------------------------------- only prices and dates


def fill_in(draft: Draft, row: Row, entries: Iterable[CollectionEntry], *, bought: bool) -> List[str]:
    """Change ``entries`` (copies of the real ones) and return what was set. Without ``overwrite_prices`` only what is empty.

    ``bought``: the row is the purchase of these copies, so its price covers as many as were bought and no more. Otherwise
    it says what each copy of the stack cost."""
    overwrite, day = draft.options.overwrite_prices, row.purchase_date or draft.order.date
    price, market = euros(draft, row, "unit"), euros(draft, row, "market")
    entries, done, left, dated = list(entries), set(), row.arrived, []
    for entry in entries:
        kept = price is not None and bool(entry.purchase_price) and not overwrite
        if price is not None and bought and not overwrite:
            old = entry_cost(entry)
            part = min(left, entry.quantity - old.priced)
            kept, left = part < 1, left - part
            if part:
                set_cost(entry, Cost(old.priced + part, old.total + part * price))
                done.add("price")
                dated.append(entry)
        elif price is not None and not kept:
            set_price(entry, price)
            done.add("price")
        if market is not None and not kept:
            entry.market_value = market
            done.add("price")
    for entry in dated or entries:  # a purchase of two copies says nothing about the day of the others
        if day and (entry.purchase_date != day if overwrite else not entry.purchase_date):
            entry.purchase_date = day
            done.add("date")
    return [name for name in ("price", "date") if name in done]
