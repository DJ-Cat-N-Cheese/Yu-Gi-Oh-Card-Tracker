"""Orders in the ledger, in the form ``/purchases`` and today's pages know (``PurchaseOrder``).

The transaction (type ``buy``) holds what counts: date, seller, items, copies, money. An ``order`` record next to
it holds the rest of the old form: links to collections, attachments, source, the stated total, and the item as it
was entered. An order the ledger cannot count (no date, no items, import undone) is such a record alone.

``move_old`` brings the orders of ``purchases.json`` over, once and in one operation. That file is never written.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable, Dict, Iterable, List, Literal, Mapping, NamedTuple, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

from src.services.ledger.model import Extra, ItemRef, Line, Source, Transaction
from src.services.ledger.money import exponent
from src.services.ledger.service import Draft, ExtraInput, LineInput, TransactionInput, fingerprint
from src.services.purchase_models import PLATFORMS, PurchaseItem, PurchaseOrder, PurchaseOrderInput
from src.services.sealed.products import ProductInput, ProductService, SealedProduct, type_from_text
from src.services.sealed.yugioh import CardInput

KIND = "order"


class LineNote(BaseModel):
    """Which entered item a line came from, and what the line said then."""

    model_config = ConfigDict(extra="forbid")
    index: int
    key: str
    quantity: int
    amount: Optional[int]
    facets: Optional[Dict[str, str]] = None  # of the line, where they were not those of the item


class OrderRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    # "undone": its import was undone. "deleted": gone, but still in the old file. "same": the ledger had this order already.
    state: Literal["active", "undone", "deleted", "same"] = "active"
    transaction_id: Optional[str] = None
    source: str = "manual"
    import_fingerprint: Optional[str] = None
    attachments: List[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    entered: Optional[Dict[str, Any]] = None  # the fields of ``PurchaseOrderInput``
    lines: Dict[str, LineNote] = Field(default_factory=dict)
    total_of: Optional[int] = None  # sum of lines and extras when the stated total was entered


# --------------------------------------------------------------------------- money of the old form


def to_minor(value: Any, currency: str, times: int = 1) -> int:
    exact = Decimal(str(value)) * times
    return int(exact.scaleb(exponent(currency)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def to_float(minor: int, currency: str) -> float:
    return float(Decimal(minor).scaleb(-exponent(currency)))


def _text(minor: int, currency: str) -> str:
    return f"{Decimal(minor).scaleb(-exponent(currency)):f}"


def tx_total(tx: Transaction) -> int:
    """Lines with a price, shipping, fees and discounts, in the order's currency."""
    return sum(line.amount or 0 for line in tx.lines) + sum(extra.amount for extra in tx.extras)


def stated_total(order: PurchaseOrder) -> int:
    return to_minor(order.total if order.total is not None else order.computed_total(), order.currency)


# --------------------------------------------------------------------------- order -> transaction


def card_ref(item: PurchaseItem) -> ItemRef:
    ref = CardInput.model_construct(card_id=item.card_id, variant_id=item.variant_id or "", name=item.card_name[:200], set_code=item.set_code or "",
                                    rarity=item.rarity or "", image_id=item.image_id, language=item.language, condition=item.condition,
                                    first_edition=item.first_edition).item()
    return ref if item.variant_id else ref.model_copy(update={"key": str(item.card_id)})  # a card, but nobody knows which printing


def _product(draft: Draft, products: ProductService, name: str) -> SealedProduct:
    name = " ".join(name.split())[:200]
    known = next((p for p in draft.all("product", SealedProduct).values() if p.name.lower() == name.lower()), None)
    if known is None:
        known = products.complete(ProductInput(name=name, type=type_from_text(name)))
        draft.put("product", known.id, known)
    return known


