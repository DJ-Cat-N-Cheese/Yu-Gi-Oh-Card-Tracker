"""Sealed products API: ``/api/v1/sealed``. Contents, stock, state and price."""

from __future__ import annotations

from datetime import date as date_type
from typing import List, Optional

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field

from src.api import common
from src.api.ledger_common import IdempotencyKey, answer, call, change_fields, ledger_router
from src.api.ledger_views import (
    ChangeOut, FixedCardProposal, OpeningChangeOut, ProductChange, ProductList, ProductOut, RemovedOut, opening_out,
)
from src.api.routes_undo import guarded
from src.services.ledger.service import Amount, NotFoundError, Outcome
from src.services.sealed import old_storages, openings, products
from src.services.sealed.products import FixedCard, ProductInput, ProductPatch
from src.services.sealed.yugioh import CardInput, set_prefix

router = ledger_router("sealed")


def _rows(product_id: Optional[str] = None, with_prices: bool = True, *,
          service: Optional[products.ProductService] = None) -> List[ProductOut]:
    rows = (service or products.product_service).stock(day=date_type.today().isoformat(), with_prices=with_prices)
    return [ProductOut.of(row) for row in rows if product_id in (None, row.product.id)]


def _one(product_id: str, service: Optional[products.ProductService] = None) -> ProductOut:
    rows = _rows(product_id, service=service)
    if not rows:
        raise NotFoundError(f"product {product_id} not found")
    return rows[0]


async def _answer(outcome: Outcome, product_id: str) -> ProductOut:
    now = products.product_service
    return await answer(outcome, lambda ledger: _one(product_id, now if ledger is now.ledger else products.ProductService(ledger)))


@router.get("/sealed/products", response_model=ProductList)
async def list_products(prices: bool = True) -> ProductList:
    return ProductList(products=await call(_rows, None, prices))


@router.post("/sealed/products", response_model=ProductChange, status_code=201)
async def create_product(data: ProductInput, key: Optional[str] = IdempotencyKey) -> ProductChange:
    """Add a product. ``missing`` in the answer lists contents still to be entered."""
    outcome = await call(products.product_service.create, data, request_id=key)
    return ProductChange(**change_fields(outcome), product=await _answer(outcome, outcome.result["id"]))


@router.get("/sealed/products/{product_id}", response_model=ProductOut)
async def get_product(product_id: str) -> ProductOut:
    return await call(_one, product_id)


@router.put("/sealed/products/{product_id}", response_model=ProductChange)
async def update_product(
    product_id: str, data: ProductInput, revision: Optional[str] = Query(None, max_length=64, description=(
        "The revision you looked at; 409 `revision_changed` if the product changed since, with the product as it is now in `current` and as you saw it in `current.seen`")),
    key: Optional[str] = IdempotencyKey,
) -> ProductChange:
    """Replace a product's details. Openings keep the contents they were started with."""
    outcome = await call(products.product_service.update, product_id, data, revision=revision, request_id=key)
    return ProductChange(**change_fields(outcome), product=await _answer(outcome, product_id))


@router.patch("/sealed/products/{product_id}", response_model=ProductChange)
async def change_product(product_id: str, data: ProductPatch, key: Optional[str] = IdempotencyKey) -> ProductChange:  # type: ignore[valid-type]
    """Change only the given fields; null empties one. Openings keep the contents they were started with."""
    outcome = await call(products.product_service.patch, product_id, data, request_id=key)
    return ProductChange(**change_fields(outcome), product=await _answer(outcome, product_id))


@router.delete("/sealed/products/{product_id}", response_model=RemovedOut)
async def delete_product(product_id: str, key: Optional[str] = IdempotencyKey) -> RemovedOut:
    outcome = await call(products.product_service.delete, product_id, request_id=key)
    return RemovedOut(**change_fields(outcome), id=product_id)


class StockInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(ge=1, le=10_000)
    date: str = Field(description="When it was bought or first counted, YYYY-MM-DD")
    total: Optional[Amount] = Field(None, description="Paid for all copies together; leave out if unknown")
    currency: str = Field("EUR", pattern=r"^[A-Z]{3}$")
    fx_rate: Optional[Amount] = None
    language: Optional[str] = None
    counterparty: str = ""
    note: str = ""


class StockChange(ChangeOut):
    transaction_id: str
    product: ProductOut


class OldStorageList(BaseModel):
    storages: List[old_storages.OldStorage]


@router.get("/sealed/old-storages", response_model=OldStorageList)
async def list_old_storages() -> OldStorageList:
    """Storages of the old type "Sealed Product", with a product each could become. Changes nothing."""
    return OldStorageList(storages=await guarded(old_storages.find))


@router.post("/sealed/old-storages/convert", response_model=StockChange, status_code=201)
async def convert_old_storage(data: old_storages.Conversion, key: Optional[str] = IdempotencyKey) -> StockChange:
    """Turn one such storage into sealed stock: product, copies and storage in one operation with one undo."""
    outcome = await guarded(old_storages.convert, data, request_id=key)
    return StockChange(**change_fields(outcome), transaction_id=outcome.result["transaction_id"],
                       product=await _answer(outcome, outcome.result["product_id"]))


@router.post("/sealed/products/{product_id}/stock", response_model=StockChange, status_code=201)
async def add_stock(product_id: str, data: StockInput, key: Optional[str] = IdempotencyKey) -> StockChange:
    """Add copies. Purchases with shipping or several items go to ``POST /ledger/transactions``."""
    outcome = await call(products.product_service.add_stock, product_id, request_id=key, **data.model_dump())
    return StockChange(**change_fields(outcome), transaction_id=outcome.result["id"], product=await _answer(outcome, product_id))


class UnpackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lot_id: Optional[str] = None
    language: Optional[str] = None
    date: Optional[str] = None


@router.post("/sealed/products/{product_id}/unpack", response_model=OpeningChangeOut, status_code=201)
async def unpack_case(product_id: str, data: UnpackInput, key: Optional[str] = IdempotencyKey) -> OpeningChangeOut:
    """Turn one case into its sealed boxes, each with an equal share of the cost."""
    outcome = await call(openings.opening_service.unpack_case, product_id, request_id=key, **data.model_dump())
    view = await answer(outcome, lambda service: openings.OpeningService(service).view(outcome.result["id"]))
    return OpeningChangeOut(**change_fields(outcome), opening=opening_out(view, detail=True))


@router.get("/sealed/products/{product_id}/contents-proposal", response_model=FixedCardProposal)
async def propose_contents(product_id: str) -> FixedCardProposal:
    """The catalog's cards of the product's sets, as a list to check and save as ``fixed_cards``."""
    product = await call(products.product_service.get, product_id)
    cards = []
    for prefix in product.set_codes:
        for card in await common.ygo_service.get_set_cards(prefix):
            for printing in card.card_sets:
                if set_prefix(printing.set_code) == prefix and printing.variant_id:
                    cards.append((printing.set_code, FixedCard(quantity=1, item=CardInput(
                        card_id=card.id, variant_id=printing.variant_id, name=card.name, set_code=printing.set_code,
                        rarity=printing.set_rarity, image_id=printing.image_id).item())))
    cards.sort(key=lambda entry: entry[0])
    return FixedCardProposal(cards=[card for _, card in cards], listed=len(cards),
                             note="The catalog does not say how many copies a product holds or which rarity or "
                                  "artwork it has; check the quantities before saving.")
