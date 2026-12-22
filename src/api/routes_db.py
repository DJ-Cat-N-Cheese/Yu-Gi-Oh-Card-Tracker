"""Catalog read routes and Yugipedia imports (``/api/v1/db``)."""

from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from src.api.common import ADMIN, make_router, resolve_api_card as _resolve_api_card
from src.api.models import ImportResponse, ImportUrlRequest, SetDetailResponse
from src.core.models import ApiCard
from src.services.ygo_api import ygo_service
from src.services.yugipedia_service import yugipedia_service

router = make_router("catalog")


@router.get("/db/cards", response_model=List[ApiCard])
async def search_card_database(
    name: Optional[str] = None,
    archetype: Optional[str] = None,
    type: Optional[str] = None,
    attribute: Optional[str] = None,
    race: Optional[str] = None,
    frameType: Optional[str] = None,
    one_source: bool = False,
) -> List[ApiCard]:
    """``one_source``: only cards with a printing that a single source lists (``one_source`` on the printing)."""
    cards = await ygo_service.load_card_database()

    def contains(value: Optional[str], expected: Optional[str]) -> bool:
        return expected is None or bool(value and expected.lower() in value.lower())

    return [
        card
        for card in cards
        if contains(card.name, name)
        and contains(card.archetype, archetype)
        and contains(card.type, type)
        and contains(card.attribute, attribute)
        and contains(card.race, race)
        and contains(card.frameType, frameType)
        and (not one_source or any(s.one_source for s in card.card_sets))
    ]


@router.get("/db/cards/{card_id}", response_model=ApiCard)
async def get_database_card(card_id: int) -> ApiCard:
    return await _resolve_api_card(card_id)


@router.get("/db/sets", response_model=List[Dict[str, Any]])
async def list_sets() -> List[Dict[str, Any]]:
    return await ygo_service.get_all_sets_info()


@router.get("/db/sets/{set_code}", response_model=SetDetailResponse)
async def get_set(set_code: str) -> SetDetailResponse:
    set_info = await ygo_service.get_set_info(set_code)
    if set_info is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Set not found")
    cards = await ygo_service.get_set_cards(set_code)
    return SetDetailResponse(set=set_info, cards=cards)


@router.post("/db/import/set", response_model=ImportResponse, dependencies=ADMIN)
async def import_set_from_yugipedia(request: ImportUrlRequest) -> ImportResponse:
    set_data = await yugipedia_service.get_set_details(request.url)
    if not set_data:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Set details not found")
    success, message = await ygo_service.import_set_from_yugipedia(set_data)
    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
    return ImportResponse(success=success, message=message)


@router.post("/db/import/card", response_model=ImportResponse, dependencies=ADMIN)
async def import_card_from_yugipedia(request: ImportUrlRequest) -> ImportResponse:
    card_data = await yugipedia_service.get_card_details(request.url)
    if not card_data:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Card details not found")
    success, message = await ygo_service.import_from_yugipedia(card_data, card_data.get("sets", []))
    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
    return ImportResponse(success=success, message=message)


