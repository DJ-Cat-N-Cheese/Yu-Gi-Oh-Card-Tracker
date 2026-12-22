"""The repair of the catalog and what builds on purchases: scans into an opened product, orders with their cards, orders of
the old list, and the costs per collection. All cards, orders and prices are invented."""

import json
import os

import pytest

from src.services import operations as operations_module
from src.services import purchases_service as purchases_module
from src.services.ledger.model import Pull
from src.services.price_history import PriceHistoryStore
from src.services.purchase_import import delete_order_with_cards
from src.services.purchases_service import PurchaseItem, PurchaseOrder, PurchaseOrderInput, PurchasesService, order_fingerprint
from src.services.results_service import ResultsService
from src.services.scan_into_opening import OpeningScanner, Place
from src.services.sealed.openings import Assignment, OpeningService, StartOpening
from src.services.sealed.products import ProductInput, ProductService
from src.services.stack_history import Departures
from tests.test_catalog_auto import _codes, _restore_rows, env  # noqa: F401 (fixtures)
from tests.test_catalog_repair import _stack, world  # noqa: F401
from tests.test_catalog_repair_ledger import OLD, REAL, RIGHT, WRONG, booked, card, fix, money, owned, shop, undo  # noqa: F401


@pytest.fixture
def app(shop, monkeypatch):  # noqa: F811
    monkeypatch.setattr(operations_module, "operations", shop.operations)
    shop.orders = PurchasesService(str(shop.data / "purchases"), shop.ledger)
    monkeypatch.setattr(purchases_module, "purchases_service", shop.orders)
    shop.results = ResultsService(shop.ledger, shop.persistence)
    shop.prices = PriceHistoryStore(str(shop.data / "prices" / "price_history.json"), "none", "none")
    return shop


def item(**more):
    return PurchaseItem(**{"card_id": 1, "variant_id": OLD, "card_name": "First Dragon", "set_code": WRONG[0], "rarity": WRONG[1], "image_id": 1,
                           "quantity": 2, "unit_price": 4.0, "condition": "Near Mint", "language": "DE", "first_edition": True,
                           "collection": "Main.json", "storage_location": "Box", **more})


def delete(app, order_id):
    return delete_order_with_cards(app.orders, order_id, remove_cards=True, history=app.prices)


def costs(app, *names):
    """{collection: cost of its cards}, and whether one of them is an assumption."""
    found = {name: app.results.results(collections=[name]) for name in names}
    return {name: one.totals.money["held_cost"] for name, one in found.items()}, any("assumption" in n for one in found.values() for n in one.notes)


@pytest.mark.parametrize("undone", [False, True])
def test_a_scanned_pull_keeps_its_copy_and_its_scan(app, undone):
    app.own(_stack(*WRONG, 1, vid=OLD, storage_location="Old copies"))
    products = ProductService(app.ledger)
    product = products.create(ProductInput(name="Test Box", type="booster_box", set_codes=["GAM"], packs_per_box=1, cards_per_pack=3)).result["id"]
    products.add_stock(product, 1, "2026-11-01", total="12.00", language="DE")
    openings = OpeningService(app.ledger)
    opening = openings.start(StartOpening(product_id=product, date="2026-11-02")).result["id"]
    scanner = OpeningScanner(app.operations, openings)
    for n in range(2):
        scanner.record(Assignment(card=card(), source_ref=f"scan-{n}", opening_id=opening), Place("Main.json", "Box"))
    figures = money(app)
    fix(app)
    if undone:
        assert undo(app) == []
    code, vid = (WRONG[0], OLD) if undone else (REAL[0], RIGHT)
    pulls = app.ledger.records("pull", Pull).values()
    assert {(p.item.key, p.item.info["set_code"]) for p in pulls} == {(f"1/{vid}", code)} and {p.source_ref for p in pulls} == {"scan-0", "scan-1"}
    assert money(app) == figures and openings.view(opening) and owned(app) == {vid: (code, WRONG[1], 3)}
    result, _, _ = scanner.take_out("scan-0")
    assert not result.get("warnings")
    entries = app.persistence.load_collection("Main.json").cards[0].variants[0].entries
    assert {e.storage_location: e.quantity for e in entries} == {"Old copies": 1, "Box": 1}, "the scanned copy went, not the old one"
    assert booked(app) == {vid: (code, WRONG[1], 1)}


@pytest.mark.parametrize("undone", [False, True])
def test_an_order_keeps_its_cards_its_price_and_its_way_back(app, undone):
    order = app.orders.create_order(PurchaseOrderInput(order_date="2026-11-01", seller="Test", items=[item()]))
    figures = money(app)
    fix(app)
    if undone:
        assert undo(app) == []
    vid, code = (OLD, WRONG[0]) if undone else (RIGHT, REAL[0])
    [shown] = app.orders.get_order(order.id).items
    assert (shown.variant_id, shown.set_code, shown.unit_price, shown.collection, shown.storage_location, shown.added_to_collection) == (
        vid, code, 4.0, "Main.json", "Box", True)
    assert money(app) == figures
    before = owned(app), booked(app)
    gone = delete(app, order.id)
    assert gone["cards_removed"] == {"Main.json": 2} and gone["warnings"] == [] and owned(app) == {vid: (code, WRONG[1], 1)}
    app.operations.undo(gone["operation_id"])
    assert (owned(app), booked(app)) == before


