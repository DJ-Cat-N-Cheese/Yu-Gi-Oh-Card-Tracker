"""Partial non-delivery. Every amount here is fictional, costs are in cents."""

from types import SimpleNamespace

import pytest

from src.services.ledger.book import build_book
from src.services.ledger.money import split
from src.services.ledger.service import LedgerService
from src.services.money_entries import MoneyEntries
from tests.ledger_helpers import card, line, thing, tx, world  # noqa: F401


def buy(ledger, *, quantity=3, amount="3.00", postage="0.05", **options):
    return ledger.record(tx("buy", line(quantity=quantity, amount=amount, **options),
                            extras=[{"kind": "shipping", "amount": postage}])).result["id"]


def missing(ledger, amount, count=1, reason="missing"):
    return ledger.record(tx("adjust", line(quantity=count, amount=amount, reason=reason)))


def credit(ledger, order, amount, scope):
    return ledger.record(tx("adjust", line(quantity=0, amount=amount, reason="refund",
                                          link={"refund_order": order, "refund_scope": scope},
                                          sources=[{"lot": f"{order}:1", "quantity": 0}])))


def estimate(ledger, without=None):
    money = MoneyEntries(SimpleNamespace(ledger=ledger))
    return money.sale_options(thing(), quantity=1, amount="4", costs=None, currency="EUR", fx_rate=None,
                              date="2026-12-01", without=without).choices[0]


@pytest.mark.parametrize("scope, expected", [("line", (93, 92, 90)), ("order", (88, 87, 100))])
@pytest.mark.parametrize("first", [True, False])
def test_sold_held_and_missing(world, scope, expected, first):
    ledger = world.ledger
    order = buy(ledger)
    sale = ledger.record(tx("sell", line(amount="4"))).result["id"]
    if first:
        credit(ledger, order, "0.30", scope)
    missing(ledger, "0.80")
    if not first:
        credit(ledger, order, "0.30", scope)
    sold, held, gone = expected
    for current in (ledger, LedgerService(world.path)):
        book = current.book()
        [lot] = book.lots.values()
        a, b = book.movements
        assert (a.cost, lot.remaining_cost, b.cost) == expected
        assert (a.result, b.result) == (400 - sold, 80 - gone)
        assert estimate(current, sale).cost == sold
        assert estimate(current).cost == held
        assert book.balance()["difference"] == 0


@pytest.mark.parametrize("back, expected", [("2", 5), ("2.05", 0)])
def test_all_missing(world, back, expected):
    ledger = world.ledger
    buy(ledger, quantity=2, amount="2")
    missing(ledger, back, count=2)
    assert ledger.book().movements[0].result == -expected
    assert ledger.book().balance()["difference"] == 0


@pytest.mark.parametrize("reason", ["missing", "cancelled", "not_sent"])
def test_missing_takes_the_last_copies_and_expected_comes_before_them(world, reason):
    ledger = world.ledger
    buy(ledger, amount="3.01", expected=3)
    missing(ledger, "0.90", reason=reason)
    missing(ledger, "1")
    [lot] = ledger.book().lots.values()
    assert lot.expected_cost == lot.remaining_cost == 106
    assert [move.result for move in ledger.book().movements] == [-10, 0]
    assert ledger.book().balance()["difference"] == 0


def test_shipping_recovered_by_the_last_copy_only(world):
    buy(world.ledger)
    missing(world.ledger, "1.05")
    book = world.ledger.book()
    assert book.movements[0].cost == 105
    assert book.balance()["acquired"] == 305


def test_preview_correcting_the_earlier_sale_uses_its_own_cent(world):
    ledger = world.ledger
    buy(ledger)
    first, second = [ledger.record(tx("sell", line(amount="4"))).result["id"] for _ in range(2)]
    missing(ledger, "1")
    assert [estimate(ledger, sale).cost for sale in (first, second)] == [103, 102]


def test_an_opened_copy_passes_on_postage_to_its_pull_once(world):
    product = world.product(packs=1, cards=1)
    ledger = world.ledger
    order = world.stock(product, quantity=2, total="2")
    item = ledger.get(order).lines[0].item
    ledger.update(order, tx("buy", {"id": "1", "item": item, "quantity": 2, "amount": "2"},
                            extras=[{"kind": "shipping", "amount": "0.05"}]))
    opening = world.start(product)
    world.assign(card(1))
    world.openings.finish(opening)
    ledger.record(tx("adjust", {"item": item, "quantity": 1, "amount": "1", "reason": "missing"}))
    for book in (ledger.book(), LedgerService(world.path).book()):
        assert book.openings[opening].cost == 105
        [pull] = [lot for lot in book.lots.values() if lot.origin == "open"]
        assert pull.remaining_cost == 105
        assert book.balance()["difference"] == 0


def test_unmarked_credits_keep_the_entire_earlier_allocation(world):
    ledger = world.ledger
    order = ledger.record(tx("buy", line("a", 2, "6.40"), line("b", 2, "2.10"),
                             extras=[{"kind": "shipping", "amount": "1.25"}])).result["id"]
    sale = ledger.record(tx("sell", line(amount="4"))).result["id"]
    lost = ledger.record(tx("adjust", line("b", 2, "2.10", reason="not_sent"))).result["id"]
    back = credit(ledger, order, "1", "order").result["id"]
    records = {key: ledger.get(key).model_copy(deep=True) for key in (order, sale, lost, back)}
    # Older releases recorded these as two plain refund lines, even for an order-wide credit.
    a = records[back].lines[0]
    a.link, a.amount = {}, 75
    b = a.model_copy(deep=True)
    b.id, b.item, b.amount, b.sources[0].lot = "2", thing("b"), 25, f"{order}:2"
    records[back].lines.append(b)
    book = build_book(records, {})
    assert [lot.cost for lot in book.lots.values()] == [659, 216]
    assert [m.result for m in book.movements] == [70, -6]
    assert order in book.unchanged and book.balance()["difference"] == 0