def item_ref(draft: Draft, products: ProductService, item: PurchaseItem, old: Optional[Transaction]) -> ItemRef:
    if item.kind == "card":
        return card_ref(item)
    for line in old.lines if old else ():  # the product may have another name by now
        if line.item and line.item.kind != "card" and _item(line, old.currency, None).product_name == item.product_name:
            return line.item.model_copy(update={"facets": {"language": item.language} if item.language else {}})
    return _product(draft, products, item.product_name or "").item(item.language)


def _amounts(order: PurchaseOrderInput) -> List[Optional[int]]:
    """A price of 0 means that nobody knew it, unless the stated total shows that the item was free."""
    cents = [to_minor(item.unit_price, order.currency, item.quantity) for item in order.items]
    whole = sum(cents) + to_minor(order.shipping, order.currency) + to_minor(order.fees, order.currency)
    free = order.total is not None and to_minor(order.total, order.currency) == whole
    return [amount if item.unit_price or free else None for amount, item in zip(cents, order.items)]


def _match(refs: List[ItemRef], old: Optional[Transaction]) -> List[Optional[Line]]:
    """The existing line of each item, so that a corrected order keeps its copies and what became of them."""
    free = [line for line in old.lines if _shown(line)] if old else []
    found: List[Optional[Line]] = [None] * len(refs)
    for exact in (True, False):
        for index, ref in enumerate(refs):
            if found[index] is None:
                line = next((l for l in free if l.item and l.item.same_item(ref) and (not exact or l.item.facets == ref.facets)), None)
                if line is not None:
                    found[index] = line
                    free.remove(line)
    return found


def write(draft: Draft, products: ProductService, order: PurchaseOrder, record: Optional[OrderRecord],
          old: Optional[Transaction]) -> Tuple[OrderRecord, Optional[Transaction]]:
    """Put an order into the ledger, new or corrected."""
    tx = None
    notes: Dict[str, LineNote] = {}
    if order.status == "active" and order.order_date and order.items:
        refs = [item_ref(draft, products, item, old) for item in order.items]
        same_currency = old is not None and old.currency == order.currency
        rows = []
        for index, (item, ref, amount, line) in enumerate(zip(order.items, refs, _amounts(order), _match(refs, old))):
            if line is not None and same_currency and line.quantity == item.quantity and line.amount is not None \
                    and unit_price(line, order.currency, record) == item.unit_price:
                amount = line.amount  # not touched: the exact sum stays, also where it does not divide evenly
            rows.append(LineInput(id=line.id if line else None, item=ref, quantity=item.quantity, link=line.link if line else {},
                                  label=line.label if line else "",
                                  amount=None if amount is None else _text(amount, order.currency)))
        if same_currency:  # lines the old form cannot show stay as they are
            rows += [LineInput(id=line.id, item=line.item, quantity=line.quantity, label=line.label, link=line.link, reason=line.reason,
                               amount=None if line.amount is None else _text(line.amount, order.currency)) for line in old.lines if not _shown(line)]
        # The old form shows no discounts and counts other costs as shipping; they stay when it is sent back.
        shipping = to_minor(order.shipping, order.currency)
        keep: List[Extra] = [e for e in old.extras if e.amount < 0] if old and same_currency else []
        others = [e for e in old.extras if e.kind == "other" and e.amount > 0] if old and same_currency else []
        if sum(e.amount for e in others) <= shipping:
            keep += others
            shipping -= sum(e.amount for e in others)
        extras = [ExtraInput(kind=kind, amount=_text(cents, order.currency)) for kind, cents in (
            ("shipping", shipping), ("fee", to_minor(order.fees, order.currency))) if cents > 0]
        extras += [ExtraInput(kind=e.kind, amount=_text(e.amount, order.currency), note=e.note, date=e.date) for e in keep]
        tx = products.ledger.prepare(draft, TransactionInput(
            type="buy", date=order.order_date, currency=order.currency, lines=rows, extras=extras, reference=order.external_order_id,
            counterparty=order.seller or "", note=order.notes,
            platform=order.platform if old is None or platform_of(old) != order.platform else old.platform), old=old, allow_duplicate=True)
        if old is None:
            tx.id = order.id
        draft.put_transaction(tx)
        if old is None and order.created_at:
            tx.created_at = order.created_at
        notes = {line.id: LineNote(index=n, key=line.item.key, quantity=line.quantity, amount=line.amount)
                 for n, line in enumerate(tx.lines[:len(order.items)]) if line.item}
    elif old is not None:
        draft.remove("tx", old.id)
    saved = OrderRecord(
        id=order.id, state=order.status, transaction_id=tx.id if tx else None, source=order.source, import_fingerprint=order.import_fingerprint,
        attachments=order.attachments, created_at=order.created_at, updated_at=order.updated_at, lines=notes,
        entered=PurchaseOrderInput(**{name: getattr(order, name) for name in PurchaseOrderInput.model_fields}).model_dump(mode="json"),
        total_of=tx_total(tx) if tx else None)
    draft.put(KIND, order.id, saved)
    return saved, tx


