"""Sealed products: what they contain, how many are in stock, in which state, at what cost.

Contents are never guessed. A value comes from the catalog, from the owner (entered once,
then remembered) or follows from the product type (a booster pack is one pack); ``origin``
says which. The stock is not a counter of its own: it is read from the ledger's lots, so
it cannot disagree with purchases, openings and sales.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Mapping, Optional, Protocol, Set

from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator, model_validator

from src.services.ledger.model import ItemRef, Transaction, Valuation
from src.services.ledger.money import portion
from src.services.ledger.service import (
    Amount, ConflictError, Draft, LedgerService, LineInput, NotFoundError, Outcome, TransactionInput, ledger_service,
    new_id,
)
from src.services.sealed import prices
from src.services.sealed.yugioh import GAME, check_language, set_prefix

ProductType = Literal["booster_box", "booster_pack", "case", "structure_deck", "starter_deck", "tin",
                      "special_edition", "bundle", "other"]
DECK_TYPES = ("structure_deck", "starter_deck")
CONTENT_FIELDS = ("set_codes", "packs_per_box", "cards_per_pack", "boxes_per_case", "contains_product_id",
                  "fixed_count", "fixed_cards")


class FixedCard(BaseModel):
    """A card every copy of the product contains (structure deck list, promo)."""

    model_config = ConfigDict(extra="forbid")

    item: ItemRef
    quantity: int = Field(1, ge=1, le=100)


def type_from_text(text: str) -> str:
    """What kind of product a name or heading most likely means."""
    text = text.lower()
    for pattern, kind in ((r"\bcase", "case"), (r"structure deck", "structure_deck"), (r"starter deck", "starter_deck"),
                          (r"\btin", "tin"), (r"special edition", "special_edition"), (r"bundle", "bundle"),
                          (r"booster box|display|boosterbox", "booster_box"), (r"booster", "booster_pack")):
        if re.search(pattern, text):
            return kind
    return "other"


class ProductInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    type: ProductType
    set_codes: List[str] = Field(default_factory=list, max_length=60, description="Prefixes such as AMDE")
    packs_per_box: Optional[int] = Field(None, ge=0, le=1000, description="Packs in one product")
    cards_per_pack: Optional[int] = Field(None, ge=1, le=1000)
    boxes_per_case: Optional[int] = Field(None, ge=1, le=1000)
    contains_product_id: Optional[str] = Field(None, description="For a case: the product inside")
    fixed_count: Optional[int] = Field(None, ge=0, le=1000, description="Cards every copy contains besides packs")
    fixed_cards: List[FixedCard] = Field(default_factory=list, max_length=500)
    external_ids: Dict[str, str] = Field(default_factory=dict)
    note: str = Field("", max_length=2000)
    stored_in: Optional[str] = Field(None, max_length=200, description="Where the copies are, in the owner's words. In a change, null keeps what was said")

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name must not be empty")
        return " ".join(value.split())

    @field_validator("set_codes")
    @classmethod
    def _sets(cls, value: List[str]) -> List[str]:
        return list(dict.fromkeys(set_prefix(code) for code in value if code.strip()))


def _optional(info: Any) -> Any:
    info = copy.copy(info)
    info.default, info.default_factory = None, None
    return info


class _Patch(BaseModel):
    """Only the fields that change; null empties one."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _needed(self) -> "_Patch":
        empty = [name for name in ("name", "type") if name in self.model_fields_set and getattr(self, name) is None]
        if empty:
            raise ValueError(f"{empty[0]} must not be empty")
        return self


ProductPatch = create_model("ProductPatch", __base__=_Patch, **{  # type: ignore[call-overload]
    name: (Optional[info.annotation], _optional(info)) for name, info in ProductInput.model_fields.items()})


class SealedProduct(ProductInput):
    id: str
    origin: Dict[str, str] = Field(default_factory=dict)
    picture: Optional[str] = Field(None, description="File of the own picture, `GET /sealed/products/{id}/image`. Null: none; changed only there")

    @property
    def fixed_total(self) -> Optional[int]:
        return sum(card.quantity for card in self.fixed_cards) if self.fixed_cards else self.fixed_count

    def missing_values(self) -> List[str]:
        """What must be known before a copy can be opened and counted properly."""
        if self.type == "case":
            return [name for name in ("boxes_per_case", "contains_product_id") if getattr(self, name) is None]
        needs = []
        if not self.set_codes and not (self.fixed_cards and self.packs_per_box == 0):
            needs.append("set_codes")
        if self.packs_per_box is None:
            needs.append("packs_per_box")
        if self.cards_per_pack is None and self.packs_per_box != 0:
            needs.append("cards_per_pack")
        if self.fixed_total is None:
            needs.append("fixed_count")
        return needs

    def item(self, language: Optional[str] = None) -> ItemRef:
        return ItemRef(kind="sealed", game=GAME, key=self.id, label=self.name,
                       facets={"language": language} if language else {}, info={"name": self.name, "type": self.type})


