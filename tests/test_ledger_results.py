"""Profit and loss: a worked example by hand, unknown figures, the opening amount, one item."""

import json
import random
from collections import Counter

import pytest

from src.core.audit import audit
from src.core.models import ApiCard, ApiCardSet, Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.services import results_service as module
from src.services.ledger.model import Valuation
from src.services.ledger.service import ConflictError, TransactionInput
from src.services.purchases_service import PurchaseItem, PurchaseOrderInput, PurchasesService
from src.services.results_service import ResultsService
from src.services.sales import ApplyTo, SaleService
from src.services.scan_into_opening import OpeningScanner, Place
from src.services.sealed.openings import Assignment
from src.services.sealed.products import FixedCard
from src.services.ygo_api import ygo_service
from tests.ledger_helpers import (
    card, check_results, collection_with, line, thing, tx, world,  # noqa: F401
)
from tests.test_ledger_api import api, dump, ok  # noqa: F401
from tests.test_ledger_journal import reseal, write


def buy(world, *rows, date="2026-10-03", **more):  # noqa: F811
    lines = [{"item": item, "quantity": quantity, "amount": amount} for item, quantity, amount in rows]
    return world.ledger.record(TransactionInput(type="buy", date=date, lines=lines, **more)).result["id"]


def sell(world, item, quantity, amount, date="2026-12-02", **more):  # noqa: F811
    return world.ledger.record(TransactionInput(type="sell", date=date, lines=[
        {"item": item, "quantity": quantity, "amount": amount}], **more)).result["id"]


@pytest.fixture
def results(world, monkeypatch):  # noqa: F811
    service = ResultsService(world.ledger, world.store)
    monkeypatch.setattr(module, "results_service", service)
    return service


@pytest.fixture
def example(world, results):  # noqa: F811
    """Four copies of card 1 and one of card 2 for 10.00 plus 1.00 postage; a box for 12.00, two of its three
    packs scanned; two sales; sleeves; three copies of card 7 that nobody recorded buying."""
    world.prices.cents = {"1001": 250, "1003": 300, "1004": 100, "1005": 100, "1006": 100, "1007": 50}
    buy(world, (card(1).item(), 4, "8.00"), (card(2).item(), 1, "2.00"), counterparty="Test Shop",
        extras=[{"kind": "shipping", "amount": "1.00"}])
    box = world.product(cards=2)
    world.prices.cents[box] = 900
    world.stock(box, total="12.00", date="2026-10-05")
    opening = world.start(box, date="2026-11-05")
    world.assign(card(3), card(4), card(5), card(6), opening_id=opening)
    sell(world, card(1).item(), 2, "10.00", extras=[{"kind": "fee", "amount": "1.00"}])
    sell(world, card(3).item(), 1, "5.00")
    world.ledger.record(TransactionInput(type="expense", date="2026-12-03", lines=[{"label": "Sleeves", "amount": "3.50"}]))
    collection_with(world, {card(1): 2, card(2): 1, card(4): 1, card(5): 1, card(6): 1, card(7): 3})
    world.box, world.opening = box, opening
    return world


def figures(line, *names):
    return [line[name] for name in names]


def test_the_worked_example(example, api):  # noqa: F811
    found = ok(api("GET", "/ledger/results", scope="read"))
    total = found["totals"]
    assert figures(total, "money_out", "of_which_shipping_fees", "money_in", "sale_fees", "expenses") == ["26.50", "1.00", "14.00", "1.00", "3.50"]
    assert figures(total, "sold_cost", "realized") == ["8.40", "5.60"]  # 9.00 - 4.40, 5.00 - 4.00
    # Held at cost: 4.40, 2.20 without a price, three pulls 4.00, one closed pack 4.00.
    assert figures(total, "held_cost", "held_cost_unpriced", "held_value", "held_value_unknown_cost") == ["14.60", "2.20", "12.50", "1.50"]
    assert figures(total, "unrealized", "cost", "result") == ["-1.40", "26.50", "0.70"]
    assert figures(total, "copies_held", "packs_left", "copies_sold", "copies_opened") == [9, 1, 3, 1]
    assert (total["unknown"]["copies_held"], total["unknown"]["value_held"], total["provisional"]) == (3, 1, True)
    assert found["timeline"] == [
        {"month": "2026-10", "money_in": "0.00", "money_out": "23.00", "realized": "0.00", "net_so_far": "23.00"},
        {"month": "2026-11", "money_in": "0.00", "money_out": "0.00", "realized": "0.00", "net_so_far": "23.00"},
        {"month": "2026-12", "money_in": "14.00", "money_out": "3.50", "realized": "5.60", "net_so_far": "12.50"}]
    check_results(example, ResultsService(example.ledger, example.store))


def test_the_same_money_by_place_product_opening_and_set(example, api):  # noqa: F811
    def lines(by, **more):
        return {line["key"]: line for line in ok(api("GET", "/ledger/results", group_by=by, **more))["lines"]}

    area = lines("area")
    assert {key: line["cost"] for key, line in area.items()} == {"single": "11.00", "opened": "8.00", "sealed": "4.00", "expense": "3.50"}
    assert area["sealed"]["estimated"] and not area["single"]["provisional"]  # the closed pack counts a third of the box price
    opening = lines("opening")[example.opening]
    assert figures(opening, "cost", "realized", "unrealized", "result", "provisional") == ["12.00", "1.00", "-2.00", "-1.00", True]
    product = lines("product")[f"sealed:{example.box}"]
    assert figures(product, "money_out", "opened_cost", "cost", "copies_opened", "result") == ["12.00", "12.00", "12.00", 1, "-1.00"]
    assert {key: line["cost"] for key, line in lines("set").items()} == {"TDE": "23.00", "expense": "3.50"}
    seven = lines("item", q="card 7")["card:1007/vTDE7C"]
    assert figures(seven, "held_cost", "unrealized", "result", "held_value") == [None, None, None, "1.50"]


def test_a_period_and_the_months(example, api):  # noqa: F811
    december = ok(api("GET", "/ledger/results", group_by="month", **{"from": "2026-12-01", "to": "2026-12-31"}))
    assert [line["key"] for line in december["lines"]] == ["2026-12", "today"]
    month = december["lines"][0]
    assert figures(month, "money_in", "money_out", "realized", "held_value", "result") == ["14.00", "3.50", "5.60", "0.00", None]
    assert december["totals"]["result"] is None and december["totals"]["unrealized"] == "-1.40"
    assert december["timeline"][0]["net_so_far"] == "12.50"
    assert api("GET", "/ledger/results", **{"from": "2026-12-02", "to": "2026-12-01"}).status_code == 422


def test_sorting_puts_unknown_last_and_pages_keep_the_totals(example, api):  # noqa: F811
    for direction in ("asc", "desc"):
        page = ok(api("GET", "/ledger/results", group_by="item", sort="unrealized", direction=direction, limit=100))
        values = [line["unrealized"] for line in page["lines"]]
        known = [float(v) for v in values if v is not None]
        assert None in values and values[len(known):] == [None] * (len(values) - len(known))
        assert known == sorted(known, reverse=direction == "desc")
    part = ok(api("GET", "/ledger/results", group_by="item", limit=1, offset=1))
    assert len(part["lines"]) == 1 and part["total"] == len(values) and part["totals"]["money_out"] == "26.50"


