"""Everything that cost or brought in money, as one list: purchases, sales, expenses, losses and opening amounts.

The entries are the transactions of the ledger, plus the orders it cannot count: without a date or items, with an
undone import, or still in the old file. Openings are no entries: opening a product moves no money.

An entry goes by the id of its order or of its transaction. Amounts are minor units of the entry's currency;
``None`` means unknown. Nothing here adds up two currencies.
"""

from __future__ import annotations

import os
import re
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType, SimpleNamespace
from typing import Any, Container, Dict, Iterable, List, Literal, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from src.core.models import Collection, StorageDefinition
from src.services import operations
from src.services.changed_orders import OrderChanges
from src.services.collection_editor import CollectionEditor
from src.services.ledger.book import Book, Lot, Movement
from src.services.ledger.model import NEVER_ARRIVED, ItemRef, Line, Transaction
from src.services.ledger.money import BASE_CURRENCY, convert, parse_amount, parse_rate, portion
from src.services.ledger.results import extra_shares
from src.services.ledger.service import ORDER_CHANGES, ORDER_TIMES, Amount, Complete, ConflictError, Draft, LedgerService, NotFoundError, Outcome, TransactionInput, _describe, check_revision, with_revision
from src.services.order_copies import with_price
from src.services.order_times import Moments, OrderTimes, corrected, moments_of
from src.services.sellers import Sellers, same_site
from src.services.purchase_models import PurchaseItem, PurchaseOrder
from src.services.purchase_orders import KIND, PLATFORMS, OrderRecord, Orders, card_ref, stated, to_float, to_minor, tx_total, write
from src.services.purchases_service import PurchasesService
from src.services.sales import _stacks
from src.services.scan_into_opening import taken_out
from src.services.sealed.items import known_item, named, only_number, shown_label

EntryType = Literal["buy", "sell", "expense", "adjust"]
# ``no_date``: only a note, it lacks the date or the items. ``undone``: its import was undone. ``not_moved``: still in the
# old list. Only ``counted`` and ``not_moved`` entries are part of the sums.
State = Literal["counted", "no_date", "undone", "not_moved"]
Only = Literal["not_received", "unknown"]
PDF_START = b"%PDF-"
MAX_DOCUMENT = 50_000_000


@dataclass
class EntryLine:
    id: str
    item: Optional[ItemRef]
    label: str
    quantity: int
    amount: Optional[int]
    reason: Optional[str] = None
    expected: int = 0  # copies on their way
    in_stock: int = 0  # sealed copies of it that the owner has
    never_came: int = 0  # reported missing, not sent or cancelled
    not_refunded: int = 0  # of those: nobody recorded money back
    extras: Optional[int] = None  # share of postage and fees less discounts, base cents
    link: Dict[str, str] = field(default_factory=dict)
    sources: List["Taken"] = field(default_factory=list)  # sales and losses
    unknown_quantity: int = 0
    collection: Optional[str] = None
    added: bool = False  # the order put the copies into that collection
    removable: int = 0  # copies it put into a collection that are not sold; only :meth:`MoneyEntries.with_cards` knows it for an import
    taken_out: int = 0  # arrived by a scan, and that card was taken out of the collection again
    gone: List["Gone"] = field(default_factory=list)  # purchases: what did not come and what was paid back, by day


class EntryChanged(ConflictError):
    """Somebody else changed the entry since it was looked at."""


class Claim(NamedTuple):
    """Copies that never came, for which no money back is recorded."""

    copies: int
    shops: List[str]
    amounts: Dict[str, int]
    without_price: int


class Gone(NamedTuple):
    """Copies of a purchase that were reported as not sent, missing, cancelled, or money that came back for them."""

    entry_id: str
    reason: str
    date: str
    copies: int  # 0: only money
    amount: Optional[int]  # that came back, minor units of ``currency``; None: nothing is recorded
    currency: str
    note: str


class Taken(NamedTuple):
    lot: Optional[Lot]  # None: copies nobody recorded a purchase for
    quantity: int
    cost: Optional[int]


class Use(NamedTuple):
    """Another entry, or an opening, that has copies of this purchase."""

    id: str
    type: Literal["sell", "adjust", "open"]
    date: str
    label: str
    copies: int
    reason: Optional[str]


