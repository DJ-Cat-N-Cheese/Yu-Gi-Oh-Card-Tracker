"""Product links: which product is which printing. All sets, cards and prices are invented."""

from types import SimpleNamespace

import pytest

from src.services import market_links as ml
from src.services.catalog_overlay import source_names

ORDER = ["Super Rare", "Ultra Rare", "Secret Rare"]


def card(number, name, *printings):
    return SimpleNamespace(id=number, name=name, card_sets=[
        SimpleNamespace(set_name=s, set_code=c, set_rarity=r) for s, c, r in printings])


def world(cards=12, rarities=ORDER, us=None, europe=None, order=None):
    """One set in which every card has all ``rarities``; Cardmarket numbers them in ``order``."""
    order, us, europe = order or rarities, us or {}, europe or {}
    catalog = [card(n, f"Test Card {chr(65 + n)}", *(("Invented Set", f"INV-EN{n:03}", r) for r in rarities)) for n in range(cards)]
    products = [{"idProduct": 100 * n + i, "idExpansion": 5, "name": f"Test Card {chr(65 + n)} (V.{i + 1} - {r})"}
                for n in range(cards) for i, r in enumerate(order)]
    sets = ml.sets_of(catalog)
    found = ml.match_expansions(products, [], sets)
    prices = {(n, f"INV-EN{n:03}", r): us.get(r, 0) for n in range(cards) for r in rarities}
    listed = {100 * n + i: europe.get(r, 0) for n in range(cards) for i, r in enumerate(order)}
    return ml.cardmarket_links(sets, products, found, listed, prices), order


def test_a_corrected_set_name_does_not_change_the_products():
    named = lambda name: [card(n, f"Test Card {chr(65 + n)}", (name, f"INV-EN{n:03}", "Rare")) for n in range(4)]  # noqa: E731
    rules = [{"op": "edit", "prefix": "OLD", "name": "Invented Set", "data": {"name": "First"}}, {"op": "rename", "old": "OLD", "new": "INV"},
             {"op": "edit", "prefix": "INV", "name": "First", "data": {"name": "Something Else"}}]
    sets = ml.sets_of(named("Something Else"), source_names(rules))
    assert sets == ml.sets_of(named("Invented Set"))
    products = [{"idExpansion": e, "name": f"Test Card {chr(65 + n)}"} for e in (1, 2) for n in range(4)]
    sealed = [{"idExpansion": 1, "name": "Invented Set Booster Box"}, {"idExpansion": 2, "name": "Other Booster Box"}]
    assert ml.match_expansions(products, sealed, sets) == {("Invented Set", "INV"): [1]}


def test_one_product_and_one_rarity_is_exact():
    links, _ = world(rarities=["Rare"])
    assert links[3, "INV-EN003", "Rare"] == ml.Link((300,), ml.EXACT) and len(links) == 12


def test_versions_are_only_linked_when_the_prices_prove_it():
    prices = {"Super Rare": 1.0, "Ultra Rare": 5.0, "Secret Rare": 30.0}
    links, order = world(us=prices, europe=prices)
    assert all(link == ml.Link((100 * n + order.index(r),), ml.ORDERED) for (n, _, r), link in links.items())
    links, _ = world(us={}, europe=prices)  # no US prices: nothing is proven
    assert all(link == ml.Link((100 * n, 100 * n + 1, 100 * n + 2), ml.OPEN) for (n, _, _), link in links.items())
    assert not any(link.confirmed for link in links.values())


def test_the_order_of_a_set_is_learned_from_its_prices():
    prices = {"Super Rare": 1.0, "Ultra Rare": 5.0, "Secret Rare": 30.0}
    links, order = world(us=prices, europe=prices, order=["Secret Rare", "Super Rare", "Ultra Rare"])
    assert all(link.products == (100 * n + order.index(r),) for (n, _, r), link in links.items())