# --------------------------------------------------------------------------- transaction -> order


def platform_of(tx: Transaction) -> str:
    return tx.platform if tx.platform in PLATFORMS else "other"


def _shown(line: Line) -> bool:
    return line.item is not None and line.quantity > 0


def shown_lines(tx: Optional[Transaction]) -> List[Line]:
    """The lines behind the items of :func:`show`, in the same order."""
    return [line for line in tx.lines if _shown(line)] if tx else []


def stated(record: Optional[OrderRecord], tx: Optional[Transaction]) -> Optional[float]:
    """The total somebody entered, as long as the money behind it was not changed in the ledger."""
    if record is None or not record.entered or (tx is not None and record.total_of != tx_total(tx)):
        return None
    return record.entered.get("total")


def _entered_item(record: Optional[OrderRecord], line: Line) -> Optional[PurchaseItem]:
    note = record.lines.get(line.id) if record and record.entered else None
    if note is None or line.item is None or note.key != line.item.key:
        return None
    return PurchaseItem(**record.entered["items"][note.index])


def _noted_facets(record: OrderRecord, line: Line, entered: PurchaseItem) -> Dict[str, str]:
    noted = record.lines[line.id].facets
    return card_ref(entered).facets if noted is None else noted


def unit_price(line: Line, currency: str, record: Optional[OrderRecord]) -> float:
    note, entered = record.lines.get(line.id) if record else None, _entered_item(record, line)
    if entered is not None and (note.quantity, note.amount) == (line.quantity, line.amount):
        return entered.unit_price
    return 0.0 if not line.amount or not line.quantity else round(to_float(line.amount, currency) / line.quantity, 4)


def _item(line: Line, currency: str, record: Optional[OrderRecord]) -> PurchaseItem:
    ref, facets = line.item, line.item.facets
    price = unit_price(line, currency, record)
    entered = _entered_item(record, line)
    edition = {"1st": True, "unlimited": False}.get(facets.get("edition", ""))
    if entered is not None:
        changed: Dict[str, Any] = {"quantity": line.quantity, "unit_price": price}
        if entered.kind == "card" and _noted_facets(record, line, entered) != facets:  # corrected in the ledger since
            changed.update(language=facets.get("language"), condition=facets.get("condition"), first_edition=edition)
        return entered.model_copy(update=changed)
    common = dict(quantity=line.quantity, unit_price=price, language=facets.get("language"), added_to_collection=False)
    card_id, _, variant_id = ref.key.partition("/")
    if ref.kind != "card" or not card_id.isdigit():
        return PurchaseItem.model_construct(kind="sealed", product_name=ref.label or line.label or ref.key, **common)
    return PurchaseItem.model_construct(kind="card", card_id=int(card_id), variant_id=variant_id or None, set_code=ref.info.get("set_code"),
                        rarity=ref.info.get("rarity"), image_id=ref.info.get("image_id"), condition=facets.get("condition"), first_edition=edition,
                        card_name=ref.label.removesuffix(f" {ref.info.get('set_code')}"), **common)


