"""Entry-level collection operations used by the API (and later the MCP server).

Pure functions on an in-memory :class:`Collection`; callers load and save the
collection under its file lock (``PersistenceManager.collection_lock``), so a
batch of operations is all-or-nothing and recorded as one save in the history.
Quantity changes go through :class:`CollectionEditor`, per AGENTS.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, get_args

from src.core.audit_snapshots import entry_rows
from src.core.models import ApiCard, Collection, CollectionCard, CollectionEntry, CollectionVariant, language_key
from src.core.stack_cost import add_copies, merge_stack, set_price, take_copies
from src.core.utils import generate_variant_id
from src.services import printing_names
from src.services.undo_service import record_change
from src.services.collection_editor import CollectionEditor, _normalize_storage_position, remove_entry

IDENTITY_FIELDS = ("condition", "language", "first_edition", "storage_location", "storage_position")
VALUE_FIELDS = ("purchase_price", "market_value", "purchase_date")


class OperationError(ValueError):
    """An operation cannot be applied; ``status`` is the HTTP status to report."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
        self.field: Optional[str] = None  # of several operations the one that failed, as "operations.0"


class StackChangedError(OperationError):
    """The caller saw another number of copies than there are now. ``current``: the stack, or ``None`` if there is none like
    it. ``others``: there are copies of this printing, so these may only have another condition or place now."""

    def __init__(self, current: Optional[Dict[str, Any]], seen: Optional[int] = None, others: bool = False):
        now = (f"there {_are(current['quantity'])} now, not {seen} as you saw" if current
               else "these copies were changed, moved or removed meanwhile" if others else "these copies are gone")
        super().__init__(f"{now[0].upper()}{now[1:]}. Nothing was changed", status=409)
        self.current = current


class UnknownPrintingError(OperationError):
    """Neither the catalog nor the collection has this printing of the card. ``current``: those the catalog has."""

    def __init__(self, message: str, field: str, printings: List[Dict[str, str]]):
        super().__init__(message, status=422)
        self.field = field
        self.current = {"printings": printings}


def _are(copies: int) -> str:
    return f"is {copies} copy" if copies == 1 else f"are {copies} copies"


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
    expected_quantity: Optional[int] = None  # what the caller saw; another number raises StackChangedError


@dataclass
class Printing:
    """A printing of a card, as a collection names it."""

    set_code: str
    rarity: str
    image_id: Optional[int] = None
    standard_image: Optional[int] = None
    """The first picture of the card, if known. A stored printing without a picture number shows it too."""


@dataclass
class Correction:
    """So many copies of a printing were entered under a wrong name. ``condition`` and edition: as they were before."""

    card_id: int
    name: str
    old_id: str
    new_id: str
    set_code: str
    rarity: str
    image_id: Optional[int]
    copies: int
    old_language: str
    language: str
    condition: str
    first_edition: bool


@dataclass
class OperationResult:
    """What an operation did: changelog changes for undo and whether anything changed."""

    changed: bool = False
    records: List[Dict[str, Any]] = field(default_factory=list)
    corrections: List[Correction] = field(default_factory=list)

    @property
    def changelog(self) -> List[Tuple[str, Dict[str, Any], int]]:
        """The changes as ``(action, card data, quantity)``."""
        return [(r["action"], r["card_data"], r["quantity"]) for r in self.records]


def find_variant(collection: Collection, ref: EntryRef) -> Tuple[CollectionCard, CollectionVariant]:
    card = next((c for c in collection.cards if c.card_id == ref.card_id), None)
    if card is None:
        raise OperationError(f"Card {ref.card_id} is not in the collection", status=404)
    if ref.variant_id:
        matches = [v for v in card.variants if v.variant_id == ref.variant_id]
    else:
        if not ref.set_code or not ref.rarity:
            raise OperationError("Give variant_id, or set_code and rarity")
        if printing_names.corrected(ref.card_id, card.variants):
            matches = printing_names.meant(ref.card_id, card.variants, ref.set_code, ref.rarity, ref.image_id)
            if len(matches) > 1:
                raise OperationError(str(printing_names.unclear(ref.set_code, ref.rarity, matches)), status=409)
        else:
            matches = [v for v in card.variants if v.set_code == ref.set_code and v.rarity == ref.rarity
                       and (ref.image_id is None or v.image_id == ref.image_id)]
    if not matches:
        raise OperationError(f"Variant of card {ref.card_id} not found in the collection", status=404)
    if len(matches) > 1:
        raise OperationError("Several variants match; give variant_id or image_id")
    return card, matches[0]


