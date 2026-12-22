"""The repair of the catalog and what builds on purchases: scans into an opened product, orders with their cards, orders of
the old list, and the costs per collection. All cards, orders and prices are invented."""

import json
import os
from collections import Counter

import pytest

from src.services import operations as operations_module
from src.services import printing_moves
from src.services import purchases_service as purchases_module
from src.services.ledger.model import Pull
from src.services.ledger.service import ConflictError, TransactionInput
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
from tests.test_catalog_repair_ledger import DOUBLE, OLD, REAL, RIGHT, WRONG, booked, card, deal, fix, money, owned, shop, undo  # noqa: F401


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


def every_held_printing_exists(app):
    """What the ledger holds is in a collection, under the same name and as often."""
    there = Counter()
    for name in app.persistence.list_collections():
        for vid, (code, rarity, count) in owned(app, name).items():
            there[vid, code, rarity] += count
    assert there == Counter({(vid, code, rarity): count for vid, (code, rarity, count) in booked(app).items()})
    assert not app.results.results().totals.unknown.get("copies_held")


@pytest.mark.parametrize("repair", ["stands", "undone before", "undone after"])
@pytest.mark.parametrize("what", ["order", "order in two files", "purchase", "sale"])
def test_what_comes_back_after_a_repair_has_the_corrected_name(app, what, repair):
    app.own(_stack(*WRONG, 2, vid=OLD))
    if what.startswith("order"):
        items = [item(unit_price=45.0)]
        if what == "order in two files":
            app.own(_stack(*WRONG, 2, vid=OLD), name="Other.json")
            items.append(item(unit_price=9.0, collection="Other.json"))
        order = app.orders.create_order(PurchaseOrderInput(order_date="2026-11-01", items=items))
        app.prices.restore_points([{"series": {"subject": {"kind": "variant", "card_id": "1", "variant_id": OLD}, "source": "purchase", "currency": "EUR",
                                               "price_type": "purchase"}, "point": {"t": "2026-11-01", "v": 45.0, "x": {"order_id": order.id}}}], summary="Bought")
        before = money(app)
        gone = delete_order_with_cards(app.orders, order.id, remove_cards=False, history=app.prices)["operation_id"]
    else:
        bought = deal(app, quantity=2 if what == "purchase" else 3, amount="90.00")
        sold = deal(app, "sell", 1, "50.00", "2026-11-05") if what == "sale" else None
        before = money(app)
        gone = app.ledger.void(sold or bought).operation_id
    bring_back = app.operations.undo if gone.startswith("co-") else app.ledger.undo
    fix(app)
    assert set(owned(app)) == {RIGHT}
    if repair == "undone before":
        assert undo(app) == [] and set(owned(app)) == {OLD}
    bring_back(gone)
    if repair == "undone after":
        every_held_printing_exists(app)
        assert undo(app) == []
    every_held_printing_exists(app)
    assert set(booked(app)) == {RIGHT if repair == "stands" else OLD}

    def same(state):  # a number seen once never stands for other content
        return json.loads(json.dumps(printing_moves._bare([{"/".join(k): v for k, v in state[0].items()}, state[2]])))

    assert same(money(app)) == same(before)
    if what.startswith("order") and repair != "undone after":
        points = app.prices.order_points(order.id)
        assert len(points) and {p["series"]["subject"]["variant_id"] for p in points} == {RIGHT if repair == "stands" else OLD}
    if repair == "stands":
        fix(app)
        every_held_printing_exists(app)


def _joined(app):
    app.own(_stack(*REAL, 2, vid=DOUBLE, storage_location="Binder"), _stack(*WRONG, 2, vid=OLD))
    return 4


def _one(app):
    app.own(_stack(*WRONG, 2, vid=OLD))
    return 2


