"""Deleting an imported order can take its cards along: only its own, only those that are still there. All data is invented."""

import os
from datetime import date

import pytest

from src.core.models import Collection
from src.services import money_entries
from src.services.money_entries import MoneyEntries
from src.services.price_history import PriceHistoryStore
from src.services.purchase_import import delete_order_with_cards
from tests.ledger_helpers import tx, world  # noqa: F401
from tests.test_import_drafts import api, imports, read  # noqa: F401
from tests.test_old_orders import service  # noqa: F401
from tests.test_order_times import ARRIVED, SENT, save


@pytest.fixture
def shop(imports):  # noqa: F811
    class Shop:
        orders = imports._entries().purchases
        prices = PriceHistoryStore(os.path.join(os.path.dirname(imports.ledger.path), "prices.json"), "none", "none")
        store, operations = imports.operations.store, imports.operations

        def order(self, text=ARRIVED, arrived=True, **options):
            return save(imports, read(imports, text, collection="main.json", arrived=arrived, **options)).result["transaction_id"]

        def delete(self, order, **more):
            return delete_order_with_cards(self.orders, order, remove_cards=True, history=self.prices, **more)

        def copies(self, name="main.json"):
            found = {}
            for card in self.store.load_collection(name).cards:
                for variant in card.variants:
                    for entry in variant.entries:
                        key = card.name, entry.storage_location
                        found[key] = found.get(key, 0) + entry.quantity
            return found

        def change(self, do, name="main.json"):
            collection = self.store.load_collection(name)
            do(collection)
            self.store.save_collection(collection, name)

        def removable(self, order):
            entries = MoneyEntries(self.orders)
            return [line.removable for line in entries.with_cards(entries.get(order)).lines]

    return Shop()


def entry_of(collection, name="Test Dragon"):
    return next(e for c in collection.cards if c.name == name for v in c.variants for e in v.entries)


def test_its_cards_go_and_one_undo_brings_back_all(shop):
    before = shop.copies()
    order = shop.order()
    after = shop.copies()
    assert shop.removable(order) == [2, 4]
    gone = shop.delete(order)
    assert gone["cards_removed"] == {"main.json": 6} and gone["warnings"] == [] and shop.copies() == before
    shop.operations.undo(gone["operation_id"])
    assert shop.copies() == after and shop.removable(order) == [2, 4]
    assert shop.delete(order)["cards_removed"] == {"main.json": 6} and shop.copies() == before


def test_the_cards_that_arrived_later_in_two_parcels(shop):
    before, order = shop.copies(), shop.order(SENT, arrived=False)
    assert shop.removable(order) == [0, 0]
    entries = MoneyEntries(shop.orders)
    first, second = (line.id for line in entries.get(order).lines)
    entries.receive(order, {second: 1}, "2026-11-08", collection="main.json")
    entries.receive(order, {second: 2}, "2026-11-09", collection="main.json")
    assert shop.removable(order) == [0, 3]
    gone = shop.delete(order)
    assert gone["cards_removed"] == {"main.json": 3} and gone["warnings"] == [] and shop.copies() == before


def test_equal_cards_that_were_there_before_stay(shop):
    one = shop.order()
    both = shop.copies()
    two = shop.order(ARRIVED.replace("1900000001", "1900000002"))
    assert shop.delete(two)["cards_removed"] == {"main.json": 6} and shop.copies() == both
    assert shop.removable(one) == [2, 4]


def test_moved_cards_are_found_and_missing_ones_are_named(shop):
    before, order = shop.copies(), shop.order()
    shop.change(lambda c: setattr(entry_of(c), "storage_location", "Elsewhere"))
    shop.change(lambda c: setattr(entry_of(c, "Lonely Knight"), "quantity", 1))
    gone = shop.delete(order)
    assert gone["cards_removed"] == {"main.json": 3} and shop.copies() == {("Test Dragon", "Elsewhere"): before["Test Dragon", "Box"]}
    [note] = gone["warnings"]
    assert "Lonely Knight" in note and "3 of 4" in note


def test_sold_copies_are_not_taken_a_second_time(shop, imports):  # noqa: F811
    before, order = shop.copies(), shop.order()
    line = imports.ledger.get(order).lines[1]
    imports.ledger.record(tx("sell", {"item": line.item, "quantity": 3, "amount": "9.00"}, date="2026-11-20"))  # the collection still has them
    assert shop.removable(order) == [2, 1]
    gone = shop.delete(order, release_sales=True)
    assert gone["cards_removed"] == {"main.json": 3} and shop.copies() == {**before, ("Lonely Knight", None): 3}


def test_one_card_on_two_lines_is_given_out_once(shop):
    twice = ARRIVED.replace("4 Lonely Knight 004 EN EX TLK R 1,05 EUR\n", "3 Lonely Knight 004 EN EX TLK R 1,05 EUR\n1 Lonely Knight 004 EN EX TLK R 1,05 EUR\n")
    before, order = shop.copies(), shop.order(twice)
    assert sum(shop.removable(order)) == 6
    gone = shop.delete(order)
    assert gone["cards_removed"] == {"main.json": 6} and gone["warnings"] == [] and shop.copies() == before