def show(record: Optional[OrderRecord], tx: Optional[Transaction]) -> Optional[PurchaseOrder]:
    """The order in the old form; ``None`` if there is nothing to show."""
    if record is not None and (record.state in ("deleted", "same") or (record.transaction_id and tx is None)):
        return None
    if record is not None and tx is None:
        return PurchaseOrder(**record.entered, id=record.id, source=record.source, status=record.state, attachments=record.attachments,
                             import_fingerprint=record.import_fingerprint, created_at=record.created_at, updated_at=record.updated_at)
    entered = record.entered if record and record.entered else {}
    currency = tx.currency
    shipping = sum(e.amount for e in tx.extras if e.kind != "fee" and e.amount > 0)
    fees = sum(e.amount for e in tx.extras if e.kind == "fee")
    order = PurchaseOrder.model_construct(
        platform=platform_of(tx), external_order_id=tx.reference, seller=tx.counterparty or None, order_date=tx.date,
        received_date=entered.get("received_date"), currency=currency, shipping=to_float(shipping, currency), fees=to_float(fees, currency),
        items=[_item(line, currency, record) for line in tx.lines if _shown(line)], total=stated(record, tx), notes=tx.note,
        id=record.id if record else tx.id, source=record.source if record else "ledger", status="active",
        attachments=list(record.attachments) if record else [], import_fingerprint=record.import_fingerprint if record else None,
        created_at=record.created_at if record else tx.created_at, updated_at=tx.updated_at if record is None else record.updated_at if tx.revision == 1 else max(tx.updated_at, record.updated_at))
    if order.total is None and to_minor(order.computed_total(), currency) != tx_total(tx):  # discounts, uneven prices per copy
        order.total = to_float(max(tx_total(tx), 0), currency)
    return order


def release(draft: Draft, order: Transaction) -> None:
    """Before an order goes: its sold copies stay sold, at an unknown cost. What was reported missing, lost or refunded of
    it goes with it. Opened copies cannot be let go; the ledger refuses then."""
    def ours(source: Source) -> bool:
        return source.lot.partition(":")[0] == order.id

    for tx in draft.transactions().values():
        if tx.type not in ("sell", "adjust") or not any(ours(source) for line in tx.lines for source in line.sources):
            continue
        tx = tx.model_copy(deep=True)
        for line in tx.lines:
            gone = [source for source in line.sources if ours(source)]
            if not gone:
                continue
            line.sources = [source for source in line.sources if not ours(source)]
            copies = sum(source.quantity for source in gone)
            if tx.type == "sell":
                line.unknown_quantity += copies
            else:
                line.quantity = 0 if not line.sources else line.quantity - copies
        kept = [line for line in tx.lines if tx.type == "sell" or line.quantity or line.sources]
        if kept:
            tx.lines = kept
            draft.put_transaction(tx)
        else:
            draft.remove("tx", tx.id)


class Orders(NamedTuple):
    """Every order there is, by id, and the records behind them."""

    shown: Dict[str, PurchaseOrder]
    records: Dict[str, OrderRecord]
    transactions: Dict[str, Transaction]

    def parts(self, order_id: str) -> Tuple[Optional[OrderRecord], Optional[Transaction]]:
        record = self.records.get(order_id)
        return record, self.transactions.get(record.transaction_id or "" if record else order_id)


Shown = Dict[str, Tuple[Optional[OrderRecord], Optional[Transaction], Optional[PurchaseOrder]]]


