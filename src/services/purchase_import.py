"""Cardmarket purchase imports and order deletion with cards (#573).

Two modes for a Cardmarket purchase export (PDF or text):

* ``new_cards``: the normal collection import (adds the cards) plus one purchase
  order linked to the new entries, and purchase price points.
* ``backfill``: for cards already in the collection, fill only purchase price,
  purchase date and the order record, and record price points
  (source ``cardmarket-purchase`` at the order date). Quantities and every other
  inventory field stay unchanged; items not in the collection are skipped.

Both run inside one audit batch, so the collection, ledger and price changes
share a correlation id.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import AbstractSet, Any, Dict, List, Optional, Sequence, Tuple

from src.core.models import Collection, CollectionEntry, language_key, held_spelling
from src.core.stack_cost import set_price, take_copies
from src.services import operations
from src.services.cardmarket_parser import CardmarketParser, OrderMeta, parse_order_meta
from src.services.importers.models import ResolvedImportItem
from src.services.changed_orders import OrderChanges
from src.services.ledger.service import ORDER_CHANGES, ConflictError
from src.services.order_copies import DELETE_ORDER, take_out, take_prices_back
from src.services.purchase_orders import shown_lines
from src.services.purchases_service import (
    PurchaseItem,
    PurchaseOrder,
    PurchaseOrderInput,
    PurchasesService,
    order_fingerprint,
)
from src.services.stack_history import (
    Change, Printing, Stack, as_named_now, certain_copies, changes_since, languages_in, only_cards, own_copies_only, refilled, renames, without_undone,
)

MODES = {"new_cards": "New cards", "backfill": "Backfill prices"}
PURCHASE_SOURCE = "cardmarket-purchase"
ORDER_STORE = "purchase_order"


def order_meta_from_upload(content: bytes, filename: str) -> OrderMeta:
    return parse_order_meta(CardmarketParser._extract_text(content, filename))


def is_cardmarket_order(content: Optional[bytes], filename: str) -> bool:
    if not content:
        return False
    lower = (filename or "").lower()
    if lower.endswith(".pdf"):
        return True
    try:
        return "Yugioh Singles:" in content.decode("utf-8", errors="ignore")
    except Exception:
        return False


def _entry_matches(entry: CollectionEntry, item: ResolvedImportItem) -> bool:
    return (entry.condition == item.condition and language_key(entry.language) == language_key(item.language)
            and entry.first_edition == item.first_edition)


def _purchase_items(items: List[ResolvedImportItem], collection_filename: Optional[str],
                    linked: Optional[set] = None, added: bool = True) -> List[PurchaseItem]:
    out = []
    for index, item in enumerate(items):
        out.append(PurchaseItem(
            kind="card", card_id=item.card_id, variant_id=item.variant_id, card_name=item.card_name,
            set_code=item.set_code, rarity=item.rarity, image_id=item.image_id, quantity=max(1, item.quantity),
            unit_price=round(item.purchase_price or 0.0, 4), condition=item.condition, language=item.language,
            first_edition=item.first_edition,
            collection=collection_filename if (linked is None or index in linked) else None,
            storage_location=item.storage_location, source_line=item.source_line or None,
            added_to_collection=added and (linked is None or index in linked),
        ))
    return out


def build_order(meta: OrderMeta, items: List[ResolvedImportItem], collection_filename: Optional[str],
                *, linked: Optional[set] = None, added: bool = True,
                filename: str = "") -> Tuple[PurchaseOrderInput, str]:
    """``linked``: indexes of items linked to the collection (None: all). ``added``: whether
    the import added those cards (new cards) or they were already there (backfill)."""
    purchase_items = _purchase_items(items, collection_filename, linked, added)
    data = PurchaseOrderInput(
        platform="cardmarket", external_order_id=meta.order_id, seller=meta.seller, order_date=meta.order_date,
        currency=meta.currency or "EUR", items=purchase_items, shipping=meta.shipping or 0.0,
        fees=meta.fees or 0.0, total=meta.total,
        notes=f"Imported from {filename}" if filename else "",
    )
    return data, order_fingerprint("cardmarket", meta.seller, meta.order_date, purchase_items)


def price_points(order: PurchaseOrder) -> List[Dict[str, Any]]:
    """One ``cardmarket-purchase`` point per priced card item, at the order date."""
    if not order.order_date:
        return []
    points = []
    for line, item in enumerate(order.items, 1):
        if item.kind != "card" or not item.variant_id or item.unit_price <= 0:
            continue
        points.append({
            "subject": {"kind": "variant", "card_id": item.card_id, "variant_id": item.variant_id},
            "source": PURCHASE_SOURCE if order.platform == "cardmarket" else "purchase",
            "currency": order.currency, "price_type": "purchase", "observed_at": order.order_date,
            "price": item.unit_price, "condition": item.condition, "language": item.language,
            "first_edition": item.first_edition,
            "extra": {"order_id": order.id, "seller": order.seller, "quantity": item.quantity, "line": f"item-{line}"},
        })
    return points


@dataclass
class BackfillPlan:
    rows: List[Dict[str, Any]] = field(default_factory=list)
    matched_items: List[int] = field(default_factory=list)
    entries_changed: int = 0

    @property
    def skipped(self) -> int:
        return sum(1 for r in self.rows if not r["matched"])


def _empty_price(value: Optional[float]) -> bool:
    return not value  # None or 0.0 (the model's default) means "no purchase price"


def _backfill_values(entry: CollectionEntry, item: ResolvedImportItem, order_date: Optional[str],
                     overwrite: bool) -> Tuple[Optional[float], Optional[str]]:
    """New (price, date) for an entry. D2: only empty fields are filled unless ``overwrite``."""
    new_price, new_date = entry.purchase_price, entry.purchase_date
    if item.purchase_price and (overwrite or _empty_price(entry.purchase_price)):
        new_price = item.purchase_price
    if order_date and (overwrite or not entry.purchase_date):
        new_date = order_date
    return new_price, new_date


def plan_backfill(collection: Collection, items: List[ResolvedImportItem], order_date: Optional[str],
                  *, overwrite: bool = False) -> BackfillPlan:
    """What ``backfill`` would change: per item, the matching entries and their old/new price and date.

    By default only empty purchase fields are filled; with ``overwrite`` existing
    values are replaced too (each one is listed old -> new).
    """
    plan = BackfillPlan()
    by_card = {card.card_id: card for card in collection.cards}
    for index, item in enumerate(items):
        row = {"index": index, "card": item.card_name, "set_code": item.set_code, "rarity": item.rarity,
               "condition": item.condition, "language": item.language, "first_edition": item.first_edition,
               "quantity": item.quantity, "unit_price": item.purchase_price, "matched": False, "entries": []}
        card = by_card.get(item.card_id)
        variant = next((v for v in card.variants if v.variant_id == item.variant_id), None) if card else None
        for entry in (variant.entries if variant else []):
            if not _entry_matches(entry, item):
                continue
            new_price, new_date = _backfill_values(entry, item, order_date, overwrite)
            change = {"storage": entry.storage_location, "quantity": entry.quantity,
                      "old_price": entry.purchase_price, "new_price": new_price,
                      "old_date": entry.purchase_date, "new_date": new_date,
                      "price_changes": new_price != entry.purchase_price,
                      "date_changes": new_date != entry.purchase_date,
                      "overwrites": (new_price != entry.purchase_price and not _empty_price(entry.purchase_price))
                      or (new_date != entry.purchase_date and bool(entry.purchase_date))}
            change["changes"] = change["price_changes"] or change["date_changes"]
            if change["changes"]:
                plan.entries_changed += 1
            row["entries"].append(change)
        if row["entries"]:
            row["matched"] = True
            plan.matched_items.append(index)
        plan.rows.append(row)
    return plan


def apply_backfill(collection: Collection, items: List[ResolvedImportItem], order_date: Optional[str],
                   *, overwrite: bool = False) -> int:
    """Fill purchase price/date on matching entries in place; never touches quantities. Returns entries changed."""
    changed = 0
    by_card = {card.card_id: card for card in collection.cards}
    for item in items:
        card = by_card.get(item.card_id)
        variant = next((v for v in card.variants if v.variant_id == item.variant_id), None) if card else None
        for entry in (variant.entries if variant else []):
            if not _entry_matches(entry, item):
                continue
            new_price, new_date = _backfill_values(entry, item, order_date, overwrite)
            if (new_price, new_date) != (entry.purchase_price, entry.purchase_date):
                if new_price != entry.purchase_price:
                    set_price(entry, new_price)
                entry.purchase_date = new_date
                changed += 1
    return changed


def remove_order_cards(collection: Collection, order: PurchaseOrder, collection_filename: str,
                       changes: Sequence[Change] = (), others: AbstractSet[Any] = frozenset()) -> Tuple[int, List[str]]:
    """Remove the cards an order added (linked items of this collection). Returns the cards removed and what stayed.

    Only copies that are certainly of this order: from the storage where it put them, or where the recorded
    ``changes`` since then moved them. The same card anywhere else is another copy and is not touched."""
    items = [i for i in order.items if i.quantity and i.kind == "card" and i.collection == collection_filename and i.added_to_collection]
    relevant = only_cards(changes, {item.card_id for item in items})

    def spelled(item: PurchaseItem) -> PurchaseItem:  # an older file may spell it ``en``: as this printing has it, or had
        held = [entry.language for card in collection.cards if card.card_id == item.card_id
                for variant in card.variants if variant.variant_id == item.variant_id for entry in variant.entries]
        held += languages_in(relevant, (item.card_id, item.variant_id))
        return item.model_copy(update={"language": held_spelling(item.language, held)})

    items = [spelled(item) for item in items]
    added: Dict[Printing, Dict[Stack, int]] = {}
    for item in items:
        stacks, stack = added.setdefault((item.card_id, item.variant_id), {}), _put_at(item)
        stacks[stack] = stacks.get(stack, 0) + item.quantity
    for printing, stacks in added.items():
        unknown = refilled(printing, relevant, set(others))
        added[printing] = certain_copies({stack: n for stack, n in stacks.items() if stack not in unknown}, printing, relevant, set(others))
    removed, notes = 0, []
    for item in items:
        card = next((c for c in collection.cards if c.card_id == item.card_id), None)
        variant = next((v for v in card.variants if v.variant_id == item.variant_id), None) if card else None
        stacks, remaining = added[item.card_id, item.variant_id], item.quantity
        for entry in sorted(variant.entries if variant else (), key=lambda e: _entry_stack(e) != _put_at(item)):
            take = min(entry.quantity, remaining, stacks.get(_entry_stack(entry), 0))
            if take > 0:
                stacks[_entry_stack(entry)] -= take
                take_copies(entry, take, item.unit_price)  # their cost leaves with them
                remaining -= take
        if remaining:
            name = " ".join(part for part in (item.card_name or str(item.card_id), item.set_code) if part)
            notes.append(f"{name}: {remaining} of {item.quantity} copies of this order could not be found for certain, so nothing was taken "
                         "for them. If you still have them, remove them on the card page.")
        removed += item.quantity - remaining
        if variant is not None:
            variant.entries = [e for e in variant.entries if e.quantity > 0]
            card.variants = [v for v in card.variants if v.entries]
            collection.cards = [c for c in collection.cards if c.variants]
    return removed, notes


def _put_at(item: PurchaseItem) -> Stack:
    return item.condition, item.language, item.first_edition, item.storage_location or None, None


def _entry_stack(entry: CollectionEntry) -> Stack:
    return entry.condition, entry.language, entry.first_edition, entry.storage_location or None, entry.storage_position or None


def delete_order_with_cards(service: PurchasesService, order_id: str, *, remove_cards: bool, history: Any,
                            request_id: Optional[str] = None, release_sales: bool = False, restore_prices: bool = False) -> Dict[str, Any]:
    """Delete an order with its price points and, when ``remove_cards``, its linked cards: one operation with one
    undo, which brings back all of it (``POST /undo`` with the ``operation_id``). ``restore_prices``: copies that were there
    before its import cost again what they cost then."""
    said = [text for text, is_said in (("release sales", release_sales), ("restore prices", restore_prices)) if is_said]
    combined, payload = operations.operations, [order_id, *said] if said else order_id
    again = combined.answered(DELETE_ORDER[remove_cards], payload, request_id)
    if again is not None:
        return _deleted(again)
    combined.add_store(ORDER_STORE, lambda data: _order_follows(service, history, data))
    order, unread = service.get_order(order_id), {}

    def files_of(which: PurchaseOrder) -> List[str]:
        return sorted({*(_files_of(service, which) if remove_cards else ()), *(one.file for one in service.prices_given(which.id) if restore_prices)})

    files = files_of(order)
    for filename in files:
        try:
            combined.store.load_collection(filename)
        except (OSError, ValueError) as exc:
            unread[filename] = f"{filename} could not be read, so nothing was changed in it: {exc}"
    files = [filename for filename in files if filename not in unread]

    def prepare(first: Optional[Collection], more: Optional[Dict[str, Collection]] = None) -> operations.Parts:
        service.check_delete(order_id, release_sales)  # copies that were sold or opened: refused before a card is touched
        now = _still_there(service, service.get_order(order_id))
        if files_of(now) != sorted([*files, *unread]):
            raise ConflictError("the order was changed meanwhile; nothing was deleted, try again")
        done = combined.list(limit=1_000_000)
        prices, restored = service.prices_given(now.id), 0
        with_cards = set(_files_of(service, now)) if remove_cards else set()
        removed, warnings = {filename: 0 for filename in unread if filename in with_cards}, list(unread.values())
        tx, shares = service.brought(now.id) if remove_cards else (None, [])
        for filename, collection in {**({files[0]: first} if files else {}), **(more or {})}.items():
            if restore_prices:  # first, while each stack still is what the import made of it
                count, notes = take_prices_back(collection, filename, prices, remove_cards)
                restored += count
                warnings.extend(notes)
            if filename not in with_cards:
                continue
            if shares:
                removed[filename], notes = take_out(collection, filename, tx, shares, done)
                warnings.extend(notes)
                continue
            changes = as_named_now(without_undone(changes_since({filename}, now.created_at), done), renames(done, {filename}))
            removed[filename], notes = remove_order_cards(collection, now, filename, changes, own_copies_only(done))
            warnings.extend(notes)
        points = history.order_points(now.id)
        name = f"order {now.external_order_id or now.id}"
        return operations.Parts(
            {"deleted": order_id, "cards_removed": removed, "kept_cards": not remove_cards, "price_points_removed": len(points),
             "prices_restored": restored, "prices_kept": sum(one.copies for one in prices) - restored, "warnings": warnings},
            f"Deleted {name} and its cards" if sum(removed.values()) else f"Deleted {name}", lambda key: service.delete_order(order_id, key, release_sales=release_sales, keep_stock=not remove_cards),
            [{"store": ORDER_STORE, "data": {"order_id": now.id}}], [{"store": ORDER_STORE, "data": {"order_id": now.id, "restore": points}}],
            history=("purchase", "delete"))

    return _deleted(combined.run(DELETE_ORDER[remove_cards], prepare, collection=files[0] if files else None, more=files[1:], request_id=request_id, payload=payload))


def _still_there(service: PurchasesService, order: PurchaseOrder) -> PurchaseOrder:
    """Without the copies that left the collection when the order was changed, because the seller did not send them."""
    changed = service.ledger.records(ORDER_CHANGES, OrderChanges).get(order.id)
    if changed is None or not changed.taken:
        return order
    lines = shown_lines(service._all().parts(order.id)[1])
    return order.model_copy(update={"items": [item.model_copy(update={"quantity": max(0, item.quantity - changed.taken.get(line.id, 0))})
                                              for item, line in zip(order.items, lines)]})


def _files_of(service: PurchasesService, order: PurchaseOrder) -> List[str]:
    _, shares = service.brought(order.id)
    if shares:
        return sorted({put.file for _, put, _ in shares})
    return sorted({i.collection for i in order.items if i.collection and i.added_to_collection})


def _deleted(done: operations.Done) -> Dict[str, Any]:
    names = ("deleted", "cards_removed", "kept_cards", "price_points_removed")
    return {**{name: done.result[name] for name in names}, **{name: done.result.get(name, 0) for name in ("prices_restored", "prices_kept")}, "warnings": done.warnings, "operation_id": done.operation_id, "replayed": done.replayed}


def _order_follows(service: PurchasesService, history: Any, data: Dict[str, Any]) -> List[str]:
    """The price points of a deleted order go, and come back with ``restore``. Safe to repeat."""
    if "restore" not in data:
        history.remove_order_points(data["order_id"])
        return []
    warnings = []
    kept = history.restore_points(data["restore"], summary="Order brought back: its purchase prices too")
    if kept:
        warnings.append(f"{kept} of its {len(data['restore'])} purchase prices did not come back: another price was recorded for the same day since, and that one stays.")
    order = service.get_order(data["order_id"])
    twin = service.find_duplicate(order.platform, order.external_order_id, order.import_fingerprint, exclude_id=order.id)
    if twin is not None:
        warnings.append("This order was recorded again since, so it is there twice now and its cost counts twice. Delete one of the two.")
    return warnings


def _app_order_follows(data: Dict[str, Any]) -> List[str]:
    from src.services.pricing_service import pricing_service
    from src.services.purchases_service import purchases_service

    return _order_follows(purchases_service, pricing_service.history, data)


operations.operations.add_store(ORDER_STORE, _app_order_follows)  # also for what a crash left behind, see Operations.recover