def revision_of(product: SealedProduct) -> str:
    """Names what a person can change about a product. The same contents have the same revision."""
    said = product.model_dump(mode="json", exclude={"id", "origin", "picture"})
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()[:16]


class ProductChanged(ConflictError):
    """Someone else changed the product since: what the caller had ``seen`` (None if that is not known) and what it is ``now``."""

    def __init__(self, seen: Optional[SealedProduct], now: SealedProduct) -> None:
        super().__init__(f"{now.name} was changed meanwhile; look at it again", now.id)
        self.seen, self.now = seen, now


class SealedCatalog(Protocol):
    """Where known product details come from (package B fills this)."""

    def details(self, data: ProductInput) -> Dict[str, Any]:
        """Known content fields for this product; empty when the catalog does not know it."""


class NoCatalog:
    def details(self, data: ProductInput) -> Dict[str, Any]:
        return {}


@dataclass
class Stock:
    product: SealedProduct
    sealed: int = 0
    expected: int = 0  # ordered, not confirmed as received: not in ``sealed`` and not in the costs below
    opening: int = 0
    opened: int = 0
    sold: int = 0
    gone: int = 0  # missing, lost, given away, ...
    known_cost: Optional[int] = 0  # of the sealed copies whose cost is known; None: there are copies, but none with a known cost
    unknown_cost_copies: int = 0
    lots: List[Any] = field(default_factory=list)
    price: Optional[Valuation] = None


def closed_quote(products: Mapping[str, SealedProduct], item: ItemRef, day: str) -> Valuation:
    """What a closed product is worth. A loose pack without a price of its own counts as its share of the product it is from."""
    own, pack = prices.price_adapter.quote(item, day), products.get(item.key) if item.kind == "sealed" else None
    if own.amount is not None or pack is None or pack.type != "booster_pack":
        return own
    boxes = [p for p in products.values() if p.contains_product_id == pack.id and p.packs_per_box and p.type != "case"]
    for box in sorted(boxes, key=lambda p: (p.name.lower(), p.id)):
        whole = prices.price_adapter.quote(box.item(item.facets.get("language")), day)
        if whole.amount is not None:
            share = {name: None if getattr(whole, name) is None else portion(getattr(whole, name), box.packs_per_box, 0, 1) for name in ("amount", "low", "high")}
            return whole.model_copy(update={**share, "confidence": "low", "notes": [*whole.notes, f"A share of the price of {box.name}."]})
    return own


def _with_items(data: ProductInput, draft: Draft) -> ProductInput:
    from src.services.sealed.items import complete_item

    return data.model_copy(update={"fixed_cards": [
        one.model_copy(update={"item": complete_item(one.item, draft)}) for one in data.fixed_cards]}) if data.fixed_cards else data


