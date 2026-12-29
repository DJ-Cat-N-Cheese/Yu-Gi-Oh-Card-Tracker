"""Purchases API (#573): ``/api/v1/purchases``, the ledger's purchases in the form agents know.

Reads need ``read``; creating, editing and deleting orders need ``write``.
Kept in its own router module (the collection API lives in ``routes.py``).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.api import common
from src.api.common import make_router
from src.api.ledger_common import REFUSALS, IdempotencyKey, change_fields, refusal
from src.api.ledger_views import ChangeOut
from src.api.routes_undo import guarded
from src.core.audit import audit
from src.services import results_service as results
from src.services.async_utils import io_bound
from src.services.price_history import PriceValidationError
from src.services.pricing_service import pricing_service
from src.services.purchase_import import delete_order_with_cards, price_points
from src.services.purchases_service import RECORD, DuplicateOrderError, PurchaseItem, PurchaseOrderInput, purchases_service

router = make_router("purchases")


async def _call(func, *args, **kwargs):
    """In a worker thread; what the ledger refuses becomes an answer."""
    try:
        return await io_bound(func, *args, **kwargs)
    except (DuplicateOrderError, PriceValidationError):
        raise
    except REFUSALS as exc:
        raise refusal(exc) from None


def _not_found(order_id: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Order {order_id} not found")


def _day(value: Optional[date]) -> Optional[str]:
    return value and value.isoformat()


def _duplicate(error: DuplicateOrderError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT,
                         detail={"message": "Order already recorded", "existing_id": error.existing_id})


# What an answer adds to an order: sent back with it, it says nothing.
_ANSWERED = ("id", "source", "status", "attachments", "import_fingerprint", "created_at", "updated_at", "items_total", "item_count",
             "operation_id", "undo_id", "replayed", "warnings")  # these four of what a POST or PUT answers


class PurchaseItemRequest(PurchaseItem):
    model_config = ConfigDict(extra="forbid")


class PurchaseOrderRequest(PurchaseOrderInput):
    """An order as a caller sends it: what is not understood is refused, not left out."""

    model_config = ConfigDict(extra="forbid")

    items: List[PurchaseItemRequest] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="before")
    @classmethod
    def _without_answered(cls, data: Any) -> Any:
        return {key: value for key, value in data.items() if key not in _ANSWERED} if isinstance(data, dict) else data

    @model_validator(mode="after")
    def _says_something(self) -> "PurchaseOrderRequest":
        words = (self.seller, self.external_order_id, self.notes)
        if not self.items and not any((word or "").strip() for word in words) and self.total is None and not self.shipping and not self.fees:
            raise ValueError("an order needs items, an amount (total, shipping or fees), a seller, an order number or a note")
        return self


@router.get("/purchases")
async def list_purchases(
    platform: Optional[str] = None, seller: Optional[str] = None, since: Optional[date] = None,
    until: Optional[date] = None, card_id: Optional[int] = None, q: Optional[str] = None,
) -> Dict[str, Any]:
    """Orders (newest first) with totals per currency for the same filters."""
    since, until = _day(since), _day(until)
    orders = await _call(purchases_service.list_orders, platform=platform, seller=seller, since=since,
                            until=until, card_id=card_id, query=q)
    summary = await _call(purchases_service.spend_summary, since=since, until=until, platform=platform)
    return {"orders": [o.public() for o in orders], "summary": summary}


@router.get("/purchases/summary")
async def spend_summary(since: Optional[date] = None, until: Optional[date] = None,
                        platform: Optional[str] = None) -> Dict[str, Any]:
    return await _call(purchases_service.spend_summary, since=_day(since), until=_day(until), platform=platform)


class CardPurchase(PurchaseItem):
    order_id: str
    platform: str
    seller: Optional[str]
    external_order_id: Optional[str]
    order_date: Optional[str]
    currency: str
    here: Optional[int] = Field(None, description="With `collection`: how many of these copies lie in it now")


class CostBasis(BaseModel):
    quantity: int
    cost: float
    average: float


class CardPurchases(BaseModel):
    purchases: List[CardPurchase]
    cost_basis: Dict[str, CostBasis] = Field(description="By currency; shipping is not in it")
    assumed: int = Field(0, description="With `collection`: copies in it for which another purchase would fit just as well, "
                                        "because it is not recorded which collection its copies went to")


@router.get("/purchases/cards/{card_id}", response_model=CardPurchases)
async def card_purchases(card_id: int, variant_id: Optional[str] = None, collection: Optional[str] = Query(
        None, description="A collection file: say of each purchase how many of its copies lie there, by the rule of the results")) -> Dict[str, Any]:
    """Purchase history and cost basis of a card or one printing."""
    if collection is not None:
        held = await _call(results.results_service.copies_in, common.safe_collection_filename(collection))
        rows = await _call(purchases_service.purchases_in, card_id, collection, held.lots, variant_id)
        return {"purchases": rows, "cost_basis": await _call(purchases_service.cost_basis, card_id, variant_id),
                "assumed": sum(copies for key, copies in held.assumed.items() if key.startswith(f"{card_id}/"))}
    rows = await _call(purchases_service.purchases_for_variant, card_id, variant_id)
    basis = await _call(purchases_service.cost_basis, card_id, variant_id)
    return {"purchases": rows, "cost_basis": basis}


@router.get("/purchases/{order_id}")
async def get_purchase(order_id: str) -> Dict[str, Any]:
    try:
        return (await _call(purchases_service.get_order, order_id)).public()
    except KeyError:
        raise _not_found(order_id) from None


def _item_key(item) -> tuple:
    return (item.kind, item.card_id, item.variant_id, item.product_name, item.condition, item.language,
            item.first_edition, item.collection)


def _validated(data: PurchaseOrderInput, existing_order_id: Optional[str] = None) -> PurchaseOrderInput:
    """Item links must name existing collections (R1-08).

    Recording an order adds no cards, so an item only counts as "added to the
    collection" (removed again by ``DELETE ...?remove_cards=true``) when the caller
    sends ``added_to_collection: true`` for it, or, on an edit, the unchanged item
    already had that link. The model's default (true) is not taken as a claim.
    """
    existing = set(common.persistence_manager().list_collections())
    owned: set = set()
    if existing_order_id:  # an edit keeps the "added these cards" link of unchanged items
        try:
            previous = purchases_service.get_order(existing_order_id)
            owned = {_item_key(i) for i in previous.items if i.added_to_collection}
        except KeyError:
            pass
    for index, item in enumerate(data.items):
        # Only a caller that says so (it added these cards itself) links them for removal.
        claimed = "added_to_collection" in item.model_fields_set and item.added_to_collection
        item.added_to_collection = False
        if item.collection is None:
            continue
        try:
            name = common.safe_collection_filename(item.collection)
        except HTTPException:
            name = None
        if name is None or name not in existing:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail=f"items[{index}].collection: no collection named {item.collection!r}")
        item.collection = name
        item.added_to_collection = claimed or _item_key(item) in owned
    return data


def _create(data: PurchaseOrderInput, allow_duplicate: bool, request_id: Optional[str]) -> Dict[str, Any]:
    sent = [data.model_dump(mode="json", exclude_unset=True), allow_duplicate]
    if purchases_service.ledger.answered(RECORD, sent, request_id) is None:  # else its collections may be gone by now
        data = _validated(data)
    with audit.batch("Record purchase order"):
        order, done = purchases_service.record_order(data, source="api", allow_duplicate=allow_duplicate, request_id=request_id, payload=sent)
        points = [] if done.replayed else price_points(order)
        if points:
            pricing_service.history.add_points(points, summary="Purchase prices")
    return {**order.public(), **change_fields(done)}


@router.post("/purchases", status_code=status.HTTP_201_CREATED)
async def create_purchase(data: PurchaseOrderRequest, allow_duplicate: bool = False, key: Optional[str] = IdempotencyKey) -> Dict[str, Any]:
    """Record an order. 409 if the platform's order id was already recorded (``allow_duplicate`` overrides).
    Undo it with ``POST /undo`` and the ``operation_id`` of the answer."""
    try:
        return await _call(_create, data, allow_duplicate, key)
    except DuplicateOrderError as error:
        raise _duplicate(error) from None
    except PriceValidationError as error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(error)) from None


@router.put("/purchases/{order_id}")
async def update_purchase(order_id: str, data: PurchaseOrderRequest) -> Dict[str, Any]:
    """Replace an order. One that has items, ``shipping``, ``fees`` or an entered ``total`` needs them again;
    ``[]``, 0 and, for the total, null take them off."""
    try:
        now = await _call(purchases_service.get_order, order_id)
        if "items" not in data.model_fields_set and now.items:
            raise HTTPException(status_code=422, detail="Nothing was saved. Send the items of the order too; [] takes them all off")
        for name in ("shipping", "fees"):
            if name not in data.model_fields_set and getattr(now, name):
                raise HTTPException(status_code=422, detail=f"Nothing was saved. Send the {name} of the order too; 0 takes it off")
        if "total" not in data.model_fields_set and now.total is not None:  # 0 is an entered total, too
            raise HTTPException(status_code=422, detail="Nothing was saved. Send the total of the order too; null takes it off")
        return (await _call(purchases_service.update_order, order_id, await _call(_validated, data, order_id))).public()
    except KeyError:
        raise _not_found(order_id) from None
    except DuplicateOrderError as error:
        raise _duplicate(error) from None


def _delete(order_id: str, remove_cards: bool, release_sales: bool, restore_prices: bool, key: Optional[str]) -> Dict[str, Any]:
    try:
        return delete_order_with_cards(purchases_service, order_id, remove_cards=remove_cards, history=pricing_service.history, request_id=key,
                                       release_sales=release_sales, restore_prices=restore_prices)
    except KeyError:
        raise _not_found(order_id) from None


class PurchaseDeleted(ChangeOut):
    deleted: str = Field(description="Id of the order")
    cards_removed: Dict[str, int] = Field(description="Copies per collection file")
    kept_cards: bool
    price_points_removed: int
    prices_restored: int = Field(description="Copies that cost again what they cost before the import")
    prices_kept: int = Field(description="Copies that were there before the import and keep the price it gave them")


@router.delete("/purchases/{order_id}", response_model=PurchaseDeleted)
async def delete_purchase(order_id: str, remove_cards: bool = Query(..., description="Also remove what came with the order: its cards from their collections, its sealed products"),
                          release_sales: bool = Query(False, description="Also if copies were sold or lost: those sales stay, their cost becomes "
                                                                         "unknown, and losses reported for this order go. Default: 409"),
                          restore_prices: bool = Query(False, description="Also take back the price and day that its import gave to copies which were there before. "
                                                                          "One that was changed since stays; `warnings` names it"),
                          key: Optional[str] = IdempotencyKey) -> Dict[str, Any]:
    """Delete an order. ``remove_cards`` is required: true removes the cards it added, false keeps them,
    and its sealed products stay on the shelf at an unknown cost. Only copies that are
    certainly of this order are removed; ``warnings`` names the others. ``POST /undo`` with the ``operation_id`` of the answer
    brings back all of it: order, cards and price points."""
    return await guarded(_delete, order_id, remove_cards, release_sales, restore_prices, key)
