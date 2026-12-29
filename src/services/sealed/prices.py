"""The one place where the ledger asks what something is worth.

An answer is a :class:`Valuation`: value, day, range, sources, confidence and the version
of the rule that combined them. It is stored with the card, so a later change of the rule
never changes a cost that is already frozen. The price of today is the one that every list, the
start page and the collection show (:mod:`src.services.shown_price`), so all totals agree. Replace :data:`price_adapter` to use another
source; callers only need :meth:`PriceAdapter.quote`.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple

from src.services import price_rule
from src.services.ledger.book import median_low
from src.services.ledger.model import ItemRef, Valuation
from src.services.ledger.money import BASE_CURRENCY
from src.services.market_values import CardRef
from src.services.price_history import PriceHistoryStore, subject_key
from src.services.shown_price import Shown, ShownPrices, as_in_catalog, of_value

logger = logging.getLogger(__name__)

RULE = "history-1"
GENERAL = "Price of the card in general, not of this printing."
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
        self._index: Optional[Tuple[Any, Any, Dict[str, List[Dict[str, Any]]]]] = None

    def _series(self, key: str) -> List[Dict[str, Any]]:
        store = self._store()
        series = store.series()
        stamp = (len(series), store.names_stamp())
        if self._index is None or self._index[0] is not series or self._index[1] != stamp:
            index: Dict[str, List[Dict[str, Any]]] = {}
            for entry in list(series.values()):
                if entry["currency"] == BASE_CURRENCY and entry["price_type"] in PRICE_TYPES \
                        and entry["source"] not in NOT_MARKET:
                    subject = entry["subject"]
                    if subject["kind"] == "variant":
                        subject = {**subject, "variant_id": store.printing(subject["card_id"], subject["variant_id"])}
                    index.setdefault(subject_key(subject), []).append(entry)
            self._index = (series, stamp, index)
        return self._index[2].get(key, [])

    def _keys(self, item: ItemRef) -> List[Tuple[Tuple[str, ...], bool]]:
        """Where its prices are, and whether that is a price of the card in general. Those of a closed product are under its
        id, which stays when it is renamed, and those of a source under its name."""
        if item.kind == "card":
            card = str(item.info.get("card_id"))
            return [((f"variant:{card}:{self._store().printing(card, item.info.get('variant_id'))}",), False), ((f"card:{card}",), True)]
        return [((f"product:{item.key.lower()}", f"product:{(item.info.get('name') or item.label).lower()}"), False)]

    def quote(self, item: ItemRef, day: str) -> Valuation:
        earliest = (date.fromisoformat(day) - timedelta(days=MAX_AGE_DAYS)).isoformat()
        try:
            for keys, general in self._keys(item):
                found = self._sources(keys, earliest, day)
                if item.kind != "card":  # an own price counts until a source has one
                    found = [one for one in found if one["source"] != "manual"] or found
                if found:
                    return self._combine(found, day, general)
        except Exception as exc:  # a broken price file must not stop recording cards
            logger.warning("Price lookup failed: %s", exc)
            return Valuation(as_of=day, rule=RULE, notes=["The price history could not be read."])
        return Valuation(as_of=day, rule=RULE, notes=[f"No market price in the {MAX_AGE_DAYS} days up to {day}."])

    def own(self, item: ItemRef, day: str) -> Valuation:
        """The newest price somebody entered by hand, however old: it counts until a source has one."""
        found = [one for keys, _ in self._keys(item) for one in self._sources(keys, "", day) if one["source"] == "manual"]
        return self._combine(found, day, False) if found else Valuation(as_of=day, rule=RULE, notes=["No price is known."])

    def _sources(self, keys: Tuple[str, ...], earliest: str, day: str) -> List[Dict[str, Any]]:
        best: Dict[str, Tuple[Tuple[str, int], Dict[str, Any]]] = {}
        for entry in [one for key in keys for one in self._series(key)]:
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
            notes.append(GENERAL)
        if not fresh:
            notes.append(f"Oldest price is from {oldest}.")
        if any(s["outlier"] for s in found):
            notes.append("One price is far from its earlier values.")
        if high > 2 * low:
            notes.append("The sources are far apart.")
        confidence = "low" if notes else "high" if len(found) > 1 and high * 4 <= low * 5 else "medium"
        return Valuation(amount=median_low(amounts), as_of=day, price_date=max(s["date"] for s in found), low=low,
                         high=high, sources=found, confidence=confidence, rule=RULE, notes=notes)


NOTES = {
    "card": "Only a price of the card in general is known, not of this printing.",
    "converted": "Converted from the US price.",
    "low": "The price is not certain.",
    "none": "No market price is known.",
    "offer_only": "The cheapest offer; no sale is known.",
}


class CollectedPrices:
    """The prices the app collects every day.

    Today: exactly what the lists show. A past day: the same rule with the prices of that day. The prices recorded
    before (:class:`HistoryPrices`) count only for a day before the collection of European prices began, and for a
    closed product that Cardmarket's list does not answer for; for that one a price entered by hand counts today, however old. Like in the totals of a collection, a card without a
    sale counts with its cheapest offer, and a price of the card in general is not one of the printing.
    """

    def __init__(self, shown: Callable[[], ShownPrices], card: Callable[[int], Any] = lambda card_id: None) -> None:
        """``card``: the card in the catalog, whose printings carry the prices."""
        self._shown, self._card = shown, card
        self._recorded = HistoryPrices(lambda: self._shown().pricing.history)

    def quote(self, item: ItemRef, day: str) -> Valuation:
        try:
            return self._quote(item, day)
        except Exception as exc:  # a broken price file must not stop recording cards
            logger.warning("Price lookup failed: %s", exc)
            return Valuation(as_of=day, rule=price_rule.RULE, notes=["The prices could not be read."])

    def _quote(self, item: ItemRef, day: str) -> Valuation:
        shown = self._shown()
        book = shown.book
        now = day >= (book.today() if book else date.today()).isoformat()
        if item.kind != "card":
            number = book.sealed_number(item.key) if book else -1
            found = _valuation(shown.table({}).of_sealed(number) if now else of_value(book.values([f"cm-{number}"], day)[0]), day, False) \
                if number >= 0 else None
            if found and found.amount is not None:
                return found
            recorded = self._recorded.quote(item, day)
            return recorded if recorded.amount is not None or not now else self._recorded.own(item, day)
        info = item.info
        if not info.get("set_code"):
            return self._recorded.quote(item, day)
        ref = CardRef(int(info["card_id"]), info["set_code"], info.get("rarity") or "", info.get("image_id"), info.get("variant_id") or "")
        written, ref = ref, as_in_catalog(self._card(ref.card_id), ref)
        if book and (stated := book.own_price(written, ref, day)):
            return _valuation(of_value(stated), day)
        if now:
            return _valuation(shown.table({}).of(ref), day)
        if book is None or not book.reaches(day):
            before = self._recorded.quote(item.model_copy(update={"info": {**info, "variant_id": ref.variant_id}}), day)
            if before.amount is None or before.notes[:1] == [GENERAL]:  # recorded under the id in the collection
                own = self._recorded.quote(item, day)
                before = own if own.amount is not None else before
            if before.amount is not None or book is None:
                return before
        return _valuation(of_value(book.values([ref], day)[0]), day)


def _valuation(shown: Shown, day: str, with_offers: bool = True) -> Valuation:
    if shown.cents is None or shown.of_card or (shown.state == "offer_only" and not with_offers):
        return Valuation(as_of=day, rule=price_rule.RULE, notes=[NOTES["card" if shown.of_card else "none"]])
    notes = [NOTES[shown.state]] if shown.state in NOTES else []
    if shown.date and (date.fromisoformat(day) - date.fromisoformat(shown.date)).days > FRESH_DAYS:
        notes.append(f"The price is from {shown.date}.")
    source = {"source": shown.source, "price_type": "lowest offer" if shown.state == "offer_only" else "market", "date": shown.date, "amount": shown.cents}
    return Valuation(amount=shown.cents, as_of=day, price_date=shown.date, low=shown.low, high=shown.high, sources=[source],
                     confidence="low" if notes else "high" if shown.state == "normal" else "medium", rule=price_rule.RULE, notes=notes)


def _shown() -> ShownPrices:
    from src.services.updates import shown_prices

    return shown_prices


def _card(card_id: int) -> Any:
    from src.services.ygo_api import ygo_service

    return ygo_service.get_card(card_id)


price_adapter: PriceAdapter = CollectedPrices(_shown, _card)