def test_new_credit_keeps_its_scope_through_correction_undo_and_replay(world):
    ledger = world.ledger
    order = buy(ledger)
    missing(ledger, "1")
    credit_id = credit(ledger, order, "0.30", "order").result["id"]
    one = line(quantity=0, amount="0.35", reason="refund", id="1", sources=[{"lot": f"{order}:1", "quantity": 0}])
    edited = ledger.update(credit_id, tx("adjust", one), request_id="correct-credit")
    assert ledger.update(credit_id, tx("adjust", one), request_id="correct-credit").replayed
    assert LedgerService(world.path).book().balance()["in_stock"] == 170
    assert ledger.get(credit_id).lines[0].link == {"refund_order": order, "refund_scope": "order"}
    ledger.undo(edited.operation_id)
    assert LedgerService(world.path).book().balance()["in_stock"] == 175


def test_a_million_free_copies_do_not_need_a_million_rows(world):
    ledger = world.ledger
    buy(ledger, quantity=1_000_000, amount="0")
    missing(ledger, "0", count=999_998)
    [lot] = ledger.book().lots.values()
    assert lot.remaining_cost == 5 and len(lot.copies) == 3
    assert ledger.book().movements[0].cost == 0


def test_absent_prices_and_all_received_cases_stay_as_before(world):
    ledger = world.ledger
    order = ledger.record(tx("buy", line("a", 1, "0.01"), line("b", 2, "0.02"),
                             extras=[{"kind": "shipping", "amount": "0.01"}])).result["id"]
    missing_id = missing(ledger, "0.01").operation_id
    ledger.undo(missing_id)
    a, b = [lot for lot in ledger.book().lots.values() if lot.transaction_id == order]
    assert [a.cost, b.cost_of(0, 1), b.cost_of(1, 2)] == [1, 2, 1]
    unknown = ledger.record(tx("buy", line("c"), line("d", 1, "1"),
                               extras=[{"kind": "shipping", "amount": "0.10"}])).result["id"]
    ledger.record(tx("adjust", line("c", reason="cancelled")))
    assert ledger.book().lots[f"{unknown}:1"].cost is None
    assert ledger.book().not_spread[unknown] == 10


def test_postage_in_another_currency_keeps_the_rounded_transaction_total(world):
    ledger = world.ledger
    ledger.record(tx("buy", line("a", 3, "3.01"), currency="USD", fx_rate="0.90",
                     extras=[{"kind": "shipping", "amount": "0.05"}, {"kind": "discount", "amount": "0.01"}]))
    missing(ledger, "0.90")
    book = ledger.book()
    assert book.balance()["acquired"] == 275 and book.balance()["difference"] == 0
    assert book.movements[0].cost == 90


def test_correcting_a_named_credit_to_another_order_updates_its_source(world):
    ledger = world.ledger
    a, b = buy(ledger), buy(ledger)
    refund = credit(ledger, a, "0.30", "line").result["id"]
    ledger.record(tx("adjust", line(amount="0.80", reason="missing", sources=[{"lot": f"{b}:1", "quantity": 1}])))
    correction = tx("adjust", line(id="1", quantity=0, amount="0.30", reason="refund",
                                   sources=[{"lot": f"{b}:1", "quantity": 0}]))
    ledger.update(refund, correction)
    assert ledger.get(refund).lines[0].link["refund_order"] == b
    assert ledger.book().lots[f"{b}:1"].remaining_cost == 185
    shared = credit(ledger, a, "0.30", "order").result["id"]
    with pytest.raises(ValueError, match="another order"):
        ledger.update(shared, correction)
    assert ledger.get(shared).lines[0].link["refund_order"] == a


@pytest.mark.parametrize("weights", [[0, 0, 0], [1, 1, 1], [1, 0, 3], [2, 4, 8]])
def test_grouped_division_keeps_the_same_cents_as_individual_copies(weights):
    for amount in range(-50, 51):
        expanded = split(amount, [weights[0]] * 3 + [weights[1]] * 5 + [weights[2]])
        assert split(amount, weights, counts=[3, 5, 1]) == [sum(expanded[:3]), sum(expanded[3:8]), expanded[-1]]


def test_no_credit_can_create_a_negative_basis(world):
    ledger = world.ledger
    order = buy(ledger)
    missing(ledger, "0")
    for scope in ("line", "order"):
        with pytest.raises(ValueError, match="higher than"):
            credit(ledger, order, "3.06", scope)
        assert ledger.book().balance()["refunded"] == 0


def test_a_multi_copy_report_reclaims_postage_once_and_later_sales_take_retained_units(world):
    ledger = world.ledger
    buy(ledger, quantity=4, amount="4.01")
    missing(ledger, "2.03", count=2)
    assert estimate(ledger).cost == 102
    ledger.record(tx("sell", line(amount="4")))
    gone, sold = ledger.book().movements
    assert (gone.cost, sold.cost, ledger.book().balance()["in_stock"]) == (203, 102, 101)
    assert ledger.book().balance()["difference"] == 0