@dataclass
class Entry:
    id: str
    type: EntryType
    state: State
    transaction: Optional[Transaction]
    order: Optional[PurchaseOrder]  # purchases only
    record: Optional[OrderRecord]
    date: Optional[str]
    currency: str
    lines: List[EntryLine]
    postage: int = 0
    fees: int = 0
    discounts: int = 0
    other: int = 0
    postage_received: int = 0  # paid by the buyer of a sale
    stated: Optional[int] = None  # the total somebody entered, if it is not the sum of the parts
    prices_given: int = 0  # copies that were there before the import and have its price; only :meth:`MoneyEntries.with_cards` knows it
    prices_changed: int = 0  # the same, but somebody changed their price since
    moments: Moments = field(default_factory=Moments)  # purchases: ordered, paid, sent, arrived
    cost: Optional[int] = None  # sales and losses, base cents; None: not known for every copy
    result: Optional[int] = None
    changes: OrderChanges = field(default_factory=OrderChanges)  # purchases: what it was before somebody changed it

    @property
    def refunded(self) -> Optional[int]:
        """Money that came back for this purchase; ``None``: some of it in another currency."""
        back = [one for line in self.lines for one in line.gone if one.amount]
        return None if any(one.currency != self.currency for one in back) else sum(one.amount for one in back)

    @property
    def counted(self) -> bool:
        return self.state in ("counted", "not_moved")

    @property
    def without_price(self) -> int:
        return 0 if self.type == "adjust" and any(line.reason in ADJUST_FREE for line in self.lines) else sum(line.amount is None for line in self.lines)

    @property
    def known(self) -> int:
        """Sum of the parts with a known amount. Sales: before what they cost the owner."""
        sum_of_lines = sum(line.amount or 0 for line in self.lines)
        return sum_of_lines + self.postage_received - self.discounts if self.type == "sell" else sum_of_lines + self.costs

    @property
    def costs(self) -> int:
        """Postage, fees and other costs; less discounts, except for a sale, whose discount is part of its price."""
        return self.postage + self.fees + self.other - (0 if self.type == "sell" else self.discounts)

    @property
    def total(self) -> Optional[int]:
        if self.stated is not None:
            return self.stated
        return None if self.without_price else self.known

    @property
    def paid(self) -> Optional[int]:
        """``total`` less what came back for a purchase. ``None``: one of the two is not known in this currency."""
        return None if self.total is None or self.refunded is None else self.total - self.refunded

    @property
    def copies(self) -> int:
        return sum(line.quantity for line in self.lines if line.item)

    @property
    def not_received(self) -> int:
        return sum(line.expected + line.not_refunded for line in self.lines) if self.counted else 0

    @property
    def unknown(self) -> bool:
        """Something is missing that only the owner can say: the date, a price or the exchange rate."""
        return self.state == "no_date" or self.counted and (bool(self.without_price) or self.no_rate)

    @property
    def no_rate(self) -> bool:
        return self.currency != BASE_CURRENCY and (self.transaction is None or not self.transaction.fx_rate)

    @property
    def platform(self) -> str:
        return self.transaction.platform if self.transaction else self.order.platform

    @property
    def counterparty(self) -> str:
        return self.transaction.counterparty if self.transaction else self.order.seller or ""

    @property
    def reference(self) -> Optional[str]:
        return self.transaction.reference if self.transaction else self.order.external_order_id

    @property
    def note(self) -> str:
        return self.transaction.note if self.transaction else self.order.notes

    @property
    def received_on(self) -> Optional[str]:
        return self.moments.arrived and self.moments.arrived[:10]

    @property
    def goes_into(self) -> Optional[str]:
        """The collection an import chose for the cards that are still on their way."""
        name = next((line.link["into"] for line in self.lines if line.expected and line.link.get("into")), None)
        store = operations.operations.store
        return name if name and os.path.exists(os.path.join(store.data_dir, name)) else None

    @property
    def documents(self) -> List[str]:
        return list(self.order.attachments) if self.order else []

    @property
    def collections(self) -> List[str]:
        return sorted({line.collection for line in self.lines if line.collection})


ADJUST_FREE = NEVER_ARRIVED | {"lost", "damaged", "given_away"}  # without an amount: nothing came back


@dataclass
class Totals:
    """One currency. ``without_price``: entries whose amount is not known completely, by type."""

    entries: Counter = field(default_factory=Counter)
    money: Counter = field(default_factory=Counter)
    without_price: Counter = field(default_factory=Counter)
    copies: int = 0


@dataclass
class EntryList:
    entries: List[Entry]
    total: int
    totals: Dict[str, Totals]
    counts: Counter  # per chip, for the other filters
    platforms: List[str]
    without_date: int  # left out by a date filter, though they fit otherwise


class SaleChoice(NamedTuple):
    lot: Optional[Lot]
    bought_from: str
    available: int
    cost: Optional[int]
    result: Optional[int]


class SaleOptions(NamedTuple):
    choices: List[SaleChoice]
    on_the_way: int
    stacks: List[Any]  # CollectionEntry


