from __future__ import annotations

from enum import Enum
import re
from typing import Any, Dict, Iterable, List, Optional
from pydantic import BaseModel, Field

from src.core import rarities
from src.core.constants import CARD_CONDITIONS
from src.core.models import StorageDefinition


class StorageConflictPolicy(str, Enum):
    """Policy for handling missing storage locations during import apply."""
    ABORT = "ABORT"
    CREATE_MISSING = "CREATE_MISSING"
    REMAP = "REMAP"
    UNASSIGNED = "UNASSIGNED"


class MergeStorageConflictPolicy(str, Enum):
    """Policy for resolving duplicate storage definition names during collection merge."""
    KEEP_A = "KEEP_A"
    KEEP_B = "KEEP_B"
    RENAME_B = "RENAME_B"


class PurchasePriceMergePolicy(str, Enum):
    """Policy for combining purchase prices when merging identical entries."""
    WEIGHTED_AVERAGE = "WEIGHTED_AVERAGE"
    KEEP_EXISTING = "KEEP_EXISTING"


_VALID_CONDITIONS_BY_LOWER: Dict[str, str] = {c.lower(): c for c in CARD_CONDITIONS}

_CONDITION_ALIASES: Dict[str, str] = {
    "m": "Mint",
    "mt": "Mint",
    "mint": "Mint",
    "nm": "Near Mint",
    "near mint": "Near Mint",
    "nearmint": "Near Mint",
    "near-mint": "Near Mint",
    "ex": "Excellent",
    "exc": "Excellent",
    "excellent": "Excellent",
    "gd": "Good",
    "good": "Good",
    "lp": "Light Played",
    "lightly played": "Light Played",
    "light played": "Light Played",
    "mp": "Played",
    "moderately played": "Played",
    "pl": "Played",
    "played": "Played",
    "hp": "Poor",
    "heavily played": "Poor",
    "po": "Poor",
    "poor": "Poor",
    "dm": "Damaged",
    "dmg": "Damaged",
    "damaged": "Damaged",
}

_LANGUAGE_ALIASES: Dict[str, str] = {
    "en": "EN",
    "eng": "EN",
    "english": "EN",
    "us": "EN",
    "gb": "EN",
    "uk": "EN",
    "de": "DE",
    "ger": "DE",
    "german": "DE",
    "deutsch": "DE",
    "englisch": "EN",
    "fr": "FR",
    "fre": "FR",
    "french": "FR",
    "français": "FR",
    "französisch": "FR",
    "francais": "FR",
    "it": "IT",
    "ita": "IT",
    "italian": "IT",
    "italiano": "IT",
    "italienisch": "IT",
    "es": "ES",
    "sp": "ES",
    "spa": "ES",
    "spanish": "ES",
    "español": "ES",
    "spanisch": "ES",
    "espanol": "ES",
    "pt": "PT",
    "por": "PT",
    "portuguese": "PT",
    "português": "PT",
    "portugiesisch": "PT",
    "portugues": "PT",
    "jp": "JP",
    "ja": "JP",
    "jpn": "JP",
    "japanese": "JP",
    "japanisch": "JP",
    "kr": "KR",
    "ko": "KR",
    "kor": "KR",
    "korean": "KR",
    "koreanisch": "KR",
    "zh": "ZH",
    "cn": "ZH",
    "chinese": "ZH",
    "chinesisch": "ZH",
    "ae": "AE",
    "asian english": "AE",
    "tc": "TC",
    "sc": "SC",
}


def normalize_condition(raw: Optional[str], default: str = "Near Mint") -> str:
    """Normalize condition names/codes from external platforms to canonical OpenYuGi values."""
    if not raw:
        return default
    cleaned = raw.strip().lower()
    if cleaned in _VALID_CONDITIONS_BY_LOWER:
        return _VALID_CONDITIONS_BY_LOWER[cleaned]
    if cleaned in _CONDITION_ALIASES:
        return _CONDITION_ALIASES[cleaned]
    # Handle composite strings like "Near Mint 1st Edition" or "NM - Near Mint"
    for token in (cleaned.split(" - ")[0].strip(), cleaned.split()[0].strip()):
        if token in _CONDITION_ALIASES:
            return _CONDITION_ALIASES[token]
    return default


