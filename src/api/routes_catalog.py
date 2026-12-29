"""Catalog admin API: card database edits, the overlay, set tools, banlists, refresh.

Every change goes through ``ygo_service`` (the same path as the DB Editor), so
it is recorded in the catalog overlay (``data/db/overlay.json``) and survives
refreshes, and it is written to the history log. Changes need the ``admin``
scope; reads need ``read``. See docs/Catalog.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from collections import Counter
from datetime import date as date_type
from typing import Any, Dict, List, Literal, Optional, Union

from fastapi import Body, Depends, HTTPException, Query, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.api import uploads
from src.api.common import ADMIN, _io_bound, make_router
from src.api.errors import NOTHING_SAVED, ApiError, own_changes_damaged
from src.api.models_decks import BanListContent, BanListInfo
from src.api.routes_pictures import _TOO_LARGE as TOO_LARGE, _picture_from as picture_from
from src.api.models_catalog import (DeletionsChanged, DoubledCards, GoodCopyUsed, KeepSmaller, OldEdits, MergeResult, MergeUndone, MigrationReview, MigrationStatus)
from src.core import ydk
from src.core.models import ApiCard, ApiCardImage, ApiCardSet
from src.services.catalog_duplicates import DuplicatePasscodeError
from src.services import catalog_overlay, deck_rules
from src.services.catalog_base import CatalogGuardError
from src.services.banlist_service import banlist_service, revision_of
from src.services.catalog_edits import AlreadyUndone, EditRefused, NotNoted, edited_parts
from src.services.sources import SOURCES, SourceError, Unreadable, now, reason
from src.services import card_pictures, catalog_migration, set_pictures, unreleased_cleanup, updates
from src.services.image_sync import MAX_IMAGE_BYTES
from src.services.remote_picture import TIMEOUT_SECONDS
from src.services.update_scheduler import UpdatesOff
from src.services.ygo_api import CatalogMigrationDeferred, CodeTaken, VariantConflict, ygo_service

router = make_router("catalog")

LANGUAGE_PATTERN = r"^[a-z]{2}$"
# A list may be called "Goat, our house rules"; letters of every language, no character that means something in a path.
_BANLIST_NAME = re.compile(r"^\w(?:[\w ,'()&+!.\-]{0,98}[\w)!+])?$")


def _language(language: str = Query("en", pattern=LANGUAGE_PATTERN, description="Card database language")) -> str:
    return language


# --------------------------------------------------------------------------- models


class CardFieldsUpdate(BaseModel):
    """Card fields to change; only the fields sent are changed."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: Optional[str] = Field(None, min_length=1)
    type: Optional[str] = Field(None, min_length=1)
    frameType: Optional[str] = Field(None, min_length=1)
    desc: Optional[str] = None
    typeline: Optional[List[str]] = None
    race: Optional[str] = None
    atk: Optional[int] = Field(None, ge=-1, description="-1: a question mark on the card")
    def_: Optional[int] = Field(None, ge=-1, alias="def")
    level: Optional[int] = Field(None, ge=0, le=13)
    scale: Optional[int] = Field(None, ge=0, le=13)
    linkval: Optional[int] = Field(None, ge=0, le=8)
    linkmarkers: Optional[List[str]] = None
    attribute: Optional[str] = None
    archetype: Optional[str] = None


# Far beyond any card, and every number up to here is held exactly by a page.
MOST_POINTS, MOST_CARD_ID = 1_000_000, 2**31
NUMBERS = ("id", "atk", "def", "def_", "level", "scale", "linkval")


def _whole_numbers(data: Any) -> Any:
    """What a person sends as a card: true and false are no numbers, and no card has any size of number."""
    if isinstance(data, dict):
        for name in NUMBERS:
            value = data.get(name)
            if isinstance(value, bool):
                raise ValueError(f"{name} must be a number")
            if name in ("atk", "def", "def_") and isinstance(value, (int, float, str)) and str(value).strip().lstrip("-").isdigit() and int(value) > MOST_POINTS:
                raise ValueError(f"{name} must be at most {MOST_POINTS}")
            if name == "id" and isinstance(value, int) and value > MOST_CARD_ID:
                raise ValueError(f"id must be at most {MOST_CARD_ID}")
    return data


class CardFieldsChange(CardFieldsUpdate):
    check_numbers = model_validator(mode="before")(classmethod(lambda cls, data: _whole_numbers(data)))

    expected: Optional[CardFieldsUpdate] = Field(None, description=(
        "The values you saw, best of the fields you change. If the card has others by now, nothing is changed: 409"))


class CustomCardCreate(CardFieldsUpdate):
    """A card that is not in the downloaded database."""

    check_numbers = model_validator(mode="before")(classmethod(lambda cls, data: _whole_numbers(data)))

    id: Optional[int] = Field(None, gt=0, le=MOST_CARD_ID, description="Card id; a free id in 900000000-999999999 if omitted")
    name: str = Field(..., min_length=1)
    type: str = Field(..., min_length=1)
    card_images: List[ApiCardImage] = []

    @field_validator("card_images")
    @classmethod
    def _addresses(cls, images: List[ApiCardImage]) -> List[ApiCardImage]:
        for image in images:
            for address in (image.image_url, image.image_url_small, image.image_url_cropped):
                _web_address(address)
        return images


def _web_address(value: Optional[str]) -> Optional[str]:
    """It becomes a link on a page, or is fetched: nothing but an ordinary address of a website."""
    if value and not re.fullmatch(r"https://[^\s/?#@]+\.[^\s/?#@]+(?:[/?#]\S*)?", value):
        raise ValueError("must begin with https://")
    return value


def _required_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return value
    value = value.strip()
    if not value:
        raise ValueError("must not be empty or only spaces")
    return value


# The form that codes have, up to twice the longest of a real set ("?" stands in some numbers not yet known).
SET_CODE = re.compile(r"[A-Za-z0-9?]+(-[A-Za-z0-9?]+)*")
NO_SET_CODE = "A set code has letters, digits and hyphens, such as LOB-EN001, at most 20 characters."


def _set_code(value: Optional[str]) -> Optional[str]:
    value = _required_text(value)
    if value is not None and (len(value) > 20 or not SET_CODE.fullmatch(value)):
        raise ValueError(NO_SET_CODE)
    return value


class VariantCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    _strip = field_validator("set_rarity")(classmethod(lambda cls, v: _required_text(v)))
    _code = field_validator("set_code")(classmethod(lambda cls, v: _set_code(v)))

    set_code: str = Field(..., min_length=1)
    set_rarity: str = Field(..., min_length=1)
    set_name: Optional[str] = Field(None, description="Resolved from the set list if omitted")
    set_rarity_code: Optional[str] = None
    set_price: Optional[str] = None
    image_id: Optional[int] = None


class VariantUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    _strip = field_validator("set_rarity")(classmethod(lambda cls, v: _required_text(v)))
    _code = field_validator("set_code")(classmethod(lambda cls, v: _set_code(v)))

    set_code: Optional[str] = Field(None, min_length=1)
    set_rarity: Optional[str] = Field(None, min_length=1)
    image_id: Optional[int] = None
    cardmarket_url: Optional[str] = None

    _address = field_validator("cardmarket_url")(classmethod(lambda cls, v: _web_address(v)))


class SetData(BaseModel):
    """What is not sent stays as it is."""

    set_name: str = Field(..., min_length=1, max_length=200, description="What the set is called now; several can share a code")
    name: Optional[str] = Field(None, max_length=200)
    date: Optional[date_type] = Field(None, description="Day of release; null: not known")

    @field_validator("name")
    @classmethod
    def _words(cls, value: Optional[str]) -> str:
        if not value or not value.strip():
            raise ValueError("Enter a name.")
        return " ".join(value.split())


class SetCorrected(BaseModel):
    undo_id: Optional[str]


class PrefixRename(BaseModel):
    new_prefix: str = Field(..., min_length=1, max_length=20)

    @field_validator("new_prefix")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value or "-" in value:
            raise ValueError("new_prefix must be a set prefix without '-'")
        return _set_code(value)


class RarityAdd(BaseModel):
    rarity: str = Field(..., min_length=1)

    _strip = field_validator("rarity")(classmethod(lambda cls, v: _required_text(v)))


class CountResponse(BaseModel):
    count: int
    message: str
    undo_id: Optional[str] = Field(None, description="For ``POST /db/edits/{edit_id}/undo``")


class PossibleDeletionsAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["apply", "dismiss", "undo"]
    ids: Optional[List[str]] = Field(
        None, description="Report row ids (`v:<card>:<variant>` or `c:<card>`); omit for every eligible row")


class RefreshRequest(BaseModel):
    language: str = Field("en", pattern=LANGUAGE_PATTERN)


class RefreshResponse(BaseModel):
    language: str
    cards: int
    variants: int
    unreleased_skipped: int = Field(0, description="Printings that are not released yet and were not taken over")


class BanlistSave(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cards: Dict[str, str] = Field(..., description="Card id -> status (Forbidden, Limited, Semi-Limited, or points)")
    date: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    type: Optional[Literal["classical", "genesys"]] = None
    max_points: int = Field(100, ge=0)
    revision: Optional[str] = Field(None, description=(
        "`revision` of the list you replace; null: there is none with this name. If that is no longer so: 409. "
        "Leave it out to replace whatever is there"))


# --------------------------------------------------------------------------- helpers


async def _card(card_id: int, language: str) -> ApiCard:
    cards = await ygo_service.load_card_database(language)
    card = next((c for c in cards if c.id == card_id), None)
    if card is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Card not found in database")
    return card


def _variant(card: ApiCard, variant_id: str) -> ApiCardSet:
    variant = next((v for v in card.card_sets if v.variant_id == variant_id), None)
    if variant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Variant not found")
    return variant


def _conflict(exc: VariantConflict) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT,
                         detail={"message": str(exc), "conflicts": exc.conflicts})


async def _saved(language: str, summary: str, work: Any) -> Any:
    """``(result, undo_id)`` of a change by hand."""
    try:
        return await updates.catalog_updates.edits.change(language, summary, work)
    except catalog_overlay.OverlayError as exc:
        raise _overlay_unreadable(exc) from exc
    except (DuplicatePasscodeError, NotNoted) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


def _overlay_unreadable(exc: Exception) -> HTTPException:
    if isinstance(exc, catalog_overlay.OverlayDamaged):
        return ApiError(409, own_changes_damaged(exc), "own_changes_damaged")
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


def _prefix(value: str) -> str:
    prefix = value.strip()
    if not prefix or "-" in prefix or len(prefix) > 20:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid set prefix")
    return prefix


def _banlist_name(name: str) -> str:
    if not _BANLIST_NAME.match(name) or ".." in name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid banlist name")
    return name


# --------------------------------------------------------------------------- overlay


@router.get("/db/overlay", response_model=Dict[str, Any])
async def get_overlay() -> Dict[str, Any]:
    """The catalog overlay document (all languages), for export and backups."""
    try:
        return await _io(ygo_service.get_overlay)
    except catalog_overlay.OverlayDamaged as exc:
        raise _overlay_unreadable(exc) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Overlay could not be read: {exc}") from exc


@router.get("/db/overlay/summary", response_model=Dict[str, Any])
async def get_overlay_summary() -> Dict[str, Any]:
    """Counts of local edits per language. If ``overlay.json`` is damaged, the counts are
    of the last good copy and ``overlay_error`` says what is wrong."""
    doc, error = await _io(ygo_service.overlay.load_with_fallback)
    return {"schema_version": doc.get("schema_version"), "updated_at": doc.get("updated_at"),
            "overlay_error": error or ygo_service.overlay_error,
            "languages": catalog_overlay.summarize(doc)}


class BakedEdit(BaseModel):
    card_id: int
    name: Optional[str]
    kind: str = Field(description="card, field, variant_add or variant_edit")
    field: Optional[str] = None
    variant_id: Optional[str] = None
    set_code: Optional[str] = None


class BakedEdits(BaseModel):
    language: str
    total: int
    items: List[BakedEdit] = Field(description="The first 500")


@router.get("/db/overlay/baked", response_model=BakedEdits)
async def get_baked_edits(language: str = Depends(_language)) -> Dict[str, Any]:
    """Local edits that an older version also wrote into the base card database (#643). Harmless while the
    overlay holds them; the next refresh takes them out of the base."""
    return await ygo_service.baked_edits(language)


