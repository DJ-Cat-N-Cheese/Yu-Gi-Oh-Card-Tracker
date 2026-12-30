"""Deck routes (``/api/v1/decks``) and deck folders (``/api/v1/deck-folders``).

A deck is addressed by its file name (``My Deck`` or ``My Deck.ydk``) plus the
``folder`` query parameter (``main`` = the root, nested folders as
``Tournament/2026``). Every name and folder is validated against path
traversal (raw, URL-decoded and Unicode-normalized) by ``PersistenceManager``.
All writes go through ``PersistenceManager``/``DeckLibraryService``, which take
the per-file locks and record the history.
"""

from __future__ import annotations

import logging
import unicodedata
from dataclasses import asdict
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple, Union
from urllib.parse import quote, unquote

from fastapi import Header, HTTPException, Query, status
from fastapi.responses import Response

from src.api import common
from src.api.common import ADMIN, _io_bound, bad_request, conflict, make_router, not_found
from src.api.errors import ApiError
from src.api.models import (
    DeckSaveRequest,
    DeckCreateRequest,
    DeckDuplicateRequest,
    DeckMoveRequest,
    DeckRenameRequest,
    FolderCreateRequest,
    FolderNodeModel,
    MessageResponse,
    OwnershipResponse,
)
from src.api.models_decks import (
    DeckBulkMoveRequest,
    DeckBulkRequest,
    DeckBulkResult,
    DeckDeleted,
    DeckFolderChanged,
    DeckFolderDeleted,
    DeckFolderRename,
    DeckFolderStyle,
    DeckDetailsRequest,
    DeckImportOptions,
    DeckImportPreview,
    DeckInfo,
    DeckInfoChanged,
    DeckLastChange,
    DeckListItem,
    DeckPage,
    DeckRestoreRequest,
    CardCopies,
    CardCopiesPage,
    FolderLook,
    DeckProposal,
    DeckProposalDone,
    DeckProposalInput,
    DeckProposalList,
    DeckSuggestion,
    DeckSuggestionDone,
    DeckSuggestionList,
    DeckSuggestionsRequest,
    DeckSummary,
    DeckSummaryRequest,
    PullList,
    ProposalApplyRequest,
    SuggestedChange,
    SuggestionApplyRequest,
)
from src.core.audit import audit
from src.core.models import ApiCard, Collection, Deck
from src.core.persistence import RevisionError, same_name
from src.core.ydk import MAX_CARD_ID
from src.services import deck_copies, deck_export, deck_proposals, deck_rules, deck_suggestions, deck_summary, updates
from src.services.deck_analytics import UNASSIGNED_STORAGE_SENTINEL, compute_filtered_owned_map
from src.services.deck_import_service import fetch_ygoprodeck_deck, validate_ygoprodeck_url
from src.services.deck_library import DeckDetailsUnreadable, FolderNode
from src.services.storage import build_deck_pull_list

logger = logging.getLogger(__name__)
router = make_router("decks")

FOLDER_QUERY = Query("main", description="Folder path; `main` is the root, nested as `Tournament/2026`")


def _deck_path(filename: str, folder: str) -> Tuple[str, str]:
    """``(folder, filename.ydk)`` as they are on the disk; 400 on traversal or invalid names."""
    try:
        clean_folder, clean_name, _ = common.persistence_manager().resolve_deck(filename, folder)
    except ValueError as exc:
        raise ApiError(400, str(exc), "validation_failed") from exc
    return clean_folder, clean_name


def _new_name(name: str) -> str:
    """The file name for a new deck name, as it was typed."""
    try:
        return common.persistence_manager().new_deck_filename(name)
    except ValueError as exc:
        raise ApiError(400, str(exc), "validation_failed", field="name") from exc


def _folder(path: str) -> str:
    try:
        return common.persistence_manager().normalize_deck_group(path)
    except ValueError as exc:
        raise bad_request(str(exc)) from exc


def _deck_exists(folder: str, filename: str) -> bool:
    return common.persistence_manager().resolve_deck(filename, folder)[2]


def _map_errors(exc: Exception) -> HTTPException:
    if isinstance(exc, DeckDetailsUnreadable):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if isinstance(exc, FileNotFoundError):
        return not_found(str(exc) or "Not found")
    if isinstance(exc, FileExistsError):
        return ApiError(409, str(exc) or "Already exists", "name_taken")
    return bad_request(str(exc))


async def _call(func, *args, **kwargs):
    try:
        return await _io_bound(func, *args, **kwargs)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        raise _map_errors(exc) from exc


async def _change(func, *args, **kwargs) -> Tuple[Any, Optional[str]]:
    """A change of decks, and the id ``POST /undo`` takes it back with."""
    def work() -> Tuple[Any, Optional[str]]:
        with common.deck_library().undo.operation() as operation:
            result = func(*args, **kwargs)
        return result, None if operation.undoes else operation.id  # bringing back what was deleted was an undo itself

    return await _call(work)


def _summary(entry: Any) -> DeckInfo:
    return DeckInfo(**{name: getattr(entry, name) for name in DeckInfo.model_fields})


def _node(node: FolderNode) -> FolderNodeModel:
    return FolderNodeModel(
        path=node.path, name=node.name, depth=node.depth, direct_count=node.direct_count,
        total_count=node.total_count, color=node.color, icon=node.icon, description=node.description,
        children=[_node(child) for child in node.children],
    )


async def _cards() -> Tuple[Dict[int, ApiCard], Dict[int, int]]:
    cards = await common.card_database()
    return {card.id: card for card in cards}, deck_export.alt_art_lookup(cards)


def _expected(if_match: Optional[str]) -> Optional[List[str]]:
    """The revisions a request may replace; ``None``: any."""
    tags = common.etags(if_match)
    return tags if tags and "*" not in tags else None


