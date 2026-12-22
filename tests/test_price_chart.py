"""The prices of one printing over time, as the web app draws them."""

import pytest

from src.core.audit import audit
from src.core.models import ApiCard
from src.services.market_values import CardRef
from src.services.price_chart import price_chart, printing_ref
from src.services.pricing_service import PricingService
from src.services.shown_price import ShownPrices

CARD = 1001
PRINTING = CardRef(CARD, "AAA-EN001", "Rare", None, "v1")


@pytest.fixture
def pricing(tmp_path):
    audit.set_directory(str(tmp_path / "audit"))
    yield PricingService(str(tmp_path / "daily.json"), str(tmp_path / "offers.json"))
    audit.set_directory(None)


def add(pricing, day, price, *, variant="v1", source="cardmarket-priceguide", currency="EUR", kind="trend", extra=None):
    subject = {"kind": "variant", "card_id": str(CARD), "variant_id": variant} if variant else {"kind": "card", "card_id": str(CARD)}
    point = {"subject": subject, "source": source, "currency": currency, "price_type": kind, "observed_at": day, "price": price}
    result = pricing.history.add_points([{**point, **({"extra": extra} if extra else {})}])
    assert not result["rejected"], result


def test_the_line_ends_with_the_price_of_the_lists(pricing):
    add(pricing, "2026-01-01", 3.0, source="manual")
    add(pricing, "2026-01-02", 4.0)
    add(pricing, "2026-01-02", 9.0, source="manual")  # the price guide counts more on the same day
    add(pricing, "2026-01-03", 2.0, source="cardmarket-offer", kind="offer")
    add(pricing, "2026-01-02", 99.0, variant="other")
    line, = price_chart(ShownPrices(pricing), PRINTING)["series"]
    assert [(point["date"], point["value"], point["confidence"]) for point in line["points"]] == [
        ("2026-01-01", 3.0, "high"), ("2026-01-02", 4.0, "high"), ("2026-01-03", 2.0, "medium")]
    assert (line["currency"], line["kind"], line["starts_on"]) == ("EUR", "combined", "2026-01-01")
    assert line["points"][-1]["value"] == pricing.market_price(CARD, "v1")


def test_a_price_known_only_for_the_card_is_uncertain(pricing):
    add(pricing, "2026-01-02", 1.5, variant=None, source="ygoprodeck-cardmarket")
    add(pricing, "2026-01-02", 1.8, variant=None, source="ygoprodeck-tcgplayer", currency="USD", kind="market")
    euro, dollar = price_chart(ShownPrices(pricing), PRINTING)["series"]
    assert euro["points"][0]["confidence"] == dollar["points"][0]["confidence"] == "low"
    assert euro["points"][0]["value"] == pricing.market_price(CARD, "v1") and dollar["currency"] == "USD"


def test_purchases_are_events_and_no_prices(pricing):
    add(pricing, "2026-01-05", 7.0, source="purchase", kind="purchase", extra={"order_id": "O1", "quantity": 2})
    chart = price_chart(ShownPrices(pricing), PRINTING)
    assert chart["series"] == []
    assert chart["events"] == [{"date": "2026-01-05", "type": "purchase", "quantity": 2, "amount": 7.0, "currency": "EUR", "reference": "O1"}]


def test_time_and_number_of_points_are_limited_and_the_newest_stays(pricing):
    for day in range(1, 29):
        add(pricing, f"2026-02-{day:02}", float(day))
    chart = price_chart(ShownPrices(pricing), PRINTING, "2026-02-05", "2026-02-24", 7)
    line, = chart["series"]
    assert len(line["points"]) == 7 and line["points"][-1]["date"] == "2026-02-24" and line["points"][0]["date"] >= "2026-02-05"
    assert line["starts_on"] == "2026-02-01"
    assert chart["revision"] != price_chart(ShownPrices(pricing), PRINTING)["revision"]


def test_the_printing_is_found_by_what_the_page_knows():
    card = ApiCard(id=CARD, name="Azure", type="Effect Monster", frameType="effect", desc="", race="Dragon", card_sets=[
        {"set_name": "A", "set_code": "AAA-EN001", "set_rarity": "Rare", "variant_id": "plain"},
        {"set_name": "A", "set_code": "AAA-EN001", "set_rarity": "Rare", "variant_id": "other-art", "image_id": 7}])
    assert printing_ref(card, CARD, "aaa-en001 ", "rare").variant_id == "plain"
    assert printing_ref(card, CARD, "AAA-EN001", "Rare", 7).variant_id == "other-art"
    assert printing_ref(card, CARD, "BBB-EN001", "Rare").variant_id == printing_ref(None, CARD, "BBB-EN001", "Rare").variant_id != "plain"
