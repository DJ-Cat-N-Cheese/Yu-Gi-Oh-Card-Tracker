"""Price history API (#574): ``/api/v1/prices``.

Reads need the ``read`` scope; adding points needs ``write`` (agents use a
write key and an ``agent:<name>`` source). Kept in its own router module.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Dict, List, Literal, Optional, Union

from fastapi import HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

from src.api.common import make_router, not_found
from src.api.errors import ApiError
from src.api.models_prices import LatestPrice, PriceChart, StoredPriceSeries
from src.api.routes_values import ITEM_HELP, PriceHistory, chart
from src.api.routes_jobs import JobOut
from src.api.uploads import form_text, read_form
from src.services import price_import, price_pages, public_file, updates
from src.services.async_utils import io_bound
from src.services.jobs import jobs
from src.services.price_chart import price_chart, printing_ref
from src.services.pricing_service import pricing_service
from src.services.ygo_api import ygo_service

router = make_router("prices")
logger = logging.getLogger(__name__)


class PriceSubject(BaseModel):
    kind: Literal["variant", "card", "set", "product"]
    card_id: Optional[str] = Field(None, description="Card (passcode) id for variant and card subjects")
    variant_id: Optional[str] = None
    set_code: Optional[str] = Field(None, description="Set code for set subjects, e.g. LOB")
    product: Optional[str] = Field(None, description="Set product, e.g. booster-box (default: set); for a product subject the id of your sealed product")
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


@router.get("/prices/history", response_model=Union[PriceHistory, List[StoredPriceSeries]], response_model_exclude_unset=True)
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


@router.get("/prices/chart", response_model=PriceChart)
async def get_price_chart(
    card_id: int, set_code: str = Query(..., max_length=40), rarity: str = Query(..., max_length=80),
    image_id: Optional[int] = Query(None, description="Tells apart printings that differ only in the artwork"),
    start: Optional[date] = Query(None, alias="from"), end: Optional[date] = Query(None, alias="to"),
    max_points: int = Query(400, ge=2, le=400),
) -> Dict[str, Any]:
    """The prices of one printing over time, one value a day, and what was paid. Empty if nothing is known.

    The newest euro price is the one every list shows. While it is not known which version the source means, a
    line has only a range (`link_confirmed`); without market prices it shows the recorded ones.
    """
    cards = await ygo_service.load_card_database("en")
    card = next((one for one in cards if one.id == card_id), None)
    ref = printing_ref(card, card_id, set_code, rarity, image_id)
    return await io_bound(price_chart, updates.shown_prices, ref,
                          start and start.isoformat(), end and end.isoformat(), max_points)


@router.get("/prices/latest", response_model=List[LatestPrice], response_model_exclude_unset=True)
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


# --------------------------------------------------------------------------- price files and prices by hand

MAX_PRICE_FILES = 120 * 1024 * 1024  # all files of one import; Cardmarket's price guide and product list are 20 MB each


class LeftOutPrice(BaseModel):
    file: str
    row: Optional[int] = None
    name: str
    set_code: str
    rarity: str
    reason: str


class ReadPriceFile(BaseModel):
    name: str
    prices: int = Field(description="Prices and offers found for known printings")
    left_out: int
    problem: Optional[str] = Field(None, description="Why nothing of this file was used")


class PriceImport(BaseModel):
    id: str
    name: str
    at: str
    prices: int
    undone_at: Optional[str] = None


class PriceImportResult(BaseModel):
    id: Optional[str] = Field(None, description="For `POST /prices/imports/{id}/undo`. Null if nothing changed")
    saved: int
    unchanged: int = Field(description="Already there, or kept because of `overwrite: false`")
    left_out: int
    left_out_rows: List[LeftOutPrice] = Field(description="The first 200, with the reason")
    files: List[ReadPriceFile]


class PriceImportUndone(PriceImport):
    kept: int = Field(description="Prices that were changed again since, so they stay")


CURRENCY_HELP = ("Say EUR if the prices are in euros and the file does not say so; without it the answer is 422 with code "
                 "`currency_unknown`. Prices that name another currency are left out all the same")


class PriceDay(BaseModel):
    model_config = {"extra": "forbid"}

    day: Optional[str] = Field(None, description="YYYY-MM-DD. Without it: the day in the file, else today. A day in the file that can be read in two ways answers 422 with code `day_unknown`")
    overwrite: bool = Field(True, description="Replace prices that are already there for this day")


class PriceAddress(PriceDay):
    address: str = Field(..., min_length=8, max_length=2000, description="A price file or a Cardmarket product page. Public addresses only")
    daily: bool = Field(True, description="The prices")
    offers: bool = Field(True, description="The offers of a product page")
    currency: Optional[Literal["EUR"]] = Field(None, description=CURRENCY_HELP)


async def _keep_links(links: List[Any]) -> None:
    """Of the printings whose Cardmarket pages were imported, so that these pages can be loaded again."""
    try:
        if links:
            await ygo_service.set_variant_cardmarket_urls(links)
    except Exception:  # the prices are saved, and that is what was asked for
        logger.exception("The links of Cardmarket pages could not be kept")


async def _import_prices(work: Any, *args: Any, **options: Any) -> PriceImportResult:
    try:
        result = await io_bound(work, *args, **options)
        await _keep_links(result.pop("links"))
        return PriceImportResult(**result)
    except price_import.Busy as error:
        raise ApiError(409, str(error), "import_running") from None
    except price_import.Unclear as error:
        raise ApiError(422, str(error), f"{error.about}_unknown", field=error.about) from None
    except price_import.Refused as error:
        raise ApiError(422, str(error), "nothing_imported") from None


@router.get("/prices/imports", response_model=List[PriceImport])
async def list_price_imports() -> Any:
    """The last imports, the newest first. Each can be taken back."""
    return await io_bound(price_import.list_imports)


@router.post("/prices/imports", response_model=PriceImportResult, openapi_extra={"requestBody": {"required": True, "content": {
    "multipart/form-data": {"schema": {"type": "object", "required": ["file"], "properties": {
        "file": {"type": "array", "items": {"type": "string", "format": "binary"}},
        "day": {"type": "string", "description": "YYYY-MM-DD"},
        "overwrite": {"type": "string", "enum": ["true", "false"], "default": "true"},
        "daily": {"type": "string", "enum": ["true", "false"], "default": "true"},
        "offers": {"type": "string", "enum": ["true", "false"], "default": "true"},
        "currency": {"type": "string", "enum": ["EUR"], "description": CURRENCY_HELP}}}}}}})
async def import_price_files(request: Request) -> PriceImportResult:
    """Cardmarket price guides (JSON or CSV), with the product list if there is one, and saved product pages (HTML), several
    at once. All prices are saved together, or none."""
    form = await read_form(request, MAX_PRICE_FILES, "These files are larger than 120 MB together")
    files = [price_import.PriceFile(one.filename or "file", await one.read()) for one in form.getlist("file") if isinstance(one, UploadFile)]
    if len(files) > 200:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="At most 200 files at once")

    def ticked(name: str) -> bool:
        value = (form_text(form, name) or "true").lower()
        if value not in ("true", "false"):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"{name} is true or false")
        return value == "true"

    options = {name: ticked(name) for name in ("overwrite", "daily", "offers")}
    currency = form_text(form, "currency") or None
    if currency not in (None, "EUR"):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Only prices in euros can be imported")
    await ygo_service.load_card_database("en")
    return await _import_prices(price_import.import_files, files, ygo_service, day=form_text(form, "day"), currency=currency, **options)


@router.post("/prices/imports/address", response_model=PriceImportResult)
async def import_prices_from_address(body: PriceAddress) -> PriceImportResult:
    """The same from a public web address. A site that refuses programs answers 422 with code `site_refused`."""
    try:
        found = await public_file.fetch(body.address)
    except public_file.NotFetched as error:
        raise ApiError(422, str(error), "site_refused" if error.refused else "not_fetched", field="address") from None
    start = found.content.lstrip(b"\xef\xbb\xbf \t\r\n")[:1]
    file = price_import.PriceFile("page" + {b"{": ".json", b"[": ".json", b"<": ".html"}.get(start, ".csv"), found.content)
    await ygo_service.load_card_database("en")
    return await _import_prices(price_import.import_files, [file], ygo_service, day=body.day, overwrite=body.overwrite,
                                daily=body.daily, offers=body.offers, currency=body.currency, origin=public_file.site_of(found.url), address=found.url)


class LinkedPage(BaseModel):
    name: str
    set_code: str
    rarity: str
    reason: str


class PagesOfRun(BaseModel):
    count: int
    pages: List[LinkedPage] = Field(description="The first 200")


class LinkedPages(BaseModel):
    pages: int = Field(description="Printings with a link to their page at Cardmarket")
    failed: PagesOfRun = Field(description="Of the last run: pages that could not be used, and why")
    loaded: PagesOfRun
    fresh: PagesOfRun = Field(description="Not asked for, because the last price is at most 5 days old")


@router.get("/prices/imports/pages", response_model=LinkedPages)
async def linked_price_pages() -> LinkedPages:
    cards = await ygo_service.load_card_database("en")
    run = await io_bound(price_pages.report)
    return LinkedPages(pages=len(await io_bound(price_pages.linked, cards)), **{result: run[result] for result in price_pages.RESULTS})


@router.post("/prices/imports/pages", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def load_price_pages() -> JobOut:
    """Load the Cardmarket page of every printing with a link whose price is older than 5 days, one after the other. The
    answer is the job, see `/jobs`; it ends if the site refuses programs."""
    if not (await linked_price_pages()).pages:
        raise ApiError(409, "No printing has a link to Cardmarket yet.", "nothing_to_do")
    return JobOut(**(await io_bound(jobs.run_now, price_pages.KIND)).public())


@router.post("/prices/imports/ygoprodeck", response_model=PriceImportResult)
async def import_card_prices(body: PriceDay = PriceDay()) -> PriceImportResult:
    """Record the prices that came with the card database, for a day. Nothing is fetched."""
    cards = await ygo_service.load_card_database("en")
    return await _import_prices(price_import.import_card_prices, cards, ygo_service, day=body.day, overwrite=body.overwrite)


@router.post("/prices/imports/{import_id}/undo", response_model=PriceImportUndone)
async def undo_price_import(import_id: str) -> Any:
    """Put back the prices from before. Prices that were changed again since stay."""
    undone = await io_bound(price_import.take_back, import_id)
    if undone is None:
        raise not_found("This import is not known any more")
    return undone