def test_only_the_versions_with_the_same_price_stay_open():
    prices = {"Super Rare": 2.0, "Ultra Rare": 2.0, "Secret Rare": 30.0}
    links, _ = world(us=prices, europe=prices)
    assert links[4, "INV-EN004", "Secret Rare"] == ml.Link((402,), ml.ORDERED)
    assert links[4, "INV-EN004", "Super Rare"] == links[4, "INV-EN004", "Ultra Rare"] == ml.Link((400, 401), ml.OPEN)


def in_blocks(rarities=ORDER, cards=12, late=None, prices=None):
    """A set that was entered rarity by rarity. ``late``: a card whose middle version was added after all others."""
    catalog = [card(n, f"Test Card {chr(65 + n)}", *(("Invented Set", f"INV-EN{n:03}", r) for r in rarities)) for n in range(cards)]
    number = lambda n, i: 700_000 + 100 * i + n if (n, i) != (late, 1) else 700_999  # noqa: E731
    products = [{"idProduct": number(n, i), "idExpansion": 5, "name": f"Test Card {chr(65 + n)}"} for i in range(len(rarities)) for n in range(cards)]
    prices = prices or {r: 2.0 * 5 ** i for i, r in enumerate(rarities)}
    europe = {number(n, i): prices[r] for i, r in enumerate(rarities) for n in range(cards)}
    us = {(n, f"INV-EN{n:03}", r): prices[r] for n in range(cards) for r in rarities}
    return ml.sets_of(catalog), products, europe, us


def links_of(sets, products, europe, us, **more):
    return ml.cardmarket_links(sets, products, ml.match_expansions(products, [], sets), europe, us, **more)


def test_a_card_without_prices_takes_the_order_of_the_set():
    sets, products, europe, us = in_blocks()
    us = {p: v for p, v in us.items() if p[0] != 5}
    assert links_of(sets, products, europe, us)[5, "INV-EN005", "Ultra Rare"] == ml.Link((700_105,), ml.ORDERED)
    # But not if one of its versions was added later: then the place in the list says nothing.
    sets, products, europe, us = in_blocks(late=5)
    us = {p: v for p, v in us.items() if p[0] != 5}
    links = links_of(sets, products, europe, us)
    assert not links[5, "INV-EN005", "Ultra Rare"].confirmed and links[6, "INV-EN006", "Ultra Rare"].confirmed
    # Nor if TCGplayer knows other rarities for its number.
    sets, products, europe, us = in_blocks()
    us = {p: v for p, v in us.items() if p[0] != 5}
    links = links_of(sets, products, europe, us, american={"INV-EN005": {"Rare", "Secret Rare"}, "INV-EN006": set(ORDER)})
    assert not links[5, "INV-EN005", "Ultra Rare"].confirmed and links[6, "INV-EN006", "Ultra Rare"].confirmed


def test_many_small_differences_decide_as_well_as_a_few_large_ones():
    sets, products, europe, us = in_blocks(cards=20, prices={"Super Rare": 2.0, "Ultra Rare": 2.6, "Secret Rare": 30.0})
    assert all(link.confirmed for link in links_of(sets, products, europe, us).values())


def test_one_card_against_the_others_neither_turns_the_set_nor_stops_it():
    sets, products, europe, us = in_blocks(cards=20)
    europe[700_103], europe[700_203] = 20.0, 10.0  # not so clear that they are an order of their own
    links = links_of(sets, products, europe, us)
    assert {p[0] for p, link in links.items() if not link.confirmed} == {3}
    assert links[4, "INV-EN004", "Ultra Rare"] == ml.Link((700_104,), ml.ORDERED)


