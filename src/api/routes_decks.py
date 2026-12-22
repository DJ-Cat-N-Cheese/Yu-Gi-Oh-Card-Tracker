"""Deck routes (``/api/v1/decks``) and deck folders (``/api/v1/deck-folders``).

A deck is addressed by its file name (``My Deck`` or ``My Deck.ydk``) plus the
``folder`` query parameter (``main`` = the root, nested folders as
``Tournament/2026``). Every name and folder is validated against path
traversal (raw, URL-decoded and Unicode-normalized) by ``PersistenceManager``.
All writes go through ``PersistenceManager``/``DeckLibraryService``, which take
the per-file locks and record the history.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Literal, Optional, Tuple
from urllib.parse import quote

from fastapi import Header, HTTPException, Query, status
from fastapi.responses import Response

from src.api import common
from src.api.common import ADMIN, _io_bound, bad_request, conflict, make_router, not_found
from src.api.errors import ApiError
from src.api.models import (
    DeckContent,
    DeckCreateRequest,
    DeckDetail,
    DeckDuplicateRequest,
    DeckImportRequest,
    DeckMetadataRequest,
    DeckMoveRequest,
    DeckRenameRequest,
    DeckSummaryModel,
    FolderCreateRequest,
    FolderDeleteResponse,
    FolderNodeModel,
    FolderRenameRequest,
    FolderStyleRequest,
    MessageResponse,
    OwnershipResponse,
)
from src.core.models import ApiCard, Deck
from src.core.persistence import RevisionError
from src.services import deck_export
from src.services.deck_analytics import UNASSIGNED_STORAGE_SENTINEL, compute_filtered_owned_map
from src.services.deck_import_service import fetch_ygoprodeck_deck, validate_ygoprodeck_url
from src.services.deck_library import FolderNode

router = make_router("decks")

FOLDER_QUERY = Query("main", description="Folder path; `main` is the root, nested as `Tournament/2026`")


def _ydk_name(name: str) -> str:
    raw = str(name or "").strip()
    return raw if raw.lower().endswith(".ydk") else f"{raw}.ydk"


def _deck_path(filename: str, folder: str) -> Tuple[str, str]:
    """Validated ``(folder, filename.ydk)``; 400 on traversal or invalid names."""
    pm = common.persistence_manager()
    try:
        clean_folder = pm.normalize_deck_group(folder)
        clean_name = pm._sanitize_deck_filename(_ydk_name(filename))
        pm._resolve_safe_deck_file(clean_folder, clean_name, create_dir=False)
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
    return clean_folder, clean_name


def _folder(path: str) -> str:
    try:
        return common.persistence_manager().normalize_deck_group(path)
    except ValueError as exc:
        raise bad_request(str(exc)) from exc


def _deck_exists(folder: str, filename: str) -> bool:
    pm = common.persistence_manager()
    _, _, filepath = pm._resolve_safe_deck_file(folder, filename, create_dir=False)
    if not os.path.isdir(os.path.dirname(filepath)):
        return False
    return any(f.lower() == filename.lower() for f in os.listdir(os.path.dirname(filepath)))


def _map_errors(exc: Exception) -> HTTPException:
    if isinstance(exc, FileNotFoundError):
        return not_found(str(exc) or "Not found")
    if isinstance(exc, FileExistsError):
        return conflict(str(exc) or "Already exists")
    return bad_request(str(exc))


async def _call(func, *args, **kwargs):
    try:
        return await _io_bound(func, *args, **kwargs)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        raise _map_errors(exc) from exc


def _summary(entry: Any) -> DeckSummaryModel:
    return DeckSummaryModel(**{name: getattr(entry, name) for name in DeckSummaryModel.model_fields})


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


async def _detail(folder: str, filename: str, deck: Deck, response: Optional[Response] = None) -> DeckDetail:
    if response is not None:
        response.headers["ETag"] = f'"{deck._revision}"'
    cards_by_id, alt_art = await _cards()
    entries = await _io_bound(common.deck_library().list_deck_entries, folder=folder, include_subfolders=False)
    meta = next((e for e in entries if e.filename.lower() == filename.lower()), None)
    ids = deck.main + deck.extra + deck.side
    unknown = sorted({cid for cid in ids if cid not in cards_by_id and cid not in alt_art})
    return DeckDetail(
        folder=folder, filename=filename, name=filename[:-4], revision=deck._revision or "", main=deck.main, extra=deck.extra, side=deck.side,
        metadata=_summary(meta) if meta else None, warnings=deck_export.validate_deck_size(deck),
        unknown_card_ids=unknown,
    )


async def _load(folder: str, filename: str) -> Deck:
    try:
        return await _io_bound(common.persistence_manager().load_deck, filename, folder)
    except FileNotFoundError:
        raise not_found("Deck not found") from None
    except ValueError as exc:
        raise bad_request(str(exc)) from exc


# --------------------------------------------------------------------------- listing


@router.get("/decks", response_model=List[DeckSummaryModel])
async def list_decks(
    folder: Optional[str] = Query(None, description="Only this folder (and its subfolders unless include_subfolders=false)"),
    include_subfolders: bool = True,
    q: str = Query("", description="Text search over name, folder, notes, format and tags"),
    tag: Optional[str] = None,
    favorites_only: bool = False,
    sort: Literal["favorites_updated", "name", "name_desc", "updated", "ownership", "size"] = "favorites_updated",
    collection: Optional[str] = Query(None, description="Collection file to compute ownership_pct against"),
    storage: Optional[str] = Query(None, description="Only count copies in this storage (`__UNASSIGNED__` = none)"),
) -> List[DeckSummaryModel]:
    clean_folder = _folder(folder) if folder is not None else None
    owned_map = None
    alt_art = None
    if collection:
        loaded = await common.load_collection(collection)
        _, alt_art = await _cards()
        owned_map = compute_filtered_owned_map(loaded, storage, alt_art)
    entries = await _call(
        common.deck_library().list_deck_entries, folder=clean_folder, include_subfolders=include_subfolders,
        favorites_only=favorites_only, search_query=q, tag=tag, sort_by=sort, owned_map=owned_map,
        alt_art_map=alt_art,
    )
    return [_summary(entry) for entry in entries]


@router.get("/decks/tree", response_model=List[FolderNodeModel])
async def deck_folder_tree() -> List[FolderNodeModel]:
    """All deck folders as a tree (``main`` first) with direct and total deck counts."""
    nodes = await _io_bound(common.deck_library().get_folder_tree)
    return [_node(node) for node in nodes]


# --------------------------------------------------------------------------- create, import


@router.post("/decks", response_model=DeckDetail, status_code=status.HTTP_201_CREATED)
async def create_deck(request: DeckCreateRequest) -> DeckDetail:
    folder, filename = _deck_path(request.name, request.folder)
    if await _io_bound(_deck_exists, folder, filename):
        raise conflict("A deck with that name already exists in this folder")
    deck = Deck(name=filename[:-4], main=request.main, extra=request.extra, side=request.side)
    await _call(common.persistence_manager().save_deck, deck, filename, folder)
    return await _detail(folder, filename, deck)


@router.post("/decks/import", response_model=DeckDetail, status_code=status.HTTP_201_CREATED)
async def import_deck(request: DeckImportRequest) -> DeckDetail:
    """Import a deck from YDK text or a YGOPRODeck link into ``folder``."""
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
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                                detail=f"Could not import from YGOPRODeck: {exc}") from exc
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
            raise bad_request("The YDK text contains no cards")
        name = request.name or "Imported Deck"
    if any(len(getattr(deck, s)) > 200 for s in deck_export.SECTIONS):
        raise bad_request("Deck is too large")
    clean_name = _clean_deck_name(name)
    folder, filename = _deck_path(clean_name, request.folder)
    if not request.overwrite and await _io_bound(_deck_exists, folder, filename):
        raise conflict("A deck with that name already exists in this folder (set overwrite to replace it)")
    deck.name = filename[:-4]
    await _call(common.persistence_manager().save_deck_content, deck_export.deck_to_ydk(deck), filename, folder)
    return await _detail(folder, filename, await _load(folder, filename))


def _clean_deck_name(name: str) -> str:
    """A file-safe deck name from a free title (YGOPRODeck titles may contain ':' or '/')."""
    cleaned = "".join(c for c in str(name) if c not in '/\\:*?"<>|\0' and c.isprintable())
    while ".." in cleaned:
        cleaned = cleaned.replace("..", ".")
    cleaned = cleaned.strip().lstrip(".").strip()[:120]
    return cleaned or "Imported Deck"


# --------------------------------------------------------------------------- one deck


@router.get("/decks/{filename}", response_model=DeckDetail)
async def get_deck(filename: str, response: Response, folder: str = FOLDER_QUERY) -> DeckDetail:
    folder, filename = _deck_path(filename, folder)
    return await _detail(folder, filename, await _load(folder, filename), response)


@router.put("/decks/{filename}", response_model=DeckDetail)
async def save_deck(
    filename: str, request: DeckContent, response: Response, folder: str = FOLDER_QUERY,
    if_match: Optional[str] = Header(None, description="The deck's `revision` you last saw. If it was changed since, "
                                                       "nothing is saved: 412 with the deck as it is now in `current` "
                                                       "(null: it is gone)"),
) -> DeckDetail:
    """Create or replace the deck's cards (``main``, ``extra``, ``side`` lists of card ids)."""
    folder, filename = _deck_path(filename, folder)
    deck = Deck(name=filename[:-4], main=request.main, extra=request.extra, side=request.side)
    try:
        await _io_bound(common.persistence_manager().save_deck, deck, filename, folder, expected=_expected(if_match))
    except RevisionError as exc:
        current = await _detail(folder, filename, await _load(folder, filename)) if exc.current else None
        raise ApiError(status.HTTP_412_PRECONDITION_FAILED, str(exc), "revision_changed", current=current) from exc
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        raise _map_errors(exc) from exc
    return await _detail(folder, filename, deck, response)


