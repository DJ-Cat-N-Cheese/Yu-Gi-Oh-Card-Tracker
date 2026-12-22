"""An order of any shop, as an agent sends it after reading the confirmation: the same draft as a Cardmarket order.

There is no field for a name or an address of a person, and an unknown field is refused, so none can come along.
What the confirmation does not say is left out and stays unknown.
"""

from __future__ import annotations

import json
import re
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.services.importers.models import ImportRecord
from src.services.ledger.money import parse_amount
from src.services.order_times import Moments

MAX_LINES = 5000


class ShopLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal["card", "sealed", "accessory"] = Field("card", description="sealed: a closed product such as a booster box; accessory: sleeves, a playmat")
    name: str = Field(min_length=1, max_length=300, description="As the confirmation writes it")
    quantity: int = Field(1, ge=1, le=100_000)
    code: Optional[str] = Field(None, max_length=40, description="Set code such as TDE-EN001, or only the set, TDE")
    rarity: Optional[str] = Field(None, max_length=80)
    language: Optional[str] = Field(None, max_length=40, description="EN, DE, German, ...")
    condition: Optional[str] = Field(None, max_length=40, description="Near Mint, NM, EX, ...")
    first_edition: bool = False
    price: Optional[str] = Field(None, max_length=30, description="Of one copy, such as '3.50'. Leave it out if it is not named; never guess")
    comment: Optional[str] = Field(None, max_length=500)


class ShopOrder(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    site: str = Field(min_length=1, max_length=60, description="The shop or market place")
    seller: str = Field("", max_length=200, description="On a market place: the name of the seller there. Never an address")
    reference: Optional[str] = Field(None, max_length=100, description="Order number. With it, the same order can never be saved twice")
    moments: Moments = Field(default_factory=Moments, description="When it was ordered, paid, sent and arrived, and the tracking code. Only what is named")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    shipping: Optional[str] = Field(None, max_length=30, description="'0' if it was free. Leave it out if it is not named: then the person is asked")
    fees: Optional[str] = Field(None, max_length=30, description="Service fees, if there are any")
    total: Optional[str] = Field(None, max_length=30, description="As the confirmation says it; the preview tells if the lines do not add up to it")
    lines: List[ShopLine] = Field(min_length=1, max_length=MAX_LINES)

    @field_validator("site")
    @classmethod
    def _site(cls, value: str) -> str:
        if re.sub(r"[\W_]+", "", value.casefold()).startswith("cardmarket"):
            raise ValueError("OpenYuGi reads Cardmarket orders itself, by fixed rules: send the PDF or its text to POST /imports (import_start)")
        return value

    @field_validator("reference")
    @classmethod
    def _reference(cls, value: Optional[str]) -> Optional[str]:
        return value or None

    @model_validator(mode="after")
    def _amounts(self) -> "ShopOrder":
        for amount in (self.shipping, self.fees, self.total, *(line.price for line in self.lines)):
            if amount is not None:
                parse_amount(amount, self.currency)
        return self

    def content(self) -> bytes:
        """The same order is the same text, in whatever order its fields came."""
        return json.dumps(self.model_dump(mode="json", exclude_none=True), ensure_ascii=False, sort_keys=True, indent=1).encode("utf-8")


def record_of(line: ShopLine, language: str) -> ImportRecord:
    code = (line.code or "").upper()
    whole = bool(re.fullmatch(r"[A-Z0-9]{2,5}-[A-Z]{0,3}\d{1,4}[A-Z]?", code))
    return ImportRecord(name=line.name, set_code=code if whole else None, set_prefix=None if whole else code or None, quantity=line.quantity,
                        rarity=line.rarity, language=language)


def shown(line: ShopLine, currency: str) -> str:
    """The line as text, so that a person can compare it with the confirmation."""
    parts = [f"{line.quantity}x {line.name}", line.code, line.rarity, line.language, line.condition, "1st Edition" if line.first_edition else None,
             line.comment, f"{line.price} {currency}" if line.price is not None else None]
    return " | ".join(part for part in parts if part)
