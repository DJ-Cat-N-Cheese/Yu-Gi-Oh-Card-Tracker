"""Purchases ledger API (#573): ``/api/v1/purchases``.

Reads need ``read``; creating, editing and deleting orders need ``write``.
Kept in its own router module (the collection API lives in ``routes.py``).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from src.api.auth import require_method_scope
from src.core.audit import audit
from src.core.persistence import persistence
from src.services.async_utils import io_bound
from src.services.price_history import PriceValidationError
from src.services.pricing_service import pricing_service
from src.services.purchase_import import delete_order_with_cards, price_points
from src.services.purchases_service import DuplicateOrderError, PurchaseOrderInput, purchases_service

router = APIRouter(prefix="/api/v1/purchases", tags=["purchases"], dependencies=[Depends(require_method_scope)])


def _not_found(order_id: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Order {order_id} not found")


def _duplicate(error: DuplicateOrderError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT,
                         detail={"message": "Order already recorded", "existing_id": error.existing_id})


@router.get("")
async def list_purchases(
    platform: Optional[str] = None, seller: Optional[str] = None, since: Optional[str] = None,
    until: Optional[str] = None, card_id: Optional[int] = None, q: Optional[str] = None,
) -> Dict[str, Any]:
    """Orders (newest first) with totals per currency for the same filters."""
    orders = await io_bound(purchases_service.list_orders, platform=platform, seller=seller, since=since,
                            until=until, card_id=card_id, query=q)
    summary = await io_bound(purchases_service.spend_summary, since=since, until=until, platform=platform)
    return {"orders": [o.public() for o in orders], "summary": summary}


@router.get("/summary")
async def spend_summary(since: Optional[str] = None, until: Optional[str] = None,
                        platform: Optional[str] = None) -> Dict[str, Any]:
    return await io_bound(purchases_service.spend_summary, since=since, until=until, platform=platform)


@router.get("/cards/{card_id}")
async def card_purchases(card_id: int, variant_id: Optional[str] = None) -> Dict[str, Any]:
    """Purchase history and cost basis of a card or one printing."""
    rows = await io_bound(purchases_service.purchases_for_variant, card_id, variant_id)
    basis = await io_bound(purchases_service.cost_basis, card_id, variant_id)
    return {"purchases": rows, "cost_basis": basis}


@router.get("/{order_id}")
async def get_purchase(order_id: str) -> Dict[str, Any]:
    try:
        return (await io_bound(purchases_service.get_order, order_id)).public()
    except KeyError:
        raise _not_found(order_id) from None


def _create(data: PurchaseOrderInput, allow_duplicate: bool) -> Dict[str, Any]:
    with audit.batch("Record purchase order"):
        order = purchases_service.create_order(data, source="api", allow_duplicate=allow_duplicate)
        points = price_points(order)
        if points:
            pricing_service.history.add_points(points, summary="Purchase prices")
    return order.public()


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_purchase(data: PurchaseOrderInput, allow_duplicate: bool = False) -> Dict[str, Any]:
    """Record an order. 409 if the platform's order id was already recorded (``allow_duplicate`` overrides)."""
    try:
        return await io_bound(_create, data, allow_duplicate)
    except DuplicateOrderError as error:
        raise _duplicate(error) from None
    except PriceValidationError as error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(error)) from None


@router.put("/{order_id}")
async def update_purchase(order_id: str, data: PurchaseOrderInput) -> Dict[str, Any]:
    try:
        return (await io_bound(purchases_service.update_order, order_id, data)).public()
    except KeyError:
        raise _not_found(order_id) from None
    except DuplicateOrderError as error:
        raise _duplicate(error) from None


def _delete(order_id: str, remove_cards: bool) -> Dict[str, Any]:
    operation = "Delete purchase order and its cards" if remove_cards else "Delete purchase order, keep cards"
    with audit.batch(operation):
        return delete_order_with_cards(purchases_service, persistence, order_id, remove_cards=remove_cards)


@router.delete("/{order_id}")
async def delete_purchase(order_id: str, remove_cards: bool = Query(..., description="Also remove the order's cards from their collections")) -> Dict[str, Any]:
    """Delete an order. ``remove_cards`` is required: true removes the cards it added, false keeps them."""
    try:
        return await io_bound(_delete, order_id, remove_cards)
    except KeyError:
        raise _not_found(order_id) from None
