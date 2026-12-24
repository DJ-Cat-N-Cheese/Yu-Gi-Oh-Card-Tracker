"""Automatic updates: ``/api/v1/updates``. Status needs ``read``; running a job and the switches need ``admin``."""

from __future__ import annotations

import asyncio
import contextlib
from collections import Counter
from typing import Any, Dict, List, Literal, Optional, Union

from fastapi import HTTPException, Query, status
from pydantic import BaseModel, Field

from src.api.common import ADMIN, bad_request, conflict, make_router, not_found
from src.api.errors import NOTHING_SAVED, ApiError
from src.services import updates
from src.services.banlist_service import AlreadyUndone, BanListRefused, banlist_service
from src.services.catalog_answers import AlreadyTakenBack
from src.services.catalog_base import CatalogGuardError
from src.services.catalog_overlay import OverlayError
from src.services.catalog_repair import RepairRefused
from src.services.catalog_updates import UpdateRefused
from src.services.offload import io_bound
from src.services.price_collection import folder_size
from src.services.price_series import PriceSeries
from src.services.price_thinning import CHOICE, PriceThinning
from src.services.sources import KEEP_DAILY_PRICES, Unreadable
from src.services.update_scheduler import UpdatesOff
from src.services.ygo_api import ygo_service

router = make_router("updates")
# One value of a card in the card database, such as its text, its attack or its link arrows.
FieldValue = Union[str, int, float, bool, List[Union[str, int, None]], None]


class UpdateJob(BaseModel):
    key: str
    title: str
    source: Optional[str] = Field(description="null: the job only works with data that is here already")
    every_hours: float
    state: Literal["running", "queued", "off", "due", "waiting"]
    progress: str = Field("", description="Text for people while the job runs")
    last_started: Optional[str] = None
    last_success: Optional[str] = None
    last_error: Optional[str] = Field(None, description="Set while the last run failed; the old data stays in use")
    retry_at: Optional[str] = None
    result: Optional[Dict[str, Any]] = Field(None, description="Numbers of the last good run; keys depend on the job")


class SmallerDownload(BaseModel):
    """A file with clearly fewer entries than the last good one. It is believed on the third day with this size."""

    name: str
    count: int
    before: int
    days: List[str]


class UpdateSource(BaseModel):
    key: str
    title: str
    note: str
    on: bool
    last_success: Optional[str] = None
    last_error: Optional[str] = None
    last_error_at: Optional[str] = None
    not_before: Optional[str] = Field(None, description="The source is not asked before this time")
    smaller: List[SmallerDownload] = Field([], description="Held back for now; the days are recorded once believed")


class UpdateStatus(BaseModel):
    enabled: bool
    catalog: bool = Field(description="New sets, cards, artworks and rarities come by themselves")
    contact: str = Field(description="Address sent with every request, so that a source can reach the app's makers")
    active: bool = Field(description="The scheduler runs in this process")
    other_process: bool = Field(description="Another app on the same data folder is updating; this one waits")
    problem: Optional[str] = Field(None, description="Text for people: why nothing can be updated, e.g. a folder without write access")
    running: Optional[str]
    jobs: List[UpdateJob]
    sources: List[UpdateSource]


class UpdateSettingsIn(BaseModel):
    enabled: Optional[bool] = Field(None, description="All automatic updates; 'run now' still works while off")
    catalog: Optional[bool] = Field(None, description="Automatic updates of the card database")
    contact: Optional[str] = Field(None, description="Empty: back to the public repository address")
    sources: Optional[Dict[str, bool]] = Field(None, description="Switch single sources on or off")
    thin_prices_after_days: Optional[int] = Field(None, ge=0, le=36500, description=(
        "Remove daily price files of months older than this, except one per month, once their prices are checked in "
        "the charts. 0 (default): keep them all; else at least 90. Removed files cannot be fetched again"))


class RunUpdatesIn(BaseModel):
    jobs: Optional[List[str]] = Field(None, description="Job keys; default all whose source is on")


