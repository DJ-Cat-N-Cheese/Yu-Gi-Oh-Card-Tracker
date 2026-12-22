"""Save an import draft: exactly what its preview shows, as one operation (``services/operations.py``).

Collection, ledger (purchase, new products, copies that never came) and the draft itself change
together or not at all, and one undo takes everything back.
"""

from __future__ import annotations

import json
from datetime import date as date_type
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.models import Collection, CollectionEntry, StorageDefinition
from src.core.stack_cost import set_price, take_copies
from src.services.collection_editor import CollectionEditor, remove_entry
from src.services.import_drafts.model import Draft, Row
from src.services.import_drafts.plan import SAVED, UNRESOLVED, Plan, RowPlan, StackKey, normal
from src.services.ledger.model import Source
from src.services.ledger.money import convert, format_amount, split
from src.services.ledger.service import ExtraInput, LedgerService, LineInput, Outcome, TransactionInput
from src.services.ledger.service import Draft as LedgerDraft
from src.services.sealed.products import ProductService

BOUGHT = ("card", "sealed", "accessory")
LOST = ("missing", "not_sent", "cancelled")


def included(plan: Plan) -> List[RowPlan]:
    """The rows a purchase consists of, also those of which nothing arrived."""
    return [p for p in plan.rows if not p.row.excluded and p.row.kind in BOUGHT and p.status not in UNRESOLVED]


# --------------------------------------------------------------------------- collection


def change_collection(collection: Collection, draft: Draft, plan: Plan) -> None:
    """Do in memory what the plan says about cards and storages."""
    known = {s.name for s in collection.storage_definitions}
    given = {p.row.storage: p.row for p in plan.rows if p.row.kind == "storage"}
    for name in plan.new_storages:
        if name not in known:
            collection.storage_definitions.append(_storage(name, given.get(name)))
    rows = [p for p in plan.rows if p.row.kind == "card" and p.row.printing is not None and not p.row.excluded
            and p.status not in UNRESOLVED]
    mode = draft.options.mode
    if mode == "add":
        if draft.options.arrived:
            _add(collection, draft, [(p, p.row.arrived) for p in rows if p.status in SAVED])
        return
    stacks = _entries(collection)
    if mode == "prices_only":
        for plan_row in rows:
            if plan_row.status in SAVED:
                for _card, _variant, entry in stacks.get(_key(plan_row), ()):
                    price, market = _money(draft, plan_row.row)
                    if "price" in plan_row.sets and price is not None:
                        set_price(entry, price)
                    if "market" in plan_row.sets and market is not None:
                        entry.market_value = market
                    if "date" in plan_row.sets and (draft.options.overwrite_prices or not entry.purchase_date):
                        entry.purchase_date = plan_row.row.purchase_date or draft.order.date
        return
    wanted: Dict[StackKey, int] = {}
    if mode == "subtract":
        for plan_row in rows:
            if plan_row.status in SAVED:
                key = _key(plan_row)
                held = sum(entry.quantity for _c, _v, entry in stacks.get(key, ()))
                wanted[key] = wanted.get(key, held) - plan_row.row.arrived
    else:  # replace: whatever no row names goes
        wanted = {key: 0 for key in stacks}
        for plan_row in rows:
            wanted[_key(plan_row)] = plan_row.after or 0
    more: List[Tuple[RowPlan, int]] = []
    for key, count in wanted.items():
        held = sum(entry.quantity for _c, _v, entry in stacks.get(key, ()))
        if count < held:
            _take(collection, stacks[key], held - count)
        missing = count - held
        for plan_row in reversed([p for p in rows if _key(p) == key] if missing > 0 else ()):
            part = min(missing, plan_row.row.arrived)
            more.append((plan_row, part))
            missing -= part
    _add(collection, draft, more)


def _key(plan_row: RowPlan) -> StackKey:
    p, row = plan_row.row.printing, plan_row.row
    return p.card_id, p.variant_id, row.condition or "Near Mint", row.language or "EN", row.first_edition, plan_row.storage