def read(records: Mapping[str, OrderRecord], transactions: Mapping[str, Transaction], old: Mapping[str, PurchaseOrder],
         before: Optional[Shown] = None) -> Orders:
    """``old``: orders of the old file. They count until they are moved. ``before``: what an earlier call made; an order whose
    records are still the same objects is taken from there, so the caller must not change it."""
    def shown_as(record: Optional[OrderRecord], tx: Optional[Transaction]) -> Optional[PurchaseOrder]:
        if before is None:
            return show(record, tx)
        key = record.id if record else tx.id
        known = before.get(key)
        if known is None or known[0] is not record or known[1] is not tx:
            known = before[key] = (record, tx, show(record, tx))
        return known[2]

    shown: Dict[str, PurchaseOrder] = {}
    claimed = set()
    for record in records.values():
        order = shown_as(record, transactions.get(record.transaction_id or ""))
        if order is not None:
            shown[order.id] = order
            claimed.add(record.transaction_id)
    for tx in transactions.values():
        if tx.type == "buy" and tx.id not in claimed:
            shown[tx.id] = shown_as(None, tx)
    shown.update({i: order for i, order in old.items() if i not in records})
    return Orders(shown, dict(records), dict(transactions))


# --------------------------------------------------------------------------- moving the old orders


@dataclass
class MoveRow:
    order: PurchaseOrder
    action: Literal["move", "note", "linked", "there"]
    copies: int = 0
    without_price: int = 0
    old_total: int = 0
    new_total: int = 0
    new_currency: str = "EUR"  # the ledger can have the order in another one than the old list
    reasons: List[str] = field(default_factory=list)  # what the owner may want to look at

    @property
    def difference(self) -> Optional[int]:
        return self.new_total - self.old_total if self.new_currency == self.order.currency else None


@dataclass
class NotOwned:
    item: ItemRef
    copies: int


@dataclass
class MovePlan:
    rows: List[MoveRow]
    moved_before: int
    new_products: List[str]
    not_owned: List[NotOwned]
    totals: Dict[str, Tuple[int, int]]  # {currency: (old list, ledger)}; each purchase of the ledger once
    token: str


def move_old(draft: Draft, products: ProductService, old: Mapping[str, PurchaseOrder],
             owned: Callable[[], Iterable[Tuple[ItemRef, int]]]) -> MovePlan:
    """Write every old order into ``draft`` that was not moved yet, and say what that means."""
    records = draft.all(KIND, OrderRecord)
    before = draft.transactions()
    known_products = set(draft.all("product", SealedProduct))
    by_reference: Dict[Tuple[str, str], List[Transaction]] = defaultdict(list)
    for tx in before.values():
        if tx.type == "buy" and tx.reference:
            by_reference[platform_of(tx), tx.reference.strip()].append(tx)
    without_cost = _sold_without_cost(draft)
    counted = set()  # purchases of the ledger that are in the totals
    claimed = {r.transaction_id for r in records.values() if r.transaction_id}
    numbers: Dict[Tuple[str, ...], int] = defaultdict(int)
    todo = [order for i, order in old.items() if i not in records]
    for order in todo:
        if order.external_order_id and order.status == "active":
            numbers[_number(order)] += 1
    rows = []
    for order in sorted(todo, key=lambda o: (o.order_date or "", o.created_at, o.id)):
        row = MoveRow(order, "move", old_total=0 if order.status == "undone" else stated_total(order), new_currency=order.currency)
        rows.append(row)
        number = _number(order)
        same = by_reference.get(number[:2], []) if number[1] and order.status == "active" else []
        there = next((tx for tx in same if _same_shop(tx, order)), None)
        if there is not None:
            row.new_currency = there.currency
            row.reasons.append("The ledger has this order number already; it is not entered a second time.")
            if there.id in counted:
                row.reasons.append("Its amount is counted once, with the other order of this number.")
            else:
                counted.add(there.id)
                row.new_total = tx_total(there)
            if there.currency != order.currency:
                row.reasons.append(f"The ledger has it in {there.currency}, the old list in {order.currency}.")
            if order.order_date and there.date != order.order_date:
                row.reasons.append(f"The date differs: {there.date} in the ledger, {order.order_date} in the old list. The one in the ledger counts.")
            lines, equal = _lines_of(there, order)
            if not equal:
                row.reasons.append("The articles differ. Those of the ledger count; only equal ones keep their link to the collection.")
            first = there.id not in claimed
            row.action = "linked" if first else "there"
            claimed.add(there.id)
            if first and order.notes and order.notes not in there.note:
                noted = there.model_copy(deep=True)
                noted.note = f"{there.note}\n{order.notes}".strip()[:5000]
                draft.put_transaction(noted)
            draft.put(KIND, order.id, OrderRecord(
                id=order.id, state="active" if first else "same", transaction_id=there.id, source=order.source,
                entered=_entered(order) if first else None, lines=lines if first else {},
                import_fingerprint=order.import_fingerprint, attachments=order.attachments, created_at=order.created_at, updated_at=order.updated_at))
        else:
            _move_one(draft, products, order, row, without_cost)
            if same and row.action == "move":
                row.reasons.append("The ledger has a purchase with this number from another shop, or one of the two names none. If it is the same order, delete one of them.")
            if number[1] and numbers[number] > 1:
                row.reasons.append("The old list has this order number more than once; if it is the same order, delete one of them.")
        if row.difference and not (there is not None and not row.new_total):
            row.reasons.append(_difference(row))
    draft.warnings.clear()  # said per order above
    new = [p.name for i, p in draft.all("product", SealedProduct).items() if i not in known_products]
    totals: Dict[str, Tuple[int, int]] = defaultdict(lambda: (0, 0))
    for row in rows:
        for currency, change in ((row.order.currency, (row.old_total, 0)), (row.new_currency, (0, row.new_total))):
            totals[currency] = totals[currency][0] + change[0], totals[currency][1] + change[1]
    moved_before, not_owned = len([i for i in old if i in records]), _not_owned(draft, before, owned()) if rows else []
    # Everything the owner is shown, so that nothing else happens than what was seen.
    token = fingerprint([[[r.order.model_dump(mode="json"), r.action, r.copies, r.without_price, r.new_total, r.new_currency, r.reasons] for r in rows],
                         moved_before, sorted(new), [[n.item.key, n.item.label, n.copies] for n in not_owned], sorted(totals.items())])
    return MovePlan(rows, moved_before, new, not_owned, dict(totals), token)