def test_a_stated_version_decides_what_prices_leave_open():
    sets, products, europe, us = in_blocks(prices={"Super Rare": 2.0, "Ultra Rare": 2.0, "Secret Rare": 30.0})
    page = "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Invented-Set/Test-Card-C-V{}-{}"
    links = links_of(sets, products, europe, us)
    assert links[7, "INV-EN007", "Ultra Rare"] == ml.Link((700_007, 700_107), ml.OPEN)  # by number, none is likelier
    typed = ml.typed_versions([page.format(2, "Ultra-Rare"), page.format(1, "Unknown"), None, "https://shop.example/x"])
    assert typed == {("invented-set", "testcardc", 2, "Ultra Rare")}
    typed |= ml.typed_versions([page.replace("Card-C", "Card-F").format(1, "Super-Rare")])  # a second card
    assert links_of(sets, products, europe, us, versions=typed)[7, "INV-EN007", "Super Rare"] == ml.Link((700_007,), ml.ORDERED)
    kept = {(n, f"INV-EN{n:03}", "Ultra Rare"): 700_000 + n for n in (2, 4)}  # somebody found the other order, on two cards
    links = links_of(sets, products, europe, us, recorded=kept)
    assert links[7, "INV-EN007", "Super Rare"] == ml.Link((700_107,), ml.ORDERED) and links[7, "INV-EN007", "Secret Rare"].confirmed
    # One against the other, or against the prices, decides nothing, and takes nothing from the rest of the set.
    links = links_of(sets, products, europe, us, versions=typed, recorded={(3, "INV-EN003", "Ultra Rare"): 700_003})
    assert not links[7, "INV-EN007", "Super Rare"].confirmed and links[7, "INV-EN007", "Secret Rare"].confirmed
    links = links_of(sets, products, europe, us, recorded={(2, "INV-EN002", "Secret Rare"): 700_002})
    assert links[7, "INV-EN007", "Secret Rare"] == ml.Link((700_207,), ml.ORDERED)


TIED = {"Super Rare": 2.0, "Ultra Rare": 2.0, "Secret Rare": 30.0}
PAGE = "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Invented-Set/Test-Card-{}-V{}-{}"


def test_a_stated_version_proves_nothing_about_rarities_its_card_does_not_have():  # ML1-02
    own = {n: ("Ultra Rare", "Secret Rare") if n < 2 else ("Ultra Rare", "Collector's Rare") if n % 2 else ("Rare", "Ultra Rare") for n in range(12)}
    own.update({n: ("Common", "Ghost Rare") for n in range(12, 20)})  # these show that the numbers of the set follow an order
    catalog = [card(n, f"Test Card {chr(65 + n)}", *(("Invented Set", f"INV-EN{n:03}", r) for r in rarities)) for n, rarities in own.items()]
    products = [{"idProduct": 700_000 + 10 * n + i, "idExpansion": 5, "name": f"Test Card {chr(65 + n)}"} for n in own for i in range(2)]
    europe = {700_000 + 10 * n + i: (1.0, 30.0)[i] for n in range(12, 20) for i in range(2)}
    us = {(n, f"INV-EN{n:03}", r): (1.0, 30.0)[i] for n in range(12, 20) for i, r in enumerate(own[n])}
    typed = ml.typed_versions([PAGE.format(name, 1, "Ultra-Rare") for name in "AB"])
    links = links_of(ml.sets_of(catalog), products, europe, us, versions=typed)
    assert {p[0] for p, link in links.items() if link.confirmed} == {0, 1, *range(12, 20)}


def test_a_stated_version_in_the_middle_needs_one_side_to_be_known():  # ML1-02
    middle = ml.typed_versions([PAGE.format(name, 2, "Ultra-Rare") for name in "CE"])
    names = [*ORDER, "Ghost Rare"]
    links = links_of(*in_blocks(names, prices=dict(zip(names, (2.0, 2.0, 2.0, 30.0)))), versions=middle)
    assert links[2, "INV-EN002", "Ultra Rare"] == ml.Link((700_102,), ml.ORDERED)  # its own printing
    assert not any(links[n, f"INV-EN{n:03}", r].confirmed for n in range(12) for r in ORDER if n not in (2, 4))
    # Here the Secret Rare is known to come after it.
    assert all(link.confirmed for link in links_of(*in_blocks(prices=TIED), versions=middle).values())


