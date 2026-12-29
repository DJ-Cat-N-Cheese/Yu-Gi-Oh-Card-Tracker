"""Save an import draft: exactly what its preview shows, as one operation (``services/operations.py``).

Collection, ledger (purchase, new products, copies that never came) and the draft itself change
together or not at all, and one undo takes everything back.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date as date_type
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition, language_key, meant_first
from src.core.stack_cost import take_copies
from src.services.changed_orders import Changed, OrderChanges, later_entry, money_back, money_back_for_all, tip_note
from src.services.collection_editor import CollectionEditor, remove_entry
from src.services.import_drafts.model import Draft, Ordered, Row
from src.services.import_drafts.plan import SAVED, UNRESOLVED, Plan, RowPlan, card_input, definition_of, normal
from src.services.import_drafts.stacks import StackKey, bought_on, entry_of, slot
from src.services.ledger.model import ItemRef, Source, Transaction
from src.services.ledger.money import format_amount, split
from src.services.ledger.service import ORDER_CHANGES, ORDER_TIMES, ExtraInput, LedgerService, LineInput, Outcome, TransactionInput
from src.services.ledger.service import Draft as LedgerDraft
from src.services.order_times import OrderTimes
from src.services.sealed.products import ProductService
from src.services.sealed.yugioh import GAME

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
            row = given.get(name)
            collection.storage_definitions.append(row and definition_of(row) or StorageDefinition(name=name))
    for plan_row in plan.rows:
        if plan_row.row.kind == "storage" and plan_row.status == "changes":
            collection.storage_definitions = [definition_of(plan_row.row) or old if old.name == plan_row.row.storage else old
                                              for old in collection.storage_definitions]
    rows = [p for p in plan.rows if p.row.kind == "card" and p.row.printing is not None and not p.row.excluded
            and p.status not in UNRESOLVED]
    mode = draft.options.mode
    stacks = _entries(collection)
    if mode in ("add", "prices_only"):  # first the copies that are there, so that what is added does not count among them
        for key, wanted in plan.stacks.items():
            _become(collection, stacks[key], wanted)
        _add(collection, draft, [replace(p, row=p.row.part(p.added, p.there)) for p in rows if p.status in SAVED and p.added])
        return
    if mode == "subtract":
        for plan_row in rows:
            if plan_row.status in SAVED:
                _take(collection, stacks[_key(plan_row)], plan_row.row.language or "EN", plan_row.row.arrived)
        return
    printings = {(p.row.printing.card_id, p.row.printing.variant_id): p.row for p in rows if p.row.printing is not None}
    for key, places in stacks.items():
        if key in plan.stacks:
            _become(collection, places, plan.stacks[key])
        elif mode == "replace":  # whatever no row names goes
            _become(collection, places, [])
    for key, entries in plan.stacks.items():
        if key not in stacks and entries:
            _variant(collection, printings[key[:2]]).entries.extend(entry.model_copy() for entry in entries)


def _become(collection: Collection, places: List[Tuple[Any, Any, CollectionEntry]], wanted: List[CollectionEntry]) -> None:
    """Make the entries of a stack the wanted ones. What lies in the same slot stays the same entry, with its links."""
    card, variant, _ = places[0]
    left = list(wanted)
    for _card, _same_variant, entry in places:
        there = next((one for one in left if slot(one) == slot(entry)), None)
        if there is None:
            remove_entry(variant, entry)
            continue
        left.remove(there)
        for name, value in there.model_dump().items():
            if getattr(entry, name) != value:
                setattr(entry, name, value)
    variant.entries.extend(entry.model_copy() for entry in left)
    CollectionEditor.drop_empty(collection, card.card_id)


def _variant(collection: Collection, row: Row) -> CollectionVariant:
    """The printing of a row in the collection, with its card."""
    p = row.printing
    card = next((card for card in collection.cards if card.card_id == p.card_id), None)
    if card is None:
        card = CollectionCard(card_id=p.card_id, name=p.name or row.name or "Unknown Card", variants=[])
        collection.cards.append(card)
    variant = next((one for one in card.variants if one.variant_id == p.variant_id), None)
    if variant is None:
        variant = CollectionVariant(variant_id=p.variant_id, set_code=p.set_code, rarity=p.rarity, image_id=p.image_id, entries=[])
        card.variants.append(variant)
    return variant


def _key(plan_row: RowPlan) -> StackKey:
    p, row = plan_row.row.printing, plan_row.row
    return p.card_id, p.variant_id, row.condition or "Near Mint", language_key(row.language or "EN"), row.first_edition, plan_row.storage


def _entries(collection: Collection) -> Dict[StackKey, List[Tuple[Any, Any, CollectionEntry]]]:
    out: Dict[StackKey, List[Tuple[Any, Any, CollectionEntry]]] = {}
    for card in collection.cards:
        for variant in card.variants:
            for entry in variant.entries:
                key = (card.card_id, variant.variant_id, entry.condition, language_key(entry.language), entry.first_edition,
                       entry.storage_location or None)
                out.setdefault(key, []).append((card, variant, entry))
    return out


def _take(collection: Collection, places: List[Tuple[Any, Any, CollectionEntry]], language: str, quantity: int) -> None:
    for card, variant, entry in meant_first(reversed(places), language, lambda place: place[2].language):
        part = min(quantity, entry.quantity)
        take_copies(entry, part)
        quantity -= part
        if entry.quantity == 0:
            remove_entry(variant, entry)
            CollectionEditor.drop_empty(collection, card.card_id)
        if not quantity:
            return


def _add(collection: Collection, draft: Draft, rows: List[RowPlan]) -> None:
    cards = {card.card_id: card for card in collection.cards}
    for plan_row in rows:
        row, p = plan_row.row, plan_row.row.printing
        if row.arrived < 1:
            continue
        new = entry_of(draft, row, plan_row.storage)
        # The editor looks through the whole collection for each card; it only needs this one.
        only = Collection(name=collection.name, cards=[])
        only.cards = [cards[p.card_id]] if p.card_id in cards else []
        CollectionEditor.apply_change(
            only, SimpleNamespace(id=p.card_id, name=p.name or row.name or "Unknown Card"), p.set_code, p.rarity,  # type: ignore[arg-type]
            new.language, new.quantity, new.condition, new.first_edition, image_id=p.image_id, variant_id=p.variant_id, mode="ADD",
            storage_location=new.storage_location, purchase_price=new.purchase_price, priced_quantity=new.priced_quantity,
            market_value=new.market_value, purchase_date=bought_on(draft, row), storage_position=new.storage_position)
        if p.card_id not in cards:
            cards[p.card_id] = only.cards[0]
            collection.cards.append(only.cards[0])
        for _card, _variant_there, entry in _entries(only).get(_key(plan_row), ()) if new.scanned_at else ():
            if slot(entry) == slot(new):
                entry.scanned_at = max(filter(None, (entry.scanned_at, new.scanned_at)))


# --------------------------------------------------------------------------- ledger


def ledger_change(draft: Draft, plan: Plan, ledger: LedgerService, products: ProductService, purchase_id: str) -> Optional[Callable[[str], Outcome]]:
    """The one ledger entry of this import; ``None`` if it has nothing for the ledger. A purchase gets the id ``purchase_id``."""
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

        def typed(day: Optional[str]) -> Dict[str, Any]:
            rate = order.typed(order.currency, day)
            return {"fx_rate": rate, "fx_source": "typed"} if rate else {}

        if not options.record_purchase:  # sealed products you have, without an order
            days: Dict[str, List[RowPlan]] = {}  # an entry has one day, and with it one exchange rate
            for p in sealed:
                days.setdefault(p.row.purchase_date or order.date or date_type.today().isoformat(), []).append(p)
            made = [book.put_transaction(ledger.prepare(book, TransactionInput(
                type="adjust", date=day, currency=order.currency, **typed(day),
                note=f"Import {draft.filename or draft.id}", lines=[
                    LineInput(item=item(p), quantity=p.row.arrived, reason="opening_balance", amount=amount(
                        None if p.row.unit_amount is None else p.row.unit_amount * p.row.arrived)) for p in rows_of_day])))
                for day, rows_of_day in sorted(days.items())]
            return {"transaction_id": made[0].id, "products": [p.id for p in created.values()]}

        rows, collection = included(plan), options.collection

        def link(p: RowPlan) -> Dict[str, str]:
            """Where the row is, and for cards on their way where they go once they arrive."""
            waits = not options.arrived and p.row.kind == "card" and collection
            return {"import": draft.id, "row": str(p.row.id), **({"into": collection, **({"storage": p.storage} if p.storage else {})} if waits else {})}

        head = dict(date=order.date, currency=order.currency, **typed(order.date), platform=order.platform,
                    counterparty=order.seller)
        buy = ledger.prepare(book, TransactionInput(type="buy", reference=order.reference, extras=_extras(draft, plan, amount), lines=[
            LineInput(item=item(p), quantity=p.row.quantity, amount=amount(p.row.line_amount),
                      expected=0 if options.arrived or p.row.kind == "accessory" else p.row.quantity,
                      link=link(p)) for p in rows], **head)).model_copy(update={"id": purchase_id})
        book.put_transaction(buy)
        if order.moments.said():
            book.put(ORDER_TIMES, purchase_id, OrderTimes.at(order.moments, buy.date, None))
        lost: Dict[Tuple[str, str], List[LineInput]] = {}  # by day and note: an entry has one of each
        for p, line in zip(rows, buy.lines):
            gone = lost.setdefault((p.row.refunded_on or order.date, p.row.note if p.row.was is None and not p.row.added else ""), [])
            lot, row = f"{buy.id}:{line.id}", p.row
            reasons = [(reason, getattr(row, reason)) for reason in LOST if getattr(row, reason)]
            if not reasons:
                if row.refunded:
                    gone.append(money_back(buy, line, row.refunded))
                continue
            parts = split(row.refunded, [count for _, count in reasons]) if row.refunded else [None] * len(reasons)
            gone += [LineInput(item=line.item, quantity=count, reason=reason, amount=amount(part), sources=[Source(lot=lot, quantity=count)])
                     for (reason, count), part in zip(reasons, parts)]
        out = {"transaction_id": buy.id, "products": [p.id for p in created.values()]}
        for (day, note), lines in sorted(lost.items()):
            if lines:
                entry = book.put_transaction(ledger.prepare(book, TransactionInput(type="adjust", lines=lines, **later_entry(ledger, buy, day, note))))
                out.setdefault("not_received_id", entry.id)
        for one in order.amounts:
            if one.kind == "refund":
                book.put_transaction(ledger.prepare(book, TransactionInput(
                    type="adjust", lines=money_back_for_all(book, buy, one.amount), **later_entry(ledger, buy, one.date or order.date, one.note))))
        changes = _changes(draft, plan, rows, buy)
        if changes is not None:
            book.put(ORDER_CHANGES, purchase_id, changes)
        return out

    return lambda key: ledger.run("import", change, summary=summary(draft, plan), request_id=key, action="create")


def _extras(draft: Draft, plan: Plan, amount: Callable[[Optional[int]], Optional[str]]) -> List[ExtraInput]:
    """Shipping and fees without the share of the rows that were left out, so the preview's costs come out."""
    order = draft.order
    total = order.shipping + order.fees - sum(p.extras or 0 for p in plan.rows if p.row.excluded)
    parts = split(total, [order.shipping, order.fees]) if total else [0, 0]
    return [ExtraInput(kind=kind, amount=amount(part)) for kind, part in zip(("shipping", "fee"), parts) if part] + [
        ExtraInput(kind="other", amount=amount(one.amount), date=one.date, note=tip_note(one.kind, one.note) or ("Other costs" if one.amount > 0 else "Price reduced")) for one in order.amounts if one.kind != "refund"]


