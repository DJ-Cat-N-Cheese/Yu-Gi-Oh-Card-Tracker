"""Values of printings, sealed products and collections. All sets, products and prices are invented."""

import asyncio
import gzip
import json
import os
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import common, routes
from src.api.auth import get_principal
from src.core.models import ApiCard, Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core.persistence import PersistenceManager
from src.services import market_values, price_rule, updates
from src.services.collection_values import CollectionTotals
from src.services.market_values import CardRef, PriceBook
from src.services.price_collection import PriceArchive
from src.services.price_history import PriceHistoryStore
from src.services.shown_price import ShownPrices
from src.services.sources import SourceStore, write_json
from src.services.value_job import ValueJob
from tests.test_price_series import cardmarket, tcgplayer

DAY = "2026-12-30"
CARDS = 8


def even(price):
    """A quiet market: all numbers agree."""
    return {"trend": price, "avg": price, "low": price * 0.9, "avg7": price, "avg30": price}


def catalog():
    """Eight cards. In "Plain Set" every card has one version; in "Mixed Set" two that the prices cannot tell apart."""
    return [ApiCard(id=n, name=f"Test Card {chr(65 + n)}", type="Normal Monster", frameType="normal", desc="", race="Dragon", card_sets=[
        {"variant_id": f"plain{n}", "set_name": "Plain Set", "set_code": f"PLN-EN{n:03}", "set_rarity": "Ultra Rare"},
        {"variant_id": f"super{n}", "set_name": "Mixed Set", "set_code": f"MIX-EN{n:03}", "set_rarity": "Super Rare"},
        {"variant_id": f"secret{n}", "set_name": "Mixed Set", "set_code": f"MIX-EN{n:03}", "set_rarity": "Secret Rare"},
    ]) for n in range(1, CARDS + 1)]


