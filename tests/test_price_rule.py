"""The combined price. All numbers are invented."""

import math
import random

import pytest

from src.services import price_rule as rule
from src.services.price_rule import combine, unconfirmed


def guide(trend=None, avg=None, low=None, avg7=None, avg30=None):
    return {"trend": trend, "avg": avg, "low": low, "avg7": avg7, "avg30": avg30}


def test_a_normal_card_keeps_its_trend():
    c = combine(guide(10, 9, 7, 9.5, 10.5))
    assert (c.value, c.basis, c.confidence, c.flags, c.state) == (10, "trend", "high", (), "normal")
    assert c.low == 9 and c.high == 10


def test_a_trend_far_from_its_averages_is_replaced():
    c = combine(guide(100, 12, 5, 9, 16))
    assert c.value == pytest.approx(12) and c.basis == "average" and c.confidence == "medium"
    assert combine(guide(23, 12, 5, 9, 16)).value == 23  # 1.9 times is still normal


def test_low_offer_corrects_only_with_support():
    lonely = combine(guide(2, 2.2, 90, 2, 2))  # one absurd offer
    assert lonely.value == 2 and lonely.confidence == "medium" and lonely.flags == ("below lowest offer",)
    supported = combine(guide(2, 80, 90, 2, 2))
    assert supported.value == 80 and supported.confidence == "low" and (supported.low, supported.high) == (2, 90)


def test_sealed_without_averages():
    agree = combine(guide(50, 60, 45), sealed=True)
    assert (agree.value, agree.confidence, agree.flags) == (50, "medium", ("one source only",))
    assert combine(guide(50, 60, 45), sealed=True, us_eur=80).confidence == "high"
    differ = combine(guide(0.2, 6, 5), sealed=True)
    assert (differ.value, differ.basis) == (5, "median")
    alone = combine(guide(900, None, 400), sealed=True, contents=300)
    assert (alone.value, alone.confidence) == (400, "low")


def test_own_history_is_used_from_seven_days_on():
    assert combine(guide(300, 310, 60), sealed=True, history=[100] * 6).value == 300
    c = combine(guide(300, 310, 60), sealed=True, history=[100] * 7)
    assert c.value == 100 and c.basis == "average"


def test_without_a_european_sale_the_fallbacks_are_marked():
    assert combine({}, sealed=True, contents=120, us_eur=500).basis == "derived from contents"
    c = combine(guide(low=3), us_eur=10)
    assert c.value == pytest.approx(9.7) and c.state == "converted" and c.confidence == "low"
    offer = combine(guide(low=3))
    assert offer.value is None and offer.state == "offer_only" and offer.confidence == "none"
    assert combine({}).state == "none"


def test_an_unproven_version_never_shows_the_expensive_price():
    group = [combine(guide(2, 2, 2, 2, 2)), combine(guide(900, 900, 800, 900, 900)), combine({})]
    c = unconfirmed(group)
    assert c.value == 2 and (c.low, round(c.high)) == (2, 900) and c.confidence == "low" and c.flags[0] == rule.UNCONFIRMED
    assert unconfirmed([combine({}), combine(guide(low=4))]).state == "offer_only"


def test_any_input_gives_a_sane_answer():
    rng = random.Random(1)
    pick = lambda: rng.choice([None, 0, 10 ** rng.uniform(-2, 4)])  # noqa: E731
    for _ in range(5000):
        g = guide(pick(), pick(), pick(), pick(), pick())
        c = combine(g, sealed=rng.random() < .5, us_eur=pick(), contents=pick(), history=[5.0] * rng.choice([0, 3, 9]))
        if c.value is None:
            assert c.low is c.high is None and c.confidence == "none"
        else:
            assert 0 < c.low <= c.value * (1 + 1e-9) and c.value <= c.high * (1 + 1e-9) and math.isfinite(c.value)
            assert c.confidence in ("high", "medium", "low")
