"""Pictures of cards (``/api/v1``): real pictures of an exact printing, the owner's own scans, new artworks.

Own scans are private like the collection: they are only served here, never from the folder of catalog pictures.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from typing import Any, Dict, List, Literal, Optional

from fastapi import HTTPException, Path, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.api import common, uploads
from src.api.common import ADMIN, _io_bound, make_router, not_found
from src.api.errors import ApiError
from src.api.models_pictures import (ArtworkAdded, CardPictures, CardScan, CardScanList, CardScansUndone, ExactPrinting,
                                     PictureOverview, ScanLink, ScanLinkRequest, ScanPrinting, ScanPrintingRequest, ScanUndoRequest)
from src.core.models import ApiCard
from src.core.utils import normalize_set_code
from src.services import card_pictures, catalog_overlay, updates
from src.services.card_scans import MAX_PICTURE_BYTES, CardScans, OtherPrinting, ScanError, UnknownScan
from src.services.catalog_duplicates import DuplicatePasscodeError
from src.services.image_sync import MAX_IMAGE_BYTES
from src.services.remote_picture import TIMEOUT_SECONDS, PictureNotFetched, fetch_picture
from src.services.scan_departures import departures
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)
router = make_router("pictures")

SCAN_ID = Path(..., pattern="^[0-9a-f]{32}$")


async def _scans(method: Any, *args: Any, **kwargs: Any) -> Any:
    """Run a method of the store; what it refuses as answers."""
    try:
        return await _io_bound(lambda: method(CardScans(common.persistence_manager()), *args, **kwargs))
    except UnknownScan:
        raise not_found("This scan does not exist") from None
    except OtherPrinting as error:
        raise ApiError(409, str(error), "other_printing") from error
    except ScanError as error:
        raise ApiError(422, str(error), "scan_refused") from error


async def _change(method: Any, *args: Any, **kwargs: Any) -> Any:
    scan = await _scans(method, *args, **kwargs)
    return {**scan, "undo_id": scan["trail"][-1]["change"] if scan["trail"] else None}


# --------------------------------------------------------------------------- reading


async def _with_departures(scans: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    try:
        gone = await _io_bound(departures, scans)
    except (OSError, ValueError):
        logger.exception("Whether the copies of scans were sold cannot be read")
        return scans  # that they are gone is known without it
    return [{**scan, "departure": gone.get(scan["scan_id"])} for scan in scans]


def _counts(scans: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    names = tuple(ExactPrinting.model_fields)
    total, poor = Counter(), Counter()
    shown: Dict[Any, Dict[str, Any]] = {}  # the scans come newest first
    for scan in scans:
        # Scans of sold copies belong to the history, not to what is in the collection.
        if scan["state"] == "assigned" and not (scan["link"] and scan["link"]["gone_at"]):
            key = (scan["card_id"], *(scan["printing"].get(name) for name in names))
            total[key] += 1
            poor[key] += scan["quality"] == "poor"
            if key not in shown or (shown[key]["quality"] == "poor" and scan["quality"] != "poor"):
                shown[key] = scan
    return [{**dict(zip(("card_id", *names), key)), "scans": count, "poor": poor[key], "scan_id": shown[key]["scan_id"]} for key, count in total.items()]


@router.get("/card-pictures", response_model=PictureOverview)
async def get_picture_overview() -> Any:
    """What lists need: which printings have a real picture or own scans. Every other one has a neutral picture."""
    cards = await common.card_database()
    scans = await _scans(CardScans.all)
    return {"real": await _io_bound(card_pictures.real_pictures, cards),
            "confirmed": await _io_bound(card_pictures.confirmed_artworks, cards),
            "photos": await _io_bound(card_pictures.photos, cards),
            "neutral": await _io_bound(card_pictures.neutral_pictures, cards),
            "scans": _counts(scans), "open_scans": sum(scan["state"] == "open" for scan in scans),
            "damaged_scans": len(await _scans(CardScans.damaged))}


@router.get("/card-pictures/{card_id}", response_model=CardPictures)
async def get_card_pictures(card_id: int) -> Any:
    """Every picture of one card. A scan whose printing is not certain is only counted, never shown as one."""
    scans = [scan for scan in await _scans(CardScans.all) if scan["card_id"] == card_id]
    deleted = [scan for scan in await _scans(CardScans.all, deleted=True) if scan["card_id"] == card_id]
    card = next((card for card in await common.card_database() if card.id == card_id), None)
    if card is None and not scans and not deleted:
        raise not_found("Card not found in database")
    known = [card] if card else []
    return {
        "card_id": card_id,
        "catalog": await _io_bound(card_pictures.catalog_pictures, card) if card else [],
        "real": await _io_bound(card_pictures.real_pictures, known),
        "confirmed": await _io_bound(card_pictures.confirmed_artworks, known),
        "scans": await _with_departures([scan for scan in scans if scan["state"] == "assigned"]),
        "open_scans": sum(scan["state"] == "open" for scan in scans),
        "deleted_scans": deleted,
    }


@router.get("/card-scans", response_model=CardScanList)
async def list_card_scans(
    card_id: Optional[int] = None, state: Optional[Literal["assigned", "open"]] = None,
    set_code: Optional[str] = None, rarity: Optional[str] = None, language: Optional[str] = None,
    first_edition: Optional[bool] = None, image_id: Optional[int] = None,
    file: Optional[str] = None, key: Optional[str] = None, unclear: Optional[bool] = None, deleted: bool = False,
    limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
) -> Any:
    """Own scans, newest first. ``state=open``: those whose printing somebody has to say. ``unclear=true``: those
    that lost their copy, because nobody can say any more which one it is."""
    printing = {name: value for name, value in (("set_code", set_code), ("rarity", rarity), ("language", language),
                                                ("first_edition", first_edition), ("image_id", image_id))
                if value is not None}

    def wanted(scan: Dict[str, Any]) -> bool:
        return (card_id in (None, scan["card_id"]) and state in (None, scan["state"])
                and unclear in (None, scan["link_unclear"])
                and (not printing or bool(scan["printing"]) and all(
                    str(scan["printing"][name]).casefold() == str(value).casefold() for name, value in printing.items()))
                and all(value is None or bool(scan["link"]) and scan["link"][name] == value
                        for name, value in (("file", file), ("key", key))))

    found = [scan for scan in await _scans(CardScans.all, deleted=deleted) if wanted(scan)]
    return {"items": await _with_departures(found[offset:offset + limit]), "total": len(found)}


@router.get("/card-scans/{scan_id}/picture", response_class=Response,
            responses={200: {"content": {"image/jpeg": {}, "image/png": {}, "image/webp": {}}}})
async def get_card_scan_picture(scan_id: str = SCAN_ID, size: Literal["small", "full"] = "full",
                                download: bool = False) -> Response:
    picture = await _scans(CardScans.picture, scan_id, size == "small")
    if picture is None:
        raise not_found("The picture of this scan is gone or was changed")
    content, media_type = picture
    # A scan never gets another picture. "private": nothing between server and browser may keep it.
    headers = {"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="scan-{scan_id}.{media_type.split("/")[1]}"'
    return Response(content, media_type=media_type, headers=headers)


# --------------------------------------------------------------------------- own scans


class _NewScan(BaseModel):
    """The text fields of the form."""

    model_config = ConfigDict(extra="forbid")

    card_id: int = Field(..., ge=1)
    printing: Optional[ScanPrinting] = None
    link: Optional[ScanLink] = None
    captured_at: Optional[str] = Field(None, pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$")
    quality: Optional[Literal["ok", "poor"]] = None
    quality_reason: Optional[Literal["blurry", "cut_off", "too_bright"]] = None
    scan_id: Optional[str] = Field(None, pattern="^[0-9a-f]{32}$")


def _text(description: str) -> Dict[str, str]:
    return {"type": "string", "description": description}


_SCAN_FORM = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["picture", "card_id"], "properties": {
        "picture": {"type": "string", "format": "binary"},
        "card_id": {"type": "integer"},
        "printing": _text("JSON of ScanPrinting. Without it the printing of the copy is taken"),
        "link": _text("JSON {file, key}: the copy it belongs to"),
        "captured_at": _text("UTC, for example 2026-12-01T10:00:00Z"),
        "quality": _text("ok or poor"), "quality_reason": _text("blurry, cut_off or too_bright"),
        "scan_id": _text("32 hex characters. The same one again adds nothing"),
    }}}}}}


@router.post("/card-scans", response_model=CardScan, status_code=status.HTTP_201_CREATED, openapi_extra=_SCAN_FORM)
async def add_card_scan(request: Request) -> Any:
    """Keep a picture of an own card. It is made smaller, and what the camera wrote into it is dropped."""
    form = await uploads.read_form(request, MAX_PICTURE_BYTES, "The picture is larger than 20 MB")
    picture = await uploads.form_file(form, "picture")
    if picture is None:
        raise ApiError(422, "Choose a picture.", "picture_missing", field="picture")
    fields: Dict[str, Any] = {name: uploads.form_text(form, name) for name in _NewScan.model_fields if name in form}
    try:
        for name in ("printing", "link"):
            if fields.get(name):
                fields[name] = json.loads(fields[name])
        new = _NewScan(**fields)
    except ValidationError as error:
        first = error.errors()[0]
        raise ApiError(422, first["msg"], "invalid", field=str(first["loc"][0]) if first["loc"] else None) from error
    except ValueError as error:
        raise ApiError(422, "The printing or the copy is not valid JSON.", "invalid") from error
    if new.printing:
        await _check_printing(new.card_id, new.printing)
    elif not new.link:
        await common.resolve_api_card(new.card_id, await common.card_database())
    return await _scans(
        CardScans.add, picture, new.card_id, printing=new.printing and new.printing.model_dump(),
        link=new.link and new.link.model_dump(), captured_at=new.captured_at, quality=new.quality,
        quality_reason=new.quality_reason, scan_id=new.scan_id, strict=True)


def _same_line(set_code: str, rarity: str, other_code: str, other_rarity: str) -> bool:
    """Equal except for the language: the catalog lists most printings with their English code only."""
    return (normalize_set_code(set_code.upper()) == normalize_set_code(other_code.upper())
            and rarity.casefold() == other_rarity.casefold())


def _is_in_a_collection(card_id: int, printing: ExactPrinting) -> bool:
    manager = common.persistence_manager()
    for filename in manager.list_collections():
        try:
            cards = manager.load_collection(filename).cards
        except (OSError, ValueError):
            continue
        if any(card.card_id == card_id and any(_same_line(printing.set_code, printing.rarity, one.set_code, one.rarity)
                                               for one in card.variants) for card in cards):
            return True
    return False


async def _check_printing(card_id: int, printing: ScanPrinting) -> None:
    card = next((card for card in await common.card_database() if card.id == card_id), None)
    known = card is not None and any(
        _same_line(printing.set_code, printing.rarity, one.set_code, one.set_rarity) for one in card.card_sets)
    if not known and not await _io_bound(_is_in_a_collection, card_id, printing):
        raise ApiError(422, "This card has no such printing.", "unknown_printing", field="printing")
    if printing.language is None or printing.first_edition is None:
        raise ApiError(422, "Say the language and the edition too.", "printing_incomplete", field="printing")
    doubt = await _scans(CardScans.doubt, card_id, printing.model_dump(), card)
    if doubt:
        raise ApiError(422, doubt, "contradiction", field="printing")


@router.put("/card-scans/{scan_id}/printing", response_model=CardScan)
async def set_scan_printing(request: ScanPrintingRequest, scan_id: str = SCAN_ID) -> Any:
    """Say which exact printing a scan shows, or that it is not known. The scanner does not change it again."""
    if request.printing:
        await _check_printing(request.card_id, request.printing)
    return await _change(CardScans.assign, scan_id, request.card_id, request.printing and request.printing.model_dump())


@router.put("/card-scans/{scan_id}/link", response_model=CardScan)
async def set_scan_link(request: ScanLinkRequest, scan_id: str = SCAN_ID) -> Any:
    """Move a scan to a copy of the same printing, or to none. An open scan gets the printing of the copy, and with
    `other_printing` any scan of this card."""
    if request.file is not None and request.key is None:
        raise ApiError(422, "Say which copy.", "invalid", field="key")
    return await _change(CardScans.link, scan_id, request.file, request.key, other_printing=request.other_printing)


@router.delete("/card-scans/{scan_id}", response_model=CardScan, dependencies=ADMIN)
async def delete_card_scan(scan_id: str = SCAN_ID) -> Any:
    """Delete a scan. It can be brought back for 30 days, then it is removed for good. The copy stays. A picture of
    the old scan page is only hidden, never removed."""
    return await _change(CardScans.delete, scan_id)


@router.post("/card-scans/{scan_id}/bring-back", response_model=CardScan)
async def bring_back_card_scan(scan_id: str = SCAN_ID) -> Any:
    return await _scans(CardScans.bring_back, scan_id)


@router.post("/card-scans/undo", response_model=CardScansUndone)
async def undo_scan_changes(request: ScanUndoRequest) -> Any:
    """Take back what one operation changed on scans, for example a run that matched old ones. A scan that somebody
    changed again since stays as it is and is named in `left`; that its copy moved does not count."""
    undone = await _scans(CardScans.undo, request.correlation_id)
    if not undone:
        raise not_found("Nothing to undo")
    return {"items": undone, "total": len(undone),
            "left": [{"scan_id": scan_id, "reason": reason} for scan_id, reason in undone.left]}


# --------------------------------------------------------------------------- a new artwork


_TOO_LARGE = "The pictures are larger than 15 MB each"
_ARTWORK_FORM = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["variant_id"], "properties": {
        "variant_id": _text("The printing it belongs to"),
        "file": {"type": "string", "format": "binary", "description": "The picture; or `link`"},
        "link": _text("Address of the picture on the internet"),
        "large_file": {"type": "string", "format": "binary", "description": "Another one for the large view"},
        "large_link": {"type": "string"},
        "replace": {"type": "boolean", "description": "true: this printing gets the artwork. Otherwise it becomes a "
                                                      "printing of its own, with the same code and rarity"},
    }}}}}}


async def _picture_from(form: Any, prefix: str) -> Optional[bytes]:
    data = await uploads.form_file(form, f"{prefix}file")
    link = uploads.form_text(form, f"{prefix}link")
    if data is None and link:
        try:
            data = await fetch_picture(link)
        except PictureNotFetched as error:
            raise ApiError(422, str(error), "picture_not_loaded", field=f"{prefix}link") from error
    if data is not None and len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail=_TOO_LARGE)
    return data


@router.post("/db/cards/{card_id}/artworks", response_model=ArtworkAdded, status_code=status.HTTP_201_CREATED,
             dependencies=ADMIN, openapi_extra=_ARTWORK_FORM)
async def add_artwork(card_id: int, request: Request) -> Any:
    """Add an artwork from a file or a link (JPEG, PNG, WebP or GIF, at most 15 MB) and give it to a printing."""
    form = await uploads.read_form(request, 2 * MAX_IMAGE_BYTES, _TOO_LARGE)
    cards = await common.card_database()
    card = await common.resolve_api_card(card_id, cards)
    variant_id = uploads.form_text(form, "variant_id")
    printing = next((one for one in card.card_sets if variant_id and one.variant_id == variant_id), None)
    if printing is None:
        raise ApiError(422, "Choose the printing the artwork belongs to.", "unknown_printing", field="variant_id")
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):  # for both links together
            normal = await _picture_from(form, "")
            large = await _picture_from(form, "large_") if normal is not None else None
    except TimeoutError as error:
        raise ApiError(422, "The website took too long to answer.", "picture_not_loaded", field="link") from error
    if normal is None:
        raise ApiError(422, "Choose a picture or enter a link.", "picture_missing", field="file")
    try:
        files = await _io_bound(card_pictures.prepare_artwork, normal, large)
    except card_pictures.UnusablePicture as error:
        raise ApiError(422, str(error), "picture_unusable", field="file") from error
    image_id = await _io_bound(card_pictures.store_artwork, cards, *files)
    try:
        replace = uploads.form_text(form, "replace") == "true"
        new_id, undo_id = await updates.catalog_updates.edits.change(
            "en", "Artwork added", lambda: _use_artwork(card, printing, image_id, replace))
    except BaseException as error:
        # The catalog notes the printing before it writes its file, and brings it back at the next load.
        if not await _io_bound(card_pictures.is_noted, card.id, image_id):
            await _io_bound(card_pictures.remove_artwork, image_id)
        if isinstance(error, catalog_overlay.OverlayError):
            raise ApiError(409, str(error), "conflict") from error
        raise
    return {"picture_id": image_id, "variant_id": new_id, "set_code": printing.set_code,
            "rarity": printing.set_rarity, "undo_id": undo_id}


async def _use_artwork(card: ApiCard, printing: Any, image_id: int, replace: bool) -> Optional[str]:
    try:
        if replace:
            await ygo_service.update_card_variant(card.id, printing.variant_id, set_code=printing.set_code,
                                                  set_rarity=printing.set_rarity, image_id=image_id)
            return printing.variant_id
        added = await ygo_service.add_card_variant(
            card.id, set_name=printing.set_name, set_code=printing.set_code, set_rarity=printing.set_rarity,
            set_rarity_code=printing.set_rarity_code, image_id=image_id)
    except DuplicatePasscodeError as error:
        raise common.conflict(str(error)) from error
    if added is None:
        raise common.conflict("This printing already has this artwork")
    return added.variant_id