def prices(factor=1.0):
    found = {1000 + n: even(10.0 * n * factor) for n in range(1, CARDS + 1)}
    for n in range(1, CARDS + 1):
        found |= {2000 + n: even(2.0 * factor), 3000 + n: even(50.0 * factor)}
    return found | {9001: even(60.0 * factor), 9002: {"low": 700.0}, 9003: {"low": 5.0}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    archive, store = PriceArchive(str(tmp_path / "prices")), SourceStore(str(tmp_path / "sources"))
    singles = [{"idProduct": base + n, "idExpansion": e, "name": f"Test Card {chr(65 + n)}"}
               for base, e in ((1000, 1), (2000, 2), (3000, 2)) for n in range(1, CARDS + 1)]
    sealed = [{"idProduct": 9001, "idExpansion": 1, "name": "Plain Set Booster Box", "categoryName": "Display"},
              {"idProduct": 9002, "idExpansion": 1, "name": "Plain Set Case (12 Booster Boxes)", "categoryName": "Display"},
              {"idProduct": 9003, "idExpansion": 2, "name": "Mixed Set Booster", "categoryName": "Booster"}]
    store.write("cardmarket_singles", json.dumps({"products": singles}).encode())
    store.write("cardmarket_sealed", json.dumps({"products": sealed}).encode())
    store.write("tcgplayer_products", json.dumps({"sets": {"7": "Plain Set"}, "products": [
        [500 + n, 7, f"Test Card {chr(65 + n)}", f"PLN-EN{n:03}", "Ultra Rare"] for n in range(1, CARDS + 1)]}).encode())
    archive.store(cardmarket(DAY, prices()))
    archive.store(tcgplayer(DAY, [(500 + n, "Unlimited", 12.0 * n) for n in range(1, CARDS + 1)]))
    write_json(archive.rates_path, {"usd_per_eur": {DAY: 1.2}})
    history = PriceHistoryStore(str(tmp_path / "h.json"), str(tmp_path / "a.json"), str(tmp_path / "b.json"))
    today = SimpleNamespace(day=date.fromisoformat(DAY))
    book = PriceBook(archive, store, lambda: history, lambda: today.day)
    files = PersistenceManager(str(tmp_path / "collections"), str(tmp_path / "decks"))
    totals = CollectionTotals(book, lambda: files, lambda: today.day)
    files.rename_listeners.append(totals.rename)
    files.delete_listeners.append(totals.close)
    db = tmp_path / "card_db.json"
    db.write_text("[]")
    cards = catalog()

    async def load(language="en"):
        return cards

    service = SimpleNamespace(load_card_database=load, get_card=lambda number, language="en": next((c for c in cards if c.id == number), None),
                              database_languages=lambda: ["en"], _get_db_file=lambda language: str(db),
                              overlay=SimpleNamespace(path=str(tmp_path / "overlay.json")), source_set_names=dict)
    job = ValueJob(book, totals, lambda: service)
    monkeypatch.setattr(updates, "price_book", book)
    monkeypatch.setattr(updates, "collection_totals", totals)
    monkeypatch.setattr(common, "ygo_service", service)
    monkeypatch.setattr(common, "persistence", files)
    app = FastAPI()
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(scope="admin")
    app.include_router(routes.router)
    return SimpleNamespace(archive=archive, store=store, book=book, history=history, files=files, totals=totals, job=job, today=today,
                           db=db, api=TestClient(app), tmp=tmp_path)


def collection(*rows):
    return Collection(name="Mine", cards=[CollectionCard(card_id=n, name="x", variants=[CollectionVariant(
        variant_id=f"own{n}", set_code=code, rarity=rarity, entries=[CollectionEntry(quantity=quantity)])]) for n, code, rarity, quantity in rows])


def run(world):
    return asyncio.run(world.job.run())


PLAIN, OPEN = CardRef(3, "PLN-EN003", "Ultra Rare", None, "plain3"), CardRef(3, "MIX-EN003", "Secret Rare", None, "secret3")


def test_a_proven_link_gives_the_price_and_an_open_one_only_the_range(world):
    run(world)
    plain, open_ = world.book.values([PLAIN, OPEN])
    assert (plain.price.value, plain.price.state, plain.confirmed, plain.price_date) == (30.0, "normal", True, DAY)
    # Never the 50 of the expensive version, although this may be it.
    assert (open_.price.value, open_.price.low, open_.price.high) == (2.0, 2.0, 50.0)
    assert open_.price.state == "low" and not open_.confirmed


def test_other_languages_use_the_same_number_and_unknown_cards_have_no_price(world):
    run(world)
    german, other, wrong = world.book.values([
        CardRef(3, "PLN-DE003", "Ultra Rare"), CardRef(3, "XXX-EN003", "Ultra Rare"), CardRef(3, "PLN-EN003", "Common")])
    assert german.price.value == 30.0
    assert other.price.value is None and other.price.state == "none" and wrong.price.value is None


def test_a_case_is_worth_its_boxes_and_an_offer_is_not_a_value(world):
    run(world)
    box, case, booster = world.book.values(["cm-9001", "cm-9002", "cm-9003"])
    assert box.price.value == 60.0
    assert case.price.value == pytest.approx(60 * 12 * 0.96) and case.price.basis == "derived from contents"
    assert booster.price.value is None and booster.price.state == "offer_only" and booster.price.lowest_offer == 5.0


def test_a_missing_european_price_is_filled_by_the_us_price(world):
    world.archive.store({**cardmarket(DAY, {k: v for k, v in prices().items() if k != 1003}), "published_at": "2026-12-30T09"})
    run(world)
    value = world.book.values([PLAIN])[0]
    assert value.price.state == "converted" and value.price.value == pytest.approx(36 / 1.2 * 0.97) and value.us_date == DAY


def test_old_prices_are_not_used_for_long(world):
    run(world)
    for days, expected in ((7, 30.0), (8, None)):
        later = (date.fromisoformat(DAY) + timedelta(days=days)).isoformat()
        assert world.book.values([PLAIN], later)[0].price.value == expected
    assert world.book.values([PLAIN], "2026-12-29")[0].price.value is None  # nothing was known yet


def test_a_stated_link_wins_is_audited_and_can_be_taken_back(world):
    run(world)
    item = "card:3/secret3"
    link = world.api.get("/api/v1/prices/links", params={"item": item}).json()
    assert link["method"] == "unconfirmed" and [(c["cardmarket_product"], c["amount"]) for c in link["candidates"]] == [(2003, "2.00"), (3003, "50.00")]
    body = {"item": item, "cardmarket_product": 3003, "source": "agent:tester", "source_url": "https://shop.example/x"}
    for bad, code in (({"source_url": "javascript:alert(1)"}, 400), ({"cardmarket_product": 77}, 404), ({"cardmarket_product": None}, 400),
                      ({"item": "card:3/nothing"}, 404), ({"item": "../x"}, 400), ({"source": ""}, 422)):
        assert world.api.put("/api/v1/prices/links", json={**body, **bad}).status_code == code, bad
    entries = []
    original, market_values.audit.record = market_values.audit.record, lambda *a, **k: entries.append((a, k))
    try:
        assert world.api.put("/api/v1/prices/links", json=body).json()["method"] == "recorded"
        assert world.api.get("/api/v1/prices/value", params={"item": item}).json()["amount"] == "50.00"
        assert world.book.values([CardRef(3, "MIX-EN003", "Super Rare")])[0].price.value == 2.0  # the other version stays open
        assert world.api.delete("/api/v1/prices/links", params={"item": item}).json()["method"] == "unconfirmed"
        assert world.api.delete("/api/v1/prices/links", params={"item": item}).status_code == 404
    finally:
        market_values.audit.record = original
    assert [a[2] for a, _ in entries] == ["create", "delete"] and entries[1][1]["before"]["cardmarket"] == 3003


def test_the_window_gets_what_is_known_of_the_whole_set(world, monkeypatch):
    real, ask = market_values.market_links.cardmarket_links, lambda n: world.api.get("/api/v1/prices/links", params={"item": f"card:{n}/secret{n}"}).json()
    stated = []

    def links(*args):
        stated.append(args[5])
        found = real(*args)
        found[3, "MIX-EN003", "Secret Rare"] = market_values.Link((3003, 2003), "unconfirmed", True, (6, 0), False)
        found[4, "MIX-EN004", "Secret Rare"] = market_values.Link((2004, 3004), "unconfirmed", False, (0, 0), True)
        return found

    monkeypatch.setattr(market_values.market_links, "cardmarket_links", links)
    run(world)
    one, other = ask(3), ask(4)
    assert [(c["cardmarket_product"], c["settles"]) for c in one["candidates"]] == [(3003, 6), (2003, 0)] and (one["likeliest"], one["disputed"]) == (True, False)
    assert [c["settles"] for c in other["candidates"]] == [0, 0] and (other["likeliest"], other["disputed"]) == (False, True)
    # What a person keeps is evidence for the set, what an assistant keeps is not. The contradiction stays visible.
    for card, source in ((4, "manual"), (5, "agent:tester")):
        world.api.put("/api/v1/prices/links", json={"item": f"card:{card}/secret{card}", "cardmarket_product": 3000 + card, "source": source})
    run(world)
    assert stated[-1] == {(4, "MIX-EN004", "Secret Rare"): 3004}
    assert (ask(4)["method"], ask(4)["disputed"]) == ("recorded", True)


def test_kept_versions_do_not_spread_where_no_price_shows_an_order(world):
    for card in (3, 4):
        world.api.put("/api/v1/prices/links", json={"item": f"card:{card}/secret{card}", "cardmarket_product": 3000 + card, "source": "manual"})
    run(world)
    assert {world.book.products(CardRef(n, f"MIX-EN{n:03}", "Secret Rare")).link.method for n in (1, 2, 5, 6, 7, 8)} == {"unconfirmed"}


def test_a_product_that_came_from_another_rarity_never_overrides_a_proven_one(world):
    run(world)
    for ref, method, value in ((PLAIN, "exact", 30.0), (OPEN, "recorded", 50.0)):
        world.book.record_link(ref.key, {"cardmarket": 3003, "moved": True}, "Followed a correction")
        assert world.book.products(ref).link.method == method and world.book.values([ref])[0].price.value == value
    world.book.record_link(PLAIN.key, {"cardmarket": 3003}, "Stated")
    assert world.book.products(PLAIN).link.method == "recorded"


def test_links_of_the_version_before_are_read(world):
    run(world)
    document = json.loads(gzip.open(world.book.links_path).read())
    document["printings"] = [row[:6] for row in document["printings"]]
    del document["pages"]
    os.remove(world.book.links_path)  # that version has a file of its own; it is used until the first links are built
    market_values.write_atomic(world.book.old_links_path, gzip.compress(json.dumps(document).encode()))
    assert world.book.products(PLAIN).link.products == (1003,) and world.book.page(1003).endswith("?idProduct=1003")


def test_the_link_to_cardmarket_is_exact_or_says_what_is_possible(world):
    run(world)

    def link(item):
        return world.api.get("/api/v1/prices/links", params={"item": item}).json()

    page = "https://www.cardmarket.com/en/YuGiOh/Products"
    normal = f"{page}/Singles/Plain-Set/Test-Card-D"
    assert link("card:3/plain3")["cardmarket_url"] == normal
    several = link("card:3/secret3")
    assert several["cardmarket_url"] is None and [c["url"] for c in several["candidates"]] == [f"{page}?idProduct=2003", f"{page}?idProduct=3003"]
    assert several["cardmarket_search"] == f"{page}/Search?searchString=Test+Card+D" and not several["likeliest"]
    sealed = link("sealed:cm-9001")
    assert (sealed["cardmarket_url"], sealed["cardmarket_search"]) == (f"{page}?idProduct=9001", None)
    # A German copy that only the collection knows; and a page typed in by hand comes first, but only one of Cardmarket.
    world.files.save_collection(collection((3, "MIX-DE003", "Secret Rare", 1), (4, "NEW-DE004", "Common", 1)), "mine.json")
    assert len(link("card:3/own3")["candidates"]) == 2
    unknown = link("card:4/own4")
    assert (unknown["cardmarket_url"], unknown["candidates"]) == (None, []) and unknown["cardmarket_search"].endswith("=Test+Card+E")
    secret = common.ygo_service.get_card(3).card_sets[2]
    for typed in ("javascript:alert(1)", "https://www.cardmarket.com.shop.example/x", "https://www.cardmarket.com@shop.example/x",
                  "http://www.cardmarket.com/x", "https://www.cardmarket.com:x/", "https://[", ""):
        secret.cardmarket_url = typed
        assert link("card:3/secret3")["cardmarket_url"] is None, typed
    secret.cardmarket_url = by_hand = f"{page}/Singles/Mixed-Set/Test-Card-D-V2"
    assert link("card:3/secret3")["cardmarket_url"] == link("card:3/own3")["cardmarket_url"] == by_hand
    assert link("card:3/super3")["cardmarket_url"] is None
    # Its own product, kept by hand, is worth more than the page of the printing in another language ...
    kept = {"item": "card:3/own3", "cardmarket_product": 2003, "source": "manual"}
    assert world.api.put("/api/v1/prices/links", json=kept).json()["cardmarket_url"] == f"{page}?idProduct=2003"
    world.api.delete("/api/v1/prices/links", params={"item": "card:3/own3"})
    # ... and if two others name different pages, neither answers for it.
    french = secret.model_copy(update={"variant_id": "french3", "set_code": "MIX-FR003", "set_rarity": "secret rare"})
    common.ygo_service.get_card(3).card_sets.append(french)
    assert link("card:3/own3")["cardmarket_url"] == by_hand
    french.cardmarket_url = f"{page}/Singles/Mixed-Set/Other"
    assert link("card:3/own3")["cardmarket_url"] is None
    common.ygo_service.get_card(3).card_sets.pop()
    # The product of the plain printing is certain, but a German copy only takes it over, as it does a page typed in there.
    plain = common.ygo_service.get_card(3).card_sets[0]
    world.files.save_collection(collection((3, "PLN-DE003", "ultra rare", 1)), "mine.json")
    assert link("card:3/own3")["cardmarket_url"] == normal
    plain.cardmarket_url = by_hand
    assert link("card:3/own3")["cardmarket_url"] == by_hand
    world.files.save_collection(collection((3, "MIX-DE003", "Secret Rare", 1)), "mine.json")
    secret.image_id = 99  # another artwork than the copy has
    assert link("card:3/own3")["cardmarket_url"] is None
    secret.cardmarket_url = None
    body = {"item": "card:3/secret3", "cardmarket_product": 3003, "source": "manual"}
    assert world.api.put("/api/v1/prices/links", json=body).json()["cardmarket_url"] == f"{page}?idProduct=3003"


@pytest.mark.parametrize("known, code, sure", [
    ("PLN-EN003", "PLN-DE003", True), ("PLN-EN003", "PLN-G003", True), ("PLN-E003", "PLN-G003", True),  # one page for all languages of Europe
    ("PLN-ENC41", "PLN-DEC41", True),
    ("PLN-EN003", "PLN-003", False), ("PLN-003", "PLN-G003", False),  # without letters: the North American print
    ("PLN-EN003", "PLN-AE003", False), ("PLN-EN003", "PLN-KR003", False), ("PLN-EN003", "PLN-JP003", False),
    ("PLN-003", "PLN-003", True), ("PLN-AE003", "PLN-AE003", True)])
def test_only_another_language_of_the_same_print_leads_to_its_page(world, known, code, sure):
    """The price may still be taken over; the page of another print is only offered to look at."""
    page = "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Plain-Set/Test-Card-D"
    plain = common.ygo_service.get_card(3).card_sets[0]
    plain.set_code = known
    run(world)
    world.files.save_collection(collection((3, code, "Ultra Rare", 1)), "mine.json")
    link = world.api.get("/api/v1/prices/links", params={"item": "card:3/own3"}).json()
    assert (link["cardmarket_url"], link["confirmed"]) == ((page, True) if sure else (None, False))
    assert [one["url"] for one in link["candidates"]] == [page]
    assert world.book.values([CardRef(3, code, "Ultra Rare")])[0].price.value == 30.0
    # The same for a page that somebody typed in for the other one; a product of its own comes before that.
    plain.cardmarket_url = typed = "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Plain-Set/By-Hand"
    assert world.api.get("/api/v1/prices/links", params={"item": "card:3/own3"}).json()["cardmarket_url"] == (page if code == known else typed if sure else None)


def test_the_same_print_answers_before_another_with_the_same_number(world):
    """In Europe the English code, not the one without letters, which is another product."""
    card = common.ygo_service.get_card(3)
    card.card_sets.append(card.card_sets[1].model_copy(update={"variant_id": "old3", "set_code": "PLN-003", "set_rarity": "Ultra Rare"}))
    run(world)
    assert world.book.products(CardRef(3, "PLN-DE003", "Ultra Rare")).link.products == (1003,)


def point(price, day="2026-12-20", source="manual", price_type="market", currency="EUR"):
    return {"subject": {"kind": "variant", "card_id": "3", "variant_id": "secret3"}, "source": source, "currency": currency,
            "price": price, "observed_at": day, "price_type": price_type}


def test_a_recorded_price_fills_what_the_market_does_not_say(world):
    run(world)
    result = world.history.add_points([point(44.0), point(7.0, source="cardmarket-purchase", price_type="purchase"), point(99.0, currency="USD")])
    assert result["accepted"] == 3
    shown = world.api.get("/api/v1/prices/value", params={"item": "card:3/secret3"}).json()
    assert (shown["amount"], shown["set_by"], shown["state"]) == ("44.00", "owner", "medium")
    ids = [s["id"] for s in world.api.get("/api/v1/prices/history", params={"item": "card:3/secret3"}).json()["series"]]
    assert ids[0] == "combined" and not any("purchase" in i for i in ids) and any(i.startswith("recorded:manual") for i in ids)


def test_the_chart_keeps_gaps_and_currencies_apart(world):
    world.archive.store(cardmarket("2026-11-30", prices(2)))
    world.archive.store(tcgplayer("2026-11-30", [(503, "Unlimited", 40.0), (503, "1st Edition", 80.0)]))
    run(world)
    answer = world.api.get("/api/v1/prices/history", params={"item": "card:3/plain3"}).json()
    series = {s["id"]: s for s in answer["series"]}
    assert [(p["date"], p["value"]) for p in series["combined"]["points"]] == [("2026-11-30", 60.0), (DAY, 30.0)]
    assert series["tcgplayer:1st Edition"]["currency"] == "USD" and series["combined"]["currency"] == "EUR"
    assert [p["date"] for p in series["converted:Unlimited"]["points"]] == [DAY]  # no rate for November, so nothing is converted
    assert [p["from_date"] for p in series["average"]["points"]] == ["2026-10-31", "2026-11-23"]
    assert answer["rule_version"] == price_rule.RULE and answer["events"] == []
    part = world.api.get("/api/v1/prices/history", params={"item": "card:3/plain3", "from": "2026-12-01"}).json()
    assert [len(s["points"]) for s in part["series"] if s["id"] == "combined"] == [1]
    assert world.api.get("/api/v1/prices/history", params={"item": "card:3/plain3", "from": "yesterday"}).status_code == 400
    ranged = world.api.get("/api/v1/prices/history", params={"item": "card:3/secret3"}).json()["series"]
    assert not ranged[0]["link_confirmed"] and all(p["value"] is None and p["low"] < p["high"] for p in ranged[0]["points"])
    assert [s["kind"] for s in ranged] == ["combined"]


def test_the_chart_and_the_value_agree_on_every_day(world):
    for n in range(1, 25):
        world.archive.store(cardmarket((date.fromisoformat(DAY) - timedelta(days=n)).isoformat(), prices(1 + (n * 7 % 5) / 3)))
    run(world)
    for item in (PLAIN, "cm-9001", "cm-9002"):
        line = world.book.chart(item, "x")[0]["points"]
        assert len(line) == 25
        assert [p["value"] for p in line] == [round(world.book.values([item], p["date"])[0].price.value, 2) for p in line]


def test_thinning_keeps_ends_and_peaks():
    points = [{"date": f"{n:04}", "value": 1.0 + (n == 777) * 50, "low": None, "high": None} for n in range(2000)]
    thinned = market_values.thin(points, 400)
    assert len(thinned) <= 400 and thinned[0] is points[0] and thinned[-1] is points[-1] and points[777] in thinned
    assert [p["date"] for p in thinned] == sorted(p["date"] for p in thinned)
    assert len(market_values.thin(points, 2)) == 2


def test_the_bulk_file_has_every_printing_and_a_version_that_changes_with_the_prices(world):
    world.files.save_collection(collection((3, "PLN-DE003", "Ultra Rare", 2)), "Main.json")
    assert world.api.get("/api/v1/prices/current").json()["version"] is None
    run(world)
    version = world.api.get("/api/v1/prices/current").json()["version"]
    answer = world.api.get(f"/api/v1/prices/current/{version}")
    assert "immutable" in answer.headers["cache-control"] and "private" in answer.headers["cache-control"]
    rows = answer.json()["printings"]
    assert {len(column) for column in rows.values()} == {3 * CARDS + 1}  # and the German one from the collection
    assert rows["value"][rows["set_code"].index("PLN-DE003")] == 3000
    old = world.api.get("/api/v1/prices/current/other")
    assert old.status_code == 404 and old.headers["cache-control"] == "no-store"
    world.archive.store(cardmarket("2026-12-31", prices(1.5)))
    world.today.day = date(2026, 12, 31)
    run(world)
    assert world.api.get("/api/v1/prices/current").json()["version"] != version


def test_collection_totals_count_unknown_and_uncertain_copies_and_past_days_stay(world):
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 2), (4, "MIX-EN004", "Secret Rare", 3), (5, "XXX-1", "Rare", 4)), "Main.json")
    run(world)
    world.archive.store(cardmarket("2026-12-31", prices(2)))
    world.today.day = date(2026, 12, 31)
    run(world)
    points = world.api.get("/api/v1/collections/Main.json/value-history").json()["points"]
    assert [(p["date"], p["value"], p["copies"], p["unpriced_copies"], p["uncertain_copies"], p["uncertain_value"]) for p in points] == [
        (DAY, "66.00", 9, 4, 3, "6.00"), ("2026-12-31", "132.00", 9, 4, 3, "12.00")]
    world.files.rename_collection("Main.json", "Renamed.json")
    assert len(world.api.get("/api/v1/collections/Renamed.json/value-history").json()["points"]) == 2
    assert world.api.get("/api/v1/collections/Main.json/value-history").status_code == 404