@router.get("/db/overlay/migration", response_model=MigrationStatus, response_model_exclude_unset=True)
async def get_migration_status(language: str = Depends(_language)) -> Dict[str, Any]:
    """Whether the one-time overlay migration ran (``status``: pending, deferred, running, failed, done).
    Backups (#572) should only export an overlay whose status is ``done``."""
    return await _io(ygo_service.migration_status, language)


@router.get("/db/overlay/migration/report", response_model=Dict[str, Any], dependencies=ADMIN)
async def get_migration_report(language: str = Depends(_language)) -> Dict[str, Any]:
    """What the migration turned into overlay entries, with items marked for review."""
    report = await _io(ygo_service.migration_report, language)
    if report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No migration report")
    return report


@router.get("/db/overlay/migration/kept", response_model=OldEdits, dependencies=ADMIN)
async def list_kept_edits(language: str = Depends(_language)) -> Any:
    """What the migration took over from the old card database as own changes, by kind, and what it did not keep."""
    def read() -> Dict[str, Any]:
        return {"language": language, "items": catalog_migration.kept_edits(
            ygo_service.migration_report(language), ygo_service.overlay.load_with_fallback()[0]["languages"].get(language))}
    return await _io(read)


@router.get("/db/overlay/migration/possible-deletions", response_model=MigrationReview, dependencies=ADMIN)
async def list_possible_deletions(language: str = Depends(_language), offset: int = Query(0, ge=0),
                                  limit: int = Query(200, ge=1, le=5000)) -> Any:
    """Printings and cards that the sources have and the old database did not: perhaps deleted on purpose."""
    rows = catalog_migration.possible_deletions(await _io(ygo_service.migration_report, language))
    states = dict(Counter(row.get("state", "pending") for row in rows))
    rows.sort(key=lambda row: row.get("state", "pending") != "pending")
    return {"language": language, "items": [{**row, "card": None} for row in rows[offset:offset + limit]],
            "total": len(rows), "states": states}


@router.post("/db/overlay/migration/possible-deletions", response_model=DeletionsChanged, dependencies=ADMIN)
async def resolve_possible_deletions(request: PossibleDeletionsAction,
                                     language: str = Depends(_language)) -> Dict[str, Any]:
    """Apply, dismiss or undo possible deletions from the migration report. The migration
    never hides anything itself; ``apply`` hides the chosen printings (audited), ``undo``
    puts applied ones back and reopens dismissed ones."""
    try:
        return await ygo_service.resolve_possible_deletions(request.ids, request.action, language)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc).strip("'\"")) from exc
    except catalog_overlay.OverlayError as exc:
        raise _overlay_unreadable(exc) from exc


@router.post("/db/overlay/migration", response_model=MigrationStatus, response_model_exclude_unset=True, dependencies=ADMIN)
async def run_migration(language: str = Depends(_language)) -> Dict[str, Any]:
    """Run the migration now (it also runs at startup and at the first refresh)."""
    try:
        return await ygo_service.migrate_language(language)
    except CatalogMigrationDeferred as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail=f"Upstream database unavailable, migration deferred: {exc}") from exc
    except catalog_overlay.OverlayError as exc:
        raise _overlay_unreadable(exc) from exc
    except Exception as exc:  # recorded as status "failed" with the error
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Overlay migration failed: {exc}") from exc


@router.post("/db/overlay/last-good", response_model=GoodCopyUsed, dependencies=ADMIN)
async def use_last_good_copy() -> Any:
    """Uses the last good copy of the own changes instead of a damaged ``overlay.json``. The damaged file stays beside
    it. Cards are updated again then."""
    try:
        used = await ygo_service.use_good_overlay()
    except (LookupError, catalog_overlay.OverlayError, OSError) as exc:
        raise ApiError(409, str(exc.args[0] if exc.args else exc), "conflict") from exc
    with contextlib.suppress(LookupError, ValueError, UpdatesOff):  # else the next daily run does it
        updates.update_scheduler.run_now(["catalog"], again=True)
    return used


@router.post("/db/overlay/last-good/keep-file", response_model=GoodCopyUsed, dependencies=ADMIN)
async def keep_smaller_file(body: KeepSmaller) -> Any:
    """Uses ``overlay.json`` although it lacks changes that the last good copy has. That copy stays among the former ones.
    409: there is nothing to decide, or something else is missing now."""
    try:
        return await ygo_service.keep_smaller_overlay(body.lost)
    except (LookupError, catalog_overlay.OverlayError) as exc:
        raise ApiError(409, str(exc.args[0]), "conflict") from exc


@router.post("/db/overlay/last-good/undo", response_model=GoodCopyUsed, dependencies=ADMIN)
async def undo_last_good_copy(body: GoodCopyUsed) -> Any:
    """Takes back which file was used. 409 if own changes were made since."""
    try:
        await ygo_service.undo_good_overlay(body.kept, body.used_at)
    except (LookupError, ValueError) as exc:
        raise ApiError(409, str(exc.args[0]), "conflict") from exc
    return body


@router.put("/db/overlay", response_model=Dict[str, Any], dependencies=ADMIN)
async def put_overlay(doc: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """Replace the overlay (e.g. from a backup) and apply it to the loaded databases."""
    try:
        summary = await ygo_service.import_overlay(doc)
    except catalog_overlay.OverlayError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"languages": summary}


# --------------------------------------------------------------------------- reviewed update (#632)


class UpdateCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    languages: Optional[List[str]] = Field(None, description="Default: all five")
    refresh: bool = Field(False, description="Download both sources again instead of using the cache")
    max_requests: Optional[int] = Field(None, ge=0, description="Real-network request budget; 0: cache only")
    released_only: bool = Field(True, description="New cards only when Yugipedia lists them as released (TCG)")
    wait: bool = Field(False, description="Wait for the report instead of running in the background")


class UpdateApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: Optional[List[str]] = Field(None, description="Report item ids; picks exactly these")
    categories: Optional[List[str]] = Field(
        None, description="new_card, new_printing, rename, text, field, or field:<name> (e.g. field:def)")
    include_flagged: bool = Field(False, description="With categories or all: also items flagged as suspicious "
                                                      "or where the sources disagree (not preselected)")
    dry_run: bool = Field(True, description="Default: only show what would be applied")
    safe_only: bool = Field(False, description="Only safe items: known rarity, confirmed by Yugipedia, released, "
                                               "sources agree (also among ``ids``)")


