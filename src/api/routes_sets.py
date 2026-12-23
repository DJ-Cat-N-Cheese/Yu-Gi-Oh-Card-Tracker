"""What belongs to a set besides its cards (``/api/v1``). The sets themselves are in ``routes_db``."""

from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import Query
from pydantic import BaseModel, Field

from src.api.common import make_router, not_found, ygo_service
from src.api.models_app import PriceState
from src.services import updates
from src.services.async_utils import io_bound
from src.services.catalog_sets import prefix_of
from src.services.sealed import shop_products
from src.services.sealed.products import ProductType

router = make_router("sets")


class SetProductPrice(BaseModel):
    amount: Optional[str] = Field(description="Of one piece; null: no price is known, never 0. With `offer_only` the cheapest offer")
    currency: Literal["EUR"] = "EUR"
    state: PriceState
    date: Optional[str] = Field(description="Day of the price")


class OwnSetProduct(BaseModel):
    id: str = Field(description="For `/sealed/products/{id}`")
    name: str
    copies: int = Field(description="Closed ones that are here or ordered")
    picture: Optional[str] = Field(description="File of the own picture, `GET /sealed/products/{id}/image`")


class SetProductOut(BaseModel):
    id: str = Field(description="`sealed:<id>` is the item for `/prices/history`")
    name: str
    type: ProductType
    price: SetProductPrice
    url: str = Field(description="Its page at Cardmarket")
    own: List[OwnSetProduct] = Field(description="The same product in the own list of sealed products, once per entry there, those with copies first")


class SetOfCode(BaseModel):
    id: str = Field(description="For `set_code`")
    name: str


class SetProducts(BaseModel):
    set: Optional[SetOfCode] = Field(description="The set these products are of. Null: no set has the given name")
    same_code: List[SetOfCode] = Field(description="Other sets with the same code. Their products are not here: ask with their id")
    ready: bool = Field(description="False: the updates have not worked it out yet")
    products: List[SetProductOut]


@router.get("/db/sets/{set_code}/products", response_model=SetProducts)
async def set_products(set_code: str, name: Optional[str] = Query(None, max_length=300, description=(
        "Name of the set, if `set_code` is only the code: several sets can share one. A name that is not known has no products"))) -> SetProducts:
    """The sealed products of a set, with the price of today. Only those that surely belong to it: some are left out."""
    entry = await ygo_service.get_set_info(set_code)
    if name is not None:
        ref = ygo_service.set_matcher().exact(set_code, name)
    elif entry is None:
        raise not_found("Set not found")
    else:
        ref = str(entry.get("id") or entry["code"])
    sets = [(str(one.get("code") or "").upper(), SetOfCode(id=str(one.get("id") or one["code"]), name=one["name"]))
            for one in await ygo_service.get_all_sets_info() if one.get("name")]
    taken = next(((code, one) for code, one in sets if one.id == ref), None)
    code = taken[0] if taken else prefix_of(set_code).upper()
    found = await io_bound(shop_products.of_set, updates.shown_prices, ref or "")
    return SetProducts(set=taken[1] if taken else None, same_code=[one for theirs, one in sets if theirs == code and one.id != ref],
                       ready=found is not None, products=[SetProductOut(
        id=one.id, name=one.name, type=one.type, url=one.url,
        price=SetProductPrice(amount=None if one.price.cents is None else f"{one.price.cents // 100}.{one.price.cents % 100:02d}",
                              state=one.price.state, date=one.price.date),
        own=[OwnSetProduct(id=mine.product.id, name=mine.product.name, copies=mine.sealed + mine.expected, picture=mine.product.picture)
             for mine in one.own]) for one in found or []])