def without_order():
    """A set whose product numbers follow no order: cards 0 to 7 have two rarities, all with the dearer one second; of cards
    8 to 14, that have two others, three have the dearer one first."""
    own = {n: ("Super Rare", "Collector's Rare") if n < 8 else ("Ultra Rare", "Collector's Rare") for n in range(15)}
    catalog = [card(n, f"Test Card {chr(65 + n)}", *(("Invented Set", f"INV-EN{n:03}", r) for r in rarities)) for n, rarities in own.items()]
    products = [{"idProduct": 700_000 + 10 * n + i, "idExpansion": 5, "name": f"Test Card {chr(65 + n)}"} for n in own for i in range(2)]
    us = {(n, f"INV-EN{n:03}", r): (1.0, 30.0)[i] for n, rarities in own.items() for i, r in enumerate(rarities)}
    europe = {700_000 + 10 * n + i: (1.0, 30.0)[i != (n > 11)] for n in own for i in range(2)}
    return ml.sets_of(catalog), products, europe, us


def test_a_product_number_proves_nothing_where_the_set_has_no_order():
    sets, products, europe, us = without_order()
    of = lambda n, rarity: (n, f"INV-EN{n:03}", rarity)  # noqa: E731
    links = links_of(sets, products, europe, us)
    assert all(link.confirmed for link in links.values())  # by the clear prices of each card
    assert links[of(8, "Ultra Rare")].products == (700_080,) and links[of(12, "Ultra Rare")].products == (700_121,)
    europe[700_010] = europe[700_011] = us[of(1, "Super Rare")] = us[of(1, "Collector's Rare")] = 5.0  # card 1: both cost the same
    for more in ({}, {"versions": ml.typed_versions([PAGE.format("B", 1, "Super-Rare")])},
                 {"recorded": {of(n, "Super Rare"): 700_000 + 10 * n for n in (2, 3)}}):
        links = links_of(sets, products, europe, us, **more)
        assert links[of(1, "Super Rare")] == ml.Link((700_010, 700_011), ml.OPEN)
        assert links[of(1, "Super Rare")].settles == (0, 0)
    # And its place is not the V number of an address.
    box = [{"idExpansion": 5, "name": "Invented Set Booster Box"}]
    assert ml.page_paths(sets, products, box, ml.match_expansions(products, [], sets), links) == {}


def test_the_likeliest_version_comes_first_only_if_the_prices_of_the_set_lean_to_it():
    leaning = {"Super Rare": 2.0, "Ultra Rare": 2.4, "Secret Rare": 30.0}
    for cards, found in ((12, ml.Link((700_105, 700_005), ml.OPEN, True)), (6, ml.Link((700_005, 700_105), ml.OPEN))):
        assert links_of(*in_blocks(cards=cards, prices=leaning))[5, "INV-EN005", "Ultra Rare"] == found


def test_very_clear_prices_of_a_card_are_an_order_of_their_own():  # ML1-03
    sets, products, europe, us = in_blocks(cards=20)
    europe[700_103], europe[700_203] = europe[700_203], europe[700_103]
    links = links_of(sets, products, europe, us)
    assert links[3, "INV-EN003", "Secret Rare"] == ml.Link((700_103,), ml.ORDERED) and links[3, "INV-EN003", "Ultra Rare"].products == (700_203,)
    assert all(link.confirmed for link in links.values()) and links[4, "INV-EN004", "Ultra Rare"].products == (700_104,)
    # Not for a few cents, and not if TCGplayer has other rarities for the number.
    cents, dollars = {i: price / 60 for i, price in europe.items()}, {p: price / 60 for p, price in us.items()}
    assert not links_of(sets, products, cents, dollars)[3, "INV-EN003", "Secret Rare"].confirmed
    assert not links_of(sets, products, europe, us, american={"INV-EN003": {"Rare"}})[3, "INV-EN003", "Secret Rare"].confirmed