class MoneyEntries:
    def __init__(self, purchases: PurchasesService) -> None:
        self.purchases = purchases

    @property
    def ledger(self) -> LedgerService:
        return self.purchases.ledger

    # ------------------------------------------------------------------ reading
    def _all(self) -> Tuple[List[Entry], Orders, Book]:
        with self.ledger.journal.lock:  # all from one moment
            book, orders = self.ledger.book(), self.purchases._all(to_look=True)
            times = self.ledger.records(ORDER_TIMES, OrderTimes)
            changed = self.ledger.records(ORDER_CHANGES, OrderChanges)
        moves: Dict[str, List[Movement]] = defaultdict(list)
        for move in book.movements:
            moves[move.transaction_id].append(move)
        lost: Dict[str, List[Movement]] = defaultdict(list)
        for move in book.movements:
            if move.reason in NEVER_ARRIVED and move.lot:
                lost[move.lot].append(move)
        entries, seen, gone, back = [], set(), self._taken_out(orders), gone_of(orders.transactions.values(), book)
        for order in orders.shown.values():
            record, tx = orders.parts(order.id)
            seen.add(tx.id if tx else None)
            entries.append(_purchase(order, record, tx, book, lost, gone, times.get(order.id), changed.get(order.id), back))
        entries += [_other(tx, book, moves[tx.id]) for tx in orders.transactions.values()
                    if tx.id not in seen and tx.type in ("sell", "expense", "adjust")]
        entries.sort(key=lambda e: (e.date or "", e.transaction.seq if e.transaction else 0, e.order.created_at if e.order else ""), reverse=True)
        return entries, orders, book

    def _taken_out(self, orders: Orders) -> Set[str]:
        """Scanned cards of orders that were taken out again. The order stays as it is: only the owner knows why."""
        combined = operations.operations
        if combined.ledger is not self.ledger or not any(line.arrived for tx in orders.transactions.values() for line in tx.lines):
            return set()
        return taken_out(combined.list(limit=1_000_000))

    def list(self, *, type: Optional[EntryType] = None, only: Optional[Only] = None, platform: Optional[str] = None,
             since: Optional[str] = None, until: Optional[str] = None, query: str = "", limit: int = 50, offset: int = 0,
             seller: Optional[str] = None) -> EntryList:
        everything, *_ = self._all()
        needle = " ".join(query.lower().split())
        if seller is not None:
            site, names = Sellers(self).names(seller)
            everything = [e for e in everything if e.type == "buy" and e.counted and same_site(e.platform, site) and e.counterparty.strip() in names]
        fits = [e for e in everything if (platform is None or _same(e.platform) == _same(platform)) and (not needle or needle in _text(e))]
        dated = [e for e in fits if _in_time(e, since, until)] if since or until else fits
        counts: Counter = Counter(e.type for e in dated)
        counts.update({"all": len(dated), "not_received": sum(e.not_received > 0 for e in dated), "unknown": sum(e.unknown for e in dated),
                       "not_moved": sum(e.state == "not_moved" for e in everything)})
        shown = [e for e in dated if type in (None, e.type)
                 and (only is None or (e.not_received > 0 if only == "not_received" else e.unknown))]
        totals: Dict[str, Totals] = defaultdict(Totals)
        ids = {entry.id for entry in shown}
        for entry in shown:
            if entry.counted:  # an undone import and an order without a date are no spending
                of = totals[entry.currency]
                of.entries[entry.type] += 1
                kind = "opening_amount" if entry.type == "adjust" and any(line.reason in ("opening_balance", "found") for line in entry.lines) else entry.type
                of.money[kind] += entry.known if entry.total is None else entry.total
                of.without_price[entry.type] += entry.total is None
                for line in entry.lines:  # money that came back for it, if its own entry is not among these
                    for one in line.gone:
                        if one.amount and one.entry_id not in ids and _in_time(one, since, until):
                            totals[one.currency].money["adjust"] += one.amount
                if entry.total is not None and entry.stated is not None:
                    of.money["stated_difference"] += entry.stated - entry.known
                if entry.type == "sell":
                    of.money["sale_costs"] += entry.costs
                of.copies += entry.copies if entry.type == "buy" else 0
        return EntryList(shown[offset:offset + limit], len(shown), dict(totals), counts, sorted({_same(e.platform): e.platform for e in everything if e.platform}.values()),
                         sum(e.date is None for e in fits) if since or until else 0)

    def to_claim(self) -> Claim:
        everything, *_ = self._all()
        missing = [(entry, line) for entry in everything if entry.type == "buy" and entry.counted for line in entry.lines if line.not_refunded]
        amounts: Counter = Counter()
        for entry, line in missing:
            if line.amount is not None:
                amounts[entry.currency] += round(line.amount * line.not_refunded / line.quantity)
        return Claim(sum(line.not_refunded for _, line in missing), list(dict.fromkeys(entry.counterparty for entry, _ in missing if entry.counterparty)),
                     dict(amounts), sum(line.not_refunded for _, line in missing if line.amount is None))

    def _find(self, entry_id: str) -> Tuple[Entry, Book]:
        entries, orders, book = self._all()
        by_id = {e.id: e for e in entries}
        by_id.update({e.transaction.id: e for e in entries if e.transaction})
        if entry_id not in by_id:  # an order the ledger had already is there under the name of the other one
            record = orders.records.get(entry_id)
            entry_id = record.transaction_id if record and record.state == "same" and record.transaction_id else entry_id
        if entry_id not in by_id:
            raise NotFoundError(f"entry {entry_id} not found")
        return by_id[entry_id], book

    def get(self, entry_id: str) -> Entry:
        return self._find(entry_id)[0]

    def with_cards(self, entry: Entry) -> Entry:
        """What deleting the purchase could take out of the collection, per line."""
        if entry.type == "buy":
            _, shares = self.purchases.brought(entry.id)
            for line in entry.lines:
                line.removable = sum(copies for one, _, copies in shares if one.id == line.id) if shares else line.quantity - line.never_came if line.added else 0
            entry.prices_given, entry.prices_changed = self._prices(entry.id)
        return entry

    def _prices(self, entry_id: str) -> Tuple[int, int]:
        """Copies that were there before the import and still have its price, and those whose price was changed since."""
        still = changed = 0
        files: Dict[str, Optional[Collection]] = {}
        for one in self.purchases.prices_given(entry_id):
            if one.file not in files:
                try:
                    files[one.file] = operations.operations.store.load_collection(one.file)
                except (OSError, ValueError):
                    files[one.file] = None
            collection = files[one.file]
            has = collection is not None and with_price(collection, one) is not None
            still, changed = still + one.copies * has, changed + one.copies * (not has)
        return still, changed

    def uses(self, entry: Entry) -> List[Use]:
        """What keeps copies of this purchase. Losses reported for the order belong to it, but are named too."""
        tx = entry.transaction
        if tx is None or tx.type != "buy":
            return []
        found: Dict[str, Use] = {}
        for other in self.ledger.records("tx", Transaction).values():
            mine = [(line, sum(s.quantity for s in line.sources if s.lot.partition(":")[0] == tx.id)) for line in other.lines
                    if any(s.lot.partition(":")[0] == tx.id for s in line.sources)]
            if mine and other.id != tx.id:
                line = mine[0][0]
                found[other.id] = Use(other.id, other.type, other.date, shown_label(line.item) if line.item else line.label,
                                      sum(copies for _, copies in mine), line.reason)
        return sorted(found.values(), key=lambda use: (use.date, use.id))

    def document(self, entry_id: str, number: int) -> Tuple[str, bytes]:
        """Name and content of a PDF kept with an order. The file is named by the order alone, never by the request."""
        entry = self.get(entry_id)
        if not 0 <= number < len(entry.documents):
            raise NotFoundError("this order has no such document")
        name, folder = entry.documents[number], os.path.realpath(self.purchases.attachments_dir)
        path = os.path.join(folder, os.path.basename(name))
        if not os.path.isfile(path) or os.path.islink(path) or os.path.dirname(os.path.realpath(path)) != folder:
            raise NotFoundError("the document of this order is not there any more")
        if os.path.getsize(path) > MAX_DOCUMENT:
            raise ValueError("this document is too large to send")
        with open(path, "rb") as handle:
            content = handle.read()
        if PDF_START not in content[:1024]:
            raise ValueError("this file is no PDF")
        return shown_name(name, entry.id), content

    # ------------------------------------------------------------------ changing
    def update(self, entry_id: str, data: TransactionInput, *, received_on: Optional[str], stated_total: Optional[Amount], keep_total: bool,
               revision: Optional[int], allow_duplicate: bool = False, request_id: Optional[str] = None,
               complete: Optional[Complete] = None, moments: Optional[Moments] = None) -> Outcome:
        """Correct an entry with everything around it, as one operation. An order that was only a note, or that is still in
        the old list, becomes a purchase of the ledger. ``keep_total``: nobody touched the total that was entered. ``moments``: all of them,
        as they are to be; without it only the days of the entry count."""
        entry = data
        if received_on and data.date and received_on < str(data.date):
            raise ValueError("it cannot have arrived before it was ordered")

        def change(draft: Draft) -> Dict[str, Any]:
            nonlocal entry
            orders = self.purchases._all(draft, to_look=True)
            order_id = self._order_id(orders, entry_id)
            now = orders.parts(order_id)[1] if order_id else orders.transactions.get(entry_id)
            if revision is not None and (now.revision if now else mark_of(orders.shown[order_id]) if order_id else revision) != revision:
                raise EntryChanged("This entry was changed elsewhere. Look at it again.")
            if not data.lines and (order_id is None or now or orders.shown[order_id].items):
                raise ValueError("Enter at least one item")
            if order_id is None:  # a sale, an expense, a loss
                entry = self.ledger.correct(draft, entry_id, data, allow_duplicate=allow_duplicate, complete=complete)
                return {"id": entry_id}
            if data.type != "buy":
                raise ConflictError("this is a purchase; delete it and record the other entry instead")
            record, tx = orders.parts(order_id)
            order = orders.shown[order_id]
            if order.status == "undone":
                raise ConflictError("the import of this order was undone; import it again, or delete it")
            before = stated(record, tx) if tx else order.total
            self._times(draft, order, tx, data.date, received_on, moments)
            if not data.lines:
                self._note(draft, order, record, data, received_on, stated_total, keep_total, allow_duplicate, orders)
                return {"id": order.id}
            sent, old_sum = data, _purchase(order, record, tx, Book(), {}).known
            if tx is None:
                record, tx, sent = self._into_ledger(draft, order, record, data)
            if tx is None:
                entry = complete(data, draft) if complete else data
                tx = self.ledger.prepare(draft, entry, allow_duplicate=allow_duplicate)
                tx.id = order.id
                draft.put_transaction(tx)
            else:
                entry = self.ledger.correct(draft, tx.id, sent, allow_duplicate=allow_duplicate, complete=complete)
                tx = draft.get("tx", tx.id, Transaction)
            record = record.model_copy(deep=True) if record else OrderRecord(id=order.id, source="ledger", created_at=tx.created_at)
            if keep_total:  # one that was only the sum goes with the sum
                total = before if before is None or to_minor(before, data.currency) != old_sum or tx_total(tx) == old_sum else None
            else:
                total = None if stated_total is None else float(stated_total)
            record.state, record.transaction_id, record.updated_at = "active", tx.id, draft.now
            record.entered = {**(record.entered or {}), "received_date": received_on, "total": total}
            record.total_of = tx_total(tx)
            draft.put(KIND, order.id, record)
            return {"id": order.id}

        return self.ledger.run("correct entry", change, summary=lambda _: f"Corrected: {_describe(entry)}", request_id=request_id,
                               payload=[entry_id, data, received_on, str(stated_total), keep_total, revision, allow_duplicate, *([moments] if moments else [])],
                               entity="purchase" if data.type == "buy" else "ledger")

    @staticmethod
    def _times(draft: Draft, order: PurchaseOrder, tx: Optional[Transaction], day: Optional[str], received: Optional[str],
               moments: Optional[Moments] = None) -> None:
        """Keep the moments in step with the two days of the entry, which its forms show."""
        old_day = tx.date if tx else order.order_date
        times = draft.all(ORDER_TIMES, OrderTimes).get(order.id)
        if moments is None:
            if times is None:
                return
            moments = corrected(times.now(old_day, order.received_date), old_day, day, received)
        elif (moments.arrived or "")[:10] != (received or ""):
            moments = moments.model_copy(update={"arrived": received})
        draft.put(ORDER_TIMES, order.id, OrderTimes.at(moments, day, received))

    def _into_ledger(self, draft: Draft, order: PurchaseOrder, record: Optional[OrderRecord],
                     data: TransactionInput) -> Tuple[Optional[OrderRecord], Optional[Transaction], TransactionInput]:
        """The order as it was, with the new date: it keeps its links to the collection. Its lines then have ids."""
        dated = PurchaseOrder(**{**order.model_dump(), "order_date": data.date, "status": "active", "updated_at": draft.now})
        record, tx = write(draft, self.purchases.products, dated, record, None)
        if tx is None:
            return record, None, data
        ids = {note_id(place): line.id for place, line in enumerate(tx.lines)}
        for line in data.lines:
            if line.id is not None and line.id not in ids:
                raise NotFoundError(f"line {line.id} not found")
        return record, tx, data.model_copy(update={"lines": [line.model_copy(update={"id": ids.get(line.id)}) for line in data.lines]})

    def _note(self, draft: Draft, order: PurchaseOrder, record: Optional[OrderRecord], data: TransactionInput, received_on: Optional[str],
              stated_total: Optional[Amount], keep_total: bool, allow_duplicate: bool, orders: Orders) -> None:
        """An old order that never had items stays a note. It counts nowhere, and it has no place for everything a purchase has."""
        sums: Counter = Counter()
        for extra in data.extras:
            sums[extra.kind] += parse_amount(extra.amount, data.currency, allow_negative=True)
        if sums["discount"] or sums["other"] or min(sums.values(), default=0) < 0:
            raise ValueError("An order without items keeps only its postage, fees and total. Add an item, or put the rest into the total")
        if data.reference and data.reference != order.external_order_id and not allow_duplicate:
            for other in orders.shown.values():
                if other.id != order.id and other.status == "active" and other.external_order_id == data.reference and _same(other.platform) == _same(data.platform):
                    raise ConflictError(f"{data.reference} is already recorded", other.id)
        platform = next((name for name in PLATFORMS if _same(name) == _same(data.platform)), None)
        if platform is None:
            platform = order.platform if not data.platform or data.platform == order.platform else "other"
            if platform != data.platform and data.platform:
                draft.warnings.append(f"The platform {data.platform} is kept only once the order has an item")
        before = _purchase(order, record, None, Book(), {}).known
        total = order.total if keep_total else None if stated_total is None else float(stated_total)
        if keep_total and total is not None and to_minor(total, order.currency) == before:
            total = None  # one that was only the sum goes with the sum
        write(draft, self.purchases.products, PurchaseOrder(**{
            **order.model_dump(), "platform": platform, "external_order_id": data.reference, "seller": data.counterparty.strip() or None,
            "order_date": data.date, "received_date": received_on, "currency": data.currency, "notes": data.note, "total": total,
            "shipping": to_float(sums["shipping"], data.currency), "fees": to_float(sums["fee"], data.currency), "updated_at": draft.now}), record, None)

    @staticmethod
    def _order_id(orders: Orders, entry_id: str) -> Optional[str]:
        if entry_id in orders.shown:
            return entry_id
        return next((i for i in orders.shown if (tx := orders.parts(i)[1]) is not None and tx.id == entry_id), None)

    def receive(self, entry_id: str, lines: Optional[Dict[str, int]], received_on: Optional[str], *, revision: Optional[int] = None,
                request_id: Optional[str] = None, collection: Optional[str] = None) -> Outcome:
        """Ordered copies arrived. The day is kept with the order as soon as nothing of it is on its way.
        ``collection``: their cards go there, in the same operation; without it only the ledger knows them."""
        def change(draft: Draft) -> Dict[str, Any]:
            orders = self.purchases._all(draft, to_look=True)
            order_id = self._order_id(orders, entry_id)
            record, tx = orders.parts(order_id) if order_id else (None, None)
            if tx is None:
                raise NotFoundError(f"entry {entry_id} not found")
            check_revision(tx, revision)
            # Ledger receive supplies no date. Choose the day only when booking, so a retry tomorrow has the same payload.
            day = max(date.today().isoformat(), tx.date) if received_on is None else received_on
            if day < tx.date:
                raise ValueError("it cannot have arrived before it was ordered")
            done = self.ledger.arrived(draft, tx.id, lines)
            if done["copies"] and not any(lot.expected for lot in draft.book().lots.values() if lot.transaction_id == tx.id):
                record = record.model_copy(deep=True) if record else OrderRecord(
                    id=tx.id, transaction_id=tx.id, source="ledger", created_at=tx.created_at)
                record.entered = {**(record.entered or {}), "received_date": day}
                if record.total_of is None:
                    record.total_of = tx_total(tx)
                record.updated_at = draft.now
                self._times(draft, orders.shown[order_id], tx, tx.date, day)
                draft.put(KIND, record.id, record)
            return {**done, "id": order_id}

        payload = [entry_id, lines, received_on, *with_revision(revision)]

        def book(key: Optional[str]) -> Outcome:
            return self.ledger.run("receive", change, summary=lambda r: f"{r['copies']} ordered copies arrived", request_id=key,
                                   payload=payload, entity="purchase")

        if collection is None:
            return book(request_id)

        def prepare(owned: Collection) -> operations.Parts:
            added = _put_into(owned, self.get(entry_id), lines)
            # ``copies`` names the scans of an operation there; this one has none.
            return operations.Parts({"added": added, "copies": []}, f"{added} ordered cards arrived" if added else "Ordered articles arrived", book, history=("purchase", "update"))

        done = operations.operations.run("receive into collection", prepare, collection=collection, request_id=request_id, payload=[*payload, collection])
        return Outcome(done.result, done.operation_id, done.replayed)

    # ------------------------------------------------------------------ before a sale
    def sale_options(self, item: ItemRef, *, quantity: int, amount: Optional[Amount], costs: Optional[Amount], currency: str,
                     fx_rate: Optional[Amount], date: str, without: Optional[str] = None, collection: Optional[Collection] = None) -> SaleOptions:
        """The purchases the sold copies can come from, oldest first, and what each would make of the sale. ``without``:
        a sale that is being corrected; its copies are free again."""
        listed = self.ledger.rates(currency, date) if fx_rate is None and currency != BASE_CURRENCY else None
        rate = parse_rate(fx_rate) if fx_rate is not None else listed and listed.eur
        net = None if amount is None else convert(
            parse_amount(amount, currency) - (parse_amount(costs, currency) if costs is not None else 0), currency, rate)
        back: Counter = Counter()
        starts = {}
        if without:
            for move in self.ledger.book().movements:
                if move.transaction_id == without and move.lot:
                    starts.setdefault(move.lot, move.start)
            for line in self.ledger.get(without).lines:
                back.update({s.lot: s.quantity for s in line.sources})
        item = known_item(item, self.ledger, collection)
        found, waiting = [], 0
        for lot in self.ledger.lots(kind=item.kind):
            if not item.accepts(lot.item) or lot.date > date:
                continue
            waiting += lot.expected
            free = lot.on_hand + back[lot.id]
            if free <= 0:
                continue
            start = starts.get(lot.id, lot.retained - lot.remaining)
            cost = lot.cost_of(start, start + min(quantity, free))
            tx = self.ledger.get(lot.transaction_id)
            found.append(SaleChoice(lot, tx.counterparty or tx.platform, free, cost, None if None in (cost, net) or free < quantity else net - cost))
        stacks = [entry for *_, entry in _stacks(collection, item)] if collection is not None and item.kind == "card" else []
        return SaleOptions(found, waiting, stacks)