def normalize_language(raw: Optional[str], default: str = "EN") -> str:
    """Normalize language names/codes to canonical 2-letter OpenYuGi language codes."""
    if not raw:
        return default
    cleaned = raw.strip().lower()
    if cleaned in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[cleaned]
    upper = cleaned.upper()
    if len(upper) == 2 and upper.isalpha():
        return upper
    return default


def normalize_rarity(raw: Optional[str]) -> str:
    """Normalize rarity abbreviations and casing to canonical OpenYuGi rarity names."""
    if not raw:
        return ""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    # Strip surrounding parentheses like "(UR)"
    unwrapped = cleaned.strip("() ").strip()
    known = rarities.find(unwrapped)
    if known:
        return known.name
    return unwrapped


def matching_rarities(said: str, known: Iterable[str]) -> List[str]:
    """Which of the ``known`` rarities a file means by ``said``; empty: ask.

    Whole names after known abbreviations, never parts of them: "Rare" is part of "Ultra Rare", and
    "Ultra" of "Ultra Parallel Rare", but they are other cards. Two spellings are allowed on top: a
    name without its final "Rare" ("Ultra"), and "Common / Short Print", which is the Common, or the
    Short Print if no Common is known. If both are known, the file does not say which one it is.
    "Pharaoh's Rare" alone does not say either whether the Ultra or the Secret Rare with it is meant.
    """
    def words(text: str) -> str:
        return " ".join(text.lower().replace("\u2019", "'").split())

    def plain(rarity: str) -> str:
        return words(normalize_rarity(rarity))

    known = list(known)
    if words(said).strip("() ") == "pharaoh's rare":
        return [rarity for rarity in known if words(rarity) == "pharaoh's rare"]

    names: Dict[str, List[str]] = {}
    for rarity in known:
        names.setdefault(plain(rarity), []).append(rarity)
    wanted = plain(said)
    if wanted in names:
        return names[wanted]
    if sorted(part.strip() for part in wanted.split("/")) == ["common", "short print"]:
        return [] if "common" in names and "short print" in names else names.get("common") or names.get("short print") or []
    return names.get(f"{wanted} rare", []) if wanted else []


def parse_price(raw: Any) -> Optional[float]:
    """Parse price strings like '12,50 EUR', '$4.99', '€1.234,56', or floats into float."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip()
    if not text:
        return None
    # Strip currency symbols and codes
    cleaned = re.sub(r'[€$£¥]|EUR|USD|GBP|CHF', '', text, flags=re.IGNORECASE).strip()
    cleaned = cleaned.replace(' ', '')
    if not cleaned:
        return None
    # Handle European vs US thousands/decimal separators
    if ',' in cleaned and '.' in cleaned:
        if cleaned.rfind(',') > cleaned.rfind('.'):
            # European format: 1.234,56
            cleaned = cleaned.replace('.', '').replace(',', '.')
        else:
            # US format: 1,234.56
            cleaned = cleaned.replace(',', '')
    elif ',' in cleaned:
        # Single comma: treat as decimal separator (e.g. 12,50)
        cleaned = cleaned.replace(',', '.')
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_bool(raw: Any, default: bool = False) -> bool:
    """Parse boolean/edition flags like '1st Edition', 'First Edition', 'true', 'yes', '1'."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw).strip().lower()
    if not text:
        return default
    if re.match(r"(not|non|no)[\s-]+(1st|first)", text):
        return False
    if text in {"true", "1", "yes", "y", "first", "1st", "first edition", "1st edition", "first ed", "wahr", "vrai", "verdadero", "vero"}:
        return True
    if text in {"false", "0", "no", "n", "unlimited", "unlimited edition", "unlimitiert", "unl", "limited", "limited edition",
                "falsch", "faux", "falso"}:
        return False
    if "1st" in text or "first" in text:
        return True
    return default


