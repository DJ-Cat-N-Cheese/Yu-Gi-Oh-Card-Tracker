"""Every list, deck and chart shows the combined price; the recorded prices only where it does not exist."""

import json

import pytest

from src.core.models import ApiCard
from src.services import app_data, deck_summary, updates
from src.services.market_values import CardRef
from src.services.price_chart import price_chart
from src.services.pricing_service import PricingService
from src.services.shown_price import ShownPrices
from tests.test_market_values import DAY, OPEN, PLAIN, catalog, collection, run, world  # noqa: F401


@pytest.fixture
def shown(world, tmp_path):  # noqa: F811
    pricing = PricingService(str(tmp_path / "prices.json"), str(tmp_path / "offers.json"))
    pricing.history = world.history
    world.history.add_listener(pricing._invalidate_views)
    return ShownPrices(pricing, world.book)


def record(world, price, ref=PLAIN, source="manual", **more):  # noqa: F811
    subject = {"kind": "variant", "card_id": str(ref.card_id), "variant_id": ref.variant_id}
    result = world.history.add_points([{"subject": subject, "source": source, "currency": "EUR", "price_type": "market",
                                        "observed_at": "2026-12-20", "price": price, **more}])
    assert not result["rejected"], result


def test_before_the_first_calculation_the_recorded_price_is_shown_and_then_the_combined_one(world, shown):  # noqa: F811
    record(world, 7.0)
    assert (shown.table({}).of(PLAIN).cents, shown.table({}).of(PLAIN).state) == (700, "normal")
    before = shown.stamp()
    run(world)
    now = shown.table({}).of(PLAIN)
    assert (now.cents, now.state, now.date) == (3000, "normal", DAY) and shown.stamp() != before


def test_the_same_price_as_the_page_of_the_card(world, shown):  # noqa: F811
    run(world)
    for ref in (PLAIN, OPEN):
        price = world.book.values([ref])[0].price
        found = shown.table({}).of(ref)
        assert (found.cents, found.state, found.low, found.high) == (
            round(price.value * 100), price.state, round(price.low * 100), round(price.high * 100))
    assert shown.table({}).of(OPEN).cents == 200  # never the 50 euro of the version it may not be


def test_a_price_somebody_records_counts_at_once_where_the_market_is_not_sure(world, shown):  # noqa: F811
    run(world)
    record(world, 44.0, OPEN)
    record(world, 44.0, PLAIN)
    assert (shown.table({}).of(OPEN).cents, shown.table({}).of(OPEN).state) == (4400, "medium")
    assert shown.table({}).of(PLAIN).cents == 3000


def test_a_printing_newer_than_the_calculation_keeps_its_recorded_price(world, shown):  # noqa: F811
    run(world)
    new = CardRef(3, "NEW-EN001", "Rare", None, "new3")
    record(world, 5.0, new)
    assert shown.table({}).of(new).cents == 500 and shown.table({}).of(CardRef(3, "NEW-EN002", "Rare", None, "x")).state == "none"


def test_the_price_of_the_card_only_where_nothing_else_is_known(world, shown):  # noqa: F811
    run(world)
    new, of_cards = CardRef(3, "NEW-EN001", "Rare", None, "new3"), {3: 150}
    now = shown.table(of_cards)
    assert (now.of(new).cents, now.of(new).state, now.of(new).of_card) == (150, "card", True) and now.of(PLAIN).cents == 3000
    record(world, 5.0, new)
    assert (shown.table(of_cards).of(new).cents, shown.table(of_cards).of(new).state) == (500, "normal")


def test_no_dollar_amount_becomes_a_price(shown):
    card = ApiCard(id=7, name="A", type="Spell Card", frameType="spell", desc="", race="Normal",
                   card_prices=[{"cardmarket_price": "0.00", "tcgplayer_price": "9.00", "coolstuffinc_price": "8.00"}],
                   card_sets=[{"set_name": "S", "set_code": "S-EN001", "set_rarity": "Rare", "set_price": "7.00", "variant_id": "v"}])
    built = json.loads(app_data.build_prices(app_data.build_catalog([card], []), shown).body)
    assert built["cents"] == [None]


def test_without_any_market_price_the_recorded_ones_stay(world, shown, monkeypatch):  # noqa: F811
    record(world, 7.0)
    columns = {"card_id": [3], "set_code": [PLAIN.set_code], "rarity": [PLAIN.rarity], "state": ["none"]}
    monkeypatch.setattr(world.book, "current", lambda: {"version": "v", "price_date": None, "printings": columns})
    assert shown.table({}).of(PLAIN).cents == 700


def test_lists_decks_and_the_end_of_the_line_agree(world, shown):  # noqa: F811
    run(world)
    cards = [ApiCard(id=card.id, name=card.name, type="Effect Monster", frameType="effect", desc="", race="Dragon", card_sets=[
        {"set_name": "S", "set_code": p.set_code, "set_rarity": p.set_rarity, "variant_id": p.variant_id} for p in card.card_sets])
        for card in catalog()]
    built = app_data.build_prices(app_data.build_catalog(cards, []), shown)
    body = json.loads(built.body)
    at = [(card.id, p.variant_id) for card in cards for p in card.card_sets].index((3, "plain3"))
    line = next(s for s in price_chart(shown, PLAIN)["series"] if s["kind"] == "combined")
    assert body["cents"][at] == 3000 and body["states"][body["state"][at]] == "normal"
    assert line["points"][-1]["value"] == 30.0 and line["link_confirmed"]
    price = deck_summary.Prices(shown, deck_summary.catalog_of(cards)).of(3)
    assert (str(price.amount), price.exact, price.state) == ("2", True, "low")  # the cheapest printing, and that it is not sure


def test_an_open_version_has_a_range_in_the_chart_and_no_line(world, shown):  # noqa: F811
    run(world)
    line = next(s for s in price_chart(shown, OPEN)["series"] if s["kind"] == "combined")
    assert not line["link_confirmed"]
    assert [(p["value"], p["low"], p["high"]) for p in line["points"]] == [(None, 2.0, 50.0)]


def test_open_pages_load_new_values_when_they_are_calculated(monkeypatch):
    told = []
    monkeypatch.setattr(updates.live, "publish", lambda *news: told.append(news))
    for state in ("running", "done"):
        updates._tell_jobs({"key": "values", "title": "Values", "state": state, "progress": "", "result": {}, "error": None})
    assert ("changes", "changed", {"areas": ["app", "decks", "sealed"]}) in told


def test_printings_of_a_collection_that_the_catalog_does_not_have_are_listed_beside_it(world, shown):  # noqa: F811
    """Money finds their price by code and rarity; the collection page must find the same."""
    own = CardRef(3, "OWN-EN001", "Rare", None, "own3")
    record(world, 12.0, own)
    world.files.save_collection(collection((3, "OWN-EN001", "Rare", 1)), "Main.json")
    run(world)
    assert shown.table({}).of(own).cents == 1200
    card = ApiCard(id=3, name="A", type="Spell Card", frameType="spell", desc="", race="Normal", card_sets=[
        {"set_name": "S", "set_code": p.set_code, "set_rarity": p.set_rarity, "variant_id": p.variant_id} for p in catalog()[2].card_sets])
    built = json.loads(app_data.build_prices(app_data.build_catalog([card], []), shown).body)
    other = built["unlisted"]
    at = other["code"].index("OWN-EN001")
    assert (other["card_id"][at], other["rarity"][at], other["cents"][at], built["states"][other["state"][at]]) == (3, "Rare", 1200, "medium")
    assert "MIX-EN003" not in other["code"]  # the catalog's printings have their price in the columns
