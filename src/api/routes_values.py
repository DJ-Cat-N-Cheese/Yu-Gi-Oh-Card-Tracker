"""What cards and sealed products are worth: one value, its history, product links, totals per collection.

The older price routes (recorded price points) are in ``routes_prices``. Money of a single value is a decimal string;
chart points and the bulk file hold numbers (units and whole cents) because there are many of them.
"""

from __future__ import annotations

import gzip
import logging
import re
from datetime import date
from itertools import zip_longest
from typing import Any, Dict, List, Literal, Optional, Tuple
from urllib.parse import urlsplit

from fastapi import HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from src.api import common
from src.api.common import bad_request, conflict, make_router, not_found, safe_collection_filename
from src.api.errors import NOTHING_SAVED
from src.services import market_links, offload, price_rule, updates
from src.services.art_sources import code_key, same_print
from src.services.collection_values import open_versions, with_offers
from src.services.market_values import ITEM, CardRef, ChosenSince, PriceBook, Value, rarity_name
from src.services.price_import import cardmarket_link
from src.services.sources import Unreadable

router = make_router("prices")

logger = logging.getLogger(__name__)
State = Literal["normal", "medium", "low", "none", "offer_only", "converted"]
Mark = Literal["unconfirmed", "proven_by_price", "other_language", "link_by_hand", "link_by_agent", "price_by_hand",
               "price_by_agent", "converted", "from_contents", "far_from_reference"]
LinkMethod = Literal["exact", "price order", "recorded", "unconfirmed"]
MARK_HELP = "Why this is less than the European price of exactly this printing; empty: it is that price"
NOTES = {
    "proven_by_price": "Which version this is was concluded from the prices and the order of the versions in the set",
    "other_language": "Price of the printing with the same number in another language",
    "link_by_hand": "The product was stated by hand", "link_by_agent": "The product was stated by an assistant",
    "price_by_hand": "Recorded by hand", "price_by_agent": "Recorded by an assistant, not checked",
    "converted": "No European price; the American one, converted", "from_contents": "Calculated from the boxes it contains",
}
Confidence = Literal["high", "medium", "low", "none"]
ITEM_HELP = "card:<card id>/<variant id> or sealed:<product id>"


class ValueSource(BaseModel):
    source: str
    price_type: str
    date: Optional[str]
    amount: Optional[str] = Field(description="EUR")


class ItemPrice(BaseModel):
    amount: Optional[str] = Field(description="null: unknown, never 0")
    currency: str = "EUR"
    state: State
    as_of: str
    price_date: Optional[str]
    low: Optional[str]
    high: Optional[str]
    lowest_offer: Optional[str] = Field(description="An asking price, not a value")
    confidence: Confidence
    link_confirmed: bool = Field(description="False: no product, or it is not proven which version the prices belong to")
    link_method: Optional[LinkMethod] = Field(description="null: no European product is known")
    marks: List[Mark] = Field(description=MARK_HELP)
    rule: str
    set_by: Literal["market", "owner", "agent"]
    sources: List[ValueSource]
    notes: List[str]


class PricePoint(BaseModel):
    date: str
    value: Optional[float] = Field(description="null with a range: unconfirmed link")
    low: Optional[float]
    high: Optional[float]
    confidence: Optional[Confidence]
    raw: Optional[float] = Field(description="The source's own number")
    rate: Optional[float] = Field(description="US dollars per euro, if a rate was used")
    from_date: Optional[str] = Field(None, description="Averages only: first day of the average")


class PriceSeriesOut(BaseModel):
    id: str
    item_ref: str
    source: str
    currency: str
    kind: Literal["combined", "trend", "average", "archived", "converted"]
    label: str
    starts_on: str
    link_confirmed: bool
    marks: List[Mark] = Field(description="What is not certain about the product behind this line")
    points: List[PricePoint]


class PriceEvent(BaseModel):
    date: str
    type: Literal["purchase", "sale", "opening"]
    quantity: int
    amount: Optional[str]
    currency: str
    reference: str


class PriceHistory(BaseModel):
    series: List[PriceSeriesOut]
    events: List[PriceEvent] = Field(description="Filled by the ledger")
    revision: str
    rule_version: str


class LinkCandidate(BaseModel):
    cardmarket_product: int
    amount: Optional[str]
    currency: str = "EUR"
    url: str = Field(description="Its page at Cardmarket")
    settles: int = Field(0, description="About how many other cards of the set get fewer possible versions if a person keeps this one")