@pytest.mark.parametrize("first, second", [("Super Rare", "Ultra Rare"), ("Ultra Rare", "Super Rare")])
def test_one_card_counts_for_itself_until_a_second_one_agrees(first, second):  # ML1-04, whichever order is stated
    sets, products, europe, us = in_blocks(prices=TIED)
    of = lambda n, rarity: (n, f"INV-EN{n:03}", rarity)  # noqa: E731
    before = links_of(sets, products, europe, us)
    assert before[of(7, first)].products == before[of(7, second)].products == (700_007, 700_107) and before[of(7, first)].settles == (0, 0)
    one = links_of(sets, products, europe, us, recorded={of(2, first): 700_002})
    assert one[of(2, first)] == ml.Link((700_002,), ml.ORDERED) and one[of(2, second)].products == (700_102,)
    assert one[of(7, first)] == before[of(7, first)] and one[of(7, first)].settles == (10, 0)  # a second one would settle the rest
    assert one[of(2, "Secret Rare")].confirmed and not any(link.disputed for link in one.values())
    two = links_of(sets, products, europe, us, recorded={of(n, first): 700_000 + n for n in (2, 4)})
    assert two[of(7, first)] == ml.Link((700_007,), ml.ORDERED) and two[of(7, second)] == ml.Link((700_107,), ml.ORDERED)
    # The second one can also show it by its own clear prices, but not the same card twice.
    europe[700_004], us[of(4, first)] = 0.5, 0.5
    assert links_of(sets, products, europe, us, recorded={of(2, first): 700_002})[of(7, first)] == ml.Link((700_007,), ml.ORDERED)
    assert not links_of(sets, products, europe, us, recorded={of(4, first): 700_004})[of(7, first)].confirmed


def test_the_start_of_the_search_proves_and_suggests_nothing(monkeypatch):
    priced, tied = in_blocks(), in_blocks(prices=TIED)
    stated = {(2, "INV-EN002", "Ultra Rare"): 700_002}
    found = lambda: [links_of(*priced), links_of(*tied), links_of(*tied, recorded=stated)]  # noqa: E731
    usual = found()
    assert usual[1][7, "INV-EN007", "Ultra Rare"].products == (700_007, 700_107)  # by number
    monkeypatch.setattr(ml, "ORDER", ml.ORDER[::-1])
    assert found() == usual


@pytest.mark.parametrize("dearer, cheaper", [("Super Rare", "Ultra Rare"), ("Ultra Rare", "Super Rare")])
def test_the_prices_of_one_card_do_not_confirm_where_the_search_started(dearer, cheaper):
    sets, products, europe, us = in_blocks(prices=TIED)
    us[5, "INV-EN005", dearer], us[5, "INV-EN005", cheaper] = 5.0, 2.0
    for second, confirmed in ((False, False), (True, True)):
        for card_number in (5, 6) if second else (5,):
            us[card_number, f"INV-EN{card_number:03}", dearer], us[card_number, f"INV-EN{card_number:03}", cheaper] = 5.0, 2.0
            europe[700_100 + card_number], europe[700_000 + card_number] = 5.0, 2.0
        links = links_of(sets, products, europe, us)
        assert links[5, "INV-EN005", dearer].confirmed is confirmed and links[5, "INV-EN005", "Secret Rare"].confirmed
    assert links[5, "INV-EN005", dearer].products == (700_105,)


def test_statements_against_each_other_or_the_prices_are_said():  # ML1-04
    sets, products, europe, us = in_blocks(prices=TIED)
    of = lambda n, rarity: (n, f"INV-EN{n:03}", rarity)  # noqa: E731
    typed = ml.typed_versions([PAGE.format("D", 2, "Ultra-Rare")])
    links = links_of(sets, products, europe, us, versions=typed, recorded={of(2, "Ultra Rare"): 700_002})
    assert links[of(7, "Super Rare")].disputed and not links[of(7, "Super Rare")].confirmed and not links[of(7, "Secret Rare")].disputed
    links = links_of(sets, products, europe, us, recorded={of(2, "Secret Rare"): 700_002})
    assert links[of(2, "Secret Rare")].disputed and not links[of(7, "Secret Rare")].disputed