class ProductService:
    def __init__(self, ledger: LedgerService, catalog: Optional[SealedCatalog] = None) -> None:
        self.ledger = ledger
        self.catalog: SealedCatalog = catalog or NoCatalog()
        ledger.add_guard(self._keep_used_products)

    @staticmethod
    def _keep_used_products(draft: Draft) -> None:
        """No product disappears, by deleting or by undo, while something still refers to it."""
        for (kind, product_id), value in draft.changes.items():
            if kind != "product" or value is not None:
                continue
            for lot in draft.book().lots.values():
                if lot.item.kind == "sealed" and lot.item.key == product_id:
                    raise ConflictError(f"{lot.item.label} has purchases or openings; remove those first")
            for other in draft.all("product", SealedProduct).values():
                if other.contains_product_id == product_id:
                    raise ConflictError(f"{other.name} contains this product", other.id)

    # ------------------------------------------------------------------ definitions
    def complete(self, data: ProductInput, old: Optional[SealedProduct] = None) -> SealedProduct:
        """Fill gaps from the catalog and from what the type itself says, and note the origin."""
        values = data.model_dump()
        origin = {}
        known = self.catalog.details(data)
        by_type: Dict[str, Any] = {}
        if data.type == "booster_pack":
            by_type["packs_per_box"] = 1
        if data.type in ("booster_box", "booster_pack"):
            by_type["fixed_count"] = 0
        if data.type in DECK_TYPES:
            by_type["packs_per_box"] = 0
        for name in CONTENT_FIELDS:
            if values[name] not in (None, []):
                same = old is not None and getattr(old, name) == getattr(data, name)
                origin[name] = old.origin.get(name, "owner") if same else "owner"
            elif known.get(name) not in (None, []):
                values[name], origin[name] = known[name], "catalog"
            elif name in by_type:
                values[name], origin[name] = by_type[name], "product type"
        return SealedProduct(**values, id=old.id if old else new_id("sp-"), origin=origin, picture=old.picture if old else None)

    def _check(self, draft: Draft, product: SealedProduct) -> None:
        for other in draft.all("product", SealedProduct).values():
            if other.id != product.id and (other.name.lower(), other.type) == (product.name.lower(), product.type):
                raise ConflictError(f"{product.name} already exists", other.id)
        if product.contains_product_id is not None:
            seen, current = {product.id}, product.contains_product_id
            while current is not None:
                if current in seen:
                    raise ConflictError("a product cannot contain itself")
                seen.add(current)
                current = draft.get("product", current, SealedProduct).contains_product_id

    def create(self, data: ProductInput, *, request_id: Optional[str] = None) -> Outcome:
        def change(draft: Draft) -> Dict[str, Any]:
            product = self.complete(_with_items(data, draft))
            self._check(draft, product)
            draft.put("product", product.id, product)
            return {"id": product.id}

        return self.ledger.run("create product", change, summary=f"Added product {data.name}", request_id=request_id,
                               payload=data, entity="sealed_product", action="create")

    def update(self, product_id: str, data: ProductInput, *, revision: Optional[str] = None,
               request_id: Optional[str] = None) -> Outcome:
        """Change a product. Openings keep the contents they were started with.

        With the ``revision`` that was looked at, a change made elsewhere since is not overwritten."""
        def change(draft: Draft) -> Dict[str, Any]:
            now = draft.get("product", product_id, SealedProduct)
            product = self.complete(_with_items(data, draft), now)
            if data.stored_in is None:  # from a client that does not know the field; not in complete(), as null in a PATCH empties it
                product.stored_in = now.stored_in
            if revision not in (None, revision_of(now)) and revision_of(product) != revision_of(now):
                raise ProductChanged(self._earlier(product_id, revision), now)
            emptied = [name for name in ("set_codes", "fixed_cards") if getattr(now, name) and name not in data.model_fields_set]
            if emptied:  # a sender who does not know of a list must not empty it
                raise ValueError(f"Nothing was saved. Send the list {', '.join(emptied)} too; an empty list is sent as [] and empties it")
            self._check(draft, product)
            draft.put("product", product_id, product)
            return {"id": product_id}

        return self.ledger.run("update product", change, summary=f"Changed product {data.name}", request_id=request_id,
                               payload=[product_id, data] if revision is None else [product_id, data, revision], entity="sealed_product")

    def _earlier(self, product_id: str, revision: str) -> Optional[SealedProduct]:
        """The product as it was with that revision."""
        for op in reversed(self.ledger.journal.operations):
            raw = op.changes.get(("product", product_id))
            if raw is not None and revision_of(product := SealedProduct(**raw)) == revision:
                return product
        return None

    def patch(self, product_id: str, data: BaseModel, *, request_id: Optional[str] = None) -> Outcome:
        """Change only the fields that are set in ``data`` (:data:`ProductPatch`); the others stay as they are at that moment."""
        given = data.model_dump(exclude_unset=True)

        def change(draft: Draft) -> Dict[str, Any]:
            old = draft.get("product", product_id, SealedProduct)
            values = {name: getattr(old, name) for name in ProductInput.model_fields if given.get(name, 0) is not None}
            product = self.complete(_with_items(ProductInput(**{**values, **{k: v for k, v in given.items() if v is not None}}), draft), old)
            self._check(draft, product)
            draft.put("product", product_id, product)
            return {"id": product_id, "name": product.name}

        return self.ledger.run("change product", change, summary=lambda r: f"Changed product {r['name']}", request_id=request_id,
                               payload=[product_id, given], entity="sealed_product")

    def set_picture(self, product_id: str, file: Optional[str], *, content: Optional[str] = None, request_id: Optional[str] = None) -> Outcome:
        """Another own picture, or none. ``content`` names what is in the file: a repeated request brings it under a new name."""
        def change(draft: Draft) -> Dict[str, Any]:
            product = draft.get("product", product_id, SealedProduct)
            draft.put("product", product_id, product.model_copy(update={"picture": file}))
            return {"id": product_id, "name": product.name}

        return self.ledger.run("change picture", change, summary=lambda r: f"{'New picture' if file else 'No picture'} for {r['name']}",
                               request_id=request_id, payload=[product_id, content], entity="sealed_product")

    def pictures(self) -> Set[str]:
        """The files of all own pictures there are or were: an undo can bring each of them back."""
        with self.ledger.journal.lock:
            self.ledger.records("product", SealedProduct)  # reads what other processes added
            found = {raw.get("picture") for op in self.ledger.journal.operations for (kind, _), raw in op.changes.items() if kind == "product" and raw}
            return {name for name in found | {op.result.get("storage_picture") for op in self.ledger.journal.operations} if name}

    def delete(self, product_id: str, *, request_id: Optional[str] = None) -> Outcome:
        def change(draft: Draft) -> Dict[str, Any]:
            draft.get("product", product_id, SealedProduct)
            draft.remove("product", product_id)
            return {"id": product_id}

        return self.ledger.run("delete product", change, summary=f"Removed product {product_id}",
                               request_id=request_id, payload=product_id, entity="sealed_product", action="delete")

    def get(self, product_id: str) -> SealedProduct:
        product = self.ledger.records("product", SealedProduct).get(product_id)
        if product is None:
            raise NotFoundError(f"product {product_id} not found")
        return product

    # ------------------------------------------------------------------ stock
    def add_stock(self, product_id: str, quantity: int, date: str, *, total: Optional[Amount] = None,
                  currency: str = "EUR", fx_rate: Optional[Amount] = None, language: Optional[str] = None,
                  counterparty: str = "", note: str = "", request_id: Optional[str] = None) -> Outcome:
        """Copies the owner has. With a price it is a purchase, without one the cost stays unknown."""
        line = LineInput(item=self.get(product_id).item(check_language(language)), quantity=quantity, amount=total,
                         reason=None if total is not None else "opening_balance")
        return self.ledger.record(TransactionInput(
            type="buy" if total is not None else "adjust", date=date, currency=currency, fx_rate=fx_rate,
            lines=[line], counterparty=counterparty, note=note), request_id=request_id)

    def stock(self, *, with_prices: bool = True, day: Optional[str] = None) -> List[Stock]:
        with self.ledger.journal.lock:  # one consistent state
            products = self.ledger.records("product", SealedProduct)
            book = self.ledger.book()
            transactions = self.ledger.records("tx", Transaction)
        rows = {product_id: Stock(product) for product_id, product in products.items()}
        for lot in book.lots.values():
            row = rows.get(lot.item.key) if lot.item.kind == "sealed" else None
            if row is None:
                continue
            row.sealed += lot.on_hand
            row.expected += lot.expected
            if lot.remaining:
                row.lots.append(lot)
                if lot.on_hand_cost is None:
                    row.unknown_cost_copies += lot.on_hand
                else:
                    row.known_cost += lot.on_hand_cost
        for move in book.movements:
            row = rows.get(move.item.key) if move.item.kind == "sealed" else None
            if row is not None:
                if move.type == "sell":
                    row.sold += move.quantity
                else:
                    row.gone += move.quantity
        for tx in transactions.values():
            row = rows.get(tx.lines[0].item.key) if tx.type == "open" else None
            if row is not None:
                if tx.open.finished:
                    row.opened += 1
                else:
                    row.opening += 1
        for row in rows.values():
            if row.unknown_cost_copies and all(lot.on_hand_cost is None for lot in row.lots if lot.on_hand):
                row.known_cost = None
        if with_prices and day:
            for row in rows.values():
                row.price = closed_quote(products, row.product.item(), day)
        return sorted(rows.values(), key=lambda r: r.product.name.lower())


product_service = ProductService(ledger_service)
