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
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, TypeVar, Union
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status

from src.api.auth import require_method_scope, require_scope
from src.api.models_app import CollectionChange
from src.core import collection_change
from src.core.changelog_manager import changelog_manager
from src.core.collection_change import SavedChange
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


def etags(header: Optional[str]) -> List[str]:
    """The revisions in an ``If-Match`` or ``If-None-Match`` header."""
    return [tag.strip().removeprefix("W/").strip('"') for tag in (header or "").split(",") if tag.strip()]


class _Revision:
    """What a request says about the collection it changes, and its response."""

    summary = False  # answer with ``change`` instead of the whole collection
    change: Optional[Dict[str, Any]] = None

    def __init__(self, if_match: Optional[str], response: Response):
        tags = etags(if_match)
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


async def answer_choice(
    answer: Optional[Literal["summary"]] = Query(None, alias="response", description=(
        "`summary`: answer only with what changed (`CollectionChange`), instead of the whole collection")),
) -> None:
    """Dependency of the routes that change a collection, after :func:`revision_guard`."""
    revision = _revision.get()
    if revision:
        revision.summary = answer == "summary"


def changes_collection(whole: Any) -> Dict[str, Any]:
    """Options of a route that changes a collection: it answers with ``whole`` or, if asked, the summary."""
    return {"response_model": Union[whole, CollectionChange], "dependencies": [Depends(answer_choice)]}


def note_saved(filename: str, saved: SavedChange) -> None:
    """Remember the save for :func:`saved_summary`, and send the new ``ETag``. Call it under the file's lock."""
    revision = _revision.get()
    if revision:
        revision.change = collection_change.summary(filename, saved)
        revision.response.headers["ETag"] = f'"{saved.revision}"'


def note_undo(filename: str, change_id: Union[int, str, None]) -> None:
    """Add to the summary what ``POST /undo`` needs to take this change back. ``change_id``: the number of the change of
    this collection, or the id of an operation."""
    revision = _revision.get()
    if revision and change_id is not None:
        undo_id = change_id if isinstance(change_id, str) else f"{filename}#{change_id}"
        revision.response.headers["X-OpenYuGi-Undo-Id"] = quote(undo_id)  # also for whoever gets the whole collection
        if revision.change is not None:
            revision.change["undo_id"] = undo_id


def saved_summary(warnings: Sequence[str] = ()) -> Optional[CollectionChange]:
    """What the request changed, if it asked for the summary: ``return common.saved_summary() or whole``."""
    revision = _revision.get()
    return CollectionChange(**revision.change, warnings=list(warnings)) if revision and revision.summary and revision.change else None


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


_operations: dict = {}


def operations_service() -> Any:
    """The operations bound to the current persistence manager, as :func:`deck_library`."""
    from src.services import operations

    current, app = persistence_manager(), operations.operations
    # Multi-user: the account's own operations, whose store is the account's persistence. A second Operations for
    # the same folder would take the ledger's lock over from the first, and an undo would then wait for itself.
    own = _resolved(app)
    if own.store is current or _resolved(own.store) is current:
        return own
    found = _operations.get(id(current))
    if found is None or found.store is not current:
        found = _operations[id(current)] = operations.Operations(
            os.path.join(os.path.dirname(os.path.abspath(current.data_dir)), "operations"), ledger=app.ledger, store=current,
            changelog=changelog_manager)
    return found


def bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def collection_gone(filename: str) -> HTTPException:
    """A change names its collection. If that one is gone nothing is changed, and no other one is taken instead."""
    return not_found(f"The collection '{display_name_for(filename)}' was deleted or renamed.")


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
        raise collection_gone(safe_name) from None
    except ValueError as exc:
        raise bad_request(str(exc)) from exc


def _resolved(service: Any) -> Any:
    """The current account's instance behind a per-account stand-in (multi-user); anything else as it is."""
    from src.core.user_scope import UserScoped

    return service.current() if isinstance(service, UserScoped) else service


def persistence_manager() -> PersistenceManager:
    """The current persistence manager: the current account's (tests replace ``common.persistence``)."""
    from src.core.user_scope import UserScoped

    return persistence.current() if isinstance(persistence, UserScoped) else persistence


_deck_libraries: dict = {}


def deck_library() -> DeckLibraryService:
    """Deck library bound to the current persistence manager."""
    current = persistence_manager()
    if _resolved(deck_library_service.persistence) is current:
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