def note_id(place: int) -> str:
    """Name of a line of an order that is not in the ledger."""
    return f"n{place + 1}"


def shown_name(stored: str, order_id: str) -> str:
    """Files are stored as ``<order id>-<name>.pdf``."""
    return stored.removeprefix(f"{order_id}-") or "order.pdf"


def mark_of(order: PurchaseOrder) -> int:
    """Changes with an order that is only a note, as the revision does with an entry of the ledger."""
    return zlib.crc32(order.model_dump_json().encode())


def _same(platform: str) -> str:
    """One name for "Card Market", "cardmarket" and "card-market"."""
    return re.sub(r"[\s_-]+", "", platform.casefold()) or platform


def _in_time(entry: Entry | Gone, since: Optional[str], until: Optional[str]) -> bool:
    return entry.date is not None and (since is None or entry.date >= since) and (until is None or entry.date <= until)


def _text(entry: Entry) -> str:
    parts: List[Optional[str]] = [entry.counterparty, entry.reference, entry.platform, entry.note]
    for line in entry.lines:
        info: Mapping[str, Any] = line.item.info if line.item else {}
        parts += [line.label, line.item.label if line.item else None, info.get("set_code"), *line.link.values()]
    return " ".join(" ".join(part for part in parts if part).lower().split())


