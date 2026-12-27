"""Profit and loss, derived from the book. No game rules and no rounding of its own.

Everything the ledger knows is first turned into facts (one purchase line, one sale, one
opened product, the copies still held, ...). A result line is the sum of the facts with the
same key and the totals are the sum of all lines, so lines always add up to the totals.

Rules:

* ``None`` is "unknown", never 0. A sum over some known and some unknown parts is the sum of
  the known ones, and ``unknown`` counts the copies left out. If no part is known, it is ``None``.
* Shipping and fees never include a discount; each has its own figure. ``money_out`` and ``money_in``
  are after both.
* Realized: money from sales after fees, less what the sold copies cost; only copies with a
  known cost. Unrealized: today's value less the cost of the copies held; only copies with a
  known cost and a price.
* What came in and went out is filtered by the period. What is held is always as of today.
* An opened product passes its cost on: to its cards, the packs still closed, and what was not
  recorded. The product itself no longer counts, so nothing is counted twice.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date as date_type
from fractions import Fraction
from typing import Callable, Dict, FrozenSet, Iterable, List, Literal, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from src.services.ledger.book import Book, Lot
from src.services.ledger.model import ItemRef, Transaction, Valuation
from src.services.ledger.money import convert, portion, split

GroupBy = Literal["total", "area", "item", "product", "opening", "set", "month"]

MONEY = (
    "money_out", "of_which_shipping_fees", "purchase_discounts", "of_which_opening_amount",
    "money_in", "of_which_refunds", "sale_fees", "sale_discounts",
    "cost", "from_openings_cost", "opened_cost",
    "sold_cost", "realized", "lost_cost", "lost_result", "expenses",
    "held_cost", "held_cost_unpriced", "held_value", "held_value_low", "held_value_high", "held_value_unknown_cost",
    "unrealized", "on_the_way_cost", "not_recorded_cost", "unassigned_cost",
)
COPIES = ("copies_bought", "copies_sold", "copies_opened", "copies_gone", "copies_held", "copies_on_the_way",
          "packs_left", "copies_not_in_collection")
# What a cent of ``cost`` became. The parts add up to it (without a period).
COST_PARTS = ("sold_cost", "lost_cost", "expenses", "held_cost", "on_the_way_cost", "not_recorded_cost", "unassigned_cost")
UNKNOWN = ("money_out", "money_in", "copies_sold", "copies_gone", "copies_opened", "copies_held", "value_held")

Key = Tuple[str, str, str]


@dataclass
class Fact:
    """One thing that happened (with a ``date``), or something held today (without)."""

    place: str  # a key of AREAS
    date: Optional[str]
    item: Optional[ItemRef] = None
    opening: Optional[str] = None
    money: Dict[str, Optional[int]] = field(default_factory=dict)
    copies: Dict[str, int] = field(default_factory=dict)
    unknown: Dict[str, int] = field(default_factory=dict)
    provisional: bool = False
    estimated: bool = False


class Holding(NamedTuple):
    """Copies in the owner's collections, whatever the ledger says about them."""

    item: ItemRef
    quantity: int


class PackValue(NamedTuple):
    """Today's value of all closed packs of one opened product."""

    value: Valuation
    by_share: bool  # no price for a loose pack: a share of the closed product's price


@dataclass
class ResultLine:
    key: str
    label: str
    item: Optional[ItemRef] = None
    money: Dict[str, Optional[int]] = field(default_factory=dict)
    copies: Dict[str, int] = field(default_factory=dict)
    unknown: Dict[str, int] = field(default_factory=dict)
    provisional: bool = False
    estimated: bool = False
    result: Optional[int] = None


class Month(NamedTuple):
    month: str
    money_in: Optional[int]
    money_out: Optional[int]
    realized: Optional[int]
    net_so_far: Optional[int]  # money put in since the beginning, less what came back; None: no amount is known


def identity(item: ItemRef) -> Key:
    return item.identity


Span = Tuple[int, int]