async def _detail(folder: str, filename: str, deck: Deck, response: Optional[Response] = None, undo_id: Optional[str] = None) -> DeckPage:
    if response is not None:
        response.headers["ETag"] = f'"{deck._revision}"'
    cards_by_id, alt_art = await _cards()
    meta = await _entry(folder, filename)
    ids = deck.main + deck.extra + deck.side
    unknown = sorted({cid for cid in ids if cid not in cards_by_id and cid not in alt_art})
    return DeckPage(
        folder=folder, filename=filename, name=filename[:-4], revision=deck._revision or "", main=deck.main, extra=deck.extra, side=deck.side,
        metadata=_summary(meta) if meta else None, warnings=deck_export.validate_deck_size(deck),
        unknown_card_ids=unknown, undo_id=undo_id, last_change=await _io_bound(_last_change, folder, filename),
    )


def _last_change(folder: str, filename: str) -> Optional[DeckLastChange]:
    library, key = common.deck_library(), f"{folder}/{filename}"
    undo = library.undo
    found = undo.last_of_cards(key)
    if found is None or found.id is None or library.content(key) != found.parts[0]["after"]:  # changed another way since
        return None
    by = {"by": found.by.get("name", ""), "by_key": found.by.get("kind") == "api_key", "source": found.by.get("source")} if found.by else {}
    return DeckLastChange(undo_id=found.id, summary=found.summary, reason=undo.problem(found), at=found.at / 1e9, before=undo.cards_before(found), **by)


async def _entry(folder: str, filename: str) -> Any:
    entries = await _io_bound(common.deck_library().list_deck_entries, folder=folder, include_subfolders=False)
    return next((entry for entry in entries if entry.filename == filename), None)


async def _load(folder: str, filename: str) -> Deck:
    try:
        return await _io_bound(common.persistence_manager().load_deck, filename, folder)
    except FileNotFoundError:
        raise not_found("Deck not found") from None
    except ValueError as exc:
        raise bad_request(str(exc)) from exc


# --------------------------------------------------------------------------- deck summary

BANLIST = Query(None, max_length=100, description=(
    "A ban list, or a family such as `TCG` for its newest one; empty: no list. Default: the list chosen for the deck"))


class _Counting:
    """What all decks of one request are counted with."""

    def __init__(self, catalog: deck_summary.Catalog, owned: Optional[Mapping[int, int]]) -> None:
        self.catalog, self.owned = catalog, owned
        self.prices = deck_summary.Prices(updates.shown_prices, catalog)
        self.lists = deck_rules.ban_lists.all()

    def ban_list(self, choice: Optional[str]) -> Optional[deck_rules.BanList]:
        return deck_rules.find(choice, self.lists) if choice else None

    def summary(self, deck: Deck, choice: Optional[str], cover: Optional[int], *, page: bool) -> DeckSummary:
        found = self.ban_list(choice)
        facts = deck_summary.summarize(deck, self.catalog, ban_list=found, owned_map=self.owned, prices=self.prices,
                                       cover=cover, with_cards=page)
        if choice and found is None:
            facts["legality"]["unavailable"] = choice
        return DeckSummary(**facts)


ALL = "*"
COUNTED = "Collection file to count owned and missing copies from; `*`: all of them together"


async def _counted(collection: Optional[str]) -> Optional[Collection]:
    """The collection that owned copies are counted in."""
    if collection != ALL:
        return await common.load_collection(collection) if collection else None
    files = await _io_bound(common.persistence_manager().list_collections)
    return Collection(name="All collections", cards=[card for file in files for card in (await common.load_collection(file)).cards])


async def _counting(collection: Optional[str], storage: Optional[str]) -> _Counting:
    cards = await common.card_database()
    loaded = await _counted(collection)

    def prepare() -> _Counting:
        catalog = deck_summary.catalog_of(cards)
        owned = compute_filtered_owned_map(loaded, storage, catalog.alt_art) if loaded is not None else None
        return _Counting(catalog, owned)

    return await _io_bound(prepare)


def _summarize_entries(entries: List[Any], counting: _Counting, banlist: Optional[str]) -> List[DeckListItem]:
    """Each deck on its own: one that cannot be read is listed as such and never costs the others."""
    items = []
    for entry in entries:
        choice = entry.banlist if entry.banlist is not None else banlist
        summary, unreadable = None, None
        try:
            deck = common.persistence_manager().load_deck(entry.filename, entry.folder)
            summary = counting.summary(deck, choice, entry.chosen_cover_id, page=False)
        except FileNotFoundError:  # deleted since the list was read
            continue
        except (OSError, ValueError) as exc:
            unreadable = getattr(exc, "strerror", None) or str(exc)
        except Exception:
            logger.exception("Deck %s could not be summarized", entry.key)
            unreadable = "This deck cannot be shown"
        items.append(DeckListItem(**_summary(entry).model_dump(), summary=summary, unreadable=unreadable))
    return items


@router.post("/decks/summary", response_model=DeckSummary)
async def summarize_deck(request: DeckSummaryRequest) -> DeckSummary:
    """The summary of cards that need not be saved. Saves nothing."""
    counting = await _counting(request.collection, request.storage)
    deck = Deck(main=request.main, extra=request.extra, side=request.side)
    return await _io_bound(counting.summary, deck, request.banlist, request.cover_card_id, page=True)