def _entries(collection: Collection) -> Dict[StackKey, List[Tuple[Any, Any, CollectionEntry]]]:
    out: Dict[StackKey, List[Tuple[Any, Any, CollectionEntry]]] = {}
    for card in collection.cards:
        for variant in card.variants:
            for entry in variant.entries:
                key = (card.card_id, variant.variant_id, entry.condition, entry.language, entry.first_edition,
                       entry.storage_location or None)
                out.setdefault(key, []).append((card, variant, entry))
    return out


def _take(collection: Collection, places: List[Tuple[Any, Any, CollectionEntry]], quantity: int) -> None:
    for card, variant, entry in reversed(places):
        part = min(quantity, entry.quantity)
        take_copies(entry, part)
        quantity -= part
        if entry.quantity == 0:
            remove_entry(variant, entry)
            CollectionEditor.drop_empty(collection, card.card_id)
        if not quantity:
            return


def _add(collection: Collection, draft: Draft, rows: List[Tuple[RowPlan, int]]) -> None:
    cards = {card.card_id: card for card in collection.cards}
    for plan_row, quantity in rows:
        row, p = plan_row.row, plan_row.row.printing
        if quantity < 1:
            continue
        price, market = _money(draft, row)
        # The editor looks through the whole collection for each card; it only needs this one.
        only = Collection(name=collection.name, cards=[])
        only.cards = [cards[p.card_id]] if p.card_id in cards else []
        CollectionEditor.apply_change(
            only, SimpleNamespace(id=p.card_id, name=p.name or row.name or "Unknown Card"), p.set_code, p.rarity,  # type: ignore[arg-type]
            row.language or "EN", quantity, row.condition or "Near Mint", row.first_edition, image_id=p.image_id,
            variant_id=p.variant_id, mode="ADD", storage_location=plan_row.storage, purchase_price=price, market_value=market,
            purchase_date=row.purchase_date or (draft.order.date if draft.options.record_purchase else None))
        if p.card_id not in cards:
            cards[p.card_id] = only.cards[0]
            collection.cards.append(only.cards[0])


def _money(draft: Draft, row: Row) -> Tuple[Optional[float], Optional[float]]:
    """(price paid, market value) of one copy in EUR; ``None`` if it is not known. Shipping is in the ledger only."""
    order = draft.order

    def eur(minor: Optional[int]) -> Optional[float]:
        cents = None if minor is None else convert(minor * 100, order.currency, order.fx_rate)  # two more digits
        return None if cents is None else cents / 10_000

    return eur(row.unit_amount), eur(row.market_amount)


def _storage(name: str, row: Optional[Row]) -> StorageDefinition:
    if row is not None:
        try:
            return StorageDefinition(**{**json.loads(row.source_text), "name": name})
        except (ValueError, TypeError):  # the text was cut because it is very long
            pass
    return StorageDefinition(name=name)


# --------------------------------------------------------------------------- ledger