class StatedLink(BaseModel):
    cardmarket: Optional[int] = None
    tcgplayer: Optional[int] = None
    source: Optional[str] = None
    url: Optional[str] = None
    note: Optional[str] = None
    recorded_at: Optional[str] = None
    moved: bool = Field(False, description="Stated for another rarity or card and came here with a correction: counts for this printing "
                                           "alone, and not at all if its product is certain (method is not recorded)")


class ProductLink(BaseModel):
    item: str
    method: Optional[str] = Field(description="exact, price order, recorded or unconfirmed; null: no product known")
    confirmed: bool
    tcgplayer_product: Optional[int]
    candidates: List[LinkCandidate] = Field(description="Not certain: those that are possible, by product number unless one is likeliest")
    likeliest: bool = Field(description="Not certain, but there is evidence that the first candidate is the likeliest")
    disputed: bool = Field(False, description="Versions that people stated contradict each other, or the prices of the set")
    cardmarket_url: Optional[str] = Field(description="Page of exactly this item: typed in by hand, or of its one certain product. "
                                                      "null: not certain which, see candidates")
    cardmarket_search: Optional[str] = Field(description="Search at Cardmarket for the name of the card")
    recorded: Optional[StatedLink] = Field(description="What somebody stated: products, source, url, time")


class ProductLinkIn(BaseModel):
    item: str = Field(description=ITEM_HELP)
    cardmarket_product: Optional[int] = Field(None, gt=0)
    tcgplayer_product: Optional[int] = Field(None, gt=0)
    source: str = Field(min_length=1, max_length=100, description="Who says so: manual or agent:<name>")
    source_url: Optional[str] = Field(None, max_length=500, description="Page that shows it")
    note: Optional[str] = Field(None, max_length=500)
    chosen: bool = Field(False, description="Somebody chose it for this very printing. Without it, a product that came here with a "
                                            "correction still counts for this printing alone")


class ProductLinkBack(BaseModel):
    item: str = Field(description=ITEM_HELP)
    recorded_at: Optional[str] = Field(None, max_length=40, description="That of the link to take again; null if there was none")
    made: Optional[str] = Field(None, max_length=40, description="`recorded.recorded_at` of the answer to the change that is "
                                "taken back, empty if it forgot the choice. Given, nothing is undone if something else was chosen "
                                "since (409)")


class PriceTable(BaseModel):
    """Equal positions of the lists belong together. Money in whole cents; null is unknown."""

    value: List[Optional[int]]
    low: List[Optional[int]]
    high: List[Optional[int]]
    offer: List[Optional[int]]
    state: List[State]
    date: List[Optional[str]]
    confirmed: List[bool]
    link: List[Optional[LinkMethod]] = Field(description="null: no European product is known")
    marks: List[int] = Field(description="Bits: 1 is the first of mark_names, 2 the second, 4 the third ...")


class PrintingPrices(PriceTable):
    card_id: List[int]
    set_code: List[str]
    rarity: List[str]


class SealedPrices(PriceTable):
    id: List[str]
    name: List[str]
    category: List[str]


class CurrentPrices(BaseModel):
    version: str
    day: str
    price_date: Optional[str]
    currency: str
    rule_version: str
    rate: Optional[float] = Field(description="US dollars per euro")
    mark_names: List[Mark] = Field(description=MARK_HELP)
    printings: PrintingPrices
    sealed: SealedPrices


class PriceVersion(BaseModel):
    version: Optional[str] = Field(description="null: no prices were calculated yet")
    day: Optional[str] = None
    price_date: Optional[str] = None


class Part(BaseModel):
    copies: int
    value: str


class CollectionDay(BaseModel):
    """What was known on that day; never calculated again."""

    date: str
    copies: int
    printings: int
    value: str
    low: str = Field(description="If every card is worth the lower end of its range")
    high: str
    unpriced_copies: int = Field(description="Copies without a price and without an offer; not part of the value")
    unpriced_offers: str = Field(description="Part of the value: copies without a price count with their lowest offer, an asking price")
    uncertain_copies: int = Field(description="Also those with only an offer")
    uncertain_value: str
    kinds: Dict[str, Part] = Field(description="By mark, or exact. A copy with two marks is in both, one with only an offer in none")
    states: Dict[State, Part] = Field(description="By state; each copy once")
    price_date: Optional[str] = Field(description="Newest price used")
    oldest_price_date: Optional[str]
    usd_per_eur: Optional[float]
    rule_version: str