@router.get("/decks/{filename}/summary", response_model=DeckSummary)
async def get_deck_summary(
    filename: str,
    collection: Optional[str] = Query(None, description=COUNTED),
    storage: Optional[str] = Query(None, description="Only count copies in this storage (`__UNASSIGNED__` = none)"),
    banlist: Optional[str] = BANLIST,
    folder: str = FOLDER_QUERY,
) -> DeckSummary:
    """What the deck consists of, whether a ban list allows it, and what is owned, missing and what that costs."""
    folder, filename = _deck_path(filename, folder)
    deck = await _load(folder, filename)
    entry = await _entry(folder, filename)
    counting = await _counting(collection, storage)
    choice = banlist if banlist is not None else entry.banlist if entry else None
    return await _io_bound(counting.summary, deck, choice, entry.chosen_cover_id if entry else None, page=True)


@router.get("/decks/{filename}/pull-list", response_model=PullList)
async def get_pull_list(
    filename: str,
    collection: str = Query(..., description="Collection file, e.g. `main.json`"),
    folder: str = FOLDER_QUERY,
) -> Any:
    """Which copies to take out of which storage for this deck, and which are missing."""
    folder, filename = _deck_path(filename, folder)
    deck = await _load(folder, filename)
    loaded = await common.load_collection(collection)
    cards = await common.card_database()
    return await _io_bound(lambda: asdict(build_deck_pull_list(deck, loaded, {card.id: card for card in cards})))


# --------------------------------------------------------------------------- listing


@router.get("/decks", response_model=Union[List[DeckListItem], List[DeckInfo]])
async def list_decks(
    folder: Optional[str] = Query(None, description="Only this folder (and its subfolders unless include_subfolders=false)"),
    include_subfolders: bool = True,
    q: str = Query("", description="Text search over name, folder, notes, format and tags"),
    tag: Optional[str] = None,
    favorites_only: bool = False,
    sort: Literal["favorites_updated", "name", "name_desc", "updated", "ownership", "size"] = "favorites_updated",
    collection: Optional[str] = Query(None, description=COUNTED),
    storage: Optional[str] = Query(None, description="Only count copies in this storage (`__UNASSIGNED__` = none)"),
    summary: bool = Query(False, description="Add what each deck consists of, whether it is allowed and what is missing"),
    banlist: Optional[str] = Query(None, max_length=100, description=(
        "With `summary`: the ban list for decks without a list of their own, as in `/decks/{filename}/summary`")),
) -> Union[List[DeckListItem], List[DeckInfo]]:
    clean_folder = _folder(folder) if folder is not None else None
    owned_map: Optional[Mapping[int, int]] = None
    alt_art: Optional[Mapping[int, int]] = None
    counting = await _counting(collection, storage) if summary else None
    if counting:
        owned_map, alt_art = counting.owned, counting.catalog.alt_art
    elif collection:
        loaded = await _counted(collection)
        _, alt_art = await _cards()
        owned_map = compute_filtered_owned_map(loaded, storage, alt_art)
    entries = await _call(
        common.deck_library().list_deck_entries, folder=clean_folder, include_subfolders=include_subfolders,
        favorites_only=favorites_only, search_query=q, tag=tag, sort_by=sort, owned_map=owned_map,
        alt_art_map=alt_art,
    )
    if counting:
        return await _io_bound(_summarize_entries, entries, counting, banlist)
    return [_summary(entry) for entry in entries]


@router.get("/decks/tree", response_model=List[FolderNodeModel])
async def deck_folder_tree() -> List[FolderNodeModel]:
    """All deck folders as a tree (``main`` first) with direct and total deck counts."""
    library = common.deck_library()
    nodes = [_node(node) for node in await _io_bound(library.get_folder_tree)]
    nodes[0].problem = await _io_bound(library.details_problem)
    return nodes


# --------------------------------------------------------------------------- create, import


@router.post("/decks", response_model=DeckPage, status_code=status.HTTP_201_CREATED)
async def create_deck(request: DeckCreateRequest) -> DeckPage:
    folder, filename = _deck_path(request.name, request.folder)
    deck = Deck(name=filename[:-4], main=request.main, extra=request.extra, side=request.side)
    _, undo_id = await _change(common.deck_library().add_deck, deck, filename, folder)
    return await _detail(folder, filename, deck, undo_id=undo_id)


async def _deck_to_import(request: DeckImportOptions) -> Tuple[Deck, str]:
    """The deck in the request or behind its link, and its name."""
    if request.ydk is not None and not request.ydk.strip() and not request.url:
        raise bad_request("The file is empty.")
    if bool(request.ydk) == bool(request.url):
        raise bad_request("Give exactly one of ydk or url")
    if request.url:
        try:
            url = validate_ygoprodeck_url(request.url)
        except ValueError as exc:
            raise bad_request(str(exc)) from exc
        try:
            fetched = await fetch_ygoprodeck_deck(url)
        except ValueError as exc:
            raise bad_request(str(exc)) from exc
        except Exception as exc:
            logger.warning("Deck link %s could not be read: %s", url, exc)
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                                detail="YGOPRODeck did not answer. Try again in a moment.") from exc
        if fetched is None:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="YGOPRODeck returned no deck")
        deck = fetched
        name = request.name or deck.name
    else:
        try:
            deck = deck_export.parse_ydk(request.ydk or "")
        except ValueError as exc:
            raise bad_request(str(exc)) from exc
        if not (deck.main or deck.extra or deck.side):
            raise bad_request("The file has no card numbers in it.")
        name = request.name or "Imported Deck"
    if any(len(getattr(deck, s)) > 200 for s in deck_export.SECTIONS):
        raise bad_request("Deck is too large")
    if any(not 1 <= card <= MAX_CARD_ID for s in deck_export.SECTIONS for card in getattr(deck, s)):
        raise bad_request("The deck has numbers that are not card ids")
    return deck, _clean_deck_name(name)


def _free_filename(folder: str, filename: str) -> str:
    return common.persistence_manager().free_deck_name(folder, filename)