def ledger_change(draft: Draft, plan: Plan, ledger: LedgerService,
                  products: ProductService) -> Optional[Callable[[str], Outcome]]:
    """The one ledger entry of this import; ``None`` if it has nothing for the ledger."""
    order, options = draft.order, draft.options
    sealed = [p for p in plan.rows if p.row.kind == "sealed" and p.status in SAVED]
    if not options.record_purchase and not (sealed and options.arrived):
        return None

    def amount(minor: Optional[int]) -> Optional[str]:
        return format_amount(minor, order.currency)

    def change(book: LedgerDraft) -> Dict[str, Any]:
        created: Dict[str, Any] = {}

        def item(p: RowPlan) -> Any:
            if p.row.kind != "sealed" or p.product is not None:
                return p.item
            name = normal(p.row.new_product.name)
            if name not in created:
                product = products.complete(p.row.new_product)
                products._check(book, product)
                book.put("product", product.id, product)
                created[name] = product
            return created[name].item(p.row.language)

        if not options.record_purchase:  # sealed products you have, without an order
            tx = ledger.prepare(book, TransactionInput(
                type="adjust", date=order.date or date_type.today().isoformat(), currency=order.currency, fx_rate=order.fx_rate,
                note=f"Import {draft.filename or draft.id}", lines=[
                    LineInput(item=item(p), quantity=p.row.arrived, reason="opening_balance", amount=amount(
                        None if p.row.unit_amount is None else p.row.unit_amount * p.row.arrived)) for p in sealed]))
            book.put_transaction(tx)
            return {"transaction_id": tx.id, "products": [p.id for p in created.values()]}

        rows = included(plan)
        head = dict(date=order.date, currency=order.currency, fx_rate=order.fx_rate, platform=order.platform,
                    counterparty=order.seller)
        buy = ledger.prepare(book, TransactionInput(type="buy", reference=order.reference, extras=_extras(draft, plan, amount), lines=[
            LineInput(item=item(p), quantity=p.row.quantity, amount=amount(p.row.line_amount),
                      expected=0 if options.arrived or p.row.kind == "accessory" else p.row.quantity,
                      link={"import": draft.id, "row": str(p.row.id)}) for p in rows], **head))
        book.put_transaction(buy)
        lost = []
        for p, line in zip(rows, buy.lines):
            lot, row = f"{buy.id}:{line.id}", p.row
            reasons = [(reason, getattr(row, reason)) for reason in LOST if getattr(row, reason)]
            if not reasons:
                if row.refunded:
                    lost.append(LineInput(item=line.item, quantity=0, reason="refund", amount=amount(row.refunded),
                                          sources=[Source(lot=lot, quantity=0)]))
                continue
            parts = split(row.refunded, [count for _, count in reasons]) if row.refunded else [None] * len(reasons)
            lost += [LineInput(item=line.item, quantity=count, reason=reason, amount=amount(part), sources=[Source(lot=lot, quantity=count)])
                     for (reason, count), part in zip(reasons, parts)]
        out = {"transaction_id": buy.id, "products": [p.id for p in created.values()]}
        if lost:
            gone = book.put_transaction(ledger.prepare(book, TransactionInput(type="adjust", lines=lost, **head)))
            out["not_received_id"] = gone.id
        return out

    return lambda key: ledger.run("import", change, summary=summary(draft, plan), request_id=key, action="create")


def _extras(draft: Draft, plan: Plan, amount: Callable[[Optional[int]], Optional[str]]) -> List[ExtraInput]:
    """Shipping and fees without the share of the rows that were left out, so the preview's costs come out."""
    order = draft.order
    total = order.shipping + order.fees - sum(p.extras or 0 for p in plan.rows if p.row.excluded)
    parts = split(total, [order.shipping, order.fees]) if total else [0, 0]
    return [ExtraInput(kind=kind, amount=amount(part)) for kind, part in zip(("shipping", "fee"), parts) if part]


# --------------------------------------------------------------------------- the whole


def saved_rows(plan: Plan) -> List[int]:
    bought = {p.row.id for p in included(plan)} if plan.saves.purchase else set()
    return [p.row.id for p in plan.rows if p.status in SAVED or p.row.id in bought]


def summary(draft: Draft, plan: Plan) -> str:
    saves, parts = plan.saves, []
    for count, one, many in ((saves.cards, "card", "cards"), (saves.sealed, "sealed product", "sealed products"),
                             (saves.expected, "ordered copy", "ordered copies"), (saves.prices, "price", "prices")):
        if count:
            parts.append(f"{count} {one if count == 1 else many}")
    if saves.removed:
        parts.append(f"{saves.removed} removed")
    source = f"order {draft.order.reference}" if draft.options.record_purchase and draft.order.reference else \
        draft.filename or "pasted list"
    return f"Imported {source}: {', '.join(parts) or 'no cards'}"