def test_short_prints_are_no_version_of_their_own():  # ML1-05
    catalog = [card(n, f"Test Card {chr(65 + n)}", *(("Invented Set", f"INV-EN{n:03}", r) for r in ("Common", "Short Print"))) for n in range(8)]
    products = [{"idProduct": 700_000 + 10 * n + i, "idExpansion": 5, "name": f"Test Card {chr(65 + n)}"} for n in range(8) for i in range(2)]
    links = links_of(ml.sets_of(catalog), products, {}, {}, recorded={(1, "INV-EN001", "Common"): 700_010})
    assert {(link.method, len(link.products)) for link in links.values()} == {(ml.OPEN, 2)}


def test_tcgplayers_own_names_for_rarities():
    names = ["Collector's Rare", "Ultimate Rare"]
    sets = ml.sets_of([card(1, "Card A", *(("Invented Set", "INV-EN001", r) for r in names))])
    products = [[11, 7, "Card A (PCR)", "INV-EN001", "Prismatic Collector's Rare"], [12, 7, "Card A (PUR)", "INV-EN001", "Prismatic Ultimate Rare"]]
    assert ml.tcgplayer_links(sets, products, {"7": "Invented Set"}) == {(1, "INV-EN001", r): (11 + i,) for i, r in enumerate(names)}
    assert ml.tcgplayer_rarities(products) == {"INV-EN001": set(names)}


def test_page_addresses_are_only_made_where_the_form_is_known():
    sets, products, europe, us = in_blocks(["Super Rare", "Ultra Rare", "Ghost Rare"])
    found, links = ml.match_expansions(products, [], sets), links_of(sets, products, europe, us)
    box = [{"idExpansion": 5, "name": "Invented Set Booster Box"}]
    paths = ml.page_paths(sets, products, box, found, links)
    assert paths[700_103] == "Invented-Set/Test-Card-D-V2-Ultra-Rare" and 700_203 not in paths  # no such rarity was seen in an address
    assert ml.page_paths(sets, products, [], found, links) == {}  # Cardmarket's name of the set is not known
    typed = ["https://www.cardmarket.com/en/YuGiOh/Products/Singles/INVENTED-Set/Other"]
    assert ml.page_paths(sets, products, [], found, links, typed)[700_003] == "INVENTED-Set/Test-Card-D-V1-Super-Rare"
    old = [{**p, "idProduct": p["idProduct"] - 600_000} for p in products]
    links = {k: ml.Link((v.products[0] - 600_000,), v.method) for k, v in links.items()}
    assert ml.page_paths(sets, old, box, found, links) == {}  # old sets write versions differently


def test_names_in_addresses():
    for name, expected in (("A:B Example, Go!!!", "AB-Example-Go"), ("X/Y Queen's \"\"Z\"\"", "XY-Queens-Z"), ("Number 7: Red-Green - Blue", "Number-7-Red-Green-Blue"),
                           ("The One & The Other (All-Foil)", "The-One-The-Other-All-Foil")):
        assert ml.slug(name) == expected and ml.WRITTEN.fullmatch(name)
    assert not ml.WRITTEN.fullmatch("Ürk") and not ml.WRITTEN.fullmatch("One @ Two")


def test_another_number_of_products_stays_open():
    catalog = [card(n, f"Card {chr(65 + n)}", ("Invented Set", f"INV-EN{n}", "Rare")) for n in range(6)]
    products = [{"idProduct": 10 * n + i, "idExpansion": 5, "name": f"Card {chr(65 + n)} (V.{i})"} for n in range(6) for i in range(2)]
    sets = ml.sets_of(catalog)
    links = ml.cardmarket_links(sets, products, ml.match_expansions(products, [], sets), {}, {})
    assert links[2, "INV-EN2", "Rare"] == ml.Link((20, 21), ml.OPEN)


def test_foreign_and_tiny_expansions_are_not_taken_for_the_set():
    catalog = [card(n, f"Card {chr(65 + n)}", ("Invented Set", f"INV-EN{n}", "Rare")) for n in range(8)]
    catalog.append(card(50, "Lonely Promo", ("Promo", "PRO-EN1", "Rare")))
    rows = lambda expansion: [{"idProduct": expansion * 100 + n, "idExpansion": expansion, "name": f"Card {chr(65 + n)}"} for n in range(8)]  # noqa: E731
    products = rows(1) + rows(2) + [{"idProduct": 1, "idExpansion": 3, "name": "Lonely Promo"}]
    sealed = [{"idProduct": 9, "idExpansion": 2, "name": "Invented Set (Korean) Booster Box"}]
    assert ml.match_expansions(products, sealed, ml.sets_of(catalog)) == {("Invented Set", "INV"): [1]}