@router.post("/decks/import", response_model=Union[DeckPage, DeckImportPreview], status_code=status.HTTP_201_CREATED,
             responses={200: {"model": DeckImportPreview, "description": "With `preview`: nothing was saved"}})
async def import_deck(
    request: DeckImportOptions, response: Response,
    preview: bool = Query(False, description="Only say what would be saved"),
) -> Union[DeckPage, DeckImportPreview]:
    """Import a deck from YDK text or a YGOPRODeck link into ``folder``."""
    deck, clean_name = await _deck_to_import(request)
    folder, filename = _deck_path(clean_name, request.folder)
    exists = await _io_bound(_deck_exists, folder, filename)
    if preview:
        cards_by_id, alt_art = await _cards()
        ids = deck.main + deck.extra + deck.side
        unknown = [card for card in ids if card not in cards_by_id and card not in alt_art]
        response.status_code = status.HTTP_200_OK
        return DeckImportPreview(
            name=filename[:-4], folder=folder, exists=exists, main=deck.main, extra=deck.extra, side=deck.side,
            free_name=(await _io_bound(_free_filename, folder, filename))[:-4], total=len(ids),
            known=len(ids) - len(unknown), unknown_card_ids=sorted(set(unknown)))
    text = deck_export.deck_to_ydk(deck)
    if request.overwrite and exists:
        _, undo_id = await _change(common.deck_library().save_content, text, filename, folder, "Replaced the deck")
    else:
        filename, undo_id = await _change(common.deck_library().add_deck, text, filename, folder, next_free=request.keep_both)
    return await _detail(folder, filename, await _load(folder, filename), undo_id=undo_id)


def _bulk_items(request: DeckBulkRequest) -> List[Tuple[str, str]]:
    """The decks of the request, each once, all with valid names."""
    return list(dict.fromkeys(_deck_path(deck.filename, deck.folder) for deck in request.decks))


def _bulk_result(done: List[Tuple[str, str]], errors: List[Dict[str, str]], undo_id: Optional[str]) -> DeckBulkResult:
    return DeckBulkResult(done=[{"folder": folder, "filename": name} for folder, name in done], errors=errors, undo_id=undo_id)


@router.post("/decks/bulk-move", response_model=DeckBulkResult)
async def move_decks(request: DeckBulkMoveRequest) -> DeckBulkResult:
    """Move several decks into one folder. A deck that cannot be moved stays where it is and is named in ``errors``."""
    items, destination = _bulk_items(request), _folder(request.destination_folder)

    def move() -> Dict[str, Any]:
        with audit.batch("deck.bulk_move"):
            return common.deck_library().bulk_move_decks(items, destination)

    result, undo_id = await _change(move)
    return _bulk_result(result["moved"], result["errors"], undo_id)


@router.post("/decks/bulk-delete", response_model=DeckBulkResult, dependencies=ADMIN)
async def delete_decks(request: DeckBulkRequest) -> DeckBulkResult:
    """Delete several decks (admin). ``undo`` brings them back."""
    items = _bulk_items(request)
    present = await _io_bound(lambda: [item for item in items if _deck_exists(*item)])

    def delete() -> Dict[str, Any]:
        with audit.batch("deck.bulk_delete"):
            return common.deck_library().bulk_delete_decks(present)

    result, undo_id = await _change(delete)
    gone = [{"folder": folder, "filename": name, "error": "Deck not found"} for folder, name in items
            if (folder, name) not in present]
    answer = _bulk_result(result["deleted"], result["errors"] + gone, undo_id)
    answer.undo = result["undo"]
    return answer


@router.post("/decks/restore", response_model=DeckBulkResult)
async def restore_decks(request: DeckRestoreRequest) -> DeckBulkResult:
    """Bring deleted decks back exactly as they were, with folder, tags, notes, cover, favorite and ban list.

    A deck whose name is taken by now is not brought back and is named in ``errors``.
    """
    def restore() -> Dict[str, Any]:
        with audit.batch("deck.restore"):
            return common.deck_library().restore_decks(request.undo)

    result, undo_id = await _change(restore)
    return _bulk_result(result["restored"], result["errors"], undo_id)


def _clean_deck_name(name: str) -> str:
    """A file-safe deck name from a free title (YGOPRODeck titles may contain ':' or '/')."""
    # Letters that stand for a path sign, such as "…" for "..", are refused in a name as well.
    text = "".join(c if unicodedata.normalize("NFKC", c).isprintable() else " " for c in str(name) if c not in '/\\:*?"<>|')
    text = "".join(" " if any(sign in unicodedata.normalize("NFKC", c) for sign in ("/", "\\", ":", "..")) else c for c in text)
    if unquote(text) != text:
        text = text.replace("%", " ")
    while ".." in unicodedata.normalize("NFKC", text):
        text = text.replace("..", ".") if ".." in text else unicodedata.normalize("NFKC", text)
    cleaned = " ".join(text.split()).lstrip(". ")[:120]
    cleaned = cleaned.encode("utf-8", "ignore")[:200].decode("utf-8", "ignore").strip()
    try:
        common.persistence_manager().new_deck_filename(cleaned)
    except ValueError:
        return "Imported Deck"
    return cleaned


# --------------------------------------------------------------------------- one deck


@router.get("/decks/{filename}", response_model=DeckPage)
async def get_deck(filename: str, response: Response, folder: str = FOLDER_QUERY) -> DeckPage:
    folder, filename = _deck_path(filename, folder)
    return await _detail(folder, filename, await _load(folder, filename), response)


