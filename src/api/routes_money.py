"""Purchases, sales, expenses and losses as one list: ``/api/v1/money``.

Recording goes through ``POST /ledger/transactions``, deleting a purchase through ``DELETE /purchases/{id}`` and any
other entry through ``DELETE /ledger/transactions/{id}``. Here an entry is read and corrected with everything around it.
"""

from __future__ import annotations

from datetime import date as date_type
from typing import Any, List, Literal, Optional
from urllib.parse import quote

from fastapi import Query, Response

from src.api.common import load_collection
from src.api.ledger_common import NAMES, IdempotencyKey, _error, call, change_fields, ledger_router
from src.api.models_money import (
    ArrivedInput, EntriesOut, EntryChange, EntryDetail, EntryInput, SaleOptionsOut, SellerChange, SellerGroup, SellerJoin, SellerOut, SellersOut,
)
from src.api.routes_undo import guarded
from src.core.persistence import CollectionFile
from src.services import purchases_service as purchases
from src.services import sales
from src.services.ledger.model import ItemRef
from src.services.ledger.service import Outcome, TransactionInput
from src.services.money_entries import EntryChanged, EntryType, MoneyEntries, Only, only_booked
from src.services.results_service import find_item
from src.services.sealed.items import complete
from src.services.sellers import Sellers

router = ledger_router("money")
router.dependencies.extend(NAMES)


def _service() -> MoneyEntries:
    return MoneyEntries(purchases.purchases_service)


def _detail(entry_id: str) -> EntryDetail:
    service = _service()
    entry = service.with_cards(service.get(entry_id))
    out = entry.type in ("sell", "adjust") and entry.transaction is not None
    return EntryDetail.of(entry, service.uses(entry), sales.sale_service.left_behind(entry.id) if out else [])


@router.get("/money/entries", response_model=EntriesOut)
async def list_entries(type: Optional[EntryType] = None, only: Optional[Only] = Query(None, description=(
                           "`not_received`: copies did not come. `unknown`: a date, a price or an exchange rate is missing")),
                       platform: Optional[str] = Query(None, max_length=60),
                       since: Optional[date_type] = Query(None, alias="from"), until: Optional[date_type] = Query(None, alias="to"),
                       seller: Optional[str] = Query(None, max_length=60, description="Id from `GET /money/sellers`: only the orders from there"),
                       q: str = Query("", max_length=200, description="Seller, order number, platform, note, card, set code or product"),
                       limit: int = Query(50, ge=1, le=1000), offset: int = Query(0, ge=0)) -> EntriesOut:
    """Newest first, with the sums of everything that matches. Orders that are only a note are listed too, but are in no sum."""
    if since and until and since > until:
        raise _error(422, "invalid", "`from` is after `to`")
    return EntriesOut.of(await call(_service().list, type=type, only=only, platform=platform, since=since and since.isoformat(),
                                    until=until and until.isoformat(), query=q, limit=limit, offset=offset, seller=seller))


@router.get("/money/entries/{entry_id}", response_model=EntryDetail)
async def get_entry(entry_id: str) -> EntryDetail:
    """One entry with its lines, by the id of the order or of the transaction."""
    return await call(_detail, entry_id)


def _update(*args: Any, **kwargs: Any) -> Outcome:
    try:
        return _service().update(*args, **kwargs)
    except EntryChanged as exc:
        raise _error(409, "revision_changed", str(exc)) from None


async def _changed(outcome: Outcome) -> EntryChange:
    detail = await call(_detail, outcome.result["id"])
    fields = change_fields(outcome)
    return EntryChange(**{**fields, "warnings": fields["warnings"] + detail.taken_from}, entry=detail, added=outcome.result.get("added") or 0)


@router.put("/money/entries/{entry_id}", response_model=EntryChange)
async def correct_entry(entry_id: str, data: EntryInput, revision: Optional[int] = None, allow_duplicate: bool = False,
                        key: Optional[str] = IdempotencyKey) -> EntryChange:
    """Replace an entry, as one operation with one undo. Send each kept line with its ``id``. An order that was only a note
    then counts. 409 if it was changed since ``revision``, if the order number is already recorded, or if copies would not add up."""
    fields = {name: getattr(data, name) for name in TransactionInput.model_fields if name in data.model_fields_set}
    entry = TransactionInput(**fields) if data.lines else TransactionInput.model_construct(**fields)  # whether it may be empty, the order decides
    received = data.received_on and data.received_on.isoformat()
    if "received_on" not in data.model_fields_set and data.moments and data.moments.arrived:
        received = data.moments.arrived[:10]
    outcome = await call(_update, entry_id, entry, received_on=received, moments=data.moments,
                         stated_total=data.stated_total, keep_total="stated_total" not in data.model_fields_set, revision=revision,
                         allow_duplicate=allow_duplicate, request_id=key, complete=complete)
    return await _changed(outcome)