class Extras(NamedTuple):
    """Shipping and fees, and discounts, in base cents. ``None``: there are some, but nobody can say how much."""

    fees: Optional[int]
    discounts: Optional[int]


def order_extras(tx: Transaction) -> Extras:
    """Those of a whole purchase or sale. Shipping the buyer paid is neither: it is part of the money that came in."""
    fees = sum(e.amount for e in tx.extras if e.amount > 0 and e.kind != "discount")
    discounts = sum(abs(e.amount) for e in tx.extras if e.kind == "discount" or (tx.type == "buy" and e.amount < 0))
    return Extras(*(convert(one, tx.currency, tx.fx_rate) if one else 0 for one in (fees, discounts)))


def extra_shares(tx: Transaction, book: Optional[Book] = None) -> Dict[str, Extras]:
    """The same per line, spread like the book spreads them. While a price is missing nobody knows the shares."""
    whole = order_extras(tx)
    weights = [line.amount for line in tx.lines]
    if None in weights:
        return {line.id: Extras(*(one and None for one in whole)) for line in tx.lines}
    if not any(weights):
        weights = [line.quantity for line in tx.lines]
    fees, discounts = ([None] * len(weights) if one is None else split(one, weights) for one in whole)
    if book and book.lots and tx.type == "buy" and whole.fees:
        postage = [book.lots[f"{tx.id}:{line.id}"].postage for line in tx.lines]
        if any(postage):
            shipping = min(whole.fees, sum(postage))
            fees = [a + b for a, b in zip(split(shipping, postage), split(whole.fees - shipping, weights))]
    return {line.id: Extras(*parts) for line, *parts in zip(tx.lines, fees, discounts)}


def part_of(amount: Optional[int], count: int, start: int, stop: int) -> Optional[int]:
    return None if amount is None else portion(amount, count, start, stop)


class Chosen(NamedTuple):
    """The choice of some collection files."""

    names: FrozenSet[str]
    counts: Mapping[Key, Mapping[str, Tuple[int, int]]]  # copies per file: all, and without stacks another file has too
    places: Mapping[str, Sequence[Tuple[str, int]]]  # lot: the files its copies were put into, as far as that is recorded


class Held(NamedTuple):
    here: Dict[str, List[Span]]  # which copies of each card lot lie in the chosen files
    unknown: Dict[Key, int]  # copies there that the ledger does not know
    assumed: Dict[Key, int]  # copies there for which another cost would fit just as well
    in_a_file: Set[str]  # card lots of which a copy lies in some file, chosen or not

    def notes(self, mine: Callable[[Key], bool] = lambda key: True) -> List[str]:
        count = sum(copies for key, copies in self.assumed.items() if mine(key))
        return [f"For {count} {'card' if count == 1 else 'cards'} it is not recorded which collection file holds the copy with which cost; "
                "the split between the files is an assumption."] if count else []