def test_the_total_of_a_day_is_the_sum_of_the_list_also_with_copies_that_only_have_an_offer(world):  # AM-02
    world.archive.store(cardmarket("2026-12-31", prices() | {2004: {"low": 4.0}, 3004: {"low": 70.0}}))
    world.today.day = date(2026, 12, 31)
    held = [(3, "PLN-EN003", "Ultra Rare", 2), (5, "MIX-EN005", "Secret Rare", 1), (4, "MIX-EN004", "Secret Rare", 3), (5, "XXX-1", "Rare", 4)]
    world.files.save_collection(collection(*held), "Main.json")
    run(world)
    [point] = world.api.get("/api/v1/collections/Main.json/value-history").json()["points"]
    table = ShownPrices(SimpleNamespace(market_price_info=lambda *_: None, history=world.history), world.book).table({5: 100})
    listed = [(table.of(CardRef(card, code, rarity, None, f"own{card}")), copies) for card, code, rarity, copies in held]
    assert [shown.state for shown, _ in listed] == ["normal", "low", "offer_only", "card"]
    summed = sum(shown.cents * copies for shown, copies in listed if not shown.of_card)
    uncertain = sum(shown.cents * copies for shown, copies in listed if shown.state in ("low", "offer_only"))
    assert (point["value"], point["uncertain_value"]) == (f"{summed / 100:.2f}", f"{uncertain / 100:.2f}") == ("74.00", "14.00")
    assert (point["copies"], point["unpriced_copies"], point["uncertain_copies"], point["unpriced_offers"]) == (10, 4, 4, "12.00")
    assert point["states"]["offer_only"] == {"copies": 3, "value": "12.00"}
    assert float(point["low"]) <= 74 <= float(point["high"])