def test_a_renamed_collection_is_found_and_a_deleted_one_named(shop):
    order = shop.order()
    shop.store.rename_collection("main.json", "between.json")
    shop.change(lambda c: setattr(entry_of(c), "storage_location", "Elsewhere"), "between.json")  # what happened under an earlier name counts too
    shop.store.rename_collection("between.json", "other.json")
    gone = shop.delete(order)
    assert gone["cards_removed"] == {"other.json": 6} and shop.copies("other.json") == {("Test Dragon", "Elsewhere"): 4}
    shop.operations.undo(gone["operation_id"])
    shop.store.delete_collection("other.json")
    gone = shop.delete(order)
    assert not any(gone["cards_removed"].values()) and "could not be read" in gone["warnings"][0]


def test_another_collection_under_the_old_name_is_left_alone(shop):
    order = shop.order()
    mine = shop.copies()
    shop.store.rename_collection("main.json", "other.json")
    shop.store.save_collection(Collection(name="New", cards=shop.store.load_collection("other.json").cards), "main.json")
    assert shop.delete(order)["cards_removed"] == {"other.json": 6}
    assert shop.copies() == mine and sum(shop.copies("other.json").values()) == sum(mine.values()) - 6


def test_an_order_whose_cards_were_left_out_of_the_choice_keeps_them(shop):
    order = shop.order()
    after = shop.copies()
    gone = delete_order_with_cards(shop.orders, order, remove_cards=False, history=shop.prices)
    assert gone["kept_cards"] and shop.copies() == after


def test_the_page_and_an_assistant_get_the_same_choice(shop, api, monkeypatch):  # noqa: F811
    from src.api import routes_purchases
    from src.services import purchases_service as module
    monkeypatch.setattr(module, "purchases_service", shop.orders)
    monkeypatch.setattr(routes_purchases, "purchases_service", shop.orders)
    before, order = shop.copies(), shop.order()
    entry = api("GET", f"/money/entries/{order}").json()
    assert [line["removable"] for line in (entry.get("data") or entry)["line_list"]] == [2, 4]
    answer = api("DELETE", f"/purchases/{order}?remove_cards=true")
    assert answer.status_code == 200 and shop.copies() == before


def test_an_order_that_only_the_ledger_is_told_about_still_brings_its_cards(shop, api, imports, monkeypatch):  # noqa: F811
    """``POST /ledger/transactions/{id}/receive``: into the collection of the import, and never twice."""
    from src.api import routes_ledger
    from src.services.ledger import service as ledger_module
    monkeypatch.setattr(ledger_module, "ledger_service", imports.ledger)
    monkeypatch.setattr(routes_ledger.purchases, "purchases_service", shop.orders)
    before, order = shop.copies(), shop.order(SENT, arrived=False)
    first, second = (line.id for line in MoneyEntries(shop.orders).get(order).lines)

    class Day:
        @staticmethod
        def today():
            return date(2026, 11, day)

    monkeypatch.setattr(money_entries, "date", Day)
    for day in (9, 10):
        answer = api("POST", f"/ledger/transactions/{order}/receive", {"lines": {second: 1}}, key="came")
        assert answer.status_code == 200 and answer.json()["warnings"] == [] and shop.copies()["Lonely Knight", None] == 1
    assert api("POST", f"/ledger/transactions/{order}/receive", {"lines": {first: 1}}, key="came").status_code == 409
    done = api("POST", f"/ledger/transactions/{order}/receive", {}).json()
    assert MoneyEntries(shop.orders).get(order).received_on == "2026-11-10"
    assert [line["expected"] for line in done["transaction"]["lines"]] == [0, 0] and sum(shop.copies().values()) == sum(before.values()) + 6
    shop.operations.undo(done["operation_id"])
    assert sum(shop.copies().values()) == sum(before.values()) + 1


def test_cards_that_reach_no_collection_are_named_with_the_way_out(shop, api, imports, monkeypatch):  # noqa: F811
    from src.api import routes_ledger
    monkeypatch.setattr(routes_ledger.purchases, "purchases_service", shop.orders)
    before, order = shop.copies(), shop.order(SENT, arrived=False)
    path = f"/money/entries/{order}/arrived"
    said = api("POST", path, {"received_on": "2026-11-09"}).json()
    assert shop.copies() == before and "not added to a collection" in said["warnings"][0] and path in said["warnings"][0]
    assert api("POST", "/undo", {"operation_id": said["operation_id"]}).status_code == 200  # as the warning says
    done = api("POST", path, {"received_on": "2026-11-09", "collection": "main.json"}).json()
    assert done["warnings"] == [] and done["added"] == 6 and sum(shop.copies().values()) == sum(before.values()) + 6
    shop.operations.undo(done["operation_id"])
    assert api("POST", path, {"received_on": "2026-11-09", "collection": None}).json()["warnings"] == []  # said on purpose