def test_what_you_paid(example, api):  # noqa: F811
    one = ok(api("GET", "/ledger/items/card:1001/vTDE1C", scope="read"))
    [bought], [sold] = one["acquired"], one["left"]
    assert figures(bought, "date", "counterparty", "quantity", "cost", "cost_each", "shipping_fees", "sold", "held") \
        == ["2026-10-03", "Test Shop", 4, "8.80", "2.20", "0.80", 2, 2]
    assert figures(sold, "quantity", "money_in", "fees", "cost", "result", "lot_id") == [2, "9.00", "1.00", "4.40", "4.60", bought["lot_id"]]
    assert one["averages"] == [{"key": "card:1001/vTDE1C", "copies": 4, "copies_unknown": 0, "average_cost": "2.20"}]
    pulled = ok(api("GET", "/ledger/items/card:1004"))["acquired"][0]
    assert figures(pulled, "origin", "opened_product", "pack", "cost", "cost_status") == ["open", "Test Defenders Box", 1, "1.34", "provisional"]
    box = ok(api("GET", f"/ledger/items/sealed:{example.box}"))
    assert box["totals"]["opened_cost"] == "12.00" and box["acquired"][0]["held"] == 0
    # In the collection, but nobody recorded buying it: unknown, not free.
    seven = ok(api("GET", "/ledger/items/card:1007/vTDE7C"))
    assert seven["acquired"] == [] and seven["totals"]["held_cost"] is None and seven["totals"]["copies_held"] == 3
    nothing = ok(api("GET", "/ledger/items/card:999/x"))
    assert nothing["acquired"] == nothing["lines"] == [] and nothing["totals"]["copies_held"] == 0
    assert api("GET", "/ledger/items/deck:1").status_code == 404


def test_unknown_money_is_counted_and_never_zero(world, results):  # noqa: F811
    buy(world, (thing("a"), 2, None))
    buy(world, (thing("b"), 1, "5.00"), currency="USD")
    sell(world, thing("a"), 1, "4.00")
    sell(world, thing("c"), 3, "9.00")  # never bought, as far as anybody knows
    sell(world, thing("b"), 1, "7.00", currency="USD")
    total = results.results().totals
    assert [total.money[n] for n in ("money_out", "sold_cost", "realized", "held_cost", "held_value", "unrealized")] == [None] * 6
    assert (total.money["money_in"], total.result) == (1300, None)
    assert total.unknown == {"money_out": 3, "copies_sold": 5, "money_in": 1, "copies_held": 1, "value_held": 1}
    check_results(world, results)


def test_losses_refunds_and_copies_no_collection_has(world, results):  # noqa: F811
    collection_with(world, {card(1): 1})
    order = buy(world, (card(1).item(), 4, "8.00"))
    world.ledger.record(tx("adjust", {"item": card(1).item(), "quantity": 0, "amount": "0.80", "reason": "refund",
                                      "sources": [{"lot": f"{order}:1", "quantity": 0}]}, date="2026-10-09"))
    world.ledger.record(tx("adjust", {"item": card(1).item(), "quantity": 1, "amount": "1.00", "reason": "lost"}, date="2026-10-10"))
    total = results.results().totals
    # 8.00 - 0.80 = 7.20, 1.80 each. One lost, 1.00 back for it.
    assert [total.money[n] for n in ("cost", "money_in", "lost_cost", "lost_result", "held_cost")] == [720, 180, 180, -80, 540]
    assert (total.copies["copies_held"], total.copies["copies_not_in_collection"]) == (3, 2)
    check_results(world, results)


def test_a_finished_box_shows_what_was_not_recorded(world, results):  # noqa: F811
    world.prices.cents = {str(1000 + n): 200 for n in range(1, 9)}
    opening = world.running_box(total="12.00")  # 3 packs of 4
    world.assign(*[card(n) for n in range(1, 7)], opening_id=opening)
    running = next(l for l in results.results("opening").lines if l.key == opening)
    # Two packs started, two cards of the second and a whole pack are left: 6.00 recorded, 2.00 missing, 4.00 closed.
    assert (running.money["not_recorded_cost"], running.money["held_cost"], running.provisional) == (200, 1000, True)
    world.openings.finish(opening, accept_unrecorded=True)
    done = next(l for l in results.results("opening").lines if l.key == opening)
    assert (done.money["not_recorded_cost"], done.money["held_cost"], done.provisional) == (600, 600, False)
    assert done.result == 1200 - 600 - 600 and done.copies.get("packs_left", 0) == 0
    check_results(world, results)


def test_a_broken_collection_is_named(world, results):  # noqa: F811
    collection_with(world, {card(1): 1})
    with open(f"{world.store.data_dir}/broken.json", "w", encoding="utf-8") as handle:
        handle.write("{")
    found = results.results()
    assert found.totals.copies["copies_held"] == 1 and "broken.json" in found.notes[0]


def test_one_amount_for_everything_without_a_cost(example, api):  # noqa: F811
    buy(example, (card(8).item(), 1, None))
    ask = {"amount": "10.00", "date": "2026-10-01"}
    plan = ok(api("POST", "/ledger/opening-amount", ask))
    assert [(row["quantity"], row["value_each"], row["amount"]) for row in plan["rows"]] == [(3, "0.50", "10.00")]
    assert [(row["quantity"], "purchase" in row["reason"]) for row in plan["left_out"]] == [(1, True)]
    collection_with(example, {card(7): 3, card(9): 1}, name="second.json")  # card 7: three more copies
    changed = {**ask, "preview": False, "token": plan["token"]}
    assert api("POST", "/ledger/opening-amount", changed).status_code == 409
    plan = ok(api("POST", "/ledger/opening-amount", ask))
    # Card 9 has no price and counts like the middle one: seven copies at 0.50 share 10.00.
    assert [(row["quantity"], row["value_each"], row["amount"]) for row in plan["rows"]] == [(6, "0.50", "8.57"), (1, None, "1.43")]
    assert plan["assumed_value"] == "0.50"
    saved = ok(api("POST", "/ledger/opening-amount", {**changed, "token": plan["token"]}, key="once"))
    assert ok(api("POST", "/ledger/opening-amount", {**changed, "token": plan["token"]}, key="once"))["replayed"]
    assert (saved["copies"], saved["copies_left_out"]) == (7, 1)
    line = ok(api("GET", "/ledger/results", group_by="item", q="card 7"))["lines"][0]
    assert figures(line, "money_out", "of_which_opening_amount", "held_cost", "unrealized", "estimated") == ["8.57", "8.57", "8.57", "-5.57", True]
    assert api("POST", "/ledger/opening-amount", {**ask, "preview": False}).status_code == 409  # nothing left without a cost
    ok(api("POST", "/ledger/undo", {"operation_id": saved["operation_id"]}))
    assert ok(api("GET", "/ledger/items/card:1007/vTDE7C"))["totals"]["held_cost"] is None
    check_results(example, ResultsService(example.ledger, example.store))


def test_an_opening_amount_reaches_stock_entered_without_a_price(world, results):  # noqa: F811
    boxes = world.product()
    world.stock(boxes, quantity=3, total=None)
    results.record_opening_amount("10.00", "2026-12-01")
    [lot] = world.ledger.lots()
    assert (lot.cost, lot.estimated) == (1000, True)
    entry = world.ledger.get(lot.transaction_id)
    # The owner finds the receipt: no estimate any more.
    world.ledger.update(entry.id, tx("adjust", {**entry.lines[0].model_dump(include={"id", "item", "quantity", "reason", "link"}), "amount": "9.00"}))
    assert not world.ledger.lots()[0].estimated
    with pytest.raises(ConflictError):
        results.record_opening_amount("1.00", "2026-12-01")


def _held(world, results, *files):  # noqa: F811
    total = results.results(collections=list(files) or None).totals
    return total.copies["copies_held"], total.money["held_value"]