def held_in(book: Book, chosen: Chosen) -> Held:
    """Every copy belongs to one file, so that the files add up. First where the copy was recorded to go. The rest is
    shared out in the order of the purchases and file names, and named as an assumption if that decides about a cost."""
    lots: Dict[Key, List[Lot]] = defaultdict(list)
    for lot in book.lots.values():
        if lot.on_hand > 0 and lot.item.kind == "card":
            lots[identity(lot.item)].append(lot)
    held = Held({lot.id: [] for of_card in lots.values() for lot in of_card}, {}, {}, set())
    for key, by_file in chosen.counts.items():
        mine = lots.get(key, [])
        if not by_file.keys() & chosen.names:
            count = sum(copies for copies, _ in by_file.values())
            for lot in mine:
                if count > 0:
                    held.in_a_file.add(lot.id)
                count -= lot.on_hand
            continue
        # With more copies than the ledger knows, a copied file must not take the known ones from the chosen file.
        which = 0 if sum(count for count, _ in by_file.values()) <= sum(lot.on_hand for lot in mine) else 1
        room = {file: by_file[file][which] for file in sorted(by_file)}
        whole = {file: by_file[file][0] for file in by_file}  # what is recorded counts, also if another file has the same stack
        placed = {lot.id: 0 for lot in mine}

        def put(lot: Lot, file: str, most: int, there: Mapping[str, int]) -> None:
            count, start = min(most, lot.on_hand - placed[lot.id], there.get(file, 0)), placed[lot.id]
            if count > 0:
                placed[lot.id] += count
                held.in_a_file.add(lot.id)
                room[file], whole[file] = max(0, room[file] - count), whole[file] - count
                if file in chosen.names:
                    held.here[lot.id].append((start, start + count))

        for lot in mine:
            for file, most in chosen.places.get(lot.id, ()):
                put(lot, file, most, whole)
        rest = [lot for lot in mine if placed[lot.id] < lot.on_hand]
        left = sum(lot.on_hand - placed[lot.id] for lot in rest)
        there, elsewhere = (sum(count for file, count in room.items() if (file in chosen.names) is chosen_one) for chosen_one in (True, False))
        costs = {None if lot.on_hand_cost is None else Fraction(lot.on_hand_cost, lot.on_hand) for lot in rest}
        if there + elsewhere > left:
            costs.add(None)
        if there and rest and len(costs) > 1 and (elsewhere or left > there):
            held.assumed[key] = there
        for lot in rest:
            for file in room:
                put(lot, file, lot.on_hand, room)
        held.unknown[key] = sum(count for file, count in room.items() if file in chosen.names)
    return held


def _plus(one: Optional[int], other: Optional[int], sign: int = 1) -> Optional[int]:
    return None if one is None or other is None else one + sign * other


def _place(item: ItemRef, lot: Optional[Lot]) -> str:
    if item.kind != "card":
        return "sealed" if item.kind == "sealed" else "accessory"
    return "opened" if lot is not None and lot.origin == "open" else "single"


def _held(copies: int, cost: Optional[int], value: Optional[int], low: Optional[int],
          high: Optional[int]) -> Tuple[Dict[str, Optional[int]], Dict[str, int]]:
    money: Dict[str, Optional[int]] = {
        "held_cost": cost, "held_value": value, "unrealized": _plus(value, cost, -1),
        "held_value_low": value if low is None else low, "held_value_high": value if high is None else high}
    unknown = {}
    if cost is None:
        unknown["copies_held"] = copies
        money["held_value_unknown_cost"] = value
    if value is None:
        unknown["value_held"] = copies
        money["held_cost_unpriced"] = cost
    return money, unknown


def _held_at(copies: int, cost: Optional[int], price: Valuation) -> Tuple[Dict[str, Optional[int]], Dict[str, int]]:
    def times(each: Optional[int]) -> Optional[int]:
        return None if each is None or price.amount is None else each * copies

    return _held(copies, cost, times(price.amount), times(price.low), times(price.high))