class RunUpdatesResult(BaseModel):
    queued: List[str]


class CollectedPrices(BaseModel):
    source: Literal["cardmarket", "tcgplayer"]
    days: int
    first_day: Optional[str]
    last_day: Optional[str]
    missing_days: List[str] = Field(description="Days without a file between the first and the last, and refused days")
    thinned_days: int = Field(description="Days whose daily file was removed; their prices are still in the charts")
    bytes: int = Field(description="Size of the daily files")
    chart_bytes: int = Field(description="Size of the same prices sorted by product, for charts")


class ExchangeRate(BaseModel):
    date: str
    usd_per_eur: float
    source: str = "European Central Bank"


class ThinningPreview(BaseModel):
    after_days: int
    files: int = Field(description="Daily files that would be removed now")
    frees_bytes: int
    lost_for_good: str = Field(description="Text for people, to show next to the setting")


class PriceCollectionStatus(BaseModel):
    collected: List[CollectedPrices]
    rate: Optional[ExchangeRate] = Field(description="Newest exchange rate")
    bytes_total: int = Field(description="Space used by everything in data/prices")
    thin_prices_after_days: int = Field(description="0: all daily files are kept")
    thinning: ThinningPreview = Field(description="For the age asked for, else the one that is set, else 365 days")


@router.get("/updates", response_model=UpdateStatus)
async def update_status() -> Any:
    return await io_bound(updates.update_scheduler.status)


