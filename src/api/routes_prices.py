"""Price history API (#574): ``/api/v1/prices``.

Reads need the ``read`` scope; adding points needs ``write`` (agents use a
write key and an ``agent:<name>`` source). Kept in its own router module.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Union

from fastapi import HTTPException, Query, status
from pydantic import BaseModel, Field

from src.api.common import make_router
from src.api.routes_values import ITEM_HELP, PriceHistory, chart
from src.services.async_utils import io_bound
from src.services.pricing_service import pricing_service

router = make_router("prices")


class PriceSubject(BaseModel):
    kind: Literal["variant", "card", "set", "product"]
    card_id: Optional[str] = Field(None, description="Card (passcode) id for variant and card subjects")
    variant_id: Optional[str] = None
    set_code: Optional[str] = Field(None, description="Set code for set subjects, e.g. LOB")
    product: Optional[str] = Field(None, description="Set product, e.g. booster-box (default: set)")
    name: Optional[str] = Field(None, description="Sealed product name for product subjects")


class PricePointIn(BaseModel):
    subject: PriceSubject
    source: str = Field(..., description="Known source (e.g. manual, cardmarket-priceguide) or agent:<name>")
    currency: str = Field(..., description="ISO currency code, e.g. EUR")
    price: float
    observed_at: str = Field(..., description="YYYY-MM-DD or ISO datetime; not in the future")
    price_type: str = Field("trend", description="low, trend, avg, market, sold, offer, purchase, ...")
    condition: Optional[str] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None
    source_url: Optional[str] = None
    extra: Optional[Dict[str, Any]] = None


class PriceBatchIn(BaseModel):
    points: List[PricePointIn] = Field(..., min_length=1, max_length=5000)


class PriceWriteResult(BaseModel):
    accepted: int
    unchanged: int
    rejected: List[Dict[str, Any]]
    outliers: List[int] = Field(description="Indexes of accepted points flagged as outliers (5x off the last value)")


def _query_args(card_id, variant_id, set_code, product, kind, source, currency, price_type, since, until) -> Dict[str, Any]:
    return {"card_id": card_id, "variant_id": variant_id, "set_code": set_code, "product": product, "kind": kind,
            "source": source, "currency": currency, "price_type": price_type, "since": since, "until": until}


async def _write(points: List[PricePointIn]) -> PriceWriteResult:
    raw = [p.model_dump(exclude_none=True) for p in points]
    for item in raw:
        item["subject"] = {k: v for k, v in item["subject"].items() if v is not None}
    result = await io_bound(pricing_service.history.add_points, raw, summary=f"API price write ({len(raw)} point(s))")
    return PriceWriteResult(**result)


@router.post("/prices/points", response_model=PriceWriteResult, status_code=status.HTTP_201_CREATED)
async def add_price_point(point: PricePointIn) -> PriceWriteResult:
    """Add one price point. Invalid points are rejected with 422."""
    result = await _write([point])
    if result.rejected:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=result.rejected[0]["error"])
    return result


@router.post("/prices/points/batch", response_model=PriceWriteResult)
async def add_price_points(batch: PriceBatchIn) -> PriceWriteResult:
    """Add many points; each invalid point is listed in ``rejected`` and the rest are stored."""
    return await _write(batch.points)


@router.get("/prices/history", response_model=Union[PriceHistory, List[Dict[str, Any]]])
async def price_history(
    card_id: Optional[str] = None, variant_id: Optional[str] = None, set_code: Optional[str] = None,
    product: Optional[str] = None, kind: Optional[str] = None, source: Optional[str] = None,
    currency: Optional[str] = None, price_type: Optional[str] = None, since: Optional[str] = None,
    until: Optional[str] = None, limit: int = Query(1000, ge=1, le=10000),
    item: Optional[str] = Query(None, description=f"{ITEM_HELP}: the whole chart of one item, as PriceHistory"),
    from_: Optional[str] = Query(None, alias="from", description="With item: first day"),
    to: Optional[str] = Query(None, description="With item: last day"),
    max_points: int = Query(400, ge=2, le=400, description="With item: most points per series; peaks are kept"),
) -> Any:
    """With ``item``: the chart of one item (combined value, averages, US price, recorded prices).
    Without it: the recorded price points matching the other filters, oldest first."""
    if item is not None:
        return await chart(item, from_, to, max_points)
    if not any((card_id, variant_id, set_code, product)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Give card_id, variant_id, set_code or product")
    args = _query_args(card_id, variant_id, set_code, product, kind, source, currency, price_type, since, until)
    return await io_bound(pricing_service.history.query, limit=limit, **args)


@router.get("/prices/latest")
async def latest_prices(
    card_id: Optional[str] = None, variant_id: Optional[str] = None, set_code: Optional[str] = None,
    product: Optional[str] = None, kind: Optional[str] = None, source: Optional[str] = None,
    currency: Optional[str] = None, price_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """The newest point of every matching series."""
    if not any((card_id, variant_id, set_code, product)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Give card_id, variant_id, set_code or product")
    args = _query_args(card_id, variant_id, set_code, product, kind, source, currency, price_type, None, None)
    return await io_bound(pricing_service.history.latest, **args)