def _extras(entry: Entry, tx: Transaction) -> None:
    for extra in tx.extras:
        if extra.kind == "discount":
            entry.discounts += abs(extra.amount)
        elif extra.amount < 0:  # a purchase: money saved; a sale: paid by the buyer
            entry.postage_received += -extra.amount if tx.type == "sell" else 0
            entry.discounts += -extra.amount if tx.type != "sell" else 0
        elif extra.kind == "shipping":
            entry.postage += extra.amount
        elif extra.kind == "fee":
            entry.fees += extra.amount
        else:
            entry.other += extra.amount


def arrives_in(tx: Transaction, lines: Optional[Mapping[str, int]]) -> Optional[str]:
    """The collection an import chose for the cards that are said to arrive, if it still exists."""
    name = next((line.link["into"] for line in tx.lines if line.link.get("into") and (lines is None or lines.get(line.id))), None)
    return name if name and os.path.exists(os.path.join(operations.operations.store.data_dir, name)) else None


def only_booked(tx: Transaction, lines: Optional[Mapping[str, int]], copies: int) -> List[str]:
    """What to say if cards arrived and nobody named a collection."""
    if not copies or not any(line.item is not None and line.item.kind == "card" and (lines is None or lines.get(line.id)) for line in tx.lines):
        return []
    return ["The cards count as received, but they were not added to a collection. To add them, take this back (`POST /undo` with its "
            f"`operation_id`) and send `POST /money/entries/{tx.id}/arrived` with `collection`."]


