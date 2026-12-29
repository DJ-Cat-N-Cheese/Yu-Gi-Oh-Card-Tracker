"""Import drafts API: ``/api/v1/imports``. Look at everything an import would do, and correct it.

A draft is stored, nothing else is, until ``commit`` saves all of it as one operation.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, TypeVar

from fastapi import Query, Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from src.api import common
from src.api.ledger_common import IdempotencyKey, _error, call, ledger_router, nothing_saved
from src.api.routes_undo import guarded
from src.services.import_drafts import service as drafts
from src.services.import_drafts.model import Csv, Draft, Kind, Options, Printing, RowKind
from src.services.import_drafts.plan import RowPlan, Spot, Status, proposed_product
from src.services.import_drafts.service import DraftChange, DraftView, OptionsInput, RowChange, RowFilter, RowNew
from src.services.import_drafts.stacks import RateBasis
from src.services.ledger.model import ItemRef
from src.services.import_drafts.shop_order import ShopOrder
from src.services.market_values import CardRef
from src.services.order_times import Moments
from src.services.ledger.money import format_amount
from src.core.process_lock import LockTimeout
from src.services.sealed.products import ProductInput, SealedProduct
from src.services.updates import shown_prices

T = TypeVar("T")
MAX_BODY = (drafts.MAX_BYTES + 2) // 3 * 4 + 64 * 1024  # the largest file in base64, plus the other fields
MAX_DRAIN = 256 * 1024 * 1024


def _too_large() -> Exception:
    return _error(413, "too_large", str(drafts.SourceTooLarge()), limit_bytes=drafts.MAX_BYTES)


class ImportRoute(APIRoute):
    """Keeps nothing of a request that is above the size limit, and says so.

    The rest is read and thrown away (up to ``MAX_DRAIN``): most clients only look at the answer
    once they have sent everything, and would report a broken connection instead.
    """

    def get_route_handler(self) -> Callable[[Request], Any]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            length, size = request.headers.get("content-length", ""), 0

            async def next_part() -> Any:
                nonlocal size
                message = await request.receive()
                size += len(message.get("body", b""))
                return message

            async def refuse(more: bool) -> None:
                while more and size < MAX_DRAIN:
                    more = (await next_part()).get("more_body", False)
                raise _too_large()

            if length.isdigit() and int(length) > MAX_BODY:
                await refuse(int(length) < MAX_DRAIN)

            async def receive() -> Any:
                message = await next_part()
                if size > MAX_BODY:
                    await refuse(message.get("more_body", False))
                return message

            return await handler(Request(request.scope, receive))

        return handle


router = ledger_router("imports")
router.route_class = ImportRoute


# --------------------------------------------------------------------------- answers


class SourceOut(BaseModel):
    kind: str = Field(description="cardmarket_order, shop_order, card_list, csv, collection_backup or scan_export")
    filename: str
    size: int


class AmountOut(BaseModel):
    """A tip, a refund or another amount of the whole order that the document does not name."""

    kind: Literal["tip", "refund", "other"]
    amount: str
    date: Optional[str]
    note: str


class OrderOut(BaseModel):
    platform: str
    reference: Optional[str]
    seller: str
    date: Optional[str]
    currency: str
    fx_rate: Optional[str]  # typed, else that of the order's day; null: not known
    fx_source: Optional[Literal["ecb", "hand", "typed"]]
    fx_day: Optional[str]  # day of a rate from the list
    rates: Dict[str, str]  # EUR for one unit of the other currencies among the prices
    missing_rates: Dict[str, str]  # typed for the prices of a currency whose day has no known rate; the others keep that of their day
    shipping: str
    fees: str
    amounts: List[AmountOut]
    stated_articles: Optional[str]  # as printed on the document
    stated_total: Optional[str]
    adds_up: Optional[bool]  # null: the document states no totals
    difference: Optional[str]  # stated minus calculated
    unclear: List[str]  # shipping or fees that are printed but not readable for certain, or the currency of prices without a sign; enter them
    duplicate_of: Optional[str]  # this purchase is recorded already: the same number, or without one the same day, seller, copies and prices
    moments: Moments  # when it was ordered, paid, sent and arrived, as the source says it
    duplicate_day: Optional[str]  # it was saved without its number and is only very likely the same: its day. Options `again`: it is another order
    known_again: Optional[str]  # it was here before and was deleted, but its cards are still there: in words. Then `mode` starts as prices_only, and add needs `again`
    new_dates: Dict[str, str]  # of these, and its number (`reference`), what the recorded order does not know yet: ``POST /imports/{id}/dates`` adds them


class RateUseOut(BaseModel):
    """Prices in another currency that are converted for the same reason."""

    model_config = ConfigDict(from_attributes=True)

    currency: str
    basis: RateBasis
    prices: int
    eur: Optional[str]  # euro for one unit; null: not the same for all
    day: Optional[str]  # of the rate; null: typed, or not the same for all


class RowRateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    eur: str  # euro for one unit
    basis: RateBasis
    day: Optional[str]  # of the rate: that of the purchase, or the last one before; null: typed


class SavesOut(BaseModel):
    """What saving would do, exactly. ``copies`` is the number for the button."""

    model_config = ConfigDict(from_attributes=True)

    copies: int  # cards + sealed products that are added; without accessories and copies on their way
    cards: int
    sealed: int
    removed: int  # cards that will be gone; GET .../removals names each stack
    removed_stacks: int
    expected: int  # recorded as ordered; neither owned nor part of the collection's value
    prices: int  # stacks whose price, date or other values change
    new_prices: int = 0  # prices_only: copies that get a purchase price they did not have
    kept_storages: int = 0  # replace: storages the source does not name; they stay, without cards
    rates: List[RateUseOut] = []  # how prices in other currencies become euro
    lost_prices: Dict[str, int]  # by currency: prices that stay empty as long as its exchange rate is not known
    accessories: int  # part of the purchase, never of the collection
    new_products: int
    new_storages: int
    purchase: bool
    open_rows: int  # rows without a decision; an order cannot be saved before they are matched or left out
    left_out: int  # rows you left out; show them before saving: GET .../rows?left_out=true


class MoneyOut(BaseModel):
    currency: str
    articles: str
    extras: str  # shipping and fees
    others: str  # tips and other amounts, see ``amounts`` of the order
    total: str
    ordered_total: Optional[str]  # what the document's own rows and costs come to, before anything was changed; null: a price is missing
    paid: str  # total less refunded
    left_out: str  # rows you left out, with their share of the extras
    not_received: str  # articles that did not arrive and whose refund is not entered yet: what to expect, only a suggestion
    refunded: str  # what you entered, for rows and for the whole order
    rows_without_price: int
    rows_in_other_currencies: int  # not in these sums


class EarlierOut(BaseModel):
    """The same file was read before."""

    id: str
    saved: bool  # its rows, or a part of them, are in the collection already
    at: str


class PresentOut(BaseModel):
    """Cards of an order that the collection has already: perhaps the same ones, and then only their price is missing."""

    model_config = ConfigDict(from_attributes=True)

    copies: int  # cards of the order that came
    found: int
    unpriced: int  # of ``found``, without a price
    rows: int
    replaces: int  # copies whose price the option `overwrite_prices` replaces, never more than the order names
    unclear: int  # rows where `choose` is open; their prices are kept


class PreviewOut(BaseModel):
    before: int  # cards in the collection
    after: int


class ImportHead(BaseModel):
    id: str
    revision: int
    state: Literal["needs_columns", "ready", "committed"]
    source: SourceOut
    rows: int
    created_at: str
    updated_at: str

    @staticmethod
    def values(draft: Draft) -> Dict[str, Any]:
        return dict(id=draft.id, revision=draft.revision, state=draft.state, created_at=draft.created_at,
                    updated_at=draft.updated_at, rows=draft.total_rows or len(draft.rows),
                    source=SourceOut(kind=draft.kind, filename=draft.filename, size=draft.size))


class ImportOut(ImportHead):
    base: str  # names the result shown here; it changes when collection, products or purchases change it
    options: Options
    order: OrderOut
    csv: Optional[Csv]
    counts: Dict[Status, int]
    kinds: Dict[RowKind, int]
    saves: SavesOut
    money: MoneyOut
    preview: PreviewOut
    present: PresentOut
    new_storages: List[str]
    warnings: List[str]
    ignored_lines: List[str]  # lines of the document that are no articles
    price_note: Optional[str]  # why a price of the file is not taken as paid; also among the warnings
    earlier: Optional[EarlierOut]
    block_reason: Optional[str]  # why it cannot be saved yet
    block_code: Optional[Literal["recorded", "again", "known_again", "currency", "rate"]] = Field(
        description="Set where `block_reason` is something to answer about the order or its money as a whole")
    operation_id: Optional[str]  # what saved it, or its latest part, for ``POST /undo``
    dated: Optional[str]  # the recorded order that only got the dates of this document
    replayed: bool = False

    @classmethod
    def of(cls, view: DraftView, replayed: bool = False) -> "ImportOut":
        draft, plan = view.draft, view.plan
        order, money = draft.order, plan.money
        listed = order.listed(order.currency)

        def text(minor: Optional[int]) -> Optional[str]:
            return format_amount(minor, order.currency)

        return cls(
            **ImportHead.values(draft), base=plan.base, options=draft.options, csv=draft.csv, counts=plan.counts, kinds=plan.kinds,
            order=OrderOut(
                platform=order.platform, reference=order.reference, seller=order.seller, date=order.date, currency=order.currency,
                fx_rate=None if order.currency == "EUR" else order.rate(order.currency), fx_source=listed.source if listed else "typed" if order.typed(order.currency) else None,
                fx_day=listed and listed.day, rates=order.rates, missing_rates=order.missing_rates, shipping=text(order.shipping), fees=text(order.fees),
                amounts=[AmountOut(kind=one.kind, amount=text(one.amount), date=one.date, note=one.note) for one in order.amounts],
                stated_articles=text(order.stated_articles), stated_total=text(order.stated_total), adds_up=money.adds_up,
                difference=text(money.difference), unclear=order.unclear, duplicate_of=plan.duplicate_of, duplicate_day=plan.duplicate_day, known_again=plan.known_again, moments=order.moments, new_dates=plan.new_dates),
            saves=SavesOut.model_validate(plan.saves),
            money=MoneyOut(currency=order.currency, articles=text(money.articles), extras=text(money.extras), others=text(money.others), total=text(money.total),
                           ordered_total=text(money.ordered_total), paid=text(money.total - money.refunded),
                           left_out=text(money.left_out), not_received=text(money.not_received), refunded=text(money.refunded),
                           rows_without_price=money.unknown_price_rows, rows_in_other_currencies=money.other_currency_rows),
            earlier=EarlierOut(id=view.earlier.id, saved=view.earlier.operation_id is not None, at=view.earlier.updated_at) if view.earlier else None,
            preview=PreviewOut(before=plan.copies_before, after=plan.copies_after), present=PresentOut.model_validate(plan.present), new_storages=plan.new_storages,
            warnings=plan.warnings, ignored_lines=draft.ignored_lines, price_note=draft.price_note, block_reason=plan.block_reason, block_code=getattr(plan.block_reason, "code", None), operation_id=draft.operation_id, dated=draft.dated,
            replayed=replayed)


class PlaceOut(BaseModel):
    storage: Optional[str]
    copies: int


class SpotOut(PlaceOut):
    position: Optional[str]  # the slot, "": without one; null: the storage has only one stack of it


def _spots(spots: Iterable[Spot]) -> List[SpotOut]:
    return [SpotOut(storage=storage, position=position, copies=copies) for storage, position, copies in spots]


class PlaceChosen(BaseModel):
    storage: Optional[str]
    position: Optional[str]


class NotReceivedOut(BaseModel):
    missing: int
    not_sent: int
    cancelled: int
    suggested_refund: Optional[str]  # what these copies cost; only shown, never saved by itself
    refunded: Optional[str]  # what you entered


class PrintingOut(Printing):
    value: Optional[str]  # euros; null: the price of this printing is not known

    @classmethod
    def all(cls, found: List[Printing]) -> "List[PrintingOut]":
        """With what each is worth, as everywhere in the app. A price that is only known for the card says nothing here."""
        prices = shown_prices.table({}) if found else None
        out = []
        for p in found:
            shown = prices.of(CardRef(p.card_id, p.set_code, p.rarity, p.image_id, p.variant_id))
            out.append(cls(**p.model_dump(), value=None if shown.cents is None or shown.of_card else format_amount(shown.cents, "EUR")))
        return out


class OrderedOut(BaseModel):
    """What had been ordered, if the seller sent something else."""

    replaced: bool  # something else came; false: the same, but in another language for example
    kind: RowKind
    name: str
    printing: Optional[Printing]
    language: Optional[str]
    condition: Optional[str]
    first_edition: bool
    quantity: int
    unit_amount: Optional[str]


class RowOut(BaseModel):
    id: int
    kind: RowKind
    source_text: str
    section: str
    status: Status
    reason: str
    reason_code: Optional[Literal["left_out", "left_out_removes", "arrival", "printings_fit"]] = Field(
        description="What a page has to know about `reason` without reading it: left out with nothing else to say, or with copies "
                    "that are then removed; copies on their way or not all arrived; several printings fit and `alternatives` name them")
    notes: List[str]  # what was assumed or could not be read for certain
    price_unclear: bool  # a price could be read in two ways or not at all, and is left open
    edited: List[str]  # fields you corrected; ``reset`` takes them back
    name: str
    item: Optional[ItemRef]
    printing: Optional[Printing]
    version_hint: Optional[str]
    alternatives: List[PrintingOut]  # the first ones; all: GET .../printings
    equal_rows: int  # other open rows with the same question; `for_equal` answers them too
    alternatives_total: int
    product: Optional[SealedProduct]
    new_product: Optional[ProductInput]
    product_alternatives: List[SealedProduct]
    proposed_product: Optional[ProductInput]  # to create with one click; send it back as ``new_product``
    quantity: int
    arrived: int
    not_received: NotReceivedOut
    condition: Optional[str]
    language: Optional[str]
    first_edition: bool
    storage: Optional[str]  # as in the file or corrected
    target_storage: Optional[str]  # where the copies go after defaults and mapping
    unit_amount: Optional[str]
    line_amount: Optional[str]
    extras: Optional[str]  # share of shipping and fees; null while a price is missing
    cost: Optional[str]
    market_amount: Optional[str]
    currency: str
    market_currency: str
    unit_rate: Optional[RowRateOut]  # what the price becomes euro with; null: it is in euro, no rate is known, or it is saved
    market_rate: Optional[RowRateOut]  # the same for market_amount
    priced_copies: int  # the price covers only so many of the copies
    storage_position: Optional[str]  # the slot
    scanned_at: Optional[str]
    purchase_date: Optional[str]
    comment: Optional[str]
    there: Optional[int]  # what was said with ``there``; null: as ``mode`` of the import says
    found: int  # of the copies that came (of ``there``, if that is given), so many are in the collection already, in ``places``
    unpriced: int  # of ``found``, without a price
    places: List[PlaceOut]
    choose: List[SpotOut]  # the copies that have a price could be in one of these: say which with `place`, or their price is kept
    others: List[SpotOut]  # one place was taken because it has just as many copies; `place` can name one of these instead
    place: Optional[List[PlaceChosen]]  # what was said
    similar: int  # if some were not found: copies of the same printing in another condition, language, edition or storage
    added_copies: int  # saving puts so many into the collection
    before_quantity: Optional[int]
    after_quantity: Optional[int]
    was: Optional[OrderedOut]
    added: bool  # by hand: the document does not name it; DELETE takes it away again
    note: str
    refunded_on: Optional[str]
    saved_by: Optional[str]  # the operation that saved this row, for ``POST /undo``

    @classmethod
    def of(cls, plan: RowPlan, currency: str) -> "RowOut":
        row = plan.row

        order_currency, currency, market_currency = currency, row.unit_currency or currency, row.market_currency or currency

        def text(minor: Optional[int], currency: str = currency) -> Optional[str]:
            return format_amount(minor, currency)

        create = row.kind == "sealed" and plan.product is None and row.new_product is None
        return cls(
            **row.model_dump(include={"id", "kind", "source_text", "section", "version_hint", "storage_position", "scanned_at", "alternatives_total",
                                      "quantity", "condition", "language", "first_edition", "storage", "purchase_date", "comment"}),
            status=plan.status, reason=plan.reason, reason_code=plan.code, notes=drafts.open_notes(row), price_unclear=drafts.price_unclear(row), edited=sorted(row.original), name=row.name, item=plan.item, printing=row.printing,
            alternatives=PrintingOut.all(row.alternatives), equal_rows=len(plan.equal), product=plan.product, new_product=row.new_product, product_alternatives=plan.products,
            proposed_product=proposed_product(row) if create else None, arrived=row.arrived,
            not_received=NotReceivedOut(missing=row.missing, not_sent=row.not_sent, cancelled=row.cancelled,
                                        suggested_refund=text(plan.refund_share), refunded=text(row.refunded, order_currency)),
            target_storage=plan.storage, unit_amount=text(row.unit_amount), line_amount=text(row.line_amount),
            extras=text(plan.extras), cost=text(plan.cost), market_amount=text(row.market_amount, market_currency), currency=currency, market_currency=market_currency,
            priced_copies=row.priced, unit_rate=plan.rates.get("unit"), market_rate=plan.rates.get("market"),
            there=row.there, found=plan.found, unpriced=plan.unpriced, choose=_spots(plan.choose), others=_spots(plan.others),
            place=row.place and [PlaceChosen(storage=one.storage, position=one.position) for one in row.place], similar=plan.similar, places=[PlaceOut(storage=name, copies=count) for name, count in plan.places], added_copies=plan.added,
            before_quantity=plan.before, after_quantity=plan.after,
            was=row.was and OrderedOut(**row.was.model_dump(include={"replaced", "kind", "name", "language", "condition", "first_edition", "quantity"}),
                                       printing=row.was.printing, unit_amount=text(row.was.unit_amount)),
            added=row.added, note=row.note, refunded_on=row.refunded_on, saved_by=row.saved)


class ImportList(BaseModel):
    imports: List[ImportHead]
    unreadable: List[str]  # ids of damaged drafts: nothing to show, but they can be thrown away


class RowList(BaseModel):
    revision: int
    base: str
    total: int  # rows that match, on all pages
    rows: List[RowOut]
    facets: Dict[Literal["status", "kind", "set", "rarity", "storage"], Dict[str, int]]


class RemovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    card_id: int
    variant_id: str
    name: str
    set_code: str
    rarity: str
    condition: str
    language: str
    first_edition: bool
    storage: Optional[str]
    before: int
    after: int


class RemovalList(BaseModel):
    revision: int
    base: str
    total: int  # stacks on all pages
    copies: int  # that go, in all stacks
    stacks: List[RemovalOut]


class RowSeen(BaseModel):
    revision: int = Field(description="Of the import. Send it with a change that is made from these values")
    row: RowOut


class RowChanged(BaseModel):
    draft: ImportOut
    row: RowOut


class OpenRows(BaseModel):
    filename: str
    text: str


class PrintingList(BaseModel):
    printings: List[PrintingOut]


# --------------------------------------------------------------------------- requests


class ImportInput(BaseModel):
    """Either ``text`` or ``content_base64`` with its ``filename``."""

    model_config = ConfigDict(extra="forbid")

    text: Optional[str] = Field(None, description="Pasted order, card list, CSV or JSON")
    filename: str = Field("", max_length=300, description="Its ending says what the file is; needed for a file")
    content_base64: Optional[str] = None
    kind: Optional[Kind] = Field(None, description="What it is; null: recognized by the filename and the content")
    options: Optional[OptionsInput] = None

    def content(self) -> bytes:
        if (self.text is None) == (self.content_base64 is None):
            raise ValueError("send either text or content_base64")
        if self.text is not None:
            return self.text.encode("utf-8", "replace")
        if not self.filename.strip():
            raise ValueError("send the filename with the file")
        if len(self.content_base64) > (drafts.MAX_BYTES + 2) // 3 * 4:  # before decoding
            raise drafts.SourceTooLarge
        try:
            return base64.b64decode(self.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("content_base64 is not valid base64") from None


class CommitInput(BaseModel):
    """What you looked at. If anything of it changed since, nothing is saved (409)."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    base: str = Field(max_length=64)
    unresolved: Literal["stop", "keep"] = Field(
        "stop", description="Open rows stop the import, or stay in the draft (keep) and can be saved later. The rows of a purchase and "
                            "of a list that replaces the collection must all be decided")