@router.put("/decks/{filename}", response_model=DeckPage)
async def save_deck(
    filename: str, request: DeckSaveRequest, response: Response, folder: str = FOLDER_QUERY,
    if_match: Optional[str] = Header(None, description="The deck's `revision` you last saw. If it was changed since, "
                                                       "nothing is saved: 412 with the deck as it is now in `current` "
                                                       "(null: it is gone)"),
) -> DeckPage:
    """Create or replace the deck's cards (``main``, ``extra``, ``side`` lists of card ids). Replacing needs all three
    lists; a new deck needs at least one."""
    folder, filename = _deck_path(filename, folder)
    missing = [part for part in ("main", "extra", "side") if part not in request.model_fields_set]
    if missing and (len(missing) == 3 or await _io_bound(_deck_exists, folder, filename)):
        raise HTTPException(status_code=422, detail=f"Nothing was saved. Send the list {', '.join(missing)} too; "
                                                    "an empty list is sent as []")
    deck = Deck(name=filename[:-4], main=request.main, extra=request.extra, side=request.side)
    expected = _expected(if_match)
    if expected is None and not await _io_bound(_deck_exists, folder, filename):
        _, undo_id = await _change(common.deck_library().add_deck, deck, filename, folder)
        return await _detail(folder, filename, deck, response, undo_id)

    def save() -> Optional[str]:
        with common.deck_library().undo.operation() as operation:
            common.deck_library().save_cards(deck, filename, folder, expected=expected)
        return operation.id

    try:
        undo_id = await _io_bound(save)
    except RevisionError as exc:
        current = await _detail(folder, filename, await _load(folder, filename)) if exc.current else None
        raise ApiError(status.HTTP_412_PRECONDITION_FAILED, str(exc), "revision_changed", current=current) from exc
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        if isinstance(exc, FileNotFoundError) and expected is not None:
            raise ApiError(status.HTTP_412_PRECONDITION_FAILED, "The deck was deleted, moved or renamed since you saw it", "revision_changed") from exc
        raise _map_errors(exc) from exc
    return await _detail(folder, filename, deck, response, undo_id)


@router.delete("/decks/{filename}", response_model=DeckDeleted, dependencies=ADMIN)
async def delete_deck(filename: str, folder: str = FOLDER_QUERY) -> DeckDeleted:
    """Delete a deck (admin). ``undo`` brings it back."""
    folder, filename = _deck_path(filename, folder)
    if not await _io_bound(_deck_exists, folder, filename):
        raise not_found("Deck not found")
    result, undo_id = await _change(common.deck_library().bulk_delete_decks, [(folder, filename)])
    if result["errors"]:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=result["errors"][0]["error"])
    return DeckDeleted(message="Deck deleted", undo=result["undo"], undo_id=undo_id)


@router.patch("/decks/{filename}/metadata", response_model=DeckInfoChanged)
async def update_deck_metadata(filename: str, request: DeckDetailsRequest, folder: str = FOLDER_QUERY) -> DeckInfoChanged:
    """Favorite, tags, notes, format label, cover card and ban list."""
    folder, filename = _deck_path(filename, folder)
    if not await _io_bound(_deck_exists, folder, filename):
        raise not_found("Deck not found")
    given = request.model_dump(exclude_unset=True)
    expected = given.pop("expected", None)
    if not given:
        raise bad_request("No changes given")
    if given.get("banlist"):
        lists = await _io_bound(deck_rules.ban_lists.all)
        if deck_rules.find(given["banlist"], lists) is None:
            raise not_found("There is no such ban list")
    # null puts the cover and the ban list back to "never chosen"; for the others it means "unchanged"
    changes = {name: value for name, value in given.items() if value is not None or name in ("cover_card_id", "banlist")}
    if "format_label" in changes:
        changes["format_label"] = changes["format_label"].strip()
    _, undo_id = await _change(common.deck_library().update_details, filename, folder, changes, expected)
    return DeckInfoChanged(**dict(_summary(await _entry(folder, filename))), undo_id=undo_id)


@router.post("/decks/{filename}/rename", response_model=DeckPage)
async def rename_deck(filename: str, request: DeckRenameRequest, folder: str = FOLDER_QUERY) -> DeckPage:
    folder, filename = _deck_path(filename, folder)
    new_filename = _new_name(request.new_name)
    await _load(folder, filename)  # a file the answer cannot show is refused before anything changes
    renamed, undo_id = await _change(common.deck_library().rename_deck, filename, new_filename, folder)
    return await _detail(folder, renamed, await _load(folder, renamed), undo_id=undo_id)


@router.post("/decks/{filename}/move", response_model=DeckPage)
async def move_deck(filename: str, request: DeckMoveRequest, folder: str = FOLDER_QUERY) -> DeckPage:
    folder, filename = _deck_path(filename, folder)
    destination = _folder(request.destination_folder)
    await _load(folder, filename)
    _, undo_id = await _change(common.deck_library().move_deck, filename, folder, destination)
    return await _detail(destination, filename, await _load(destination, filename), undo_id=undo_id)


@router.post("/decks/{filename}/duplicate", response_model=DeckPage, status_code=status.HTTP_201_CREATED)
async def duplicate_deck(filename: str, request: DeckDuplicateRequest, folder: str = FOLDER_QUERY) -> DeckPage:
    folder, filename = _deck_path(filename, folder)
    target = _folder(request.target_folder) if request.target_folder is not None else folder
    new_filename = _new_name(request.new_name) if request.new_name else None
    await _load(folder, filename)
    created, undo_id = await _change(common.deck_library().duplicate_deck, filename, new_filename, folder, target)
    return await _detail(target, created, await _load(target, created), undo_id=undo_id)


# --------------------------------------------------------------------------- suggestions


def _suggestions() -> deck_suggestions.DeckSuggestions:
    return deck_suggestions.DeckSuggestions(common.deck_library())


async def _catalog() -> deck_summary.Catalog:
    return await _io_bound(deck_summary.catalog_of, await common.card_database())