def _put_into(collection: Collection, entry: Entry, lines: Optional[Mapping[str, int]]) -> int:
    """The cards that arrived, with what was paid for them and the storage that the import chose."""
    added, arrived = 0, False
    for line in entry.lines:
        count = line.expected if lines is None else lines.get(line.id, 0)
        arrived = arrived or count > 0
        if count < 1 or line.item is None or line.item.kind != "card":
            continue
        item, tx = line.item, entry.transaction
        card_id, variant_id = item.key.split("/", 1)
        code = item.info.get("set_code") or ""
        name = (item.label or line.label).removesuffix(f" {code}")
        storage = line.link.get("storage")
        if storage and all(one.name != storage for one in collection.storage_definitions):
            collection.storage_definitions.append(StorageDefinition(name=storage))
        price = None if line.amount is None or tx is None else convert(line.amount * 100, entry.currency, tx.fx_rate)
        CollectionEditor.apply_change(
            collection, SimpleNamespace(id=int(card_id), name=name), code,  # type: ignore[arg-type]
            item.info.get("rarity") or "", item.facets.get("language") or "EN", count, item.facets.get("condition") or "Near Mint",
            item.facets.get("edition") == "1st", image_id=item.info.get("image_id"), variant_id=variant_id, mode="ADD", storage_location=storage,
            purchase_price=None if price is None else round(price / 10_000 / line.quantity, 6), purchase_date=entry.date)
        added += count
    if not arrived:
        raise ValueError("nothing of these is on its way")
    return added