def _number(order: PurchaseOrder) -> Tuple[str, ...]:
    """Every shop without a form of its own is "other", so there the seller is part of the number."""
    return order.platform, (order.external_order_id or "").strip(), *([_name(order.seller)] if order.platform == "other" else [])


def _name(text: Optional[str]) -> str:
    return " ".join((text or "").split()).casefold()


def _same_shop(tx: Transaction, order: PurchaseOrder) -> bool:
    if order.platform != "other":
        return True
    names = {_name(tx.counterparty), *([_name(tx.platform)] if tx.platform != "other" else [])} - {""}
    if names and _name(order.seller):
        return _name(order.seller) in names
    return not names and not order.seller and tx.date == order.order_date and _lines_of(tx, order)[1]  # nobody named a shop


def _entered(order: PurchaseOrder) -> Dict[str, Any]:
    return {name: value for name, value in order.model_dump(mode="json").items() if name in PurchaseOrderInput.model_fields}


def _lines_of(tx: Transaction, order: PurchaseOrder) -> Tuple[Dict[str, LineNote], bool]:
    """Which line of the ledger is which article of the old order, and whether they are the same articles."""
    free = [line for line in tx.lines if _shown(line)]
    found: Dict[str, LineNote] = {}
    for index, (item, amount) in enumerate(zip(order.items, _amounts(order))):
        ref = card_ref(item) if item.kind == "card" else None
        line = next((l for l in free if l.quantity == item.quantity and (
            l.item.kind != "card" and _name(l.item.label or l.item.key) == _name(item.product_name) if ref is None else
            l.item.same_item(ref) and all(ref.facets.get(n, value) == value for n, value in l.item.facets.items()))), None)
        if line is None:
            continue
        free.remove(line)
        same = tx.currency == order.currency and line.amount == amount
        found[line.id] = LineNote(index=index, key=line.item.key, quantity=line.quantity if same else 0, amount=line.amount, facets=line.item.facets)
    return found, len(found) == len(order.items) and not [line for line in free if line.item.kind != "accessory"]


