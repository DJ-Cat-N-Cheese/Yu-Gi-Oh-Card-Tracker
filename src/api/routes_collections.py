"""Collection routes (``/api/v1/collections``): collections and their cards."""

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from fastapi import HTTPException, Query, status
from fastapi.responses import JSONResponse

from src.api import common
from src.api.common import (
    ADMIN,
    _io_bound,
    display_name_for,
    filename_for_collection_name as _filename_for_collection_name,
    load_collection as _load_collection,
    make_router,
    resolve_api_card as _resolve_api_card,
    safe_collection_filename as _safe_filename,
)
from src.api.models import (
    BatchAdd,
    BatchEdit,
    BatchRemove,
    BatchRequest,
    BatchResponse,
    BatchSet,
    CardAddRequest,
    CardSetQuantityRequest,
    CardsListResponse,
    CollectionCreateRequest,
    CollectionExport,
    CollectionListResponse,
    CollectionRenameRequest,
    CollectionUpdateRequest,
    EntryEditRequest,
    EntryMoveRequest,
    EntryRefModel,
    MessageResponse,
    MutationResponse,
)
from src.core.changelog_manager import changelog_manager
from src.core.models import ApiCard, Collection, CollectionCard
from src.services import collection_operations as ops
from src.services.undo_service import as_logged_change
from src.services.collection_editor import CollectionEditor
from src.services.ygo_api import ygo_service

router = make_router("collections")


async def _save_collection(collection: Collection, filename: str) -> None:
    await _io_bound(common.persistence_manager().save_collection, collection, _safe_filename(filename))


def _find_collection_card(collection: Collection, card_id: int) -> CollectionCard:
    collection_card = next((card for card in collection.cards if card.card_id == card_id), None)
    if collection_card is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Card not found in collection")
    return collection_card


def _matches(value: Optional[str], expected: Optional[str]) -> bool:
    return expected is None or value == expected


def _mutation_card_data(
    request: CardAddRequest | CardSetQuantityRequest,
    api_card: ApiCard,
) -> Dict[str, Any]:
    return {
        "card_id": request.card_id,
        "name": api_card.name,
        "set_code": request.set_code,
        "rarity": request.rarity,
        "language": request.language,
        "condition": request.condition,
        "first_edition": request.first_edition,
        "storage_location": request.storage_location,
        "image_id": request.image_id,
        "variant_id": request.variant_id,
    }


ChangelogRecord = Tuple[str, Dict[str, Any], int]


def _locked_update(filename: str, mutate: Callable[[Collection], List[ChangelogRecord]]) -> Collection:
    """Load, change, save and log a collection while holding its file lock.

    Concurrent API changes to one collection run one after the other, so none
    is lost and the history matches the file (one entry per change).
    """
    safe_name = _safe_filename(filename)
    with common.persistence_manager().collection_lock(safe_name):
        try:
            collection = common.persistence_manager().load_collection(safe_name)
        except FileNotFoundError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Collection not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        try:
            records = mutate(collection)
        except ops.OperationError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        if not records:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Collection was not changed")
        common.persistence_manager().save_collection(collection, safe_name)
        for action, card_data, quantity in records:
            changelog_manager.log_change(safe_name, action, card_data, quantity)
        return collection


def _apply_request(
    collection: Collection,
    api_card: ApiCard,
    request: CardAddRequest | CardSetQuantityRequest,
    mode: str,
    action: str,
) -> List[ChangelogRecord]:
    if request.quantity > 0:
        ops.require_storage(collection, request.storage_location)
    previous = CollectionEditor.get_quantity(
        collection, api_card.id, request.variant_id, request.set_code, request.rarity, request.image_id,
        request.language, request.condition, request.first_edition, storage_location=request.storage_location,
    )
    modified = CollectionEditor.apply_change(
        collection=collection,
        api_card=api_card,
        set_code=request.set_code,
        rarity=request.rarity,
        language=request.language,
        quantity=request.quantity,
        condition=request.condition,
        first_edition=request.first_edition,
        image_id=request.image_id,
        variant_id=request.variant_id,
        mode=mode,
        storage_location=request.storage_location,
    )
    if not modified:
        return []
    logged = as_logged_change(action, request.quantity, previous)  # SET -> ADD/REMOVE of the difference
    if logged is None:
        return []
    return [(logged[0], _mutation_card_data(request, api_card), logged[1])]


@router.get("/collections", response_model=CollectionListResponse)
async def list_collections() -> CollectionListResponse:
    collections = await _io_bound(common.persistence_manager().list_collections)
    return CollectionListResponse(collections=collections)


@router.get("/collections/{filename}", response_model=Collection)
async def get_collection(filename: str) -> Collection:
    return await _load_collection(filename)


