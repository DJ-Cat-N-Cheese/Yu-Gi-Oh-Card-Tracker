"""Profit and loss for this app: the ledger's facts joined with collections, products and prices.

The arithmetic is in ``ledger/results.py``. This module answers what the ledger cannot know:
what is in the collections, which set an item belongs to, what a closed pack is worth today.
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date as date_type, datetime
from functools import cached_property
from itertools import combinations
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from src.core.persistence import PersistenceManager, persistence
from src.services import operations
from src.services.ledger.book import Book, Lot, median_low
from src.services.ledger.model import ESTIMATE, ItemRef, Pull, Transaction, Valuation
from src.services.ledger.money import BASE_CURRENCY, format_amount, parse_amount, split
from src.services.ledger.results import (
    Chosen, Extras, Fact, GroupBy, Holding, Key, Month, PackValue, Held, ResultLine, cards_held, collect, extra_shares, group, held_in, identity, part_of, timeline,
)
from src.services.ledger.service import (
    Amount, ConflictError, Draft, LedgerService, LineInput, NotFoundError, Outcome, TransactionInput, fingerprint, ledger_service,
)
from src.services.purchase_orders import KIND as ORDER, OrderRecord
from src.services.sealed import prices
from src.services.sealed.items import held_as, shown_label
from src.services.sealed.openings import OpeningService
from src.services.sealed.products import SealedProduct, closed_quote
from src.services.sealed.yugioh import GAME, set_prefix

from src.services.stack_history import departures, moment_of

logger = logging.getLogger(__name__)
LINES_PER_ENTRY = 5000
PAIRS_TOLD = 3  # pairs of collections with the same stacks that a note names
Stack = Tuple[Any, ...]  # printing, condition, language, edition, storage, position


@dataclass
class Overlap:
    """The same stacks in two collection files: one may be a copy of the other, and then its cards count twice."""

    collections: Tuple[str, str]
    stacks: int
    copies: int  # that may be counted twice
    smaller: int  # stacks in the smaller of the two files


@dataclass
class _File:
    mark: Tuple[int, int, int]
    holdings: List[Holding]
    stacks: Dict[Stack, int]


@dataclass
class Owned:
    """What the chosen collection files hold."""

    holdings: List[Holding]
    collections: List[str]
    overlaps: List[Overlap]
    counts: Optional[Dict[Key, Dict[str, Tuple[int, int]]]]  # of all files; None: every file counts
    everywhere: Dict[Key, Tuple[ItemRef, int]]  # copies of each card in all files


@dataclass
class State:
    """Everything one answer rests on, read at one moment."""

    transactions: Dict[str, Transaction]
    pulls: Dict[str, Pull]
    products: Dict[str, SealedProduct]
    book: Book
    holdings: List[Holding]
    day: str
    notes: List[str] = field(default_factory=list)
    collections: List[str] = field(default_factory=list)
    overlaps: List[Overlap] = field(default_factory=list)
    chosen: Optional[Chosen] = None  # None: every file counts
    counts: Dict[Key, Tuple[ItemRef, int]] = field(default_factory=dict)  # copies of each card in all files, as the files name it
    rules: set = field(default_factory=set)
    _quotes: Dict[Key, Valuation] = field(default_factory=dict)
    _packs: List[Valuation] = field(default_factory=list)
    _first: Dict[Key, ItemRef] = field(default_factory=dict)

    @cached_property
    def held(self) -> Optional[Held]:
        return held_in(self.book, self.chosen) if self.chosen else None

    def notes_about(self, mine: Callable[[Key], bool] = lambda key: True) -> List[str]:
        orders = {lot.transaction_id for lot in self.book.lots.values() if lot.transaction_id in self.book.unchanged and mine(identity(lot.item))}
        return [*self.notes, *(self.book.unchanged[order] for order in sorted(orders)), *(self.held.notes(mine) if self.held else []), *self._other_artwork(mine)]

    def _other_artwork(self, mine: Callable[[Key], bool]) -> List[str]:
        """Copies held and copies bought that differ in the artwork alone: one of the two may be named wrongly, and then they
        count twice. Nobody but the owner can say."""
        bought: Dict[Key, int] = defaultdict(int)
        for lot in self.book.lots.values():
            if lot.item.kind == "card" and "/" in lot.item.key and lot.on_hand > 0:
                bought[identity(lot.item)] += lot.on_hand
        more, less, one_of = defaultdict(int), defaultdict(int), {}  # type: Dict[str, int], Dict[str, int], Dict[str, Key]
        for key in {*bought, *self.counts}:
            alike, line, _ = key[2].rpartition("|")
            if line and mine(key):
                difference = (self.counts[key][1] if key in self.counts else 0) - bought.get(key, 0)
                (more if difference > 0 else less)[alike] += abs(difference)
                one_of[alike] = key
        found = {alike: min(count, less[alike]) for alike, count in more.items() if less.get(alike)}
        count = sum(found.values())
        return [f"{count} {'card is' if count == 1 else 'cards are'} in your collection with another artwork than in the purchase, or without one, "
                "so nobody can say whether they are the same, and they may be counted twice here. Choose the artwork on the card or in the purchase."] if count else []

    def quote(self, item: ItemRef) -> Valuation:
        found = self._quotes.get(identity(item))
        if found is None:
            found = self._quotes[identity(item)] = closed_quote(self.products, item, self.day)
            if found.rule:
                self.rules.add(found.rule)
        return found

    def pack_value(self, tx: Transaction, left: int) -> PackValue:
        """What the packs still closed would bring: loose packs if they have a price, else a share of the closed product."""
        found = OpeningService.pack_value(self.products, tx, left, self.day, lambda item: prices.price_adapter.quote(item, self.day))
        self._packs.append(found.value)
        return found

    def price_days(self, cards_only: bool) -> List[str]:
        """The days of the prices behind the value of what is held, once :meth:`facts` has asked for them."""
        asked = [value for (kind, *_), value in self._quotes.items() if kind == "card" or not cards_only] + ([] if cards_only else self._packs)
        return sorted(value.price_date for value in asked if value.amount is not None and value.price_date)

    def set_of(self, item: ItemRef) -> Tuple[str, str]:
        if item.kind == "card":
            codes = [set_prefix(str(item.info["set_code"]))] if item.info.get("set_code") else []
        else:
            product = self.products.get(item.key)
            codes = product.set_codes if product else []
        if len(codes) > 1:
            return "several", "Products with several sets"
        return (codes[0], codes[0]) if codes else ("none", "No set")

    def facts(self) -> List[Fact]:
        found = collect(self.transactions, self.book, quote=self.quote, pack_value=self.pack_value, holdings=self.holdings, held=self.held)
        for fact in found:
            fact.item = fact.item and self.shown(fact.item)
        return found

    def shown(self, item: ItemRef) -> ItemRef:
        """One item for all that are the same printing: the one in a collection, else the first in the ledger."""
        key = identity(item)
        return self.counts[key][0] if key in self.counts else self._first.setdefault(key, item)


@dataclass
class Results:
    day: str
    price_rule: str
    totals: ResultLine
    lines: List[ResultLine]
    months: List[Month]
    notes: List[str]
    collections: List[str]
    overlaps: List[Overlap]
    prices_from: Optional[str] = None  # the oldest price in the value of what is held
    prices_to: Optional[str] = None  # the newest


@dataclass
class Acquired:
    """Copies of one item from one purchase, opening or opening amount."""

    lot: Lot
    transaction: Transaction
    extras: Optional[Extras]  # None: not from a purchase
    sold: int
    pull: Optional[Pull]


@dataclass
class Left:
    """Copies of one item that were sold, lost or otherwise left."""

    transaction: Transaction
    line_id: str
    lot: Optional[Lot]
    item: ItemRef
    quantity: int
    money_in: Optional[int]
    extras: Extras
    cost: Optional[int]
    result: Optional[int]
    reason: Optional[str]
    provisional: bool


@dataclass
class ItemResults:
    day: str
    price_rule: str
    totals: ResultLine
    lines: List[ResultLine]
    acquired: List[Acquired]
    left: List[Left]
    notes: List[str]
    collections: List[str]
    overlaps: List[Overlap]


@dataclass
class ShareRow:
    item: ItemRef
    quantity: int
    each: Optional[int]  # today's value of one copy
    amount: int = 0
    lot: Optional[Lot] = None  # None: the ledger does not know these copies yet


@dataclass
class LeftOut:
    item: ItemRef
    quantity: int
    reason: str
    transaction_id: str


@dataclass
class OpeningAmount:
    rows: List[ShareRow]
    left_out: List[LeftOut]
    assumed: Optional[int]  # value taken for a copy without a price
    token: str
    collections: List[str] = field(default_factory=list)
    overlaps: List[Overlap] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


class CopiesIn(NamedTuple):
    lots: Dict[str, int]
    assumed: Dict[str, int]  # by printing: copies for which another purchase would fit just as well


class ResultsService:
    def __init__(self, ledger: LedgerService, store: PersistenceManager) -> None:
        self.ledger, self.store = ledger, store
        self._collections: Dict[str, _File] = {}
        self._departures = departures

    # ------------------------------------------------------------------ what is there
    def _owned(self, chosen: Optional[Sequence[str]], notes: List[str]) -> Owned:
        """Copies per printing in the chosen collections (``None``: all)."""
        there = sorted(self.store.list_collections())
        names = there if chosen is None else sorted(set(chosen))
        for name in names:
            if name not in there:
                raise NotFoundError(f"collection {name} not found")
        files: Dict[str, _File] = {}
        for name in there:  # the others too: a card that is only there is not held here
            try:
                stat = os.stat(os.path.join(self.store.data_dir, name))
                mark = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
                known = self._collections.get(name)
                files[name] = known if known is not None and known.mark == mark else self._read(name, mark)
            except Exception as exc:  # one broken file must not hide the rest
                logger.warning("Results: %s cannot be read: %s", name, exc)
                if name in names:
                    notes.append(f"The collection {name} could not be read, its cards are missing here.")
        self._collections = everything = files
        files = {name: one for name, one in everything.items() if name in names}
        held: Dict[Key, Tuple[ItemRef, int]] = {}  # first: it says what the ids in the files mean
        for one in [*files.values(), *(one for name, one in everything.items() if name not in files)]:
            for item, quantity in one.holdings:
                first, before = held.get(identity(item), (item, 0))
                held[identity(item)] = first, before + quantity
        overlaps = _overlaps(files)
        # A note for every pair would be thousands with many collections that hold the same cards; the page stood still.
        told = sorted(overlaps, key=lambda one: -one.copies)[:PAIRS_TOLD]
        for one in told:
            first, second = one.collections
            notes.append(f"{first} and {second} have {one.stacks} of the same stacks ({one.copies} {'copy' if one.copies == 1 else 'copies'}). If one is a copy of the other, "
                         "these cards and their value are counted twice here; choose only one of them.")
        if more := len(overlaps) - len(told):
            notes.append(f"{more} more pair{'' if more == 1 else 's'} of collections {'has' if more == 1 else 'have'} some of the same stacks too.")
        return Owned([h for f in files.values() for h in f.holdings], list(files), overlaps,
                     None if names == there else _counts(everything, set(files)), held)

    def _read(self, name: str, mark: Tuple[int, int, int]) -> _File:
        found = _File(mark, [], {})
        for card in self.store.load_collection(name).cards:
            for variant in card.variants:
                if variant.total_quantity > 0:
                    found.holdings.append(Holding(held_as(card, variant), variant.total_quantity))
                for entry in variant.entries:
                    if entry.quantity > 0:
                        stack = (card.card_id, variant.variant_id, entry.condition, entry.language, entry.first_edition,
                                 entry.storage_location or None, entry.storage_position or None)
                        found.stacks[stack] = found.stacks.get(stack, 0) + entry.quantity
        return found

    def copies_in(self, filename: str) -> CopiesIn:
        """How many copies of each purchase or opened card lie in this collection file; the rule of the results."""
        state = self.state(collections=[filename])
        if state.held is None:  # the only file
            return CopiesIn({lot.id: lot.on_hand for lot in state.book.lots.values()}, {})
        return CopiesIn({lot: sum(stop - start for start, stop in spans) for lot, spans in state.held.here.items()},
                        {key[2]: copies for key, copies in state.held.assumed.items() if key[0] == "card"})

    def owned_copies(self) -> List[Tuple[ItemRef, int]]:
        """Every copy in every collection. Raises :class:`ConflictError` if a file cannot be read: half of them would mislead."""
        for _ in range(3):  # once more if one was made, renamed or deleted meanwhile; what was read is kept
            there = set(self.store.list_collections())
            owned = self._owned(None, [])
            if there == set(self.store.list_collections()):
                break
        # Without one that was made while the others were read: nothing is wrong with it.
        unread = sorted((there & set(self.store.list_collections())) - set(owned.collections))
        if unread:
            raise ConflictError(f"{', '.join(unread)} cannot be read, so nobody can say which cards you still have. Repair the file or put "
                                "a backup of it back, then look again; nothing was changed")
        return [(held.item, held.quantity) for held in owned.holdings]

    def _places(self) -> Dict[str, List[Tuple[str, int]]]:
        """Into which collection file the copies of a lot were put: by a scan, an import or an order that names it.
        Without those that may have left it since: copies of the same printing were taken out of the file by hand."""
        places: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
        transactions, combined = self.ledger.records("tx", Transaction), operations.operations
        rows = combined.list(limit=1_000_000) if combined.ledger is self.ledger else []
        files, moved = set(self.store.list_collections()), self._departures
        moved.read()
        left: Dict[Tuple[str, Key], datetime] = {}
        for (file, printing), moment in moved.by_hand(rows).items():
            key = file, identity(ItemRef(kind="card", game=GAME, key="/".join(map(str, printing))))
            left[key] = max(moment, left.get(key, moment))
        elsewhere: Dict[str, Optional[str]] = {}

        def put(lot: str, item: ItemRef, file: str, at: str, copies: int) -> None:
            gone = left.get((file, identity(item)))
            if gone is None or gone < moment_of(at):
                places[lot].append((file, copies))

        def today(row: Dict[str, Any]) -> Optional[Tuple[str, str]]:
            """The name of the file now, which may have been renamed, and when the copies came."""
            name = moved.file_now(row["collection"], moment_of(row["at"]))
            if name not in files:
                if name not in elsewhere:
                    try:
                        elsewhere[name] = combined.where_now(row)
                    except ConflictError:
                        elsewhere[name] = None
                name = elsewhere[name]
            return (name, row["at"]) if name else None

        scans: Dict[str, Optional[Tuple[str, str]]] = {}
        imports: Dict[str, Optional[Tuple[str, str]]] = {}
        for row in reversed(rows):
            if row["undone"] or row["undoes"] or row["state"] != "done" or not row["collection"]:
                continue
            result = row["result"]
            if result.get("copies"):  # ticked off together
                scans.update(dict.fromkeys(result["copies"], today(row)))
            elif result.get("source_ref"):
                scans[result["source_ref"]] = today(row) if result.get("copy") and not result["copy"].get("gone") else None
            elif result.get("transaction_id"):
                imports[result["transaction_id"]] = today(row)
        scanned = [(pull.id, pull.item, pull.source_ref) for pull in self.ledger.records("pull", Pull).values() if pull.source_ref]
        arrived = [(f"{tx.id}:{line.id}", line.item, ref) for tx in transactions.values() for line in tx.lines for ref in line.arrived]
        for lot, item, ref in [*scanned, *arrived]:
            if scans.get(ref):
                put(lot, item, *scans[ref], 1)
        for record in self.ledger.records(ORDER, OrderRecord).values():
            for line in transactions[record.transaction_id].lines if record.entered and record.transaction_id in transactions else ():
                item = record.entered["items"][record.lines[line.id].index] if line.id in record.lines else {}
                if item.get("collection"):
                    put(f"{record.transaction_id}:{line.id}", line.item, moved.file_now(item["collection"], moment_of(record.created_at)),
                        record.created_at, item["quantity"])
        for name, came in imports.items():
            for line in transactions[name].lines if came and name in transactions else ():
                put(f"{name}:{line.id}", line.item, *came, line.quantity)
        return places

    def _old_orders(self, notes: List[str]) -> None:
        from src.services.purchases_service import purchases_service

        if purchases_service.ledger is not self.ledger:
            return
        try:
            waiting = purchases_service.waiting()
        except (OSError, ValueError) as exc:
            logger.warning("Results: the old orders cannot be read: %s", exc)
            notes.append("The list of older orders could not be read, so nobody knows whether some are missing here.")
            return
        if waiting:
            notes.append(f"{waiting} older {'order is' if waiting == 1 else 'orders are'} not in these figures yet; move them into the ledger first.")

    def state(self, day: Optional[str] = None, collections: Optional[Sequence[str]] = None) -> State:
        """``collections``: the files whose cards count as held. The money of the ledger belongs to no file and is always all there."""
        notes: List[str] = []
        owned = self._owned(collections, notes)
        self._old_orders(notes)
        places = {} if owned.counts is None else self._places()
        with self.ledger.journal.lock:  # one consistent state
            book = self.ledger.book()
            return State(self.ledger.records("tx", Transaction), self.ledger.records("pull", Pull),
                         self.ledger.records("product", SealedProduct), book, owned.holdings,
                         day or date_type.today().isoformat(), notes, owned.collections, owned.overlaps,
                         None if owned.counts is None else Chosen(frozenset(owned.collections), owned.counts, places), owned.everywhere)

    # ------------------------------------------------------------------ answers
    def results(self, by: GroupBy = "total", *, since: Optional[str] = None, until: Optional[str] = None, query: str = "",
                collections: Optional[Sequence[str]] = None, held_only: bool = False) -> Results:
        state = self.state(collections=collections)
        facts = cards_held(state.facts()) if held_only else state.facts()
        totals, lines = group(facts, by, transactions=state.transactions, since=since, until=until, set_of=state.set_of, query=query, name_of=shown_label)
        days = state.price_days(held_only)
        return Results(state.day, _rule(state), totals, lines, timeline(facts, since=since, until=until), state.notes_about(),
                       state.collections, state.overlaps, days[0] if days else None, days[-1] if days else None)

    def item(self, kind: str, key: str, collections: Optional[Sequence[str]] = None) -> ItemResults:
        """One printing, one sealed product, or (``key`` without a printing) all printings of a card."""
        state = self.state(collections=collections)

        everything = state.facts()  # first: it says which printing an id means that the catalog does not have
        wanted = identity(ItemRef(kind=kind, game=GAME, key=key))

        def is_mine(one: Key) -> bool:
            return one == wanted or (kind == one[0] == "card" and "/" not in key and one[2].startswith(f"{key}/"))

        def mine(item: Optional[ItemRef]) -> bool:
            return item is not None and is_mine(identity(item))

        facts = [f for f in everything if mine(f.item)]
        totals, lines = group(facts, "item", transactions=state.transactions, name_of=shown_label)
        sold: Dict[str, int] = {}
        left, before = [], {}
        for move in state.book.movements:
            if not mine(move.item):
                continue
            tx = state.transactions[move.transaction_id]
            if move.type == "sell" and move.lot:
                sold[move.lot] = sold.get(move.lot, 0) + move.quantity
            left.append(Left(tx, move.line_id, state.book.lots.get(move.lot or ""), move.item, move.quantity, move.proceeds,
                             self._extras(tx, move.line_id, move.quantity, before), move.cost,
                             move.result, move.reason, move.provisional))
        acquired = [Acquired(lot, state.transactions[lot.transaction_id], self._extras_of_lot(state, lot),
                             sold.get(lot.id, 0), state.pulls.get(lot.id) if lot.origin == "open" else None)
                    for lot in state.book.lots.values() if mine(lot.item)]
        acquired.sort(key=lambda a: (a.lot.date, a.lot.seq, a.lot.order), reverse=True)
        left.sort(key=lambda one: (one.transaction.date, one.transaction.seq), reverse=True)
        return ItemResults(state.day, _rule(state), totals, sorted(lines, key=lambda l: l.label.lower()), acquired, left,
                           state.notes_about(is_mine),
                           state.collections, state.overlaps)

    @staticmethod
    def _extras_of_lot(state: State, lot: Lot) -> Optional[Extras]:
        return extra_shares(state.transactions[lot.transaction_id], state.book)[lot.id.partition(":")[2]] if lot.origin == "buy" else None

    @staticmethod
    def _extras(tx: Transaction, line_id: str, quantity: int, before: Dict[Any, int]) -> Extras:
        if tx.type != "sell":
            return Extras(0, 0)
        start = before.get((tx.id, line_id), 0)
        before[(tx.id, line_id)] = start + quantity
        line = next(one for one in tx.lines if one.id == line_id)
        return Extras(*(part_of(one, line.quantity, start, start + quantity) for one in extra_shares(tx)[line_id]))

    # ------------------------------------------------------------------ one amount for everything without a cost
    def opening_amount(self, amount: Amount, date: str, collections: Optional[Sequence[str]] = None) -> OpeningAmount:
        """How ``amount`` would be shared by today's value over all copies held without a cost."""
        return self._share(self.state(collections=collections), amount, date)

    def record_opening_amount(self, amount: Amount, date: str, *, token: Optional[str] = None,
                              request_id: Optional[str] = None, collections: Optional[Sequence[str]] = None) -> Outcome:
        state = self.state(collections=collections)

        def change(draft: Draft) -> Dict[str, Any]:
            now = State(draft.transactions(), draft.pulls(), state.products, draft.book(), state.holdings, state.day, chosen=state.chosen)
            plan = self._share(now, amount, date)
            if token is not None and token != plan.token:
                raise ConflictError("your cards or their prices changed since the preview; look at it again")
            if not plan.rows:
                raise ConflictError("there are no copies without a cost that this amount could be shared over")
            changed: Dict[str, Transaction] = {}
            new: List[LineInput] = []
            for row in plan.rows:
                if row.lot is None:
                    new.append(LineInput(item=row.item, quantity=row.quantity, amount=format_amount(row.amount),
                                         reason="opening_balance", link={ESTIMATE: "opening_amount"}))
                    continue
                tx = changed.get(row.lot.transaction_id) or draft.get("tx", row.lot.transaction_id, Transaction)
                line = next(one for one in tx.lines if f"{tx.id}:{one.id}" == row.lot.id)
                line.amount, line.link = row.amount, {**line.link, ESTIMATE: "opening_amount"}
                tx.currency, tx.fx_rate, tx.fx_source, tx.fx_day = BASE_CURRENCY, None, None, None  # no other line has an amount, see _share()
                changed[tx.id] = tx
            for tx in changed.values():
                draft.put_transaction(tx)
            ids = list(changed)
            for start in range(0, len(new), LINES_PER_ENTRY):
                entry = draft.put_transaction(self.ledger.prepare(draft, TransactionInput(
                    type="adjust", date=date, lines=new[start:start + LINES_PER_ENTRY], note="Opening amount, shared by value")))
                ids.append(entry.id)
            shared = {lot.id: lot.cost for lot in draft.book().lots.values()}
            before = {row.lot.id for row in plan.rows if row.lot}
            total = sum(cost or 0 for i, cost in shared.items() if i in before or (i.partition(":")[0] in ids and i.partition(":")[0] not in changed))
            if total != parse_amount(amount):
                raise RuntimeError(f"opening amount: {total} would be saved instead of {parse_amount(amount)}")
            return {"id": ids[-1], "transaction_ids": ids, "copies": sum(row.quantity for row in plan.rows),
                    "copies_left_out": sum(row.quantity for row in plan.left_out)}

        return self.ledger.run("opening amount", change, request_id=request_id, payload=[str(amount), date, token, collections and sorted(set(collections))],
                               summary=lambda r: f"Opening amount of {amount} {BASE_CURRENCY} for {r['copies']} copies", action="create")

    @staticmethod
    def _share(state: State, amount: Amount, date: str) -> OpeningAmount:
        cents = parse_amount(amount)
        if date_type.fromisoformat(date).isoformat() > state.day:
            raise ValueError("the date must not be in the future")
        rows: List[ShareRow] = []
        left_out: List[LeftOut] = []
        known: Dict[Key, int] = {}
        here = state.held.here if state.held else {}
        for lot in state.book.lots.values():
            if lot.on_hand <= 0:
                continue
            known[identity(lot.item)] = known.get(identity(lot.item), 0) + lot.on_hand
            if lot.cost is not None:
                continue
            tx = state.transactions[lot.transaction_id]
            copies = sum(stop - start for start, stop in here.get(lot.id, [(0, lot.on_hand)]))
            reason = "This belongs to no collection. Choose all collections for it." if state.held and lot.id not in state.held.in_a_file \
                else "These copies are not in a chosen collection." if not copies \
                else f"Only {copies} of these {lot.on_hand} copies are in the chosen collections. Choose the others too, or enter the cost in the entry." \
                if copies < lot.on_hand else "Enter the price in the purchase instead." if lot.origin == "buy" \
                else "Enter what the opened product cost instead." if lot.origin == "open" \
                else "Some of these copies were sold, opened or lost already; enter their cost in the entry." if lot.used \
                else "Enter the exchange rate in the entry." if lot.unknown_reason != "no price recorded" \
                else f"The other prices of this entry are in {tx.currency}; enter the price there." \
                if tx.currency != BASE_CURRENCY and any(line.amount is not None for line in tx.lines) else None
            if reason:
                left_out.append(LeftOut(lot.item, lot.on_hand, reason, tx.id))
            else:
                rows.append(ShareRow(lot.item, lot.quantity, state.quote(lot.item).amount, lot=lot))
        owned: Dict[Key, Tuple[ItemRef, int]] = {}
        for item, quantity in state.holdings:
            owned[identity(item)] = (item, owned.get(identity(item), (item, 0))[1] + quantity)
        for key, (item, quantity) in owned.items():
            missing = quantity - known.get(key, 0) if state.held is None else state.held.unknown.get(key, 0)
            if missing > 0:
                rows.append(ShareRow(item, missing, state.quote(item).amount))
        priced = [row.each for row in rows if row.each is not None]
        assumed = median_low(priced) if any(priced) else None
        weights = [row.quantity * (assumed if row.each is None else row.each) if assumed is not None else row.quantity for row in rows]
        for row, part in zip(rows, split(cents, weights) if rows else []):
            row.amount = part
        token = fingerprint([cents, date, [(r.item.key, r.quantity, r.amount, r.lot.id if r.lot else None) for r in rows]])
        return OpeningAmount(rows, left_out, assumed if len(priced) < len(rows) else None, token, state.collections, state.overlaps, state.notes_about())