def find_entry(collection: Collection, ref: EntryRef) -> Tuple[CollectionCard, CollectionVariant, CollectionEntry]:
    try:
        card, variant, entry = _find_entry(collection, ref)
        _join_twins(variant, entry, ref.expected_quantity)
    except OperationError as error:
        if ref.expected_quantity and error.status == 404:
            raise StackChangedError(None, others=_has_copies(collection, ref)) from error
        raise
    if ref.expected_quantity is not None and ref.expected_quantity != entry.quantity:
        raise StackChangedError(stack_row(card, variant, entry), ref.expected_quantity)
    return card, variant, entry


def _has_copies(collection: Collection, ref: EntryRef) -> bool:
    try:
        return any(entry.quantity > 0 for entry in find_variant(collection, ref)[1].entries)
    except OperationError:
        return False


def _same_stack(variant: CollectionVariant, entry: CollectionEntry) -> List[CollectionEntry]:
    return [other for other in variant.entries if _same_identity(other, entry)]


def _join_twins(variant: CollectionVariant, entry: CollectionEntry, expected: Optional[int]) -> None:
    """An older file can list the same stack twice. Pages show it once with the sum (``entry_rows``), and whoever saw
    that sum means all of them: they become one stack now, with the change that is saved."""
    twins = [other for other in _same_stack(variant, entry) if other is not entry]
    if twins and expected == entry.quantity + sum(twin.quantity for twin in twins):
        for twin in twins:
            merge_stack(entry, twin)
            remove_entry(variant, twin)


def stack_row(card: CollectionCard, variant: CollectionVariant, entry: CollectionEntry) -> Dict[str, Any]:
    """The stack in the form of ``CollectionStack`` (``src/api/models_app.py``)."""
    alone = card.model_copy(update={"variants": [variant.model_copy(update={"entries": _same_stack(variant, entry)})]})
    (key, row), = entry_rows([alone]).items()
    return {"key": key, **row}


def _find_entry(collection: Collection, ref: EntryRef) -> Tuple[CollectionCard, CollectionVariant, CollectionEntry]:
    card, variant = find_variant(collection, ref)
    position = _normalize_storage_position(ref.storage_position)
    found = [entry for entry in variant.entries
             if entry.condition == ref.condition and language_key(entry.language) == language_key(ref.language)
             and entry.first_edition == ref.first_edition
             and (entry.storage_location or None) == (ref.storage_location or None)
             and _normalize_storage_position(entry.storage_position) == position]
    if not found:
        raise OperationError("Matching card entry not found", status=404)
    # An older file can have one stack spelled ``en`` and one ``EN`` here. Both are shown as EN, so the number that was
    # seen says which is meant; else the one spelled as asked.
    found.sort(key=lambda entry: entry.language != ref.language)
    seen = next((entry for entry in found if entry.quantity == ref.expected_quantity), found[0])
    return card, variant, seen


def expect(collection: Collection, ref: EntryRef) -> None:
    """Raise ``StackChangedError`` unless the stack has ``ref.expected_quantity`` copies; none are fine for 0."""
    if ref.expected_quantity is None:
        return
    try:
        find_entry(collection, ref)
    except StackChangedError:
        raise
    except OperationError as error:
        if ref.expected_quantity or error.status != 404:
            raise


def require_storage(collection: Collection, name: Optional[str]) -> None:
    """A storage location must be defined in the collection (``None`` = unassigned)."""
    if name is not None and not any(s.name == name for s in collection.storage_definitions):
        raise OperationError(f"Unknown storage location {name!r}; create it first", status=422)


def _recorded(collection: Collection, card_id: int, change: Any) -> OperationResult:
    """Run one operation on a card and collect what it changed."""
    _, records = record_change(collection, [card_id], change)
    return OperationResult(changed=bool(records), records=records)


