"""Shared helpers and service handles for the ``/api/v1`` area routers.

Area modules (``routes_collections``, ``routes_decks``, ...) read services
through this module (``common.persistence``, ``common.deck_library()``) so
tests can swap them in one place with ``monkeypatch.setattr(common, ...)``.

Every area router is created with :func:`make_router`, which applies the
default scope rule (GET needs ``read``, mutations need ``write``). Admin routes
add ``dependencies=ADMIN``. Routers are registered in ``src/api/routes.py``.
"""

from __future__ import annotations

import os
from contextvars import ContextVar
from typing import Any, Callable, List, Optional, TypeVar

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status

from src.api.auth import require_method_scope, require_scope
from src.core.changelog_manager import changelog_manager
from src.core.models import ApiCard, Collection
from src.core.persistence import PersistenceManager, RevisionError, persistence, sanitize_collection_filename
from src.services.async_utils import io_bound
from src.services.deck_library import DeckLibraryService, deck_library_service
from src.services.ygo_api import ygo_service
from src.services.yugipedia_service import yugipedia_service

__all__ = [
    "ADMIN", "make_router", "_io_bound", "safe_collection_filename", "filename_for_collection_name",
    "load_collection", "resolve_api_card", "deck_library", "bad_request", "not_found", "conflict",
    "persistence", "changelog_manager", "ygo_service", "yugipedia_service",
]

ADMIN = [Depends(require_scope("admin"))]
COLLECTION_SUFFIXES = (".json", ".yaml", ".yml")

T = TypeVar("T")


def make_router(tag: str, *dependencies: Callable[..., Any]) -> APIRouter:
    """An ``/api/v1`` router with the default per-method scope rule."""
    return APIRouter(prefix="/api/v1", tags=[tag],
                     dependencies=[Depends(require_method_scope), *map(Depends, dependencies)])


class _Revision:
    """What a request says about the collection it changes, and its response."""

    def __init__(self, if_match: Optional[str], response: Response):
        tags = [tag.strip().removeprefix("W/").strip('"') for tag in (if_match or "").split(",") if tag.strip()]
        self.expected = None if not tags or "*" in tags else tags
        self.response = response


_revision: ContextVar[Optional[_Revision]] = ContextVar("collection_revision", default=None)


async def revision_guard(
    response: Response,
    if_match: Optional[str] = Header(None, description="`ETag` of the collection you last saw. A change is refused "
                                                       "with 412 if the collection was changed since."),
) -> None:
    """Router dependency: collection routes send ``ETag`` and honour ``If-Match``."""
    _revision.set(_Revision(if_match, response))


def expected_revision() -> Optional[List[str]]:
    revision = _revision.get()
    return revision.expected if revision else None


def send_revision(filename: str, current: Optional[str] = None) -> None:
    """Add the collection's ``ETag`` to the response. Without ``current``, call it under the file's lock."""
    revision, current = _revision.get(), current or persistence_manager().collection_revision(filename)
    if revision and current:
        revision.response.headers["ETag"] = f'"{current}"'


def revision_changed(exc: RevisionError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_412_PRECONDITION_FAILED, detail=str(exc),
                         headers={"ETag": f'"{exc.current}"'})


async def _io_bound(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run blocking work off the event loop, keeping the request's actor."""
    return await io_bound(func, *args, **kwargs)


def bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def safe_collection_filename(filename: str) -> str:
    """Validate a collection filename (no path parts, encoded or not; known suffix)."""
    try:
        safe_name = sanitize_collection_filename(filename)
    except ValueError:
        raise bad_request("Invalid collection filename") from None
    if safe_name != os.path.basename(safe_name) or not safe_name.endswith(COLLECTION_SUFFIXES):
        raise bad_request("Invalid collection filename")
    return safe_name


def filename_for_collection_name(name: str) -> str:
    filename = name if name.endswith(COLLECTION_SUFFIXES) else f"{name}.json"
    return safe_collection_filename(filename)


def display_name_for(name: str) -> str:
    for suffix in COLLECTION_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


async def load_collection(filename: str) -> Collection:
    safe_name = safe_collection_filename(filename)

    def load() -> Collection:
        collection, revision = persistence_manager().load_with_revision(safe_name)
        send_revision(safe_name, revision)
        return collection

    try:
        return await _io_bound(load)
    except FileNotFoundError:
        raise not_found("Collection not found") from None
    except ValueError as exc:
        raise bad_request(str(exc)) from exc


def persistence_manager() -> PersistenceManager:
    """The current persistence manager (tests replace ``common.persistence``)."""
    return persistence


_deck_libraries: dict = {}


def deck_library() -> DeckLibraryService:
    """Deck library bound to the current persistence manager."""
    current = persistence_manager()
    if deck_library_service.persistence is current:
        return deck_library_service
    library = _deck_libraries.get(id(current))
    if library is None or library.persistence is not current:
        library = _deck_libraries[id(current)] = DeckLibraryService(current)
    return library


async def card_database() -> List[ApiCard]:
    return await ygo_service.load_card_database()


async def resolve_api_card(card_id: int, cards: Optional[List[ApiCard]] = None) -> ApiCard:
    if cards is None:
        cards = await card_database()
    api_card = next((card for card in cards if card.id == card_id), None)
    if api_card is None:
        raise not_found("Card not found in database")
    return api_card
