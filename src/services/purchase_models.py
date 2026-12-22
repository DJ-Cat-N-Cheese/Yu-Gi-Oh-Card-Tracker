"""Purchase orders in the form of ``/api/v1/purchases`` (#573)."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from src.core.models import CollectionEntry
from src.core.utils import LANGUAGE_COUNTRY_MAP

PLATFORMS = ("cardmarket", "tcgplayer", "local-store", "trade", "other")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
CONDITIONS = tuple(CollectionEntry.model_fields["condition"].annotation.__args__)


class DuplicateOrderError(ValueError):
    """The order was already recorded; ``existing_id`` names it."""

    def __init__(self, existing_id: str, message: str = "") -> None:
        super().__init__(message or f"Order already recorded as {existing_id}")
        self.existing_id = existing_id


class PurchaseItem(BaseModel):
    kind: Literal["card", "sealed"] = "card"
    card_id: Optional[int] = None
    variant_id: Optional[str] = None
    card_name: str = ""
    set_code: Optional[str] = None
    rarity: Optional[str] = None
    image_id: Optional[int] = None
    product_name: Optional[str] = None
    quantity: int = Field(1, ge=1, le=100000)
    unit_price: float = Field(0.0, ge=0, le=1_000_000)
    condition: Optional[str] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None
    # Link to the collection entry this item belongs to (None: not linked).
    collection: Optional[str] = None
    # False when the order was linked to cards already in the collection (backfill):
    # deleting the order with its cards never removes those.
    added_to_collection: bool = True
    storage_location: Optional[str] = None
    source_line: Optional[str] = None

    @field_validator("condition")
    @classmethod
    def _condition(cls, value: Optional[str]) -> Optional[str]:
        if value in (None, ""):
            return None
        if value not in CONDITIONS:
            raise ValueError(f"condition must be one of {', '.join(CONDITIONS)}")
        return value

    @field_validator("language")
    @classmethod
    def _language(cls, value: Optional[str]) -> Optional[str]:
        if value in (None, ""):
            return None
        code = value.strip().upper()
        if code not in LANGUAGE_COUNTRY_MAP:
            raise ValueError(f"language must be one of {', '.join(sorted(LANGUAGE_COUNTRY_MAP))}")
        return code

    @model_validator(mode="after")
    def _check_kind(self) -> "PurchaseItem":
        if self.kind == "card" and self.card_id is None:
            raise ValueError("card items need card_id")
        if self.kind == "sealed" and not (self.product_name or "").strip():
            raise ValueError("sealed items need product_name")
        return self

    @property
    def line_total(self) -> float:
        return round(self.quantity * self.unit_price, 2)


class PurchaseOrderInput(BaseModel):
    """Fields a caller may set on an order (create and full update)."""

    platform: Literal["cardmarket", "tcgplayer", "local-store", "trade", "other"] = "other"
    external_order_id: Optional[str] = Field(None, max_length=120)
    seller: Optional[str] = Field(None, max_length=200)
    order_date: Optional[str] = None
    received_date: Optional[str] = None
    currency: str = "EUR"
    items: List[PurchaseItem] = Field(default_factory=list, max_length=5000)
    shipping: float = Field(0.0, ge=0, le=1_000_000)
    fees: float = Field(0.0, ge=0, le=1_000_000)
    total: Optional[float] = Field(None, ge=0, le=10_000_000)
    notes: str = Field("", max_length=5000)

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        value = (value or "").strip().upper()
        if not CURRENCY_RE.match(value):
            raise ValueError("currency must be a three-letter code such as EUR")
        return value

    @field_validator("order_date", "received_date")
    @classmethod
    def _date(cls, value: Optional[str]) -> Optional[str]:
        if value in (None, ""):
            return None
        try:
            return date.fromisoformat(str(value)[:10]).isoformat()
        except ValueError:
            raise ValueError("dates must be YYYY-MM-DD") from None


class PurchaseOrder(PurchaseOrderInput):
    id: str
    source: str = "manual"
    # "undone": the import that recorded it was undone (Undo Import). Its cards are no
    # longer linked as added, and the duplicate guard ignores it so it can be re-imported.
    status: Literal["active", "undone"] = "active"
    attachments: List[str] = Field(default_factory=list)
    import_fingerprint: Optional[str] = None
    created_at: str
    updated_at: str

    @property
    def items_total(self) -> float:
        return round(sum(item.line_total for item in self.items), 2)

    def computed_total(self) -> float:
        return round(self.items_total + self.shipping + self.fees, 2)

    def public(self) -> Dict[str, Any]:
        data = self.model_dump(mode="json")
        data["items_total"] = self.items_total
        data["total"] = self.total if self.total is not None else self.computed_total()
        data["item_count"] = sum(item.quantity for item in self.items)
        return data


def order_fingerprint(platform: str, seller: Optional[str], order_date: Optional[str], items: List[PurchaseItem]) -> str:
    """Stable hash of an order's content, for duplicate detection without an order id."""
    rows = sorted(
        f"{i.card_id}|{i.variant_id}|{i.product_name}|{i.quantity}|{i.unit_price:.2f}|{i.condition}|{i.language}|{i.first_edition}"
        for i in items
    )
    raw = json.dumps([platform, (seller or "").lower(), order_date, rows])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