def _report_summary(report: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not report:
        return None
    return {k: v for k, v in report.items() if not k.endswith("items")}


@router.get("/db/update", response_model=Dict[str, Any])
async def update_status() -> Dict[str, Any]:
    """Status of the reviewed catalog update and the counts of the last dry-run report."""
    from src.services.catalog_update import update_job

    return {"running": update_job.running, "status": update_job.status,
            "report": _report_summary(await _io_bound(update_job.report)),
            "applied": (await _io_bound(update_job.applied))[-10:]}


@router.post("/db/update/check", response_model=Dict[str, Any], dependencies=ADMIN)
async def update_check(request: UpdateCheckRequest = Body(UpdateCheckRequest())) -> Dict[str, Any]:
    """Fetch Yugipedia and YGOPRODeck (cached, resumable) and write a dry-run report. Changes nothing."""
    from src.services.catalog_update import update_job

    options = request.model_dump(exclude={"wait"})
    try:
        if request.wait:
            return {"running": False, "report": _report_summary(await update_job.check(**options))}
        update_job.start(**options)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Check failed: {exc}") from exc
    return {"running": True, "status": update_job.status}


@router.get("/db/update/items", response_model=Dict[str, Any])
async def update_items(category: Optional[str] = Query(None), language: Optional[str] = Query(None),
                       kind: Literal["items", "conflicts", "unreleased", "local", "not_importable"] = Query("items"),
                       rarity: Optional[str] = Query(None, description="Rarity (case-insensitive)"),
                       suspicious: Optional[bool] = Query(None),
                       limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)) -> Dict[str, Any]:
    """Items of the last report: proposed changes, conflicts (not proposed) or skipped unreleased cards."""
    from src.services.catalog_update import update_job

    report = await _io_bound(update_job.report)
    if not report:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No report; run a check first")
    rows = report.get({"items": "items", "conflicts": "conflict_items", "unreleased": "unreleased_items",
                       "local": "local_disagree_items", "not_importable": "not_importable_items"}[kind]) or []
    if category:
        rows = [r for r in rows if r.get("category") == category or r.get("field") == category.split(":")[-1]]
    if language:
        rows = [r for r in rows if r.get("language") == language]
    if rarity:
        rows = [r for r in rows if rarity.lower() in {str(r.get("rarity_name") or "").lower(),
                                                      str(r.get("rarity") or "").lower()}]
    if suspicious is not None:
        rows = [r for r in rows if bool(r.get("suspicious")) == suspicious]
    return {"total": len(rows), "offset": offset, "items": rows[offset:offset + limit]}


@router.post("/db/update/apply", response_model=Dict[str, Any], dependencies=ADMIN)
async def update_apply(request: UpdateApplyRequest = Body(UpdateApplyRequest())) -> Dict[str, Any]:
    """Apply report items as audited, undoable catalog edits (kept in the overlay). Local edits are never
    overwritten: fields with a local edit are not in the report. Default ``dry_run: true``."""
    from src.services.catalog_update import update_job

    try:
        return await update_job.apply(request.ids, request.categories, request.include_flagged, request.dry_run,
                                      request.safe_only)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except catalog_overlay.OverlayError as exc:
        raise _overlay_unreadable(exc) from exc


class UpdateUndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    apply_id: Optional[str] = Field(None, description="An apply's undo id (GET /db/update → applied); default: the last")


@router.post("/db/update/undo", response_model=Dict[str, Any], dependencies=ADMIN)
async def update_undo(request: UpdateUndoRequest = Body(UpdateUndoRequest())) -> Dict[str, Any]:
    """Undo one apply: values back, added cards and printings removed. Cards changed again since the apply are
    left alone and listed under ``kept``."""
    from src.services.catalog_update import update_job

    try:
        return await update_job.undo(request.apply_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except catalog_overlay.OverlayError as exc:
        raise _overlay_unreadable(exc) from exc


# --------------------------------------------------------------------------- duplicate passcodes (#641)


class DuplicateMergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field("en", pattern=LANGUAGE_PATTERN)
    ids: Optional[List[int]] = Field(None, description="Card ids to merge; default every duplicated one")
    dry_run: bool = Field(True, description="Default: only the report")


class DuplicateUndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field("en", pattern=LANGUAGE_PATTERN)
    merge_id: Optional[str] = None


@router.get("/db/duplicates", response_model=DoubledCards, response_model_exclude_unset=True)
async def duplicates_report(language: str = Depends(_language)) -> Dict[str, Any]:
    """Passcodes listed more than once in the card database: copies, differences, printings, merged card."""
    return await ygo_service.duplicate_report(language)


@router.post("/db/duplicates/merge", response_model=MergeResult, response_model_exclude_unset=True, dependencies=ADMIN)
async def duplicates_merge(request: DuplicateMergeRequest = Body(DuplicateMergeRequest())) -> Dict[str, Any]:
    """Merge each duplicated passcode into one card: every printing (variant ids kept) and artwork, per field
    the Yugipedia-confirmed value; local edits still apply on top. Default ``dry_run``; undo with
    ``/db/duplicates/undo``."""
    if request.dry_run:
        return {"dry_run": True, **await ygo_service.duplicate_report(request.language)}
    try:
        return {"dry_run": False, **await ygo_service.merge_duplicate_passcodes(request.language, request.ids)}
    except catalog_overlay.OverlayError as exc:
        raise _overlay_unreadable(exc) from exc


@router.post("/db/duplicates/undo", response_model=MergeUndone, response_model_exclude_unset=True, dependencies=ADMIN)
async def duplicates_undo(request: DuplicateUndoRequest = Body(DuplicateUndoRequest())) -> Dict[str, Any]:
    """Undo a duplicate merge (default the last one): the copies are put back."""
    try:
        return await ygo_service.undo_duplicate_merge(request.merge_id, request.language)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# --------------------------------------------------------------------------- raw refresh (advanced)


@router.post("/db/refresh", response_model=RefreshResponse, dependencies=ADMIN)
async def refresh_database(request: RefreshRequest = Body(RefreshRequest())) -> RefreshResponse:
    """Advanced: the old blind refresh. Downloads YGOPRODeck's database and replaces the catalog with it
    (local edits are re-applied). Prefer the reviewed update (``/db/update``), see docs/Catalog.md."""
    try:
        await ygo_service.fetch_card_database(request.language, early=True)
    except catalog_overlay.OverlayError as exc:
        raise _overlay_unreadable(exc) from exc
    except CatalogGuardError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SourceError as exc:
        if not exc.retry_at:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Refresh failed: {exc}") from exc
        minutes = max(1, math.ceil((exc.retry_at - now()).total_seconds() / 60))
        wait = f"{math.ceil(minutes / 60)} hours" if minutes > 90 else "1 minute" if minutes == 1 else f"{minutes} minutes"
        raise ApiError(503, f"{SOURCES[exc.source].title} can be asked again in {wait}, not before: the last try failed.",
                       "source_waiting") from exc
    except Exception as exc:
        why = reason(exc)
        detail = "YGOPRODeck did not answer, so nothing was downloaded." if why == "No answer" else f"Refresh failed: {why}"
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=detail) from exc
    cards, variants = await ygo_service.get_database_counts(request.language)
    return RefreshResponse(language=request.language, cards=cards, variants=variants,
                           unreleased_skipped=ygo_service.skipped_unreleased.get(request.language, 0))