def test_two_equal_expansions_are_decided_by_name_or_not_at_all():
    catalog = [card(n, f"Card {chr(65 + n)}", ("Invented Set", f"INV-EN{n}", "Rare")) for n in range(8)]
    products = [{"idProduct": e * 100 + n, "idExpansion": e, "name": f"Card {chr(65 + n)}"} for e in (1, 2) for n in range(8)]
    sets, key = ml.sets_of(catalog), ("Invented Set", "INV")
    assert ml.match_expansions(products, [], sets) == {key: [1, 2]}
    assert not any(k.confirmed for k in ml.cardmarket_links(sets, products, {key: [1, 2]}, {}, {}).values())
    named = [{"idProduct": 9, "idExpansion": 2, "name": "Invented Set Booster"}]
    assert ml.match_expansions(products, named, sets) == {key: [2]}


def test_tcgplayer_links_need_number_and_rarity():
    sets = ml.sets_of([card(1, "Card A", ("Invented Set", "INV-EN001", "Ultra Rare"), ("Reprint", "INV-EN001", "Ultra Rare"),
                            ("Invented Set", "INV-EN001", "Secret Rare"))])
    products = [[11, 7, "Card A", "INV-EN001", "Ultra Rare"], [12, 8, "Card A", "INV-EN001", "Ultra Rare"], [13, 7, "Box", None, None]]
    links = ml.tcgplayer_links(sets, products, {"7": "Invented Set", "8": "Something else"})
    assert (1, "INV-EN001", "Secret Rare") not in links and set(links[1, "INV-EN001", "Ultra Rare"]) <= {11, 12}


def test_a_case_knows_its_box_and_a_twin_must_be_the_only_one():
    sealed = [{"idProduct": 1, "idExpansion": 5, "name": "Invented Set Booster Box"},
              {"idProduct": 2, "idExpansion": 5, "name": "Invented Set Case (12 Booster Boxes)"},
              {"idProduct": 3, "idExpansion": 6, "name": "Other Case (12 Booster Boxes)"}]
    rows = ml.sealed_rows(sealed, [[21, 7, "Invented Set Booster Box [1st Edition]", None, None], [22, 7, "Other Case (12 Booster Boxes)", None, None],
                                   [23, 7, "Other Case (12 Booster Boxes)", None, None]])
    assert [(r["tcgplayer"], r["contains"]) for r in rows] == [(21, None), (None, [1, 12]), (None, None)]


def test_a_card_whose_prices_contradict_the_order_is_never_linked():  # C1-12
    us = {"Super Rare": 1.0, "Ultra Rare": 5.0, "Secret Rare": 30.0}
    catalog = [card(n, f"Test Card {chr(65 + n)}", *(("Invented Set", f"INV-EN{n:03}", r) for r in ORDER)) for n in range(12)]
    products = [{"idProduct": 100 * n + i, "idExpansion": 5, "name": f"Test Card {chr(65 + n)} (V.{i + 1})"} for n in range(12) for i in range(3)]
    europe = {100 * n + i: us[r] for n in range(12) for i, r in enumerate(ORDER)}
    europe[701], europe[702] = 12.0, 5.0  # card 7: Europe pays clearly more for the version that America pays less for
    sets = ml.sets_of(catalog)
    prices = {(n, f"INV-EN{n:03}", r): us[r] for n in range(12) for r in ORDER}
    links = ml.cardmarket_links(sets, products, ml.match_expansions(products, [], sets), europe, prices)
    assert links[7, "INV-EN007", "Super Rare"] == ml.Link((700,), ml.ORDERED)  # this one is clear
    for rarity in ("Ultra Rare", "Secret Rare"):
        assert set(links[7, "INV-EN007", rarity].products) == {701, 702} and links[7, "INV-EN007", rarity].method == ml.OPEN
    assert links[6, "INV-EN006", "Secret Rare"].confirmed
    # Two artworks under one code and rarity are two products for one printing: the range, not the first one.
    twice = [card(1, "Twin", ("Art Set", "ART-EN001", "Rare"), ("Art Set", "ART-EN001", "Rare"))]
    twins = [{"idProduct": i, "idExpansion": 6, "name": f"Twin (V.{i} - Rare)"} for i in (1, 2)]
    assert ml.cardmarket_links(ml.sets_of(twice), twins, {("Art Set", "ART"): [6]}, {1: 1.0, 2: 9.0}, {})[
        1, "ART-EN001", "Rare"] == ml.Link((1, 2), ml.OPEN)


