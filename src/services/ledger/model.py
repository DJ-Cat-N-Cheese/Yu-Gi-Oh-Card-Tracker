"""Records of the ledger. No game rules: an item is identified by an opaque ``ItemRef``.

Amounts are integers in minor units (cents); ``None`` always means "unknown", never free.
"""

from __future__ import annotations

from datetime import date as date_type
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, field_validator, model_serializer

TransactionType = Literal["buy", "sell", "open", "expense", "adjust"]
# What an ``adjust`` line does: copies come in, copies go out, or only money comes back.
ADJUST_IN = frozenset({"opening_balance", "found"})
ADJUST_OUT = frozenset({"missing", "not_sent", "cancelled", "lost", "damaged", "given_away"})
NEVER_ARRIVED = frozenset({"missing", "not_sent", "cancelled"})  # these take ordered copies on their way first
ADJUST_MONEY = frozenset({"refund"})
ADJUST_REASONS = ADJUST_IN | ADJUST_OUT | ADJUST_MONEY
ESTIMATE = "estimate"  # ``Line.link`` key: the amount was shared out, not recorded for this item
EXTRA_KINDS = ("shipping", "fee", "discount", "other")


DEFAULT_GAME = "yugioh"


def _day_of(value: str) -> str:
    try:
        return date_type.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError("date must be YYYY-MM-DD") from None


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


# By game: what stands for an item when two are compared. The same item can have been recorded under several keys.
_printing_of: Dict[str, Callable[["ItemRef"], str]] = {}


def compare_by(game: str, printing: Callable[["ItemRef"], str]) -> None:
    """How a game tells that two keys mean the same item. Without it only equal keys do. The part of the key before "/"
    must be the same for all of them."""
    _printing_of[game] = printing


class ItemRef(_Record):
    """What a line is about. ``kind``, ``game`` and ``key`` identify it; the ledger never looks inside.

    ``facets`` narrow it (condition, language, ...): two refs are compatible unless both
    name a facet with different values. ``label`` and ``info`` are for people only.
    """

    kind: str = Field(min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_-]*$")
    key: str = Field(min_length=1, max_length=200)
    game: str = Field(DEFAULT_GAME, max_length=40)
    label: str = Field("", max_length=300)
    facets: Dict[str, str] = Field(default_factory=dict)
    info: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("game")
    @classmethod
    def _game(cls, value: str) -> str:
        return value or DEFAULT_GAME  # entries saved without a game mean the only one there was

    def same_item(self, other: "ItemRef") -> bool:
        """Equal keys, or the same to the game; see :func:`compare_by`."""
        return (self.kind, self.game, self.key) == (other.kind, other.game, other.key) or self.identity == other.identity

    @property
    def identity(self) -> Tuple[str, str, str]:
        """Equal for equal items; to compare and to group with, never to store."""
        printing = _printing_of.get(self.game)
        return self.kind, self.game, printing(self) if printing else self.key

    def can_be(self, other: "ItemRef") -> bool:
        """What was the same item when it was recorded, also if the game's catalog has changed since."""
        return (self.kind, self.game, self.key.partition("/")[0]) == (other.kind, other.game, other.key.partition("/")[0])

    def accepts(self, other: "ItemRef") -> bool:
        """Whether ``other`` is this item and contradicts none of its facets."""
        return self.same_item(other) and all(
            other.facets.get(name, value) == value for name, value in self.facets.items())


class Source(_Record):
    """Copies taken from one lot (``quantity`` 0: only money, for a refund)."""

    lot: str
    quantity: int = Field(ge=0)


class Extra(_Record):
    """Shipping, fees, discounts. Positive: it cost the owner money; negative: it saved or brought in money."""

    kind: Literal["shipping", "fee", "discount", "other"]
    amount: int
    note: str = ""
    date: Optional[str] = None  # if it was not paid with the rest, such as a tip

    @field_validator("date")
    @classmethod
    def _day(cls, value: Optional[str]) -> Optional[str]:
        return value if value is None else _day_of(value)

    @model_serializer(mode="wrap")
    def _short(self, write: SerializerFunctionWrapHandler) -> Dict[str, Any]:
        """One without a day looks as before, for the comparison with what is stored."""
        return {name: value for name, value in write(self).items() if name != "date" or value is not None}


class Line(_Record):
    id: str
    item: Optional[ItemRef] = None
    quantity: int = Field(1, ge=0, le=1_000_000)
    amount: Optional[int] = None  # the whole line, in the transaction's currency; None = unknown
    sources: List[Source] = Field(default_factory=list)
    unknown_quantity: int = Field(0, ge=0)  # sold copies without a recorded purchase
    reason: Optional[str] = None
    label: str = ""
    link: Dict[str, str] = Field(default_factory=dict)  # e.g. what an expense was for
    expected: int = Field(0, ge=0)  # bought copies the owner has not confirmed as received yet
    arrived: List[str] = Field(default_factory=list)  # scans recognised as copies of this line