def test_an_unreadable_collection_does_not_cost_the_others_their_day(world):
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 1)), "Main.json")
    (world.tmp / "collections" / "Broken.json").write_text("{")
    assert run(world)["totals"]["failed"] == ["Broken.json"]
    assert world.totals.history("Main.json")[DAY]["value"] == 3000


def test_the_job_runs_when_something_changed_and_not_all_the_time(world):
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 1)), "Main.json")
    now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    later = now + timedelta(hours=2)
    assert world.job.due(now, None)
    before = {p: p.read_bytes() for p in (world.tmp / "collections").iterdir() if p.is_file()}
    run(world)
    assert not world.job.due(later, now)
    world.db.write_text("[ ]")  # the catalog changed
    assert world.job.due(later, now) and not world.job.due(now + timedelta(minutes=5), now)
    run(world)
    world.today.day = date(2026, 12, 31)
    assert world.job.due(later, now)  # a new day needs a total
    assert before == {p: p.read_bytes() for p in (world.tmp / "collections").iterdir() if p.is_file()}  # collections are only read


def test_damaged_files_are_built_again(world):
    run(world)
    for name in ("current.json.gz", "product_links.json.gz"):
        (world.tmp / "prices" / name).write_bytes(b"\x1f\x8bnothing")
    assert world.book.values([PLAIN])[0].price.value is None and world.book.current() is None
    assert world.job.due(datetime(2027, 1, 1, tzinfo=timezone.utc), None)
    run(world)
    assert world.book.values([PLAIN])[0].price.value == 30.0