def test_only_the_chosen_collections_count(world, results, api):  # noqa: F811
    world.prices.cents = {"1001": 100, "1002": 10}
    buy(world, (card(1).item(), 1, "0.50"))
    collection_with(world, {card(1): 3}, "main.json")
    collection_with(world, {card(2): 5}, "trade.json")
    assert (_held(world, results), _held(world, results, "main.json"), _held(world, results, "trade.json")) == ((8, 350), (3, 300), (5, 50))
    for service_state in (results.state(), results.state(collections=["trade.json", "main.json"])):
        assert (service_state.collections, service_state.overlaps, service_state.notes) == (["main.json", "trade.json"], [], [])
    found = ok(api("GET", "/ledger/results?collection=trade.json&collection=main.json", scope="read"))
    assert found["collections"] == ["main.json", "trade.json"] and found["totals"]["held_value"] == "3.50"
    one = ok(api("GET", "/ledger/results?collection=trade.json"))
    assert one["totals"]["money_out"] == "0.50" and one["totals"]["copies_not_in_collection"] == 0  # money belongs to no file
    assert api("GET", "/ledger/results?collection=gone.json").status_code == 404
    assert ok(api("GET", "/ledger/items/card:1002?collection=main.json"))["totals"]["copies_held"] == 0
    shared = ok(api("POST", "/ledger/opening-amount", {"amount": "5.00", "date": "2026-10-01", "collections": ["trade.json"]}))
    assert [(row["item"]["key"], row["quantity"]) for row in shared["rows"]] == [(card(2).item().key, 5)]
    everything = {"amount": "5.00", "date": "2026-10-01", "preview": False, "token": shared["token"]}
    assert api("POST", "/ledger/opening-amount", everything).status_code == 409  # not what the preview showed
    assert ok(api("POST", "/ledger/opening-amount", {**everything, "collections": ["trade.json"]}))["copies"] == 5


def test_one_collection_can_be_asked_for_its_cards_alone(world, results, api):  # noqa: F811
    world.prices.cents = {"1001": 100, "1003": 50}
    collection_with(world, {card(1): 1}, "main.json")
    collection_with(world, {card(2): 1}, "trade.json")
    world.stock(world.product(), quantity=3, total=None)
    buy(world, (card(1).item(), 1, None), (card(3).item(), 2, None))

    def held(name, group="item"):
        return ok(api("GET", f"/ledger/results?held_only=true&group_by={group}&collection={name}"))

    found = held("main.json")
    assert [(one["item"]["key"], one["copies_held"], one["held_value"]) for one in found["lines"]] == [(card(1).item().key, 1, "1.00")]
    totals = found["totals"]
    assert (totals["copies_held"], totals["unknown"]["copies_held"], totals["unknown"]["money_out"], totals["copies_bought"]) == (1, 1, 0, 0)
    assert (totals["money_out"], totals["money_in"], totals["cost"], found["timeline"]) == ("0.00", "0.00", "0.00", [])
    assert [one["key"] for one in held("trade.json", "area")["lines"]] == ["single"]  # no sealed product
    ask = {"amount": "9.00", "date": "2026-12-01"}
    whole, part = (ok(api("POST", "/ledger/opening-amount", {**ask, **more})) for more in ({}, {"collections": ["trade.json"]}))
    assert sorted(row["quantity"] for row in whole["rows"]) == [1, 3]
    assert [row["quantity"] for row in part["rows"]] == [1]
    assert sorted((row["quantity"], "belongs to no collection" in row["reason"]) for row in part["left_out"]) == [(1, False), (2, True), (3, True)]


def test_a_copied_collection_is_named(world, results, api):  # noqa: F811
    world.prices.cents = {"1001": 100}
    collection_with(world, {card(1): 3, card(2): 1}, "main.json")
    collection_with(world, {card(1): 2}, "copy.json")
    collection_with(world, {card(3): 9}, "other.json")
    found = ok(api("GET", "/ledger/results"))
    assert found["overlaps"] == [{"collections": ["copy.json", "main.json"], "stacks": 1, "copies": 2, "all_of_one": True}]
    assert found["totals"]["held_value"] == "5.00" and "counted twice" in found["notes"][0]
    assert ok(api("GET", "/ledger/items/card:1001"))["overlaps"] and ok(api("POST", "/ledger/opening-amount", {
        "amount": "5.00", "date": "2026-10-01"}))["overlaps"]
    alone = ok(api("GET", "/ledger/results?collection=main.json&collection=other.json"))
    assert not alone["overlaps"] and not alone["notes"] and alone["totals"]["held_value"] == "3.00"


def test_the_same_card_elsewhere_is_no_copy(world, results):  # noqa: F811
    collection_with(world, {card(1): 1}, "a.json")
    collection_with(world, {card(1): 1}, "b.json")
    world.store.update_collection("b.json", lambda c: setattr(c.cards[0].variants[0].entries[0], "storage_location", "Box") or True)
    assert results.state().overlaps == []


# --------------------------------------------------------------------------- every rule of results.py


def _total(results, by="total"):
    found = results.results(by)
    return found.totals if by == "total" else {line.key: line for line in found.lines}


def test_fees_without_a_rate_are_unknown(world, results, api):  # noqa: F811
    sell(world, card(1).item(), 1, "20.00", currency="USD", extras=[{"kind": "fee", "amount": "2.00"}])
    buy(world, (card(2).item(), 1, "9.00"), currency="USD", extras=[{"kind": "shipping", "amount": "5.00"}, {"kind": "discount", "amount": "1.00"}])
    total = ok(api("GET", "/ledger/results"))["totals"]
    assert figures(total, "money_in", "sale_fees", "sale_discounts") == [None, None, "0.00"]  # there is no discount: that is known
    assert figures(total, "money_out", "of_which_shipping_fees", "purchase_discounts") == [None, None, None]
    [sold] = ok(api("GET", "/ledger/items/card:1001"))["left"]
    [bought] = ok(api("GET", "/ledger/items/card:1002"))["acquired"]
    assert figures(sold, "fees", "discount") == [None, "0.00"] and figures(bought, "shipping_fees", "discount") == [None, None]
    check_results(world, results)


@pytest.mark.parametrize("discount, waiting", [("3.00", 200), ("9.00", 0)])
def test_shipping_and_discount_stay_apart_while_a_price_is_missing(world, results, discount, waiting):  # noqa: F811
    extras = [{"kind": "shipping", "amount": "5.00"}, {"kind": "discount", "amount": discount}]
    order = buy(world, (card(1).item(), 1, "10.00"), (card(2).item(), 1, None), extras=extras)
    cut = int(float(discount) * 100)
    total = _total(results)
    assert (total.money["of_which_shipping_fees"], total.money["purchase_discounts"]) == (500, cut)
    assert (total.money["money_out"], total.money["unassigned_cost"]) == (1000 + waiting, waiting)
    assert _total(results, "area")["order"].money["of_which_shipping_fees"] == 500
    [first] = results.item("card", card(1).item().key).acquired
    assert first.extras == (None, None)  # its share is open while a price is missing
    check_results(world, results)
    lines = [{**row.model_dump(include={"id", "item", "quantity"}), "amount": price}
             for row, price in zip(world.ledger.get(order).lines, ("10.00", "20.00"))]
    world.ledger.update(order, TransactionInput(type="buy", date="2026-10-03", lines=lines, extras=extras))
    total = _total(results)  # with every price known the same two figures
    assert (total.money["of_which_shipping_fees"], total.money["purchase_discounts"], total.money["money_out"]) == (500, cut, 3500 - cut)
    check_results(world, results)


