"""Catalog read routes and Yugipedia imports (``/api/v1/db``)."""

from datetime import date
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from src.api.common import ADMIN, make_router, resolve_api_card as _resolve_api_card
from src.api.models import ImportCardRequest, ImportResponse, ImportSetRequest, ImportUrlRequest, SetDetailResponse
from src.api.models_catalog import CardPreview, SetPreview
from src.core.models import ApiCard
from src.services import updates
from src.services.async_utils import io_bound
from src.services.catalog_sets import image_key, kind_of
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


class SetListEntry(BaseModel):
    model_config = ConfigDict(extra="allow")

    code: str
    name: str
    id: Optional[str] = Field(None, description="Tells sets with the same prefix apart; every route that takes a set code takes it too")
    date: Optional[str] = Field(None, description="Release date, as the source has it")
    count: Optional[int] = Field(None, description="Cards, as the source has it")
    released: Literal["yes", "announced", "unknown"]
    kind: Optional[Literal["booster", "structure_deck", "starter_deck", "tin", "special_edition", "tournament", "promotion"]] = Field(
        description="Only what its name says")
    picture: Optional[str] = Field(description="Address on this server; null if no source has one")


def _released(day: Optional[str], today: str) -> Literal["yes", "announced", "unknown"]:
    return "unknown" if not day or day[:4] == "0000" else "yes" if day <= today else "announced"


def _set_entry(entry: Dict[str, Any], prefix: str, today: str) -> SetListEntry:
    day, count = str(entry.get("date") or "") or None, str(entry.get("count") or "")
    code = str(entry.get("code") or prefix)
    return SetListEntry(**{**entry, "code": code, "name": str(entry.get("name") or code), "date": day, "count": int(count) if count.isdigit() else None,
                           "released": _released(day, today),
                           "kind": kind_of(entry.get("name")), "picture": f"/media/own-sets/{entry['picture']}" if entry.get("picture") else f"/media/sets/{image_key({**entry, 'code': code})}" if entry.get("image") else None})


@router.get("/db/sets", response_model=List[SetListEntry])
async def list_sets(q: str = Query("", max_length=100, description="Words of the name, or the beginning of the code"),
                    released: Optional[Literal["yes", "announced", "unknown"]] = None,
                    kind: Optional[str] = Query(None, max_length=30)) -> List[SetListEntry]:
    entries, today = await ygo_service.get_all_sets_info(), date.today().isoformat()

    def find() -> List[SetListEntry]:
        words = q.casefold().split()
        rows = (_set_entry(entry, "", today) for entry in entries)
        return [row for row in rows if (released is None or row.released == released) and (kind is None or row.kind == kind)
                and (row.code.casefold().startswith(q.strip().casefold()) or all(word in row.name.casefold() for word in words))]

    return await io_bound(find)


@router.get("/db/sets/{set_code}", response_model=SetDetailResponse)
async def get_set(set_code: str) -> SetDetailResponse:
    set_info = await ygo_service.get_set_info(set_code)
    if set_info is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Set not found")
    cards = await ygo_service.get_set_cards(set_code)
    return SetDetailResponse(set=set_info, cards=cards)


async def _page_of_card(url: str) -> Dict[str, Any]:
    page = await yugipedia_service.get_card_details(url)
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Yugipedia has no card at this address, or did not answer")
    if not (page.get("desc") or page.get("sets") or page.get("database_id")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This page is not about a card")
    return page


async def _page_of_set(url: str) -> Dict[str, Any]:
    page = await yugipedia_service.get_set_details(url)
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Yugipedia has no set at this address, or did not answer")
    return page


def _key(code: Any, rarity: Any) -> Tuple[str, str]:
    return str(code or "").upper(), str(rarity or "").casefold()


def _number(value: Any) -> Optional[int]:
    return value if isinstance(value, int) else None


@router.post("/db/import/card/preview", response_model=CardPreview, dependencies=ADMIN)
async def preview_card_from_yugipedia(request: ImportCardRequest) -> Any:
    """What ``/db/import/card`` would add. Changes nothing."""
    page = await _page_of_card(request.url)
    cards = await ygo_service.load_card_database(request.language)
    known = (next((c for c in cards if page.get("database_id") and c.id == page["database_id"]), None)
             or next((c for c in cards if c.name.lower() == page["name"].lower()), None))
    have = {_key(s.set_code, s.set_rarity) for s in known.card_sets} if known else set()
    return {**{name: page.get(name) or "" for name in ("name", "type", "desc")}, "defense": _number(page.get("def")),
            **{name: _number(page.get(name)) for name in ("atk", "level", "linkval")},
            "attribute": page.get("attribute") or None, "race": page.get("race") or None, "card_id": known and known.id,
            "printings": [{"set_code": s["set_code"], "set_name": s.get("set_name"), "set_rarity": s.get("set_rarity") or "",
                           "is_known": _key(s["set_code"], s.get("set_rarity")) in have}
                          for s in page.get("sets") or [] if s.get("set_code")]}


@router.post("/db/import/set/preview", response_model=SetPreview, dependencies=ADMIN)
async def preview_set_from_yugipedia(request: ImportUrlRequest) -> Any:
    """What ``/db/import/set`` would add. Changes nothing."""
    page = await _page_of_set(request.url)
    names = {c.name.lower(): c for c in await ygo_service.load_card_database()}
    rows = []
    for row in page.get("cards") or []:
        if row.get("name") and row.get("set_code"):
            card = names.get(row["name"].lower())
            rows.append({**row, "set_rarity": row.get("set_rarity") or "Common", "is_new_card": card is None,
                         "is_known": card is not None and _key(row["set_code"], row.get("set_rarity") or "Common")
                         in {_key(s.set_code, s.set_rarity) for s in card.card_sets}})
    return {"name": page["name"], "code": page.get("code"), "date": page.get("date"),
            "released": _released(page.get("date"), date.today().isoformat()), "cards": rows}


async def _imported(language: str, summary: str, work: Any) -> ImportResponse:
    (success, message), undo_id = await updates.catalog_updates.edits.change(language, summary, work)
    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
    return ImportResponse(success=success, message=message, undo_id=undo_id)


@router.post("/db/import/set", response_model=ImportResponse, dependencies=ADMIN)
async def import_set_from_yugipedia(request: ImportSetRequest) -> ImportResponse:
    """Adds the set also before its release, with a warning: its list may still change."""
    page = await _page_of_set(request.url)
    if request.set_name:
        page = {**page, "name": request.set_name}
    done = await _imported("en", f"{page.get('name') or 'Set'} added", lambda: ygo_service.import_set_from_yugipedia(page))
    if _released(page.get("date"), date.today().isoformat()) == "announced":
        done.warnings.append(f"This set is not released yet ({page['date']}). Its cards and rarities may still change and are then to be corrected by hand.")
    return done


@router.post("/db/import/card", response_model=ImportResponse, dependencies=ADMIN)
async def import_card_from_yugipedia(request: ImportCardRequest) -> ImportResponse:
    page = await _page_of_card(request.url)
    sets = page.get("sets") or []
    if request.printings is not None:
        wanted = {_key(one.set_code, one.set_rarity) for one in request.printings}
        sets = [s for s in sets if _key(s.get("set_code"), s.get("set_rarity")) in wanted]
        if {_key(s.get("set_code"), s.get("set_rarity")) for s in sets} != wanted:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The page was changed. Load the preview again.")
    return await _imported(request.language, f"{page.get('name') or 'Card'} added",
                           lambda: ygo_service.import_from_yugipedia(page, sets, language=request.language))