def _changes(draft: Draft, plan: Plan, rows: List[RowPlan], buy: Transaction) -> Optional[OrderChanges]:
    """What had been ordered, for whoever looks at the order later. ``None``: it came as ordered."""
    order = draft.order
    if not order.amounts and not any(p.row.was or p.row.added for p in rows):
        return None
    ordered = [p.row.ordered_amount for p in rows]
    extras = order.shipping + order.fees - sum(p.extras or 0 for p in plan.rows if p.row.excluded)
    out = OrderChanges(original_total=None if None in ordered else sum(ordered) + extras)  # type: ignore[arg-type]
    for p, line in zip(rows, buy.lines):
        row, was = p.row, p.row.was
        if was is not None:
            before = row.model_copy(update={name: getattr(was, name) for name in Ordered.model_fields if name != "replaced"})
            out.changes.append(Changed(kind="replaced" if was.replaced else "changed", line=line.id, date=order.date, quantity=was.quantity,
                                       was=_item_of(before), was_amount=row.ordered_amount, note=row.note))
        elif row.added:
            out.changes.append(Changed(kind="added", line=line.id, date=order.date, quantity=row.quantity, note=row.note))
    return out


def _item_of(row: Row) -> ItemRef:
    """As far as it is known which one it was: the printing of what never came may still be open."""
    if row.kind == "card" and row.printing is not None:
        return card_input(row).item()
    facets = {name: value for name, value in (("language", row.language), ("condition", row.condition if row.kind == "card" else None)) if value}
    return ItemRef(kind=row.kind, game=GAME, key=row.product_id or normal(row.name)[:200] or row.kind, label=row.name or row.source_text[:200], facets=facets)


# --------------------------------------------------------------------------- the whole


def saved_rows(plan: Plan) -> List[int]:
    bought = {p.row.id for p in included(plan)} if plan.saves.purchase else set()
    return [p.row.id for p in plan.rows if p.status in SAVED or p.row.id in bought]


def summary(draft: Draft, plan: Plan) -> str:
    saves, parts = plan.saves, []
    for count, one, many in ((saves.cards, "card", "cards"), (saves.sealed, "sealed product", "sealed products"),
                             (saves.expected, "ordered copy", "ordered copies"), (0 if draft.options.mode == "replace" else saves.prices, "price", "prices")):
        if count:
            parts.append(f"{count} {one if count == 1 else many}")
    if saves.removed:
        parts.append(f"{saves.removed} removed")
    source = f"order {draft.order.reference}" if draft.options.record_purchase and draft.order.reference else \
        draft.filename or "pasted list"
    return f"Imported {source}: {', '.join(parts) or 'no cards'}"
