"""One value from several prices. Pure functions; every screen, the ledger and the charts use this and nothing else.

Europe is the value, the US price only checks it or fills a gap: for one card the two differ by a typical factor
of 1.4, so an average would describe neither market. The numbers below were measured (see docs/Updates.md).
Change :data:`RULE` with every change that can alter a result: it is stored next to values that were frozen.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, replace
from typing import Any, List, Mapping, Optional, Sequence, Tuple

RULE = "combined-3"

AGREE = 1.5  # trend and average sale are the same price up to this factor
FAR = 2.0  # further from the average than this: the trend is an accident
FLOOR = 0.8  # a value below this share of the lowest offer needs a reason
REFERENCE_FAR = 3.0
OWN_HISTORY_DAYS = 7  # days of own trends before they are used
CASE_FACTOR = 0.96  # a case costs this share of its boxes
US_SINGLES = ((0.5, 0.80), (math.inf, 0.97))  # Europe / US, by US price in EUR
US_SEALED = 0.76
US_RANGE = (0.4, 2.0)  # about the 10th to 90th percentile of single cards
CONTENTS_RANGE = 1.5

HIGH, MEDIUM, LOW, NONE = "high", "medium", "low", "none"
UNCONFIRMED = "version not confirmed"
FAR_FLAG = "far from reference"


@dataclass(frozen=True)
class Combined:
    """``value`` None means unknown. ``lowest_offer`` is an offer, never a value."""

    value: Optional[float]
    low: Optional[float]
    high: Optional[float]
    basis: Optional[str]
    confidence: str
    flags: Tuple[str, ...]
    lowest_offer: Optional[float]

    @property
    def state(self) -> str:
        """How a screen shows it: normal, medium, low, converted, offer_only or none."""
        if self.value is None:
            return "offer_only" if self.lowest_offer else "none"
        return "converted" if self.basis == "converted US price" else {HIGH: "normal", MEDIUM: "medium"}.get(self.confidence, "low")


def cents(price: Any) -> Optional[int]:
    """Whole cents of a price in EUR; ``None`` for no price, 0 and what is no number."""
    try:
        return round(float(price) * 100) or None
    except (TypeError, ValueError, OverflowError):
        return None


def _ok(value: Optional[float]) -> bool:
    return value is not None and value > 0


def _ratio(a: float, b: float) -> float:
    return max(a / b, b / a)


def us_reference(us_eur: float, sealed: bool) -> float:
    """What Europe usually pays for something with this US price (already converted to EUR)."""
    return us_eur * (US_SEALED if sealed else next(factor for limit, factor in US_SINGLES if us_eur < limit))


def combine(guide: Mapping[str, Optional[float]], *, sealed: bool = False, us_eur: Optional[float] = None,
            contents: Optional[float] = None, history: Optional[Sequence[float]] = None) -> Combined:
    """``guide``: trend, avg, low, avg7, avg30 of one Cardmarket product in EUR. ``us_eur``: TCGplayer market price at
    the day's rate. ``contents``: boxes in a case x box value x CASE_FACTOR. ``history``: own trends of the last 30 days."""
    trend, avg, lowest = (guide.get(k) for k in ("trend", "avg", "low"))
    lowest = lowest if _ok(lowest) else None
    flags: List[str] = []
    us = us_reference(us_eur, sealed) if _ok(us_eur) else None
    reference = contents if _ok(contents) else us
    averages = [guide[k] for k in ("avg7", "avg30") if _ok(guide.get(k))]
    own = history if history and len(history) >= OWN_HISTORY_DAYS else None
    steady = (statistics.median(own) if own
              else math.exp(sum(map(math.log, averages)) / len(averages)) if averages else None)
    value = basis = None
    if _ok(trend):
        value, basis = trend, "trend"
        if _ok(steady):
            if _ratio(trend, steady) > FAR:
                value, basis = steady, "average"
                flags.append("trend far from averages")
        elif _ok(avg):
            if _ratio(trend, avg) > AGREE:
                signals = [x for x in (trend, avg, lowest, reference) if _ok(x)]
                value, basis = statistics.median(signals) if len(signals) > 2 else avg, "median"
                flags.append("trend and average sale disagree")
        else:
            flags.append("single signal")
            if _ok(reference) and _ratio(trend, reference) > AGREE:
                value, basis = statistics.median([x for x in (trend, lowest, reference) if _ok(x)]), "median"
    elif _ok(steady):
        value, basis = steady, "average"
        flags.append("no trend")
    elif _ok(avg):
        value, basis = avg, "average sale"
        flags.append("no trend")
    if value is None:
        flags = ["no sale price"]
        if _ok(contents):
            return _result(contents, contents / CONTENTS_RANGE, contents * CONTENTS_RANGE, "derived from contents", LOW, flags, lowest)
        if _ok(us):
            return _result(us, us * US_RANGE[0], us * US_RANGE[1], "converted US price", LOW, flags, lowest)
        return _result(None, None, None, None, NONE, flags, lowest)
    supported = False
    if lowest and value < lowest * FLOOR:
        flags.append("below lowest offer")
        support = [x for x in (avg, steady, contents, us) if _ok(x) and x >= lowest * FLOOR]
        if support:
            value, basis, supported = min(lowest, min(support)), "lowest offer, supported", True
    if _ok(reference) and _ratio(value, reference) > REFERENCE_FAR:
        flags.append(FAR_FLAG)
    if basis == "trend" and not flags:
        confidence = HIGH
    else:
        confidence = LOW if "single signal" in flags or len(flags) > 1 else MEDIUM
    if sealed and confidence == HIGH and not _ok(reference) and not own:
        confidence = MEDIUM
        flags.append("one source only")
    if supported:  # sales and offers contradict each other: show both
        confidence = LOW
        signals = [x for x in (trend, avg, steady, lowest) if _ok(x)] + [value]
    else:
        signals = [x for x in (trend, avg, steady) if _ok(x) and _ratio(x, value) <= FAR] + [value]
    return _result(value, min(signals), max(signals), basis, confidence, flags, lowest)


def _result(value, low, high, basis, confidence, flags, lowest) -> Combined:
    return Combined(value, low, high, basis, confidence, tuple(flags), lowest)


def unconfirmed(group: Sequence[Combined]) -> Combined:
    """For a printing whose product is one of several and it is not proven which: the range of the group, and its
    lowest value, so that nobody sees the price of the expensive version for a card that may be the cheap one."""
    known = [c for c in group if c.value is not None]
    offers = [c.lowest_offer for c in group if c.lowest_offer]
    if not known:
        return Combined(None, None, None, None, NONE, (UNCONFIRMED, "no sale price"), min(offers, default=None))
    cheapest = min(known, key=lambda c: c.value)
    return replace(cheapest, low=min(c.low for c in known), high=max(c.high for c in known), confidence=LOW,
                   flags=(UNCONFIRMED, *cheapest.flags), lowest_offer=min(offers, default=None))