@router.post("/money/entries/{entry_id}/arrived", response_model=EntryChange)
async def entry_arrived(entry_id: str, data: ArrivedInput, revision: Optional[int] = None, key: Optional[str] = IdempotencyKey) -> EntryChange:
    """Ordered copies arrived on this day, with `collection` also in there. 409 if the entry was changed since ``revision``.
    Without the field `collection`, `warnings` says how the cards get into one; `null` means that they should not."""
    outcome = await guarded(_service().receive, entry_id, data.lines, data.received_on.isoformat(), revision=revision, request_id=key,
                            collection=data.collection)
    changed = await _changed(outcome)
    if "collection" not in data.model_fields_set:
        entry = await call(_service().get, entry_id)
        changed.warnings += only_booked(entry.transaction, data.lines, outcome.result["copies"])
    return changed


@router.get("/money/entries/{entry_id}/documents/{number}", response_class=Response,
            responses={200: {"content": {"application/pdf": {}}}})
async def get_document(entry_id: str, number: int) -> Response:
    """A PDF kept with an order, always as a download: nothing in it runs in the page."""
    name, content = await call(_service().document, entry_id, number)
    return Response(content, media_type="application/pdf", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store", "Content-Security-Policy": "sandbox; default-src 'none'"})


def _sellers() -> Sellers:
    return Sellers(_service())


async def _seller_changed(outcome: Outcome) -> SellerChange:
    return SellerChange(**change_fields(outcome), sellers=SellersOut.of(await call(_sellers().list)))


@router.get("/money/sellers", response_model=SellersOut)
async def list_sellers() -> SellersOut:
    """Whom the orders are from, the last order first, with what is known about each. Only orders that count.
    `alike`: names that differ only in how they are written; ask the person whether they are the same."""
    return SellersOut.of(await call(_sellers().list))


@router.get("/money/sellers/{seller_id}", response_model=SellerOut)
async def get_seller(seller_id: str) -> SellerOut:
    """One seller, also by the id that one of its joined names had. The orders: `GET /money/entries?seller=`."""
    return SellerOut.of(await call(_sellers().get, seller_id))


@router.post("/money/sellers/join", response_model=SellerChange)
async def join_sellers(data: SellerJoin, key: Optional[str] = IdempotencyKey) -> SellerChange:
    """Several names are one seller. The orders keep the names they have."""
    return await _seller_changed(await call(_sellers().join, data.sellers, data.name, request_id=key))


@router.post("/money/sellers/apart", response_model=SellerChange)
async def keep_sellers_apart(data: SellerGroup, key: Optional[str] = IdempotencyKey) -> SellerChange:
    """These names are different sellers: do not offer them for joining again."""
    return await _seller_changed(await call(_sellers().apart, data.sellers, request_id=key))


@router.post("/money/sellers/{seller_id}/separate", response_model=SellerChange)
async def separate_seller(seller_id: str, key: Optional[str] = IdempotencyKey) -> SellerChange:
    """Take a join apart again."""
    return await _seller_changed(await call(_sellers().separate, seller_id, request_id=key))


@router.get("/money/sale-options", response_model=SaleOptionsOut)
async def sale_options(item: str = Query(max_length=300, description="`card:<card_id>/<variant_id>` or `sealed:<product_id>`"),
                       date: date_type = Query(), quantity: int = Query(1, ge=1, le=1_000_000),
                       amount: Optional[str] = Query(None, max_length=30, description="Received for all copies; leave out if not known yet"),
                       costs: Optional[str] = Query(None, max_length=30, description="Fees and postage of the owner"),
                       currency: str = Query("EUR", pattern="^[A-Z]{3}$"), fx_rate: Optional[str] = Query(None, max_length=30),
                       condition: Optional[str] = Query(None, max_length=40), language: Optional[str] = Query(None, max_length=10),
                       edition: Optional[Literal["1st", "unlimited"]] = None,
                       without: Optional[str] = Query(None, max_length=100, description="A sale that is being corrected"),
                       collection: Optional[CollectionFile] = Query(None, max_length=200)) -> SaleOptionsOut:
    """Which purchases the sold copies can come from, what each choice would earn, and where the copies lie."""
    kind, key = await call(find_item, item)
    facets = {name: value for name, value in (("condition", condition), ("language", language), ("edition", edition)) if value}
    owned = await load_collection(collection) if collection else None
    return SaleOptionsOut.of(await call(_service().sale_options, ItemRef(kind=kind, key=key, facets=facets), quantity=quantity, amount=amount,
                                        costs=costs, currency=currency, fx_rate=fx_rate, date=date.isoformat(), without=without, collection=owned))