def _alike(file: _File) -> Dict[Stack, int]:
    """The stacks of a file by printing, whatever ids the file has for it."""
    found: Dict[Stack, int] = defaultdict(int)
    for (card_id, variant_id, *rest), copies in file.stacks.items():
        found[(identity(ItemRef(kind="card", game=GAME, key=f"{card_id}/{variant_id}")), *rest)] += copies
    return found


def _counts(files: Dict[str, _File], names: Set[str]) -> Dict[Key, Dict[str, Tuple[int, int]]]:
    """Copies per printing and file; see :class:`Chosen`."""
    counts: Dict[Key, Dict[str, List[int]]] = {}
    seen: Dict[Stack, int] = {}
    for name in sorted(files, key=lambda n: (n not in names, n)):  # what two files have in common belongs to the chosen one
        for stack, quantity in _alike(files[name]).items():
            new = quantity if name in names else max(0, quantity - seen.get(stack, 0))
            seen[stack] = max(quantity, seen.get(stack, 0))
            both = counts.setdefault(stack[0], {}).setdefault(name, [0, 0])
            both[0] += quantity
            both[1] += new
    return {key: {name: (both[0], both[1]) for name, both in by_file.items()} for key, by_file in counts.items()}


def _overlaps(files: Dict[str, _File]) -> List[Overlap]:
    where: Dict[Stack, List[str]] = {}
    stacks = {name: _alike(one) for name, one in files.items()} if len(files) > 1 else {}
    for name, one in stacks.items():
        for stack in one:
            where.setdefault(stack, []).append(name)
    found: Dict[Tuple[str, str], Overlap] = {}
    for stack, names in where.items():
        for pair in combinations(names, 2):
            same = found.setdefault(pair, Overlap(pair, 0, 0, min(len(stacks[name]) for name in pair)))
            same.stacks += 1
            same.copies += min(stacks[name][stack] for name in pair)
    return [found[pair] for pair in sorted(found)]


def _rule(state: State) -> str:
    return ", ".join(sorted(state.rules))


def find_item(ref: str) -> Tuple[str, str]:
    """``card:<card_id>/<variant_id>``, ``card:<card_id>`` (all printings) or ``sealed:<product_id>``."""
    kind, colon, key = ref.partition(":")
    if not colon or not key or kind not in ("card", "sealed"):
        raise NotFoundError(f"{ref[:80]!r} is not an item; send card:<card_id>/<variant_id>, card:<card_id> or sealed:<product_id>")
    return kind, key


results_service = ResultsService(ledger_service, persistence)
