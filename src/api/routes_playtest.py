"""The playtest board: ``/api/v1/playtest/duels``. A duel plays with copies of the decks; the deck files never change."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, Response

from src.api import common
from src.api.auth import Principal, get_principal
from src.api.common import _io_bound, bad_request, make_router, not_found
from src.api.errors import ApiError
from src.api.models_playtest import DeckRef, Duel, DuelActionRequest, DuelInfo, DuelSetup
from src.core.models import Deck
from src.services import playtest_duels
from src.services.playtest_duels import DuelGone, NotPossible, NotYourStep, duels

router = make_router("playtest")


def _owner(principal: Principal = Depends(get_principal)) -> str:
    """A key's duels are its own; a browser's belong to the account, named by its immutable id (multi-user: a
    user name can change and be taken by another account)."""
    return f"{principal.kind}:{principal.key_id or principal.user_id or principal.name}"


def _gone() -> HTTPException:
    return not_found("This duel has ended")


def _not_possible(exc: NotPossible) -> ApiError:
    return ApiError(409, str(exc), "not_possible")


def _deck(ref: Optional[DeckRef]) -> Optional[Deck]:
    if ref is None:
        return None
    try:
        folder, filename, there = common.persistence_manager().resolve_deck(ref.filename, ref.folder)
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
    if not there:
        raise not_found(f"There is no deck {filename.removesuffix('.ydk')}")
    return common.persistence_manager().load_deck(filename, folder)


@router.get("/playtest/duels", response_model=List[DuelInfo])
async def list_duels(owner: str = Depends(_owner)) -> List[Dict[str, Any]]:
    """Your running duels, the latest first. They end after a day without a move, and when OpenYuGi restarts."""
    return [{"id": duel.id, "at": datetime.fromtimestamp(duel.touched, timezone.utc).isoformat(timespec="seconds"),
             "turn": duel.engine.state.turn, "setup": duel.setup} for duel in duels.of(owner)]


@router.post("/playtest/duels", response_model=Duel, status_code=201)
async def start_duel(setup: DuelSetup, owner: str = Depends(_owner)) -> Dict[str, Any]:
    """Shuffles both decks and draws five cards each."""
    cards = await common.card_database()

    def start() -> Dict[str, Any]:
        decks = (_deck(setup.you), _deck(setup.other))
        known = {image.id: card for card in cards for image in card.card_images}  # a deck may name another artwork
        duel = playtest_duels.Duel(owner, decks, setup, known | {card.id: card for card in cards})
        with duel.lock:
            duels.add(duel)
            return duel.show()

    try:
        return await _io_bound(start)
    except NotPossible as exc:
        raise _not_possible(exc) from None


@router.get("/playtest/duels/{duel_id}", response_model=Duel)
async def get_duel(duel_id: str, owner: str = Depends(_owner)) -> Dict[str, Any]:
    def show() -> Dict[str, Any]:
        duel = duels.get(duel_id, owner)
        with duel.lock:
            return duel.show()

    try:
        return await _io_bound(show)
    except DuelGone:
        raise _gone() from None


@router.post("/playtest/duels/{duel_id}/actions", response_model=Duel)
async def act(duel_id: str, request: DuelActionRequest, owner: str = Depends(_owner)) -> Dict[str, Any]:
    """Do one thing on the board and get the new board. 409 ``not_possible`` says why it cannot be done; nothing changed then."""
    def work() -> Dict[str, Any]:
        duel = duels.get(duel_id, owner)
        with duel.lock:
            try:
                duel.act(request.do, request.key, page=request.page, seen=request.seen)
            except NotYourStep as exc:
                raise ApiError(409, f"{exc}", "not_your_step", current=duel.show()) from None
            return duel.show()

    try:
        return await _io_bound(work)
    except DuelGone:
        raise _gone() from None
    except NotPossible as exc:
        raise _not_possible(exc) from None


@router.delete("/playtest/duels/{duel_id}", status_code=204)
async def end_duel(duel_id: str, owner: str = Depends(_owner)) -> Response:
    try:
        duels.remove(duel_id, owner)
    except DuelGone:
        raise _gone() from None
    return Response(status_code=204)
