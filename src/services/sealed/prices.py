"""The one place where the ledger asks what something is worth.

An answer is a :class:`Valuation`: value, day, range, sources, confidence and the version
of the rule that combined them. It is stored with the card, so a later change of the rule
never changes a cost that is already frozen. Replace :data:`price_adapter` to use another
source; callers only need :meth:`PriceAdapter.quote`.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple

from src.services.ledger.book import median_low
from src.services.ledger.model import ItemRef, Valuation
from src.services.ledger.money import BASE_CURRENCY
from src.services.price_history import PriceHistoryStore, subject_key

logger = logging.getLogger(__name__)

RULE = "history-1"
MAX_AGE_DAYS = 30
FRESH_DAYS = 7
# Asking prices and own purchases are not market values.
PRICE_TYPES = ("trend", "market", "avg", "avg1", "avg7", "avg30", "mid")
NOT_MARKET = ("cardmarket-purchase", "purchase", "cardmarket-offer")


class PriceAdapter(Protocol):
    def quote(self, item: ItemRef, day: str) -> Valuation:
        """What one copy was worth on ``day``. Never raises for an unknown price (``amount`` None)."""


class HistoryPrices:
    """Combines the EUR market prices recorded in the price history.

    Rule ``history-1``: per source the newest value of the last 30 days up to the day asked
    for (best price type first: trend, market, averages); the lower median of the sources is
    the value, lowest and highest are the range. A card-level price (not per printing) is
    used only if there is no other. Confidence: ``high`` for two or more sources within 25 %
    and at most 7 days old; ``low`` for a value older than 7 days, a card-level price, a
    price marked as outlier, or sources more than a factor 2 apart; otherwise ``medium``.
    """

    def __init__(self, store: Callable[[], PriceHistoryStore]) -> None:
        self._store = store
        self._index: Optional[Tuple[Any, int, Dict[str, List[Dict[str, Any]]]]] = None

    def _series(self, key: str) -> List[Dict[str, Any]]:
        series = self._store().series()
        if self._index is None or self._index[0] is not series or self._index[1] != len(series):
            index: Dict[str, List[Dict[str, Any]]] = {}
            for entry in list(series.values()):
                if entry["currency"] == BASE_CURRENCY and entry["price_type"] in PRICE_TYPES \
                        and entry["source"] not in NOT_MARKET:
                    index.setdefault(subject_key(entry["subject"]), []).append(entry)
            self._index = (series, len(series), index)
        return self._index[2].get(key, [])

    @staticmethod
    def _keys(item: ItemRef) -> List[Tuple[str, bool]]:
        if item.kind == "card":
            card = str(item.info.get("card_id"))
            return [(f"variant:{card}:{item.info.get('variant_id')}", False), (f"card:{card}", True)]
        return [(f"product:{(item.info.get('name') or item.label).lower()}", False)]

    def quote(self, item: ItemRef, day: str) -> Valuation:
        earliest = (date.fromisoformat(day) - timedelta(days=MAX_AGE_DAYS)).isoformat()
        try:
            for key, general in self._keys(item):
                found = self._sources(key, earliest, day)
                if found:
                    return self._combine(found, day, general)
        except Exception as exc:  # a broken price file must not stop recording cards
            logger.warning("Price lookup failed: %s", exc)
            return Valuation(as_of=day, rule=RULE, notes=["The price history could not be read."])
        return Valuation(as_of=day, rule=RULE, notes=[f"No market price in the {MAX_AGE_DAYS} days up to {day}."])

    def _sources(self, key: str, earliest: str, day: str) -> List[Dict[str, Any]]:
        best: Dict[str, Tuple[Tuple[str, int], Dict[str, Any]]] = {}
        for entry in self._series(key):
            points = [p for p in entry["points"] if p.get("p") and earliest <= p["t"][:10] <= day]
            if not points:
                continue
            point = max(points, key=lambda p: p["t"])
            rank = (point["t"][:10], -PRICE_TYPES.index(entry["price_type"]))
            if entry["source"] not in best or rank > best[entry["source"]][0]:
                best[entry["source"]] = (rank, {
                    "source": entry["source"], "price_type": entry["price_type"], "date": point["t"][:10],
                    "amount": max(0, int(round(float(point["p"]) * 100))), "outlier": point.get("flag") == "outlier"})
        return [best[source][1] for source in sorted(best)]

    @staticmethod
    def _combine(found: List[Dict[str, Any]], day: str, general: bool) -> Valuation:
        amounts = [s["amount"] for s in found]
        low, high = min(amounts), max(amounts)
        oldest = min(s["date"] for s in found)
        fresh = (date.fromisoformat(day) - date.fromisoformat(oldest)).days <= FRESH_DAYS
        notes = []
        if general:
            notes.append("Price of the card in general, not of this printing.")
        if not fresh:
            notes.append(f"Oldest price is from {oldest}.")
        if any(s["outlier"] for s in found):
            notes.append("One price is far from its earlier values.")
        if high > 2 * low:
            notes.append("The sources are far apart.")
        confidence = "low" if notes else "high" if len(found) > 1 and high * 4 <= low * 5 else "medium"
        return Valuation(amount=median_low(amounts), as_of=day, price_date=max(s["date"] for s in found), low=low,
                         high=high, sources=found, confidence=confidence, rule=RULE, notes=notes)


def _history() -> PriceHistoryStore:
    from src.services.pricing_service import pricing_service

    return pricing_service.history


price_adapter: PriceAdapter = HistoryPrices(_history)