def test_equal_shipping_and_discount_do_not_vanish(world, results):  # noqa: F811
    buy(world, (card(1).item(), 1, None), extras=[{"kind": "shipping", "amount": "5.00"}, {"kind": "discount", "amount": "5.00"}])
    total = _total(results)
    assert (total.money["of_which_shipping_fees"], total.money["purchase_discounts"], total.money["unassigned_cost"]) == (500, 500, 0)


def test_waiting_shipping_without_a_rate_is_unknown(world, results):  # noqa: F811
    buy(world, (card(1).item(), 1, None), currency="USD", extras=[{"kind": "shipping", "amount": "5.00"}])
    line = _total(results, "area")["order"]
    assert [line.money[n] for n in ("money_out", "cost", "unassigned_cost", "of_which_shipping_fees")] == [None] * 4
    assert line.money["purchase_discounts"] == 0 and line.provisional


def test_discounts_are_no_fees_and_fees_reach_every_purchase_of_a_sale(world, results, api):  # noqa: F811
    buy(world, (card(1).item(), 2, "2.00"), date="2026-10-01")
    buy(world, (card(1).item(), 1, "3.00"), date="2026-10-02", extras=[{"kind": "discount", "amount": "0.40"}, {"kind": "fee", "amount": "0.10"}])
    sell(world, card(1).item(), 3, "30.00", extras=[{"kind": "fee", "amount": "1.00"}, {"kind": "discount", "amount": "0.50"}])
    total = _total(results)
    assert [total.money[n] for n in ("money_in", "sale_fees", "sale_discounts", "sold_cost", "realized")] == [2850, 100, 50, 470, 2380]
    assert (total.money["purchase_discounts"], total.money["of_which_shipping_fees"], total.money["money_out"]) == (40, 10, 470)
    left = ok(api("GET", "/ledger/items/card:1001"))["left"]
    assert sorted((one["quantity"], one["fees"], one["discount"]) for one in left) == [(1, "0.33", "0.16"), (2, "0.67", "0.34")]
    check_results(world, results)


def test_unknown_cost_of_lost_and_opened_copies_is_counted(world, results):  # noqa: F811
    buy(world, (card(1).item(), 3, None))
    world.ledger.record(tx("adjust", {"item": card(1).item(), "quantity": 2, "reason": "lost"}, date="2026-10-10"))
    opening = world.running_box(total=None)
    total = _total(results)
    assert total.unknown["copies_gone"] == 2 and total.money["lost_cost"] is None and total.money["lost_result"] is None
    assert (total.unknown["copies_opened"], total.copies["copies_opened"], total.money["opened_cost"]) == (1, 1, None)
    assert _total(results, "opening")[opening].money["not_recorded_cost"] == 0  # no card is missing yet
    world.assign(card(1), opening_id=opening)
    assert _total(results, "opening")[opening].money["not_recorded_cost"] is None  # three are, of unknown cost
    world.openings.finish(opening, accept_unrecorded=True)
    done = _total(results, "opening")[opening]
    assert (done.money["not_recorded_cost"], done.money["cost"], done.result) == (None, None, None)
    check_results(world, results)


def test_a_loss_is_part_of_the_result(world, results):  # noqa: F811
    world.prices.cents = {"1001": 300}
    buy(world, (card(1).item(), 3, "6.00"))
    world.ledger.record(tx("adjust", {"item": card(1).item(), "quantity": 1, "amount": "0.50", "reason": "lost"}, date="2026-10-10"))
    total = _total(results)
    assert (total.money["lost_result"], total.money["unrealized"], total.result) == (-150, 200, 50)
    assert total.result == total.money["money_in"] - total.money["money_out"] + total.money["held_value"]


def test_while_the_cost_of_a_box_cannot_be_shared_what_is_held_is_unknown(world, results):  # noqa: F811
    box = world.product(type="tin", packs=2, cards=None, fixed_cards=[FixedCard(item=card(1).item())])  # cards per pack: unknown
    world.prices.cents = {box: 1000}
    world.stock(box, total="12.00")
    opening = world.start(box, allow_unknown=True)
    line = _total(results, "opening")[opening]
    assert (line.money["held_cost"], line.money["unassigned_cost"], line.money["cost"]) == (None, 1200, 1200)
    assert (line.money["held_value"], line.unknown["copies_held"], line.result) == (1000, 2, None)
    check_results(world, results)


def test_sealed_copies_are_never_missing_in_a_collection(world, results):  # noqa: F811
    world.stock(world.product(), quantity=2)
    buy(world, (card(1).item(), 1, "1.00"))
    collection_with(world, {})
    total = _total(results)
    assert (total.copies["copies_held"], total.copies["copies_not_in_collection"]) == (3, 1)


def test_the_first_and_the_last_day_belong_to_a_period(world, results, api):  # noqa: F811
    for day, price in (("2026-10-01", "1.00"), ("2026-10-02", "2.00"), ("2026-10-03", "4.00"), ("2026-10-04", "8.00")):
        buy(world, (card(1).item(), 1, price), date=day)
    found = ok(api("GET", "/ledger/results", **{"from": "2026-10-02", "to": "2026-10-03"}))
    assert found["totals"]["money_out"] == "6.00"
    assert [(m["money_out"], m["net_so_far"]) for m in found["timeline"]] == [("6.00", "7.00")]


def test_copies_on_the_way(world, results):  # noqa: F811
    world.prices.cents = {"1001": 300}
    order = tx("buy", {"item": card(1).item(), "quantity": 5, "amount": "10.00", "expected": 3}, date="2026-10-01")
    world.ledger.record(order)
    total = _total(results)
    assert (total.copies["copies_on_the_way"], total.copies["copies_held"], total.copies["copies_bought"]) == (3, 2, 5)
    assert [total.money[n] for n in ("on_the_way_cost", "held_cost", "held_value", "money_out")] == [600, 400, 600, 1000]


def test_a_price_missing_in_the_order_makes_the_other_costs_provisional(world, results):  # noqa: F811
    buy(world, (card(1).item(), 1, "10.00"), (card(2).item(), 1, None), extras=[{"kind": "shipping", "amount": "5.00"}])
    buy(world, (card(3).item(), 1, "10.00"))
    lines = _total(results, "item")
    assert lines["card:1001/vTDE1C"].provisional and not lines["card:1003/vTDE3C"].provisional


def test_the_range_of_what_is_held(world, results, monkeypatch):  # noqa: F811
    ranges = {"1001": (500, 400, 700), "1002": (100, None, None)}

    def quote(item, day):
        amount, low, high = ranges.get(item.key.split("/")[0], (None, None, None))
        return Valuation(as_of=day, rule="test-1", amount=amount, low=low, high=high)

    monkeypatch.setattr(world.prices, "quote", quote)
    buy(world, (card(1).item(), 2, "1.00"), (card(2).item(), 1, "1.00"), (card(3).item(), 1, "1.00"))
    total = _total(results)
    assert [total.money[n] for n in ("held_value_low", "held_value", "held_value_high", "held_cost_unpriced")] == [900, 1100, 1500, 100]


def test_the_sum_so_far_is_unknown_only_if_nothing_is_known(world, results, api):  # noqa: F811
    buy(world, (card(1).item(), 1, None), date="2026-10-01")
    buy(world, (card(1).item(), 1, "2.00"), date="2026-11-01")
    assert [m["net_so_far"] for m in ok(api("GET", "/ledger/results"))["timeline"]] == [None, "2.00"]
    assert [m["net_so_far"] for m in ok(api("GET", "/ledger/results", **{"from": "2026-11-01"}))["timeline"]] == ["2.00"]