@router.delete("/decks/{filename}", response_model=MessageResponse, dependencies=ADMIN)
async def delete_deck(filename: str, folder: str = FOLDER_QUERY) -> MessageResponse:
    """Delete a deck (admin). The history keeps its cards."""
    folder, filename = _deck_path(filename, folder)
    if not await _io_bound(_deck_exists, folder, filename):
        raise not_found("Deck not found")
    result = await _call(common.deck_library().bulk_delete_decks, [(folder, filename)])
    if result["errors"]:
        raise bad_request(result["errors"][0]["error"])
    return MessageResponse(message="Deck deleted")


@router.patch("/decks/{filename}/metadata", response_model=DeckSummaryModel)
async def update_deck_metadata(filename: str, request: DeckMetadataRequest, folder: str = FOLDER_QUERY) -> DeckSummaryModel:
    """Favorite, tags, notes, format label and cover card."""
    folder, filename = _deck_path(filename, folder)
    if not await _io_bound(_deck_exists, folder, filename):
        raise not_found("Deck not found")
    library = common.deck_library()
    fields = request.model_fields_set
    if not fields:
        raise bad_request("No changes given")

    def apply() -> None:
        entries = library.list_deck_entries(folder=folder, include_subfolders=False)
        current = next((e for e in entries if e.filename.lower() == filename.lower()), None)
        if "favorite" in fields and request.favorite is not None and current and current.favorite != request.favorite:
            library.toggle_favorite(filename, folder)
        if "tags" in fields and request.tags is not None:
            library.set_tags(filename, request.tags, folder)
        if "notes" in fields or "format_label" in fields:
            notes = request.notes if "notes" in fields and request.notes is not None else (current.notes if current else "")
            library.set_notes(filename, notes, folder,
                              format_label=request.format_label if "format_label" in fields else None)
        if "cover_card_id" in fields:
            library.set_cover_card(filename, request.cover_card_id, folder)

    await _call(apply)
    entries = await _io_bound(library.list_deck_entries, folder=folder, include_subfolders=False)
    return _summary(next(e for e in entries if e.filename.lower() == filename.lower()))


