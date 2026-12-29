"""Which sealed products belong to a set, and what the page of a set gets of them. All sets, products and prices are invented."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from src.services import market_links
from src.services.catalog_sets import SetMatcher
from src.services.sealed import shop_products
from src.services.ledger.model import Valuation
from src.services.sealed import products as sealed_products
from src.services.sealed.products import SealedProduct, Stock
from src.services.set_products import products_of_sets
from src.services.shown_price import ShownPrices
from src.services.sources import write_json
from tests.test_market_values import DAY, run, world  # noqa: F401


def registry(*sets):
    return [{"id": ref, "code": ref.split("~")[0], "name": name, "primary": i == 0 or ref.split("~")[0] != sets[i - 1][0].split("~")[0]}
            for i, (ref, name) in enumerate(sets)]


def matched(sets, cards, products, singles):
    """``cards``: (set name, code) -> card names, ``products``: number -> (name, expansion), ``singles``: expansion -> card names."""
    held = {key: SimpleNamespace(name=key[0], cards=names) for key, names in cards.items()}
    catalog = [SimpleNamespace(id=n, name=name, card_sets=[SimpleNamespace(set_name=key[0], set_code=f"{key[1]}-EN{n:03}", set_rarity="Rare")
                                                          for key, one in held.items() if name in one.cards])
               for n, name in enumerate(sorted({name for names in cards.values() for name in names}))]
    sealed = [{"idProduct": n, "name": name, "idExpansion": expansion, "categoryName": "Yugioh Display"} for n, (name, expansion) in products.items()]
    listed = [{"idProduct": 1000 * e + i, "idExpansion": e, "name": name} for e, names in singles.items() for i, name in enumerate(names)]
    of_cards = market_links.sets_of(catalog)
    return products_of_sets(sealed, listed, of_cards, market_links.match_expansions(listed, sealed, of_cards), registry(*sets))


def names(prefix, count):
    return [f"{prefix} {chr(65 + n // 26)}{chr(65 + n % 26)}" for n in range(count)]


LANTERN, HARBOR = names("Lantern Card", 20), names("Harbor Card", 20)


def test_the_name_and_the_cards_say_the_same():
    found = matched([("LNTR~lantern-dawn", "Lantern Dawn"), ("HRBR~harbor-dusk", "Harbor Dusk")],
                    {("Lantern Dawn", "LNTR"): LANTERN, ("Harbor Dusk", "HRBR"): HARBOR},
                    {1: ("Lantern Dawn Booster Box", 1), 2: ("Lantern Dawn Booster", 1), 3: ("Lantern Dawn Sneak Peek Kit", 1), 4: ("Harbor Dusk Booster Box", 2)},
                    {1: LANTERN, 2: HARBOR})
    assert found == {1: ["LNTR~lantern-dawn"], 2: ["LNTR~lantern-dawn"], 3: ["LNTR~lantern-dawn"], 4: ["HRBR~harbor-dusk"]}


def test_a_part_of_a_name_is_not_enough():
    sets = [("LNTR~lantern-dawn", "Lantern Dawn"), ("LND2~lantern-dawn-2", "Lantern Dawn 2")]
    found = matched(sets, {("Lantern Dawn", "LNTR"): LANTERN, ("Lantern Dawn 2", "LND2"): HARBOR},
                    {1: ("Lantern Dawn 2 Booster Box", 2), 2: ("Lantern Dawn 3 Booster Box", 3), 3: ("Dawn Booster Box", 4), 4: ("Lantern Dawn Collection", 5)},
                    {1: LANTERN, 2: HARBOR})
    assert found == {1: ["LND2~lantern-dawn-2"]}


def test_the_reprint_of_a_set_is_a_set_of_its_own():
    sets = [("LNTR~lantern-dawn", "Lantern Dawn"), ("LNTR~lantern-dawn-25th-anniversary-edition", "Lantern Dawn (25th Anniversary Edition)")]
    found = matched(sets, {(name, "LNTR"): LANTERN for _, name in sets},
                    {1: ("Lantern Dawn Booster Box", 1), 2: ("Lantern Dawn (25th Anniversary Edition) Booster Box", 2)}, {1: LANTERN, 2: LANTERN})
    assert found == {1: [sets[0][0]], 2: [sets[1][0]]}


def test_a_special_edition_is_shown_under_its_main_set_too_but_only_with_the_same_code():
    sets = [("LNTR~lantern-dawn", "Lantern Dawn"), ("LNTR~lantern-dawn-special-edition", "Lantern Dawn: Special Edition"),
            ("OTHR~lantern-dawn-super-edition", "Lantern Dawn: Super Edition")]
    found = matched(sets, {}, {1: ("Lantern Dawn: Special Edition", 1), 2: ("Lantern Dawn: Super Edition", 2), 3: ("Lantern Dawn Booster", 3)}, {})
    assert found == {1: [sets[1][0], sets[0][0]], 2: [sets[2][0]], 3: [sets[0][0]]}


def test_what_two_sets_could_be_meant_by_is_left_out():
    assert matched([("TWNA~twin", "Twin Stars"), ("TWNB~twin", "Twin Stars")], {}, {1: ("Twin Stars Booster Box", 1)}, {}) == {}
    # One expansion with the cards of two sets, and a name that is neither of theirs.
    sets = [("LNTR~lantern-dawn", "Lantern Dawn"), ("HRBR~harbor-dusk", "Harbor Dusk")]
    cards = {("Lantern Dawn", "LNTR"): LANTERN, ("Harbor Dusk", "HRBR"): HARBOR}
    assert matched(sets, cards, {1: ("Night Double Box", 1)}, {1: LANTERN + HARBOR}) == {}


def test_cards_of_another_set_speak_against_the_name():
    sets = [("LNTR~lantern-dawn", "Lantern Dawn")]
    cards = {("Lantern Dawn", "LNTR"): LANTERN}
    assert matched(sets, cards, {1: ("Lantern Dawn Booster Box", 1)}, {1: HARBOR}) == {}
    assert matched(sets, cards, {1: ("Lantern Dawn Booster Box", 1)}, {}) == {1: ["LNTR~lantern-dawn"]}  # no cards there: the whole name is enough


def test_few_equal_cards_do_not_outweigh_another_name():
    sets = [("LNTR~lantern-dawn", "Lantern Dawn")]
    few = LANTERN[:8]
    assert matched(sets, {("Lantern Dawn", "LNTR"): few}, {1: ("Quite Another Box", 1)}, {1: few}) == {}
    assert matched(sets, {("Lantern Dawn", "LNTR"): LANTERN}, {1: ("Quite Another Box", 1)}, {1: LANTERN}) == {1: ["LNTR~lantern-dawn"]}


@pytest.mark.parametrize("name", ["Lantern Dawn (Korean) Booster Box", "Lantern Dawn Booster Box (non-sealed)", "Lantern Dawn Value Box"])
def test_asian_opened_and_mixed_products_are_left_out(name):
    assert matched([("LNTR~lantern-dawn", "Lantern Dawn")], {("Lantern Dawn", "LNTR"): LANTERN}, {1: (name, 1)}, {1: LANTERN}) == {}


def test_a_set_that_could_be_several_expansions_gets_none_by_its_cards():
    sets, cards = [("LNTR~lantern-dawn", "Lantern Dawn")], {("Lantern Dawn", "LNTR"): LANTERN}
    assert matched(sets, cards, {1: ("Quite Another Box", 1)}, {1: LANTERN}) == {1: ["LNTR~lantern-dawn"]}
    assert matched(sets, cards, {1: ("Quite Another Box", 1), 2: ("One More Box", 2)}, {1: LANTERN, 2: LANTERN}) == {}


PLAIN = "PLN~plain-set"


def mine(ref, number, copies=0, **more):
    return Stock(SealedProduct(id=ref, name=f"Mine {ref}", type="booster_box", external_ids={"cardmarket": number}, **more), sealed=copies)


@pytest.fixture
def shop(world, monkeypatch):  # noqa: F811
    from src.api import routes_sets
    from src.services import updates

    sets = registry((PLAIN, "Plain Set"), ("PLN~plain-set-two", "Plain Set Two"), ("MIX~mixed-set", "Mixed Set"), ("NONE~nothing", "Nothing"))

    async def all_sets():
        return sets

    async def info(code):
        return next((one for one in sets if code in (one["id"], one["code"])), None)

    service = world.job.catalog()
    service.get_all_sets_info, service.get_set_info, service.set_matcher = all_sets, info, lambda: SetMatcher(sets)
    own = []
    monkeypatch.setattr(routes_sets, "ygo_service", service)
    monkeypatch.setattr(updates, "shown_prices", ShownPrices(None, world.book))
    monkeypatch.setattr(shop_products, "product_service", SimpleNamespace(stock=lambda with_prices: own))
    world.own = own
    world.get = lambda ref, **params: world.api.get(f"/api/v1/db/sets/{ref}/products", params=params)
    return world


def test_the_products_of_a_set_over_http(shop):
    before = shop.get(PLAIN).json()
    assert (before["ready"], before["products"]) == (False, [])  # the updates have not run yet
    run(shop)
    shop.own += [mine("sp-0", "9001"), mine("sp-1", "9001", copies=2, picture="sp-1.jpg"), mine("sp-2", "9001", copies=1)]
    answer = shop.get(PLAIN).json()
    box, case = answer["products"]
    assert answer["ready"] and (box["id"], box["name"], box["type"]) == ("cm-9001", "Plain Set Booster Box", "booster_box")
    assert box["price"] == {"amount": "60.00", "currency": "EUR", "state": box["price"]["state"], "date": "2026-12-30"}
    # Every one of them, for example a German and an English box. Those with copies first.
    assert [(one["id"], one["copies"], one["picture"]) for one in box["own"]] == [("sp-1", 2, "sp-1.jpg"), ("sp-2", 1, None), ("sp-0", 0, None)]
    assert box["url"].endswith("9001")
    assert (case["type"], case["own"]) == ("case", [])
    [booster] = shop.get("MIX").json()["products"]  # only somebody's offer
    assert (booster["price"]["amount"], booster["price"]["state"]) == ("5.00", "offer_only")
    assert shop.get("NONE").json() == {"set": {"id": "NONE~nothing", "name": "Nothing"}, "same_code": [], "ready": True, "products": []}
    assert shop.get("XXXX").status_code == 404


def test_the_name_tells_the_sets_of_a_code_apart(shop):
    run(shop)
    assert len(shop.get("PLN", name="Plain Set").json()["products"]) == 2
    for code, name in (("PLN", "Plain Set Two"), ("PLN", "Plain"), ("XXXX", "Plain Set")):
        answer = shop.get(code, name=name).json()
        assert answer["ready"] and answer["products"] == []
        assert answer["set"] == ({"id": "PLN~plain-set-two", "name": name} if name == "Plain Set Two" else None)
    # Only the code: the answer says which set it is, and which others there are.
    for asked, taken, others in (("PLN", PLAIN, ["PLN~plain-set-two"]), ("PLN~plain-set-two", "PLN~plain-set-two", [PLAIN]), ("MIX", "MIX~mixed-set", [])):
        answer = shop.get(asked).json()
        assert (answer["set"]["id"], [one["id"] for one in answer["same_code"]]) == (taken, others)


def test_without_a_price_there_is_none_and_never_zero(shop):
    shop.store.write("cardmarket_sealed", json.dumps({"products": [
        {"idProduct": 9009, "idExpansion": 1, "name": "Plain Set Booster", "categoryName": "Yugioh Booster"}]}).encode())
    run(shop)
    [booster] = shop.get(PLAIN).json()["products"]
    assert booster["type"] == "booster_pack" and booster["price"] == {"amount": None, "currency": "EUR", "state": "none", "date": None}


def test_a_price_of_the_owner_is_more_than_an_offer_and_less_than_the_market(shop, monkeypatch):
    """The same product has one price, here and on the page of the own products."""
    run(shop)
    asked = []

    def quote(item, day):
        asked.append(item.key)
        return Valuation(amount=7770 if item.key == "sp-9" else None, as_of=day, price_date="2026-12-01", confidence="medium")

    monkeypatch.setattr(sealed_products.prices, "price_adapter", SimpleNamespace(quote=quote))
    shop.own += [mine("sp-1", "9001", copies=1), mine("sp-8", "9003", copies=1), mine("sp-9", "9003")]
    [booster] = shop.get("MIX").json()["products"]
    assert booster["price"] == {"amount": "77.70", "currency": "EUR", "state": "medium", "date": "2026-12-01"}
    assert shop.get(PLAIN).json()["products"][0]["price"]["amount"] == "60.00" and asked == ["sp-8", "sp-9"]
    shop.own.pop()
    assert shop.get("MIX").json()["products"][0]["price"]["state"] == "offer_only"  # nothing better is known


@pytest.mark.parametrize("broken", ["raises", "is empty"])
def test_a_list_of_sets_that_cannot_be_read_is_not_a_set_without_products(shop, broken):
    service = shop.job.catalog()
    good = service.get_all_sets_info

    async def bad():
        if broken == "raises":
            raise OSError("unreadable")
        return []

    def run_with(sets, day):
        service.get_all_sets_info, shop.job.signature = sets, lambda: day
        run(shop)
        return shop.book.products_of_set(PLAIN)

    assert run_with(bad, "first") is None  # not known yet
    known = run_with(good, "second")
    assert len(known) == 2 and run_with(bad, "third") == known


def test_another_list_of_sets_is_a_reason_to_work_it_out_again(shop):
    run(shop)
    before = shop.job.signature()
    (shop.tmp / "set_catalog.json").write_text("{}")
    assert shop.job.signature() != before


def test_the_catalog_names_the_products_of_each_set(shop):
    from src.services import app_data

    data = app_data.AppData(shop.job.catalog(), ShownPrices(None, shop.book))
    shop.job.catalog().times_shown = {}
    sets = lambda: {one["name"]: one for one in json.loads(asyncio.run(data.catalog()).printings)["sets"]}  # noqa: E731
    assert not any("products" in one for one in sets().values())
    run(shop)  # the updates work it out, and the catalog follows
    assert sets()["Plain Set"]["products"] == [{"id": "cm-9001", "name": "Plain Set Booster Box", "type": "booster_box"},
                                               {"id": "cm-9002", "name": "Plain Set Case (12 Booster Boxes)", "type": "case"}]
    assert [one["id"] for one in shop.get(PLAIN).json()["products"]] == ["cm-9001", "cm-9002"]


def test_an_old_price_is_as_sure_on_the_page_of_the_own_products_as_on_the_page_of_the_set(shop):
    run(shop)
    old = Valuation(amount=6000, as_of=DAY, price_date="2026-11-01", confidence="low", notes=["The price is from 2026-11-01."])
    box, unknown = mine("sp-1", "9001", copies=1), mine("sp-2", "9009", copies=1)
    box.price, unknown.price = old, old
    shop.book.sealed_number = {"sp-1": 9001, "sp-2": 9009}.get  # which of Cardmarket's each own product is
    from src.services import updates

    state = shop.get(PLAIN).json()["products"][0]["price"]["state"]
    assert state != "low" and shop_products.states(updates.shown_prices, [box, unknown]) == {"sp-1": state}