BOXES = ARRIVED.replace("Article Value", "Yugioh Boosters:\n3 Test Defenders Booster Box EN TDE sealed 50,00 EUR\n"
                        "Sleeves:\n1 50 Test Sleeves EN TSLV new 2,00 EUR\nArticle Value")


def shelf(imports, product):  # noqa: F811
    """Sealed copies the owner has, and what they cost together."""
    lots = [lot for lot in imports.ledger.lots(kind="sealed") if lot.item.key == product]
    return sum(lot.on_hand for lot in lots), [lot.remaining_cost for lot in lots if lot.on_hand]


@pytest.mark.parametrize("remove", [False, True])
def test_sealed_products_stay_or_go_with_the_cards(shop, imports, remove):  # noqa: F811
    product = imports.world.product("Test Defenders Booster Box")
    before, order = shop.copies(), shop.order(BOXES)
    after = shop.copies()
    assert shelf(imports, product) == (3, [15153])
    assert sorted(line.in_stock for line in MoneyEntries(shop.orders).get(order).lines) == [0, 0, 0, 3]
    gone = delete_order_with_cards(shop.orders, order, remove_cards=remove, history=shop.prices)
    assert gone["warnings"] == [] and shop.copies() == (before if remove else after)
    # Kept without a purchase record: the cost is unknown, never zero.
    assert shelf(imports, product) == ((0, []) if remove else (3, [None]))
    shop.operations.undo(gone["operation_id"])
    assert shop.copies() == after and shelf(imports, product) == (3, [15153])


def test_only_the_sealed_products_that_are_still_there_stay(shop, imports):  # noqa: F811
    product = imports.world.product("Test Defenders Booster Box")
    order = shop.order(BOXES)
    item = imports.world.products.get(product).item("EN")
    imports.ledger.record(tx("sell", {"item": item, "quantity": 1, "amount": "60.00"}))
    delete_order_with_cards(shop.orders, order, remove_cards=False, history=shop.prices, release_sales=True)
    assert shelf(imports, product) == (2, [None])


def test_sealed_products_on_their_way_do_not_appear_on_the_shelf(shop, imports):  # noqa: F811
    product = imports.world.product("Test Defenders Booster Box")
    order = shop.order(BOXES.replace("Arrived 09.11.2026", "Sent 06.11.2026"), arrived=False)
    delete_order_with_cards(shop.orders, order, remove_cards=False, history=shop.prices)
    assert shelf(imports, product) == (0, [])


@pytest.mark.parametrize("first", [True, False], ids=["small first", "small last"])
def test_of_two_spellings_the_one_of_the_order_leaves(shop, first):  # noqa: F811
    before = shop.copies()
    order = shop.order()
    mine = lambda c: next(v for card in c.cards if card.name == "Lonely Knight" for v in card.variants)  # noqa: E731

    def beside(collection):
        variant = mine(collection)
        other = variant.entries[0].model_copy(update={"quantity": 1, "language": "en", "purchase_price": 0.25, "purchase_date": "2025-01-01"})
        variant.entries.insert(0 if first else len(variant.entries), other)

    shop.change(beside)
    stacks = lambda: sorted((e.language, e.quantity, e.purchase_price, e.purchase_date) for e in mine(shop.store.load_collection("main.json")).entries)  # noqa: E731
    was = stacks()
    gone = shop.delete(order)
    assert stacks() == [("en", 1, 0.25, "2025-01-01")] and gone["warnings"] == [] and before
    shop.operations.undo(gone["operation_id"])
    assert stacks() == was


@pytest.mark.parametrize("later", [True, False], ids=["a second spelling came later", "alone"])
def test_an_order_whose_cards_went_onto_a_small_letter_stack_takes_them_from_it(shop, later):  # noqa: F811
    def knights(collection):
        return next(v for card in collection.cards if card.name == "Lonely Knight" for v in card.variants)

    def add(collection, language, copies):
        variant = knights(collection)
        variant.entries.insert(0, variant.entries[0].model_copy(update={"language": language, "quantity": copies, "purchase_price": None}))

    first = shop.order()
    shop.change(lambda c: setattr(knights(c).entries[0], "language", "en"))  # an older file, then the same order again
    second = shop.order(ARRIVED.replace("1900000001", "1900000002"), again=True)
    assert [e.language for e in knights(shop.store.load_collection("main.json")).entries] == ["en"] and first != second
    if later:
        shop.change(lambda c: add(c, "EN", 1))
    stacks = lambda: sorted((e.language, e.quantity) for e in knights(shop.store.load_collection("main.json")).entries)  # noqa: E731
    held = dict(stacks())["en"]
    gone = shop.delete(second)
    assert gone["warnings"] == [] and dict(stacks()) == {"en": held // 2, **({"EN": 1} if later else {})}
    shop.operations.undo(gone["operation_id"])
    assert dict(stacks())["en"] == held