def test_an_unknown_purchase_before_the_period_leaves_the_sum_so_far_unknown(world, results, api):  # noqa: F811
    world.running_box(total=None)  # bought and opened in December, for an unknown price
    buy(world, (card(1).item(), 1, None), date="2026-10-01")
    assert [m["net_so_far"] for m in ok(api("GET", "/ledger/results", **{"from": "2026-12-05"}))["timeline"]] == [None]


def test_packs_that_were_never_opened_have_an_unknown_cost_too(world, results):  # noqa: F811
    opening = world.running_box(total=None)
    world.assign(*[card(n) for n in range(1, 5)], opening_id=opening)  # one whole pack of three
    assert _total(results, "opening")[opening].money["not_recorded_cost"] == 0
    world.openings.finish(opening, accept_unrecorded=True)
    assert _total(results, "opening")[opening].money["not_recorded_cost"] is None


def test_pulled_cards_without_any_price_have_no_value(world, results, api):  # noqa: F811
    opening = world.running_box()
    assert ok(api("GET", f"/openings/{opening}"))["result"]["pulled_value"] == "0.00"
    world.assign(card(1), opening_id=opening)
    found = ok(api("GET", f"/openings/{opening}"))["result"]
    assert figures(found, "pulled_value", "difference", "to_cover", "uncertain_cards") == [None, None, None, 1]
    world.prices.cents = {"1002": 150}
    world.assign(card(2), opening_id=opening)
    assert figures(ok(api("GET", f"/openings/{opening}"))["result"], "pulled_value", "to_cover") == ["1.50", "10.50"]


# --------------------------------------------------------------------------- the opening amount in every currency


def _copies_without_price(world, number, **money):  # noqa: F811
    return world.ledger.record(tx("adjust", {"item": card(number).item(), "quantity": 1, "reason": "opening_balance"}, date="2026-10-01", **money)).result["id"]


def test_the_opening_amount_is_saved_as_it_was_entered(world, results):  # noqa: F811
    world.prices.cents = {str(1000 + n): 1000 for n in range(1, 8)}
    given = [{"currency": "USD", "fx_rate": "0.5"}, {"currency": "USD"}, {"currency": "JPY", "fx_rate": "0.006"}, {}]
    entries = [_copies_without_price(world, n, **money) for n, money in enumerate(given, 1)]
    collection_with(world, {card(n): 1 for n in range(1, 6)})  # card 5 is in no entry
    done = results.record_opening_amount("100.01", "2026-10-01")
    lots = world.ledger.lots()
    assert sum(lot.cost for lot in lots) == 10001 and all(lot.estimated for lot in lots) and done.result["copies"] == 5
    assert {(world.ledger.get(i).currency, world.ledger.get(i).fx_rate) for i in entries} == {("EUR", None)}
    assert _total(results).money["of_which_opening_amount"] == 10001
    world.ledger.undo(done.operation_id)
    assert [world.ledger.get(i).currency for i in entries] == ["USD", "USD", "JPY", "EUR"]


def test_the_opening_amount_leaves_entries_with_other_foreign_prices_out(world, results):  # noqa: F811
    world.prices.cents = {"1001": 1000, "1002": 1000, "1003": 1000}
    foreign = world.ledger.record(TransactionInput(type="adjust", date="2026-10-01", currency="USD", fx_rate="0.5", lines=[
        {"item": card(1).item(), "quantity": 1, "reason": "opening_balance", "amount": "8.00"},
        {"item": card(2).item(), "quantity": 1, "reason": "opening_balance"}])).result["id"]
    _copies_without_price(world, 3)
    plan = results.opening_amount("30.00", "2026-10-01")
    assert [row.amount for row in plan.rows] == [3000]
    [out] = plan.left_out
    assert out.item.key == card(2).item().key and "USD" in out.reason
    results.record_opening_amount("30.00", "2026-10-01")
    assert (world.ledger.get(foreign).currency, sorted(lot.cost or 0 for lot in world.ledger.lots())) == ("USD", [0, 400, 3000])


# --------------------------------------------------------------------------- items as the agent tool describes them


@pytest.fixture
def catalog(world, monkeypatch):  # noqa: F811
    one = card(1)
    monkeypatch.setitem(ygo_service._cards_cache, "en", [ApiCard(
        id=one.card_id, name=one.name, type="Normal Monster", frameType="normal", desc="", card_sets=[
            ApiCardSet(variant_id=one.variant_id, set_name="Test Defenders", set_code=one.set_code, set_rarity=one.rarity)])])
    return one


def _post(api, type, item, **more):  # noqa: F811
    return api("POST", "/ledger/transactions", {"type": type, "date": "2026-12-01", "lines": [{"item": item, **more}]})


def test_items_as_the_agent_tool_describes_them_match(world, results, api, catalog):  # noqa: F811
    world.prices.cents = {"1001": 300}
    collection_with(world, {card(1): 2})
    item = {"kind": "card", "key": f"{catalog.card_id}/{catalog.variant_id}", "label": "what the agent wrote"}
    bought = ok(_post(api, "buy", item, quantity=2, amount="4.00"), 201)["transaction"]["lines"][0]["item"]
    assert (bought["game"], bought["label"], bought["info"]["set_code"], bought["facets"]) == ("yugioh", card(1).item().label, "TDE-EN001", {})
    total = _total(results)
    assert (total.copies["copies_held"], total.copies.get("copies_not_in_collection", 0), total.money["held_value"]) == (2, 0, 600)
    sold = ok(api("POST", "/ledger/transactions", {"type": "sell", "date": "2026-12-02", "lines": [{"item": item, "quantity": 1, "amount": "5.00"}],
                                                   "apply_to": {"collection": "main.json"}}), 201)
    assert not sold["warnings"] and not sold["transaction"]["lines"][0]["unknown_quantity"]
    total = _total(results)
    assert (total.copies["copies_held"], total.money["sold_cost"], total.money["realized"]) == (1, 200, 300)
    assert world.ledger.book().balance()["difference"] == 0


def test_a_sealed_product_as_the_agent_tool_describes_it(world, results, api):  # noqa: F811
    box = world.product()
    bought = ok(_post(api, "buy", {"kind": "sealed", "key": box, "label": "Box"}, quantity=1, amount="9.00"), 201)["transaction"]["lines"][0]
    assert bought["item"] == dump(world.products.get(box).item(None))
    [row] = world.products.stock(with_prices=False)
    assert (row.sealed, row.known_cost) == (1, 900)
    assert _post(api, "sell", {"kind": "sealed", "key": box, "label": "Box"}, quantity=1, amount="12.00").json()["warnings"] == []
    old = world.ledger.record(tx("buy", line(quantity=1) | {"item": thing("old", kind="sealed")})).result["id"]  # from before this was checked
    again = {"type": "buy", "date": "2026-12-01", "lines": [{"id": "1", "item": {"kind": "sealed", "key": "old"}, "quantity": 2}]}
    assert ok(api("PUT", f"/ledger/transactions/{old}", again))["transaction"]["lines"][0]["quantity"] == 2


@pytest.mark.parametrize("item, says", [
    ({"kind": "sealed", "key": "nope", "label": "Box"}, "no sealed product nope"),
    ({"kind": "card", "key": "1001/other"}, "nobody knows"), ({"kind": "card", "key": "77/v"}, "nobody knows"),
    ({"kind": "card", "key": "1001"}, "<card_id>/<variant_id>"), ({"kind": "card", "key": "x/y"}, "<card_id>/<variant_id>"),
    ({"kind": "card", "key": "1001/vTDE1C", "game": "chess"}, "game"), ({"kind": "deck", "key": "1"}, "card, sealed or accessory"),
    ({"kind": "card", "key": "1001/vTDE1C", "facets": {"condition": "shiny"}}, "condition"),
    ({"kind": "card", "key": "1001/vTDE1C", "facets": {"edition": "2nd"}}, "edition"),
    ({"kind": "card", "key": "1001/vTDE1C", "facets": {"colour": "red"}}, "colour")])
