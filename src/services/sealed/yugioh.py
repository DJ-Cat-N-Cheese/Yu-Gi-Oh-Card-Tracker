"""The Yu-Gi-Oh! side of the ledger: how cards become ledger items and what a set code tells.

The only module of the ledger and opening code that knows this card game.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.core.utils import LANGUAGE_COUNTRY_MAP, REGION_TO_LANGUAGE_MAP, _parse_set_code, normalize_set_code
from src.services.ledger.model import ItemRef

GAME = "yugioh"


_SAME_LANGUAGE = {"GB": "EN", "CN": "ZH", "TC": "ZH", "SC": "ZH"}


def same_language(code: Optional[str]) -> Optional[str]:
    """One code per language: cards say EN and ZH, whatever a product was entered with."""
    return _SAME_LANGUAGE.get(code.upper(), code.upper()) if code else None


def check_language(value: Optional[str]) -> Optional[str]:
    """A known language code in the form used everywhere (``GB`` -> ``EN``, ``TC`` -> ``ZH``)."""
    if value is None or not value.strip():
        return None
    code = value.strip().upper()
    if code not in LANGUAGE_COUNTRY_MAP:
        raise ValueError(f"language must be one of {', '.join(sorted(LANGUAGE_COUNTRY_MAP))}")
    return same_language(code)


class CardInput(BaseModel):
    """One physical card as the scanner or the owner identified it."""

    model_config = ConfigDict(extra="forbid")

    card_id: int
    variant_id: str = Field(min_length=1, max_length=64)
    name: str = Field("", max_length=300)
    set_code: str = Field(min_length=1, max_length=40, description="Printed code, e.g. AMDE-EN042")
    rarity: str = Field("", max_length=80)
    image_id: Optional[int] = None
    language: Optional[str] = Field(None, description="Printed language; used when the set code names none")
    condition: Optional[str] = None
    first_edition: Optional[bool] = None

    @field_validator("language")
    @classmethod
    def _language(cls, value: Optional[str]) -> Optional[str]:
        return check_language(value)

    @field_validator("set_code")
    @classmethod
    def _set_code(cls, value: str) -> str:
        return value.strip().upper()

    def item(self) -> ItemRef:
        facets = {"language": self.language or code_language(self.set_code), "condition": self.condition,
                  "edition": None if self.first_edition is None else "1st" if self.first_edition else "unlimited"}
        info: Dict[str, Any] = {"card_id": self.card_id, "variant_id": self.variant_id, "set_code": self.set_code,
                                "rarity": self.rarity, "image_id": self.image_id}
        return ItemRef(kind="card", game=GAME, key=f"{self.card_id}/{self.variant_id}",
                       label=" ".join(p for p in (self.name or str(self.card_id), self.set_code) if p),
                       facets={k: v for k, v in facets.items() if v}, info=info)


def set_prefix(set_code: str) -> str:
    return set_code.strip().upper().split("-", 1)[0]


def code_language(set_code: str) -> Optional[str]:
    """Language named by a set code; ``None`` when it names none (``LOB-001``).

    Asian English (``AE``) stays apart from English: those cards come from other boxes.
    """
    parsed = _parse_set_code(set_code.strip().upper())
    region = parsed[1] if parsed else None
    if not region:
        return None
    return "AE" if region == "AE" else REGION_TO_LANGUAGE_MAP.get(region)


def same_printing(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Same number in the set and same rarity, whatever the language or artwork id."""
    if not a.get("set_code") or not b.get("set_code"):
        return False
    return (normalize_set_code(a["set_code"].upper()) == normalize_set_code(b["set_code"].upper())
            and (a.get("rarity") or "").strip().lower() == (b.get("rarity") or "").strip().lower())
