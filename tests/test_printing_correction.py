"""A corrected set code takes the purchase along, and "What you paid" counts one collection. Everything is invented."""

import random

import pytest

from src.api import common, routes_purchases
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core.utils import generate_variant_id
from src.services.ledger.service import TransactionInput
from src.services.purchase_models import PurchaseItem, PurchaseOrderInput
from src.services.purchases_service import PurchasesService
from src.services.sealed.yugioh import CardInput
from tests.ledger_helpers import card, check_results, world  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401
from tests.test_ledger_results import results, sell  # noqa: F401

CODE, WRONG, RIGHT = "TDE-EN001", "Common", {"set_code": "ZZZZ-EN999", "rarity": "Ultra Rare", "image_id": 1001}
OLD, NEW = generate_variant_id(1001, CODE, WRONG, 1001), generate_variant_id(1001, *RIGHT.values())
MEANT = {**RIGHT, "not_in_catalog": True}
BOUGHT = CardInput(card_id=1001, variant_id=OLD, name="Test Card 1", set_code=CODE, rarity=WRONG, image_id=1001)


@pytest.fixture
def shop(world, results, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(common, "persistence_manager", lambda: world.store)
    monkeypatch.setattr(routes_purchases, "purchases_service", PurchasesService(str(world.path) + "-purchases", world.ledger))
    world.prices.cents = {"1001": 1000}

    def collection(name, *stacks):
        world.store.save_collection(Collection(name=name, cards=[CollectionCard(card_id=1001, name="Test Card 1", variants=[CollectionVariant(
            variant_id=OLD, set_code=CODE, rarity=WRONG, image_id=1001,
            entries=[CollectionEntry(quantity=copies, market_value=None, storage_location=place, condition=condition) for place, copies, condition in stacks])])]), name)

    def order(name, copies, price, currency="EUR", date="2026-10-03", **more):
        return routes_purchases.purchases_service.create_order(PurchaseOrderInput(order_date=date, currency=currency, **more, items=[PurchaseItem(
            card_id=1001, variant_id=OLD, card_name="Test Card 1", set_code=CODE, rarity=WRONG, image_id=1001, quantity=copies, unit_price=price, collection=name)])).id

    def correct(name, place="Box", copies=None, status=200, printing=RIGHT, condition="Near Mint", **changes):
        body = {"operations": [{"op": "edit", "entry": {"card_id": 1001, "variant_id": OLD, "condition": condition, "language": "EN", "first_edition": False, "storage_location": place},
                                "changes": changes, "printing": {"not_in_catalog": True, **printing}, **({"copies": copies} if copies else {})}]}
        return ok(api("POST", f"/collections/{name}/batch", body, response="summary"), status)

    def undo(change):
        return ok(api("POST", "/undo", {"operation_id": change["undo_id"]}))

    def money(name=None):
        totals = ok(api("GET", "/ledger/results", **({"collection": name} if name else {})))["totals"]
        return totals["held_cost"], totals["unknown"]["copies_held"]

    def paid(name=None):
        rows = ok(api("GET", "/purchases/cards/1001", **({"collection": name} if name else {})))["purchases"]
        return sorted((row["set_code"], row["rarity"], row["quantity"], row["unit_price"], *([row["here"]] if name else [])) for row in rows)

    world.collection, world.order, world.correct, world.undo, world.money, world.paid = collection, order, correct, undo, money, paid
    yield world
    check_results(world, results)


def _state(shop):
    """All that has to be as before after an Undo; page numbers of the records may go on."""
    def bare(value):
        return {k: bare(v) for k, v in value.items() if k not in ("revision", "updated_at", "next_line")} if isinstance(value, dict) else [bare(v) for v in value] if isinstance(value, list) else value
    return bare(dict(shop.ledger.journal.records)), [open(f"{shop.store.data_dir}/{name}").read() for name in shop.store.list_collections()], shop.money(), shop.paid()


def test_all_copies_keep_what_they_cost(shop):
    shop.collection("a.json", ("Box", 3, "Near Mint"))
    order = shop.order("a.json", 3, 4.0)
    before = _state(shop)
    change = shop.correct("a.json")
    assert change["undo_id"].startswith("co-") and change["revision"] == shop.store.collection_revision("a.json")
    assert shop.money() == ("12.00", 0) and shop.paid() == [("ZZZZ-EN999", "Ultra Rare", 3, 4.0)]
    item = routes_purchases.purchases_service.get_order(order).items[0]
    assert (item.variant_id, item.collection, item.quantity) == (NEW, "a.json", 3)
    shop.undo(change)
    assert _state(shop) == before


def test_one_of_three_takes_its_share(shop):
    shop.collection("a.json", ("Box", 3, "Near Mint"))
    order = shop.order("a.json", 3, 4.0, shipping=1.0)
    before = _state(shop)
    change = shop.correct("a.json", copies=1)
    assert shop.money() == ("13.00", 0)
    assert shop.paid() == [(CODE, WRONG, 2, 4.0), ("ZZZZ-EN999", "Ultra Rare", 1, 4.0)]
    shown = routes_purchases.purchases_service.get_order(order)
    assert [(i.variant_id, i.quantity, i.collection) for i in shown.items] == [(OLD, 2, "a.json"), (NEW, 1, "a.json")]
    assert shown.computed_total() == 13.0
    shop.undo(change)
    assert _state(shop) == before


def test_sold_copies_keep_their_name_and_their_result(shop):
    shop.collection("a.json", ("Box", 2, "Near Mint"))
    shop.order("a.json", 3, 10 / 3)
    sell(shop, BOUGHT.item(), 1, "9.00")
    realized = lambda: [(m.item.key, m.cost, m.result) for m in shop.ledger.book().movements]  # noqa: E731
    sale, before = realized(), _state(shop)
    first = shop.correct("a.json", copies=1)
    assert realized() == sale and shop.money()[1] == 0
    assert sum(lot.cost for lot in shop.ledger.book().lots.values()) == 1000
    second = shop.correct("a.json")
    assert realized() == sale and shop.money() == (f"{(1000 - sale[0][1]) / 100:.2f}", 0)
    shop.undo(second)
    shop.undo(first)
    assert _state(shop) == before


def test_a_refund_belongs_to_all_copies(shop):
    shop.collection("a.json", ("Box", 3, "Near Mint"))
    shop.order("a.json", 3, 4.0)
    [lot] = shop.ledger.book().lots
    shop.ledger.record(TransactionInput(type="adjust", date="2026-11-01", lines=[
        {"item": BOUGHT.item(), "quantity": 0, "amount": "3.00", "reason": "refund", "sources": [{"lot": lot, "quantity": 0}]}]))
    before = _state(shop)
    assert shop.money() == ("9.00", 0)
    first = shop.correct("a.json", copies=1)
    assert sorted((lot.quantity, lot.cost, lot.refunded) for lot in shop.ledger.book().lots.values()) == [(1, 300, 100), (2, 600, 200)]
    second = shop.correct("a.json")
    assert shop.money() == ("9.00", 0)
    shop.undo(second)
    shop.undo(first)
    assert _state(shop) == before


def test_only_the_purchase_of_this_collection_follows(shop):
    shop.collection("a.json", ("Box", 2, "Near Mint"))
    shop.collection("b.json", ("Box", 2, "Near Mint"))
    shop.order("b.json", 2, 1000.0, date="2026-10-01")
    shop.order("a.json", 2, 4.0)
    change = shop.correct("a.json")
    assert shop.money("a.json") == ("8.00", 0) and shop.money("b.json") == ("2000.00", 0)
    assert shop.paid("a.json") == [(CODE, WRONG, 2, 1000.0, 0), ("ZZZZ-EN999", "Ultra Rare", 2, 4.0, 2)]
    shop.undo(change)
    assert shop.money("a.json") == ("8.00", 0) and shop.paid("b.json") == [(CODE, WRONG, 2, 4.0, 0), (CODE, WRONG, 2, 1000.0, 2)]


def test_the_copy_in_the_same_state_goes_first_and_the_rest_stays_unknown(shop):
    shop.collection("a.json", ("Box", 1, "Near Mint"), ("Shelf", 2, "Played"))
    for condition, price in (("Near Mint", "5.00"), ("Played", "1.00")):
        shop.ledger.record(TransactionInput(type="buy", date="2026-10-03", lines=[
            {"item": BOUGHT.model_copy(update={"condition": condition}).item(), "quantity": 1, "amount": price}]))
    shop.correct("a.json", place="Shelf", copies=1, condition="Played")
    assert {(lot.item.key.split("/")[1], lot.cost) for lot in shop.ledger.book().lots.values()} == {(OLD, 500), (NEW, 100)}
    assert shop.money() == ("6.00", 1)


def test_another_language_or_only_another_picture(shop):
    shop.collection("a.json", ("Box", 2, "Near Mint"))
    shop.order("a.json", 2, 4.0)
    shop.correct("a.json", copies=1, printing={"set_code": "TDE-DE001", "rarity": WRONG, "image_id": 1001}, language="DE")
    shop.correct("a.json", printing={"set_code": CODE, "rarity": WRONG, "image_id": None})
    assert shop.money() == ("8.00", 0)
    assert sorted(lot.item.facets.get("language") for lot in shop.ledger.book().lots.values()) == ["DE", "EN"]


@pytest.mark.parametrize("stored", ["en", "EN"])
def test_the_purchase_follows_another_language_however_the_stack_spells_it(shop, stored):
    shop.collection("a.json", ("Box", 2, "Near Mint"))
    held = shop.store.load_collection("a.json")
    held.cards[0].variants[0].entries[0].language = stored
    shop.store.save_collection(held, "a.json")
    shop.order("a.json", 2, 4.0)
    said = lambda: [lot.item.facets.get("language") for lot in shop.ledger.book().lots.values()]  # noqa: E731
    before = said()
    done = shop.correct("a.json", printing={"set_code": "TDE-DE001", "rarity": WRONG, "image_id": 1001}, language="DE")
    assert said() == ["DE"] and before == ["EN"] and shop.money() == ("8.00", 0)
    shop.undo(done)
    assert said() == ["EN"]
    assert [e.language for e in shop.store.load_collection("a.json").cards[0].variants[0].entries] == [stored]


def test_the_purchase_in_the_stacks_language_goes_first_however_it_is_spelled(shop):
    shop.collection("a.json", ("Box", 1, "Near Mint"))
    held = shop.store.load_collection("a.json")
    held.cards[0].variants[0].entries[0].language = "en"
    shop.store.save_collection(held, "a.json")
    routes_purchases.purchases_service.create_order(PurchaseOrderInput(order_date="2026-09-01", currency="EUR", items=[PurchaseItem(
        card_id=1001, variant_id=OLD, card_name="Test Card 1", set_code=CODE, rarity=WRONG, image_id=1001, quantity=1, unit_price=1.0, language="DE",
        collection="a.json")]))
    shop.order("a.json", 1, 4.0)
    shop.correct("a.json", printing={"set_code": "TDE-FR001", "rarity": WRONG, "image_id": 1001}, language="FR")
    assert sorted((lot.item.facets.get("language"), lot.item.info.get("set_code")) for lot in shop.ledger.book().lots.values()) == [("DE", CODE), ("FR", "TDE-FR001")]


def test_a_card_from_an_opened_product_keeps_its_place(shop):
    pulled = CardInput(card_id=1001, variant_id=OLD, name="Test Card 1", set_code=CODE, rarity=WRONG, image_id=1001)
    opening = shop.running_box()
    shop.assign(pulled, opening_id=opening)
    shop.collection("a.json", ("Box", 1, "Near Mint"))
    cost, before = shop.money(), _state(shop)
    change = shop.correct("a.json")
    assert shop.money() == cost and [pull.item.info["set_code"] for pull in shop.openings.ledger.records("pull", _pull()).values()] == ["ZZZZ-EN999"]
    shop.undo(change)
    assert _state(shop) == before


def _pull():
    from src.services.ledger.model import Pull
    return Pull


def test_without_a_purchase_and_without_a_reason_nothing_is_written(shop):
    shop.collection("a.json", ("Box", 2, "Near Mint"))
    change = shop.correct("a.json", copies=1)
    assert not shop.ledger.journal.records and shop.money() == (None, 2)
    shop.undo(change)
    shop.correct("a.json", printing={"set_code": CODE, "rarity": WRONG, "image_id": 1001}, condition="Near Mint")
    assert not shop.ledger.journal.records
    entry = {"card_id": 1001, "variant_id": "nothing", "condition": "Near Mint", "language": "EN", "first_edition": False}
    assert shop.store.collection_revision("a.json") and ok(_edit(shop, entry), 404)


def _edit(shop, entry):
    from fastapi.testclient import TestClient  # noqa: F401 - the client of the fixture sends it
    return shop.api("PATCH", "/collections/a.json/entries", {"entry": entry, "changes": {}, "printing": MEANT})


@pytest.fixture(autouse=True)
def _client(shop, api):  # noqa: F811
    shop.api = api


def test_an_old_state_or_a_damaged_ledger_changes_nothing(shop):
    shop.collection("a.json", ("Box", 3, "Near Mint"))
    shop.order("a.json", 3, 4.0)
    change = shop.correct("a.json")
    revision = shop.store.collection_revision("a.json")
    shop.correct("a.json", status=404)  # these copies are not there any more
    assert shop.store.collection_revision("a.json") == revision == change["revision"]
    with open(shop.path, "ab") as ledger:
        ledger.write(b"{broken}\n{}\n")
    shop.ledger._clear_cache()
    entry = {"card_id": 1001, "variant_id": NEW, "condition": "Near Mint", "language": "EN", "first_edition": False, "storage_location": "Box"}
    answer = shop.api("PATCH", "/collections/a.json/entries", {"entry": entry, "changes": {}, "printing": {"set_code": CODE, "rarity": WRONG}})
    assert answer.status_code == 503 and shop.store.collection_revision("a.json") == revision
    with open(shop.path, "rb") as ledger:
        lines = ledger.read().removesuffix(b"{broken}\n{}\n")
    with open(shop.path, "wb") as ledger:
        ledger.write(lines)
    shop.ledger.journal.__init__(shop.path)
    shop.ledger._clear_cache()


def test_many_corrections_and_undos_never_lose_a_cent(shop):
    """Invented orders with postage, some in a currency without a rate, corrected at random and taken back in turn."""
    dice = random.Random(7)
    shop.collection("a.json", ("Box", 12, "Near Mint"))
    for number in range(4):
        shop.order("a.json", 3, dice.randint(1, 999) / 100, date=f"2026-10-0{number + 1}", shipping=dice.randint(0, 300) / 100, **({"currency": "USD"} if number % 2 else {}))
    sell(shop, BOUGHT.item(), 2, "3.33")
    shop.collection("a.json", ("Box", 10, "Near Mint"))
    before, done = _state(shop), []
    for number in range(5):
        printing = {"set_code": f"ZZZZ-EN00{number}", "rarity": "Rare", "image_id": 1001}
        done.append(shop.correct("a.json", copies=dice.randint(1, 2), printing=printing))
        balance = shop.ledger.book().balance()
        assert shop.money()[1] == before[2][1] and balance["difference"] == 0
    for change in reversed(done):
        shop.undo(change)
    assert _state(shop) == before


def test_copies_do_not_go_in_the_same_step(shop):
    """They would count as sold or lost by nobody."""
    shop.collection("a.json", ("Box", 2, "Near Mint"))
    at = {"card_id": 1001, "variant_id": OLD, "condition": "Near Mint", "language": "EN", "first_edition": False, "storage_location": "Box"}
    wrong = [{"op": "edit", "entry": at, "changes": {}, "copies": 1, "printing": MEANT}, {"op": "remove", "entry": at, "quantity": 1}]
    assert "step of its own" in shop.api("POST", "/collections/a.json/batch", {"operations": wrong}).text
    assert shop.money() == (None, 2)


def test_one_batch_corrects_several_and_one_twice(shop):
    shop.collection("a.json", ("Box", 3, "Near Mint"))
    shop.order("a.json", 3, 4.0)
    at = {"card_id": 1001, "variant_id": OLD, "condition": "Near Mint", "language": "EN", "first_edition": False, "storage_location": "Box"}
    then = {"set_code": "YYYY-EN001", "rarity": "Rare", "image_id": 1001}
    before = _state(shop)
    change = ok(shop.api("POST", "/collections/a.json/batch", {"operations": [
        {"op": "edit", "entry": at, "changes": {}, "copies": 2, "printing": MEANT},
        {"op": "edit", "entry": {**at, "variant_id": NEW}, "changes": {}, "copies": 1, "printing": {**then, "not_in_catalog": True}}]}, response="summary"))
    assert shop.money() == ("12.00", 0)
    assert shop.paid() == [(CODE, WRONG, 1, 4.0), ("YYYY-EN001", "Rare", 1, 4.0), ("ZZZZ-EN999", "Ultra Rare", 1, 4.0)]
    shop.undo(change)
    assert _state(shop) == before


def test_the_scope_of_what_you_paid(shop):
    shop.collection("a.json", ("Box", 3, "Near Mint"))
    shop.collection("b.json", ("Box", 2, "Near Mint"))
    shop.order("a.json", 4, 3.0)
    shop.order("b.json", 2, 1000.0)
    sell(shop, BOUGHT.item(), 1, "9.00")
    assert shop.paid("a.json") == [(CODE, WRONG, 2, 1000.0, 0), (CODE, WRONG, 4, 3.0, 3)]
    assert shop.paid("b.json") == [(CODE, WRONG, 2, 1000.0, 2), (CODE, WRONG, 4, 3.0, 0)]
    assert [len(row) for row in shop.paid()] == [4, 4]
    assert shop.api("GET", "/purchases/cards/1001", collection="gone.json").status_code == 404