@router.patch("/updates", response_model=UpdateStatus, dependencies=ADMIN)
async def change_update_settings(body: UpdateSettingsIn) -> Any:
    try:
        await io_bound(updates.update_scheduler.settings.update, **body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
    updates.tell_pages()
    return await io_bound(updates.update_scheduler.status)


@router.post("/updates/run", response_model=RunUpdatesResult, status_code=status.HTTP_202_ACCEPTED, dependencies=ADMIN)
async def run_updates(body: RunUpdatesIn) -> Any:
    try:
        return {"queued": updates.update_scheduler.run_now(body.jobs)}
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    except (ValueError, UpdatesOff) as exc:
        raise conflict(str(exc)) from exc


@router.get("/updates/prices", response_model=PriceCollectionStatus)
async def price_collection_status(thin_after_days: Optional[int] = Query(
        None, ge=KEEP_DAILY_PRICES, le=36500, description="Preview of this setting")) -> Any:
    def read() -> Dict[str, Any]:
        chosen = updates.update_scheduler.settings.get()["thin_prices_after_days"]
        archive = updates.price_archive
        rates = archive.rates()
        newest = max(rates, default=None)
        return {"collected": [archive.summary(source) for source in ("cardmarket", "tcgplayer")],
                "rate": {"date": newest, "usd_per_eur": rates[newest]} if newest else None,
                "bytes_total": folder_size(archive.directory),
                "thin_prices_after_days": chosen,
                "thinning": PriceThinning(PriceSeries(archive)).preview(thin_after_days or chosen or CHOICE)}

    return await io_bound(read)


# --------------------------------------------------------------------------- card database


class CatalogCounts(BaseModel):
    cards: int = Field(description="New cards")
    printings: int = Field(description="New printings of known cards")
    fields: int = Field(description="Changed texts, names and stats")
    prices: int
    review: int = Field(description="Questions after this update")
    announced: int


class CatalogUpdate(BaseModel):
    id: str
    language: str
    at: str
    summary: str
    counts: CatalogCounts
    run: Optional[str] = Field(None, description="The same for all languages of one run; they are undone together")
    undone: Optional[str] = Field(None, description="When it was taken back completely")
    kept: Optional[int] = Field(None, description="Cards that an undo left as they are; it can be tried again")


class SkippedAnswer(BaseModel):
    id: Optional[str] = None
    card_id: Optional[int] = None
    name: Optional[str] = None
    set_code: Optional[str] = None
    field: Optional[str] = None
    reason: str


class CatalogChange(BaseModel):
    kind: Literal["card", "printing", "field", "artwork"]
    card_id: int
    name: str
    set_code: Optional[str] = None
    set_name: Optional[str] = None
    rarity: Optional[str] = None
    variant_id: Optional[str] = None
    printings: Optional[int] = Field(None, description="Of a new card")
    field: Optional[str] = None
    current: FieldValue = Field(None, description="Value before")
    proposed: FieldValue = Field(None, description="Value after; of a printing: the picture, if it is a further artwork of a code")


class CatalogUpdateDetail(CatalogUpdate):
    total: int
    changes: List[CatalogChange]


QuestionKind = Literal["printing", "artwork", "field", "unlisted", "renumbered", "many_changes"]


class ChangeExample(BaseModel):
    """What a download changes at one card."""

    card_id: int
    name: str
    field: str = Field(description="id: the card is gone; card_sets: a printing (set code, rarity)")
    current: FieldValue
    proposed: FieldValue


class CatalogQuestion(BaseModel):
    """Something the sources disagree on or do not say. Nothing was changed; the answer becomes a local edit."""

    id: str
    kind: QuestionKind = Field(description="unlisted: a printing from one source "
                                           "that is now in doubt, accept removes it; renumbered: accept if it is the same card (field id: "
                                           "current and proposed number); many_changes: a download with far more changes than usual, "
                                           "accept takes it over (field cards: how many it has, now and then)")
    card_id: int
    name: str
    languages: List[str]
    reason: str = Field(description="Text for people")
    seen: str = Field(description="Day on which it came up")
    set_code: Optional[str] = None
    set_name: Optional[str] = None
    rarity: Optional[str] = None
    artworks: Optional[int] = Field(None, description="Number of artworks this code has according to Yugipedia")
    image_ids: Optional[List[int]] = Field(None, description="Pictures to choose from, for 'artwork'")
    current_images: Optional[List[int]] = Field(None, description="Pictures that this code has now, for 'artwork'; they stay")
    rarities: Optional[List[str]] = None
    field: Optional[str] = None
    current: FieldValue = None
    proposed: FieldValue = None
    examples: List[ChangeExample] = Field([], description="The first cards that change, for 'many_changes'")
    copies: int = Field(0, description="Owned copies of an 'unlisted' printing; as long as there are any it cannot be removed")


class CatalogQuestions(BaseModel):
    total: int
    kinds: Dict[str, int]
    items: List[CatalogQuestion]


class RarityDoubt(BaseModel):
    code: str
    kind: Literal["no_rarity", "incomplete"] = Field(
        description="no_rarity: only text like 'New' or '2'; incomplete: the list it was compared with has more")
    card_id: int
    name: str
    rarities: List[str] = Field(description="Known ones")
    missing: List[str] = Field(description="Possible further ones")
    compared_with: Optional[str] = Field(description="The English code, or Yugipedia's list for this region")
    languages: List[str]


class Announced(BaseModel):
    name: str
    card_id: Optional[int]
    set_name: str
    set_code: Optional[str]
    rarity: Optional[str]
    released: Optional[str] = Field(description="null: date unknown")


LeftOutWhy = Literal["announced", "not_confirmed", "own_change", "no_rarity"]


class LeftOut(BaseModel):
    """Something the sources have and the catalog did not take over."""

    why: LeftOutWhy = Field(description="announced: not released yet. not_confirmed: a printing or its artwork that the "
                                        "sources do not agree on, see `reason`. own_change: a value that was changed by hand and stays. no_rarity: "
                                        "the source has something else where the rarity belongs, such as a number")
    card_id: Optional[int]
    name: str
    set_code: Optional[str] = None
    set_name: Optional[str] = None
    rarity: Optional[str] = None
    released: Optional[str] = Field(None, description="Of an announced printing")
    reason: Optional[str] = Field(None, description="Text for people")
    language: Optional[str] = Field(None, description="Of an own change")
    field: Optional[str] = Field(None, description="Of an own change")
    current: FieldValue = Field(None, description="The own value")
    proposed: FieldValue = Field(None, description="The value of the source")


class LeftOutList(BaseModel):
    items: List[LeftOut]
    total: int = Field(description="With this `why`")
    counts: Dict[LeftOutWhy, int]


class CatalogStatus(BaseModel):
    on: bool
    questions: int
    announced: int
    left_out: int = Field(description="Not taken over and not asked about, see `GET /updates/catalog/left-out`")
    last_update: Optional[CatalogUpdate] = Field(description="Last one that changed cards")
    languages: List[str]


class Answer(BaseModel):
    id: str
    decision: Literal["accept", "dismiss"]
    image_ids: List[int] = Field([], description="For 'artwork': the pictures printed under this code")


class AnswersIn(BaseModel):
    answers: List[Answer] = Field(min_length=1, max_length=5000)


class AnswersResult(BaseModel):
    answered: int = Field(description="Questions that are off the list now. 0: somebody else was faster")
    applied: int = Field(description="Printings and values added, over all languages")
    undo_id: Optional[str] = Field(description="For POST /updates/catalog/answers/{id}/undo")
    dismissed: int
    skipped: List[SkippedAnswer] = Field(description="Not applied, with the reason")
    open: int


class KeptCard(BaseModel):
    card_id: int
    variant_id: Optional[str] = None
    image_id: Optional[int] = None
    language: str
    reason: str


class CatalogUndo(BaseModel):
    id: str
    reverted: int = Field(description="Cards, over all languages")
    languages: List[str]
    kept: List[KeptCard] = Field(description="Left as they are: used by a collection or deck, edited, or changed since")


class RepairResult(BaseModel):
    """One automatic correction of existing entries."""

    id: str
    at: str
    corrected: int = Field(description="Corrected entries, for the line 'Catalog cleaned: 312 entries corrected'")
    copies: int = Field(description="Owned copies that got another set code or rarity")
    kinds: Dict[str, int] = Field(description="Entries per kind: owned, edit, spelling, junk, wrong, double, value, card, joined; also id, missing and confirmed, which are not counted as corrected")
    undone: bool
    kept: int = Field(default=0, description="Parts that an undo left, because they are in use or were changed since. The undo can be repeated.")


class PrintingChoice(BaseModel):
    set_code: str
    rarity: str
    language: Optional[str] = Field(None, description="Of the copies; only where set code and language do not match")


class RepairEntry(BaseModel):
    id: str
    card_id: int
    name: str
    copies: int = Field(description="Owned copies")
    reason: str
    language: Optional[str] = Field(description="Of the card database, for a value of a card")
    field: Optional[str] = Field(description="Name of the value; null: the question is about a printing")
    current: Union[PrintingChoice, FieldValue] = Field(description="For a printing {set_code, rarity, language}")
    proposed: FieldValue = Field(description="What both sources say about the value")
    options: List[PrintingChoice] = Field(description="Possible corrections of a printing")
    suggested: bool = Field(False, description="The evidence is for the first option; it is taken if an answer names no choice")
    wanted: Optional[PrintingChoice] = Field(None, description="Topic 'left': what the correction would have made of the printing")


class RepairQuestion(BaseModel):
    """One question for all entries with the same kind of fault. Nothing was changed."""

    topic: str
    title: str
    quiet: bool = Field(description="Can wait for good: nothing reminds of it, and Home does not count it")
    copies: int
    entries: List[RepairEntry]


class RepairStatus(BaseModel):
    last: Optional[RepairResult]
    groups: List[RepairQuestion]


class RepairChange(BaseModel):
    kind: str
    card_id: int
    name: Optional[str]
    before: Union[FieldValue, Dict[str, FieldValue]] = Field(description="[set code, rarity], or {name of the value: value}")
    after: Union[FieldValue, Dict[str, FieldValue]]
    copies: int = 0
    reason: Optional[str] = None
    collection: Optional[str] = None
    language: Optional[str] = None


class RepairDetail(RepairResult):
    total: int
    changes: List[RepairChange]


class RepairAnswer(BaseModel):
    topic: str
    decision: Literal["fix", "keep"]
    ids: List[str] = Field([], max_length=5000, description="Only these entries; empty: all of the topic")
    choice: Optional[int] = Field(None, ge=0, description="Which option, where an entry has several")


class RepairAnswersIn(BaseModel):
    answers: List[RepairAnswer] = Field(min_length=1, max_length=5000)


class RepairAnswered(BaseModel):
    answered: int
    corrected: int
    waiting: bool = Field(description="The answer is saved; its entries are corrected with the next check")
    soon: bool = Field(description="With waiting: the correction follows as soon as the running check has ended")
    undo_id: Optional[str] = Field(description="For POST /updates/catalog/answers/{id}/undo")
    skipped: List[SkippedAnswer] = Field(description="Still open, with the reason")


class RepairRun(BaseModel):
    corrected: int = Field(description="Corrected entries")
    questions: int = Field(description="Kinds of faults that only the owner can decide")
    repair: Optional[str] = Field(None, description="For GET /updates/catalog/repairs/{id} and its undo; null: nothing was wrong")


class RepairKept(BaseModel):
    what: str
    reason: str


class RepairUndo(BaseModel):
    id: str
    kept: List[RepairKept] = Field(description="Left as it is, because it was changed since")


class AnswerUndone(BaseModel):
    id: str
    kept: int = Field(description="Cards that stay as they are, because they were changed since")


class BanListCounts(BaseModel):
    added: int
    removed: int
    changed: int
    cards: int


class BanListChange(BanListCounts):
    """An official ban list that was downloaded."""

    id: str
    at: str
    family: str
    date: str
    is_seen: bool = Field(description="The date is the day it was first seen: its source does not say from when it counts")
    is_first: bool = Field(description="There was no list of this family before; the numbers count every card")
    undone: Optional[str] = Field(description="When it was taken back")


class WaitingBanList(BanListCounts):
    """A download that was refused. Its source is asked again by itself; the owner can also take it over as it is."""

    id: str
    family: str
    seen: str
    date: Optional[str]
    needs_date: bool = Field(description="Taking it over needs the day from which it counts")
    newest: Optional[str] = Field(description="The day of the list that is used now. An earlier one is refused")
    problem: str = Field(description="Text for people")
    cards_before: Optional[int] = Field(description="Of the newest list; null: there is none")


class BanListUpdates(BaseModel):
    changes: List[BanListChange] = Field(description="Newest first")
    waiting: List[WaitingBanList]


class BanListLine(BaseModel):
    card_id: int
    name: str
    before: Optional[str] = Field(description="Limit or points; null: not on the list")
    after: Optional[str]


class BanListLines(BaseModel):
    total: int
    items: List[BanListLine]


class TakeOverIn(BaseModel):
    date: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="From when it counts")


