"""Answers of the price history routes (``/api/v1/prices``)."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class PriceSubjectOut(BaseModel):
    kind: str = Field(..., description="variant, card, set or product")
    card_id: Optional[str] = None
    variant_id: Optional[str] = None
    set_code: Optional[str] = None
    product: Optional[str] = None
    name: Optional[str] = None


class PricePoint(BaseModel):
    model_config = ConfigDict(extra="allow")  # older files may hold more

    t: str = Field(..., description="Day, or day and time, when the price was seen")
    p: float = Field(..., description="Price for one piece")
    url: Optional[str] = None
    x: Optional[Dict[str, Any]] = Field(None, description="What the source adds, e.g. the seller of an offer")
    flag: Optional[str] = Field(None, description="`outlier`: far from its neighbours")


class PriceSeriesMeta(BaseModel):
    key: str
    subject: PriceSubjectOut
    source: str
    currency: str
    price_type: str = Field(..., description="low, trend, avg, market, sold, offer, purchase ...")
    condition: Optional[str] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None


class StoredPriceSeries(PriceSeriesMeta):
    points: List[PricePoint] = Field(..., description="Oldest first")


class LatestPrice(PriceSeriesMeta):
    point: PricePoint


class ChartPoint(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    value: Optional[float] = Field(..., description="Price for one piece")
    low: Optional[float] = Field(..., description="Between `low` and `high` where the value is uncertain")
    high: Optional[float]
    confidence: Optional[Literal["high", "medium", "low", "none"]] = Field(..., description="null: the source's own price")
    raw: Optional[float] = Field(None, description="What the source itself said, where `value` is a corrected one")
    rate: Optional[float] = Field(None, description="Exchange rate of the day, for a converted price")
    from_date: Optional[str] = Field(None, description="First day an average covers; `date` is the last")


class ChartSeries(BaseModel):
    id: str
    item_ref: str
    source: str
    currency: str
    kind: Literal["combined", "trend", "average", "archived", "converted"]
    starts_on: Optional[str] = Field(..., description="First day with a price, also if it is before the asked time")
    link_confirmed: bool = Field(..., description="False: it is not sure which version the source means")
    points: List[ChartPoint] = Field(..., description="Oldest first")


class ChartEvent(BaseModel):
    date: str
    type: Literal["purchase", "sale", "opening"]
    quantity: int
    amount: Optional[float] = Field(..., description="For one piece")
    currency: str
    reference: Optional[str] = None


class PriceChart(BaseModel):
    series: List[ChartSeries]
    events: List[ChartEvent]
    revision: str
    rule_version: str