def ask(world, item="card:3/plain3", **query):
    return world.api.get("/api/v1/prices/value", params={"item": item, **query}).json()


def bulk(world, code="PLN-EN003", rarity="Ultra Rare"):
    version = world.api.get("/api/v1/prices/current").json()["version"]
    document = world.api.get(f"/api/v1/prices/current/{version}").json()
    rows = document["printings"]
    at = list(zip(rows["set_code"], rows["rarity"])).index((code, rarity))
    marks = [name for bit, name in enumerate(document["mark_names"]) if rows["marks"][at] >> bit & 1]
    return {**{name: rows[name][at] for name in ("value", "state", "confirmed", "link")}, "marks": marks, "day": document["day"]}


NOON = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)


def test_the_bulk_file_is_made_again_on_a_new_day_without_a_new_file(world):  # C1-01
    run(world)
    assert bulk(world)["value"] == 3000 and not world.job.due(NOON + timedelta(hours=2), NOON)
    world.today.day = date(2027, 1, 10)
    assert world.job.due(NOON + timedelta(days=11), NOON)
    run(world)
    assert bulk(world)["value"] is None and ask(world)["amount"] is None and bulk(world)["day"] == "2027-01-10"


def test_a_file_of_tomorrow_counts_tomorrow(world):  # C1-01, west of Europe
    world.archive.store(cardmarket("2026-12-31", prices(2)))
    run(world)
    assert bulk(world)["value"] == 3000 and ask(world)["amount"] == "30.00"
    world.today.day = date(2026, 12, 31)
    assert world.job.due(NOON + timedelta(hours=12), NOON)
    run(world)
    assert bulk(world)["value"] == 6000 and ask(world)["amount"] == "60.00"


def own(*rows):
    return Collection(name="Mine", cards=[CollectionCard(card_id=n, name="x", variants=[CollectionVariant(
        variant_id=variant, set_code=code, rarity=rarity, entries=[CollectionEntry(quantity=1)])]) for n, variant, code, rarity in rows])