FULL = [(0, 1, 6.0, 2.0), (0, 2, 30.0, 0), (1, 0, 2.0, 0), (1, 1, 30.0, 2.0), (1, 2, 3.0, 0), (1, 3, 2.0, 3.0), (1, 4, 2.0, 6.0),
        (1, 7, 30.0, 30.0), (2, 1, 2.0, 6.0), (2, 2, 0, 3.0), (2, 4, 3.0, 6.0), (2, 7, 3.0, 6.0)]


@pytest.mark.parametrize("changes", [[(0, 1, 6.0, 2.0), (1, 1, 30.0, 2.0), (1, 7, 30.0, 30.0), (2, 1, 2.0, 6.0), (2, 7, 3.0, 6.0)], FULL])
def test_what_keeping_a_version_says_it_settles_is_what_it_settles(changes):
    """"For this card only" was wrong by one card where a single statement turns the order that little else holds."""
    sets, products, europe, us = in_blocks(cards=8, prices={r: 2.0 for r in ORDER})
    for version, n, there, here in changes:  # product and US price of one version of one card
        europe[700_000 + 100 * version + n], us[n, f"INV-EN{n:03}", ORDER[version]] = there, here
    before = links_of(sets, products, europe, us)
    for printing, link in before.items():
        for product, said in zip(link.products, link.settles):
            after = links_of(sets, products, europe, us, recorded={printing: product})
            fewer = {other[0] for other, was in before.items() if len(after[other].products) < len(was.products)}
            assert said == len(fewer - {printing[0]}), (printing, product)


def test_a_proof_stays_until_something_contradicts_it():
    """A set near the limit was certain one week and open the next, and the value of the collection moved with it."""
    of = (4, "INV-EN004", "Ultra Rare")
    week = lambda **prices: in_blocks(prices={"Super Rare": 2.0, "Ultra Rare": 2.6, "Secret Rare": 30.0, **prices}, cards=20)  # noqa: E731
    first = links_of(*week())
    proven = {p: link.products[0] for p, link in first.items() if link.method == ml.ORDERED}
    assert first[of] == ml.Link((700_104,), ml.ORDERED)
    alike = week(**{"Ultra Rare": 2.0})  # the two cost the same now: that shows nothing, and nothing against
    assert not links_of(*alike)[of].confirmed
    assert links_of(*alike, before=proven)[of] == ml.Link((700_104,), ml.ORDERED)
    swapped = week(**{"Ultra Rare": 6.0})
    for card in range(20):  # now Europe says clearly that the other one is the Ultra Rare
        swapped[2][700_000 + card], swapped[2][700_100 + card] = 8.0, 2.0
    after = links_of(*swapped, before=proven)
    assert after[of] != ml.Link((700_104,), ml.ORDERED)
    # A card whose own prices speak against it opens alone.
    sets, products, europe, us = week(**{"Ultra Rare": 2.0})
    europe[700_004], europe[700_104], us[of], us[4, "INV-EN004", "Super Rare"] = 9.0, 2.0, 9.0, 2.0
    links = links_of(sets, products, europe, us, before=proven)
    assert links[of] != ml.Link((700_104,), ml.ORDERED) and links[5, "INV-EN005", "Ultra Rare"] == ml.Link((700_105,), ml.ORDERED)