@router.post("/collections", response_model=Collection, status_code=status.HTTP_201_CREATED)
async def create_collection(request: CollectionCreateRequest) -> Collection:
    filename = _filename_for_collection_name(request.name)
    existing = await _io_bound(common.persistence_manager().list_collections)
    if filename in existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Collection already exists")

    collection = Collection(name=request.name.removesuffix(".json").removesuffix(".yaml").removesuffix(".yml"))
    await _save_collection(collection, filename)
    return collection


@router.delete("/collections/{filename}", response_model=MessageResponse, dependencies=ADMIN)
async def delete_collection(filename: str) -> MessageResponse:
    safe_name = _safe_filename(filename)
    try:
        await _io_bound(common.persistence_manager().delete_collection, safe_name)
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Collection not found") from None
    return MessageResponse(message="Collection deleted")


@router.get("/collections/{filename}/cards", response_model=CardsListResponse)
async def list_collection_cards(
    filename: str,
    card_id: Optional[int] = None,
    name: Optional[str] = None,
    archetype: Optional[str] = None,
) -> CardsListResponse:
    collection = await _load_collection(filename)
    cards = collection.cards
    if card_id is not None:
        cards = [card for card in cards if card.card_id == card_id]
    if name:
        lowered_name = name.lower()
        cards = [card for card in cards if lowered_name in card.name.lower()]
    if archetype:
        database_cards = await ygo_service.load_card_database()
        matching_ids = {
            card.id
            for card in database_cards
            if card.archetype and archetype.lower() in card.archetype.lower()
        }
        cards = [card for card in cards if card.card_id in matching_ids]
    return CardsListResponse(cards=cards)


@router.get("/collections/{filename}/cards/{card_id}", response_model=CollectionCard)
async def get_collection_card(filename: str, card_id: int) -> CollectionCard:
    collection = await _load_collection(filename)
    return _find_collection_card(collection, card_id)


@router.post("/collections/{filename}/cards", response_model=MutationResponse, status_code=status.HTTP_201_CREATED)
async def add_collection_card(filename: str, request: CardAddRequest) -> MutationResponse:
    _safe_filename(filename)
    api_card = await _resolve_api_card(request.card_id)
    collection = await _io_bound(
        _locked_update, filename, lambda col: _apply_request(col, api_card, request, mode="ADD", action="ADD")
    )
    return MutationResponse(modified=True, collection=collection)


@router.patch("/collections/{filename}/cards/{card_id}", response_model=MutationResponse)
async def set_collection_card_quantity(
    filename: str,
    card_id: int,
    request: CardSetQuantityRequest,
) -> MutationResponse:
    if request.card_id != card_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Path card_id and body card_id differ")
    _safe_filename(filename)
    api_card = await _resolve_api_card(card_id)
    collection = await _io_bound(
        _locked_update, filename, lambda col: _apply_request(col, api_card, request, mode="SET", action="SET")
    )
    return MutationResponse(modified=True, collection=collection)


@router.delete("/collections/{filename}/cards/{card_id}", response_model=MutationResponse)
async def delete_collection_card(
    filename: str,
    card_id: int,
    variant_id: Optional[str] = None,
    set_code: Optional[str] = None,
    rarity: Optional[str] = None,
    language: Optional[str] = None,
    condition: Optional[str] = None,
    first_edition: Optional[bool] = None,
    storage_location: Optional[str] = None,
) -> MutationResponse:
    _safe_filename(filename)
    api_card = await _resolve_api_card(card_id)

    def remove_matching(collection: Collection) -> List[ChangelogRecord]:
        collection_card = _find_collection_card(collection, card_id)
        removals: List[CardSetQuantityRequest] = []
        for variant in list(collection_card.variants):
            if variant_id and variant.variant_id != variant_id:
                continue
            if not _matches(variant.set_code, set_code) or not _matches(variant.rarity, rarity):
                continue
            for entry in list(variant.entries):
                if not _matches(entry.language, language):
                    continue
                if not _matches(entry.condition, condition):
                    continue
                if first_edition is not None and entry.first_edition != first_edition:
                    continue
                if not _matches(entry.storage_location, storage_location):
                    continue
                removals.append(
                    CardSetQuantityRequest(
                        card_id=card_id,
                        set_code=variant.set_code,
                        rarity=variant.rarity,
                        quantity=0,
                        language=entry.language,
                        condition=entry.condition,
                        first_edition=entry.first_edition,
                        storage_location=entry.storage_location,
                        image_id=variant.image_id,
                        variant_id=variant.variant_id,
                    )
                )

        if not removals:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Matching card entry not found")

        modified = False
        for removal in removals:
            modified = CollectionEditor.apply_change(
                collection=collection,
                api_card=api_card,
                set_code=removal.set_code,
                rarity=removal.rarity,
                language=removal.language,
                quantity=0,
                condition=removal.condition,
                first_edition=removal.first_edition,
                image_id=removal.image_id,
                variant_id=removal.variant_id,
                mode="SET",
                storage_location=removal.storage_location,
            ) or modified
        if not modified:
            return []
        return [("REMOVE", _mutation_card_data(removal, api_card), 0) for removal in removals]

    collection = await _io_bound(_locked_update, filename, remove_matching)
    return MutationResponse(modified=True, collection=collection)