# --------------------------------------------------------------------------- not released yet


class UnreleasedPrinting(BaseModel):
    card_id: int
    name: str
    variant_id: str
    set_code: str
    set_name: str
    set_rarity: str
    image_id: Optional[int]
    released: str = Field(description="The day it comes out")
    in_use: bool = Field(description="Somebody owns it or has it waiting, or a deck needs the card: it is not removed")


class UnreleasedList(BaseModel):
    items: List[UnreleasedPrinting]


class UnreleasedRemove(BaseModel):
    variant_ids: List[str] = Field(description="Printings from the list", min_length=1)


class UnreleasedRemoved(BaseModel):
    removed: int
    undo_id: Optional[str] = Field(None, description="For ``POST /db/edits/{edit_id}/undo``; missing if nothing was removed")


@router.get("/db/unreleased", response_model=UnreleasedList, dependencies=ADMIN)
async def list_unreleased(language: str = Depends(_language)) -> Any:
    """Printings in the card database that are not released yet."""
    try:
        return {"items": [vars(entry) for entry in await unreleased_cleanup.listing(language)]}
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"A file could not be read: {reason(exc)}") from exc


@router.post("/db/unreleased/remove", response_model=UnreleasedRemoved, dependencies=ADMIN)
async def remove_unreleased(request: UnreleasedRemove, language: str = Depends(_language)) -> Any:
    """Take unreleased printings out of the card database. Those in use stay. Each comes back on its release day."""
    try:
        removed, undo_id = await unreleased_cleanup.remove(language, request.variant_ids)
    except catalog_overlay.OverlayError as exc:
        raise _overlay_unreadable(exc) from exc
    except unreleased_cleanup.Unreadable as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"A file could not be read: {reason(exc.__cause__)}",
                            headers=NOTHING_SAVED) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"A file could not be read: {reason(exc)}") from exc
    return {"removed": removed, "undo_id": undo_id}


# --------------------------------------------------------------------------- cards


class SavedCard(ApiCard):
    undo_id: Optional[str] = Field(None, description="For ``POST /db/edits/{edit_id}/undo``; missing if nothing was changed")


class SavedPrinting(ApiCardSet):
    undo_id: Optional[str] = None


@router.post("/db/cards", response_model=SavedCard, status_code=status.HTTP_201_CREATED, dependencies=ADMIN)
async def create_custom_card(request: CustomCardCreate, language: str = Depends(_language)) -> Any:
    data = request.model_dump(exclude_unset=True, by_alias=True, mode="json")
    try:
        card, undo_id = await _saved(language, f"{request.name} added", lambda: ygo_service.create_custom_card(data, language))
        return {**card.model_dump(mode="json", by_alias=True), "undo_id": undo_id}
    except ValueError as exc:
        detail = str(exc)
        code = status.HTTP_409_CONFLICT if "already exists" in detail else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=detail) from exc


class CardEditUndo(BaseModel):
    """What an edit changed. Send it to ``POST /db/cards/{card_id}/undo`` to take the edit back."""

    model_config = ConfigDict(extra="forbid")

    changed: CardFieldsUpdate
    before: CardFieldsUpdate
    corrected: List[str] = Field(description="Those of the fields that had a local edit before")


class EditedCard(SavedCard):
    undo: Optional[CardEditUndo] = Field(None, description="Missing if nothing was changed")


def _values(values: Dict[str, Any], names: List[str]) -> CardFieldsUpdate:
    return CardFieldsUpdate(**{name: values.get(name) for name in names})


@router.post("/db/cards/{card_id}/undo", response_model=ApiCard, dependencies=ADMIN)
async def undo_card_edit(card_id: int, request: CardEditUndo, language: str = Depends(_language)) -> ApiCard:
    """Take back an edit of card fields: the values before it. ``409`` if the card was edited again since."""
    changed, before = (one.model_dump(exclude_unset=True, by_alias=True, mode="json") for one in (request.changed, request.before))
    if not before or set(changed) != set(before):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="changed and before must name the same fields")
    try:
        return await ygo_service.undo_card_fields(card_id, changed, before, request.corrected, language)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Card not found in database") from None
    except ValueError as exc:
        raise _overlay_unreadable(exc) from exc


@router.patch("/db/cards/{card_id}", response_model=EditedCard, dependencies=ADMIN)
async def update_card_fields(card_id: int, request: CardFieldsChange,
                             language: str = Depends(_language)) -> Any:
    fields = request.model_dump(exclude_unset=True, by_alias=True, mode="json")
    expected = fields.pop("expected", None)
    if not fields:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to change")
    before = (await _card(card_id, language)).model_dump(mode="json", by_alias=True)
    corrected = await ygo_service.corrected_fields(card_id, language)
    try:
        card, undo_id = await _saved(language, "Card corrected", lambda: ygo_service.update_card_fields(card_id, fields, language, expected))
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Card not found in database") from None
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    after = card.model_dump(mode="json", by_alias=True)
    changed = [name for name in fields if before.get(name) != after.get(name)]
    undo = CardEditUndo(changed=_values(after, changed), before=_values(before, changed),
                        corrected=[name for name in changed if name in corrected]) if changed else None
    return JSONResponse(jsonable_encoder({**after, "undo_id": undo_id,
                                          "undo": undo and undo.model_dump(exclude_unset=True, by_alias=True)}))


