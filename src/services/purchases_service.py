"""Purchases and orders ledger (#573).

Storage: ``data/purchases/purchases.json`` (``schema_version`` 1) holding every
order keyed by id; optional order PDFs live in ``data/purchases/attachments/``.
Order items reference collection entries by collection file + variant +
condition/language/edition, so a variant's purchase history and cost basis are
read from the ledger without changing the collection format.

Every change is recorded in the audit history (entity type ``purchase``).
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import threading
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field, field_validator, model_validator

from src.core.audit import audit
from src.core.models import CollectionEntry
from src.core.utils import LANGUAGE_COUNTRY_MAP
from src.core.file_locks import lock_for

SCHEMA_VERSION = 1
PURCHASES_DIR = os.path.join("data", "purchases")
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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def order_fingerprint(platform: str, seller: Optional[str], order_date: Optional[str], items: List[PurchaseItem]) -> str:
    """Stable hash of an order's content, for duplicate detection without an order id."""
    rows = sorted(
        f"{i.card_id}|{i.variant_id}|{i.product_name}|{i.quantity}|{i.unit_price:.2f}|{i.condition}|{i.language}|{i.first_edition}"
        for i in items
    )
    raw = json.dumps([platform, (seller or "").lower(), order_date, rows])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _content_mark(raw: Dict[str, Any]) -> str:
    return order_fingerprint(raw.get("platform") or "other", raw.get("seller"), raw.get("order_date"),
                             [PurchaseItem(**item) for item in raw.get("items") or []])


def fingerprinted(doc: Dict[str, Any]) -> List[str]:
    """The orders whose stored fingerprint is that of their present content."""
    return [oid for oid, raw in doc["orders"].items() if raw.get("import_fingerprint") and raw["import_fingerprint"] == _content_mark(raw)]


def renew_fingerprints(doc: Dict[str, Any], order_ids: Iterable[str]) -> None:
    """After the printings in them got other names: the same order is still recognised when it is imported again."""
    for oid in order_ids:
        doc["orders"][oid]["import_fingerprint"] = _content_mark(doc["orders"][oid])