@router.post("/decks/{filename}/rename", response_model=DeckDetail)
async def rename_deck(filename: str, request: DeckRenameRequest, folder: str = FOLDER_QUERY) -> DeckDetail:
    folder, filename = _deck_path(filename, folder)
    _, new_filename = _deck_path(request.new_name, folder)
    renamed = await _call(common.deck_library().rename_deck, filename, new_filename, folder)
    return await _detail(folder, renamed, await _load(folder, renamed))


@router.post("/decks/{filename}/move", response_model=DeckDetail)
async def move_deck(filename: str, request: DeckMoveRequest, folder: str = FOLDER_QUERY) -> DeckDetail:
    folder, filename = _deck_path(filename, folder)
    destination = _folder(request.destination_folder)
    await _call(common.deck_library().move_deck, filename, folder, destination)
    return await _detail(destination, filename, await _load(destination, filename))


@router.post("/decks/{filename}/duplicate", response_model=DeckDetail, status_code=status.HTTP_201_CREATED)
async def duplicate_deck(filename: str, request: DeckDuplicateRequest, folder: str = FOLDER_QUERY) -> DeckDetail:
    folder, filename = _deck_path(filename, folder)
    target = _folder(request.target_folder) if request.target_folder is not None else folder
    new_filename = _deck_path(request.new_name, target)[1] if request.new_name else None
    created = await _call(common.deck_library().duplicate_deck, filename, new_filename, folder, target)
    return await _detail(target, created, await _load(target, created))


