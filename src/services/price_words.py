"""What a price file says besides its numbers: its text, its days and its currency. Nothing is guessed."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, Mapping, Optional, Set, Tuple

from src.services.importers.models import parse_price

EURO = "EUR"
# Cardmarket's own names for its euro prices; everybody else writes "price".
_CARDMARKET_KEYS = ("trend", "TREND", "avg7", "AVG7", "avg30", "AVG30", "avg", "AVG", "avg1", "AVG1", "low", "LOW")
_ONLY_CARDMARKET = {"trend", "avg7", "avg30", "avg1", "idproduct"}
_PRICE_NAME = re.compile(r"price\W{0,3}(?:in\W)?\W{0,3}(?:€|\$|£|¥|eur|euro|usd|gbp|chf|jpy|cad|aud)\W{0,3}", re.IGNORECASE)
_SIGNS = {"€": EURO, "EUR": EURO, "EURO": EURO, "EUROS": EURO, "$": "USD", "US": "USD", "DOLLAR": "USD", "DOLLARS": "USD", "£": "GBP", "¥": "JPY"}
_NAMES = {"USD": "US dollars", "GBP": "pounds", "JPY": "yen", "CHF": "Swiss francs"}
_CURRENCY_COLUMNS = {"currency", "currency code", "currency_code", "price currency", "price_currency", "währung", "waehrung", "devise", "valuta", "moneda", "moeda"}
_DAY_COLUMNS = {"date", "day", "observed_at", "price date", "price_date"}


def decode(content: bytes) -> str:
    """A text file as the usual programs save it. Excel writes UTF-16 or the old Windows letters."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return content.decode("utf-16", errors="replace")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def day_of(value: Any) -> Optional[str]:
    """``None`` if it is not certain which day is meant, as in 12/01/2026."""
    text = str(value).strip()[:40]
    found = re.match(r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?!\d)", text)
    parts = (found[1], found[3], found[4]) if found else None
    if parts is None and (found := re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)):
        parts = found[3], found[2], found[1]
    try:
        return date(*map(int, parts)).isoformat() if parts else None
    except ValueError:
        return None


def row_day(entry: Mapping[Any, Any]) -> Any:
    """What the row itself says about its day."""
    return next((value for key, value in entry.items() if str(key).strip().lower() in _DAY_COLUMNS and value not in (None, "")), None)


def price_of(entry: Mapping[Any, Any]) -> Tuple[Optional[str], Optional[float]]:
    """The best price of a row and the name of its column. A column in euros comes before one in another currency."""
    named = [key for key in entry if isinstance(key, str) and len(key) < 40 and _PRICE_NAME.fullmatch(key.strip())]
    euros = [key for key in named if EURO in _currencies(key)]
    for key in (*_CARDMARKET_KEYS, *euros, "price", "Price", "PRICE", *named):
        value = parse_price(entry.get(key))
        if value is not None and value > 0:
            return key, round(value, 4)
    return None, None


def _currencies(text: Any) -> Set[str]:
    found = re.findall(r"[€$£¥]|[A-Z]{2,}", str(text)[:60].upper()) if isinstance(text, str) else []
    return {_SIGNS.get(one, one) for one in found}


def currency_of(entry: Mapping[Any, Any], key: str, of_file: Any = None, from_cardmarket: bool = False) -> Optional[str]:
    """``None`` if the file does not say it. Of two different answers the one that is not the euro counts."""
    said = _currencies(entry.get(key)) | (_currencies(key) - {"PRICE", "TREND", "AVG", "LOW", "IN"})
    for name, value in entry.items():
        if str(name).strip().lower() in _CURRENCY_COLUMNS:
            said |= _currencies(value)
    said = said or _currencies(of_file)
    if said:
        return min(said - {EURO}, default=EURO)
    return EURO if from_cardmarket or _ONLY_CARDMARKET & {str(name).lower() for name in entry} else None


def in_words(currency: str) -> str:
    return f"In {_NAMES.get(currency, currency)}, not in euros"


_PLAIN: Dict[str, str] = {
    "in the future": "Its day is in the future",
    "not a valid date": "Its day does not exist",
    "price must be at most": "The price is too high",
    "price must be a": "This is not a price",
    "no price": "It has no price",
    "format-safe match": "The card has no printing with this set code",
    "not found in database": "This card is not in the card database",
    "No matching card": "This card is not in the card database",
    "did not match any candidate": "There is no printing with this rarity",
    "require disambiguation": "It could be several printings",
}


def plain(reason: str) -> str:
    """The reason why a price was left out, without words of the program."""
    return next((words for part, words in _PLAIN.items() if part in reason), reason)