class CommitOut(BaseModel):
    operation_id: str
    replayed: bool
    warnings: List[str]
    summary: SavesOut  # what was saved
    transaction_id: Optional[str]  # the purchase in the ledger
    draft: ImportOut


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: Optional[List[int]] = Field(None, max_length=50_000)
    filter: Optional[RowFilter] = Field(None, description="Instead of ``rows``: every row this filter shows")
    change: RowChange


async def _do(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    def work() -> T:
        try:
            return func(*args, **kwargs)
        except drafts.SourceTooLarge:
            raise _too_large() from None
        except drafts.UnreadableSource as exc:
            raise _error(422, "unreadable_source", str(exc)) from None
        except LockTimeout as exc:
            raise nothing_saved(503, "busy", str(exc)) from None

    return await call(work)


Revision = Query(None, ge=1, description="The revision you looked at; 409 if the draft changed since")


@router.post("/imports", response_model=ImportOut, status_code=201)
async def create_import(data: ImportInput, key: Optional[str] = IdempotencyKey) -> ImportOut:
    """Read a file or pasted text into a draft. Nothing else is saved."""
    await common.card_database()

    def work() -> ImportOut:
        filename = data.filename.strip().encode("utf-8", "replace").decode("utf-8")
        view, replayed = drafts.import_draft_service.create(data.content(), filename, options=data.options, kind=data.kind,
                                                            request_id=key)
        return ImportOut.of(view, replayed)

    return await _do(work)


class OrderImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: ShopOrder
    options: Optional[OptionsInput] = None


@router.post("/imports/orders", response_model=ImportOut, status_code=201)
async def create_order_import(data: OrderImport, key: Optional[str] = IdempotencyKey) -> ImportOut:
    """An order of any shop, already read by an agent, into the same draft as a Cardmarket order: same matching, same
    questions, and nothing else is saved. The same order sent again answers with the draft that waits (`replayed`), as it is
    now; if it is saved already, the draft says so in `order.duplicate_of` and cannot be saved again."""
    await common.card_database()

    def work() -> ImportOut:
        view, replayed = drafts.import_draft_service.create(data.order.content(), "", options=data.options, kind="shop_order", request_id=key)
        return ImportOut.of(view, replayed)

    return await _do(work)


@router.get("/imports", response_model=ImportList)
async def list_imports() -> ImportList:
    """Newest first."""
    heads = await _do(drafts.import_draft_service.list)
    return ImportList(imports=[ImportHead(**ImportHead.values(head)) for head in heads],
                      unreadable=await _do(drafts.import_draft_service.unreadable))


@router.get("/imports/{import_id}", response_model=ImportOut)
async def get_import(import_id: str) -> ImportOut:
    """The draft without its rows, calculated against the present collection and purchases."""
    return ImportOut.of(await _do(drafts.import_draft_service.get, import_id))


@router.patch("/imports/{import_id}", response_model=ImportOut)
async def change_import(import_id: str, data: DraftChange, revision: Optional[int] = Revision,
                        key: Optional[str] = IdempotencyKey) -> ImportOut:
    """Change options, purchase details or the columns of a CSV file. Everything is calculated again."""
    await common.card_database()
    return ImportOut.of(await _do(drafts.import_draft_service.change, import_id, data, revision=revision, request_id=key))


@router.delete("/imports/{import_id}", status_code=204)
async def delete_import(import_id: str) -> None:
    """Throw the draft and its copy of the file away. What was saved from it stays."""
    await _do(drafts.import_draft_service.delete, import_id)


@router.post("/imports/{import_id}/commit", response_model=CommitOut)
async def commit_import(import_id: str, data: CommitInput, key: Optional[str] = IdempotencyKey) -> CommitOut:
    """Save what the preview shows into collection and ledger: all of it or nothing. One undo takes all of it back."""
    await common.card_database()

    def work() -> CommitOut:
        view, done = drafts.import_draft_service.commit(import_id, revision=data.revision, base=data.base,
                                                       unresolved=data.unresolved, request_id=key)
        return CommitOut(operation_id=done.operation_id, replayed=done.replayed, warnings=done.warnings, summary=SavesOut(**done.result["saves"]),
                         transaction_id=done.result.get("transaction_id"), draft=ImportOut.of(view))

    return await guarded(work)


class DatesInput(BaseModel):
    """What you looked at. If anything of it changed since, nothing is saved (409)."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    base: str = Field(max_length=64)


class DatesOut(BaseModel):
    operation_id: str
    replayed: bool
    entry_id: str  # the order, for ``GET /money/entries/{id}``
    dates: Dict[str, str]  # what was added
    draft: ImportOut


@router.post("/imports/{import_id}/dates", response_model=DatesOut)
async def add_order_dates(import_id: str, data: DatesInput, key: Optional[str] = IdempotencyKey) -> DatesOut:
    """The order is recorded already: add only what this document newly says about when it was paid, sent and arrived
    (`order.new_dates`). Cards and costs stay as they are."""
    await common.card_database()

    def work() -> DatesOut:
        view, done = drafts.import_draft_service.add_dates(import_id, revision=data.revision, base=data.base, request_id=key)
        return DatesOut(operation_id=done.operation_id, replayed=done.replayed, entry_id=done.result["entry_id"], dates=done.result["dates"],
                        draft=ImportOut.of(view))

    return await guarded(work)


@router.get("/imports/{import_id}/removals", response_model=RemovalList)
async def list_removals(import_id: str, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)) -> RemovalList:
    """Every stack that will hold fewer copies or be gone after saving, also those that no row names."""
    view = await _do(drafts.import_draft_service.get, import_id)
    gone = view.plan.removals
    return RemovalList(revision=view.draft.revision, base=view.plan.base, total=len(gone), copies=sum(r.before - r.after for r in gone),
                       stacks=[RemovalOut.model_validate(r) for r in gone[offset:offset + limit]])


@router.get("/imports/{import_id}/rows", response_model=RowList)
async def list_rows(import_id: str, q: Optional[str] = Query(None, max_length=200), status: Optional[List[Status]] = Query(None),
                    kind: Optional[List[RowKind]] = Query(None), set: Optional[str] = None, rarity: Optional[str] = None,
                    storage: Optional[str] = None, noted: Optional[bool] = None, edited: Optional[bool] = None, left_out: Optional[bool] = None,
                    sort: Literal["position", "name", "set", "quantity", "price", "status"] = "position",
                    direction: Literal["asc", "desc"] = "asc", limit: int = Query(100, ge=1, le=500),
                    offset: int = Query(0, ge=0)) -> RowList:
    """Every line of the source. ``q``: words that must all occur, also in the original text."""
    def work() -> RowList:
        page = drafts.import_draft_service.rows(
            import_id, RowFilter(q=q, status=status, kind=kind, set=set, rarity=rarity, storage=storage, noted=noted, edited=edited,
                                 left_out=left_out),
            sort=sort, descending=direction == "desc", limit=limit, offset=offset)
        return RowList(revision=page.revision, base=page.base, total=page.total, facets=page.facets,
                       rows=[RowOut.of(row, page.currency) for row in page.rows])

    return await _do(work)


@router.get("/imports/{import_id}/open-rows", response_model=OpenRows)
async def open_rows(import_id: str) -> OpenRows:
    """The rows that are still open as a file: a table with its headings and the reason, or lines with the reason above.
    Corrected, it can be imported again."""
    name, text = await _do(drafts.import_draft_service.open_rows, import_id)
    return OpenRows(filename=name, text=text)


@router.get("/imports/{import_id}/rows/{row_id}", response_model=RowSeen)
async def get_row(import_id: str, row_id: int) -> RowSeen:
    """One row, whatever became of it, together with the revision it belongs to."""
    view = await _do(drafts.import_draft_service.get, import_id)
    row = next((plan for plan in view.plan.rows if plan.row.id == row_id), None)
    if row is None:
        raise _error(404, "not_found", f"row {row_id} is not in this import any more")
    return RowSeen(revision=view.draft.revision, row=await _do(RowOut.of, row, view.draft.order.currency))


@router.patch("/imports/{import_id}/rows/{row_id}", response_model=RowChanged)
async def change_row(import_id: str, row_id: int, data: RowChange, revision: Optional[int] = Revision,
                     key: Optional[str] = IdempotencyKey) -> RowChanged:
    """Correct one row: another match, other values, leave out, not received, refund."""
    await common.card_database()
    view = await _do(drafts.import_draft_service.change_rows, import_id, data, row_ids=[row_id], revision=revision, request_id=key)
    row = next(plan for plan in view.plan.rows if plan.row.id == row_id)
    return RowChanged(draft=ImportOut.of(view), row=await _do(RowOut.of, row, view.draft.order.currency))


@router.post("/imports/{import_id}/rows", response_model=RowChanged, status_code=201)
async def add_row(import_id: str, data: RowNew, revision: Optional[int] = Revision, key: Optional[str] = IdempotencyKey) -> RowChanged:
    """Something came that the document does not name."""
    await common.card_database()
    view = await _do(drafts.import_draft_service.add_row, import_id, data, revision=revision, request_id=key)
    return RowChanged(draft=ImportOut.of(view), row=await _do(RowOut.of, view.plan.rows[-1], view.draft.order.currency))


@router.delete("/imports/{import_id}/rows/{row_id}", response_model=ImportOut)
async def remove_row(import_id: str, row_id: int, revision: Optional[int] = Revision, key: Optional[str] = IdempotencyKey) -> ImportOut:
    """Take away a row that was added by hand."""
    return ImportOut.of(await _do(drafts.import_draft_service.remove_row, import_id, row_id, revision=revision, request_id=key))


@router.post("/imports/{import_id}/rows/batch", response_model=ImportOut)
async def change_rows(import_id: str, data: BatchInput, revision: Optional[int] = Revision,
                      key: Optional[str] = IdempotencyKey) -> ImportOut:
    """The same correction for several rows: all of them or none."""
    await common.card_database()
    return ImportOut.of(await _do(drafts.import_draft_service.change_rows, import_id, data.change, row_ids=data.rows,
                                  wanted=data.filter, revision=revision, request_id=key))


@router.get("/imports/{import_id}/rows/{row_id}/printings", response_model=PrintingList)
async def row_printings(import_id: str, row_id: int) -> PrintingList:
    """Every printing of the card a row is about. A row also accepts any other printing of the catalog."""
    await common.card_database()
    return PrintingList(printings=await _do(lambda: PrintingOut.all(drafts.import_draft_service.printings_of(import_id, row_id))))