@pytest.mark.parametrize("how", ["order", "purchase", "corrected by hand"])
@pytest.mark.parametrize("cards", [_one, _joined])
def test_a_purchase_entered_after_the_repair_keeps_it(app, cards, how):
    """For cards one had already: the cards themselves do not change."""
    copies = cards(app)
    app.no_stack = {"other"}
    if how == "corrected by hand":
        bought = deal(app, quantity=copies, vid="other", code="GAM-DE051")
    fix(app)
    if how == "order":
        app.orders.create_order(PurchaseOrderInput(order_date="2026-12-01", items=[item(quantity=copies, variant_id=RIGHT, set_code=REAL[0])]))
    elif how == "purchase":
        deal(app, quantity=copies, vid=RIGHT, code=REAL[0])
    else:
        [line] = app.ledger.get(bought).lines
        app.ledger.update(bought, TransactionInput(type="buy", date="2026-11-01", lines=[
            {"id": line.id, "item": card(vid=RIGHT, code=REAL[0]).item(), "quantity": copies, "amount": "12.00"}]))
    every_held_printing_exists(app)
    before = money(app)
    [kept] = undo(app)
    assert "was entered since" in kept["reason"] and "undo that first" in kept["reason"]
    [operation] = [o for o in app.operations.list(limit=100) if (o["result"] or {}).get("repair")]
    with pytest.raises(ConflictError, match="was entered since"):  # the same from the list of changes
        app.operations.undo(operation["id"])
    assert set(owned(app)) == {RIGHT} and money(app) == before
    every_held_printing_exists(app)
    app.ledger.undo()
    assert undo(app) == [] and RIGHT not in owned(app)


def _right_there(app):
    app.own(_stack(*REAL, 2, vid=RIGHT, storage_location="Shelf"), _stack(*WRONG, 2, vid=OLD))
    return 4


def _right_in_another_file(app):
    app.own(_stack(*REAL, 2, vid=RIGHT), name="Other.json")
    return _one(app) + 2


def _two_doubles(app):
    app.own(_stack(*REAL, 1, vid=DOUBLE, storage_location="Shelf"), _stack(*REAL, 1, vid="4" * 32, storage_location="Binder"), name="Other.json")
    return _one(app) - 1


def _not_brought_back(app, gone):
    before = money(app)
    with pytest.raises(ConflictError, match="entered or changed after a catalog repair.*Enter it again"):
        app.ledger.undo(gone)
    assert money(app) == before and not booked(app)


@pytest.mark.parametrize("cards", [_one, _joined, _right_there, _right_in_another_file, _two_doubles])
def test_a_purchase_entered_and_removed_after_the_repair_is_entered_again(app, cards):
    copies = cards(app)
    fix(app)
    gone = app.ledger.void(deal(app, quantity=copies, vid=RIGHT, code=REAL[0])).operation_id
    assert undo(app) == []
    _not_brought_back(app, gone)


@pytest.mark.parametrize("change", ["line of a joined printing", "another card before", "more copies"])
def test_a_purchase_whose_cards_were_changed_after_the_repair_is_entered_again(app, change):
    app.no_stack = {"other"}
    _joined(app) if change.startswith("line") else _one(app)
    first = {"line of a joined printing": {"vid": DOUBLE, "code": REAL[0]}, "another card before": {"vid": "other", "code": "GAM-DE051"}}.get(change, {})
    bought = deal(app, quantity=1 if change == "more copies" else 2, **first)
    gone = app.ledger.void(bought).operation_id
    fix(app)
    app.ledger.undo(gone)
    right = {"item": card(vid=RIGHT, code=REAL[0]).item(), "quantity": 2, "amount": "12.00"}
    lines = [{**right, "id": app.ledger.get(bought).lines[0].id}, *([{**right, "amount": "5.00"}] if change.startswith("line") else [])]
    app.ledger.update(bought, TransactionInput(type="buy", date="2026-11-01", lines=lines))
    every_held_printing_exists(app)
    gone = app.ledger.void(bought).operation_id
    assert undo(app) == []
    _not_brought_back(app, gone)


def test_a_purchase_with_a_new_price_only_still_finds_its_name(app):
    _joined(app)
    bought = [deal(app, quantity=2), deal(app, quantity=2, vid=DOUBLE, code=REAL[0])]
    gone = [app.ledger.void(one).operation_id for one in bought]
    fix(app)
    for one in gone:
        app.ledger.undo(one)
    for one in bought:
        [line] = app.ledger.get(one).lines
        app.ledger.update(one, TransactionInput(type="buy", date="2026-11-01", lines=[
            {"id": line.id, "item": line.item, "quantity": 2, "amount": "99.00"}]))
    gone = [app.ledger.void(one).operation_id for one in bought]
    assert undo(app) == []
    for one in gone:
        app.ledger.undo(one)
    every_held_printing_exists(app)
    assert set(booked(app)) == {OLD, DOUBLE} and app.ledger.get(bought[0]).lines[0].amount == 9900