class BanListTaken(BaseModel):
    undo_id: str = Field(description="For POST /updates/ban-lists/{id}/undo")


class BanListUndone(BaseModel):
    id: str


async def _change(work: Any, *args: Any) -> Any:
    done = await _catalog(work, *args)
    updates.tell_pages()
    return done


async def _catalog(work: Any, *args: Any) -> Any:
    """A damaged file with the owner's decisions is 503 with the way out, never an empty list."""
    try:
        return await (work(*args) if asyncio.iscoroutinefunction(work) else io_bound(work, *args))
    except Unreadable as exc:
        raise HTTPException(status_code=503, detail=str(exc), headers=NOTHING_SAVED) from exc
    except LookupError as exc:
        raise not_found(str(exc.args[0]) if exc.args else "Not found") from exc
    except (AlreadyTakenBack, AlreadyUndone) as exc:
        raise ApiError(409, str(exc), "already_undone") from exc
    except (UpdateRefused, RepairRefused, CatalogGuardError, OverlayError, BanListRefused) as exc:
        raise conflict(_sentence(exc)) from exc


def _sentence(exc: Exception) -> str:
    text = str(exc)
    return text[:1].upper() + text[1:]


def _check_again() -> bool:
    """Also if the catalog is being checked right now. False: it is switched off."""
    with contextlib.suppress(LookupError, ValueError, UpdatesOff):  # else the next daily run does it
        return bool(updates.update_scheduler.run_now(["catalog"], again=True))
    return False


