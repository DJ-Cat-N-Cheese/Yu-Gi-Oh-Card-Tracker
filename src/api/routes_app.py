"""What the web app loads once and keeps, and the last choices (``/api/v1/app``, ``/api/v1/preferences``).

An address with a version never changes its content, so the browser asks for it once. ``/app/manifest`` names the
versions of now. A version that is no longer current answers 404 with ``code: version_changed``; the page then
reads the manifest again.
"""

import hashlib
import logging
import os
from typing import Any, Tuple

import requests
from fastapi import Header, Path, Query, Request
from fastapi.responses import Response
from pydantic import ValidationError

from src.api import common
from src.api.auth import iter_routes
from src.api.common import _io_bound, make_router
from src.api.errors import ApiError
from src.api.models_report import ReportBatch
from src.api.models_app import (CardSearchResult, CatalogCards, CatalogPrices, CatalogPrintings, CatalogTexts,
                                CompactCollection, Manifest, Preferences, Vocabulary)
from src.core import field_log, vocabulary
from src.core.persistence import revision_of
from src.core.utils import REGION_TO_LANGUAGE_MAP
from src.services import printing_names
from src.services import app_data, preferences, scanner
from src.core.limited_editions import LIMITED_EDITION_CODES
from src.services.search_service import search_service
from src.services.updates import shown_prices
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)
router = make_router("app")
data = app_data.AppData(ygo_service, shown_prices)

IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}
VERSION = Path(..., pattern="^[0-9a-f]{16}$", description="From `/app/manifest`")


LANGUAGE = Query("en", pattern="^[a-z]{2}$")
# The browser finds these itself, exactly: "Secret Rare" must not find every Rare.
FOUND_IN_THE_BROWSER = ("rarity", "set_code", "storage")
SEARCH_LIMIT = 500


def _body(content: bytes, headers: dict) -> Response:
    return Response(content, media_type="application/json", headers=headers)


def _changed() -> ApiError:
    return ApiError(404, "This version is no longer current. Read /app/manifest again.", "version_changed")


def _vocabulary() -> Vocabulary:
    content = {
        "rarities": vocabulary.rarities(), "conditions": vocabulary.conditions(), "languages": vocabulary.LANGUAGES,
        "card_kinds": vocabulary.CARD_KINDS, "monster_categories": vocabulary.MONSTER_CATEGORIES,
        "attributes": vocabulary.ATTRIBUTES, "spell_trap_types": vocabulary.SPELL_TRAP_TYPES,
        "limited_editions": LIMITED_EDITION_CODES, "regions": REGION_TO_LANGUAGE_MAP,
    }
    return Vocabulary(version=hashlib.sha256(app_data.to_json(content)).hexdigest()[:16], **content)


def _require_language(language: str) -> None:
    if language not in data.text_languages():
        raise ApiError(404, "The card texts of this language are not on this server.", "language_missing",
                       field="language")


async def _current_catalog(version: str) -> app_data.CatalogData:
    catalog = await data.catalog()
    if catalog.version != version:
        raise _changed()
    return catalog


@router.get("/app/manifest", response_model=Manifest)
async def get_manifest(response: Response) -> Any:
    response.headers["Cache-Control"] = "no-store"
    try:
        catalog, prices = await data.catalog(), await data.prices()
    except (OSError, requests.RequestException) as error:  # a new installation without internet
        logger.warning("There is no card catalog, and it could not be loaded: %s", error)
        raise ApiError(503, "There is no card catalog on this server yet, and it could not be loaded. Connect the "
                            "server to the internet and try again.", "no_catalog") from error
    return {
        "server_id": app_data.SERVER_ID,
        "catalog": {"version": catalog.version, "cards": len(catalog.card_ids), "printings": len(catalog.printing_refs),
                    "languages": data.text_languages()},
        "prices": {"version": prices.version},
        "vocabulary": _vocabulary().version,
        "features": {"scanner": bool(scanner.SCANNER_AVAILABLE)},
    }


@router.get("/app/catalog/{version}/cards", response_model=CatalogCards)
async def get_catalog_cards(version: str = VERSION) -> Any:
    return _body((await _current_catalog(version)).cards, IMMUTABLE)


@router.get("/app/catalog/{version}/printings", response_model=CatalogPrintings)
async def get_catalog_printings(version: str = VERSION) -> Any:
    return _body((await _current_catalog(version)).printings, IMMUTABLE)


@router.get("/app/catalog/{version}/texts", response_model=CatalogTexts)
async def get_catalog_texts(version: str = VERSION, language: str = LANGUAGE) -> Any:
    """Card texts of a language that is on this server (``languages`` in the manifest); nothing is downloaded."""
    catalog = await _current_catalog(version)
    _require_language(language)
    # The version covers the English catalog only, so another language is asked for again after a day.
    headers = IMMUTABLE if language == "en" else {"Cache-Control": "private, max-age=86400"}
    return _body(await data.texts(catalog, language), headers)