def _line(line: Line) -> EntryLine:
    item, label = line.item and named(line.item), line.label
    if item is not None and (not label or only_number(label.strip(), item)):
        label = item.label or item.key
    return EntryLine(line.id, item, label, line.quantity, line.amount, line.reason, link=dict(line.link),
                     unknown_quantity=line.unknown_quantity)


def _imported(tx: Optional[Transaction], record: Optional[OrderRecord]) -> bool:
    return any("import" in line.link for line in tx.lines) if tx else bool(record and record.import_fingerprint)


def gone_of(transactions: Iterable[Transaction], book: Book) -> Dict[str, List[Gone]]:
    """What did not come and what was paid back, by lot, oldest first."""
    out: Dict[str, List[Gone]] = defaultdict(list)
    shared = dict(book.shared_returns)
    for tx in sorted((tx for tx in transactions if tx.type == "adjust"), key=lambda tx: (tx.date, tx.seq)):
        for line in tx.lines:
            if line.reason not in NEVER_ARRIVED and line.reason != "refund":
                continue
            key = tx.id, line.link.get("refund_order")
            if line.reason == "refund" and line.link.get("refund_scope") == "order" and key in book.shared_returns:
                for lot, amount in shared.pop(key, {}).items():
                    out[lot].append(Gone(tx.id, line.reason, tx.date, 0, amount, tx.currency, tx.note))
                continue
            taken, place = sum(source.quantity for source in line.sources), 0
            for source in line.sources:
                amount = line.amount if line.amount is None or not taken else portion(line.amount, taken, place, place + source.quantity)
                place += source.quantity
                out[source.lot].append(Gone(tx.id, line.reason, tx.date, source.quantity, amount, tx.currency, tx.note))
    return out


