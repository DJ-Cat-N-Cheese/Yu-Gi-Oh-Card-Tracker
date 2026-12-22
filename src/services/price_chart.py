"""The prices of one printing over time, ready to draw.

The end of the line is the price every other screen shows (:mod:`src.services.shown_price`).
"""

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.core.models import ApiCard
from src.core.utils import generate_variant_id
from src.services import price_rule
from src.services.market_values import CardRef
from src.services.price_history import PURCHASE_SOURCES, PriceHistoryStore
from src.services.shown_price import ShownPrices

_ALL = 1_000_000


def printing_ref(card: Optional[ApiCard], card_id: int, set_code: str, rarity: str, image_id: Optional[int] = None) -> CardRef:
    """The printing as the catalog names it. The id of an unknown one is what it would be."""
    wanted = (set_code.strip().upper(), rarity.strip().lower())
    same = [printing for printing in (card.card_sets if card else [])
            if (printing.set_code.strip().upper(), printing.set_rarity.strip().lower()) == wanted]
    chosen = next((printing for printing in same if printing.image_id == image_id), same[0] if same else None)
    if chosen:
        set_code, rarity = chosen.set_code, chosen.set_rarity
    return CardRef(card_id, set_code, rarity, chosen.image_id if chosen else image_id,
                   (chosen and chosen.variant_id) or generate_variant_id(card_id, set_code, rarity, image_id))


def _rank(series: Dict[str, Any]) -> Optional[int]:
    if series["source"].startswith("legacy-daily"):
        return 1
    return PriceHistoryStore._market_rank(series["source"], series["price_type"])


def _days(found: Iterable[Dict[str, Any]]) -> Dict[str, Tuple[int, float, bool]]:
    """Per day the price of the best source; the lowest offer only where nothing else is known."""
    days: Dict[str, Tuple[int, float, bool]] = {}
    for series in found:
        rank = _rank(series)
        if rank is None:
            continue
        offer = series["price_type"] == "offer"
        for point in series["points"]:
            try:
                price = float(point["p"])
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            day = point["t"][:10]
            before = days.get(day)
            if before is None or rank > before[0] or (rank == before[0] and (price < before[1] or not offer)):
                days[day] = (rank, price, offer)
    return days


def _thinned(points: List[Dict[str, Any]], most: int) -> List[Dict[str, Any]]:
    """At most ``most`` points, evenly spread, always with the newest."""
    if len(points) <= most:
        return points
    step = len(points) / most
    return [points[round((number + 1) * step) - 1] for number in range(most)]


def _series(found: List[Dict[str, Any]], item: str, currency: str, source: str, kind: str, for_printing: bool,
            start: Optional[str], end: Optional[str], most: int) -> Optional[Dict[str, Any]]:
    days = _days(found) if currency == "EUR" else _plain_days(found)
    points = [{"date": day, "value": price, "low": None, "high": None,
               "confidence": "medium" if offer else "high" if for_printing else "low"}
              for day, (_, price, offer) in sorted(days.items()) if (not start or day >= start) and (not end or day <= end)]
    if not points:
        return None
    return {"id": f"{item}:{currency}:{kind}", "item_ref": item, "source": source, "currency": currency, "kind": kind,
            "starts_on": min(days), "link_confirmed": True, "points": _thinned(points, most)}


def _plain_days(found: Iterable[Dict[str, Any]]) -> Dict[str, Tuple[int, float, bool]]:
    return {point["t"][:10]: (1, float(point["p"]), False) for series in found
            if series["price_type"] not in ("offer", "purchase") and series["source"] not in PURCHASE_SOURCES
            for point in series["points"] if isinstance(point["p"], (int, float)) and point["p"] > 0}


def _purchases(found: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    events = []
    for series in found:
        if series["price_type"] != "purchase":
            continue
        for point in series["points"]:
            more = point.get("x") if isinstance(point.get("x"), dict) else {}
            quantity = more.get("quantity")
            events.append({"date": point["t"][:10], "type": "purchase",
                           "quantity": quantity if isinstance(quantity, int) and quantity > 0 else 1,
                           "amount": point["p"], "currency": series["currency"], "reference": more.get("order_id")})
    return sorted(events, key=lambda event: event["date"])


def price_chart(prices: ShownPrices, ref: CardRef, start: Optional[str] = None, end: Optional[str] = None,
                max_points: int = 400) -> Dict[str, Any]:
    """The prices and the purchases of one printing: the market prices, or the recorded ones if no product is known."""
    item = f"card:{ref.card_id}/{ref.variant_id}"
    found = prices.pricing.history.query(card_id=str(ref.card_id), limit=_ALL)
    name = prices.pricing.history.printing(ref.card_id, ref.variant_id)
    own = [series for series in found if series["subject"].get("variant_id") == name]
    series = prices.book.chart(ref, item, start, end, max_points) if prices.book else []
    if all(one["kind"] == "archived" for one in series):
        series = _recorded(found, own, item, start, end, max_points)
    content = {"series": series, "events": _purchases(own), "rule_version": price_rule.RULE}
    revision = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:20]
    return {**content, "revision": revision}


def _recorded(found: List[Dict[str, Any]], own: List[Dict[str, Any]], item: str, start: Optional[str], end: Optional[str],
              max_points: int) -> List[Dict[str, Any]]:
    """Euro and dollar prices from the price history.

    A currency without prices for this printing shows those that are only known for the card, with low
    confidence, like the lists do.
    """
    of_card = [series for series in found if series["subject"]["kind"] == "card"]
    result = []
    for currency, source, kind in (("EUR", "Cardmarket", "combined"), ("USD", "TCGplayer", "trend")):
        for group, for_printing in ((own, True), (of_card, False)):
            line = _series([series for series in group if series["currency"] == currency], item, currency, source, kind,
                           for_printing, start, end, max_points)
            if line:
                result.append(line)
                break
    return result
