"""Exchange rates: ``/api/v1/exchange-rates``. The European Central Bank's by themselves, others by hand; see ``services/exchange_rates.py``."""

from __future__ import annotations

from datetime import date as date_type
from typing import Any, List, Literal, Optional

from fastapi import Path, Query
from pydantic import BaseModel, ConfigDict, Field

from src.api.errors import ApiError
from src.api.ledger_common import call, ledger_router
from src.services import order_rates, updates
from src.services.exchange_rates import ExchangeRates, Rate, RateChanged, check_currency, check_day, exchange_rates, lines_by_hand
from src.services.ledger import service as ledger
from src.services.sources import Unreadable, now

router = ledger_router("money")
Currency = Path(pattern="^[A-Z]{3}$", description="Not EUR")


class RateOut(BaseModel):
    currency: str
    day: str = Field(description="Of the rate. Before the day asked for on weekends and holidays, or if nothing newer could be fetched")
    per_eur: str = Field(description="Units of the currency for 1 euro, as published")
    eur: str = Field(description="Euro for one unit, as `fx_rate` takes it")
    source: Literal["ecb", "hand"] = Field(description="European Central Bank, or entered by hand")

    @classmethod
    def of(cls, rate: Rate) -> "RateOut":
        return cls(currency=rate.currency, day=rate.day, per_eur=rate.per_eur, eur=rate.eur, source=rate.source)


class RateOfDay(BaseModel):
    currency: str
    date: str
    rate: Optional[RateOut] = Field(description="null: not known")
    ecb: Optional[str] = Field(description="The rate of the ECB, per euro, also if one by hand counts")
    by_hand: Optional[str] = Field(description="The rate entered for exactly this day, per euro")


class HandRate(BaseModel):
    currency: str
    day: str
    per_eur: str
    ecb: Optional[str] = Field(description="What counts if this one is removed")


class RatesOut(BaseModel):
    today: List[RateOut] = Field(description="Every currency with a rate today")
    used: List[str] = Field(description="Currencies of the purchases and sales, the most frequent first")
    first_day: Optional[str]
    newest_day: Optional[str] = Field(description="Newest day of the ECB")
    complete: bool = Field(description="Every day since 1999 is here; before the first complete download only the last 90 days")
    checked_at: Optional[str]
    problem: Optional[str] = Field(description="Why the last download failed; the rates that are here stay in use")
    on: bool = Field(description="Rates are fetched daily")
    by_hand: List[HandRate] = Field(description="Newest first")
    hand_problem: Optional[str] = Field(description="The file with the rates by hand cannot be read; no rate is filled in meanwhile")
    without_rate: int = Field(description="Purchases and sales whose exchange rate is not known")


class RateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    per_eur: str = Field(max_length=30, description="Units of the currency for 1 euro, such as 1.08")


class RateStep(BaseModel):
    """What a change did, and what takes it back."""

    model_config = ConfigDict(extra="forbid")

    was: Optional[str] = Field(description="The rate by hand before; null: there was none")
    now: Optional[str]


class RateSaved(RateStep):
    entries: int = Field(description="Purchases and sales of this day with another listed rate, or none. They keep it until `POST .../entries`")
    own: int = Field(description="Those with a rate typed for them alone; it stays in any case")


class RateApplied(BaseModel):
    entries: int
    operation_id: Optional[str] = Field(description="For `POST /ledger/undo`; null: nothing had to change")


def _rates() -> ExchangeRates:
    return exchange_rates


def _unreadable(exc: Unreadable) -> ApiError:
    return ApiError(503, str(exc), "rates_unreadable")


def _of_day(currency: str, day: str) -> RateOfDay:
    rates = _rates()
    rate = rates.find(check_currency(currency), day)
    try:
        typed = (rates.by_hand().get(currency) or {}).get(day)
    except Unreadable:
        typed = None
    return RateOfDay(currency=currency, date=day, rate=RateOut.of(rate) if rate else None, ecb=published.per_eur if (published := rates.of_ecb(currency, day)) else None, by_hand=typed)


def _overview() -> RatesOut:
    rates, table = _rates(), _rates().table()
    status = updates.source_client.store.status().get("ecb") or {}
    settings = updates.update_scheduler.settings.get()
    problem, by_hand = None, []
    try:
        by_hand = lines_by_hand(rates)
    except Unreadable as exc:
        problem = str(exc)
    day = now().date().isoformat()
    counts: dict = {}
    for tx in ledger.ledger_service.list():
        counts[tx.currency] = counts.get(tx.currency, 0) + 1
    counts.pop("EUR", None)
    return RatesOut(
        today=[RateOut.of(rate) for name in rates.currencies() if (rate := rates.find(name, day))], used=sorted(counts, key=lambda name: (-counts[name], name)),
        first_day=table.days[0] if table.days else None, newest_day=table.days[-1] if table.days else None, complete=table.complete,
        checked_at=status.get("last_success"), problem=status.get("last_error"), on=settings["enabled"] and settings["sources"]["ecb"],
        by_hand=[HandRate(**one) for one in by_hand], hand_problem=problem, without_rate=order_rates.without_rate(ledger.ledger_service))


def _set(currency: str, day: str, per_eur: Optional[str], **options: Any) -> RateSaved:
    try:
        done = _rates().set_by_hand(currency, check_day(day), per_eur, **options)
    except Unreadable as exc:
        raise _unreadable(exc) from exc
    except RateChanged as exc:
        raise ApiError(409, str(exc), "conflict") from exc
    found = order_rates.affected(ledger.ledger_service, currency, day)
    return RateSaved(was=done.was, now=done.now, entries=len(found.change), own=found.own)


@router.get("/exchange-rates", response_model=RatesOut)
async def get_rates() -> Any:
    """Today's rates, those entered by hand, and how the daily download went."""
    return await call(_overview)


@router.get("/exchange-rates/{currency}", response_model=RateOfDay)
async def get_rate(currency: str = Currency, date: Optional[date_type] = Query(None, description="Default: today")) -> Any:
    """The rate of a day: that by hand, else that of the ECB, else the last one before."""
    return await call(_of_day, currency, (date or now().date()).isoformat())


@router.put("/exchange-rates/{currency}/{day}", response_model=RateSaved)
async def set_rate(day: date_type, body: RateInput, currency: str = Currency) -> Any:
    """Enter or change the rate of a day by hand. It counts before that of the ECB. Saved purchases and sales do not change."""
    return await call(_set, currency, day.isoformat(), body.per_eur)


@router.delete("/exchange-rates/{currency}/{day}", response_model=RateSaved)
async def remove_rate(day: date_type, currency: str = Currency) -> Any:
    """Take a rate by hand away; that of the ECB counts again."""
    return await call(_set, currency, day.isoformat(), None)


@router.post("/exchange-rates/{currency}/{day}/undo", response_model=RateSaved)
async def undo_rate(day: date_type, body: RateStep, currency: str = Currency) -> Any:
    """Take a change back, with the answer to it. 409 if the rate was changed since."""
    return await call(_set, currency, day.isoformat(), body.was, expected=body.now, action="undo")


@router.post("/exchange-rates/{currency}/{day}/entries", response_model=RateApplied)
async def apply_rate(day: date_type, currency: str = Currency) -> Any:
    """Give the purchases and sales of this day the rate that counts now, except those with a rate typed for them."""
    done = await call(order_rates.apply, ledger.ledger_service, check_currency(currency), day.isoformat())
    return RateApplied(entries=done.result["entries"], operation_id=done.operation_id)