def every_kind(world, monkeypatch):
    """One copy of each kind: exact, by price, other language, unconfirmed, by hand, by an agent, converted, far, unknown."""
    built = market_values.market_links.cardmarket_links

    def links(*args):
        found = built(*args)
        found[4, "PLN-EN004", "Ultra Rare"] = market_values.Link((1004,), market_values.market_links.ORDERED)
        return found

    monkeypatch.setattr(market_values.market_links, "cardmarket_links", links)
    guide = {k: v for k, v in prices().items() if k != 1005} | {1006: even(900.0)}
    world.archive.store({**cardmarket(DAY, guide), "published_at": "2026-12-30T09"})
    recorded = lambda n, price, source: {**point(price, source=source), "subject": {  # noqa: E731
        "kind": "variant", "card_id": str(n), "variant_id": f"secret{n}"}}
    world.history.add_points([recorded(7, 44.0, "manual"), recorded(8, 500.0, "agent:shop")])
    world.files.save_collection(own(
        (3, "plain3", "PLN-EN003", "Ultra Rare"), (4, "plain4", "PLN-EN004", "Ultra Rare"), (3, "de3", "PLN-DE003", "Ultra Rare"),
        (1, "secret1", "MIX-EN001", "Secret Rare"), (7, "secret7", "MIX-EN007", "Secret Rare"), (8, "secret8", "MIX-EN008", "Secret Rare"),
        (5, "plain5", "PLN-EN005", "Ultra Rare"), (6, "plain6", "PLN-EN006", "Ultra Rare"), (2, "odd", "XXX-EN001", "Rare")), "Main.json")
    run(world)


def test_every_value_says_how_it_came_about(world, monkeypatch):  # C1-03, C1-11
    every_kind(world, monkeypatch)
    for item, code, rarity, marks, confirmed, method in (
            ("card:3/plain3", "PLN-EN003", "Ultra Rare", [], True, "exact"),
            ("card:4/plain4", "PLN-EN004", "Ultra Rare", ["proven_by_price"], True, "price order"),
            ("card:3/de3", "PLN-DE003", "Ultra Rare", ["other_language"], True, "exact"),
            ("card:1/secret1", "MIX-EN001", "Secret Rare", ["unconfirmed"], False, "unconfirmed"),
            ("card:7/secret7", "MIX-EN007", "Secret Rare", ["price_by_hand"], True, None),
            ("card:8/secret8", "MIX-EN008", "Secret Rare", ["price_by_agent"], True, None),
            ("card:5/plain5", "PLN-EN005", "Ultra Rare", ["converted"], True, "exact"),
            ("card:6/plain6", "PLN-EN006", "Ultra Rare", ["far_from_reference"], True, "exact")):
        one, many = ask(world, item), bulk(world, code, rarity)
        assert (one["marks"], one["link_confirmed"], one["link_method"]) == (marks, confirmed, method), item
        assert (many["marks"], many["confirmed"], many["state"]) == (marks, confirmed, one["state"]), item
        assert many["value"] == round(float(one["amount"]) * 100)
    assert (ask(world, "card:8/secret8")["set_by"], ask(world, "card:8/secret8")["state"]) == ("agent", "low")
    assert (ask(world, "card:7/secret7")["set_by"], ask(world, "card:7/secret7")["notes"]) == ("owner", ["Recorded by hand"])
    assert "another language" in ask(world, "card:3/de3")["notes"][0]


def test_without_a_european_product_nothing_is_confirmed(world):  # C1-03
    world.store.write("cardmarket_singles", json.dumps({"products": []}).encode())
    run(world)
    one = ask(world)
    assert (one["state"], one["link_confirmed"], one["link_method"], one["marks"]) == ("converted", False, None, ["converted"])
    assert bulk(world)["confirmed"] is False


def test_the_total_of_a_day_keeps_range_and_kinds(world, monkeypatch):  # C1-04
    every_kind(world, monkeypatch)
    day = world.api.get("/api/v1/collections/Main.json/value-history").json()["points"][0]
    assert {name: part["copies"] for name, part in day["kinds"].items()} == {
        "exact": 1, "proven_by_price": 1, "other_language": 1, "unconfirmed": 1, "price_by_hand": 1, "price_by_agent": 1,
        "converted": 1, "far_from_reference": 1}
    assert day["kinds"]["price_by_agent"]["value"] == "500.00" and day["kinds"]["unconfirmed"]["value"] == "2.00"
    assert (day["copies"], day["printings"], day["unpriced_copies"], day["states"]["none"]["copies"]) == (9, 9, 1, 1)
    parts = [world.book.values([ref])[0].price for ref in (
        CardRef(3, "PLN-EN003", "Ultra Rare"), CardRef(4, "PLN-EN004", "Ultra Rare"), CardRef(3, "PLN-DE003", "Ultra Rare"),
        CardRef(1, "MIX-EN001", "Secret Rare"), CardRef(7, "MIX-EN007", "Secret Rare", None, "secret7"),
        CardRef(8, "MIX-EN008", "Secret Rare", None, "secret8"), CardRef(5, "PLN-EN005", "Ultra Rare"), CardRef(6, "PLN-EN006", "Ultra Rare"))]
    for name in ("low", "high", "value"):
        assert float(day[name]) == pytest.approx(sum(round(getattr(p, name), 2) for p in parts), abs=.011), name
    assert float(day["low"]) < float(day["value"]) < float(day["high"])
    assert float(day["uncertain_value"]) >= 502 and sum(float(p["value"]) for p in day["states"].values()) == pytest.approx(float(day["value"]))


