"""Adding cards by hand (``/api/v1``). The copies themselves are added with ``POST /collections/{filename}/batch``."""

from typing import List, Literal

from fastapi import HTTPException, Query, status
from pydantic import BaseModel

from src.api import common
from src.api.common import make_router
from src.services import deck_lists

router = make_router("add")

NO_ANSWER = "Yugipedia, which has the lists of the decks, gave none. Try again later."


class PreconstructedDeck(BaseModel):
    title: str
    kind: Literal["structure", "starter", "other"]


class PreconstructedDecks(BaseModel):
    decks: List[PreconstructedDeck]


class PreconstructedCard(BaseModel):
    set_code: str
    name: str
    rarity: str
    quantity: int


class PreconstructedList(BaseModel):
    title: str
    cards: List[PreconstructedCard]


KINDS = {"STRUCTURE": "structure", "STARTER": "starter"}


@router.get("/add/decks", response_model=PreconstructedDecks)
async def list_preconstructed_decks() -> PreconstructedDecks:
    """The structure and starter decks that Yugipedia has a list of."""
    decks = await deck_lists.decks(common.yugipedia_service)
    if not decks:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=NO_ANSWER)
    return PreconstructedDecks(decks=[PreconstructedDeck(title=deck.title, kind=KINDS.get(deck.deck_type, "other"))
                                      for deck in decks])


@router.get("/add/decks/cards", response_model=PreconstructedList)
async def list_preconstructed_cards(title: str = Query(..., min_length=1, max_length=200)) -> PreconstructedList:
    """What is in one of them, without its promo and bonus cards."""
    found = await deck_lists.cards(common.yugipedia_service, title)
    if not found:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=NO_ANSWER)
    return PreconstructedList(title=title, cards=[
        PreconstructedCard(set_code=card.code, name=card.name, rarity=card.rarity, quantity=card.quantity)
        for card in found if card.quantity > 0])