def _suggestion_list(folder: str, filename: str, catalog: deck_summary.Catalog) -> DeckSuggestionList:
    deck, found = _suggestions().of(folder, filename)
    rows = []
    for one in sorted(found, key=lambda one: (one.state != "open", -(one.decided_at or 0))):
        is_open = one.state == "open"
        rows.append(DeckSuggestion(
            **one.model_dump(include={"id", "asked", "reason", "by", "by_key", "at", "state", "decided_at"}),
            changes=[SuggestedChange(**change.model_dump(), name=catalog.name(catalog.card_id(change.card_id))) for change in one.changes],
            deck_changed=is_open and one.revision != deck._revision,
            problem=deck_suggestions.apply_problem(deck, one, catalog) if is_open else deck_suggestions.undo_problem(deck, one),
        ))
    return DeckSuggestionList(revision=deck._revision or "", suggestions=rows)


async def _decide(folder: str, filename: str, func, *args) -> Any:
    try:
        return await _io_bound(func, folder, filename, *args)
    except RevisionError as exc:
        current = await _detail(folder, filename, await _load(folder, filename)) if exc.current else None
        raise ApiError(status.HTTP_412_PRECONDITION_FAILED, "The deck was changed since you saw it", "revision_changed", current=current) from exc
    except deck_suggestions.DeckChangedSince as exc:
        raise ApiError(status.HTTP_409_CONFLICT, str(exc), "already_decided" if isinstance(exc, deck_suggestions.AlreadyDecided) else "deck_changed") from exc
    except deck_suggestions.TooMany as exc:
        raise ApiError(status.HTTP_409_CONFLICT, str(exc), "too_many_suggestions") from exc
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        raise _map_errors(exc) from exc


async def _decided(folder: str, filename: str, catalog: deck_summary.Catalog) -> DeckSuggestionDone:
    left = await _call(_suggestion_list, folder, filename, catalog)
    return DeckSuggestionDone(**dict(left), deck=await _detail(folder, filename, await _load(folder, filename)))


@router.get("/decks/{filename}/suggestions", response_model=DeckSuggestionList)
async def list_deck_suggestions(filename: str, folder: str = FOLDER_QUERY) -> DeckSuggestionList:
    """What an assistant suggested for a deck. Nothing of it is in the deck before a person applies it."""
    folder, filename = _deck_path(filename, folder)
    return await _call(_suggestion_list, folder, filename, await _catalog())


@router.post("/decks/{filename}/suggestions", response_model=DeckSuggestionList, status_code=status.HTTP_201_CREATED)
async def add_deck_suggestions(filename: str, request: DeckSuggestionsRequest, folder: str = FOLDER_QUERY) -> DeckSuggestionList:
    """Suggest changes to a deck. The deck stays as it is; a person sees each suggestion with its reason and decides.

    All of them are stored, or none. At most 30 may be open for one deck."""
    folder, filename = _deck_path(filename, folder)
    catalog = await _catalog()
    wanted = [(one.reason, one.changes) for one in request.suggestions]
    await _decide(folder, filename, _suggestions().add, request.asked, wanted, catalog, request.revision)
    return await _call(_suggestion_list, folder, filename, catalog)


@router.post("/decks/{filename}/suggestions/{suggestion_id}/apply", response_model=DeckSuggestionDone)
async def apply_deck_suggestion(filename: str, suggestion_id: str, request: SuggestionApplyRequest,
                                folder: str = FOLDER_QUERY) -> DeckSuggestionDone:
    """Change the deck as suggested, for the person who decided it. 409 `deck_changed`: the deck is another one than the
    suggestion was made for; say so, and send `although_changed` if it is still wanted."""
    folder, filename = _deck_path(filename, folder)
    catalog = await _catalog()
    await _decide(folder, filename, _suggestions().apply, suggestion_id, request.revision, request.although_changed, catalog)
    return await _decided(folder, filename, catalog)


@router.post("/decks/{filename}/suggestions/{suggestion_id}/dismiss", response_model=DeckSuggestionList)
async def dismiss_deck_suggestion(filename: str, suggestion_id: str, folder: str = FOLDER_QUERY) -> DeckSuggestionList:
    folder, filename = _deck_path(filename, folder)
    await _decide(folder, filename, _suggestions().dismiss, suggestion_id)
    return await _call(_suggestion_list, folder, filename, await _catalog())


@router.post("/decks/{filename}/suggestions/{suggestion_id}/undo", response_model=DeckSuggestionDone)
async def undo_deck_suggestion(filename: str, suggestion_id: str, folder: str = FOLDER_QUERY) -> DeckSuggestionDone:
    """The suggestion is open again. If it was applied, the deck gets the cards it had before; 409 if it was changed since."""
    folder, filename = _deck_path(filename, folder)
    undo_id = await _decide(folder, filename, _suggestions().undo, suggestion_id)
    done = await _decided(folder, filename, await _catalog())
    return done.model_copy(update={"undo_id": undo_id})


# --------------------------------------------------------------------------- whole new decks an assistant proposes


def _proposals() -> deck_proposals.DeckProposals:
    return deck_proposals.DeckProposals(common.deck_library())


async def _on_proposals(func, *args) -> Any:
    try:
        return await _io_bound(func, *args)
    except deck_proposals.ProposalsUnreadable as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except deck_suggestions.DeckChangedSince as exc:
        raise ApiError(status.HTTP_409_CONFLICT, str(exc), "already_decided" if isinstance(exc, deck_suggestions.AlreadyDecided) else "deck_changed") from exc
    except deck_suggestions.TooMany as exc:
        raise ApiError(status.HTTP_409_CONFLICT, str(exc), "too_many_proposals") from exc
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        raise _map_errors(exc) from exc