@pytest.mark.parametrize("harm", ["busy", "damaged"])
def test_totals_that_cannot_be_read_are_never_replaced(world, harm, monkeypatch):  # C1-02
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 1)), "Main.json")
    run(world)
    path = world.tmp / "prices" / "collection_totals.json"
    if harm == "damaged":
        path.write_text(path.read_text()[:-20])
    before = path.read_bytes()
    world.today.day = date(2026, 12, 31)
    with monkeypatch.context() as patch:
        if harm == "busy":
            real = open

            def flaky(name, *args, **kwargs):
                if str(name) == str(path):
                    raise OSError(24, "Too many open files")
                return real(name, *args, **kwargs)

            patch.setattr("builtins.open", flaky)
        assert world.job.due(NOON, None)
        with pytest.raises(OSError, match="collection_totals.json"):
            run(world)
        assert world.api.get("/api/v1/collections/Main.json/value-history").status_code == 503
        world.files.rename_collection("Main.json", "New.json")  # works, and does not touch the totals either
        world.files.rename_collection("New.json", "Main.json")
    assert path.read_bytes() == before
    if harm == "damaged":
        assert [p.read_bytes() for p in path.parent.glob("collection_totals.json.damaged-*")] == [before]
    else:
        run(world)
        assert sorted(world.totals.history("Main.json")) == [DAY, "2026-12-31"]


def test_stated_links_that_cannot_be_read_are_never_replaced(world):  # C1-02
    run(world)
    body = {"item": "card:3/secret3", "cardmarket_product": 3003, "source": "manual"}
    assert world.api.put("/api/v1/prices/links", json=body).status_code == 200
    path = world.tmp / "prices" / "recorded_links.json"
    path.write_text(path.read_text()[:-9])
    before = path.read_bytes()
    assert world.api.put("/api/v1/prices/links", json={**body, "item": "card:4/secret4", "cardmarket_product": 3004}).status_code == 503
    assert world.api.get("/api/v1/prices/value", params={"item": "card:3/plain3"}).status_code == 503
    with pytest.raises(OSError, match="recorded_links.json"):
        run(world)
    assert path.read_bytes() == before


def test_a_deleted_collection_leaves_its_totals_to_nobody(world):  # C1-05
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 5)), "Main.json")
    run(world)
    world.files.delete_collection("Main.json")
    world.files.save_collection(Collection(name="Other", cards=[]), "Main.json")
    assert world.api.get("/api/v1/collections/Main.json/value-history").json()["points"] == []
    world.files.delete_collection("Main.json")
    world.today.day = date(2026, 12, 31)
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 1)), "B.json")
    run(world)
    world.files.rename_collection("B.json", "Main.json")
    assert {day: t["copies"] for day, t in world.totals.history("Main.json").items()} == {"2026-12-31": 1}
    closed = json.loads((world.tmp / "prices" / "collection_totals.json").read_text())["closed"]
    assert [(c["name"], list(c["days"])) for c in closed] == [("Main.json", [DAY])]


def test_a_purchase_later_on_the_day_is_in_the_total_of_the_day(world):  # C1-10
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 1)), "Main.json")
    run(world)
    assert not world.job.due(NOON + timedelta(hours=2), NOON)
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 9)), "Main.json")
    assert world.job.due(NOON + timedelta(hours=2), NOON) and not world.job.due(NOON + timedelta(minutes=5), NOON)
    run(world)
    assert world.totals.history("Main.json")[DAY]["copies"] == 9 and not world.job.due(NOON + timedelta(hours=4), NOON)


def test_days_outside_the_games_life_are_refused(world):  # C1-08
    run(world)
    for item in ("card:3/plain3", "sealed:cm-9001"):
        for day in ("0001-01-01", "9999-12-31", "1998-12-31", "x"):
            assert world.api.get("/api/v1/prices/value", params={"item": item, "day": day}).status_code == 400
            for end in ("from", "to"):
                assert world.api.get("/api/v1/prices/history", params={"item": item, end: day}).status_code == 400
        assert world.api.get("/api/v1/prices/history", params={"item": item, "from": "1999-01-01", "to": "2199-12-31"}).status_code == 200


def test_the_bulk_file_is_unpacked_for_whoever_does_not_take_gzip(world):  # C1-14
    run(world)
    url = "/api/v1/prices/current/" + world.api.get("/api/v1/prices/current").json()["version"]
    for header, packed in (("identity", False), ("gzip;q=0", False), ("gzip, br", True), ("*", True), ("br;q=1, gzip;q=0.5", True)):
        answer = world.api.get(url, headers={"Accept-Encoding": header})
        assert (answer.headers.get("content-encoding") == "gzip") is packed and answer.json()["day"] == DAY, header


def test_a_text_that_is_no_rarity_never_gets_a_price(world):
    """"New" and "2" where the rarity belongs: no price for them, and they disturb no real one."""
    world.files.save_collection(collection((3, "PLN-EN003", "New", 1), (4, "PLN-EN004", "2", 1)), "mine.json")
    run(world)
    plain, new, number = world.book.values([PLAIN, CardRef(3, "PLN-EN003", "New"), CardRef(4, "PLN-EN004", "2")])
    assert plain.price.value == 30.0 and plain.confirmed
    assert (new.price.value, new.price.low, new.price.state, number.price.value) == (None, None, "none", None)
    assert world.files.load_collection("mine.json").cards[0].variants[0].rarity == "New"


def test_a_product_names_its_printings_only_if_the_link_is_certain_or_stated(world):
    run(world)
    found = world.book.printings_by_product(catalog())
    assert [ref.variant_id for ref in found[1003]] == ["plain3"]
    assert 2003 not in found and 3003 not in found  # one of two versions, and nobody knows which
    world.book.record_link(OPEN.key, {"cardmarket": 3003}, "Stated")
    assert [ref.variant_id for ref in world.book.printings_by_product(catalog())[3003]] == ["secret3"]


def test_the_total_of_a_day_looks_for_a_copy_as_money_does(world):
    """The copy is German and has an id of its own; Money takes it as the printing of the catalog that it is."""
    world.history.add_points([point(44.0)])  # recorded for the catalog's printing
    world.files.save_collection(collection((3, "MIX-DE003", "Secret Rare", 1)), "Main.json")
    run(world)
    assert world.totals.history("Main.json")[DAY]["value"] == 4400


def test_the_copies_whose_version_is_open_are_named_beside_the_values(world):
    """A range that covers the dearest version says nothing; which cards are open does."""
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 1), (4, "MIX-DE004", "Secret Rare", 2)), "Main.json")
    run(world)
    answer = world.api.get("/api/v1/collections/Main.json/value-history").json()
    assert answer["open_versions"] == [{"card_id": 4, "name": "x", "set_code": "MIX-EN004", "rarity": "Secret Rare", "copies": 2}]
    assert answer["points"][-1]["high"] == "130.00"  # the range stays for programs