def test_an_item_nobody_knows_is_refused(world, results, api, catalog, item, says):  # noqa: F811
    refused = _post(api, "buy", item, quantity=1, amount="1.00")
    assert refused.status_code == 422 and says.lower() in refused.text.lower() and not world.ledger.list()


def test_a_printing_is_known_from_a_collection_an_entry_or_its_description(world, results, api, catalog):  # noqa: F811
    collection_with(world, {card(2): 1})
    described = {"kind": "card", "key": card(3).item().key, "label": "Test Card 3", "info": {"set_code": "TDE-EN003", "rarity": "Common"}}
    for item, label in (({"kind": "card", "key": card(2).item().key}, "Test Card 2 TDE-EN002"), (described, "Test Card 3 TDE-EN003"),
                        ({"kind": "card", "key": card(3).item().key}, "Test Card 3 TDE-EN003")):  # the last one from the entry before
        entry = ok(_post(api, "buy", item, quantity=1, amount="1.00"), 201)["transaction"]
        assert entry["lines"][0]["item"]["label"] == label
    # The same when an entry is corrected, and in the contents of a product.
    entry["lines"][0]["item"] = {"kind": "card", "key": "1001/vTDE1C"}
    fixed = {"type": "buy", "date": "2026-12-01", "lines": [{"id": "1", "item": {"kind": "card", "key": "1001/vTDE1C"}, "quantity": 1, "amount": "2.00"}]}
    assert ok(api("PUT", f"/ledger/transactions/{entry['id']}", fixed))["transaction"]["lines"][0]["item"]["game"] == "yugioh"
    product = {"name": "Tin", "type": "tin", "fixed_cards": [{"item": {"kind": "card", "key": "1001/vTDE1C"}}]}
    made = ok(api("POST", "/sealed/products", product), 201)["product"]["product"]
    assert made["fixed_cards"][0]["item"] == dump(card(1).item().model_copy(update={"facets": {}}))
    product["fixed_cards"][0]["item"]["key"] = "1/nope"
    assert api("PUT", f"/sealed/products/{made['id']}", product).status_code == 422


def test_a_repeated_entry_is_recognised_although_the_name_changed_since(world, results, api, catalog):  # noqa: F811
    body = {"type": "buy", "date": "2026-12-01", "lines": [{"item": {"kind": "card", "key": "1001/vTDE1C"}, "quantity": 1, "amount": "1.00"}]}
    first = ok(api("POST", "/ledger/transactions", body, key="k"), 201)
    ygo_service._cards_cache["en"][0].name = "New Name"
    again = ok(api("POST", "/ledger/transactions", body, key="k"), 201)
    assert again["replayed"] and again["transaction"] == first["transaction"]


def test_a_wrong_collection_name_is_refused(world, results, api):  # noqa: F811
    sale = {"type": "sell", "date": "2026-12-01", "lines": [{"item": dump(card(1).item()), "quantity": 1}], "apply_to": {"collection": "../main.json"}}
    convert = {"collection": "../main.json", "storage": "Box", "quantity": 1, "product_id": "p"}
    share = {"amount": "1.00", "date": "2026-10-01", "collections": ["../main.json"]}
    for path, body in (("/ledger/transactions", sale), ("/sealed/old-storages/convert", convert), ("/ledger/opening-amount", share)):
        assert api("POST", path, body).status_code == 422, path
    assert api("GET", "/ledger/results?collection=../main.json").status_code == 422


# --------------------------------------------------------------------------- findings of the second review


def test_the_chosen_files_add_up_to_the_whole(world, results, api):  # noqa: F811
    world.prices.cents = {"1001": 100, "1002": 10, "1003": 7}
    buy(world, (card(1).item(), 2, "2.01"))
    buy(world, (card(1).item(), 3, None), (card(2).item(), 1, "0.10"))
    collection_with(world, {card(1): 4}, "a.json")
    collection_with(world, {card(1): 3, card(3): 2}, "b.json")
    world.store.update_collection("b.json", lambda c: [setattr(e, "storage_location", "Box") for x in c.cards for v in x.variants for e in v.entries] or True)
    collection_with(world, {card(2): 1}, "c.json")
    whole = results.results().totals
    parts = [results.results(collections=[name]).totals for name in ("a.json", "b.json", "c.json")]
    for name in ("held_value", "held_cost", "unrealized", "held_value_unknown_cost"):
        assert sum(part.money[name] or 0 for part in parts) == whole.money[name], name
    assert [part.copies["copies_held"] for part in parts] == [4, 5, 1] and whole.copies["copies_held"] == 10


@pytest.mark.parametrize("seed", range(20))
def test_random_files_add_up_to_the_whole(world, results, seed):  # noqa: F811
    """Nothing repeats, some copies are in no file: the parts and those copies are the whole."""
    dice = random.Random(seed)
    world.prices.cents = {str(1000 + n): dice.choice([1, 33, 700]) for n in (1, 2, 3)}
    for _ in range(dice.randrange(1, 6)):
        buy(world, (card(dice.randrange(1, 5)).item(), dice.randrange(1, 5), dice.choice([None, "1.00", "7.77"])))
    names, lying = ["a.json", "b.json", "c.json"], Counter()
    for place in names:
        copies = {card(n): dice.randrange(1, 4) for n in range(1, 5) if dice.random() < 0.6}
        lying.update({one.card_id: n for one, n in copies.items()})
        collection_with(world, copies, place)
        world.store.update_collection(place, lambda c: [setattr(e, "storage_location", place) for x in c.cards for v in x.variants for e in v.entries] or True)
    whole = results.results().totals
    parts = [results.results(collections=[name]).totals for name in names]
    pair = results.results(collections=names[:2]).totals
    gone = whole.copies.get("copies_not_in_collection", 0)
    assert sum(part.copies.get("copies_held", 0) for part in parts) + gone == whole.copies["copies_held"]
    assert sum(lying.values()) == sum(part.copies.get("copies_held", 0) for part in parts)
    for name in ("held_value", "held_cost"):
        assert sum(part.money[name] or 0 for part in parts[:2]) == (pair.money[name] or 0)
        together = sum(part.money[name] or 0 for part in parts)
        assert together <= (whole.money[name] or 0) and (gone or together == (whole.money[name] or 0))


def test_what_lies_only_in_other_files_is_left_out_with_the_reason(world, results, api):  # noqa: F811
    world.prices.cents = {"1001": 100, "1002": 100, "1003": 100}
    buy(world, (card(1).item(), 2, "2.00"), date="2026-10-01")
    for number in (1, 3):  # 3 is in no file at all
        world.ledger.record(tx("adjust", {"item": card(number).item(), "quantity": 1, "reason": "opening_balance"}))
    collection_with(world, {card(1): 3}, "a.json")
    collection_with(world, {card(2): 1}, "b.json")
    chosen = results.results(collections=["b.json"]).totals
    assert (chosen.copies["copies_held"], chosen.money["held_value"], chosen.copies.get("copies_not_in_collection", 0)) == (1, 100, 0)
    assert results.results().totals.copies["copies_not_in_collection"] == 1  # named once, in the whole
    body = {"amount": "10.00", "date": "2026-12-01", "collections": ["b.json"]}
    shared = ok(api("POST", "/ledger/opening-amount", body))
    assert [(row["item"]["key"], row["amount"]) for row in shared["rows"]] == [(card(2).item().key, "10.00")]
    assert [("not in a chosen collection" in row["reason"], "belongs to no collection" in row["reason"]) for row in shared["left_out"]] == [(True, False), (False, True)]