class ImportRecord(BaseModel):
    """Canonical intermediate record emitted by format adapters before variant resolution."""
    source_line: str = ""
    row_index: Optional[int] = None
    card_id: Optional[int] = None
    passcode: Optional[str] = None
    name: Optional[str] = None
    set_code: Optional[str] = None
    set_prefix: Optional[str] = None
    card_number: Optional[str] = None
    set_name: Optional[str] = None
    rarity: Optional[str] = None
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    quantity: int = 1
    condition: str = "Near Mint"
    language: str = "EN"
    language_said: bool = False  # the source names it; else it is only assumed and decides nothing
    first_edition: bool = False
    storage_location: Optional[str] = None
    purchase_price: Optional[float] = None
    priced_quantity: Optional[int] = None  # copies the price covers; None: all
    market_value: Optional[float] = None
    purchase_date: Optional[str] = None
    comment: Optional[str] = None
    allow_unlisted_variant: bool = False
    notes: List[str] = Field(default_factory=list)  # what was assumed or not understood
    edition_said: Optional[str] = None  # the edition as the file named it, see ``traits``
    brackets_unknown: List[str] = Field(default_factory=list)  # of a card list: possibly the name of a set
    brackets_codes: Optional[str] = None  # round brackets taken for a set that could say a condition or language instead
    raw_data: Optional[Dict[str, Any]] = None


class VariantCandidate(BaseModel):
    """A candidate database variant presented during ambiguity resolution."""
    card_id: int
    card_name: str
    variant_id: str
    set_code: str
    set_name: str = ""
    rarity: str
    image_id: Optional[int] = None
    score: float = 0.0
    in_catalog: bool = True  # False: the catalog may lack this rarity (its list of doubts)


class ResolvedImportItem(BaseModel):
    """Fully resolved import item ready to apply to a Collection."""
    card_id: int
    card_name: str = ""
    variant_id: str
    set_code: str
    rarity: str
    image_id: Optional[int] = None
    quantity: int = 1
    condition: str = "Near Mint"
    language: str = "EN"
    first_edition: bool = False
    storage_location: Optional[str] = None
    purchase_price: Optional[float] = None
    priced_quantity: Optional[int] = None  # copies the price covers; None: all
    market_value: Optional[float] = None
    purchase_date: Optional[str] = None
    source_line: str = ""


class AmbiguousImportItem(BaseModel):
    """An import record that matched multiple distinct variants and requires disambiguation."""
    record: ImportRecord
    candidates: List[VariantCandidate] = Field(default_factory=list)
    reason: str
    source_line: str = ""


class FailedImportRow(BaseModel):
    """An import row that could not be parsed or resolved, always with an explicit reason."""
    reason: str
    source_line: str
    row_index: Optional[int] = None
    raw_data: Optional[Dict[str, Any]] = None


class AdapterParseResult(BaseModel):
    """Structured output from a format adapter's parse() call."""
    records: List[ImportRecord] = Field(default_factory=list)
    failed_rows: List[FailedImportRow] = Field(default_factory=list)
    storage_definitions: List[StorageDefinition] = Field(default_factory=list)
    source_format: str = ""
    warnings: List[str] = Field(default_factory=list)


class ImportBatchResult(BaseModel):
    """End-to-end staged and/or applied import batch result."""
    resolved: List[ResolvedImportItem] = Field(default_factory=list)
    ambiguous: List[AmbiguousImportItem] = Field(default_factory=list)
    failed_rows: List[FailedImportRow] = Field(default_factory=list)
    storage_definitions: List[StorageDefinition] = Field(default_factory=list)
    missing_storages: List[str] = Field(default_factory=list)
    source_format: str = ""
    applied_count: int = 0
    skipped_count: int = 0
    aborted: bool = False
    created_storages: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
