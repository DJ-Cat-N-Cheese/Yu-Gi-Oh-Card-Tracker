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
from typing import Any, Dict, List, Optional, Tuple

from src.core.models import Collection, CollectionEntry
from src.core.stack_cost import set_price, take_copies
from src.services.cardmarket_parser import CardmarketParser, OrderMeta, parse_order_meta
from src.services.importers.models import ResolvedImportItem
from src.services.purchases_service import (
    PurchaseItem,
    PurchaseOrder,
    PurchaseOrderInput,
    PurchasesService,
    order_fingerprint,
)

MODES = {"new_cards": "New cards", "backfill": "Backfill prices"}
PURCHASE_SOURCE = "cardmarket-purchase"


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
    return (entry.condition == item.condition and entry.language == item.language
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
    for item in order.items:
        if item.kind != "card" or not item.variant_id or item.unit_price <= 0:
            continue
        points.append({
            "subject": {"kind": "variant", "card_id": item.card_id, "variant_id": item.variant_id},
            "source": PURCHASE_SOURCE if order.platform == "cardmarket" else "purchase",
            "currency": order.currency, "price_type": "purchase", "observed_at": order.order_date,
            "price": item.unit_price, "condition": item.condition, "language": item.language,
            "first_edition": item.first_edition,
            "extra": {"order_id": order.id, "seller": order.seller, "quantity": item.quantity},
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


def remove_order_cards(collection: Collection, order: PurchaseOrder, collection_filename: str) -> int:
    """Remove the cards an order added (linked items of this collection). Returns cards removed."""
    removed = 0
    by_card = {card.card_id: card for card in collection.cards}
    for item in order.items:
        if item.kind != "card" or item.collection != collection_filename or not item.added_to_collection:
            continue
        card = by_card.get(item.card_id)
        variant = next((v for v in card.variants if v.variant_id == item.variant_id), None) if card else None
        if variant is None:
            continue
        remaining = item.quantity
        candidates = [e for e in variant.entries if e.condition == item.condition and e.language == item.language
                      and e.first_edition == item.first_edition]
        candidates.sort(key=lambda e: e.storage_location != item.storage_location)
        for entry in candidates:
            if remaining <= 0:
                break
            take = min(entry.quantity, remaining)
            take_copies(entry, take, item.unit_price)  # their cost leaves with them
            remaining -= take
            removed += take
        variant.entries = [e for e in variant.entries if e.quantity > 0]
        if not variant.entries:
            card.variants = [v for v in card.variants if v is not variant]
        if not card.variants:
            collection.cards = [c for c in collection.cards if c is not card]
            by_card.pop(card.card_id, None)
    return removed


def delete_order_with_cards(service: PurchasesService, persistence: Any, order_id: str, *, remove_cards: bool,
                            history: Any = None) -> Dict[str, Any]:
    """Delete an order; when ``remove_cards`` also remove its linked cards from their collections.

    The caller wraps this in an audit batch so both paths are one audited operation.
    """
    order = service.get_order(order_id)
    removed: Dict[str, int] = {}
    if remove_cards:
        for filename in sorted({i.collection for i in order.items if i.collection and i.added_to_collection}):
            try:
                collection = persistence.load_collection(filename)
            except Exception:
                removed[filename] = 0
                continue
            count = remove_order_cards(collection, order, filename)
            if count:
                persistence.save_collection(collection, filename)
            removed[filename] = count
    service.delete_order(order_id)
    points_removed = history.remove_order_points(order_id) if history is not None else 0
    return {"deleted": order_id, "cards_removed": removed, "kept_cards": not remove_cards,
            "price_points_removed": points_removed}