@router.delete("/db/cards/{card_id}", response_model=CountResponse, dependencies=ADMIN)
async def delete_card(card_id: int, language: str = Depends(_language)) -> CountResponse:
    deleted, undo_id = await _saved(language, "Card deleted", lambda: ygo_service.delete_card(card_id, language))
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Card not found in database")
    return CountResponse(count=1, message="Card deleted", undo_id=undo_id)


@router.delete("/db/cards/{card_id}/edits", response_model=CountResponse, dependencies=ADMIN)
async def forget_card_edits(card_id: int, part: Literal["fields", "variants", "all"] = "fields",
                            variant_id: Optional[str] = Query(None, min_length=1),
                            language: str = Depends(_language)) -> CountResponse:
    """Drop local edits of a card from the overlay (e.g. a migrated text edit that was
    really an upstream errata), or with ``variant_id`` only that variant's add, edit or
    deletion. The source's values show again at once. Custom cards: 400."""
    try:
        found, undo_id = await _saved(language, "Own changes removed",
                                      lambda: ygo_service.forget_card_edits(card_id, part, language, variant_id=variant_id))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No local edits of this kind")
    what = f"variant {variant_id}" if variant_id else part
    return CountResponse(count=1, message=f"Local {what} edits forgotten; the source's values apply again",
                         undo_id=undo_id)


@router.post("/db/cards/{card_id}/variants", response_model=SavedPrinting,
             status_code=status.HTTP_201_CREATED, dependencies=ADMIN)
async def add_variant(card_id: int, request: VariantCreate, language: str = Depends(_language)) -> Any:
    await _card(card_id, language)
    if request.set_name:
        try:
            await ygo_service.refuse_new_set_under_taken_code(request.set_code, request.set_name, language)
        except CodeTaken as exc:
            raise ApiError(409, str(exc), "code_taken", field="set_code") from exc
    set_name = request.set_name or await ygo_service.get_set_name_by_code(request.set_code) or "Custom Set"
    try:
        variant, undo_id = await _saved(language, f"{request.set_code} added", lambda: ygo_service.add_card_variant(
            card_id=card_id, set_name=set_name, set_code=request.set_code,
            set_rarity=request.set_rarity, set_rarity_code=request.set_rarity_code,
            set_price=request.set_price, image_id=request.image_id, language=language,
        ))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if variant is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Variant already exists")
    return {**variant.model_dump(by_alias=True), "undo_id": undo_id}


class ArtworkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_ids: List[str] = Field(..., min_length=1, max_length=2000)
    image_id: int = Field(..., gt=0)
    as_new: bool = Field(False, description="Leave these printings as they are and add one with the artwork beside each")


class SkippedPrinting(BaseModel):
    set_code: str
    set_rarity: str


class ArtworkResult(BaseModel):
    changed: int
    skipped: List[SkippedPrinting] = Field(description="They would be the same as another printing of the card")
    undo_id: Optional[str] = None


@router.post("/db/cards/{card_id}/artwork", response_model=ArtworkResult, dependencies=ADMIN)
async def set_artwork(card_id: int, request: ArtworkRequest, language: str = Depends(_language)) -> Any:
    """One artwork for several printings of a card."""
    card = await _card(card_id, language)
    known = {v.variant_id for v in card.card_sets}
    if not set(request.variant_ids) <= known:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="One of the printings is not there any more")
    done, undo_id = await _saved(language, "Artwork changed", lambda: ygo_service.set_artwork(
        card_id, request.variant_ids, request.image_id, request.as_new, language))
    return {"changed": done["changed"], "undo_id": undo_id,
            "skipped": [{"set_code": v.set_code, "set_rarity": v.set_rarity} for v in done["skipped"]]}


@router.patch("/db/cards/{card_id}/variants/{variant_id}", response_model=SavedPrinting, dependencies=ADMIN)
async def update_variant(card_id: int, variant_id: str, request: VariantUpdate,
                         language: str = Depends(_language)) -> Any:
    changes = request.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to change")
    card = await _card(card_id, language)
    current = _variant(card, variant_id)
    try:
        ok, undo_id = await _saved(language, f"{current.set_code} changed", lambda: ygo_service.update_card_variant(
            card_id=card_id, variant_id=variant_id,
            set_code=changes.get("set_code") or current.set_code,
            set_rarity=changes.get("set_rarity") or current.set_rarity,
            image_id=changes["image_id"] if "image_id" in changes else current.image_id,
            language=language,
            cardmarket_url=changes.get("cardmarket_url"),
        ))
    except VariantConflict as exc:
        raise _conflict(exc) from exc
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Variant not found")
    return {**_variant(await _card(card_id, language), variant_id).model_dump(by_alias=True), "undo_id": undo_id}


@router.delete("/db/cards/{card_id}/variants/{variant_id}", response_model=CountResponse, dependencies=ADMIN)
async def delete_variant(card_id: int, variant_id: str, language: str = Depends(_language)) -> CountResponse:
    printing = _variant(await _card(card_id, language), variant_id)
    deleted, undo_id = await _saved(language, f"{printing.set_code} deleted",
                                    lambda: ygo_service.delete_card_variant(card_id, variant_id, language))
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Variant not found")
    return CountResponse(count=1, message="Variant deleted", undo_id=undo_id)


# --------------------------------------------------------------------------- one card for its form, own changes


class RemovedPrinting(BaseModel):
    variant_id: str
    set_code: str
    set_rarity: str


class CardEntry(BaseModel):
    card: Optional[ApiCard] = Field(description="Null: deleted by hand")
    is_own: bool = Field(description="Added by hand; no source has it")
    fields: List[str] = Field(description="Values changed by hand")
    printings: Dict[str, Literal["add", "edit", "delete"]] = Field(description="Printings changed by hand, by their id")
    removed: List[RemovedPrinting]
    languages: List[str] = Field(description="Of the card databases on this server")
    in_collections: Optional[List[str]] = Field(description="Its printings of which a collection has copies; null: a collection could not be read")


