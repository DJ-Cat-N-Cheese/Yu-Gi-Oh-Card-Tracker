"""Entry-level collection operations used by the API (and later the MCP server).

Pure functions on an in-memory :class:`Collection`; callers load and save the
collection under its file lock (``PersistenceManager.collection_lock``), so a
batch of operations is all-or-nothing and recorded as one save in the history.
Quantity changes go through :class:`CollectionEditor`, per AGENTS.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, get_args

from src.core.models import ApiCard, Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.services.undo_service import as_logged_change
from src.services.collection_editor import CollectionEditor, _normalize_storage_position

IDENTITY_FIELDS = ("condition", "language", "first_edition", "storage_location", "storage_position")
VALUE_FIELDS = ("purchase_price", "market_value", "purchase_date")


class OperationError(ValueError):
    """An operation cannot be applied; ``status`` is the HTTP status to report."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class EntryRef:
    """Identifies one entry (stack) of a collection."""

    card_id: int
    variant_id: Optional[str] = None
    set_code: Optional[str] = None
    rarity: Optional[str] = None
    image_id: Optional[int] = None
    condition: str = "Near Mint"
    language: str = "EN"
    first_edition: bool = False
    storage_location: Optional[str] = None
    storage_position: Optional[str] = None


@dataclass
class OperationResult:
    """What an operation did: changelog records for undo and whether anything changed."""

    changed: bool = False
    changelog: List[Tuple[str, Dict[str, Any], int]] = field(default_factory=list)


def _card_data(card: CollectionCard, variant: CollectionVariant, entry: CollectionEntry) -> Dict[str, Any]:
    return {
        "card_id": card.card_id,
        "name": card.name,
        "set_code": variant.set_code,
        "rarity": variant.rarity,
        "image_id": variant.image_id,
        "variant_id": variant.variant_id,
        "language": entry.language,
        "condition": entry.condition,
        "first_edition": entry.first_edition,
        "storage_location": entry.storage_location,
        "storage_position": entry.storage_position,
    }


def find_variant(collection: Collection, ref: EntryRef) -> Tuple[CollectionCard, CollectionVariant]:
    card = next((c for c in collection.cards if c.card_id == ref.card_id), None)
    if card is None:
        raise OperationError(f"Card {ref.card_id} is not in the collection", status=404)
    if ref.variant_id:
        matches = [v for v in card.variants if v.variant_id == ref.variant_id]
    else:
        if not ref.set_code or not ref.rarity:
            raise OperationError("Give variant_id, or set_code and rarity")
        matches = [
            v for v in card.variants
            if v.set_code == ref.set_code and v.rarity == ref.rarity
            and (ref.image_id is None or v.image_id == ref.image_id)
        ]
    if not matches:
        raise OperationError(f"Variant of card {ref.card_id} not found in the collection", status=404)
    if len(matches) > 1:
        raise OperationError("Several variants match; give variant_id or image_id")
    return card, matches[0]


def find_entry(collection: Collection, ref: EntryRef) -> Tuple[CollectionCard, CollectionVariant, CollectionEntry]:
    card, variant = find_variant(collection, ref)
    position = _normalize_storage_position(ref.storage_position)
    for entry in variant.entries:
        if (entry.condition == ref.condition and entry.language == ref.language
                and entry.first_edition == ref.first_edition
                and entry.storage_location == ref.storage_location
                and _normalize_storage_position(entry.storage_position) == position):
            return card, variant, entry
    raise OperationError("Matching card entry not found", status=404)


def require_storage(collection: Collection, name: Optional[str]) -> None:
    """A storage location must be defined in the collection (``None`` = unassigned)."""
    if name is not None and not any(s.name == name for s in collection.storage_definitions):
        raise OperationError(f"Unknown storage location {name!r}; create it first", status=422)


def _merge_into(target: CollectionEntry, moved: CollectionEntry) -> None:
    total = target.quantity + moved.quantity
    old_price, new_price = target.purchase_price or 0.0, moved.purchase_price or 0.0
    if old_price > 0 and new_price > 0 and total > 0:
        target.purchase_price = round((target.quantity * old_price + moved.quantity * new_price) / total, 4)
    elif new_price > 0:
        target.purchase_price = new_price
    if not target.market_value and moved.market_value:
        target.market_value = moved.market_value
    dates = [d for d in (target.purchase_date, moved.purchase_date) if d]
    target.purchase_date = min(dates) if dates else None
    target.quantity = total