def collect(transactions: Mapping[str, Transaction], book: Book, *, quote: Callable[[ItemRef], Valuation],
            pack_value: Callable[[Transaction, int], PackValue],
            holdings: Optional[Iterable[Holding]] = None, held: Optional[Held] = None) -> List[Fact]:
    """Every fact of the ledger. With ``holdings`` also the copies held that it does not know. With ``held`` only the
    cards in some of the collections count as held."""
    facts: List[Fact] = []
    fees = {tx.id: extra_shares(tx, book) for tx in transactions.values() if tx.type in ("buy", "sell")}

    def about(item: ItemRef, lot: Optional[Lot], date: Optional[str]) -> Fact:
        from_opening = lot is not None and lot.origin == "open" and lot.item.kind != "sealed"
        fact = Fact(_place(item, lot), date, item, lot.transaction_id if from_opening else None,
                    provisional=bool(lot and lot.provisional), estimated=bool(lot and lot.estimated))
        facts.append(fact)
        return fact

    # What came in.
    for lot in book.lots.values():
        fact = about(lot.item, lot, lot.date)
        paid = None if lot.cost is None else lot.cost + lot.refunded  # refunds are facts of their own
        if lot.origin == "open":
            fact.money = {"from_openings_cost": paid, "cost": paid}
            continue
        if lot.origin == "buy":
            fact.copies["copies_bought"] = lot.quantity
            extra = fees[lot.transaction_id][lot.id.partition(":")[2]]
            fact.money = {"money_out": paid, "cost": paid, "of_which_shipping_fees": extra.fees, "purchase_discounts": extra.discounts}
            if paid is None:
                fact.unknown["money_out"] = lot.quantity
        elif paid is not None:  # what the owner says earlier copies cost
            fact.money = {"money_out": paid, "cost": paid, "of_which_opening_amount": paid}
    for tx in transactions.values():
        if tx.type != "buy" or not tx.extras or all(line.amount is not None for line in tx.lines):
            continue
        # A discount that is larger than shipping and fees waits outside of what was paid, see Book.balance().
        waiting, extra = book.not_spread.get(tx.id, 0), order_extras(tx)
        paid = waiting and max(0, waiting)
        facts.append(Fact("order", tx.date, provisional=True, money={
            "money_out": paid, "of_which_shipping_fees": extra.fees, "purchase_discounts": extra.discounts, "cost": paid, "unassigned_cost": paid}))
    for tx_id, amount in book.expenses.items():
        facts.append(Fact("expense", transactions[tx_id].date, unknown={"money_out": 1} if amount is None else {},
                          money={"money_out": amount, "cost": amount, "expenses": amount}))
    for tx_id, line_id, lot_id, amount in book.refunds:
        about(book.lots[lot_id].item, book.lots[lot_id], transactions[tx_id].date).money = {
            "money_in": amount, "of_which_refunds": amount, "cost": -amount}

    # What went out.
    lines = {(tx.id, line.id): line for tx in transactions.values() for line in tx.lines}
    sold_before: Dict[Tuple[str, str], int] = defaultdict(int)
    for move in book.movements:
        lot = book.lots[move.lot] if move.lot else None
        fact = about(lot.item if lot else move.item, lot, move.date)
        if move.type == "sell":
            where = (move.transaction_id, move.line_id)
            start, sold_before[where] = sold_before[where], sold_before[where] + move.quantity
            fee, discount = (part_of(one, lines[where].quantity, start, start + move.quantity) for one in fees[move.transaction_id][move.line_id])
            fact.copies["copies_sold"] = move.quantity
            fact.money = {"money_in": move.proceeds, "sold_cost": move.cost, "realized": move.result, "sale_fees": fee,
                          "sale_discounts": discount}
        else:
            fact.copies["copies_gone"] = move.quantity
            fact.money = {"money_in": move.proceeds, "of_which_refunds": move.proceeds, "lost_cost": move.cost,
                          "lost_result": move.result}
        if move.proceeds is None:
            fact.unknown["money_in"] = move.quantity
        if move.cost is None:
            fact.unknown["copies_sold" if move.type == "sell" else "copies_gone"] = move.quantity

    # Opened products pass their cost on.
    for opened in book.openings.values():
        tx, box, progress = transactions[opened.id], book.lots[opened.lot], opened.progress
        item = tx.lines[0].item
        fact = about(box.item, box, tx.date)
        fact.copies["copies_opened"] = 1
        fact.money = {"opened_cost": opened.cost, "cost": None if opened.cost is None else -opened.cost}
        if opened.cost is None:
            fact.unknown["copies_opened"] = 1
        left = 0 if tx.open.finished else progress.units_unopened
        packs_cost: Optional[int] = None
        if opened.cost is not None:
            # ``unopened_cost``: closed packs and, while it runs, cards missing from the packs already started.
            rest = opened.unopened_cost or 0
            packs_cost = 0 if left == 0 else rest
            if left and progress.unit_size and progress.cards_not_recorded:
                packs_cost = split(rest, [left * progress.unit_size, progress.cards_not_recorded])[0]
            lost = rest - packs_cost + (opened.unrecorded_cost or 0)
            facts.append(Fact("opened", tx.date, item, tx.id, provisional=opened.provisional, money={
                "from_openings_cost": lost + opened.not_shared, "cost": lost + opened.not_shared,
                "not_recorded_cost": lost or (None if None in (opened.unopened_cost, opened.unrecorded_cost) else 0), "unassigned_cost": opened.not_shared}))
        elif progress.cards_not_recorded != 0 or (tx.open.finished and progress.units_unopened != 0):  # something is missing, and nobody knows what it cost
            facts.append(Fact("opened", tx.date, item, tx.id, provisional=opened.provisional, money={"not_recorded_cost": None}))
        if left == 0:
            continue
        if packs_cost is not None:  # the packs still closed are a sealed thing that is held
            facts.append(Fact("sealed", tx.date, item, tx.id, provisional=True,
                              money={"from_openings_cost": packs_cost, "cost": packs_cost}))
        worth = pack_value(tx, left) if left else None
        value = worth.value if worth else Valuation(as_of=tx.date)
        money, unknown = _held(left or 1, None if opened.not_shared else packs_cost, value.amount, value.low, value.high)
        facts.append(Fact("sealed", None, item, tx.id, money, {"packs_left": left or 0}, unknown, provisional=True,
                          estimated=bool(worth and worth.by_share)))

    # What is held today.
    known: Dict[Key, int] = defaultdict(int)
    items: Dict[Key, ItemRef] = {}
    for lot in book.lots.values():
        if lot.expected:
            fact = about(lot.item, lot, None)
            fact.copies["copies_on_the_way"] = lot.expected
            fact.money["on_the_way_cost"] = lot.expected_cost
        if lot.on_hand > 0:
            items.setdefault(identity(lot.item), lot.item)
            known[identity(lot.item)] += lot.on_hand
            spans = held.here.get(lot.id, [(0, lot.on_hand)]) if held else [(0, lot.on_hand)]
            copies, cost = sum(stop - start for start, stop in spans), lot.on_hand_cost
            if copies:
                fact = about(lot.item, lot, None)
                fact.copies["copies_held"] = copies
                fact.money, fact.unknown = _held_at(copies, None if cost is None else sum(
                    lot.cost_of(lot.retained - lot.remaining + start, lot.retained - lot.remaining + stop)
                    if lot.copies else portion(cost, lot.on_hand, start, stop) for start, stop in spans), quote(lot.item))
    if holdings is not None:
        owned: Dict[Key, int] = defaultdict(int)
        for item, quantity in holdings:
            items.setdefault(identity(item), item)
            owned[identity(item)] += quantity
        for key, item in items.items():
            difference = owned.get(key, 0) - known.get(key, 0) if held is None else held.unknown.get(key, 0)
            if difference > 0:
                fact = about(item, None, None)
                fact.copies["copies_held"] = difference
                fact.money, fact.unknown = _held_at(difference, None, quote(item))
            elif difference < 0 and item.kind == "card":
                about(item, None, None).copies["copies_not_in_collection"] = -difference
    return facts