class OwnCard(BaseModel):
    card_id: int
    name: str
    image_id: Optional[int]
    is_own: bool
    deleted: bool
    fields: List[str]
    added: int
    edited: int
    removed: int
    undo_id: Optional[str] = Field(None, description="Of a deleted own card: brings it back with ``POST /db/edits/{edit_id}/undo``")


class SetCorrection(BaseModel):
    """Only what was corrected is there."""

    name: Optional[str] = None
    date: Optional[str] = None
    picture: Optional[str] = None


class OwnSet(BaseModel):
    set: Optional[str]
    renamed_to: Optional[str] = Field(description="The new code. Null, and nothing corrected: deleted")
    name: Optional[str] = Field(None, description="Of a corrected set: what it was called")
    corrected: Optional[SetCorrection] = None
    at: Optional[str]
    undo_id: Optional[str] = Field(None, description="For `/db/edits/{edit_id}/undo`. Null: not noted any more")


class OwnChanges(BaseModel):
    cards: List[OwnCard]
    sets: List[OwnSet]
    total: int


class EditUndone(BaseModel):
    id: str
    summary: str


@router.get("/db/cards/{card_id}/entry", response_model=CardEntry)
async def get_card_entry(card_id: int, language: str = Depends(_language)) -> Any:
    """A card with everything that can be changed about it, and what of it was changed by hand."""
    cards = await ygo_service.load_card_database(language)
    card = next((c for c in cards if c.id == card_id), None)

    def read() -> Any:
        try:
            used = updates.catalog_updates.printings_in_collections()
        except (OSError, ValueError):
            used = None
        return ygo_service.overlay.language(language)["cards"].get(str(card_id)), ygo_service.database_languages(), used

    try:
        entry, languages, used = await _io(read)
    except (OSError, ValueError) as exc:
        raise _overlay_unreadable(exc) from exc
    if card is None and entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Card not found in database")
    return {"card": card, "languages": languages, **edited_parts(entry),
            "in_collections": None if used is None else [s.variant_id for s in (card.card_sets if card else []) if used.has(card_id, s.model_dump(include={"variant_id", "set_code", "set_rarity"}))]}


PICTURE_FORM = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {"type": "object", "properties": {
    "file": {"type": "string", "format": "binary", "description": "The picture; or `link`"},
    "link": {"type": "string", "description": "Address of the picture on the internet"},
    "large_file": {"type": "string", "format": "binary", "description": "Another file for the large view; or `large_link`"},
    "large_link": {"type": "string"}}}}}}}


async def _sent_pictures(form: Any, *which: str) -> List[Any]:
    """The pictures of a form. The first one is needed."""
    found: List[Any] = []
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):  # for all links together
            for prefix in which:
                found.append(await picture_from(form, prefix) if not found or found[0] is not None else None)
    except TimeoutError as exc:
        raise ApiError(422, "The website took too long to answer.", "picture_not_loaded", field="link") from exc
    if found[0] is None:
        raise ApiError(422, "Choose a picture or enter a link.", "picture_missing", field="file")
    return found


class PictureStored(BaseModel):
    image_id: int = Field(description="Give it to a printing; before that nothing shows it")


@router.post("/db/cards/{card_id}/pictures", response_model=PictureStored, status_code=status.HTTP_201_CREATED, dependencies=ADMIN,
             openapi_extra=PICTURE_FORM)
async def store_picture(card_id: int, request: Request, language: str = Depends(_language)) -> Any:
    """Keep a new artwork of a card from a file or a link (JPEG, PNG, WebP or GIF, at most 15 MB)."""
    await _card(card_id, language)
    form = await uploads.read_form(request, 2 * MAX_IMAGE_BYTES, TOO_LARGE)
    picture, large = await _sent_pictures(form, "", "large_")
    try:
        files = await _io(card_pictures.prepare_artwork, picture, large)
    except card_pictures.UnusablePicture as exc:
        raise ApiError(422, str(exc), "picture_unusable", field="file") from exc
    return {"image_id": await _io(card_pictures.store_artwork, await ygo_service.load_card_database(language), *files)}


@router.get("/db/edits", response_model=OwnChanges)
async def get_own_changes(language: str = Depends(_language), offset: int = Query(0, ge=0),
                          limit: int = Query(200, ge=1, le=5000)) -> Any:
    """What is different from the sources because somebody changed it by hand."""
    try:
        own = await updates.catalog_updates.edits.own(language)
    except (OSError, ValueError) as exc:
        raise _overlay_unreadable(exc) from exc
    return {"cards": own["cards"][offset:offset + limit], "sets": own["sets"], "total": len(own["cards"])}


@router.post("/db/edits/{edit_id}/undo", response_model=EditUndone, dependencies=ADMIN)
async def undo_edit(edit_id: str) -> Any:
    """Take back one change by hand, completely; ``409`` with the reason if that is not possible any more."""
    try:
        return await updates.catalog_updates.edits.undo(edit_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.args[0])) from exc
    except AlreadyUndone as exc:
        raise ApiError(409, str(exc), "already_undone") from exc
    except (EditRefused, catalog_overlay.OverlayError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Unreadable as exc:
        raise HTTPException(status_code=503, detail=str(exc), headers=NOTHING_SAVED) from exc


# --------------------------------------------------------------------------- sets


@router.post("/db/sets/{prefix}/rename", response_model=CountResponse, dependencies=ADMIN)
async def rename_set_prefix(prefix: str, request: PrefixRename, language: str = Depends(_language)) -> CountResponse:
    old = _prefix(prefix)
    if old == request.new_prefix:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="New prefix equals the old one")
    try:
        count, undo_id = await _saved(language, f"{old} renamed to {request.new_prefix}",
                                      lambda: ygo_service.bulk_update_set_prefix(old, request.new_prefix, language))
    except VariantConflict as exc:
        raise _conflict(exc) from exc
    except CodeTaken as exc:
        raise ApiError(409, str(exc), "code_taken", field="new_prefix") from exc
    if not count:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No variants with this set prefix")
    return CountResponse(count=count, message=f"Renamed {count} variants from {old} to {request.new_prefix}", undo_id=undo_id)