class OpenVersion(BaseModel):
    card_id: int
    name: str
    set_code: str
    rarity: str
    copies: int


class ValueHistory(BaseModel):
    collection: str
    currency: str = "EUR"
    points: List[CollectionDay]
    open_versions: List[OpenVersion] = Field(description="What is in the collection now and has no proven version at Cardmarket: "
                                                         "these count with the cheapest one, and `high` with the dearest")


async def io_bound(work: Any, *args: Any) -> Any:
    try:
        return await offload.io_bound(work, *args)
    except Unreadable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc), NOTHING_SAVED) from exc


def _euro(value: Optional[float]) -> Optional[str]:
    return None if value is None else f"{value:.2f}"


def _cents(value: int) -> str:
    return f"{value // 100}.{value % 100:02d}"


def _day(value: Optional[str], name: str) -> Optional[str]:
    if value is None:
        return None
    try:
        chosen = date.fromisoformat(value)
        if not 1999 <= chosen.year <= 2199:  # the first cards are from 1999
            raise ValueError
        return chosen.isoformat()
    except ValueError:
        raise bad_request(f"{name} must be a day like 2026-12-31, from 1999 on") from None


def _variant(cards: Any, variant_id: str) -> Optional[CardRef]:
    for card in cards:
        for printing in (card.card_sets or []) if card else []:
            if printing.variant_id == variant_id:
                return CardRef(card.id, printing.set_code, printing.set_rarity, printing.image_id, variant_id)
    return None


async def resolve(item: str) -> Any:
    """The item behind an address: a :class:`CardRef` or a sealed product id. 400 if misspelt, 404 if unknown."""
    match = ITEM.fullmatch(item)
    if not match:
        raise bad_request(f"item must look like {ITEM_HELP}")
    if match["sealed"]:
        if await io_bound(updates.price_book.products, match["sealed"]) is None:
            raise not_found("Unknown sealed product")
        return match["sealed"]
    card_id, variant_id = int(match["card"]), match["variant"]
    service = common.ygo_service
    await service.load_card_database("en")
    found = _variant([service.get_card(card_id)], variant_id)
    if found is None:  # a printing in another language, or one that only the collection knows
        found = await io_bound(_owned, card_id, variant_id)
    if found is None:
        for language in service.database_languages():
            if language != "en" and await io_bound(service.may_hold_printing, language, variant_id):
                await service.load_card_database(language)
                found = found or _variant([service.get_card(card_id, language)], variant_id)
    if found is None:
        raise not_found("Unknown printing")
    return CardRef(card_id, found.set_code, found.rarity, found.image_id, variant_id)


def _owned(card_id: int, variant_id: str) -> Optional[CardRef]:
    for name in common.persistence.list_collections():
        try:
            collection = common.persistence.load_collection(name)
        except Exception:  # noqa: S112 (an unreadable collection is reported where it is opened)
            continue
        for card in collection.cards:
            for variant in card.variants if card.card_id == card_id else ():
                if variant.variant_id == variant_id:
                    return CardRef(card_id, variant.set_code, variant.rarity, variant.image_id, variant_id)
    return None


def price_out(value: Value, day: str) -> ItemPrice:
    price, sources = value.price, []
    if value.source != "cardmarket":
        sources.append(ValueSource(source=value.source, price_type="recorded", date=value.price_date, amount=_euro(value.raw)))
    elif value.raw or price.lowest_offer:
        if value.raw:
            sources.append(ValueSource(source="cardmarket", price_type="trend", date=value.price_date, amount=_euro(value.raw)))
        if price.lowest_offer:
            sources.append(ValueSource(source="cardmarket", price_type="lowest offer", date=value.price_date,
                                       amount=_euro(price.lowest_offer)))
    if value.us_market and value.rate:
        sources.append(ValueSource(source="tcgplayer", price_type="market, converted", date=value.us_date,
                                   amount=_euro(value.us_market / value.rate)))
    return ItemPrice(
        amount=_euro(price.value), state=price.state, as_of=day, price_date=value.price_date, low=_euro(price.low),
        high=_euro(price.high), lowest_offer=_euro(price.lowest_offer), confidence=price.confidence,
        link_confirmed=value.confirmed, link_method=value.link if value.source == "cardmarket" else None, marks=value.marks,
        rule=price_rule.RULE,
        set_by="owner" if value.source == "manual" else "agent" if value.source.startswith("agent:") else "market",
        sources=sources, notes=[*(flag[:1].upper() + flag[1:] for flag in price.flags), *(NOTES[m] for m in value.marks if m in NOTES)])