@router.get("/collections/{filename}/changelog", response_model=List[Dict[str, Any]])
async def get_collection_changelog(filename: str, limit: Optional[int] = Query(None, ge=1)) -> List[Dict[str, Any]]:
    _safe_filename(filename)
    history = await _io_bound(changelog_manager.load_history, filename)
    if limit is not None:
        return history[-limit:]
    return history




# --------------------------------------------------------------------------- details, rename, export


def _locked_apply(
    filename: str,
    mutate: Callable[[Collection], ops.OperationResult],
    description: Optional[str] = None,
) -> Collection:
    """Load, change, save and log a collection under its file lock (all or nothing).

    ``mutate`` raises :class:`OperationError` (mapped to its HTTP status) and
    leaves the file untouched; the save is recorded in the history as one
    correlated change.
    """
    safe_name = _safe_filename(filename)
    pm = common.persistence_manager()
    with pm.collection_lock(safe_name):
        try:
            collection = pm.load_collection(safe_name)
        except FileNotFoundError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Collection not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        try:
            result = mutate(collection)
        except ops.OperationError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        if not result.changed:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Collection was not changed")
        pm.save_collection(collection, safe_name)
        if len(result.changelog) > 1:
            changelog_manager.log_batch_change(safe_name, description or "API change", [
                {"action": action, "quantity": quantity, "card_data": data}
                for action, data, quantity in result.changelog
            ])
        elif result.changelog:
            action, data, quantity = result.changelog[0]
            changelog_manager.log_change(safe_name, action, data, quantity)
        return collection


def _entry_ref(model: EntryRefModel) -> ops.EntryRef:
    return ops.EntryRef(**model.model_dump())


def _stand_in_api_card(collection: Collection, card_id: int) -> ApiCard:
    """The editor needs an ApiCard only for id and name; use the collection's own card."""
    card = next((c for c in collection.cards if c.card_id == card_id), None)
    if card is None:
        raise ops.OperationError(f"Card {card_id} is not in the collection", status=404)
    return ApiCard(id=card.card_id, name=card.name, type="", frameType="", desc="")


def _edit(collection: Collection, request: EntryEditRequest) -> ops.OperationResult:
    try:
        changes = request.changes.provided()
    except ValueError as exc:
        raise ops.OperationError(str(exc)) from exc
    if not changes:
        raise ops.OperationError("No changes given")
    return ops.edit_entry(collection, _entry_ref(request.entry), changes)


def _move(collection: Collection, request: EntryMoveRequest) -> ops.OperationResult:
    ref = _entry_ref(request.entry)
    return ops.move_entry(collection, _stand_in_api_card(collection, ref.card_id), ref,
                          request.to_storage, request.quantity, request.to_position)


@router.patch("/collections/{filename}", response_model=Collection)
async def update_collection_details(filename: str, request: CollectionUpdateRequest) -> Collection:
    """Change the display name or description (the file name stays; use ``/rename`` for that)."""
    if request.name is None and request.description is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No changes given")

    def mutate(collection: Collection) -> ops.OperationResult:
        changed = False
        if request.name is not None and request.name.strip() and collection.name != request.name.strip():
            collection.name = request.name.strip()
            changed = True
        if request.description is not None and collection.description != request.description:
            collection.description = request.description
            changed = True
        return ops.OperationResult(changed=changed)

    return await _io_bound(_locked_apply, filename, mutate)


UI_STATE_COLLECTION_KEYS = ("collection_selected_file", "bulk_selected_collection",
                            "deck_builder_last_collection", "last_collection", "storage_selected_file",
                            "import_last_collection", "scan_target_collection")