def edit_entry(collection: Collection, ref: EntryRef, changes: Dict[str, Any], *, copies: Optional[int] = None,
               printing: Optional[Printing] = None) -> OperationResult:
    """Change fields of one entry: identity fields (condition, language, edition,
    storage location/position), value fields (purchase price/date, market value)
    and quantity (0 removes it). An entry whose new identity equals another
    entry's is merged into it (quantities and known cost added). A purchase
    price given here applies to every copy of the entry.

    ``copies``: change only so many of them; they take their share of the cost along. ``printing``: they are copies of
    this printing. That is a correction and not a sale and a purchase: cost, dates and links of scans stay."""
    corrected = _correction(collection, ref, changes, copies, printing) if printing else None
    result = _recorded(collection, ref.card_id, lambda: _edit_entry(collection, ref, changes, copies, printing))
    if corrected and corrected.new_id != corrected.old_id:
        result.corrections.append(corrected)
    result.changed = True  # a valid edit to the same values still succeeds
    return result


def _correction(collection: Collection, ref: EntryRef, changes: Dict[str, Any], copies: Optional[int], printing: Printing) -> Correction:
    card, variant, entry = find_entry(collection, ref)
    target = _known_variant(card, printing, variant)
    return Correction(card.card_id, card.name, variant.variant_id, target.variant_id if target else _id_of(card, printing),
                      printing.set_code, printing.rarity, target.image_id if target else printing.image_id, entry.quantity if copies is None else copies,
                      entry.language, changes.get("language") or entry.language, entry.condition, entry.first_edition)


def _edit_entry(collection: Collection, ref: EntryRef, changes: Dict[str, Any], copies: Optional[int],
                printing: Optional[Printing]) -> None:
    unknown = set(changes) - set(IDENTITY_FIELDS) - set(VALUE_FIELDS) - {"quantity"}
    if unknown:
        raise OperationError(f"Unknown fields: {', '.join(sorted(unknown))}")
    card, variant, entry = find_entry(collection, ref)
    old_storage = entry.storage_location
    if "storage_location" in changes:
        require_storage(collection, changes["storage_location"])
    if copies is not None and not 1 <= copies <= entry.quantity:
        raise OperationError(f"copies must be between 1 and {entry.quantity}")
    part = copies is not None and copies < entry.quantity
    target = _variant_of(card, printing, variant) if printing else variant
    if "quantity" in changes and (part or target is not variant):
        raise OperationError("Change the quantity in a step of its own")
    if part:
        entry = CollectionEditor.split_entry(entry, copies)
    elif target is not variant:
        remove_entry(variant, entry)
    if part or target is not variant:
        target.entries.append(entry)
        if not variant.entries:
            card.variants.remove(variant)
        variant = target
    if "quantity" in changes:
        quantity = changes["quantity"]
        if quantity is None or int(quantity) < 0:
            raise OperationError("quantity must be 0 or more")
        if int(quantity) == 0:
            remove_entry(variant, entry)
            _cleanup(collection, card, variant)
            return
        delta = int(quantity) - entry.quantity
        if delta > 0:
            add_copies(entry, delta)
        else:
            take_copies(entry, -delta)

    for name in VALUE_FIELDS:
        if name in changes:
            value = changes[name]
            if name != "purchase_date" and value is not None and float(value) < 0:
                raise OperationError(f"{name} must not be negative")
            if name == "purchase_price":
                set_price(entry, value)
            else:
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
            if name == "language" and language_key(value) == language_key(entry.language):
                continue  # the same language: no stack is spelled anew for that
            if getattr(entry, name) != value:
                setattr(entry, name, value)
                identity_changed = True
    if "storage_location" in changes and "storage_position" not in changes and identity_changed:
        if entry.storage_location != old_storage:
            entry.storage_position = None  # a position belongs to the old storage

    if identity_changed or part or printing:
        others = [e for e in variant.entries if e is not entry]
        twin = next((e for e in others if _same_identity(e, entry)), None)
        if twin is None and identity_changed:  # it comes to a stack that spells the language the other way
            twin = next((e for e in others if _same_identity(e, entry, any_spelling=True)), None)
        if twin is not None:
            remove_entry(variant, entry)
            merge_stack(twin, entry)