def test_a_repeated_file_does_not_take_the_known_copies(world, results):  # noqa: F811
    world.prices.cents = {"1001": 100}
    buy(world, (card(1).item(), 2, "1.00"))
    for name in ("a-copy.json", "main.json"):
        collection_with(world, {card(1): 2}, name)
    for name in ("a-copy.json", "main.json"):
        assert results.results(collections=[name]).totals.money["held_cost"] == 100


def test_shipping_over_free_lines_is_spread_by_quantity(world, results):  # noqa: F811
    buy(world, (card(1).item(), 1, "0"), (card(2).item(), 3, "0"), extras=[{"kind": "shipping", "amount": "4.00"}])
    found = {line.item.key: (line.money["of_which_shipping_fees"], line.money["cost"]) for line in results.results("item").lines}
    assert found == {card(1).item().key: (100, 100), card(2).item().key: (300, 300)}


def test_a_month_has_no_result_of_its_own(example, results):  # noqa: F811
    assert all(line.result is None for line in results.results("month").lines)
    assert all(line.result is not None for line in results.results("area").lines) and results.results("month").totals.result is not None


def test_packs_taken_out_are_not_listed_under_the_opening(world, results):  # noqa: F811
    world.product(name="Test Defenders Pack", type="booster_pack", packs=1)
    opening = world.running_box(total="12.00")
    before = next(line for line in results.results("opening").lines if line.key == opening)
    world.openings.take_packs(opening, 1)
    lines = {line.key: line for line in results.results("opening").lines}
    assert before.money["held_cost"] == 1200 and lines[opening].money["held_cost"] == 800
    assert lines["sealed"].copies["copies_held"] == 1 and lines["sealed"].money["held_cost"] == 400


def test_entries_without_a_game_can_be_corrected(world, results, api, catalog):  # noqa: F811
    collection_with(world, {card(1): 2})
    bought = buy(world, (card(1).item(), 2, "4.00"))
    sold = sell(world, card(1).item(), 1, "5.00")
    lines = [json.loads(line) for line in open(world.path, encoding="utf-8")]
    old = [json.dumps(line).replace('"game": "yugioh"', '"game": ""').encode() for line in lines]
    assert sum(b'"game": ""' in line for line in old) == 2
    write(world.path, reseal(old))
    world.ledger.__init__(world.path)
    assert _total(results).copies.get("copies_not_in_collection", 0) == 0
    for name, amount in ((bought, "6.00"), (sold, "7.00")):  # in this order, each as it was read
        entry = ok(api("GET", f"/ledger/transactions/{name}"))
        entry = entry.get("transaction", entry)
        [row] = entry["lines"]
        lines = [{"id": row["id"], "item": {"kind": "card", "key": row["item"]["key"]}, "quantity": row["quantity"], "amount": amount}]
        ok(api("PUT", f"/ledger/transactions/{name}", {"type": entry["type"], "date": entry["date"], "lines": lines}))
    total = _total(results)
    assert (total.money["sold_cost"], total.money["realized"]) == (300, 400)


def test_an_invented_id_with_the_description_of_a_known_printing(world, results, api, catalog):  # noqa: F811
    collection_with(world, {card(3): 2})
    item = {"kind": "card", "key": "1003/bogus", "label": "Test Card 3", "info": {"set_code": "TDE-EN003", "rarity": "common"}}
    bought = ok(_post(api, "buy", item, quantity=2, amount="1.00"), 201)["transaction"]["lines"][0]["item"]
    assert bought["key"] == card(3).item().key and _total(results).copies["copies_held"] == 2
    collection_with(world, {card(3): 2, card(3, rarity="Rare"): 1})
    refused = _post(api, "buy", {**item, "info": {"set_code": "TDE-EN003"}}, quantity=1, amount="1.00")
    assert refused.status_code == 422 and all(card(3, rarity=one).item().key in refused.text for one in ("Common", "Rare"))
    new = ok(_post(api, "buy", {**item, "info": {"set_code": "TDE-EN003", "rarity": "Ultra Rare"}}, quantity=1, amount="1.00"), 201)
    assert new["transaction"]["lines"][0]["item"]["key"] == "1003/bogus"  # nobody has this one yet


# --------------------------------------------------------------------------- which file holds which cost


def _split(results, *names):
    return [(t.money["held_cost"], t.money["unrealized"]) for t in (results.results(collections=[name]).totals for name in names)]


def _notes(results, name):
    return [note for note in results.results(collections=[name]).notes if "assumption" in note]


def test_the_cost_follows_the_file_an_order_names(world, results):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    service = PurchasesService(str(world.path) + "-purchases", world.ledger)
    for file, price in (("b.json", 90.0), ("a.json", 1.0)):
        collection_with(world, {card(1): 1}, file)
        service.create_order(PurchaseOrderInput(order_date="2026-10-03", items=[PurchaseItem(
            card_id=1001, variant_id=card(1).variant_id, card_name="Test Card 1", set_code="TDE-EN001", rarity="Common", unit_price=price, collection=file)]))
    _apart(world)
    assert _split(results, "a.json", "b.json") == [(100, 4900), (9000, -4000)] and not _notes(results, "a.json")


def test_the_cost_follows_the_file_of_a_scan(world, results):  # noqa: F811
    """The scan went into a.json; the older purchase of the same card can only lie in b.json."""
    world.prices.cents = {"1001": 5000}
    for file in ("b.json", "a.json"):
        collection_with(world, {card(1): 1} if file == "b.json" else {}, file)
    _apart(world)
    opening = world.running_box(total="12.00")
    scanner = OpeningScanner(world.operations, world.openings)
    assert scanner.record(Assignment(card=card(1, first_edition=False, condition="Near Mint"), source_ref="s", opening_id=opening), Place("a.json")).operation_id
    buy(world, (card(1).item(), 1, "90.00"), date="2026-12-10")
    costs = [cost for cost, _ in _split(results, "b.json", "a.json")]
    [scanned] = [lot for lot in world.ledger.book().lots.values() if lot.origin == "open"]
    # The closed packs belong to no file and are in both figures.
    rest = results.results().totals.money["held_cost"] - 9000 - scanned.cost
    assert [cost - rest for cost in costs] == [9000, scanned.cost] and not _notes(results, "b.json")


def test_what_is_not_recorded_is_named_as_an_assumption(world, results, api):  # noqa: F811
    world.prices.cents = {"1001": 5000, "1002": 10}
    buy(world, (card(1).item(), 1, "90.00"), (card(2).item(), 2, "0.20"))
    buy(world, (card(1).item(), 1, "1.00"))
    for file in ("a.json", "b.json"):
        collection_with(world, {card(1): 1, card(2): 1}, file)
    _apart(world)
    assert "For 1 card it is not recorded" in _notes(results, "a.json")[0]  # card 2 costs the same in both files
    assert not [n for n in results.results().notes if "assumption" in n]
    assert "assumption" in " ".join(ok(api("GET", "/ledger/items/card:1001?collection=a.json"))["notes"])
    assert "assumption" not in " ".join(ok(api("GET", "/ledger/items/card:1002?collection=a.json"))["notes"])
    # One purchase for two copies in two files: one of them has no known cost, and nobody knows which.
    collection_with(world, {card(3): 1}, "a.json")
    collection_with(world, {card(3): 1}, "b.json")
    _apart(world)
    buy(world, (card(3).item(), 1, "90.00"))
    assert "For 1 card" in _notes(results, "b.json")[0]