def _proposal_rows() -> List[DeckProposal]:
    service = _proposals()
    rows = service.all()
    places = {one.id: service.place_of(one) for one in rows}
    return [DeckProposal(
        **one.model_dump(include={"id", "name", "asked", "reason", "by", "by_key", "at", "state", "decided_at"}), **one.cards,
        deck={"folder": place[0], "filename": place[1]} if (place := places[one.id]) else None, problem=service.undo_problem(one),
    ) for one in rows]


async def _proposal_list() -> DeckProposalList:
    return DeckProposalList(proposals=await _on_proposals(_proposal_rows))


@router.get("/deck-proposals", response_model=DeckProposalList)
async def list_deck_proposals() -> DeckProposalList:
    """New decks an assistant proposed. None of them is a deck before a person applies it."""
    return await _proposal_list()


@router.post("/deck-proposals", response_model=DeckProposalList, status_code=status.HTTP_201_CREATED)
async def propose_deck(request: DeckProposalInput) -> DeckProposalList:
    """Propose a whole new deck. Nothing is saved among the decks; a person sees it with its reason and decides.

    At most 10 may be open. 400 names every card that is unknown, in the wrong part or there more than three times."""
    cards = {"main": request.main, "extra": request.extra, "side": request.side}
    await _on_proposals(_proposals().add, request.name, request.asked, request.reason, cards, await _catalog())
    return await _proposal_list()


@router.post("/deck-proposals/{proposal_id}/apply", response_model=DeckProposalDone)
async def apply_deck_proposal(proposal_id: str, request: ProposalApplyRequest) -> DeckProposalDone:
    """Make a deck of it, for the person who decided it. It never replaces a deck."""
    folder = _folder(request.folder)
    if request.name is not None:
        filename = _new_name(request.name)
    else:
        proposed = next((row.name for row in (await _proposal_list()).proposals if row.id == proposal_id), "")
        filename = await _io_bound(_free_filename, folder, _new_name(_clean_deck_name(proposed)))
    folder, filename = await _on_proposals(_proposals().apply, proposal_id, filename, folder)
    left = await _proposal_list()
    return DeckProposalDone(**dict(left), deck=await _detail(folder, filename, await _load(folder, filename)))


@router.post("/deck-proposals/{proposal_id}/dismiss", response_model=DeckProposalList)
async def dismiss_deck_proposal(proposal_id: str) -> DeckProposalList:
    await _on_proposals(_proposals().dismiss, proposal_id)
    return await _proposal_list()


@router.post("/deck-proposals/{proposal_id}/undo", response_model=DeckProposalList)
async def undo_deck_proposal(proposal_id: str) -> DeckProposalList:
    """The proposal is open again. The deck that was made of it is removed; 409 if anything about it was changed since."""
    await _on_proposals(_proposals().undo, proposal_id)
    return await _proposal_list()