def _meant_id(card_id: int, variants: List[CollectionVariant], set_code: str, rarity: str, image_id: Optional[int]) -> Optional[str]:
    try:
        return printing_names.meant_id(card_id, variants, set_code, rarity, image_id)
    except printing_names.Unclear as error:
        raise OperationError(str(error), status=409) from error


def _id_of(card: CollectionCard, printing: Printing) -> str:
    return _meant_id(card.card_id, card.variants, printing.set_code, printing.rarity, printing.image_id) or generate_variant_id(card.card_id, printing.set_code, printing.rarity, printing.image_id)


def _known_variant(card: CollectionCard, printing: Printing, source: CollectionVariant) -> Optional[CollectionVariant]:
    """The variant that has this printing already, also if only one of them names the standard picture. Of ``source``,
    where the copies are now, that would be no change; there the picture can still be given or taken away."""
    said = _meant_id(card.card_id, card.variants, printing.set_code, printing.rarity, printing.image_id)
    if said:
        return next((one for one in card.variants if one.variant_id == said), None)
    variant_id = _id_of(card, printing)
    same = [one for one in card.variants if (one.set_code, one.rarity) == (printing.set_code, printing.rarity)]
    exact = next((one for one in card.variants if one.variant_id == variant_id), None) or next((one for one in same if one.image_id == printing.image_id), None)
    standard = (None, printing.standard_image)
    if exact or printing.standard_image is None or printing.image_id not in standard:
        return exact
    return next((one for one in same if one is not source and one.image_id in standard), None)


def _variant_of(card: CollectionCard, printing: Printing, source: CollectionVariant) -> CollectionVariant:
    """The variant of the card for this printing; a new one if there is none."""
    variant = _known_variant(card, printing, source)
    if variant is None:
        variant = CollectionVariant(variant_id=_id_of(card, printing), set_code=printing.set_code, rarity=printing.rarity,
                                    image_id=printing.image_id, entries=[])
        card.variants.append(variant)
    return variant


def _same_identity(a: CollectionEntry, b: CollectionEntry, any_spelling: bool = False) -> bool:
    language = language_key if any_spelling else str
    return (a.condition == b.condition and language(a.language) == language(b.language) and a.first_edition == b.first_edition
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
    result = _recorded(collection, ref.card_id, lambda: CollectionEditor.move_card(
        collection, api_card, variant.set_code, variant.rarity, entry.language, entry.condition,
        entry.first_edition, entry.storage_location, to_storage, quantity=quantity,
        image_id=variant.image_id, variant_id=variant.variant_id,
        from_position=entry.storage_position, to_position=to_position,
    ))
    if not result.changed:
        raise OperationError("Nothing to move: source and destination are the same", status=409)
    return result


def owned_or_new(collection: Collection, card_id: int, set_code: str, rarity: str, image_id: Optional[int]) -> str:
    """The id of the printing that these details mean in this collection."""
    card = next((one for one in collection.cards if one.card_id == card_id), None)
    return _meant_id(card_id, card.variants if card else [], set_code, rarity, image_id) or generate_variant_id(card_id, set_code, rarity, image_id)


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
    expected_quantity: Optional[int] = None,
) -> OperationResult:
    """Add copies (``mode="ADD"``) or set an entry's quantity (``mode="SET"``).

    Copies can only be placed in a storage location that exists (R1-05);
    removing copies from a location that no longer exists still works.
    """
    if quantity > 0:
        require_storage(collection, storage_location)
    expect(collection, EntryRef(
        card_id=api_card.id, variant_id=variant_id or owned_or_new(collection, api_card.id, set_code, rarity, image_id),
        condition=condition, language=language, first_edition=first_edition, storage_location=storage_location,
        storage_position=storage_position, expected_quantity=expected_quantity))
    return _recorded(collection, api_card.id, lambda: CollectionEditor.apply_change(
        collection=collection, api_card=api_card, set_code=set_code, rarity=rarity, language=language,
        quantity=quantity, condition=condition, first_edition=first_edition, image_id=image_id,
        variant_id=variant_id, mode=mode, storage_location=storage_location,
        purchase_price=purchase_price, market_value=market_value, purchase_date=purchase_date,
        storage_position=storage_position,
    ))