@router.get("/app/search", response_model=CardSearchResult)
async def search_cards(q: str = Query(..., max_length=100), language: str = LANGUAGE) -> Any:
    """What the browser cannot find by itself: names with typing errors or in another language, and card texts."""
    _require_language(language)
    await data.catalog()  # the search reads the loaded catalog
    hits = await _io_bound(search_service.search, q, limit=SEARCH_LIMIT, primary_language=language)
    return {"hits": [{"card_id": hit.card_id, "score": hit.score, "field": hit.match_field, "text": hit.matched_text}
                     for hit in hits if hit.match_field not in FOUND_IN_THE_BROWSER]}


@router.get("/app/prices/{version}", response_model=CatalogPrices)
async def get_catalog_prices(version: str = VERSION) -> Any:
    prices = await data.prices()
    if prices.version != version:
        raise _changed()
    return _body(prices.body, IMMUTABLE)


@router.get("/app/vocabulary", response_model=Vocabulary)
async def get_vocabulary() -> Any:
    """The words of all filters, with names that need no prior knowledge."""
    return _vocabulary()


def _read_collection(filename: str) -> Tuple[str, Any]:
    """The revision and the collection of the same moment."""
    manager = common.persistence_manager()
    path = os.path.join(manager.data_dir, filename)

    def revision() -> str:
        with open(path, "rb") as file:
            return revision_of(file.read())

    before = revision()
    for _ in range(5):
        collection = manager.load_collection(filename)
        after = revision()
        if after == before:
            break
        before = after
    return before, collection


@router.get("/collections/{filename}/compact", response_model=CompactCollection,
            responses={304: {"description": "Unchanged since the revision in `If-None-Match`"}})
async def get_compact_collection(filename: str, if_none_match: str = Header("")) -> Any:
    name = common.safe_collection_filename(filename)
    try:
        revision, collection = await _io_bound(_read_collection, name)
    except FileNotFoundError:
        raise common.collection_gone(name) from None
    except ValueError as error:
        raise common.bad_request(str(error)) from error
    corrected = printing_names.version()  # the codes shown can change while the file does not
    etag = f"{revision}~{corrected}" if corrected else revision
    headers = {"ETag": f'"{etag}"', "Cache-Control": "private, no-cache"}
    if etag in common.etags(if_none_match):
        return Response(status_code=304, headers=headers)
    content = await _io_bound(app_data.collection_columns, name, collection, revision)
    return _body(await _io_bound(app_data.to_json, content), headers)


def _valid_preferences(stored: dict) -> Preferences:
    """What of the stored choices still makes sense; a value of an older version is forgotten."""
    kept = {name: value for name, value in stored.items() if name in Preferences.model_fields}
    for _ in range(len(kept) + 1):
        try:
            return Preferences.model_validate(kept)
        except ValidationError as error:
            kept = {name: value for name, value in kept.items() if name not in {e["loc"][0] for e in error.errors()}}
    return Preferences()


@router.get("/preferences", response_model=Preferences)
async def get_preferences() -> Any:
    return _valid_preferences(await _io_bound(preferences.load_preferences))


@router.patch("/preferences", response_model=Preferences)
async def change_preferences(changes: Preferences) -> Any:
    """Change the named choices and keep the others. ``null`` forgets one."""
    if changes.collection is not None:
        common.safe_collection_filename(changes.collection)
    stored = await _io_bound(preferences.update_preferences, changes.model_dump(exclude_unset=True, exclude={"former_collections", "replaced_collection"}))
    return _valid_preferences(stored)


REPORT_BUDGET = field_log.Budget(240)  # lines a minute, of all pages together


@router.post("/app/reports", status_code=204, response_class=Response)
async def post_report(batch: ReportBatch, request: Request) -> None:
    """What the page saw, for the logs on this server (``src/core/field_log.py``). Nothing is done with it besides."""
    routes = {getattr(route, "path", None) for route in iter_routes(request.app.routes)}
    given = REPORT_BUDGET.take(len(batch.events))
    field_log.count("reports-dropped", len(batch.events) - given)
    for event in batch.events[:given]:
        facts = event.model_dump(exclude={"kind", "route", "request"}, exclude_none=True)
        route = event.route and (event.route if event.route in routes else "?")
        field_log.write(event.kind, log="scan" if event.kind.startswith("scan-") else "events", page_id=batch.page_id,
                        web=batch.build, browser=batch.browser, system=batch.system, dropped=batch.dropped or None, sent=batch.sent,
                        route=route, of=event.request, **facts)