def test_a_proof_of_last_time_is_given_up_when_a_statement_it_may_rest_on_is_taken_back(world, monkeypatch):
    every_kind(world, monkeypatch)
    stated = {(4, "PLN-EN004", "Ultra Rare"): 1004}
    with gzip.open(world.book.links_path, "rb") as handle:
        document = json.loads(handle.read())
    proven = world.book._proven_before({})
    assert proven
    document["stated"] = [[*printing, product] for printing, product in stated.items()]
    market_values.write_atomic(world.book.links_path, gzip.compress(json.dumps(document).encode()))
    assert world.book._proven_before(stated) == proven
    assert not any(code.startswith("PLN-") for _, code, _ in world.book._proven_before({}))
    assert any(code.startswith("PLN-") for _, code, _ in proven)


def test_undo_takes_back_only_its_own_choice(world):
    """Undo of a first "Keep" also forgot what another device had chosen since."""
    run(world)
    item = "card:3/secret3"

    def keep(product):
        body = {"item": item, "cardmarket_product": product, "source": "manual", "chosen": True}
        return world.api.put("/api/v1/prices/links", json=body).json()["recorded"]["recorded_at"]

    def undo(recorded_at, made):
        return world.api.post("/api/v1/prices/links/undo", json={"item": item, "recorded_at": recorded_at, "made": made})

    def now():
        return (world.api.get("/api/v1/prices/links", params={"item": item}).json()["recorded"] or {}).get("cardmarket")

    mine = keep(3003)
    keep(3004)  # the other device
    for answer in (undo(None, mine), undo(mine, "2026-01-01T00:00:00Z")):
        assert answer.status_code == 409 and now() == 3004
    theirs = world.api.get("/api/v1/prices/links", params={"item": item}).json()["recorded"]["recorded_at"]
    assert undo(None, theirs).status_code == 200 and now() is None
    assert undo(None, theirs).status_code == 200  # sent again after a lost answer
    assert undo(theirs, "").status_code == 200 and now() == 3004  # taking back the forgetting


def test_the_mark_of_a_product_that_came_with_a_correction_stays_as_it_was_last(world):
    """A page from before the update only sends the product: the mark went after five other choices, and came back after
    a fresh "Keep"."""
    run(world)
    item = "card:3/secret3"
    key = world.book.link_key(CardRef(3, "MIX-EN003", "Secret Rare"))

    def old_page(product):
        world.book.record_link(key, {"item": item, "cardmarket": product, "source": "manual"}, "Stated", is_chosen=False)
        return world.book.recorded()[key].get("moved", False)

    world.book.record_link(key, {"item": item, "cardmarket": 3003, "moved": True}, "Followed a correction")
    for product in range(3010, 3017):
        world.book.record_link(key, {"item": item, "cardmarket": product, "source": "manual"}, "Stated")
    assert old_page(3003)
    world.book.record_link(key, {"item": item, "cardmarket": 3003, "source": "manual"}, "Kept")  # for this very printing
    world.book.record_link(key, {"item": item, "cardmarket": 3010, "source": "manual"}, "Stated")
    assert not old_page(3003)


def test_a_price_stated_for_exactly_that_copy_comes_before_a_guess(world):
    """A German copy with its own id and a price recorded under it counted with the cheapest English version instead."""
    from src.services.sealed.prices import CollectedPrices
    from src.services.ledger.model import ItemRef

    world.history.add_points([{"subject": {"kind": "variant", "card_id": "3", "variant_id": "own3"}, "source": "manual", "currency": "EUR",
                               "price": 44.0, "observed_at": "2026-12-20", "price_type": "market"}])
    copy = CollectionCard(card_id=3, name="Card 3", variants=[CollectionVariant(variant_id="own3", set_code="MIX-DE003", rarity="Secret Rare",
                                                                               entries=[CollectionEntry(quantity=1)])])
    world.files.save_collection(Collection(name="Main", cards=[copy]), "Main.json")
    run(world)
    assert world.totals.history("Main.json")[DAY]["value"] == 4400
    assert world.api.get("/api/v1/collections/Main.json/value-history").json()["open_versions"] == []
    prices = CollectedPrices(lambda: ShownPrices(None, world.book), world.job.catalog().get_card)
    item = ItemRef(kind="card", key="3/own3", info={"card_id": 3, "variant_id": "own3", "set_code": "MIX-DE003", "rarity": "Secret Rare"})
    assert prices.quote(item, DAY).amount == 4400
    # The collection page takes it from the row of the copy's own code, beside the catalog's printings.
    columns = world.book.current()["printings"]
    assert columns["value"][list(zip(columns["card_id"], columns["set_code"])).index((3, "MIX-DE003"))] == 4400


def test_a_links_file_from_before_the_update_gives_no_proofs(world, monkeypatch):
    """It does not say which statements it was made with: one that was taken back since would go unnoticed."""
    every_kind(world, monkeypatch)
    with gzip.open(world.book.links_path, "rb") as handle:
        document = json.loads(handle.read())
    assert world.book._proven_before({})
    del document["stated"]
    market_values.write_atomic(world.book.links_path, gzip.compress(json.dumps(document).encode()))
    assert world.book._proven_before({}) == {}


def test_a_proof_is_given_up_when_a_typed_address_of_its_set_is_removed(world, monkeypatch):
    every_kind(world, monkeypatch)
    with gzip.open(world.book.links_path, "rb") as handle:
        document = json.loads(handle.read())
    proven = world.book._proven_before({})
    document["typed"] = [["plain-set", "card4", 1, "Ultra Rare"]]
    market_values.write_atomic(world.book.links_path, gzip.compress(json.dumps(document).encode()))
    assert world.book._proven_before({}, {("plain-set", "card4", 1, "Ultra Rare")}) == proven
    assert proven and world.book._proven_before({}) == {}  # any proof may have rested on it