async def _correct_set(prefix: str, set_name: str, data: Dict[str, Any], language: str) -> SetCorrected:
    try:
        count, undo_id = await _saved(language, f"{set_name} corrected", lambda: ygo_service.edit_set(_prefix(prefix), set_name, data, language))
    except LookupError as exc:
        raise ApiError(409, "The list of sets does not have this set yet. Only its name can be corrected.", "set_not_listed") from exc
    except catalog_overlay.OverlayError:
        raise
    except ValueError as exc:
        raise ApiError(409, str(exc), "name_taken", field="name") from exc
    if not count:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This set is not there any more")
    return SetCorrected(undo_id=undo_id)


@router.patch("/db/sets/{prefix}", response_model=SetCorrected, dependencies=ADMIN)
async def correct_set(prefix: str, request: SetData, language: str = Depends(_language)) -> SetCorrected:
    """Correct the name or the day of one set. It stays so after every update."""
    data = request.model_dump(mode="json", include=request.model_fields_set - {"set_name"})
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Nothing to change")
    return await _correct_set(prefix, request.set_name, data, language)


@router.post("/db/sets/{prefix}/picture", response_model=SetCorrected, dependencies=ADMIN, openapi_extra={"requestBody": {"required": True, "content": {
    "multipart/form-data": {"schema": {"type": "object", "required": ["set_name"], "properties": {
        "set_name": {"type": "string", "description": "What the set is called; several can share a code"},
        "file": {"type": "string", "format": "binary", "description": "The picture; or `link`"},
        "link": {"type": "string", "description": "Address of the picture on the internet"}}}}}}})
async def change_set_picture(prefix: str, request: Request, language: str = Depends(_language)) -> SetCorrected:
    """Another picture for one set, from a file or a link (JPEG, PNG, WebP or GIF, at most 15 MB)."""
    form = await uploads.read_form(request, MAX_IMAGE_BYTES, TOO_LARGE)
    set_name = str(form.get("set_name") or "").strip()
    if not set_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="`set_name` is missing")
    picture, = await _sent_pictures(form, "")
    try:
        name = await _io(set_pictures.store_own, picture)
    except card_pictures.UnusablePicture as exc:
        raise ApiError(422, str(exc), "picture_unusable", field="file") from exc
    return await _correct_set(prefix, set_name, {"picture": name}, language)


@router.post("/db/sets/{prefix}/rarities", response_model=CountResponse, dependencies=ADMIN)
async def add_rarity_to_set(prefix: str, request: RarityAdd, language: str = Depends(_language)) -> CountResponse:
    target = _prefix(prefix)
    count, undo_id = await _saved(language, f"{request.rarity} added to {target}",
                                  lambda: ygo_service.bulk_add_rarity_to_set(target, request.rarity, language))
    return CountResponse(count=count, message=f"Added {count} {request.rarity} variants to {target}", undo_id=undo_id)


@router.delete("/db/sets/{prefix}", response_model=CountResponse, dependencies=ADMIN)
async def delete_set(prefix: str, language: str = Depends(_language)) -> CountResponse:
    target = _prefix(prefix)
    count, undo_id = await _saved(language, f"{target} deleted", lambda: ygo_service.bulk_delete_set(target, language))
    if not count:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No variants with this set prefix")
    return CountResponse(count=count, message=f"Deleted {count} variants of {target}", undo_id=undo_id)


# --------------------------------------------------------------------------- banlists


@router.get("/banlists", response_model=Union[List[str], List[BanListInfo]])
async def list_banlists(
    details: bool = Query(False, description="With date, kind and size instead of the names only"),
) -> Union[List[str], List[BanListInfo]]:
    if not details:
        return await _io(banlist_service.get_banlists)
    lists = await _io(deck_rules.ban_lists.all)
    return [BanListInfo(**{name: getattr(entry, name) for name in BanListInfo.model_fields}) for entry in lists]


async def _banlist(name: str) -> BanListContent:
    content = await banlist_service.load_banlist(name)
    if not isinstance(content, dict) or not isinstance(content["cards"], dict):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="The file of this ban list has another form than the app knows")
    cards = {str(card): str(value) for card, value in content["cards"].items()}
    return BanListContent(**{key: content[key] for key in BanListContent.model_fields if key in content}
                          | {"cards": cards, "revision": revision_of(content)})


@router.get("/banlists/{name}", response_model=BanListContent, response_model_exclude_unset=True)
async def get_banlist(name: str) -> BanListContent:
    if name not in await _io(banlist_service.get_banlists):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Banlist not found")
    return await _banlist(name)


@router.put("/banlists/{name}", response_model=BanListContent, response_model_exclude_unset=True, dependencies=ADMIN)
async def save_banlist(name: str, request: BanlistSave) -> BanListContent:
    """Create or replace a banlist (file name ``<name>`` or ``<name>_<date>``)."""
    name = _banlist_name(name)
    if deck_rules.is_official(name):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=(
            f"{deck_rules.split_name(name)[0]} is the name of an official list. Choose another name for your own"))
    by_points = request.type == "genesys" or (request.type is None and "genesys" in name.lower())
    read = deck_rules.points_of if by_points else deck_rules.limit_of
    wrong = [f"{card}: {value}" for card, value in request.cards.items()
             if ydk.card_id(card) is None or read(value.strip()) is None]
    if wrong:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=(
            f"Not understood: {', '.join(wrong[:3])}. "
            + ("Points are whole numbers" if by_points else "Use Forbidden, Limited, Semi-Limited or Unlimited")))
    cards = {card: value.strip() if by_points else deck_rules.usual_word(value) for card, value in request.cards.items()}
    await banlist_service.save_banlist(name, cards, date=request.date,
                                       banlist_type=request.type, max_points=request.max_points,
                                       **({"expected": request.revision} if "revision" in request.model_fields_set else {}))
    return await _banlist(f"{name}_{request.date}" if request.date else name)


@router.post("/banlists/refresh", response_model=List[str], dependencies=ADMIN)
async def refresh_banlists() -> List[str]:
    """Download the TCG, OCG, Goat and Genesys banlists again."""
    try:
        await banlist_service.fetch_default_banlists()
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Refresh failed: {reason(exc)}") from exc
    if banlist_service.problems:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Not everything was refreshed: {'; '.join(banlist_service.problems)}")
    return await _io(banlist_service.get_banlists)


_io = _io_bound