def test_a_deleted_order_comes_back_as_it_was_and_the_next_repair_corrects_it(app):
    app.own(_stack(*WRONG, 2, vid=OLD))
    order = app.orders.create_order(PurchaseOrderInput(order_date="2026-11-01", items=[item()]))
    gone = delete(app, order.id)
    assert owned(app) == {}
    fix(app)
    app.operations.undo(gone["operation_id"])
    assert owned(app) == booked(app) == {OLD: (*WRONG, 2)}
    fix(app)
    assert owned(app) == booked(app) == {RIGHT: (*REAL, 2)} and app.orders.get_order(order.id).items[0].variant_id == RIGHT


def test_an_import_of_the_same_order_is_still_recognised(app):
    print_of = lambda which: order_fingerprint("other", "Test", "2026-11-01", [which])  # noqa: E731
    order = app.orders.create_order(PurchaseOrderInput(order_date="2026-11-01", seller="Test", items=[item()]), import_fingerprint=print_of(item()))
    fix(app)
    right = item(variant_id=RIGHT, set_code=REAL[0])
    assert app.orders.find_duplicate("other", None, print_of(right)).id == app.orders.find_duplicate("other", None, print_of(item())).id == order.id
    assert app.orders.find_duplicate("other", None, print_of(item(quantity=3))) is None


@pytest.mark.parametrize("first", ["move", "repair"])
def test_orders_of_the_old_list_follow_before_and_after_their_move(app, first):
    old = PurchaseOrder(id="old", platform="cardmarket", external_order_id="77", seller="Test", order_date="2025-11-01", items=[item()],
                        created_at="2025-11-01T10:00:00+00:00", updated_at="2025-11-01T10:00:00+00:00")
    os.makedirs(app.orders.directory, exist_ok=True)
    with open(app.orders.path, "w", encoding="utf-8") as handle:
        json.dump({"schema_version": 1, "orders": {"old": old.model_dump(mode="json")}}, handle)

    def move():
        plan = app.orders.plan_move(app.results.owned_copies)
        assert not plan.not_owned and [row.action for row in plan.rows] == ["move"]
        app.orders.move(plan.token, app.results.owned_copies)

    if first == "move":
        move()
        fix(app)
    else:
        seen = app.orders.plan_move(app.results.owned_copies).token
        fix(app)
        assert app.orders.plan_move(app.results.owned_copies).token != seen, "what was shown names the old printing"
        move()
    [shown] = app.orders.get_order("old").items
    assert (shown.variant_id, shown.set_code, shown.collection, shown.unit_price, shown.added_to_collection) == (RIGHT, REAL[0], "Main.json", 4.0, True)
    assert booked(app) == {RIGHT: (*REAL, 2)} and not app.orders.plan_move(app.results.owned_copies).rows, "nothing is moved twice"


def test_costs_stay_with_the_collection_an_order_names(app):
    app.own(_stack(*WRONG, 2, vid=OLD))
    app.own(_stack(*WRONG, 2, vid=OLD, storage_location="Other box"), name="Other.json")
    for name, price in (("Main.json", 90.0), ("Other.json", 1.0)):
        app.orders.create_order(PurchaseOrderInput(order_date="2026-11-01", items=[item(collection=name, unit_price=price)]))
    before = costs(app, "Main.json", "Other.json")
    assert before == ({"Main.json": 18000, "Other.json": 200}, False)
    fix(app)
    assert set(booked(app)) == {RIGHT} and costs(app, "Main.json", "Other.json") == before
    assert undo(app) == [] and set(booked(app)) == {OLD} and costs(app, "Main.json", "Other.json") == before


@pytest.mark.parametrize("when", ["before", "after"])
def test_copies_moved_by_hand_are_noticed_under_either_name(app, when):
    app.own(_stack(*WRONG, 2, vid=OLD))
    app.own(_stack(*WRONG, 2, vid=OLD, storage_location="Other box"), name="Other.json")
    for name, price in (("Main.json", 90.0), ("Other.json", 1.0)):
        app.orders.create_order(PurchaseOrderInput(order_date="2026-11-01", items=[item(collection=name, unit_price=price)]))

    def swap():
        for name, step in (("Main.json", -1), ("Other.json", 1), ("Other.json", -1), ("Main.json", 1)):
            def change(collection, step=step):
                collection.cards[0].variants[0].entries[0].quantity += step
                return True
            app.persistence.update_collection(name, change)

    if when == "before":
        swap()
    fix(app)
    if when == "after":
        swap()
    assert costs(app, "Main.json", "Other.json")[1]
    moved = Departures()
    moved.read()
    assert {(file, printing[1]) for file, printing in moved.by_hand(app.operations.list(limit=1000))} == {("Main.json", RIGHT), ("Other.json", RIGHT)}