def cards_held(facts: Iterable[Fact]) -> List[Fact]:
    """Only the cards that are there today: all that can be said about one collection. Money and sealed products lie in none."""
    return [fact for fact in facts if fact.date is None and fact.place in ("single", "opened") and fact.copies.get("copies_held")]


class _Sum:
    def __init__(self, key: str, label: str, item: Optional[ItemRef] = None) -> None:
        self.line = ResultLine(key, label, item)
        self.total: Dict[str, int] = defaultdict(int)
        self.known: set = set()
        self.missing: set = set()

    def add(self, fact: Fact) -> None:
        for name, amount in fact.money.items():
            if amount is None:
                self.missing.add(name)
            else:
                self.known.add(name)
                self.total[name] += amount
        for mine, theirs in ((self.line.copies, fact.copies), (self.line.unknown, fact.unknown)):
            for name, count in theirs.items():
                mine[name] = mine.get(name, 0) + count
        self.line.provisional |= fact.provisional
        self.line.estimated |= fact.estimated

    def _unknown(self, name: str) -> bool:
        return name in self.missing and name not in self.known

    def done(self, with_result: bool) -> ResultLine:
        self.line.money = {name: None if self._unknown(name) else self.total[name] for name in MONEY}
        parts = ("realized", "lost_result", "unrealized", "expenses", "not_recorded_cost")
        if with_result and (self.known.intersection(parts) or not self.missing.intersection(parts)):
            self.line.result = (self.total["realized"] + self.total["lost_result"] + self.total["unrealized"]
                                - self.total["expenses"] - self.total["not_recorded_cost"])
        return self.line