# --------------------------------------------------------------------------- ownership and export


async def _ownership(folder: str, filename: str, collection: Optional[str], storage: Optional[str]):
    deck = await _load(folder, filename)
    cards_by_id, alt_art = await _cards()
    loaded = await common.load_collection(collection) if collection else None
    name = common.safe_collection_filename(collection) if collection else None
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


@router.post("/deck-folders", response_model=FolderNodeModel, status_code=status.HTTP_201_CREATED)
async def create_deck_folder(request: FolderCreateRequest) -> FolderNodeModel:
    """Create a folder (parents are created too); nesting is limited to 5 levels."""
    path = _folder(request.path)
    if path == "main":
        raise bad_request("'main' is the root folder")
    library = common.deck_library()
    existing = await _io_bound(common.persistence_manager().list_deck_groups)
    if any(g.lower() == path.lower() for g in existing):
        raise conflict("Folder already exists")
    created = await _call(library.create_folder, path, request.color, request.icon, request.description)
    return _find_node(await _io_bound(library.get_folder_tree), created)


@router.patch("/deck-folders", response_model=FolderNodeModel)
async def update_deck_folder_style(request: FolderStyleRequest) -> FolderNodeModel:
    """Color, icon and description of a folder."""
    path = _folder(request.path)
    library = common.deck_library()
    existing = await _io_bound(common.persistence_manager().list_deck_groups)
    if path not in existing:
        raise not_found("Folder not found")
    await _call(library.set_folder_style, path, request.color, request.icon, request.description)
    return _find_node(await _io_bound(library.get_folder_tree), path)


@router.post("/deck-folders/rename", response_model=FolderNodeModel)
async def rename_deck_folder(request: FolderRenameRequest) -> FolderNodeModel:
    """Rename or move a folder with its decks and subfolders (``new_path`` may change the parent)."""
    old = _folder(request.path)
    new = _folder(request.new_path)
    library = common.deck_library()
    renamed = await _call(library.rename_folder, old, new)
    return _find_node(await _io_bound(library.get_folder_tree), renamed)


@router.delete("/deck-folders", response_model=FolderDeleteResponse, dependencies=ADMIN)
async def delete_deck_folder(
    path: str,
    mode: Literal["move_to_main", "delete_contents"] = Query(
        "move_to_main", description="`move_to_main` keeps the decks in the root; `delete_contents` deletes them"),
) -> FolderDeleteResponse:
    """Delete a folder (admin). The history keeps every deleted deck."""
    clean = _folder(path)
    moved = await _call(common.deck_library().delete_folder, clean, mode)
    return FolderDeleteResponse(
        deleted=clean, mode=mode,
        moved=[{"from": f"{old_folder}/{old_name}", "to": f"main/{new_name}"} for old_folder, old_name, new_name in moved],
    )


def _find_node(nodes: List[FolderNode], path: str) -> FolderNodeModel:
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if node.path == path:
            return _node(node)
        stack.extend(node.children)
    raise not_found("Folder not found")
