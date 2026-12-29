"""What an import draft stores. What it *means* (status, counts, totals) is computed in ``plan.py``."""

from __future__ import annotations

from datetime import date as date_type
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.services.exchange_rates import Rate, exchange_rates
from src.services.ledger.money import BASE_CURRENCY
from src.services.order_times import Moments
from src.services.sealed.products import ProductInput

RowKind = Literal["card", "sealed", "accessory", "storage", "unread"]
Mode = Literal["add", "replace", "subtract", "prices_only"]
ORDERS = ("cardmarket_order", "shop_order")


class _Stored(BaseModel):
    model_config = ConfigDict(extra="forbid")

MAX_ALTERNATIVES = 20  # printings kept with a row


class Printing(_Stored):
    """One printing of the catalog (or, for a backup, of the file) that a row can stand for."""

    card_id: int
    variant_id: str
    name: str = ""
    set_code: str
    set_name: str = ""
    rarity: str = ""
    image_id: Optional[int] = None
    in_catalog: bool = True  # False: the catalog may lack this rarity; a choice, never taken by itself


class Ordered(_Stored):
    """What had been ordered, if the seller sent something else than the document says."""

    kind: RowKind
    name: str = ""
    quantity: int
    unit_amount: Optional[int] = None
    language: Optional[str] = None
    condition: Optional[str] = None
    first_edition: bool = False
    printing: Optional[Printing] = None
    product_id: Optional[str] = None
    new_product: Optional[ProductInput] = None
    replaced: bool = False  # another card or product came; False: the same one, but in German for example


class OrderAmount(_Stored):
    """A tip, money that came back, or another amount of the whole order that the document does not name."""

    kind: Literal["tip", "refund", "other"]
    amount: int  # minor units of the order's currency; only ``other`` can be negative: it became cheaper
    date: Optional[str] = None  # None: the day of the order
    note: str = ""


class Place(_Stored):
    storage: Optional[str] = None  # None: in no storage
    position: Optional[str] = None  # the slot, "": without one. None: whatever the slot


class Row(_Stored):
    id: int
    kind: RowKind
    source_text: str
    section: str = ""
    name: str = ""
    quantity: int = 0
    language: Optional[str] = None
    condition: Optional[str] = None
    first_edition: bool = False
    storage: Optional[str] = None
    storage_position: Optional[str] = None  # the slot there
    scanned_at: Optional[str] = None
    unit_amount: Optional[int] = None  # in minor units of its currency
    market_amount: Optional[int] = None  # what the file says it is worth
    unit_currency: Optional[str] = None  # what is printed with it; None: that of the order
    market_currency: Optional[str] = None
    unit_exact: Optional[float] = None  # from our own files: averages have more digits than a price can have
    market_exact: Optional[float] = None
    priced_quantity: Optional[int] = None  # how many of the copies the price covers; None: all
    line: Optional[int] = None  # of a table
    purchase_date: Optional[str] = None
    comment: Optional[str] = None
    code: Optional[str] = None  # expansion code as printed on the document
    version_hint: Optional[str] = None
    printing: Optional[Printing] = None
    alternatives: List[Printing] = Field(default_factory=list)  # the first ones; all of them: ``printings_of``
    alternatives_total: int = 0
    problem: str = ""  # why no printing was chosen, or why the line could not be read
    notes: List[str] = Field(default_factory=list)  # what was assumed, converted or left open while reading
    product_id: Optional[str] = None
    new_product: Optional[ProductInput] = None
    excluded: bool = False
    # Of ``quantity`` copies, those that never arrived. Each copy counts by itself.
    missing: int = 0
    not_sent: int = 0
    cancelled: int = 0
    refunded: Optional[int] = None  # money back for this row, also for copies that were kept
    refunded_on: Optional[str] = None  # None: the day of the order
    place: Optional[List[Place]] = None  # which of the copies that have a price are meant: first those of the first place
    # Of the copies that came, how many are in the collection already: they get price and date, the others are added.
    there: Optional[int] = None  # None: as ``Options.mode`` says, all or none
    was: Optional[Ordered] = None
    added: bool = False  # by hand, because it came in addition; the document does not name it
    note: str = ""  # why it is different, was not sent or was added
    saved: Optional[str] = None  # the operation that saved it
    original: Dict[str, Any] = Field(default_factory=dict)  # values before the owner changed them

    @field_validator("place", mode="before")
    @classmethod
    def _places(cls, value: Any) -> Any:
        return [Place(storage=value or None)] if isinstance(value, str) else value  # drafts from before several could be named

    @property
    def lost(self) -> int:
        return self.missing + self.not_sent + self.cancelled

    @property
    def arrived(self) -> int:
        return self.quantity - self.lost

    def part(self, copies: int, after: int = 0) -> "Row":
        """The same row with only so many copies, all of which came. If its price covers only some, the part before (``after`` copies) has them first."""
        priced = None if self.priced_quantity is None else min(max(self.priced_quantity - after, 0), copies)
        return self.model_copy(update={"quantity": copies, "missing": 0, "not_sent": 0, "cancelled": 0, "priced_quantity": priced})

    @property
    def line_amount(self) -> Optional[int]:
        """What all copies cost; not known if only some of them have a price."""
        return None if self.unit_amount is None or self.priced < self.quantity else self.unit_amount * self.quantity

    @property
    def priced(self) -> int:
        return self.quantity if self.priced_quantity is None else min(self.priced_quantity, self.quantity)

    @property
    def ordered_amount(self) -> Optional[int]:
        """What the document says that these copies cost."""
        if self.added:
            return 0
        if self.was is not None:
            return None if self.was.unit_amount is None else self.was.unit_amount * self.was.quantity
        return self.line_amount