@router.get("/updates/catalog", response_model=CatalogStatus)
async def catalog_update_status() -> Any:
    catalog = updates.catalog_updates

    def read() -> Dict[str, Any]:
        return {"on": updates.update_scheduler.settings.get()["catalog"], "questions": len(catalog.questions()),
                "announced": len(catalog.store.announced()), "left_out": len(catalog.store.left_out()),
                "last_update": next(reversed(catalog.updates()), None),
                "languages": catalog.service.database_languages()}

    return await _catalog(read)


@router.get("/updates/catalog/left-out", response_model=LeftOutList, response_model_exclude_unset=True)
async def catalog_left_out(why: Optional[LeftOutWhy] = None, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=5000)) -> Any:
    """What the sources have and the catalog did not take over, with the reason."""
    found = await _catalog(updates.catalog_updates.store.left_out)
    chosen = [item for item in found if why in (None, item["why"])]
    return {"items": chosen[offset:offset + limit], "total": len(chosen), "counts": Counter(item["why"] for item in found)}


@router.get("/updates/catalog/questions", response_model=CatalogQuestions)
async def catalog_questions(kind: Optional[QuestionKind] = None,
                            offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=5000)) -> Any:
    await _catalog(updates.catalog_updates.answers.resume)
    found = await _catalog(updates.catalog_updates.questions)
    kinds: Dict[str, int] = {}
    for item in found:
        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
    chosen = [item for item in found if kind in (None, item["kind"])]
    shown = await _catalog(updates.catalog_updates.with_copies, chosen[offset:offset + limit])
    return {"total": len(chosen), "kinds": kinds, "items": shown}