@router.get("/prices/value", response_model=ItemPrice)
async def item_price(item: str = Query(description=ITEM_HELP), day: Optional[str] = Query(None, description="Default today")) -> Any:
    """The combined value of one item, today or on an earlier day."""
    book = updates.price_book
    chosen = _day(day, "day") or book.today().isoformat()
    return price_out((await io_bound(book.values, [await resolve(item)], chosen))[0], chosen)


async def chart(item: str, since: Optional[str], until: Optional[str], max_points: int) -> PriceHistory:
    book, found = updates.price_book, await resolve(item)
    series = await io_bound(book.chart, found, item, _day(since, "from"), _day(until, "to"), max_points)
    return PriceHistory(series=series, events=[], revision=await io_bound(book.revision), rule_version=price_rule.RULE)


def _in_catalog(ref: CardRef) -> Tuple[str, Optional[str], Optional[str]]:
    """Name of the card, the Cardmarket page typed in for this printing, and the one typed in for the same number in other
    languages: only if all of them name the same, and not that of another artwork."""
    service, name, own, others = common.ygo_service, "", None, set()
    for language in service.database_languages():
        card = service.get_card(ref.card_id, language)
        name = name or (card.name if card else "")
        for one in (card.card_sets or []) if card else []:
            page = cardmarket_link(one.cardmarket_url)
            if page and one.variant_id == ref.variant_id:
                own = own or page
            elif page and (code_key(one.set_code), rarity_name(one.set_rarity), one.image_id or ref.card_id) == (
                    code_key(ref.set_code), rarity_name(ref.rarity), ref.image_id or ref.card_id) and same_print(one.set_code, ref.set_code):
                others.add(page)
    return name, own, others.pop() if len(others) == 1 else None


def _link(book: PriceBook, item: str, found: Any) -> ProductLink:
    products, key = book.products(found), book.link_key(found)
    ids = list(products.link.products) if products else []
    prices = book.product_values(ids, sealed=not isinstance(found, CardRef))
    sure, search = bool(ids) and products.link.confirmed and not products.other_print, None
    product = book.page(ids[0]) if sure and len(ids) == 1 else None
    if isinstance(found, CardRef):
        name, own, other = _in_catalog(found)
        # What is only known from the printing with the same number yields to the page that somebody typed in for that one.
        page = own or (other or product if products is None or products.other_language else product or other)
        search = market_links.search_page(name or found.set_code)  # the name only: Cardmarket's product list has no set codes
    else:
        page = product
    # A copy that the catalog does not have says nothing about its set.
    settles = products.link.settles if ids and not products.other_language else ()
    return ProductLink(item=item, method=products.link.method if ids else None, confirmed=sure, cardmarket_url=page, cardmarket_search=search,
                       tcgplayer_product=products.tcgplayer if products else None, recorded=book.recorded().get(key),
                       candidates=[LinkCandidate(cardmarket_product=i, amount=_euro(prices[i].value),
                                                 url=book.page(i), settles=more) for i, more in zip_longest(ids, settles, fillvalue=0)],
                       likeliest=bool(ids) and products.link.guess, disputed=bool(ids) and products.link.disputed)


@router.get("/prices/links", response_model=ProductLink)
async def product_link(item: str = Query(description=ITEM_HELP)) -> Any:
    """Which products the prices of an item come from; for an unconfirmed link all that are possible."""
    return await io_bound(_link, updates.price_book, item, await resolve(item))