Kind = Literal["cardmarket_order", "shop_order", "card_list", "csv", "collection_backup", "scan_export"]


class Order(_Stored):
    """The purchase the rows belong to. Stated totals come from the document and are never changed."""

    platform: str = ""
    reference: Optional[str] = None
    seller: str = ""
    date: Optional[str] = None
    # When it was ordered, paid, sent and arrived, as far as the source says it, and the tracking code.
    moments: Moments = Field(default_factory=Moments)
    currency: str = "EUR"
    fx_rate: Optional[str] = None
    rates: Dict[str, str] = Field(default_factory=dict)  # of the other currencies among the rows
    missing_rates: Dict[str, str] = Field(default_factory=dict)  # entered only for prices whose day has no known rate
    shipping: int = 0
    fees: int = 0
    amounts: List[OrderAmount] = Field(default_factory=list)
    # Printed, but not readable for certain. "currency": of the prices that name none, while others name a foreign one.
    unclear: List[Literal["shipping", "fees", "currency"]] = Field(default_factory=list)
    stated_articles: Optional[int] = None
    stated_total: Optional[int] = None

    @property
    def other_costs(self) -> int:
        return sum(one.amount for one in self.amounts if one.kind != "refund")

    @property
    def came_back(self) -> int:
        return sum(one.amount for one in self.amounts if one.kind == "refund")

    def _for_all(self, currency: str) -> Optional[str]:
        return self.fx_rate if currency == self.currency else self.rates.get(currency)

    def typed(self, currency: str, day: Optional[str] = None) -> Optional[str]:
        """The rate somebody entered, if it counts on this day."""
        return self._for_all(currency) or (None if self.listed(currency, day) else self.missing_rates.get(currency))

    def listed(self, currency: str, day: Optional[str] = None) -> Optional[Rate]:
        """The rate of ``day``, else of the order's day, else of today, if nobody entered one for this order."""
        return None if self._for_all(currency) or currency == BASE_CURRENCY else exchange_rates.find(currency, day or self.date or date_type.today().isoformat())

    def rate(self, currency: Optional[str], day: Optional[str] = None) -> Optional[str]:
        """EUR for one unit; ``None``: not known."""
        currency = currency or self.currency
        if currency == BASE_CURRENCY:
            return "1"
        listed = self.listed(currency, day)
        return listed.eur if listed else self.typed(currency, day)


class Options(_Stored):
    mode: Mode = "add"
    collection: Optional[str] = None  # file name
    default_storage: Optional[str] = None
    missing_storages: Literal["create", "map", "unassigned", "stop"] = "create"
    storage_map: Dict[str, Optional[str]] = Field(default_factory=dict)
    overwrite_prices: bool = False
    record_purchase: bool = False
    without_prices: bool = False  # the owner knows that prices without an exchange rate stay empty
    again: bool = False  # an order that was saved before: its cards are added a second time all the same
    arrived: bool = True  # False: the order is still on its way; nothing goes into the collection yet


class Csv(_Stored):
    headers: List[str] = Field(default_factory=list)
    separator: str = ","
    preset: str = "custom"
    column_map: Dict[str, str] = Field(default_factory=dict)  # our field -> column of the file
    sample_rows: List[Dict[str, str]] = Field(default_factory=list)
    total_rows: int = 0


class Draft(_Stored):
    id: str
    revision: int = 1
    state: Literal["needs_columns", "ready", "committed"] = "ready"
    operation_id: Optional[str] = None  # what saved it, or its latest part
    kind: str  # cardmarket_order, shop_order, card_list, csv, collection_backup, scan_export
    filename: str = ""
    size: int = 0
    sha256: str = ""
    created_at: str = ""
    updated_at: str = ""
    request_id: Optional[str] = None
    options: Options = Field(default_factory=Options)
    order: Order = Field(default_factory=Order)
    csv: Optional[Csv] = None
    rows: List[Row] = Field(default_factory=list)
    total_rows: int = 0
    requests: Dict[str, str] = Field(default_factory=dict)  # recent Idempotency-Keys -> fingerprint
    ignored_lines: List[str] = Field(default_factory=list)
    dated: Optional[str] = None  # the order that was there already and got only the dates of this document
    warnings: List[str] = Field(default_factory=list)
    price_note: Optional[str] = None  # why a price of the file was not taken as paid; also among the warnings