@router.post("/updates/catalog/questions", response_model=AnswersResult, dependencies=ADMIN)
async def answer_catalog_questions(body: AnswersIn) -> Any:
    catalog = updates.catalog_updates
    done = await _change(catalog.answers.about_updates, body.answers)
    if done.pop("run_again"):
        _check_again()
    return {**done, "open": len(await _catalog(catalog.questions))}


@router.post("/updates/catalog/answers/{answer_id}/undo", response_model=AnswerUndone, dependencies=ADMIN)
async def undo_catalog_answer(answer_id: str) -> Any:
    """Takes an answer back, also one about the corrections: its questions are open again."""
    return await _change(updates.catalog_updates.answers.undo, answer_id)


@router.get("/updates/catalog/doubts", response_model=List[RarityDoubt])
async def rarity_doubts(code: Optional[str] = Query(None, min_length=1)) -> Any:
    """Set codes whose rarities are possibly not all known: ask, do not assume."""
    found = await _catalog(updates.catalog_updates.store.doubts)
    return [doubt for number, doubt in found.items() if code is None or number == code.strip().upper()]


@router.get("/updates/catalog/announced", response_model=List[Announced])
async def announced_printings() -> Any:
    """Printings that are not out yet or not fully known. They are not in the card database."""
    return await _catalog(updates.catalog_updates.store.announced)


@router.get("/updates/catalog/runs", response_model=List[CatalogUpdate])
async def catalog_update_runs() -> Any:
    """The last updates that changed cards, newest first."""
    return (await _catalog(updates.catalog_updates.updates))[::-1]