def edit_entry(collection: Collection, ref: EntryRef, changes: Dict[str, Any]) -> OperationResult:
    """Change fields of one entry: identity fields (condition, language, edition,
    storage location/position), value fields (purchase price/date, market value)
    and quantity (0 removes it). An entry whose new identity equals another
    entry's is merged into it (quantities added, purchase price weighted)."""
    unknown = set(changes) - set(IDENTITY_FIELDS) - set(VALUE_FIELDS) - {"quantity"}
    if unknown:
        raise OperationError(f"Unknown fields: {', '.join(sorted(unknown))}")
    card, variant, entry = find_entry(collection, ref)
    result = OperationResult()
    before_data = _card_data(card, variant, entry)
    before_qty = entry.quantity

    if "storage_location" in changes:
        require_storage(collection, changes["storage_location"])
    if "quantity" in changes:
        quantity = changes["quantity"]
        if quantity is None or int(quantity) < 0:
            raise OperationError("quantity must be 0 or more")
        if int(quantity) == 0:
            variant.entries.remove(entry)
            _cleanup(collection, card, variant)
            result.changed = True
            result.changelog.append(("REMOVE", before_data, before_qty))
            return result
        entry.quantity = int(quantity)

    for name in VALUE_FIELDS:
        if name in changes:
            value = changes[name]
            if name != "purchase_date" and value is not None and float(value) < 0:
                raise OperationError(f"{name} must not be negative")
            setattr(entry, name, value)

    identity_changed = False
    for name in IDENTITY_FIELDS:
        if name in changes:
            value = changes[name]
            if name == "storage_position":
                value = _normalize_storage_position(value)
            if name == "condition" and value not in get_args(CollectionEntry.model_fields["condition"].annotation):
                raise OperationError(f"Invalid condition {value!r}")
            if name in ("condition", "language") and not value:
                raise OperationError(f"{name} must not be empty")
            if getattr(entry, name) != value:
                setattr(entry, name, value)
                identity_changed = True
    if "storage_location" in changes and "storage_position" not in changes and identity_changed:
        if entry.storage_location != before_data["storage_location"]:
            entry.storage_position = None  # a position belongs to the old storage

    if identity_changed:
        twin = next((e for e in variant.entries if e is not entry and _same_identity(e, entry)), None)
        if twin is not None:
            variant.entries.remove(entry)
            _merge_into(twin, entry)
            entry = twin
    result.changed = True
    moved_qty = int(changes["quantity"]) if "quantity" in changes else before_qty
    if identity_changed or moved_qty != before_qty:
        # Undo log: the old stack is removed and the edited stack added.
        result.changelog.append(("REMOVE", before_data, before_qty))
        result.changelog.append(("ADD", _card_data(card, variant, entry), moved_qty))
    return result


def _same_identity(a: CollectionEntry, b: CollectionEntry) -> bool:
    return (a.condition == b.condition and a.language == b.language and a.first_edition == b.first_edition
            and a.storage_location == b.storage_location
            and _normalize_storage_position(a.storage_position) == _normalize_storage_position(b.storage_position))


def _cleanup(collection: Collection, card: CollectionCard, variant: CollectionVariant) -> None:
    if not variant.entries and variant in card.variants:
        card.variants.remove(variant)
    if not card.variants and card in collection.cards:
        collection.cards.remove(card)


def move_entry(
    collection: Collection,
    api_card: ApiCard,
    ref: EntryRef,
    to_storage: Optional[str],
    quantity: int,
    to_position: Optional[str] = None,
) -> OperationResult:
    """Move ``quantity`` copies of an entry to another storage location/position."""
    require_storage(collection, to_storage)
    card, variant, entry = find_entry(collection, ref)
    if quantity < 1:
        raise OperationError("quantity must be at least 1")
    if entry.quantity < quantity:
        raise OperationError(f"Only {entry.quantity} copies available to move")
    data = _card_data(card, variant, entry)
    moved = CollectionEditor.move_card(
        collection, api_card, variant.set_code, variant.rarity, entry.language, entry.condition,
        entry.first_edition, entry.storage_location, to_storage, quantity=quantity,
        image_id=variant.image_id, variant_id=variant.variant_id,
        from_position=entry.storage_position, to_position=to_position,
    )
    if not moved:
        raise OperationError("Nothing to move: source and destination are the same", status=409)
    target = dict(data, storage_location=to_storage, storage_position=_normalize_storage_position(to_position))
    return OperationResult(changed=True, changelog=[("REMOVE", data, quantity), ("ADD", target, quantity)])


def apply_quantity_change(
    collection: Collection,
    api_card: ApiCard,
    *,
    mode: str,
    set_code: str,
    rarity: str,
    quantity: int,
    language: str = "EN",
    condition: str = "Near Mint",
    first_edition: bool = False,
    storage_location: Optional[str] = None,
    storage_position: Optional[str] = None,
    image_id: Optional[int] = None,
    variant_id: Optional[str] = None,
    purchase_price: Optional[float] = None,
    market_value: Optional[float] = None,
    purchase_date: Optional[str] = None,
) -> OperationResult:
    """Add copies (``mode="ADD"``) or set an entry's quantity (``mode="SET"``).

    Copies can only be placed in a storage location that exists (R1-05);
    removing copies from a location that no longer exists still works.
    """
    if quantity > 0:
        require_storage(collection, storage_location)
    previous = CollectionEditor.get_quantity(
        collection, api_card.id, variant_id, set_code, rarity, image_id, language, condition, first_edition,
        storage_location=storage_location, storage_position=storage_position,
    )
    modified = CollectionEditor.apply_change(
        collection=collection, api_card=api_card, set_code=set_code, rarity=rarity, language=language,
        quantity=quantity, condition=condition, first_edition=first_edition, image_id=image_id,
        variant_id=variant_id, mode=mode, storage_location=storage_location,
        purchase_price=purchase_price, market_value=market_value, purchase_date=purchase_date,
        storage_position=storage_position,
    )
    data = {
        "card_id": api_card.id, "name": api_card.name, "set_code": set_code, "rarity": rarity,
        "image_id": image_id, "variant_id": variant_id, "language": language, "condition": condition,
        "first_edition": first_edition, "storage_location": storage_location,
        "storage_position": _normalize_storage_position(storage_position),
    }
    if not modified:
        return OperationResult()
    logged = as_logged_change(mode, quantity, previous)  # SET -> ADD/REMOVE of the difference
    return OperationResult(changed=True, changelog=[(logged[0], data, logged[1])] if logged else [])