class PurchasesService:
    def __init__(self, directory: str = PURCHASES_DIR) -> None:
        self.directory = directory
        self._lock = threading.RLock()

    @property
    def path(self) -> str:
        return os.path.join(self.directory, "purchases.json")

    @property
    def attachments_dir(self) -> str:
        return os.path.join(self.directory, "attachments")

    # ---------------------------------------------------------------- storage
    def _read(self) -> Dict[str, Any]:
        if not os.path.exists(self.path):
            return {"schema_version": SCHEMA_VERSION, "orders": {}}
        with open(self.path, "r", encoding="utf-8") as handle:
            doc = json.load(handle)
        if not isinstance(doc, dict) or not isinstance(doc.get("orders"), dict):
            raise ValueError(f"{self.path} is not a purchases file")
        return doc

    def _write(self, doc: Dict[str, Any]) -> None:
        os.makedirs(self.directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".openyugi-purchases-", suffix=".tmp", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, ensure_ascii=False, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def _orders(self) -> Dict[str, PurchaseOrder]:
        return {oid: PurchaseOrder(**raw) for oid, raw in self._read()["orders"].items()}

    @staticmethod
    def _summary_view(order: PurchaseOrder) -> Dict[str, Any]:
        data = order.public()
        data["items"] = len(order.items)
        return data

    # ---------------------------------------------------------------- reading
    def list_orders(self, *, platform: Optional[str] = None, seller: Optional[str] = None,
                    since: Optional[str] = None, until: Optional[str] = None,
                    card_id: Optional[int] = None, query: Optional[str] = None) -> List[PurchaseOrder]:
        with self._lock:
            orders = list(self._orders().values())
        out = []
        q = (query or "").strip().lower()
        for order in orders:
            if platform and order.platform != platform:
                continue
            if seller and seller.lower() not in (order.seller or "").lower():
                continue
            if since and (order.order_date or "") < since:
                continue
            if until and (order.order_date or "9999") > until:
                continue
            if card_id is not None and not any(i.card_id == card_id for i in order.items):
                continue
            if q and not (q in (order.seller or "").lower() or q in (order.external_order_id or "").lower()
                          or q in order.notes.lower() or any(q in i.card_name.lower() or q in (i.product_name or "").lower()
                                                             for i in order.items)):
                continue
            out.append(order)
        out.sort(key=lambda o: (o.order_date or "", o.created_at), reverse=True)
        return out

    def get_order(self, order_id: str) -> PurchaseOrder:
        with self._lock:
            orders = self._orders()
        if order_id not in orders:
            raise KeyError(order_id)
        return orders[order_id]

    def find_duplicate(self, platform: str, external_order_id: Optional[str],
                       fingerprint: Optional[str] = None, *, exclude_id: Optional[str] = None) -> Optional[PurchaseOrder]:
        with self._lock:
            orders = self._orders()
        for order in orders.values():
            if order.id == exclude_id or order.platform != platform or order.status == "undone":
                continue
            if external_order_id and order.external_order_id and order.external_order_id.strip() == external_order_id.strip():
                return order
            if fingerprint and order.import_fingerprint == fingerprint:
                return order
        return None

    def purchases_for_variant(self, card_id: int, variant_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every purchase of a card (or one printing), newest first, with its order context."""
        rows = []
        for order in self.list_orders(card_id=card_id):
            if order.status == "undone":
                continue
            for item in order.items:
                if item.card_id != card_id or (variant_id and item.variant_id != variant_id):
                    continue
                rows.append({
                    "order_id": order.id, "platform": order.platform, "seller": order.seller,
                    "external_order_id": order.external_order_id, "order_date": order.order_date,
                    "currency": order.currency, **item.model_dump(mode="json"),
                })
        return rows

    def cost_basis(self, card_id: int, variant_id: Optional[str] = None) -> Dict[str, Dict[str, float]]:
        """``{currency: {"quantity", "cost", "average"}}`` over all purchases (shipping not allocated)."""
        out: Dict[str, Dict[str, float]] = {}
        for row in self.purchases_for_variant(card_id, variant_id):
            bucket = out.setdefault(row["currency"], {"quantity": 0, "cost": 0.0, "average": 0.0})
            bucket["quantity"] += row["quantity"]
            bucket["cost"] = round(bucket["cost"] + row["quantity"] * row["unit_price"], 2)
        for bucket in out.values():
            bucket["average"] = round(bucket["cost"] / bucket["quantity"], 4) if bucket["quantity"] else 0.0
        return out

    def spend_summary(self, *, since: Optional[str] = None, until: Optional[str] = None,
                      platform: Optional[str] = None) -> Dict[str, Any]:
        """Totals per currency and per month (``YYYY-MM``) for the matching orders."""
        orders = self.list_orders(since=since, until=until, platform=platform)
        per_currency: Dict[str, Dict[str, float]] = {}
        per_month: Dict[str, Dict[str, float]] = {}
        orders = [o for o in orders if o.status != "undone"]  # undone imports are not spend
        for order in orders:
            total = order.total if order.total is not None else order.computed_total()
            bucket = per_currency.setdefault(order.currency, {"orders": 0, "items": 0, "total": 0.0, "shipping": 0.0, "fees": 0.0})
            bucket["orders"] += 1
            bucket["items"] += sum(i.quantity for i in order.items)
            bucket["total"] = round(bucket["total"] + total, 2)
            bucket["shipping"] = round(bucket["shipping"] + order.shipping, 2)
            bucket["fees"] = round(bucket["fees"] + order.fees, 2)
            month = (order.order_date or "unknown")[:7]
            month_bucket = per_month.setdefault(month, {})
            month_bucket[order.currency] = round(month_bucket.get(order.currency, 0.0) + total, 2)
        return {"orders": len(orders), "per_currency": per_currency,
                "per_month": dict(sorted(per_month.items(), reverse=True))}

    # ---------------------------------------------------------------- writing
    def create_order(self, data: PurchaseOrderInput, *, source: str = "manual",
                     import_fingerprint: Optional[str] = None, allow_duplicate: bool = False) -> PurchaseOrder:
        with self._lock, lock_for(self.path):
            duplicate = None if allow_duplicate else self.find_duplicate(
                data.platform, data.external_order_id, import_fingerprint)
            if duplicate is not None:
                raise DuplicateOrderError(duplicate.id)
            now = _now()
            order = PurchaseOrder(**data.model_dump(), id=uuid.uuid4().hex[:12], source=source,
                                  import_fingerprint=import_fingerprint, created_at=now, updated_at=now)
            doc = self._read()
            doc["orders"][order.id] = order.model_dump(mode="json")
            self._write(doc)
            audit.record("purchase", order.id, "create", after=self._audit_view(order),
                         summary=f"Recorded {order.platform} order {order.external_order_id or order.id}")
        return order

    def update_order(self, order_id: str, data: PurchaseOrderInput) -> PurchaseOrder:
        with self._lock, lock_for(self.path):
            doc = self._read()
            if order_id not in doc["orders"]:
                raise KeyError(order_id)
            before = PurchaseOrder(**doc["orders"][order_id])
            duplicate = self.find_duplicate(data.platform, data.external_order_id, exclude_id=order_id)
            if duplicate is not None:
                raise DuplicateOrderError(duplicate.id)
            order = PurchaseOrder(**{**before.model_dump(), **data.model_dump(), "updated_at": _now()})
            doc["orders"][order_id] = order.model_dump(mode="json")
            self._write(doc)
            audit.record("purchase", order_id, "update", before=self._audit_view(before), after=self._audit_view(order),
                         summary=f"Updated order {order.external_order_id or order_id}")
        return order

    def mark_undone(self, order_id: str) -> PurchaseOrder:
        """Undo Import: keep the order for the record, but it no longer owns any cards."""
        with self._lock, lock_for(self.path):
            doc = self._read()
            if order_id not in doc["orders"]:
                raise KeyError(order_id)
            before = PurchaseOrder(**doc["orders"][order_id])
            order = before.model_copy(deep=True)
            order.status = "undone"
            for item in order.items:
                item.added_to_collection = False
            order.updated_at = _now()
            doc["orders"][order_id] = order.model_dump(mode="json")
            self._write(doc)
            audit.record("purchase", order_id, "update", before={"status": before.status},
                         after={"status": "undone"},
                         summary=f"Marked order {order.external_order_id or order_id} undone (import undone)")
        return order

    def delete_order(self, order_id: str) -> PurchaseOrder:
        """Remove the order from the ledger. Removing its cards is the caller's choice
        (see :func:`src.services.purchase_import.delete_order_with_cards`)."""
        with self._lock, lock_for(self.path):
            doc = self._read()
            if order_id not in doc["orders"]:
                raise KeyError(order_id)
            order = PurchaseOrder(**doc["orders"].pop(order_id))
            self._write(doc)
            audit.record("purchase", order_id, "delete", before=self._audit_view(order),
                         full_diff={"before": order.model_dump(mode="json"), "after": None},
                         summary=f"Deleted order {order.external_order_id or order_id}")
        return order

    def add_attachment(self, order_id: str, filename: str, content: bytes) -> PurchaseOrder:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(filename or "order.pdf"))[:80] or "order.pdf"
        if not safe.lower().endswith(".pdf"):
            raise ValueError("Only PDF attachments are supported")
        with self._lock, lock_for(self.path):
            doc = self._read()
            if order_id not in doc["orders"]:
                raise KeyError(order_id)
            os.makedirs(self.attachments_dir, exist_ok=True)
            stored = f"{order_id}-{safe}"
            with open(os.path.join(self.attachments_dir, stored), "wb") as handle:
                handle.write(content)
            order = PurchaseOrder(**doc["orders"][order_id])
            before = list(order.attachments)
            if stored not in order.attachments:
                order.attachments.append(stored)
            order.updated_at = _now()
            doc["orders"][order_id] = order.model_dump(mode="json")
            self._write(doc)
            audit.record("purchase", order_id, "update", before={"attachments": before},
                         after={"attachments": order.attachments}, summary=f"Attached {safe}")
        return order

    @staticmethod
    def _audit_view(order: PurchaseOrder) -> Dict[str, Any]:
        data = order.public()
        data["items"] = [
            f"{i.quantity}x {i.card_name or i.product_name} {i.set_code or ''} @ {i.unit_price:.2f}".strip()
            for i in order.items[:50]
        ]
        return copy.deepcopy(data)


purchases_service = PurchasesService()