@router.get("/updates/catalog/runs/{update_id}", response_model=CatalogUpdateDetail)
async def catalog_update_run(update_id: str, offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000)) -> Any:
    run = await _catalog(updates.catalog_updates.update, update_id)
    return {**run, "total": len(run["changes"]), "changes": run["changes"][offset:offset + limit]}


@router.post("/updates/catalog/runs/{update_id}/undo", response_model=CatalogUndo, dependencies=ADMIN)
async def undo_catalog_update(update_id: str) -> Any:
    """Takes back what an update added, but nothing that is used or edited. The same changes do not return."""
    return await _change(updates.catalog_updates.undo, update_id)


@router.get("/updates/catalog/repair", response_model=RepairStatus)
async def catalog_repair_status() -> Any:
    """What the last correction of existing entries did, and what only the owner can decide, grouped by kind of fault."""
    await _catalog(updates.catalog_updates.answers.resume)
    return await _catalog(updates.catalog_updates.repair.status)


@router.post("/updates/catalog/repair", response_model=RepairRun, dependencies=ADMIN)
async def repair_catalog_now() -> Any:
    """Corrects wrong entries now, with the lists that are here. It also happens by itself after every update. Can take a minute."""
    return await _change(updates.catalog_updates.repair_now)


@router.post("/updates/catalog/repair/answers", response_model=RepairAnswered, dependencies=ADMIN)
async def answer_catalog_repair(body: RepairAnswersIn) -> Any:
    done = await _change(updates.catalog_updates.answers.about_repair, [a.model_dump() for a in body.answers])
    return {**done, "soon": done["waiting"] and _check_again()}


@router.get("/updates/catalog/repairs", response_model=List[RepairResult])
async def catalog_repairs() -> Any:
    """All corrections that can be looked at or undone, newest first."""
    return await _catalog(updates.catalog_updates.repair.repairs)


@router.get("/updates/catalog/repairs/{repair_id}", response_model=RepairDetail)
async def catalog_repair(repair_id: str, offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000)) -> Any:
    found = await _catalog(updates.catalog_updates.repair.detail, repair_id)
    return {**found, "total": len(found["changes"]), "changes": found["changes"][offset:offset + limit]}


@router.post("/updates/catalog/repairs/{repair_id}/undo", response_model=RepairUndo, dependencies=ADMIN)
async def undo_catalog_repair(repair_id: str) -> Any:
    """Puts every file back as it was before. What was changed since stays. The same corrections are not made again."""
    return await _change(updates.catalog_updates.repair.undo, repair_id)


# --------------------------------------------------------------------------- ban lists


@router.get("/updates/ban-lists", response_model=BanListUpdates)
async def ban_list_updates() -> Any:
    return await _catalog(lambda: {"changes": banlist_service.changes(), "waiting": banlist_service.waiting()})


@router.get("/updates/ban-lists/{list_id}", response_model=BanListLines)
async def ban_list_update(list_id: str, offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000)) -> Any:
    """What differs from the list before, for a change and for a list that waits."""
    lines = await _catalog(banlist_service.detail, list_id)
    await ygo_service.load_card_database()

    def named(line: Dict[str, Any]) -> Dict[str, Any]:
        card = ygo_service.get_card(line["card_id"])
        return {**line, "name": card.name if card else f"Card {line['card_id']}"}

    return {"total": len(lines), "items": [named(line) for line in lines[offset:offset + limit]]}


@router.post("/updates/ban-lists/{list_id}/take-over", response_model=BanListTaken, dependencies=ADMIN)
async def take_ban_list_over(list_id: str, body: TakeOverIn) -> Any:
    """Uses a list that was refused, after the owner has looked at it, or one that was taken back."""
    return {"undo_id": await _change(banlist_service.take_over, list_id, body.date)}


@router.post("/updates/ban-lists/{list_id}/undo", response_model=BanListUndone, dependencies=ADMIN)
async def undo_ban_list(list_id: str) -> Any:
    """Puts the file back as it was. The same list does not return by itself."""
    await _change(banlist_service.undo, list_id)
    return {"id": list_id}