def _apart(world):  # noqa: F811
    """Each file has storages of its own, so that no stack is there twice."""
    for name in world.store.list_collections():
        world.store.update_collection(name, lambda c, name=name: [setattr(e, "storage_location", name) for x in c.cards for v in x.variants for e in v.entries] or True)


def test_the_picture_decides_between_printings_that_look_the_same_in_print(world, results, api, catalog):  # noqa: F811
    first, second = (card(3).model_copy(update={"variant_id": f"alt{n}", "image_id": n}) for n in (7, 8))
    for one in (first, second):
        world.store.save_collection(Collection(name=one.variant_id, cards=[CollectionCard(card_id=one.card_id, name=one.name, variants=[CollectionVariant(
            variant_id=one.variant_id, set_code=one.set_code, rarity=one.rarity, image_id=one.image_id, entries=[CollectionEntry(quantity=1)])])]), f"{one.variant_id}.json")
    item = {"kind": "card", "key": "1003/bogus", "label": "Test Card 3", "info": {"set_code": "TDE-EN003", "rarity": "Common"}}
    assert _post(api, "buy", item, quantity=1, amount="1.00").status_code == 422
    item["info"]["image_id"] = 8
    assert ok(_post(api, "buy", item, quantity=1, amount="1.00"), 201)["transaction"]["lines"][0]["item"]["key"] == "1003/alt8"


# --------------------------------------------------------------------------- copies that moved since


def _orders(world, *orders):  # noqa: F811
    """One order per (file, copies, price), each linked to the collection file it went into; the files have a storage each."""
    service = PurchasesService(str(world.path) + "-purchases", world.ledger)
    service.products = world.products
    copies = {}
    for file, quantity, _ in orders:
        copies[file] = copies.get(file, 0) + quantity
    for file, quantity in copies.items():
        collection_with(world, {card(1): quantity}, file)
    _apart(world)
    for file, quantity, price in orders:
        service.create_order(PurchaseOrderInput(order_date="2026-10-03", items=[PurchaseItem(
            card_id=1001, variant_id=card(1).variant_id, card_name="Test Card 1", set_code="TDE-EN001", rarity="Common", quantity=quantity,
            unit_price=price, collection=file, added_to_collection=True)]))


def _hand_over(world, source, target, copies=1):  # noqa: F811
    """By hand: fewer here, more there."""
    for file, step in ((source, -copies), (target, copies)):
        def change(collection, file=file, step=step):
            entry = collection.cards[0].variants[0].entries[0]
            entry.quantity += step
            return True
        world.store.update_collection(file, change)


def test_a_copy_that_was_moved_to_another_file_makes_the_costs_an_assumption(world, results):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    _orders(world, ("a.json", 2, 90.0), ("b.json", 2, 1.0))
    assert _split(results, "a.json", "b.json") == [(18000, -8000), (200, 9800)] and not _notes(results, "a.json")
    _hand_over(world, "a.json", "b.json")
    _hand_over(world, "b.json", "a.json")
    for file in ("a.json", "b.json"):
        assert "For 2 cards it is not recorded" in _notes(results, file)[0]
    assert sum(cost for cost, _ in _split(results, "a.json", "b.json")) == 18200, "the files still add up"


def test_what_the_app_did_itself_and_a_new_file_name_keep_the_costs_exact(world, results):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    _orders(world, ("a.json", 2, 90.0), ("b.json", 2, 1.0))
    SaleService(world.operations).record(TransactionInput(type="sell", date="2026-10-05", lines=[{"item": card(1).item(), "quantity": 1, "amount": "50.00"}]),
                                         ApplyTo(collection="b.json"))
    world.store.update_collection("a.json", lambda c: setattr(c.cards[0].variants[0].entries[0], "storage_location", "elsewhere") or True)
    before = _split(results, "a.json", "b.json")
    assert not _notes(results, "a.json") and not _notes(results, "b.json")
    world.store.rename_collection("a.json", "z.json")
    assert _split(results, "z.json", "b.json") == before and not _notes(results, "z.json")
    _hand_over(world, "z.json", "b.json")  # the sale took the older copy at 90.00; the two of the other order were put into b.json
    assert [cost for cost, _ in _split(results, "z.json", "b.json")] == [9000, 200] and not _notes(results, "b.json")
    _hand_over(world, "b.json", "z.json")  # now nobody can tell any more
    assert _notes(results, "z.json") and _notes(results, "b.json")


def test_the_history_is_read_on_and_not_from_the_start(world, results, monkeypatch):  # noqa: F811
    _orders(world, ("a.json", 2, 90.0), ("b.json", 2, 1.0))
    results.results(collections=["a.json"])
    read, iterate = [], audit.iter_entries
    monkeypatch.setattr(audit, "iter_entries", lambda *a: (read.append(1) or one for one in iterate(*a)))
    results.results(collections=["a.json"])
    assert len(read) == 1, "only the newest entry, which is known"
    _hand_over(world, "a.json", "b.json")
    _hand_over(world, "b.json", "a.json")
    assert _notes(results, "a.json") and len(read) < 10
    audit.set_directory(audit.directory + "-other")  # another history, for example after a restore
    assert not _notes(results, "a.json")


def test_more_known_purchases_than_copies_is_an_assumption_too(world, results):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    for price in ("90.00", "1.00"):
        buy(world, (card(1).item(), 1, price))
    collection_with(world, {card(1): 1}, "a.json")
    collection_with(world, {card(2): 1}, "b.json")
    assert "For 1 card it is not recorded" in _notes(results, "a.json")[0]


def test_an_undone_scan_names_no_file_any_more(world, results):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    for file in ("a.json", "b.json"):
        collection_with(world, {card(1): 1}, file)
    _apart(world)
    opening, one = world.running_box(total="12.00"), card(1, first_edition=False, condition="Near Mint")
    saved = OpeningScanner(world.operations, world.openings).record(Assignment(card=one, source_ref="s", opening_id=opening), Place("b.json"))
    world.operations.undo(saved.operation_id)
    world.openings.assign([Assignment(card=one, source_ref="s", opening_id=opening)])  # now without a collection
    assert "For 1 card it is not recorded" in _notes(results, "b.json")[0]


def test_a_recorded_copy_belongs_to_its_file_also_if_another_has_the_same_stack(world, results):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    _orders(world, ("b.json", 1, 90.0))
    collection_with(world, {card(1): 1}, "a.json")
    for file in ("a.json", "b.json"):
        world.store.update_collection(file, lambda c: setattr(c.cards[0].variants[0].entries[0], "storage_location", "Box") or True)
    assert _split(results, "b.json")[0][0] == 9000 and not _notes(results, "b.json")
    [alone] = results.results(collections=["a.json"]).totals.money["held_cost"],
    assert not alone and not _notes(results, "a.json"), "the copy in a.json has no known purchase"


def test_many_copies_of_a_collection_give_a_few_notes_not_one_for_every_pair(world, results):  # noqa: F811
    for number in range(5):
        collection_with(world, {card(1): 2 if number < 2 else 1}, f"{number}.json")
    state = results.state()
    assert len(state.overlaps) == 10  # whoever asks for all of them still gets all
    assert len(state.notes) == 4
    assert state.notes[0].startswith("0.json and 1.json have 1 of the same stacks (2 copies).")  # the most copies first
    assert state.notes[-1] == "7 more pairs of collections have some of the same stacks too."
