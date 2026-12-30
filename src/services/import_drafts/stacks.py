"""What becomes of a stack (one printing, condition, language, edition and storage) when an import replaces a collection or
fills in what its copies cost. The preview and the save use the same result. Pure functions; no given entry is changed.
"""

from __future__ import annotations

from dataclasses import dataclass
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
        return frozenset(name for name, field in (("price", "purchase_price"), ("market", "market_value"), ("date", "purchase_date"),
                                                  ("position", "storage_position"), ("scanned", "scanned_at")) if field in columns)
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


def other_values(before: Sequence[CollectionEntry], after: Sequence[CollectionEntry]) -> List[str]:
    """The same where the number of copies changes too: a value that no copy had before, or that is gone from all of them."""
    if sum(e.quantity for e in before) == sum(e.quantity for e in after):
        return differences(before, after)

    def values(side: Sequence[CollectionEntry], name: str) -> set:
        return {v[1] if name == "price" else v for v in (_values(e)[name] for e in side)} - {None, 0.0}

    sides = [(name, values(before, name), values(after, name)) for name in VALUES]
    return [WORDS[name] for name, old, new in sides if new - old or old and not new]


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
    said = said - set(kept_values(draft, present, rows, said))
    if "price" in said:
        costs = [entry_cost(entry) for entry in wanted]
        new = Cost(sum(c.priced for c in costs), sum(c.total for c in costs))
        old = [entry_cost(entry) for entry in out]
        if (new.priced, round(new.total, 6)) != (sum(c.priced for c in old), round(sum(c.total for c in old), 6)):
            left = new.priced
            for entry in out:
                part = min(left, entry.quantity)
                set_cost(entry, Cost(part, part * (new.unit or 0.0)))
                left -= part
    if "market" in said:
        value = next((e.market_value for e in reversed(wanted) if e.market_value), None)
        for entry in out:
            if (entry.market_value or None) != value:
                entry.market_value = value
    if "date" in said:
        day = min((e.purchase_date for e in wanted if e.purchase_date), default=None)
        for entry in out:
            entry.purchase_date = day
    # Where they lie and when they were scanned: only what is said, and a slot only if the table names one for all of them.
    if "position" in said and len(wanted) == 1 and slot(wanted[0]):
        for entry in out:
            entry.storage_position = wanted[0].storage_position
    scanned = max((e.scanned_at for e in wanted if e.scanned_at), default=None)
    if "scanned" in said and scanned:
        for entry in out:
            entry.scanned_at = scanned
    return out


def kept_values(draft: Draft, present: Sequence[CollectionEntry], rows: Sequence[Row], said: Optional[FrozenSet[str]] = None) -> List[str]:
    """An empty field of a table means "not said", as does a price that cannot be read or has no exchange rate: what is there
    stays. Only a backup of OpenYuGi itself says "none" with it."""
    said = said_by(draft) if said is None else said
    if draft.csv is None:
        return []
    there = {"price": any(entry_cost(e).priced for e in present), "market": any(e.market_value for e in present), "date": any(e.purchase_date for e in present)}
    given = _given(draft, rows)
    return [name for name in ("price", "market", "date") if name in said and there[name] and None in given[name]]


def _given(draft: Draft, rows: Sequence[Row]) -> Dict[str, List[Any]]:
    return {"price": [euros(draft, row, "unit") for row in rows], "market": [euros(draft, row, "market") for row in rows], "date": [bought_on(draft, row) for row in rows]}


def partly_said(draft: Draft, rows: Sequence[Row], names: Sequence[str]) -> List[str]:
    """Those of :func:`kept_values` that some of the rows for this stack do name."""
    given = _given(draft, rows)
    return [name for name in names if any(value is not None for value in given[name])]


# --------------------------------------------------------------------------- only prices and dates


@dataclass
class Filled:
    """What a row set, in copies."""

    price: int = 0
    date: int = 0
    not_dated: bool = False  # it is not clear which copies were bought, so they get no day


def fill_in(draft: Draft, row: Row, entries: Sequence[CollectionEntry], before: Sequence[CollectionEntry],
            taken: Optional[Sequence[Tuple[int, int]]] = None) -> Filled:
    """Change ``entries`` (copies of the real ones) and return what was set. Without ``overwrite_prices`` only what is empty.
    ``before``: the same stacks without what other rows of this import did to them.

    ``taken``: the row is the purchase of these copies: of each stack so many without a price, and so many that have one.
    Its price covers these and no more. Otherwise it says what each copy of the stack cost. A stack has one day for all
    of its copies, so a purchase gives it only to stacks that it paid for as a whole."""
    overwrite, day = draft.options.overwrite_prices, row.purchase_date or draft.order.date
    price, market = euros(draft, row, "unit"), euros(draft, row, "market")
    out, bought, dated = Filled(), taken is not None, []
    everything = not bought or row.arrived >= sum(entry.quantity for entry in entries)
    for entry, was, (empty, priced) in zip(entries, before, taken or [(0, 0)] * len(entries)):
        copies, old = 0, entry_cost(entry)
        kept = price is not None and bool(entry.purchase_price) and not overwrite
        priced = priced if overwrite else 0
        if price is not None and bought:
            unit = entry_cost(was).unit or 0.0
            kept, copies = empty + priced < 1, empty + (priced if unit != price else 0)
            if copies:
                set_cost(entry, Cost(old.priced + empty, old.total + empty * price + priced * (price - unit)))
        elif price is not None and not kept:
            if old != Cost(entry.quantity, entry.quantity * price):
                copies = entry.quantity
            set_price(entry, price)
        if market is not None and not kept:
            if not copies and entry.market_value != market:
                copies = entry.quantity
            entry.market_value = market
        out.price += copies
        whole = bool(copies) and not entry_cost(was).priced and entry_cost(entry).priced == entry.quantity
        if day and (entry.purchase_date != day if overwrite else not entry.purchase_date):
            if everything or (empty + priced == entry.quantity if bought and overwrite else whole and not overwrite):
                dated.append(entry)
            elif not (bought and overwrite) or empty + priced:
                out.not_dated = True
    for entry in dated:
        entry.purchase_date = day
        out.date += entry.quantity
    return out