@pytest.mark.parametrize("names", [(OLD, OLD), (OLD, "5" * 32)])
def test_an_old_purchase_of_cards_in_two_collections_finds_its_name(app, names):
    """Each collection is a step of its own in the repair, and the printings may differ there."""
    for vid, file in zip(names, ("Main.json", "Other.json")):
        app.own(_stack(*WRONG, 2, vid=vid), name=file)
    bought = [deal(app, quantity=2, vid=vid) for vid in names]
    gone = [app.ledger.void(one).operation_id for one in bought]
    fix(app)
    for one in gone:
        app.ledger.undo(one)
    gone = [app.ledger.void(one).operation_id for one in bought]
    assert undo(app) == []
    for one in gone:
        app.ledger.undo(one)
    every_held_printing_exists(app)
    assert set(booked(app)) == set(names)


@pytest.mark.parametrize("voided", ["before", "again after"])
def test_purchases_from_before_the_repair_find_their_own_of_joined_printings(app, voided):
    app.own(_stack(*REAL, 2, vid=DOUBLE, storage_location="Binder"), _stack(*REAL, 1, vid=RIGHT, storage_location="Shelf"), _stack(*WRONG, 3, vid=OLD))
    bought = [deal(app, quantity=n, vid=vid, code=code) for n, vid, code in ((2, DOUBLE, REAL[0]), (1, RIGHT, REAL[0]), (3, OLD, WRONG[0]))]
    before = money(app)[2]
    gone = [app.ledger.void(one).operation_id for one in bought]
    fix(app)
    if voided == "again after":
        for one in gone:
            app.ledger.undo(one)
        every_held_printing_exists(app)
        gone = [app.ledger.void(one).operation_id for one in bought]
    assert undo(app) == []
    for one in gone:
        app.ledger.undo(one)
    every_held_printing_exists(app)
    assert set(booked(app)) == {DOUBLE, RIGHT, OLD} and sorted(money(app)[2]) == sorted(before)


def test_a_purchase_of_the_right_printing_from_before_does_not_keep_the_repair(app):
    app.own(_stack(*REAL, 1, vid=RIGHT, storage_location="Shelf"), _stack(*WRONG, 3, vid=OLD))
    bought = deal(app, quantity=1, vid=RIGHT, code=REAL[0])
    fix(app)
    app.ledger.undo(app.ledger.void(bought).operation_id)
    assert undo(app) == [] and set(booked(app)) == {RIGHT} and set(owned(app)) == {RIGHT, OLD}


def test_what_was_corrected_by_hand_since_keeps_the_whole_repair(app):
    app.own(_stack(*WRONG, 2, vid=OLD))
    order = app.orders.create_order(PurchaseOrderInput(order_date="2026-11-01", items=[item()]))
    gone = delete_order_with_cards(app.orders, order.id, remove_cards=False, history=app.prices)
    fix(app)
    app.operations.undo(gone["operation_id"])
    app.orders.update_order(order.id, PurchaseOrderInput(order_date="2026-11-01", items=[item(unit_price=5.0, variant_id=RIGHT, set_code=REAL[0])]))
    [kept] = undo(app)
    assert "undo that first" in kept["reason"]
    every_held_printing_exists(app)


def test_cards_that_stayed_and_cards_that_come_back_get_one_name(app):
    """One copy left with the order, the other was moved by hand before and stayed."""
    app.own(_stack(*WRONG, 2, vid=OLD))
    app.own(_stack(*WRONG, 1, vid=OLD, storage_location="Binder"), name="Other.json")
    order = app.orders.create_order(PurchaseOrderInput(order_date="2026-11-01", items=[item(), item(quantity=1, collection="Other.json")]))
    gone = delete(app, order.id)
    fix(app)
    app.operations.undo(gone["operation_id"])
    fix(app)
    every_held_printing_exists(app)
    assert set(booked(app)) == {RIGHT}
