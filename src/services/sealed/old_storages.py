"""Storages of the old type "Sealed Product" become products with stock. Offered, never done silently."""

from __future__ import annotations

import logging
from datetime import date as date_type
from typing import Annotated, Any, Dict, List, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from src.core.models import Collection, StorageDefinition
from src.core.persistence import CollectionFile
from src.services import operations as combined
from src.services.ledger.money import real_currency
from src.services.ledger.service import Amount, ConflictError, Draft, LineInput, NotFoundError, Outcome, TransactionInput
from src.services.operations import Parts
from src.services.sealed import products as sealed
from src.services.sealed.products import ProductInput, SealedProduct
from src.services.sealed.yugioh import check_language

logger = logging.getLogger(__name__)
OLD_TYPE = "Sealed Product"


class OldStorage(BaseModel):
    collection: str
    storage: str
    description: str = ""
    cards: int = Field(description="Cards that lie in it. If there are any, the storage stays, as a box")
    image_path: Optional[str] = Field(None, description="Its photo, which comes along to the product")
    proposal: ProductInput = Field(description="Made from name and set; to be checked by the owner")
    product_id: Optional[str] = Field(None, description="A product with this name and type that exists already")


class Conversion(BaseModel):
    """The storage says nothing about how many there are or what they cost, so the owner does."""

    model_config = ConfigDict(extra="forbid")

    collection: CollectionFile = Field(min_length=1, max_length=200)
    storage: str = Field(min_length=1, max_length=300)
    product_id: Optional[str] = Field(None, description="Either an existing product")
    new_product: Optional[ProductInput] = Field(None, description="or a new one")
    quantity: int = Field(ge=1, le=10_000, description="Sealed copies you have")
    date: Optional[str] = Field(None, description="When it was bought or counted, YYYY-MM-DD; default: today")
    total: Optional[Amount] = Field(None, description="Paid for all copies together; leave out if unknown")
    currency: Annotated[str, AfterValidator(real_currency)] = Field("EUR", pattern=r"^[A-Z]{3}$")
    fx_rate: Optional[Amount] = None
    language: Optional[str] = None

    @model_validator(mode="after")
    def _one_product(self) -> "Conversion":
        if (self.product_id is None) == (self.new_product is None):
            raise ValueError("send either product_id or new_product")
        return self


def _cards_in(collection: Collection, name: str) -> int:
    return sum(e.quantity for c in collection.cards for v in c.variants for e in v.entries if e.storage_location == name)


def _proposal(storage: StorageDefinition) -> ProductInput:
    name = storage.name.strip() or "Unnamed"
    return ProductInput(name=name[:200], type=sealed.type_from_text(name), set_codes=[storage.set_code] if storage.set_code else [])


def find() -> List[OldStorage]:
    store, products = combined.operations.store, sealed.product_service.ledger.records("product", SealedProduct).values()
    known = {(p.name.lower(), p.type): p.id for p in products}
    out = []
    for filename in store.list_collections():
        try:
            collection = store.load_collection(filename)
        except (OSError, ValueError):  # one damaged file must not hide the others
            logger.exception("Old storages of %s cannot be read", filename)
            continue
        for storage in collection.storage_definitions:
            if storage.type == OLD_TYPE:
                proposal = _proposal(storage)
                out.append(OldStorage(collection=filename, storage=storage.name, description=storage.description or "",
                                      cards=_cards_in(collection, storage.name), image_path=storage.image_path or None, proposal=proposal,
                                      product_id=known.get((proposal.name.lower(), proposal.type))))
    return out


class Kept(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection: CollectionFile = Field(min_length=1, max_length=200)
    storage: str = Field(min_length=1, max_length=300)


def _named(collection: Collection, filename: str, name: str) -> StorageDefinition:
    named = [s for s in collection.storage_definitions if s.name == name]
    if not named:
        raise NotFoundError(f"storage {name} not found")
    if len(named) > 1:
        raise ConflictError(f"{filename} has {len(named)} storages called {name}; rename them first")
    if named[0].type != OLD_TYPE:
        raise ConflictError(f"{name} is no storage of the type \"{OLD_TYPE}\" any more")
    return named[0]


def keep(data: Kept, *, request_id: Optional[str] = None) -> Outcome:
    """It is a storage and nothing else: a box from now on, so nobody is asked about it again."""
    def prepare(collection: Collection) -> Parts:
        _named(collection, data.collection, data.storage).type = "Box"
        return Parts(summary=f"{data.storage} stays a storage")

    done = combined.operations.run("keep storage", prepare, collection=data.collection, request_id=request_id, payload=data, uses_ledger=False)
    return Outcome(done.result, done.operation_id, done.replayed)


def convert(data: Conversion, *, request_id: Optional[str] = None) -> Outcome:
    """Product, stock and storage in one operation with one undo."""
    products = sealed.product_service
    ledger = combined.operations.ledger

    def prepare(collection: Collection) -> Parts:
        storage = _named(collection, data.collection, data.storage)
        cards, warnings = _cards_in(collection, storage.name), []
        if cards:
            storage.type = "Box"
            warnings.append(f"{storage.name} stays as a box, because {cards} {'card lies' if cards == 1 else 'cards lie'} in it.")
        else:
            collection.storage_definitions.remove(storage)
        photo = storage.image_path or None
        existing = None if data.new_product else products.get(data.product_id or "")
        if photo and existing and existing.picture not in (None, photo):
            warnings.append(f"{existing.name} keeps the picture it has; the photo of {storage.name} is not shown there.")
        name = data.new_product.name if data.new_product else existing.name

        def change(draft: Draft) -> Dict[str, Any]:
            if data.new_product is not None:
                product = products.complete(data.new_product)
                products._check(draft, product)
            else:
                product = draft.get("product", data.product_id or "", SealedProduct)
            if photo and product.picture is None:
                product = product.model_copy(update={"picture": photo})
            draft.put("product", product.id, product)
            tx = draft.put_transaction(ledger.prepare(draft, TransactionInput(
                note=(storage.description or "")[:5000],
                type="adjust" if data.total is None else "buy", date=data.date or date_type.today().isoformat(), currency=data.currency,
                fx_rate=data.fx_rate, lines=[LineInput(item=product.item(check_language(data.language)), quantity=data.quantity,
                                                       amount=data.total, reason="opening_balance" if data.total is None else None)])))
            return {"product_id": product.id, "transaction_id": tx.id, **({"storage_picture": photo} if photo else {})}

        summary = f"{storage.name} is now {data.quantity} x {name}, sealed"
        return Parts({"warnings": warnings} if warnings else {}, summary, lambda key: ledger.run(
            "convert storage", change, summary=summary, request_id=key, entity="sealed_product", action="create"),
            history=("sealed_product", "create"))

    done = combined.operations.run("convert storage", prepare, collection=data.collection, request_id=request_id, payload=data)
    return Outcome(done.result, done.operation_id, done.replayed)
