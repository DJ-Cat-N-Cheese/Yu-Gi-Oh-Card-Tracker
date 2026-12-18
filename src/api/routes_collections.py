"""Collection routes (``/api/v1/collections``): collections and their cards."""

from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException, Query, status

from src.api import common
from src.api.common import (
    ADMIN,
    _io_bound,
    filename_for_collection_name as _filename_for_collection_name,
    load_collection as _load_collection,
    make_router,
    resolve_api_card as _resolve_api_card,
    safe_collection_filename as _safe_filename,
)
from src.api.models import (
    CardAddRequest,
    CardSetQuantityRequest,
    CardsListResponse,
    CollectionCreateRequest,
    CollectionListResponse,
    MessageResponse,
    MutationResponse,
)
from src.core.changelog_manager import changelog_manager
from src.core.models import ApiCard, Collection, CollectionCard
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
        records = mutate(collection)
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
    return [(action, _mutation_card_data(request, api_card), request.quantity)]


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


