"""Automatic updates: ``/api/v1/updates``. Status needs ``read``; running a job and the switches need ``admin``."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import status
from pydantic import BaseModel, Field

from src.api.common import ADMIN, bad_request, conflict, make_router, not_found
from src.services import updates
from src.services.offload import io_bound
from src.services.update_scheduler import UpdatesOff

router = make_router("updates")


class UpdateJob(BaseModel):
    key: str
    title: str
    source: str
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
    contact: str = Field(description="Address sent with every request, so that a source can reach the app's makers")
    active: bool = Field(description="The scheduler runs in this process")
    other_process: bool = Field(description="Another app on the same data folder is updating; this one waits")
    problem: Optional[str] = Field(None, description="Text for people: why nothing can be updated, e.g. a folder without write access")
    running: Optional[str]
    jobs: List[UpdateJob]
    sources: List[UpdateSource]


class UpdateSettingsIn(BaseModel):
    enabled: Optional[bool] = Field(None, description="All automatic updates; 'run now' still works while off")
    contact: Optional[str] = Field(None, description="Empty: back to the public repository address")
    sources: Optional[Dict[str, bool]] = Field(None, description="Switch single sources on or off")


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
    bytes: int


class ExchangeRate(BaseModel):
    date: str
    usd_per_eur: float
    source: str = "European Central Bank"


class PriceCollectionStatus(BaseModel):
    collected: List[CollectedPrices]
    rate: Optional[ExchangeRate] = Field(description="Newest exchange rate")


@router.get("/updates", response_model=UpdateStatus)
async def update_status() -> Any:
    return await io_bound(updates.update_scheduler.status)


@router.patch("/updates", response_model=UpdateStatus, dependencies=ADMIN)
async def change_update_settings(body: UpdateSettingsIn) -> Any:
    try:
        await io_bound(updates.update_scheduler.settings.update, **body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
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
async def price_collection_status() -> Any:
    def read() -> Dict[str, Any]:
        archive = updates.price_archive
        rates = archive.rates()
        newest = max(rates, default=None)
        return {"collected": [archive.summary(source) for source in ("cardmarket", "tcgplayer")],
                "rate": {"date": newest, "usd_per_eur": rates[newest]} if newest else None}

    return await io_bound(read)