AREAS = {"single": "Single cards", "opened": "Cards from opened products", "sealed": "Sealed products and closed packs",
         "accessory": "Accessories", "expense": "Other expenses", "order": "Shipping and fees waiting for a price"}


def group(facts: Iterable[Fact], by: GroupBy, *, transactions: Mapping[str, Transaction], since: Optional[str] = None,
          until: Optional[str] = None, set_of: Callable[[ItemRef], Tuple[str, str]] = lambda item: ("none", "No set"),
          query: str = "", name_of: Callable[[ItemRef], str] = lambda item: item.label or item.key) -> Tuple[ResultLine, List[ResultLine]]:
    """Totals and lines. With ``query`` only the lines whose name contains it, and the totals of those."""
    opened = {tx.id: tx.lines[0].item for tx in transactions.values() if tx.type == "open"}
    whole = since is None and until is None

    def key(fact: Fact) -> Tuple[str, str, Optional[ItemRef]]:
        if by == "month":
            return (fact.date[:7], fact.date[:7], None) if fact.date else ("today", "Held today", None)
        item = fact.item
        if by == "area" or item is None:
            return fact.place, AREAS[fact.place], None
        if by == "set":
            return (*set_of(item), None)
        if by == "opening" or (by == "product" and item.kind != "sealed"):
            if fact.opening is None:
                return fact.place, AREAS[fact.place], None
            item = opened[fact.opening]
            if by == "opening":
                return fact.opening, name_of(item), item
        return f"{item.kind}:{item.key}", name_of(item), item

    sums: Dict[str, _Sum] = {}
    total, needle = _Sum("total", "Total"), query.strip().lower()
    for fact in facts:
        if fact.date is not None and ((since and fact.date < since) or (until and fact.date > until)):
            continue
        if by != "total":
            name, label, item = key(fact)
            if needle and needle not in label.lower():
                continue
            sums.setdefault(name, _Sum(name, label, item)).add(fact)
        total.add(fact)
    return total.done(whole), [one.done(whole and by != "month") for one in sums.values()]


def timeline(facts: Iterable[Fact], *, since: Optional[str] = None, until: Optional[str] = None) -> List[Month]:
    """Every month from the first to the last entry of the period, also those without any."""
    by_month: Dict[str, _Sum] = {}
    so_far, known, missing = 0, False, False
    for fact in facts:
        if fact.date is None or (until and fact.date > until):
            continue
        if since and fact.date < since:
            before = [fact.money[name] for name in ("money_out", "money_in") if name in fact.money]
            known, missing = known or any(one is not None for one in before), missing or None in before
            so_far += (fact.money.get("money_out") or 0) - (fact.money.get("money_in") or 0)
        else:
            by_month.setdefault(fact.date[:7], _Sum("", "")).add(fact)
    out: List[Month] = []
    if not by_month:
        return out
    month, last = date_type.fromisoformat(f"{min(by_month)}-01"), max(by_month)
    while month.isoformat()[:7] <= last:
        name = month.isoformat()[:7]
        money = by_month.get(name, _Sum("", "")).done(False).money
        so_far += (money["money_out"] or 0) - (money["money_in"] or 0)
        if name in by_month:
            known, missing = (one or bool({"money_out", "money_in"} & names) for one, names in (
                (known, by_month[name].known), (missing, by_month[name].missing)))
        out.append(Month(name, money["money_in"], money["money_out"], money["realized"], so_far if known or not missing else None))
        if month.year == 9999 and month.month == 12:
            break
        month = month.replace(year=month.year + month.month // 12, month=month.month % 12 + 1)
    return out
