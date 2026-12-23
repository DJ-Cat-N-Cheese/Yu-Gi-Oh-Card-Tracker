"""Money, sealed products and openings use the price that Home and the collection show. All cards and prices are invented."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.core.utils import generate_variant_id
from src.services import results_service, updates
from src.services.ledger.model import ItemRef
from src.services.ledger.service import LedgerService
from src.services.market_values import CardRef
from src.services.price_chart import price_chart
from src.services.printing_ids import PrintingIds
from src.services.sealed import prices as sealed_prices
from src.services.sealed.prices import CollectedPrices
from src.services.sealed.products import ProductInput, ProductService
from src.services.sealed.yugioh import CardInput
from tests.test_market_values import CARDS, DAY, OPEN, PLAIN, catalog, collection, prices as market, run, world  # noqa: F401
from tests.test_price_series import cardmarket
from tests.test_shown_price import record, shown  # noqa: F401

BEFORE = "2026-05-10"  # the last day of the old history


def item(ref):
    return CardInput(card_id=ref.card_id, variant_id=ref.variant_id, name="Test", set_code=ref.set_code, rarity=ref.rarity, image_id=ref.image_id).item()


@pytest.fixture
def quotes(world, shown, tmp_path, monkeypatch):  # noqa: F811
    """As in an installation that is updated: an old history that ended months ago, and the collected prices of today."""
    subject = {"kind": "variant", "card_id": str(PLAIN.card_id), "variant_id": PLAIN.variant_id}
    world.history.add_points([{"subject": subject, "source": "cardmarket-priceguide", "currency": "EUR", "price_type": "trend",
                               "observed_at": BEFORE, "price": 7.0}])
    adapter = CollectedPrices(lambda: shown)
    monkeypatch.setattr(sealed_prices, "price_adapter", adapter)
    monkeypatch.setattr(updates, "shown_prices", shown)
    return adapter


@pytest.fixture
def today(monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return cls.fromisoformat(DAY)

    monkeypatch.setattr(results_service, "date_type", Today)


def test_today_is_what_every_list_shows(world, shown, quotes):  # noqa: F811
    run(world)
    for ref in (PLAIN, OPEN):
        now, found = shown.table({}).of(ref), quotes.quote(item(ref), DAY)
        assert (found.amount, found.low, found.high, found.price_date) == (now.cents, now.low, now.high, now.date)
    assert quotes.quote(item(PLAIN), DAY).confidence == "high" and quotes.quote(item(OPEN), DAY).confidence == "low"
    assert quotes.quote(item(PLAIN), DAY).rule == "combined-3"


def test_a_past_day_has_the_prices_of_that_day_and_before_the_collection_the_old_ones(world, quotes):  # noqa: F811
    earlier = (date.fromisoformat(DAY) - timedelta(days=3)).isoformat()
    world.archive.store(cardmarket(earlier, market(0.5)))
    run(world)
    assert quotes.quote(item(PLAIN), earlier).amount == 1500
    assert quotes.quote(item(PLAIN), DAY).amount == 3000
    old = quotes.quote(item(PLAIN), "2026-05-12")
    assert (old.amount, old.price_date, old.rule) == (700, BEFORE, "history-1")
    assert quotes.quote(item(PLAIN), "2026-08-01").amount is None  # known on neither side


def test_the_result_agrees_with_the_collection(world, shown, quotes, today, tmp_path):  # noqa: F811
    world.archive.store({**cardmarket(DAY, {**market(), 1005: {"low": 4.0}, 1006: {}}), "published_at": f"{DAY}T23"})
    run(world)
    held = [(3, PLAIN.set_code, PLAIN.rarity, 2), (4, "MIX-EN004", "Secret Rare", 3), (5, "PLN-EN005", "Ultra Rare", 1), (9, "XXX-EN009", "Rare", 4)]
    world.files.save_collection(collection(*held), "Main.json")
    table = shown.table({9: 250})  # the page shows the price of the card, but does not add it
    counted = [table.of(CardRef(number, code, rarity, None, f"own{number}")) for number, code, rarity, _ in held]
    assert counted[3].of_card
    results = results_service.ResultsService(LedgerService(str(tmp_path / "ledger.jsonl")), world.files).results()
    assert results.totals.money["held_value"] == sum(one.cents * copies for one, (*_, copies) in zip(counted, held) if not one.of_card)
    assert results.totals.unknown["value_held"] == 4 and results.price_rule == "combined-3"
    days = [one.date for one in counted if not one.of_card]
    assert (results.prices_from, results.prices_to) == (min(days), max(days))


def test_prices_that_are_months_old_count_and_say_their_day(world, shown, quotes, today, tmp_path):  # noqa: F811
    """No prices were collected yet: Home shows the old ones, so Money does too."""
    world.files.save_collection(collection((PLAIN.card_id, PLAIN.set_code, PLAIN.rarity, 2)), "Main.json")
    subject = {"kind": "variant", "card_id": str(PLAIN.card_id), "variant_id": f"own{PLAIN.card_id}"}
    world.history.add_points([{"subject": subject, "source": "cardmarket-priceguide", "currency": "EUR", "price_type": "trend",
                               "observed_at": BEFORE, "price": 7.0}])
    results = results_service.ResultsService(LedgerService(str(tmp_path / "ledger.jsonl")), world.files).results()
    assert (results.totals.money["held_value"], results.prices_from, results.prices_to) == (1400, BEFORE, BEFORE)


def test_a_cheapest_offer_says_what_it_is(world, quotes):  # noqa: F811
    lonely = {**market(), **{2000 + n: {"low": 1.5} for n in range(1, CARDS + 1)}, **{3000 + n: {} for n in range(1, CARDS + 1)}}
    world.archive.store({**cardmarket(DAY, lonely), "published_at": f"{DAY}T23"})
    run(world)
    found = quotes.quote(item(OPEN), DAY)
    assert (found.amount, found.confidence, found.sources[0]["price_type"]) == (150, "low", "lowest offer") and "offer" in found.notes[0]


def test_a_copy_saved_without_its_picture_number_has_the_price_of_its_printing(world, shown):  # noqa: F811
    """Its id in the collection is another one than in the catalog, where Home looks."""
    card = SimpleNamespace(card_sets=[
        SimpleNamespace(set_code="OLD-EN007", set_rarity="Super Rare", image_id=70, variant_id="first"),
        SimpleNamespace(set_code="OLD-EN007", set_rarity="Super Rare", image_id=71, variant_id="second"),
        SimpleNamespace(set_code="OLD-EN007", set_rarity="Rare", image_id=70, variant_id="rare")])
    for variant, price in (("first", 9.0), ("second", 4.0)):
        world.history.add_points([{"subject": {"kind": "variant", "card_id": "7", "variant_id": variant}, "source": "cardmarket-priceguide",
                                   "currency": "EUR", "price_type": "trend", "observed_at": BEFORE, "price": price}])
    quotes = CollectedPrices(lambda: shown, {7: card}.get)

    def amounts(code, rarity, picture, day=DAY):
        return quotes.quote(item(CardRef(7, code, rarity, picture, "own-id")), day).amount

    assert amounts("OLD-EN007", "Super Rare", None) == amounts("OLD-EN007", "Super Rare", None, BEFORE) == 900
    assert amounts("OLD-DE007", "Super Rare", 71) == 400  # the same printing in German, the second artwork
    assert amounts("OLD-EN007", "Rare", None) is None and amounts("OLD-EN007", "Super Rare", 99) is None


def test_a_price_recorded_under_the_id_of_the_file_counts_everywhere(world, shown, quotes):  # noqa: F811
    cards = SimpleNamespace(times_shown={}, get_card={card.id: card for card in catalog()}.get)
    world.history.printing_ids = PrintingIds(lambda: cards)
    stored = CardRef(OPEN.card_id, OPEN.set_code, OPEN.rarity, None, generate_variant_id(OPEN.card_id, OPEN.set_code, OPEN.rarity))
    record(world, 9.0, stored)
    for ref in (OPEN, stored):
        assert (shown.table({}).of(ref).cents, quotes.quote(item(ref), DAY).amount) == (900, 900)
        assert price_chart(shown, ref)["series"][0]["points"][-1]["value"] == 9.0
        line, = world.history.query(card_id=str(ref.card_id), variant_id=ref.variant_id)
        assert line["subject"]["variant_id"] == ref.variant_id  # as it was asked for
    assert [line["subject"]["variant_id"] for line in world.history.latest(card_id="3") if line["source"] == "manual"] == [OPEN.variant_id]
    run(world)  # the calculation finds it too, where the market is not sure
    assert shown.table({}).of(OPEN).cents == 900


def test_a_closed_product_has_the_collected_price_of_its_number(world, quotes, tmp_path):  # noqa: F811
    run(world)
    ledger = LedgerService(str(tmp_path / "ledger.jsonl"))
    products = ProductService(ledger)

    def add(name, kind="booster_box", **ids):
        return products.get(products.create(ProductInput(name=name, type=kind, external_ids=ids)).result["id"])

    box = add("My own name for it", cardmarket="9001")
    other = add("Not in the list")
    booster = add("One booster", "booster_pack", cardmarket="9003")
    known = {one.id: one for one in (box, other, booster)}
    world.book.sealed_number = lambda key: int(known[key].external_ids.get("cardmarket", -1)) if key in known else int(key.removeprefix("cm-"))
    assert quotes.quote(box.item(), DAY).amount == 6000 and quotes.quote(box.item(), DAY).rule == "combined-3"
    assert quotes.quote(other.item(), DAY).amount is None
    assert quotes.quote(booster.item(), DAY).amount is None  # only an offer, and then it is a share of its box
    result = world.history.add_points([{"subject": {"kind": "product", "name": other.name}, "source": "manual", "currency": "EUR", "price_type": "market",
                               "observed_at": "2026-12-20", "price": 12.0}])
    assert not result["rejected"], result
    assert quotes.quote(other.item(), DAY).amount == 1200


def test_a_mere_offer_is_shown_like_on_the_page_of_the_set_but_counts_nowhere(world, shown, quotes, today, tmp_path, monkeypatch):  # noqa: F811
    from src.api import routes_sealed
    from src.services.sealed import shop_products

    run(world)
    products = ProductService(LedgerService(str(tmp_path / "ledger.jsonl")))
    tin = products.create(ProductInput(name="Mine", type="tin", external_ids={"cardmarket": "9003"})).result["id"]
    products.add_stock(tin, 2, "2026-12-01", total="4.00")
    world.book.sealed_number = lambda key: 9003 if key == tin else int(key.removeprefix("cm-"))
    monkeypatch.setattr(routes_sealed, "date_type", results_service.date_type)
    [row] = routes_sealed._rows(service=products)
    assert row.price.amount is None and (row.offer.amount, row.offer.date) == ("5.00", DAY)
    # The set says the same of it.
    monkeypatch.setattr(shop_products, "product_service", products)
    monkeypatch.setattr(world.book, "products_of_set", lambda ref: [{"id": 9003, "name": "Mixed Set Tin", "category": "Yugioh Tins"}])
    [listed] = shop_products.of_set(shown, "MIX~mixed-set")
    assert (listed.price.cents, listed.price.state, listed.price.date) == (500, "offer_only", DAY)
    # What it is worth stays unknown.
    assert products.stock(day=DAY)[0].price.amount is None
    # With a price there is no offer beside it.
    assert not world.history.add_points([{"subject": {"kind": "product", "name": "Mine"}, "source": "manual", "currency": "EUR",
                                          "price_type": "market", "observed_at": "2026-12-20", "price": 12.0}])["rejected"]
    [row] = routes_sealed._rows(service=products)
    assert (row.price.amount, row.offer) == ("12.00", None) and shop_products.of_set(shown, "MIX~mixed-set")[0].price.cents == 1200


def test_a_price_entered_by_hand_counts_until_a_source_has_one(world, quotes, tmp_path):  # noqa: F811
    run(world)
    products = ProductService(LedgerService(str(tmp_path / "ledger.jsonl")))
    tin = products.get(products.create(ProductInput(name="Old tin", type="tin")).result["id"])
    world.book.sealed_number = lambda key: -1

    def add(source, day, price):
        done = world.history.add_points([{"subject": {"kind": "product", "name": tin.name}, "source": source, "currency": "EUR",
                                          "price_type": "trend", "observed_at": day, "price": price}])
        assert not done["rejected"], done

    add("cardmarket-priceguide", "2026-03-01", 50.0)
    assert quotes.quote(tin.item(), DAY).amount is None  # an old price of a source says nothing about today
    add("manual", "2026-04-01", 30.0)
    add("manual", "2026-06-01", 35.0)
    found = quotes.quote(tin.item(), DAY)
    assert (found.amount, found.price_date, found.confidence) == (3500, "2026-06-01", "low")
    assert quotes.quote(tin.item(), "2026-08-01").amount is None  # what a past day was worth does not change
    add("manual", "2026-12-10", 20.0)
    add("cardmarket-priceguide", "2026-12-20", 60.0)
    found = quotes.quote(tin.item(), DAY)
    assert (found.amount, found.price_date) == (6000, "2026-12-20")  # not the lower one of the two


def test_an_own_price_stays_when_the_product_is_renamed(world, quotes, tmp_path):  # noqa: F811
    run(world)
    products = ProductService(LedgerService(str(tmp_path / "ledger.jsonl")))
    world.book.sealed_number = lambda key: -1
    made = products.create(ProductInput(name="Old tin", type="tin")).result["id"]
    done = world.history.add_points([{"subject": {"kind": "product", "name": "Old tin", "product": made}, "source": "manual", "currency": "EUR",
                                      "price_type": "trend", "observed_at": "2026-12-20", "price": 35.0}])
    assert not done["rejected"], done
    products.update(made, ProductInput(name="Tin of 2026", type="tin"))
    assert quotes.quote(products.get(made).item(), DAY).amount == 3500
    assert world.history.query(product="old tin") and world.history.query(product=made)


def test_broken_prices_never_stop_recording(quotes, shown, monkeypatch):  # noqa: F811
    def broken(of_cards):
        raise OSError("broken")

    monkeypatch.setattr(shown, "table", broken)
    assert quotes.quote(item(PLAIN), DAY).amount is None
    assert quotes.quote(ItemRef(kind="sealed", key="sp-1", label="x"), DAY).amount is None
