"""The book: lots, costs and results computed from the recorded transactions.

Pure functions, nothing is stored here. Everything is derived again from the records, so
correcting a purchase price or moving a pull changes every later figure consistently, and
a change that does not add up is refused before it is written.

Cost rules:

* A purchase's extras (shipping, fees, discounts) are spread over its lines by line
  amount (all lines free: by quantity). As long as one line has no price they cannot be
  spread: the other lines keep their own price, and the extras stay with the order.
* Sales, openings and losses take copies from the named lots, in the order recorded.
* An opened product's cost goes first to its two parts, the packs and the fixed contents
  (promos included): by opening-day value if every fixed card and the loose pack have a
  price, otherwise (or if ``method`` is ``equal``) by number of cards. With an unknown pack
  size every pack counts like the fullest one recorded.
* Inside the packs, each pack has an equal share. Packs taken out unopened leave with it,
  running or finished; packs that are unopened or were never recorded keep it.
* While an opening is running, recorded cards carry only their part (recorded / expected
  cards; pack sizes unknown: packs started / packs); the rest stays with what is not opened
  yet. All of it is provisional.
* When it is finished, the share of the recorded packs is spread over their recorded and
  unrecorded cards by opening-day value, and so is the share of the fixed contents. A card
  without a price that day counts with the median value of the priced cards of that opening
  (lower one of two); if no card has a price, or ``method`` is ``equal``, all count the same.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Callable, Container, Dict, Iterable, List, Mapping, Optional, Tuple

from src.services.ledger.model import (
    ADJUST_IN, ADJUST_OUT, ADJUST_REASONS, ESTIMATE, NEVER_ARRIVED, Hold, ItemRef, Line, OpenInfo, Pull, Transaction,
)
from src.services.ledger.money import BASE_CURRENCY, convert, portion, split
from src.services.ledger.non_delivery import Copies, allocate


class LedgerError(ValueError):
    """The records would not add up; ``problems`` says why, in plain words."""

    def __init__(self, problems: Iterable[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


# --------------------------------------------------------------------------- opening progress


@dataclass
class UnitProgress:
    unit: int
    count: int
    size: Optional[int]
    closed: bool
    held: int = 0  # places kept for scanned cards that are not identified yet; not in ``count``

    @property
    def missing(self) -> Optional[int]:
        return None if self.size is None else max(0, self.size - self.count)

    @property
    def done(self) -> bool:
        return self.closed or (self.size is not None and self.count >= self.size)

    @property
    def full(self) -> bool:
        """No room for another card."""
        return self.closed or (self.size is not None and self.count + self.held >= self.size)


@dataclass
class Progress:
    recorded: int
    fixed: UnitProgress
    fixed_extra: int  # copies in unit 0 beyond the known fixed contents
    units: List[UnitProgress]  # started packs, by number
    units_total: Optional[int]  # without the packs taken out unopened
    units_taken: int
    unit_size: Optional[int]
    current_unit: Optional[int]  # the pack the next card belongs to; None: every pack is full

    @property
    def undecided(self) -> int:
        return self.fixed.held + sum(u.held for u in self.units)

    @property
    def units_started(self) -> int:
        return len(self.units)

    @property
    def units_done(self) -> int:
        return sum(1 for u in self.units if u.done)

    @property
    def units_unopened(self) -> Optional[int]:
        return None if self.units_total is None else max(0, self.units_total - len(self.units))

    @property
    def cards_left(self) -> Optional[int]:
        """Cards that can still be recorded; ``None`` when a pack size is unknown."""
        parts = [0 if self.fixed.closed else self.fixed.missing]
        parts += [0 if u.closed else u.missing for u in self.units]
        unopened = self.units_unopened
        parts.append(0 if unopened == 0 else None if unopened is None or self.unit_size is None
                     else unopened * self.unit_size)
        return None if any(p is None for p in parts) else sum(parts)

    @property
    def cards_not_recorded(self) -> Optional[int]:
        """Cards missing from started packs and the fixed contents (not from unopened packs)."""
        parts = [self.fixed.missing, *(u.missing for u in self.units)]
        return None if any(p is None for p in parts) else sum(parts)

    @property
    def expected(self) -> Optional[int]:
        """Cards in the whole product, counting packs that held more than usual."""
        missing, unopened = self.cards_not_recorded, self.units_unopened
        if missing is None or unopened is None or (unopened and self.unit_size is None):
            return None
        return self.recorded + missing + unopened * (self.unit_size or 0)

    @property
    def complete(self) -> bool:
        return self.units_unopened == 0 and self.fixed.done and all(u.done for u in self.units) and not self.undecided


def opening_progress(info: OpenInfo, pulls: Iterable[Pull], held: Optional[Mapping[int, int]] = None) -> Progress:
    """``held``: places kept for cards that are not identified yet, by pack."""
    held = held or {}
    counts: Dict[int, int] = defaultdict(int)
    fixed_extra = recorded = taken = 0
    for pull in pulls:
        if pull.whole_unit:
            taken += 1
            continue
        recorded += 1
        if pull.unit == 0 and info.fixed_slots and pull.slot is None:
            fixed_extra += 1
        else:
            counts[pull.unit] += 1

    def unit(number: int) -> UnitProgress:
        special = info.units.get(str(number))
        default = info.fixed_total if number == 0 else info.unit_size
        return UnitProgress(number, counts.get(number, 0), special.size if special and special.size else default,
                            bool(special and special.closed), held.get(number, 0))

    started = sorted({u for u in (*counts, *held) if u > 0} | {int(k) for k, v in info.units.items() if v.closed and k != "0"})
    units = [unit(number) for number in started]
    current: Optional[int] = None
    total = None if info.units_total is None else max(0, info.units_total - taken)
    if units and not units[-1].full:
        current = units[-1].unit
    elif total is None or (started[-1] if started else 0) < total:
        current = (started[-1] if started else 0) + 1
    else:
        current = next((n for n in range(1, total + 1) if not unit(n).full), None)
    return Progress(recorded, unit(0), fixed_extra, units, total, taken, info.unit_size, current)


# --------------------------------------------------------------------------- book


@dataclass
class Lot:
    id: str
    item: ItemRef
    date: str
    seq: int
    order: int
    quantity: int
    origin: str  # "buy", "open", "adjust"
    transaction_id: str
    cost: Optional[int] = None  # base cents for the whole lot, refunds already deducted
    refunded: int = 0
    used: int = 0
    remaining_cost: Optional[int] = None
    provisional: bool = False
    estimated: bool = False  # a pulled card without a price (its share rests on the median value), or part of an opening amount
    expected: int = 0  # copies left that the owner has not confirmed as received
    announced: int = 0  # the same before missing, not sent and cancelled copies were taken off
    never_came: int = 0  # part of ``used``: missing, not sent, cancelled
    unknown_reason: Optional[str] = None
    postage: int = 0  # reallocated shipping in base cents, only on partial orders
    copies: List[Copies] = field(default_factory=list)  # only when some of this purchase never came

    @property
    def retained(self) -> int:
        """End of the range for sales, openings and stock. Old orders keep their original sequence."""
        return self.quantity - self.never_came if self.copies else self.quantity

    def cost_of(self, start: int, stop: int) -> Optional[int]:
        if not self.copies:
            return None if self.cost is None else portion(self.cost, self.quantity, start, stop)
        offset = total = 0
        for row in self.copies:
            end = offset + row.count
            total += row.cost * max(0, min(stop, end) - max(start, offset))
            offset = end
        return total

    @property
    def remaining(self) -> int:
        return self.quantity - self.used

    @property
    def on_hand(self) -> int:
        """Copies the owner has: ordered copies on their way are not among them."""
        return self.remaining - self.expected

    @property
    def expected_cost(self) -> Optional[int]:
        return self.cost_of(self.retained - self.expected, self.retained)

    @property
    def on_hand_cost(self) -> Optional[int]:
        return None if self.remaining_cost is None else self.remaining_cost - self.expected_cost


@dataclass
class Movement:
    """Copies that left a lot (or, with ``lot`` None, sold copies without a recorded purchase)."""

    transaction_id: str
    line_id: str
    type: str
    date: str
    item: ItemRef
    lot: Optional[str]
    quantity: int
    cost: Optional[int] = None
    proceeds: Optional[int] = None  # base cents after the owner's fees; for losses: money refunded
    reason: Optional[str] = None
    start: int = 0
    provisional: bool = False

    @property
    def result(self) -> Optional[int]:
        return None if self.cost is None or self.proceeds is None else self.proceeds - self.cost


@dataclass
class OpeningResult:
    id: str
    lot: str
    cost: Optional[int]
    recorded_cost: Optional[int]
    unopened_cost: Optional[int]  # with packs not opened yet (running) or never recorded (finished)
    unrecorded_cost: Optional[int]  # with cards missing from recorded packs
    unrecorded_cards: Optional[int]
    taken_cost: Optional[int]  # with packs taken out unopened
    fixed_cost: Optional[int]  # the part of the fixed contents and promos, recorded or not
    not_shared: int  # the whole cost, while nobody knows how to share it between the promos and the packs
    split_rule: str  # what shared the cost between the fixed contents and the packs, see SPLIT_RULES
    unpriced_cards: int
    low_confidence_cards: int
    by_value: bool  # False: every card carries the same share
    estimate: Optional[int]  # value assumed for cards without a price; None: no card needed it
    provisional: bool
    progress: Progress
    copy: int = 0  # which copy of its lot was opened


@dataclass
class Book:
    lots: Dict[str, Lot] = field(default_factory=dict)
    movements: List[Movement] = field(default_factory=list)
    openings: Dict[str, OpeningResult] = field(default_factory=dict)
    expenses: Dict[str, Optional[int]] = field(default_factory=dict)
    # Shipping, fees and discounts that wait for a missing price: by order. None: no exchange rate either.
    not_spread: Dict[str, Optional[int]] = field(default_factory=dict)
    refunds: List[Tuple[str, str, str, int]] = field(default_factory=list)  # transaction, line, lot, base cents

    # By adjustment and order, in the adjustment currency. Only for explicit order-wide credits.
    shared_returns: Dict[Tuple[str, str], Dict[str, int]] = field(default_factory=dict)
    unchanged: Dict[str, str] = field(default_factory=dict)  # why a partial order keeps its original allocation

    def balance(self) -> Dict[str, int]:
        """Where every known cent of cost went. ``difference`` is always 0."""
        # What waits for a missing price: money paid is part of ``acquired``. A discount is not yet: it would
        # have to be taken from prices nobody knows, so ``discounts_waiting`` stands apart and in no sum.
        waiting = sum(v for v in self.not_spread.values() if v is not None and v > 0)
        discounts = sum(v for v in self.not_spread.values() if v is not None and v < 0)
        acquired = waiting + sum(l.cost + l.refunded for l in self.lots.values()
                                 if l.origin != "open" and l.cost is not None)
        out = {
            "acquired": acquired,
            "not_spread": waiting,
            "refunded": sum(l.refunded for l in self.lots.values() if l.cost is not None),
            "in_stock": sum(l.on_hand_cost for l in self.lots.values() if l.on_hand_cost is not None),
            "on_the_way": sum(l.expected_cost for l in self.lots.values() if l.expected and l.expected_cost is not None),
            "sold": sum(m.cost for m in self.movements if m.type == "sell" and m.cost is not None),
            "lost": sum(m.cost for m in self.movements if m.type == "adjust" and m.cost is not None),
            "unopened_packs": sum(o.unopened_cost or 0 for o in self.openings.values()),
            "unrecorded_cards": sum(o.unrecorded_cost or 0 for o in self.openings.values()),
            "not_shared": sum(o.not_shared for o in self.openings.values()),
        }
        out["difference"] = acquired - sum(v for k, v in out.items() if k != "acquired")
        out["discounts_waiting"] = discounts
        return out


def _base_amounts(tx: Transaction) -> Tuple[List[Optional[int]], Optional[int]]:
    """Base cents per line including its share of the extras, and the extras that cannot be spread yet."""
    known = [i for i, line in enumerate(tx.lines) if line.amount is not None]
    sign = -1 if tx.type == "sell" else 1  # fees reduce what a sale brings in
    extras, waiting = sign * sum(extra.amount for extra in tx.extras), 0
    amounts: List[Optional[int]] = [None] * len(tx.lines)
    if len(known) < len(tx.lines):
        extras, waiting = 0, convert(extras, tx.currency, tx.fx_rate) if extras else 0
        if not known:
            return amounts, waiting
    weights = [tx.lines[i].amount for i in known]
    if not any(weights):
        weights = [tx.lines[i].quantity for i in known]
    totals = [tx.lines[i].amount + share for i, share in zip(known, split(extras, weights))]
    base_total = convert(sum(totals), tx.currency, tx.fx_rate)
    if base_total is None:
        return amounts, waiting
    if tx.currency != BASE_CURRENCY:
        # Net sale lines can be negative (fees above the price); split() wants weights >= 0.
        positive = [max(0, t) for t in totals]
        if any(t < 0 for t in totals):
            singles = [convert(t, tx.currency, tx.fx_rate) for t in totals]
            rest = split(base_total - sum(singles), positive)
            totals = [s + r for s, r in zip(singles, rest)]
        else:
            totals = split(base_total, positive)
    for index, value in zip(known, totals):
        amounts[index] = value
    return amounts, waiting


def _partial_order(book: Book, tx: Transaction, missing: Dict[str, List[Tuple[int, Optional[int]]]],
                   credits: List[Tuple[str, Line, str, int]], refunds: Dict[str, int]) -> None:
    """Gather *all* credits before computing costs. Unmarked lines could be parts of a shared refund."""
    lots = [book.lots[f"{tx.id}:{line.id}"] for line in tx.lines]
    if any(lot.cost is None or any(amount is None for _, amount in missing.get(lot.id, ())) for lot in lots):
        return
    named = defaultdict(int)
    shared = []
    for entry, line, lot, amount in credits:
        scope = line.link.get("refund_scope")
        if line.link.get("refund_order") != tx.id or scope not in ("line", "order"):
            book.unchanged[tx.id] = (f"Order {tx.reference or tx.id}: the scope of an earlier refund is unknown. "
                                     "The original cost allocation is unchanged.")
            return
        if scope == "line":
            named[lot] += amount
        else:
            shared.append((entry, line, amount))

    # Convert at transaction level. Postage gets the difference, including any rounding cent.
    prices, _ = _base_amounts(tx.model_copy(update={"extras": []}))
    extras = [e for e in tx.extras if e.kind != "shipping" or e.amount < 0]
    bases, _ = _base_amounts(tx.model_copy(update={"extras": extras}))
    if any(basis < 0 for basis in bases):  # a discount also covered part of the postage
        bases = [0] * len(lots)
    postage = sum(lot.cost for lot in lots) - sum(bases)
    lines = [(lot.id, lot.quantity, price, basis) for lot, price, basis in zip(lots, prices, bases)]
    try:
        copies, gross = allocate(lines, postage, missing, named, sum(amount for _, _, amount in shared))
    except ValueError as exc:
        raise LedgerError([f"Order {tx.reference or tx.id}: {exc}"]) from exc
    for row in copies:
        book.lots[row.lot].copies.append(row)
    for lot, basis in zip(lots, bases):
        lot.cost = gross[lot.id]
        lot.postage = lot.cost - basis
        refunds[lot.id] = lot.cost - sum(row.count * row.cost for row in lot.copies)

    if shared:
        # Keep each cash entry on its own date. Only its attribution to the order's lots changes.
        credits[:] = [row for row in credits if row[1].link["refund_scope"] == "line"]
        left = [refunds[lot.id] - named[lot.id] for lot in lots]
        by_entry = defaultdict(list)
        for entry, line, amount in shared:
            by_entry[entry].append((line, amount))
        for entry, rows in by_entry.items():
            shares = split(sum(amount for _, amount in rows), left)
            if not any(shares):  # less than half a base cent
                continue
            cash = split(sum(line.amount for line, _ in rows), shares)
            book.shared_returns[entry, tx.id] = {lot.id: value for lot, value in zip(lots, cash) if value}
            for i, part in enumerate(shares):
                if part:
                    credits.append((entry, rows[0][0], lots[i].id, part))
                    left[i] -= part


def _arrived_note(taken: int, lot: Lot) -> str:
    arrived = lot.on_hand + lot.used - lot.never_came
    return (f"{taken} {'copy' if taken == 1 else 'copies'} used, but only {arrived} of {lot.quantity} from {lot.date} arrived; "
            "confirm first that the others arrived")


def _shape_problems(tx: Transaction) -> List[str]:
    """Rules one transaction must meet on its own."""
    problems, where = [], f"{tx.type} {tx.reference or tx.id}"
    if len({line.id for line in tx.lines}) != len(tx.lines):
        problems.append(f"{where}: line ids must be unique")
    if (tx.type == "open") != (tx.open is not None):
        problems.append(f"{where}: opening details belong to openings only")
    if tx.extras and tx.type not in ("buy", "sell"):
        problems.append(f"{where}: shipping and fees belong to a purchase or sale")
    for line in tx.lines:
        name = f"{where}, {line.item.label or line.item.key if line.item else line.label or 'line ' + line.id}"
        taken = sum(s.quantity for s in line.sources)
        if line.amount is not None and line.amount < 0:
            problems.append(f"{name}: the amount must not be negative")
        if line.expected and (tx.type != "buy" or line.expected > line.quantity):
            problems.append(f"{name}: only copies that were bought can still be on their way")
        if line.unknown_quantity and tx.type != "sell":
            problems.append(f"{name}: only sales can include copies without a purchase record")
        if tx.type == "expense":
            if line.amount is None or line.sources or line.item:
                problems.append(f"{name}: an expense needs an amount and no item")
        elif line.item is None:
            problems.append(f"{name}: an item is needed")
        elif tx.type == "buy":
            if line.sources or line.quantity < 1:
                problems.append(f"{name}: a purchase needs a quantity of at least 1")
        elif tx.type == "sell":
            if line.amount is None or line.quantity < 1:
                problems.append(f"{name}: a sale needs a quantity and an amount")
            if taken + line.unknown_quantity != line.quantity or any(s.quantity == 0 for s in line.sources):
                problems.append(f"{name}: the copies taken from purchases do not add up to {line.quantity}")
        elif tx.type == "open":
            if len(tx.lines) != 1 or line.quantity != 1 or taken != 1 or len(line.sources) != 1:
                problems.append(f"{name}: an opening opens exactly one sealed copy")
        elif line.reason not in ADJUST_REASONS:
            problems.append(f"{name}: the reason must be one of {', '.join(sorted(ADJUST_REASONS))}")
        elif line.reason in ADJUST_IN:
            if line.sources or line.quantity < 1:
                problems.append(f"{name}: a quantity of at least 1 is needed")
        elif line.reason in ADJUST_OUT:
            if line.quantity < 1 or taken != line.quantity or any(s.quantity == 0 for s in line.sources):
                problems.append(f"{name}: name the purchase each of the {line.quantity} copies came from")
        elif len(line.sources) != 1 or taken or line.quantity or not line.amount:
            problems.append(f"{name}: a refund needs one purchase, an amount and no quantity")
    if tx.type == "buy" and all(l.amount is not None for l in tx.lines):
        if sum(l.amount for l in tx.lines) + sum(e.amount for e in tx.extras) < 0:
            problems.append(f"{where}: discounts are larger than the order")
    if tx.finished_before_opening:
        problems.append(f"{where}: it cannot be finished ({tx.open.finished_on}) before it was opened ({tx.date})")
    return problems


def median_low(values: List[int]) -> int:
    return sorted(values)[(len(values) - 1) // 2]


def typical_value(info: OpenInfo, pulls: Iterable[Pull]) -> Optional[int]:
    """What a card without a price counts as; ``None`` if every card counts the same."""
    known = [p.valuation.amount for p in pulls if p.valuation and p.valuation.amount is not None]
    return median_low(known) if any(known) and info.method == "value" else None


def opening_weights(info: OpenInfo, pulls: List[Pull], missing: int, typical: Optional[int]) -> List[int]:
    """Weights of each pull plus one last entry for all unrecorded cards together."""
    equal = [1] * len(pulls) + [missing]
    if typical is None:
        return equal
    values = [p.valuation.amount if p.valuation else None for p in pulls]
    other = typical if info.unrecorded_value is None else info.unrecorded_value
    weights = [typical if v is None else v for v in values] + [missing * other]
    return weights if any(weights) else equal


# What shared the cost of an opened product between its fixed contents (promos) and its packs.
USES = {"sell": "the sale", "open": "the opening", "adjust": "the entry"}
SPLIT_RULES = {
    "none": "there is only one of the two",
    "value": "opening-day values of the fixed cards and of a loose pack",
    "cards": "number of cards",
    "fullest_pack": "number of cards; every pack counts like the fullest one recorded, because the size is unknown",
    "unknown": "not shared: the cards per pack are unknown and no pack is recorded",
}


@dataclass
class _Shares:
    cards: Dict[str, Optional[int]]  # by pull id
    held: Optional[int] = None  # not opened yet, or never recorded
    unrecorded: Optional[int] = None  # None: nobody knows how many cards are missing
    packs: List[Optional[int]] = field(default_factory=list)  # one per pack taken out
    fixed: Optional[int] = None  # the part of the fixed contents and promos
    not_shared: int = 0
    rule: str = "none"


def _divide(total: int, mine: int, others: int) -> Tuple[int, int]:
    """``total`` by two counts; without anything to count it stays with the others."""
    if not mine + others:
        return 0, total
    first, second = split(total, [mine, others])
    return first, second


def _spread(tx: Transaction, cost: Optional[int], cards: List[Pull], progress: Progress) -> _Shares:
    """Share out the cost of one opened product. The parts always add up to ``cost``."""
    info, taken = tx.open, progress.units_taken
    fixed, inside = [p for p in cards if p.unit == 0], [p for p in cards if p.unit != 0]
    unopened, started = progress.units_unopened or 0, progress.units_started
    sizes = [u.missing for u in progress.units]
    fixed_missing, missing = progress.fixed.missing, None if None in sizes else sum(sizes)
    stated = info.unrecorded_cards
    if info.finished and stated is not None and (fixed_missing is None or missing is None):
        fixed_missing = min(stated, fixed_missing or 0) if inside else stated
        missing = stated - fixed_missing

    # First between the fixed contents and the packs ...
    packs = started + unopened + taken if progress.units_total is not None else max(started, 1)
    size = progress.unit_size or max((max(u.count, u.size or 0) for u in progress.units), default=0)
    pack_cards = sum(max(u.count, u.size or size) for u in progress.units) if missing is None else len(inside) + missing
    counts = [len(fixed) + (fixed_missing or 0), pack_cards + (packs - started) * size]
    estimated = progress.unit_size is None and (missing is None or packs > started)
    rule = "none" if not counts[0] or not packs else "unknown" if not size else "fullest_pack" if estimated else "cards"
    prices = [p.valuation.amount if p.valuation else None for p in fixed]
    pack_price = info.unit_valuation.amount if info.unit_valuation else None
    if info.method == "value" and packs and fixed and not fixed_missing and None not in prices and pack_price is not None \
            and (sum(prices) or pack_price):
        counts, rule = [sum(prices), pack_price * packs], "value"
    if cost is None or rule == "unknown":
        return _Shares({p.id: None for p in cards}, packs=[None] * taken, not_shared=cost or 0, rule=rule)
    fixed_part, packs_part = _divide(cost, *counts)

    # ... then inside each of the two.
    typical = typical_value(info, cards)
    out = _Shares({}, held=0, unrecorded=0, fixed=fixed_part, rule=rule)

    def give(total: int, group: List[Pull], gone: int = 0) -> None:
        if not group and not gone:
            out.held += total
            return
        parts = split(total, opening_weights(info, group, gone, typical))
        out.cards.update(zip((p.id for p in group), parts))
        out.unrecorded += parts[-1]

    if info.finished:
        # Taking one of the packs nobody opened out later leaves the cards' cost alone.
        outside, packs_part = _divide(packs_part, unopened + taken, packs - unopened - taken)
        taken_part, held = _divide(outside, taken, unopened)
        out.held += held
        give(fixed_part, fixed, fixed_missing or 0)
        give(packs_part, inside, missing or 0)
        if missing is None or fixed_missing is None:
            out.unrecorded = None
    else:
        taken_part, packs_part = _divide(packs_part, taken, packs - taken)
        now, later = _divide(fixed_part, len(fixed), fixed_missing or 0)
        out.held += later
        give(now, fixed)
        if not inside:
            now, later = 0, packs_part
        elif missing is not None and (not unopened or progress.unit_size):
            now, later = _divide(packs_part, len(inside), missing + unopened * (progress.unit_size or 0))
        else:
            now, later = _divide(packs_part, started, unopened)
        out.held += later
        give(now, inside)
    out.packs = split(taken_part, [1] * taken)
    return out


def _pull_lot(pull: Pull, tx: Transaction, order: int) -> Lot:
    return Lot(pull.id, pull.item, tx.date, tx.seq, order, 1, "open", tx.id)


def _pack_problems(tx: Transaction, mine: List[Pull], held: Mapping[int, int]) -> List[str]:
    name, total = tx.lines[0].item.label, tx.open.units_total
    taken = sum(1 for p in mine if p.whole_unit)
    used = max([*(p.unit for p in mine if not p.whole_unit), *held], default=0)
    if taken and total is None:
        return [f"{name}: enter first how many packs it has"]
    if taken and taken + used > total:
        return [f"{name}: {taken} packs were taken out unopened and cards are recorded up to pack {used}, "
                f"but it has only {total} packs"]
    return []


def _twice(pulls: Mapping[str, Pull], holds: Mapping[str, Hold]) -> List[str]:
    waiting = {h.source_ref for h in holds.values()}
    return [f"{p.item.label or p.id}: this scan waits for a decision too; remove it from the cards to be decided first"
            for p in pulls.values() if p.source_ref in waiting] if waiting else []


def _settle(lot: Lot, refund: int = 0) -> None:
    """What is left of the cost of a lot once its own cost is known."""
    if refund:
        if lot.cost is None:
            raise LedgerError([f"{lot.item.label or lot.id}: its cost is unknown, so a refund cannot be deducted; "
                               "enter the cost first"])
        if refund > lot.cost:
            raise LedgerError([f"{lot.item.label or lot.id}: refunds are higher than its cost"])
        lot.refunded, lot.cost = refund, lot.cost - refund
    if lot.cost is not None:
        lot.remaining_cost = lot.cost_of(lot.retained - lot.remaining, lot.retained)


def _share_opening(book: Book, tx: Transaction, mine: List[Pull], held: Mapping[int, int], copy: int,
                   settle: Callable[[Lot], None]) -> None:
    """Pass the cost of one opened product on to what came out of it."""
    lot = book.lots[tx.lines[0].sources[0].lot]
    cost = lot.cost_of(copy, copy + 1)
    progress = opening_progress(tx.open, mine, held)
    cards = [p for p in mine if not p.whole_unit]
    packs = [p for p in mine if p.whole_unit]
    shares = _spread(tx, cost, cards, progress)
    provisional = lot.provisional or not tx.open.finished
    estimate = typical_value(tx.open, cards)
    unpriced = {p.id for p in cards if p.valuation is None or p.valuation.amount is None}
    for pull, part in zip(cards + packs, [shares.cards[p.id] for p in cards] + shares.packs):
        pulled = book.lots[pull.id]
        pulled.cost = part
        pulled.provisional = provisional  # of a pack taken out too: a promo can still take its part
        pulled.estimated = estimate is not None and pull.id in unpriced
        pulled.unknown_reason = None if part is not None else "the cost of the opened product is unknown" \
            if cost is None else "the number of cards per pack is unknown"
        settle(pulled)
    missing = progress.cards_not_recorded
    assumed = unpriced or (tx.open.finished and missing and tx.open.unrecorded_value is None)
    whole = None not in shares.cards.values() and shares.held is not None
    book.openings[tx.id] = OpeningResult(
        tx.id, lot.id, cost, sum(shares.cards.values()) if whole else None, shares.held, shares.unrecorded,
        tx.open.unrecorded_cards if missing is None else missing,
        None if None in shares.packs or shares.held is None else sum(shares.packs), shares.fixed,
        shares.not_shared, shares.rule, len(unpriced),
        sum(1 for p in cards if p.valuation is not None and p.valuation.confidence == "low"),
        estimate is not None, estimate if assumed else None, provisional, progress, copy)


def update_book(book: Book, transactions: Mapping[str, Transaction], pulls: Mapping[str, Pull], holds: Mapping[str, Hold],
                opening_ids: Iterable[str]) -> Optional[Book]:
    """The book after only the cards of these openings changed: the same as :func:`build_book`, but quick, so that
    a display can be scanned card by card. ``None``: something else depends on these cards, build it anew."""
    changed = set(opening_ids)
    if any(opening_id not in book.openings for opening_id in changed):
        return None
    if any(lot.origin == "open" and lot.transaction_id in changed and (lot.used or lot.refunded) for lot in book.lots.values()):
        return None  # sold, lost or opened already
    new = replace(book, lots={i: lot for i, lot in book.lots.items() if lot.origin != "open" or lot.transaction_id not in changed},
                  openings=dict(book.openings))
    mine: Dict[str, List[Pull]] = {opening_id: [] for opening_id in changed}
    held: Dict[str, Dict[int, int]] = {opening_id: defaultdict(int) for opening_id in changed}
    for pull in pulls.values():
        if pull.opening_id in changed:
            mine[pull.opening_id].append(pull)
    for hold in holds.values():
        if hold.opening_id in changed:
            held[hold.opening_id][hold.unit] += 1
    problems = _twice(pulls, holds)
    if problems:
        raise LedgerError(problems)
    for opening_id in changed:
        tx, cards = transactions[opening_id], sorted(mine[opening_id], key=lambda p: (p.seq, p.order, p.id))
        problems = _pack_problems(tx, cards, held[opening_id])
        if problems:
            raise LedgerError(problems)
        new.lots.update((pull.id, _pull_lot(pull, tx, order)) for order, pull in enumerate(cards, 1))
        _share_opening(new, tx, cards, held[opening_id], book.openings[opening_id].copy, _settle)
    return new


def build_book(transactions: Mapping[str, Transaction], pulls: Mapping[str, Pull], holds: Optional[Mapping[str, Hold]] = None,
               stored: Optional[Container[Tuple[str, str, str]]] = None) -> Book:
    """Derive the whole book; raises :class:`LedgerError` if the records do not add up.

    ``stored``: before a write, which copies are taken from which lot already (item key, lot, item key of the lot). Those were the same
    item when they were entered, also if the catalog says otherwise by now; anything new must be the same item today."""
    problems: List[str] = []
    txs = sorted(transactions.values(), key=lambda t: (t.seq, t.id))
    for tx in txs:
        problems.extend(_shape_problems(tx))
    if problems:
        raise LedgerError(problems)

    book = Book()
    amounts: Dict[str, List[Optional[int]]] = {}
    for tx in txs:
        amounts[tx.id], waiting = _base_amounts(tx)
        if tx.type == "expense":
            book.expenses[tx.id] = None if None in amounts[tx.id] else sum(amounts[tx.id])
        if tx.type == "buy" and waiting != 0:
            book.not_spread[tx.id] = waiting
        for order, line in enumerate(tx.lines):
            if tx.type == "buy" or line.reason in ADJUST_IN:
                cost = amounts[tx.id][order]
                reason = None if cost is not None else "no price recorded" if line.amount is None else "no exchange rate"
                lot = Lot(f"{tx.id}:{line.id}", line.item, tx.date, tx.seq, order, line.quantity, tx.type, tx.id,
                          cost=cost, unknown_reason=reason, provisional=tx.type == "buy" and waiting != 0,
                          estimated=cost is not None and ESTIMATE in line.link)
                book.lots[lot.id] = lot

    by_opening: Dict[str, List[Pull]] = defaultdict(list)
    held: Dict[str, Dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for pull in sorted(pulls.values(), key=lambda p: (p.seq, p.order, p.id)):
        tx = transactions.get(pull.opening_id)
        if tx is None or tx.type != "open":
            problems.append(f"{pull.item.label or pull.id}: its opened product does not exist")
            continue
        by_opening[tx.id].append(pull)
        book.lots[pull.id] = _pull_lot(pull, tx, len(by_opening[tx.id]))
    for hold in (holds or {}).values():
        if transactions.get(hold.opening_id) is None:
            problems.append("a card that is not decided yet belongs to an opened product that does not exist")
        held[hold.opening_id][hold.unit] += 1
    problems.extend(_twice(pulls, holds or {}))
    for opening_id in {**by_opening, **held}:
        if opening_id in transactions:
            problems.extend(_pack_problems(transactions[opening_id], by_opening.get(opening_id, []), held.get(opening_id, {})))

    # Quantities first: they do not depend on any cost.
    starts: Dict[Tuple[str, str, int], int] = {}
    refunds: Dict[str, int] = defaultdict(int)
    missing = defaultdict(list)
    positions = {}
    credits = defaultdict(list)
    for tx in txs:
        for order, line in enumerate(tx.lines):
            for index, source in enumerate(line.sources):
                lot = book.lots.get(source.lot)
                label = line.item.label or line.item.key if line.item else line.id
                if lot is None:
                    problems.append(f"{label}: {USES.get(tx.type, 'an entry')} of {tx.date} needs copies whose purchase or opened product is not there (any more)")
                    continue
                if line.item and not (line.item.same_item(lot.item) or line.item.can_be(lot.item) and (
                        stored is None or (line.item.key, lot.id, lot.item.key) in stored)):
                    problems.append(f"{label}: {source.lot} is a different item ({lot.item.label or lot.item.key})")
                if source.quantity == 0:
                    if lot.origin == "open" and lot.id in pulls and (lot.item.kind == "card" or pulls[lot.id].whole_unit):
                        problems.append(f"{label}: its cost is only a share of the opened product; record the refund on "
                                        f"the product ({transactions[lot.transaction_id].lines[0].sources[0].lot})")
                        continue
                    amount = amounts[tx.id][order]
                    if amount is None:
                        problems.append(f"{label}: enter the exchange rate of the refund first")
                    refunds[lot.id] += amount or 0
                    credits[lot.transaction_id].append((tx.id, line, lot.id, amount or 0))
                    continue
                key = (tx.id, line.id, index)
                starts[key] = lot.used
                if lot.never_came:
                    positions[key] = (lot.id, lot.used - lot.never_came)
                lot.used += source.quantity
                if line.reason in NEVER_ARRIVED:
                    lot.never_came += source.quantity
                    positions[key] = (lot.id, lot.quantity - lot.never_came)
                    offset = sum(s.quantity for s in line.sources[:index])
                    amount = amounts[tx.id][order] if line.amount is not None else 0
                    proceeds = None if amount is None else portion(amount, line.quantity, offset, offset + source.quantity)
                    missing[lot.id].append((source.quantity, proceeds))
                if lot.used > lot.quantity:
                    problems.append(f"{lot.item.label or lot.id}: {lot.used} copies used, but only {lot.quantity} "
                                    f"came from {lot.id}")
        for line in tx.lines:
            if tx.type == "buy" and line.expected:
                book.lots[f"{tx.id}:{line.id}"].announced = line.expected
    for lot in book.lots.values():
        lot.expected = max(0, lot.announced - lot.never_came)
        if lot.on_hand < 0 <= lot.remaining:
            problems.append(f"{lot.item.label or lot.id}: {_arrived_note(lot.used - lot.never_came, lot)}")
    if problems:
        raise LedgerError(problems)

    # Missing copies consume a purchase from the back. Sales and openings still start at the front.
    for tx in txs:
        if tx.type == "buy" and any(f"{tx.id}:{line.id}" in missing for line in tx.lines):
            _partial_order(book, tx, missing, credits[tx.id], refunds)
    for key, (lot_id, position) in positions.items():
        if book.lots[lot_id].copies:
            starts[key] = position
    for group in credits.values():
        book.refunds.extend((entry, line.id, lot, amount) for entry, line, lot, amount in group)

    # Costs along the chain case -> box -> card.
    ready: set = set()

    def settle(lot: Lot) -> None:
        _settle(lot, refunds.get(lot.id, 0))
        ready.add(lot.id)

    for lot in book.lots.values():
        if lot.origin != "open":
            settle(lot)
    waiting = [tx for tx in txs if tx.type == "open"]
    while waiting:
        later = []
        for tx in waiting:
            line = tx.lines[0]
            source = line.sources[0]
            if source.lot not in ready:
                later.append(tx)
                continue
            _share_opening(book, tx, by_opening.get(tx.id, []), held.get(tx.id, {}), starts[(tx.id, line.id, 0)], settle)
        if len(later) == len(waiting):
            raise LedgerError(["an opened product cannot come out of itself"])
        waiting = later

    for tx in txs:
        if tx.type not in ("sell", "adjust"):
            continue
        for order, line in enumerate(tx.lines):
            if tx.type == "adjust" and line.reason not in ADJUST_OUT:
                continue
            total = amounts[tx.id][order]
            if tx.type == "adjust" and line.amount is None:
                total = 0  # nothing was refunded
            position = 0
            rows = [(s.lot, s.quantity, i) for i, s in enumerate(line.sources)]
            if line.unknown_quantity:
                rows.append((None, line.unknown_quantity, -1))
            for lot_id, quantity, index in rows:
                proceeds = None if total is None else portion(total, line.quantity, position, position + quantity)
                position += quantity
                move = Movement(tx.id, line.id, tx.type, tx.date, line.item, lot_id, quantity,
                                proceeds=proceeds, reason=line.reason)
                if lot_id is not None:
                    lot = book.lots[lot_id]
                    start = starts[(tx.id, line.id, index)]
                    move.provisional = lot.provisional
                    move.start = start
                    move.cost = lot.cost_of(start, start + quantity)
                book.movements.append(move)
    return book