@router.get("/deck-copies", response_model=CardCopiesPage)
async def list_card_copies(
    collection: str = Query(..., description="Collection file, e.g. `main.json`"),
    deck: Optional[str] = Query(None, description="Copies in this deck count as free: for changing it"),
    folder: str = FOLDER_QUERY,
    q: str = Query("", max_length=200, description="Part of the card name"),
    archetype: str = Query("", max_length=200),
    type: str = Query("", max_length=100, description="Part of the card type, e.g. `Trap` or `Synchro`"),
    card_id: List[int] = Query([], max_length=200, description="Only these cards, also those not owned"),
    only_free: bool = Query(False, description="Leave out cards without a free copy"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> CardCopiesPage:
    """The cards of a collection with the copies that no other deck uses."""
    without = _deck_path(deck, folder) if deck is not None else None
    if without is not None and not await _io_bound(_deck_exists, *without):
        raise not_found("Deck not found")
    loaded, catalog = await common.load_collection(collection), await _catalog()

    def count() -> CardCopiesPage:
        decks, unreadable = [], 0
        for entry in common.deck_library().list_deck_entries():
            if (entry.folder, entry.filename) == without:
                continue
            try:
                decks.append(common.persistence_manager().load_deck(entry.filename, entry.folder))
            except FileNotFoundError:  # deleted since the list was read
                continue
            except (OSError, ValueError):
                unreadable += 1
        rows = deck_copies.count(compute_filtered_owned_map(loaded, None, catalog.alt_art), decks, catalog, query=q,
                                 archetype=archetype, card_type=type, card_ids=card_id, only_free=only_free)
        return CardCopiesPage(total=len(rows), unreadable_decks=unreadable, cards=[
            CardCopies(**asdict(row), free=row.free) for row in rows[offset:offset + limit]])

    return await _io_bound(count)


# --------------------------------------------------------------------------- ownership and export


async def _ownership(folder: str, filename: str, collection: Optional[str], storage: Optional[str]):
    deck = await _load(folder, filename)
    cards_by_id, alt_art = await _cards()
    loaded = await _counted(collection)
    name = loaded.name if loaded and collection == ALL else common.safe_collection_filename(collection) if collection else None
    report = deck_export.ownership(deck, loaded, cards_by_id, alt_art, collection_name=name, storage=storage)
    return deck, report, alt_art


@router.get("/decks/{filename}/ownership", response_model=OwnershipResponse)
async def deck_ownership(
    filename: str,
    collection: str = Query(..., description="Collection file, e.g. `main.json`"),
    storage: Optional[str] = Query(None, description=f"Only copies in this storage (`{UNASSIGNED_STORAGE_SENTINEL}` = none)"),
    folder: str = FOLDER_QUERY,
) -> OwnershipResponse:
    """Needed, owned and missing copies per card (alternate arts count as their base card)."""
    folder, filename = _deck_path(filename, folder)
    _, report, _ = await _ownership(folder, filename, collection, storage)
    return OwnershipResponse(**report.as_dict())


@router.get("/decks/{filename}/export", response_class=Response,
            responses={200: {"content": {"text/plain": {}, "text/csv": {}, "application/json": {}}}})
async def export_deck(
    filename: str,
    format: Literal["ydk", "csv", "json", "cardmarket"] = "ydk",
    scope: Literal["full", "missing"] = Query("full", description="`missing` needs `collection`"),
    collection: Optional[str] = None,
    storage: Optional[str] = None,
    folder: str = FOLDER_QUERY,
) -> Response:
    """Export as YDK, CSV, JSON or a Cardmarket wants list (``<qty> <name>`` lines).

    ``scope=missing`` exports only the copies not owned in ``collection``.
    """
    folder, filename = _deck_path(filename, folder)
    if scope == "missing" and not collection:
        raise bad_request("scope=missing needs a collection")
    deck, report, alt_art = await _ownership(folder, filename, collection, storage)
    stem = filename[:-4]
    if format == "ydk":
        target = deck_export.missing_deck(deck, report, alt_art) if scope == "missing" else deck
        body, media, ext = deck_export.deck_to_ydk(target), "text/plain", "ydk"
    else:
        rows = deck_export.export_rows(report, scope)
        if format == "csv":
            body, media, ext = deck_export.rows_to_csv(rows), "text/csv", "csv"
        elif format == "json":
            body, media, ext = deck_export.rows_to_json(rows), "application/json", "json"
        else:
            body, media, ext = deck_export.rows_to_cardmarket(rows), "text/plain", "txt"
    disposition = f"attachment; filename*=UTF-8''{quote(f'{stem}_{scope}.{ext}')}"
    return Response(body, media_type=f"{media}; charset=utf-8", headers={"Content-Disposition": disposition})


# --------------------------------------------------------------------------- folders


@router.get("/deck-folders", response_model=List[FolderNodeModel])
async def list_deck_folders() -> List[FolderNodeModel]:
    """Same as ``GET /decks/tree``."""
    return await deck_folder_tree()


@router.post("/deck-folders", response_model=DeckFolderChanged, status_code=status.HTTP_201_CREATED)
async def create_deck_folder(request: FolderCreateRequest) -> DeckFolderChanged:
    """Create a folder (parents are created too); nesting is limited to 5 levels."""
    path = _folder(request.path)
    if path == "main":
        raise bad_request("'main' is the root folder")
    library = common.deck_library()
    existing = await _io_bound(common.persistence_manager().list_deck_groups)
    if any(same_name(g) == same_name(path) for g in existing):
        raise conflict("Folder already exists")
    created, undo_id = await _change(library.create_folder, path, request.color, request.icon, request.description, new=True)
    return _changed_node(await _io_bound(library.get_folder_tree), created, undo_id)


def _look_seen(expected: Optional[FolderLook]) -> Optional[Dict[str, Any]]:
    return expected.model_dump(exclude_unset=True) if expected else None


@router.patch("/deck-folders", response_model=DeckFolderChanged)
async def update_deck_folder_style(request: DeckFolderStyle) -> DeckFolderChanged:
    """Color, icon and description of a folder."""
    path = _folder(request.path)
    library = common.deck_library()
    existing = await _io_bound(common.persistence_manager().list_deck_groups)
    if path not in existing:
        raise not_found("Folder not found")
    _, undo_id = await _change(library.set_folder_style, path, request.color, request.icon, request.description, _look_seen(request.expected))
    return _changed_node(await _io_bound(library.get_folder_tree), path, undo_id)


@router.post("/deck-folders/rename", response_model=DeckFolderChanged)
async def rename_deck_folder(request: DeckFolderRename) -> DeckFolderChanged:
    """Rename or move a folder with its decks and subfolders (``new_path`` may change the parent), together with its look."""
    old = _folder(request.path)
    library = common.deck_library()
    look = {"color": request.color, "icon": request.icon, "description": request.description}

    def rename() -> str:
        path = library.rename_folder(old, request.new_path, _look_seen(request.expected))
        if any(value is not None for value in look.values()):
            library.set_folder_style(path, **look)
        return path

    renamed, undo_id = await _change(rename)
    return _changed_node(await _io_bound(library.get_folder_tree), renamed, undo_id)


@router.delete("/deck-folders", response_model=DeckFolderDeleted, dependencies=ADMIN)
async def delete_deck_folder(
    path: str,
    mode: Literal["move_to_main", "delete_contents"] = Query(
        "move_to_main", description="`move_to_main` keeps the decks in the root; `delete_contents` deletes them"),
) -> DeckFolderDeleted:
    """Delete a folder (admin). Only decks are moved or deleted; with other files in it the folder stays."""
    clean = _folder(path)
    undo: List[str] = []
    errors: List[Dict[str, str]] = []
    moved, undo_id = await _change(common.deck_library().delete_folder, clean, mode, undo, errors)
    left = await _io_bound(common.deck_library().files_left, clean)
    return DeckFolderDeleted(
        deleted=clean, mode=mode, folder_stays=left is not None, undo=undo,
        moved=[{"from": f"{old_folder}/{old_name}", "to": f"main/{new_name}"} for old_folder, old_name, new_name in moved],
        left=left or [], errors=errors, undo_id=undo_id,
    )


def _changed_node(nodes: List[FolderNode], path: str, undo_id: Optional[str]) -> DeckFolderChanged:
    return DeckFolderChanged(**dict(_find_node(nodes, path)), undo_id=undo_id)


def _find_node(nodes: List[FolderNode], path: str) -> FolderNodeModel:
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if node.path == path:
            return _node(node)
        stack.extend(node.children)
    raise not_found("Folder not found")