@router.put("/prices/links", response_model=ProductLink)
async def record_product_link(body: ProductLinkIn) -> Any:
    """State which product an item is. Counts more than every estimated link; in the history, and undone with DELETE."""
    if body.cardmarket_product is None and body.tcgplayer_product is None:
        raise bad_request("Give a Cardmarket or a TCGplayer product")
    if body.source_url and (urlsplit(body.source_url).scheme not in ("http", "https") or not urlsplit(body.source_url).hostname):
        raise bad_request("source_url must be a web address")
    book, found = updates.price_book, await resolve(body.item)
    if not isinstance(found, CardRef) and body.cardmarket_product is not None:
        raise bad_request("A sealed product is a Cardmarket product already; only its TCGplayer product can be stated")

    def save() -> ProductLink:
        if body.cardmarket_product is not None and not book.known_product(body.cardmarket_product):
            raise LookupError("Cardmarket has no such product in the price file")
        book.record_link(book.link_key(found), {
            "item": body.item, "cardmarket": body.cardmarket_product, "tcgplayer": body.tcgplayer_product,
            "source": body.source, "url": body.source_url, "note": body.note}, f"Stated the product of {body.item}", is_chosen=body.chosen)
        return _link(book, body.item, found)

    try:
        return await io_bound(save)
    except LookupError as exc:
        raise not_found(str(exc)) from exc


@router.post("/prices/links/undo", response_model=ProductLink)
async def restore_product_link(body: ProductLinkBack) -> Any:
    """Undo the last change of a stated link: the one from before counts again, exactly as it was."""
    if body.recorded_at is None and body.made is None:
        return await forget_product_link(body.item)
    book, found = updates.price_book, await resolve(body.item)
    said = "Took back the stated product of" if body.recorded_at is None else "Took the earlier product again of"
    try:
        await io_bound(book.restore_link, book.link_key(found), body.recorded_at, f"{said} {body.item}", body.made)
    except ChosenSince as exc:
        raise conflict(str(exc)) from exc
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    return await io_bound(_link, book, body.item, found)


@router.delete("/prices/links", response_model=ProductLink)
async def forget_product_link(item: str = Query(description=ITEM_HELP)) -> Any:
    """Go back to the estimated link."""
    book, found = updates.price_book, await resolve(item)
    if await io_bound(book.record_link, book.link_key(found), None, f"Took back the stated product of {item}") is None:
        raise not_found("Nothing was stated for this item")
    return await io_bound(_link, book, item, found)


@router.get("/prices/current", response_model=PriceVersion)
async def current_price_version() -> Any:
    return await io_bound(updates.price_book.current) or {"version": None}


@router.get("/prices/current/{version}", response_model=CurrentPrices, responses={404: {"description": "Not the newest version"}})
async def current_prices(version: str, request: Request) -> Any:
    """Today's value of every printing and sealed product. A version never changes; ask ``/prices/current`` for the newest."""
    body = await io_bound(updates.price_book.current_file, version)
    if body is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "These prices were replaced by newer ones",
                            headers={"Cache-Control": "no-store"})
    # Private: Cardmarket's data stays in this app.
    headers = {"Cache-Control": "private, max-age=31536000, immutable", "Vary": "Accept-Encoding"}
    if _accepts_gzip(request.headers.get("accept-encoding", "")):
        headers["Content-Encoding"] = "gzip"  # as it is stored
    else:
        body = await io_bound(gzip.decompress, body)
    return Response(body, media_type="application/json", headers=headers)


def _accepts_gzip(header: str) -> bool:
    weights = {}
    for part in header.lower().split(","):
        name, _, options = part.partition(";")
        weights[name.strip()] = not re.fullmatch(r"\s*q=0(\.0*)?\s*", options)
    return weights.get("gzip", weights.get("*", False))


@router.get("/collections/{filename}/value-history", response_model=ValueHistory)
async def value_history(filename: str) -> Any:
    """One total per day since the app began to record them."""
    name = safe_collection_filename(filename)
    if name not in await io_bound(common.persistence.list_collections):
        raise common.collection_gone(name)
    days: Dict[str, Any] = await io_bound(updates.collection_totals.history, name)
    await common.ygo_service.load_card_database("en")
    try:
        held = await io_bound(common.persistence.load_collection, name)
        unproven = await io_bound(open_versions, updates.price_book, held, common.ygo_service.get_card)
    except (OSError, ValueError) as exc:  # the days stay readable while the collection is not
        logger.warning("Open versions of %s cannot be told: %s", name, exc)
        unproven = []
    return {"collection": name, "open_versions": unproven, "points": [
        {**total, "date": day, **{name: _cents(total[name]) for name in ("value", "low", "high", "unpriced_offers", "uncertain_value")},
         **{group: {name: {**part, "value": _cents(part["value"])} for name, part in total[group].items()} for group in ("kinds", "states")}}
        for day, total in ((day, with_offers(stored)) for day, stored in sorted(days.items()))]}