@router.post("/collections/{filename}/rename", response_model=Collection)
async def rename_collection(filename: str, request: CollectionRenameRequest) -> Collection:
    """Rename the collection file; the history and undo log stay linked to it."""
    old_name = _safe_filename(filename)
    new_name = _filename_for_collection_name(request.new_name)
    display = request.display_name.strip() if request.display_name else display_name_for(new_name)
    pm = common.persistence_manager()
    try:
        collection = await _io_bound(pm.rename_collection, old_name, new_name, display)
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Collection not found") from None
    except FileExistsError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A collection with that name already exists") from None
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if old_name != new_name:
        state = await _io_bound(pm.load_ui_state)
        updates = {key: new_name for key in UI_STATE_COLLECTION_KEYS if state.get(key) == old_name}
        if updates:
            await _io_bound(pm.save_ui_state, updates)
    return collection


@router.get("/collections/{filename}/export", response_model=CollectionExport)
async def export_collection(filename: str, download: bool = False) -> Any:
    """The complete collection as JSON (``schema_version`` 1); ``download=true`` adds a file name."""
    safe_name = _safe_filename(filename)
    collection = await _load_collection(safe_name)
    export = CollectionExport(
        exported_at=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        filename=safe_name,
        collection=collection,
    )
    if not download:
        return export
    stem = display_name_for(safe_name)
    return JSONResponse(
        export.model_dump(mode="json"),
        headers={"Content-Disposition": f'attachment; filename="{quote(stem)}.export.json"'},
    )


# --------------------------------------------------------------------------- entries, moves, batches


@router.patch("/collections/{filename}/entries", response_model=Collection)
async def edit_collection_entry(filename: str, request: EntryEditRequest) -> Collection:
    """Edit one entry: condition, language, edition, storage, purchase fields or quantity.

    An entry whose new identity matches another entry is merged into it.
    """
    return await _io_bound(_locked_apply, filename, lambda col: _edit(col, request), "API entry edit")


@router.post("/collections/{filename}/entries/move", response_model=Collection)
async def move_collection_entry(filename: str, request: EntryMoveRequest) -> Collection:
    """Move copies of an entry to another storage location (``null`` = unassigned)."""
    return await _io_bound(_locked_apply, filename, lambda col: _move(col, request), "API storage move")


@router.post("/collections/{filename}/batch", response_model=BatchResponse)
async def batch_collection_operations(filename: str, request: BatchRequest) -> BatchResponse:
    """Apply several operations as one change: all succeed or none is saved.

    Operations: ``add``/``set`` (like ``POST``/``PATCH .../cards``), ``remove``
    (an entry, or ``quantity`` copies of it), ``edit`` and ``move`` (like
    ``/entries`` and ``/entries/move``). An error names the failing operation's index.
    """
    _safe_filename(filename)
    needed = {op.card_id for op in request.operations if isinstance(op, (BatchAdd, BatchSet))}
    api_cards: Dict[int, ApiCard] = {}
    if needed:
        database = await common.card_database()
        api_cards = {card.id: card for card in database if card.id in needed}
        missing = sorted(needed - set(api_cards))
        if missing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                detail=f"Cards not found in database: {', '.join(map(str, missing))}")

    def mutate(collection: Collection) -> ops.OperationResult:
        total = ops.OperationResult()
        for index, op in enumerate(request.operations):
            try:
                result = _apply_batch_op(collection, op, api_cards)
            except ops.OperationError as exc:
                raise ops.OperationError(f"Operation {index} ({op.op}): {exc}", status=exc.status) from exc
            total.changed = total.changed or result.changed
            total.changelog.extend(result.changelog)
        return total

    description = request.description or f"API batch ({len(request.operations)} operations)"
    collection = await _io_bound(_locked_apply, filename, mutate, description)
    return BatchResponse(applied=len(request.operations), collection=collection)


def _apply_batch_op(collection: Collection, op: Any, api_cards: Dict[int, ApiCard]) -> ops.OperationResult:
    if isinstance(op, (BatchAdd, BatchSet)):
        return ops.apply_quantity_change(
            collection, api_cards[op.card_id], mode="ADD" if op.op == "add" else "SET",
            set_code=op.set_code, rarity=op.rarity, quantity=op.quantity, language=op.language,
            condition=op.condition, first_edition=op.first_edition, storage_location=op.storage_location,
            storage_position=op.storage_position, image_id=op.image_id, variant_id=op.variant_id,
            purchase_price=op.purchase_price, market_value=op.market_value, purchase_date=op.purchase_date,
        )
    if isinstance(op, BatchRemove):
        ref = _entry_ref(op.entry)
        _card, _variant, entry = ops.find_entry(collection, ref)
        remaining = 0 if op.quantity is None else entry.quantity - op.quantity
        if remaining < 0:
            raise ops.OperationError(f"Only {entry.quantity} copies to remove")
        return ops.edit_entry(collection, ref, {"quantity": remaining})
    if isinstance(op, BatchEdit):
        return _edit(collection, op)
    return _move(collection, op)