def _sold_without_cost(draft: Draft) -> Dict[str, List[Tuple[str, int]]]:
    """{printing: [(day, copies)]} of sales for which the ledger knows no purchase."""
    out: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
    for move in draft.book().movements:
        if move.type == "sell" and move.lot is None:
            out[move.item.identity[2]].append((move.date, move.quantity))
    return out


def _move_one(draft: Draft, products: ProductService, order: PurchaseOrder, row: MoveRow, without_cost: Mapping[str, List[Tuple[str, int]]]) -> None:
    changes = dict(draft.changes)
    try:
        _, tx = write(draft, products, order, None, None)
    except ValueError as exc:  # kept as a note rather than lost
        draft.changes = changes
        draft.put(KIND, order.id, OrderRecord(
            id=order.id, state=order.status, source=order.source, import_fingerprint=order.import_fingerprint, attachments=order.attachments,
            created_at=order.created_at, updated_at=order.updated_at, entered=_entered(order)))
        tx = None
        row.reasons.append(f"It cannot be counted as it is: {exc}")
    if tx is None:
        row.action = "note"
        if order.status == "active" and not row.reasons:
            row.reasons.append("It has no items, so it stays a note without copies." if not order.items else
                               "It has no date, so it stays a note without copies until you enter one.")
        return
    row.copies, row.new_total = sum(line.quantity for line in tx.lines), tx_total(tx)
    row.without_price = sum(line.quantity for line in tx.lines if line.amount is None)
    if row.without_price:
        row.reasons.append(f"No price for {row.without_price} of {row.copies} copies; their cost is unknown, not 0.")
    if tx.currency != "EUR":
        row.reasons.append(f"Paid in {tx.currency}: the cost in EUR is unknown until you enter the exchange rate.")
    nameless = sum(line.quantity for line in tx.lines if line.item.kind == "card" and "/" not in line.item.key)
    if nameless:
        row.reasons.append(f"The printing of {nameless} {'copy' if nameless == 1 else 'copies'} is not known.")
    sold = sum(copies for key in {line.item.identity[2] for line in tx.lines} for day, copies in without_cost.get(key, ()) if day >= tx.date)
    if sold:
        row.reasons.append(f"{sold} sold {'copy' if sold == 1 else 'copies'} of these cards had no known purchase when the sale was recorded. The sale stays "
                           "without a cost until you save it again, and the copies of this order count as still there.")


def _difference(row: MoveRow) -> str:
    old, new = (_text(value, row.order.currency) for value in (row.old_total, row.new_total))
    if row.action == "note":
        return f"Its {old} {row.order.currency} do not count in the results."
    return f"The old list says {old} {row.order.currency} in total, items and shipping add up to {new}."


def _not_owned(draft: Draft, before: Mapping[str, Transaction], owned: Iterable[Tuple[ItemRef, int]]) -> List[NotOwned]:
    """Cards of the moved orders of which the ledger then has more copies than the collections: sold, given away, or
    entered twice. Only said; the ledger does not guess what became of them."""
    there: Dict[str, int] = defaultdict(int)
    for item, quantity in owned:
        there[item.identity[2]] += quantity
    known: Dict[str, int] = defaultdict(int)
    moved: Dict[str, Tuple[ItemRef, int]] = {}
    for lot in draft.book().lots.values():
        if lot.item.kind == "card" and "/" in lot.item.key:
            printing = lot.item.identity[2]
            known[printing] += lot.on_hand
            if lot.transaction_id not in before:
                moved[printing] = (lot.item, moved.get(printing, (lot.item, 0))[1] + lot.on_hand)
    return [NotOwned(item, min(copies, known[key] - there[key])) for key, (item, copies) in sorted(moved.items()) if known[key] > there[key]]