def _purchase(order: PurchaseOrder, record: Optional[OrderRecord], tx: Optional[Transaction], book: Book,
              lost: Mapping[str, Sequence[Movement]], gone: Container[str] = (), times: Optional[OrderTimes] = None,
              changed: Optional[OrderChanges] = None, back: Mapping[str, List[Gone]] = MappingProxyType({})) -> Entry:
    moments = moments_of(times, tx.date if tx else order.order_date, order.received_date, imported=_imported(tx, record))
    if tx is None:
        waiting = record is None and order.status == "active" and bool(order.order_date and order.items)
        state: State = "undone" if order.status == "undone" else "not_moved" if waiting else "no_date"
        lines = [_note_line(place, item, order.currency) for place, item in enumerate(order.items)]
        entry = Entry(order.id, "buy", state, None, order, record, order.order_date, order.currency, lines,
                      postage=to_minor(order.shipping, order.currency), fees=to_minor(order.fees, order.currency), moments=moments)
        if order.total is not None and to_minor(order.total, order.currency) != entry.known:
            entry.stated = to_minor(order.total, order.currency)
        return entry
    entry = Entry(order.id, "buy", "counted", tx, order, record, tx.date, tx.currency, [_line(line) for line in tx.lines], moments=moments,
                  changes=changed or OrderChanges())
    _extras(entry, tx)
    shares = extra_shares(tx, book) if tx.extras else {}
    links: Dict[str, PurchaseItem] = {}
    for line in tx.lines if record and record.entered else ():
        note = record.lines.get(line.id)
        if note is not None and line.item is not None and note.key == line.item.key:
            links[line.id] = PurchaseItem.model_construct(**record.entered["items"][note.index])
    scans = {line.id: line.arrived for line in tx.lines}
    for line in entry.lines:
        line.taken_out = sum(ref in gone for ref in scans[line.id])
        lot = book.lots.get(f"{tx.id}:{line.id}")
        line.gone = list(back.get(f"{tx.id}:{line.id}", ()))
        if lot is not None:
            line.expected, line.never_came = lot.expected, lot.never_came
            line.in_stock = lot.on_hand if lot.item.kind == "sealed" else 0
            line.not_refunded = 0 if lot.refunded else sum(move.quantity for move in lost.get(lot.id, ()) if not move.proceeds)
        share = shares.get(line.id)
        line.extras = 0 if share is None else None if None in share else share.fees - share.discounts
        if line.id in links:
            line.collection, line.added = links[line.id].collection, bool(links[line.id].added_to_collection)
    said = stated(record, tx)
    if said is not None and (entry.without_price or to_minor(said, tx.currency) != entry.known):
        entry.stated = to_minor(said, tx.currency)
    return entry


def _note_line(place: int, item: PurchaseItem, currency: str) -> EntryLine:
    ref = named(card_ref(item)) if item.kind == "card" else None
    return EntryLine(note_id(place), ref, ref.label if ref else item.product_name or "", item.quantity,
                     to_minor(item.unit_price, currency, item.quantity) if item.unit_price else None,
                     collection=item.collection, added=item.added_to_collection)


def _other(tx: Transaction, book: Book, moves: Iterable[Movement]) -> Entry:
    entry = Entry(tx.id, tx.type, "counted", tx, None, None, tx.date, tx.currency, [_line(line) for line in tx.lines])
    _extras(entry, tx)
    moves = list(moves)
    by_line: Dict[str, List[Taken]] = defaultdict(list)
    for move in moves:
        by_line[move.line_id].append(Taken(book.lots.get(move.lot) if move.lot else None, move.quantity, move.cost))
    for line, written in zip(entry.lines, tx.lines):
        # Money without copies moves nothing, but it belongs to a purchase all the same.
        line.sources = by_line[line.id] or [Taken(book.lots.get(source.lot), 0, 0) for source in written.sources if not written.quantity]
    if moves:
        entry.cost = None if any(move.cost is None for move in moves) else sum(move.cost for move in moves)
        entry.result = None if any(move.result is None for move in moves) else sum(move.result for move in moves)
    return entry
