"""Moving the orders of the old purchase list into the ledger: ``/api/v1/ledger/old-orders``."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.api.ledger_common import IdempotencyKey, call, change_fields, ledger_router
from src.services import purchases_service as purchases
from src.services import results_service as results
from src.services.ledger.money import format_amount
from src.services.purchase_orders import MovePlan, MoveRow

router = ledger_router("ledger")


class OldOrderOut(BaseModel):
    order_id: str
    platform: str
    number: Optional[str]
    seller: Optional[str]
    date: Optional[str]
    action: Literal["move", "note", "linked", "there"] = Field(description=(
        "`move`: becomes a purchase. `note`: kept without copies and cost. `linked`: the ledger has this order number; note, received date, "
        "attachments and the links to the collection are added to it. `there`: the ledger has it and nothing is added"))
    copies: int
    copies_without_price: int
    currency: str = Field(description="Of `old_total`")
    old_total: str = Field(description="What the old list says; 0.00 for an order whose import was undone")
    new_currency: str = Field(description="Of `new_total`; another one if the ledger has the order in another currency")
    new_total: str = Field(description="What counts in the ledger; 0.00 if that purchase is counted with another order of the list")
    difference: Optional[str] = Field(description="null: two currencies")
    reasons: List[str] = Field(description="What is unclear, in plain words")

    @classmethod
    def of(cls, row: MoveRow) -> "OldOrderOut":
        order, currency = row.order, row.order.currency
        difference = None if row.difference is None else format_amount(row.difference, currency)
        return cls(order_id=order.id, platform=order.platform, number=order.external_order_id, seller=order.seller, date=order.order_date,
                   action=row.action, copies=row.copies, copies_without_price=row.without_price, currency=currency,
                   old_total=format_amount(row.old_total, currency), new_total=format_amount(row.new_total, row.new_currency),
                   new_currency=row.new_currency, difference=difference, reasons=row.reasons)


class TotalsOut(BaseModel):
    currency: str
    old_total: str
    new_total: str
    difference: str


class NotOwnedOut(BaseModel):
    item: str
    label: str
    copies: int = Field(description="So many more copies are in the ledger than in the collections")


class OldOrdersOut(BaseModel):
    token: str = Field(description="Send it with `POST /ledger/old-orders/move`")
    already_moved: int
    orders: List[OldOrderOut] = Field(description="What would happen to each order, oldest first")
    unclear: List[OldOrderOut] = Field(description="Those of `orders` that have a reason to look at them. None of them needs an answer")
    totals: List[TotalsOut] = Field(description="Per currency, over all `orders`; each purchase of the ledger once")
    new_products: List[str] = Field(description="Sealed products that would be created")
    not_in_collection: List[NotOwnedOut] = Field(description=(
        "Cards of these orders of which the ledger would have more copies than the collections: sold, given away or entered twice"))

    @classmethod
    def of(cls, plan: MovePlan) -> "OldOrdersOut":
        rows = [OldOrderOut.of(row) for row in plan.rows]
        return cls(token=plan.token, already_moved=plan.moved_before, orders=rows, unclear=[row for row in rows if row.reasons],
                   totals=[TotalsOut(currency=c, old_total=format_amount(old, c), new_total=format_amount(new, c),
                                     difference=format_amount(new - old, c)) for c, (old, new) in sorted(plan.totals.items())],
                   new_products=plan.new_products,
                   not_in_collection=[NotOwnedOut(item=f"{n.item.kind}:{n.item.key}", label=n.item.label, copies=n.copies) for n in plan.not_owned])


class MoveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=200, description="From the preview the owner saw")


class Moved(BaseModel):
    operation_id: Optional[str] = Field(description="Undo it with `POST /undo`; null if there was nothing to move")
    replayed: bool
    warnings: List[str]
    orders: int
    notes: int
    copies: int


@router.get("/ledger/old-orders", response_model=OldOrdersOut)
async def preview_old_orders() -> OldOrdersOut:
    """Dry run: what moving the old orders into the ledger would do. Changes nothing."""
    return OldOrdersOut.of(await call(purchases.purchases_service.plan_move, results.results_service.owned_copies))


@router.post("/ledger/old-orders/move", response_model=Moved, status_code=201)
async def move_old_orders(data: MoveInput, key: Optional[str] = IdempotencyKey) -> Moved:
    """Move them all, in one operation with one undo. Safe to repeat: an order is never moved twice. The old file stays."""
    done = await call(purchases.purchases_service.move, data.token, results.results_service.owned_copies, request_id=key)
    return Moved(**change_fields(done), orders=done.result["orders"], notes=done.result["notes"], copies=done.result["copies"])