class Valuation(_Record):
    """A price frozen with a pull: what it was worth on opening day, and what that rests on."""

    amount: Optional[int] = Field(None, ge=0)  # base cents; None: no price was known
    as_of: str  # the day the price was asked for
    price_date: Optional[str] = None
    low: Optional[int] = None
    high: Optional[int] = None
    sources: List[Dict[str, Any]] = Field(default_factory=list)
    confidence: Literal["high", "medium", "low", "none"] = "none"
    rule: str = ""  # version of the rule that combined the sources
    set_by: Literal["market", "owner"] = "market"
    notes: List[str] = Field(default_factory=list)


class UnitInfo(_Record):
    """One pack that differs from the rule: another number of cards, or closed by the owner."""

    size: Optional[int] = Field(None, ge=1)
    closed: bool = False


class OpenInfo(_Record):
    """An opened product. A "unit" is a pack; unit 0 holds the fixed contents and promos."""

    units_total: Optional[int] = Field(None, ge=0)
    unit_size: Optional[int] = Field(None, ge=1)
    units: Dict[str, UnitInfo] = Field(default_factory=dict)
    fixed_total: Optional[int] = Field(0, ge=0)
    fixed_slots: bool = False  # only copies with a ``slot`` count towards ``fixed_total``
    finished: bool = False
    finished_on: Optional[str] = None
    method: Literal["value", "equal"] = "value"
    unrecorded_cards: Optional[int] = Field(None, ge=0)  # stated by the owner when pack sizes are unknown
    unrecorded_value: Optional[int] = Field(None, ge=0)  # value of one unrecorded card, stated by the owner
    unit_valuation: Optional[Valuation] = None  # what one loose pack was worth on opening day
    plan: Dict[str, Any] = Field(default_factory=dict)  # product details frozen at opening; opaque here


class Transaction(_Record):
    id: str
    seq: int = 0  # order of recording; never changes when the transaction is edited
    revision: int = 1
    type: TransactionType
    date: str
    currency: str = Field("EUR", pattern=r"^[A-Z]{3}$")
    fx_rate: Optional[str] = None  # base units for one unit of ``currency`` on that day
    # Where the rate is from: the list of rates (ECB, or entered there by hand) or typed for this entry. None: an older entry.
    fx_source: Optional[Literal["ecb", "hand", "typed"]] = None
    fx_day: Optional[str] = None  # day of a rate from the list
    lines: List[Line] = Field(min_length=1, max_length=5000)
    extras: List[Extra] = Field(default_factory=list)
    platform: str = Field("", max_length=60)
    reference: Optional[str] = Field(None, max_length=120)  # the order number on that platform
    counterparty: str = Field("", max_length=200)
    note: str = Field("", max_length=5000)
    open: Optional[OpenInfo] = None
    next_line: int = 1
    created_at: str = ""
    updated_at: str = ""

    @model_serializer(mode="wrap")
    def _short(self, write: SerializerFunctionWrapHandler) -> Dict[str, Any]:
        """Entries without these details look as before, for the comparison with what is stored."""
        return {name: value for name, value in write(self).items() if value is not None or name not in ("fx_source", "fx_day")}

    @property
    def finished_before_opening(self) -> bool:
        return bool(self.open and self.open.finished_on and self.open.finished_on < self.date)

    @field_validator("date")
    @classmethod
    def _date(cls, value: str) -> str:
        return _day_of(value)


class Hold(_Record):
    """A scanned card nobody has identified yet. It keeps its place in the pack, so that the next cards go to
    the right one. It is no copy and has no cost; for the money it is a card that is not recorded."""

    id: str
    seq: int = 0
    opening_id: str
    unit: int = Field(ge=0)
    source_ref: str = Field(min_length=1, max_length=200)
    reason: str = Field("", max_length=300)
    created_at: str = ""


class Pull(_Record):
    """One physical copy (a card, a box of a case, an unopened pack) that came out of an opened
    product. Its id is also its lot id."""

    id: str
    seq: int = 0
    order: int = 0  # position within the operation that recorded or moved it
    opening_id: str
    whole_unit: bool = False  # a pack taken out unopened, not a card; it belongs to no unit number
    item: ItemRef
    unit: int = Field(ge=0)
    slot: Optional[str] = None
    valuation: Optional[Valuation] = None
    source_ref: Optional[str] = Field(None, max_length=200)  # the scan it came from; assigned at most once
    assigned_by: Literal["auto", "owner", "agent", "checklist"] = "owner"
    reasons: List[str] = Field(default_factory=list)
    created_at: str = ""
