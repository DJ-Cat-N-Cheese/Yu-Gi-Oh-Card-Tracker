"""Ledger: exact cents, hand-calculated costs, corrections, undo, a damaged file."""

import json
import random
from collections import Counter

import pytest

from src.core.audit import audit
from src.services.ledger.book import LedgerError
from src.services.ledger.journal import JournalError
from src.services.ledger.model import Transaction
from src.services.ledger.money import MoneyError, convert, format_amount, parse_amount, parse_rate, portion, split
from src.services.ledger.service import ConflictError, LedgerService, NotFoundError, TransactionInput
from src.services.sealed.openings import FinishOpening, IncompleteOpening, OpeningChange
from tests.ledger_helpers import card, line, thing, tx, world  # noqa: F401

# ------------------------------------------------------------------------------ money


def test_amounts_are_exact_or_refused():
    assert parse_amount("12.34") == 1234 and parse_amount(0.1) == 10 and parse_amount(19.99) == 1999
    assert parse_amount("500", "JPY") == 500 and format_amount(500, "JPY") == "500"
    assert format_amount(-5) == "-0.05" and format_amount(None) is None
    assert parse_amount("1000") == parse_amount("1000.0") == parse_amount(1000) == 100000 and parse_amount("7.00", "JPY") == 7
    for bad in ("0.005", "abc", "nan", "-1", True, "", ".5", "5.", "+5", "1_000", "1e3", "1e200000", 1e30, "9" * 13,
                "\u0661", "\uff11\uff12", "\ud800", "1" + "0" * 100000):
        with pytest.raises(MoneyError):
            parse_amount(bad)
    for unclear in ("1.000", "12.340", "0.005"):
        with pytest.raises(MoneyError, match="two ways"):
            parse_amount(unclear)
    for foreign in ("1,50", "1.234,50", "1,234.50", "1 000"):
        with pytest.raises(MoneyError, match="after a dot"):
            parse_amount(foreign)
    assert parse_rate("0.9123") == "0.9123" and parse_rate(1.1) == "1.1"
    for bad in ("0", "-1", "1e5", True, "1e999999999", "0." + "1" * 50):
        with pytest.raises(MoneyError):
            parse_rate(bad)


def test_split_follows_the_stated_rounding_rule():
    assert split(100, [1, 1, 1]) == [34, 33, 33]  # equal remainders: earlier part first
    assert split(100, [1, 2]) == [33, 67]  # 33.33 / 66.67: the larger remainder gets the cent
    assert split(5, [0, 0]) == [3, 2]  # no weights: equal parts
    assert split(-100, [1, 1, 1]) == [-34, -33, -33]
    assert [portion(100, 3, i, i + 1) for i in range(3)] == [34, 33, 33]
    assert convert(1000, "USD", "0.9265") == 927 and convert(1000, "USD", None) is None
    assert convert(500, "JPY", "0.0061") == 305


def test_split_always_adds_up():
    rng = random.Random(7)
    for _ in range(3000):
        weights = [rng.choice([0, 1, rng.randrange(10 ** 6)]) for _ in range(rng.randrange(1, 12))]
        total = rng.randrange(-10 ** 7, 10 ** 7)
        parts = split(total, weights)
        assert sum(parts) == total
        if sum(weights):
            assert all(abs(p - total * w / sum(weights)) < 1.001 for p, w in zip(parts, weights))
        count = rng.randrange(1, 9)
        cuts = sorted([0, count, *(rng.randrange(count + 1) for _ in range(3))])
        assert sum(portion(total, count, a, b) for a, b in zip(cuts, cuts[1:])) == total


# ------------------------------------------------------------------------------ purchases and sales


def test_shipping_is_spread_by_value_and_sales_take_the_oldest_copies(world):
    # Order: 2 x a for 10.00, 1 x b for 5.00, shipping 1.50. a carries 1.00, b 0.50.
    order = world.ledger.record(tx("buy", line("a", 2, "10.00"), line("b", 1, "5.00"),
                                   extras=[{"kind": "shipping", "amount": "1.50"}])).result["id"]
    world.ledger.record(tx("buy", line("a", 1, "8.00"), date="2026-12-10"))
    book = world.ledger.book()
    assert book.lots[f"{order}:1"].cost == 1100 and book.lots[f"{order}:2"].cost == 550

    # Sell all three a for 30.00, 3.00 fees: 27.00 net, cost 11.00 + 8.00, profit 8.00.
    world.ledger.record(tx("sell", line("a", 3, "30.00"), date="2026-12-20", extras=[{"kind": "fee", "amount": 3}]))
    moves = world.ledger.book().movements
    assert [(m.quantity, m.proceeds, m.cost) for m in moves] == [(2, 1800, 1100), (1, 900, 800)]
    assert sum(m.result for m in moves) == 800
    assert world.ledger.book().balance() == {
        "acquired": 2450, "not_spread": 0, "refunded": 0, "in_stock": 550, "on_the_way": 0, "sold": 1900, "lost": 0, "unopened_packs": 0,
        "unrecorded_cards": 0, "not_shared": 0, "difference": 0, "discounts_waiting": 0}


def test_a_sale_can_name_another_purchase(world):
    first = world.ledger.record(tx("buy", line("a", 1, "1.00"))).result["id"]
    second = world.ledger.record(tx("buy", line("a", 1, "9.00"), date="2026-12-02")).result["id"]
    sale = world.ledger.record(tx("sell", line("a", 1, "10.00"), date="2026-12-03")).result["id"]
    assert world.ledger.get(sale).lines[0].sources[0].lot == f"{first}:1"
    world.ledger.update(sale, tx("sell", line("a", 1, "10.00", id="1", sources=[{"lot": f"{second}:1", "quantity": 1}]),
                                 date="2026-12-03"))
    assert world.ledger.book().movements[0].cost == 900
    # A later correction of something else keeps the chosen purchase.
    world.ledger.update(sale, tx("sell", line("a", 1, "11.00", id="1"), date="2026-12-03"))
    assert world.ledger.book().movements[0].cost == 900


def test_unknown_cost_is_never_free(world):
    result = world.ledger.record(tx("sell", line("old", 2, "7.00")))
    assert "cost is unknown" in result.warnings[0]
    [move] = world.ledger.book().movements
    assert (move.lot, move.cost, move.proceeds, move.result) == (None, None, 700, None)


def test_extras_wait_until_every_line_has_a_price(world):
    # 2.00 and an unknown price, 1.00 shipping, 5.00 discount: nothing can be spread, nothing goes below zero.
    extras = [{"kind": "shipping", "amount": "1.00"}, {"kind": "discount", "amount": "5.00"}]
    order = world.ledger.record(tx("buy", line("x", 1), line("y", 1, "2.00"), extras=extras))
    assert "price of 1 line is missing" in order.warnings[0]
    order_id, book = order.result["id"], world.ledger.book()
    assert book.lots[f"{order_id}:1"].cost is None and book.lots[f"{order_id}:2"].cost == 200
    assert book.not_spread == {order_id: -400}
    # The discount stands apart: 2.00 is known, and nothing was "acquired" for less than nothing.
    known = book.balance()
    assert (known["acquired"], known["not_spread"], known["discounts_waiting"], known["difference"]) == (200, 0, -400, 0)
    assert book.lots[f"{order_id}:2"].provisional, "its cost changes with the missing price"
    paid = world.ledger.record(tx("buy", line("p", 1), line("q", 1, "2.00"), extras=extras[:1])).result["id"]
    known = world.ledger.book().balance()  # shipping that waits is money paid
    assert (known["acquired"], known["not_spread"], known["discounts_waiting"], known["difference"]) == (500, 100, -400, 0)
    world.ledger.void(paid)
    # Orders without any price, one of them without an exchange rate: counted, never taken for zero.
    lost = world.ledger.record(tx("buy", line("z", 1), currency="USD", extras=extras[:1])).result["id"]
    world.ledger.record(tx("buy", line("z", 1), currency="USD"))  # nothing waits here
    assert world.ledger.book().not_spread == {order_id: -400, lost: None}
    # The price arrives: 8.00 + 2.00 + 1.00 - 5.00 = 6.00, spread 8 : 2.
    done = world.ledger.update(order_id, tx("buy", line("x", 1, "8.00", id="1"), line("y", 1, "2.00", id="2"), extras=extras))
    book = world.ledger.book()
    assert not done.warnings and list(book.not_spread) == [lost]
    assert [book.lots[f"{order_id}:{n}"].cost for n in (1, 2)] == [480, 120]


def test_a_discount_lowers_and_a_fee_costs_whatever_sign_is_sent(world):
    for sign in ("", "-"):
        extras = [{"kind": "discount", "amount": f"{sign}2.00"}]
        bought = world.ledger.record(tx("buy", line("a", 1, "10.00"), extras=extras)).result["id"]
        assert world.ledger.get(bought).extras[0].amount == -200
        assert world.ledger.book().lots[f"{bought}:1"].cost == 800
        extras.append({"kind": "fee", "amount": f"{sign}1.00"})
        world.ledger.record(tx("sell", line("a", 1, "10.00"), date="2026-12-20", extras=extras))
        assert world.ledger.book().movements[-1].proceeds == 700


def test_extras_belong_to_purchases_and_sales_only(world):
    with pytest.raises(LedgerError, match="belong to a purchase or sale"):
        world.ledger.record(tx("adjust", line("a", 1, "1.00", reason="found"), extras=[{"kind": "fee", "amount": "1"}]))


def test_a_foreign_sale_with_fees_above_its_price(world):
    # 1.00 and 9.00 USD at 0.9, fee 10.03: shares 1.00 and 9.03 -> net 0.00 and -0.03 USD, together -0.03 EUR.
    world.ledger.record(tx("buy", line("a", 1, "1.00"), line("b", 1, "2.00")))
    world.ledger.record(tx("sell", line("a", 1, "1.00"), line("b", 1, "9.00"), date="2026-12-20", currency="USD",
                           fx_rate="0.9", extras=[{"kind": "fee", "amount": "10.03"}]))
    moves = world.ledger.book().movements
    assert sum(m.proceeds for m in moves) == -3 and sum(m.result for m in moves) == -303


def test_an_old_page_is_noticed_after_an_undo(world):
    order = world.ledger.record(tx("buy", line("a", 1, "1.00"))).result["id"]

    def save(amount, revision):
        return world.ledger.update(order, tx("buy", line("a", 1, amount, id="1")), revision=revision)

    save("2.00", 1)
    world.ledger.undo()
    save("3.00", world.ledger.get(order).revision)
    for stale in (1, 2, 3):
        with pytest.raises(ConflictError, match="changed meanwhile"):
            save("2.50", stale)
    assert world.ledger.lots()[0].cost == 300
    world.ledger.undo()
    world.ledger.undo()  # the numbers do not stand in the way of undoing further
    assert world.ledger.list() == []


def test_sales_do_not_use_later_purchases_or_other_conditions(world):
    world.ledger.record(tx("buy", {"item": thing("a", condition="Played"), "quantity": 1, "amount": "1.00"}))
    world.ledger.record(tx("buy", line("a", 1, "5.00"), date="2026-12-24"))
    sale = world.ledger.record(tx("sell", {"item": thing("a", condition="Near Mint"), "quantity": 1, "amount": "9.00"},
                                  date="2026-12-10")).result["id"]
    assert world.ledger.get(sale).lines[0].unknown_quantity == 1


def test_a_sale_before_its_named_purchase_is_pointed_out(world):
    lot = world.ledger.record(tx("buy", line("a", 1, "1.00"), date="2026-12-10")).result["id"] + ":1"
    sale = world.ledger.record(tx("sell", line("a", 1, "2.00", sources=[{"lot": lot, "quantity": 1}]), date="2026-01-01"))
    assert "acquired on 2026-12-10, after this entry" in sale.warnings[0]


def test_foreign_currency_uses_the_stored_rate_once(world):
    # 10.00 + 5.01 USD at 0.9 = 13.509 -> 13.51 EUR for the order, then divided 9.00 / 4.51.
    order = world.ledger.record(tx("buy", line("a", 1, "10.00"), line("b", 1, "5.01"), currency="USD",
                                   fx_rate="0.9")).result["id"]
    book = world.ledger.book()
    assert [book.lots[f"{order}:{i}"].cost for i in (1, 2)] == [900, 451]
    unknown = world.ledger.record(tx("buy", line("c", 1, "10.00"), currency="USD")).result["id"]
    lot = world.ledger.book().lots[f"{unknown}:1"]
    assert lot.cost is None and lot.unknown_reason == "no exchange rate"


def test_refunds_missing_and_lost_copies(world):
    order = world.ledger.record(tx("buy", line("a", 4, "10.00"))).result["id"]
    lot = f"{order}:1"
    # A price reduction of 1.00 for the lot, and one copy that never arrived with 2.00 back.
    world.ledger.record(tx("adjust", line("a", 1, "2.00", reason="not_sent")))
    world.ledger.record(tx("adjust", line("a", 0, "1.00", reason="refund", sources=[{"lot": lot, "quantity": 0}])))
    book = world.ledger.book()
    [move] = book.movements
    # 9.00 over 4 copies = 2.25 each; the missing copy cost 2.25 and brought back 2.00.
    assert (book.lots[lot].remaining, book.lots[lot].remaining_cost, move.cost, move.proceeds) == (3, 675, 225, 200)
    assert book.balance()["difference"] == 0
    with pytest.raises(LedgerError, match="higher than its cost"):
        world.ledger.record(tx("adjust", line("a", 0, "9.01", reason="refund", sources=[{"lot": lot, "quantity": 0}])))
    with pytest.raises(LedgerError, match="only 3 of 4"):
        world.ledger.record(tx("adjust", line("a", 4, reason="lost")))


def test_entries_that_do_not_add_up_are_refused_and_nothing_is_written(world):
    order = world.ledger.record(tx("buy", line("a", 1, "1.00"))).result["id"]
    world.ledger.record(tx("sell", line("a", 1, "2.00")))
    before = open(world.path, "rb").read()
    source = [{"lot": f"{order}:1", "quantity": 1}]
    with pytest.raises(LedgerError):  # sold twice from the same purchase
        world.ledger.record(tx("sell", line("a", 1, "2.00", sources=source)))
    with pytest.raises(LedgerError):  # the purchase is in use
        world.ledger.void(order)
    with pytest.raises(LedgerError):  # another item
        world.ledger.record(tx("sell", line("b", 1, "2.00", sources=source)))
    with pytest.raises(LedgerError):
        world.ledger.record(tx("buy", line("a", 1, "1.00"), extras=[{"kind": "discount", "amount": "-1.01"}]))
    with pytest.raises(LedgerError):
        world.ledger.record(tx("expense", {"label": "Sleeves"}))
    assert open(world.path, "rb").read() == before


# ------------------------------------------------------------------------------ repeat, conflict, undo


def test_repeating_a_request_changes_nothing(world):
    data = tx("buy", line("a", 1, "1.00"))
    first = world.ledger.record(data, request_id="r1")
    again = world.ledger.record(data, request_id="r1")
    assert again.replayed and again.result == first.result and len(world.ledger.list()) == 1
    with pytest.raises(ConflictError):
        world.ledger.record(tx("buy", line("a", 1, "2.00")), request_id="r1")
    world.ledger.undo(first.operation_id)
    assert not world.ledger.record(data, request_id="r1").replayed and len(world.ledger.list()) == 1


def test_an_order_number_is_recorded_once(world):
    data = dict(platform="Cardmarket", reference="123")
    first = world.ledger.record(tx("buy", line("a", 1, "1.00"), **data)).result["id"]
    with pytest.raises(ConflictError) as error:
        world.ledger.record(tx("buy", line("b", 1, "1.00"), **data))
    assert error.value.existing_id == first


def test_concurrent_edits_are_noticed(world):
    tx_id = world.ledger.record(tx("buy", line("a", 1, "1.00"))).result["id"]
    world.ledger.update(tx_id, tx("buy", line("a", 1, "2.00", id="1")), revision=1)
    with pytest.raises(ConflictError, match="changed meanwhile"):
        world.ledger.update(tx_id, tx("buy", line("a", 1, "3.00", id="1")), revision=1)
    assert world.ledger.get(tx_id).revision == 2


def test_undo_redo_and_refusal(world):
    bought = world.ledger.record(tx("buy", line("a", 1, "1.00")))
    corrected = world.ledger.update(bought.result["id"], tx("buy", line("a", 1, "2.00", id="1")))
    with pytest.raises(ConflictError, match="undo that first"):
        world.ledger.undo(bought.operation_id)
    undone = world.ledger.undo()
    assert world.ledger.book().balance()["acquired"] == 100
    world.ledger.undo(undone.operation_id)  # undo the undo
    assert world.ledger.book().balance()["acquired"] == 200
    with pytest.raises(ConflictError):
        world.ledger.undo(undone.operation_id)
    world.ledger.undo(corrected.operation_id)
    world.ledger.undo()
    assert world.ledger.list() == []
    with pytest.raises(NotFoundError):
        world.ledger.undo()


def test_every_change_is_in_the_audit_history(world):
    tx_id = world.ledger.record(tx("buy", line("a", 1, "1.00"))).result["id"]
    world.ledger.undo()
    entries = audit.query(entity_type="ledger")["items"]
    assert [e["action"] for e in entries] == ["undo", "create"]
    assert entries[1]["entity_id"] == tx_id and entries[1]["after"][f"tx/{tx_id}"]["lines"][0]["amount"] == 100


# ------------------------------------------------------------------------------ the file


def test_state_survives_a_restart_and_a_replaced_file(world):
    world.ledger.record(tx("buy", line("a", 1, "1.00")))
    saved = open(world.path, "rb").read()
    assert LedgerService(world.path).book().balance() == world.ledger.book().balance()
    world.ledger.record(tx("buy", line("b", 1, "1.00")))
    with open(world.path, "wb") as handle:  # a restored backup
        handle.write(saved)
    assert len(world.ledger.list()) == 1


def test_an_unfinished_last_line_is_dropped_and_kept_aside(world):
    world.ledger.record(tx("buy", line("a", 1, "1.00")))
    with open(world.path, "ab") as handle:
        handle.write(b'{"v":1,"op":"op-x"')
    service = LedgerService(world.path)
    service.record(tx("buy", line("b", 1, "1.00")))
    assert len(LedgerService(world.path).list()) == 2
    assert b"op-x" in open(world.path + ".unfinished", "rb").read()
    assert all(json.loads(row) for row in open(world.path, encoding="utf-8"))


def test_a_damaged_line_stops_the_ledger(world):
    world.ledger.record(tx("buy", line("a", 1, "1.00")))
    world.ledger.record(tx("buy", line("b", 1, "1.00")))
    rows = open(world.path, "rb").read().split(b"\n")
    with open(world.path, "wb") as handle:
        handle.write(b"\n".join([rows[0][:-9], *rows[1:]]))
    service = LedgerService(world.path)
    for _ in range(2):
        with pytest.raises(JournalError, match="line 1"):
            service.book()


def test_a_failed_write_reports_and_changes_nothing(world, monkeypatch):
    world.ledger.record(tx("buy", line("a", 1, "1.00")))
    saved = open(world.path, "rb").read()

    def full(_fd):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr("src.services.ledger.journal.os.fsync", full)
        with pytest.raises(JournalError):
            world.ledger.record(tx("buy", line("b", 1, "1.00")))
    assert open(world.path, "rb").read() == saved and len(world.ledger.list()) == 1
    world.ledger.record(tx("buy", line("b", 1, "1.00")))
    assert len(LedgerService(world.path).list()) == 2


# ------------------------------------------------------------------------------ any sequence of operations


def _check(world):
    """Count copies and money here, from the raw records, and compare with the book."""
    book = world.ledger.book()
    assert book.balance()["difference"] == 0
    came, went, paid = Counter(), Counter(), 0
    for entry in world.ledger.records("tx", Transaction).values():
        for row in entry.lines:
            if entry.type == "buy" or row.reason in ("opening_balance", "found"):
                came[row.item.key] += row.quantity
                paid += row.amount or 0
            elif entry.type == "open":
                went[row.item.key] += 1
            else:
                went[row.item.key] += sum(s.quantity for s in row.sources)
        if entry.type == "buy":
            paid += sum(e.amount for e in entry.extras)
    assert book.balance()["acquired"] == paid
    for view in world.openings.views():
        came.update(pull.item.key for pull in view.pulls)
        packs = [p for p in view.pulls if p.whole_unit]
        result, progress = view.result, view.result.progress
        assert progress.recorded == len(view.pulls) - len(packs) and progress.units_taken == len(packs)
        assert progress.expected == progress.recorded + progress.cards_not_recorded \
            + progress.units_unopened * progress.unit_size
        if result.cost is not None:
            assert result.recorded_cost + result.unopened_cost + result.unrecorded_cost + result.taken_cost == result.cost
            refunded = sum(book.lots[p.id].refunded for p in view.pulls)
            assert sum(view.costs.values()) + refunded == result.recorded_cost + result.taken_cost
    kept = Counter()
    for lot in book.lots.values():
        assert 0 <= lot.remaining <= lot.quantity
        kept[lot.item.key] += lot.remaining
    came.subtract(went)
    assert {k: v for k, v in came.items() if v} == {k: v for k, v in kept.items() if v}


@pytest.mark.parametrize("seed", range(12))
def test_quantity_and_money_are_conserved_through_any_sequence(world, seed):
    rng = random.Random(seed)
    world.prices.cents = {str(1000 + n): n * 7 for n in range(1, 30) if n % 4}
    boxes = [world.product(name=f"Box {i}", packs=2 + i, cards=3) for i in range(2)]
    for box in boxes:
        world.stock(box, 2)

    def pick(rows):
        return rng.choice(rows) if rows else None

    def buy():
        rows = [line(rng.choice("abc"), rng.randrange(1, 5), rng.choice([None, f"{rng.randrange(900)}.{rng.randrange(100):02d}"]))
                for _ in range(rng.randrange(1, 4))]
        world.ledger.record(tx("buy", *rows, extras=[{"kind": "shipping", "amount": f"{rng.randrange(4)}.37"}]))

    def sell():
        world.ledger.record(tx("sell", line(rng.choice("abc"), rng.randrange(1, 4), f"{rng.randrange(50)}.99"),
                               date="2026-12-20", extras=[{"kind": "fee", "amount": "0.53"}]))

    def sell_pull():
        pull = pick([p for v in world.openings.views() for p in v.pulls])
        if pull:
            world.ledger.record(tx("sell", {"item": pull.item, "quantity": 1, "amount": "1.01"}, date="2026-12-20"))

    def refund():
        lot = pick([lot for lot in world.ledger.lots() if lot.cost])
        if lot:
            world.ledger.record(tx("adjust", {"item": lot.item, "quantity": 0, "amount": "0.11", "reason": "refund",
                                              "sources": [{"lot": lot.id, "quantity": 0}]}))

    def lose():
        world.ledger.record(tx("adjust", line(rng.choice("abc"), 1, reason="lost"), date="2026-12-21"))

    def stock():
        world.stock(rng.choice(boxes), rng.randrange(1, 3), rng.choice([None, "20.01", "7.77"]))

    def open_box():
        world.start(rng.choice(boxes), method=rng.choice(["value", "equal"]))

    def scan():
        chosen = pick(world.openings.views())
        world.assign(*(card(rng.randrange(1, 30)) for _ in range(rng.randrange(1, 5))),
                     preferred=chosen and chosen.transaction.id)

    def correct():
        views = world.openings.views()
        source, target = pick([v for v in views if v.pulls]), pick(views)
        if source is None:
            return
        some = [p.id for p in rng.sample(source.pulls, rng.randrange(1, len(source.pulls) + 1))]
        rng.choice([lambda: world.openings.move(some, target.transaction.id), lambda: world.openings.release(some),
                    lambda: world.openings.correct_card(some[0], value="3.21"),
                    lambda: world.openings.set_pack(source.transaction.id, rng.randrange(1, 4))])()

    def packs():
        view = pick(world.openings.views())
        if view:
            opening_id = view.transaction.id
            rng.choice([lambda: world.openings.take_packs(opening_id, rng.randrange(1, 3)),
                        lambda: world.openings.take_packs(opening_id, 1),
                        lambda: world.openings.return_packs(opening_id, 1),
                        lambda: world.openings.finish(opening_id, FinishOpening(
                            packs_left=rng.choice(["keep_sealed", "given_away"]), accept_missing_cards=True))])()

    def end():
        view = pick(world.openings.views())
        if view:
            opening_id = view.transaction.id
            rng.choice([lambda: world.openings.finish(opening_id, accept_unrecorded=True),
                        lambda: world.openings.reopen(opening_id), lambda: world.openings.cancel(opening_id),
                        lambda: world.openings.change(opening_id, OpeningChange(unrecorded_value="0.02"))])()

    def undo():
        world.ledger.undo()

    def undo_any():
        world.ledger.undo(rng.choice(world.ledger.operations(20))["id"])

    def edit():
        entry = pick([t for t in world.ledger.list(type="buy") if t.lines[0].item.kind == "card"])
        if entry:
            rows = [line(r.item.key, r.quantity, f"{rng.randrange(300)}.10", id=r.id) for r in entry.lines]
            world.ledger.update(entry.id, tx("buy", *rows))

    steps = [buy, buy, sell, sell_pull, refund, lose, stock, stock, open_box, open_box, scan, scan, scan, scan,
             correct, correct, packs, packs, end, undo, undo_any, edit]
    done = Counter()
    for _ in range(140):
        step = rng.choice(steps)
        before = dict(world.ledger.journal.records)
        try:
            step()
            done[step.__name__] += 1
        except (LedgerError, ConflictError, NotFoundError, IncompleteOpening):
            assert world.ledger.journal.records == before  # refused means untouched
        _check(world)
    assert not {"scan", "open_box", "correct", "undo", "buy", "packs"} - set(done), done
    fresh = LedgerService(world.path)
    assert fresh.book().balance() == world.ledger.book().balance()
    assert fresh.journal.records == world.ledger.journal.records


def test_taking_back_every_step_ends_empty(world):
    opening = world.running_box()
    world.assign(card(1), card(2))
    world.ledger.record(tx("sell", {"item": card(1).item(), "quantity": 1, "amount": "1.00"}, date="2026-12-20"))
    world.openings.release(["scan-1"])
    world.openings.finish(opening, accept_unrecorded=True)
    for _ in range(7):
        world.ledger.undo()
    assert world.ledger.journal.records == {}


# --------------------------------------------------------------------------- copies on their way


def test_copies_on_their_way_cannot_be_sold_or_lost(world):
    ledger = world.ledger
    bought = ledger.record(tx("buy", line(quantity=3, amount="30.00", expected=2))).result["id"]
    for quantity in (2, 3):
        with pytest.raises(ConflictError, match=f"only 1 of {quantity} copies have arrived, 2 are still on their way"):
            ledger.record(tx("sell", line(quantity=quantity, amount="50.00"), date="2026-12-21"))
    with pytest.raises(ConflictError, match="confirm first"):
        ledger.record(tx("adjust", line(quantity=2, reason="lost"), date="2026-12-21"))
    with pytest.raises(LedgerError, match="only 1 of 3 from 2026-12-01 arrived"):  # also with the purchase named
        ledger.record(tx("sell", line(quantity=2, amount="50.00", sources=[{"lot": f"{bought}:1", "quantity": 2}]), date="2026-12-21"))
    ledger.record(tx("sell", line(quantity=1, amount="20.00"), date="2026-12-21"))
    ledger.record(tx("adjust", line(quantity=1, reason="missing"), date="2026-12-21"))  # one that was on its way
    lot = ledger.lots()[0]
    assert (lot.on_hand, lot.expected, lot.remaining) == (0, 1, 1)
    ledger.receive(bought)
    sale = ledger.record(tx("sell", line(quantity=1, amount="20.00"), date="2026-12-21"))
    assert not sale.warnings
    ledger.undo()
    ledger.record(tx("sell", line(quantity=1, amount="20.00"), date="2026-12-21"))
    balance = ledger.book().balance()
    assert (balance["sold"], balance["lost"], balance["in_stock"], balance["on_the_way"], balance["difference"]) == (2000, 1000, 0, 0, 0)


@pytest.mark.parametrize("seed", range(12))
def test_copies_on_their_way_in_random_order(world, seed):
    ledger, pick = world.ledger, random.Random(seed)
    total = pick.randint(1, 8)
    way = pick.randint(0, total)
    hand = total - way
    bought = ledger.record(tx("buy", line(quantity=total, amount="10.00", expected=way))).result["id"]
    for _ in range(25):
        what, count, before = pick.choice(["sell", "lost", "missing", "receive", "undo"]), pick.randint(1, 3), (hand, way)
        if what == "receive":
            fits = count <= way
            action = lambda: ledger.receive(bought, {"1": count})  # noqa: E731
            after = (hand + count, way - count)
        elif what == "missing":
            fits, gone = count <= hand + way, min(count, way)
            action = lambda: ledger.record(tx("adjust", line(quantity=count, reason="missing")))  # noqa: E731
            after = (hand - (count - gone), way - gone)
        else:
            fits = count <= hand
            data = tx("sell", line(quantity=count, amount="1.00", unknown_quantity=0)) if what != "lost" else \
                tx("adjust", line(quantity=count, reason="lost"))
            action = lambda: ledger.record(data)  # noqa: E731
            after = (hand - count, way)
        if fits:
            action()
            hand, way = after
            if what == "undo":
                ledger.undo()
                hand, way = before
        else:
            with pytest.raises((ConflictError, LedgerError)):
                action()
        lot, balance = ledger.lots()[0], ledger.book().balance()
        assert (lot.on_hand, lot.expected, balance["difference"]) == (hand, way, 0), what


def test_missing_copies_come_from_the_order_on_its_way(world):
    ledger = world.ledger

    def buy(quantity, way, amount, date):
        return ledger.record(tx("buy", line(quantity=quantity, amount=amount, expected=way), date=date)).result["id"]

    def gone(quantity, reason="missing", **more):
        return ledger.record(tx("adjust", line(quantity=quantity, reason=reason, **more), date="2026-12-20"))

    def counts():
        return [(lot.on_hand, lot.expected) for lot in sorted(ledger.lots(), key=lambda lot: lot.date)]

    old, order = buy(3, 0, "3.00", "2026-12-01"), buy(3, 2, "90.00", "2026-12-10")
    done = gone(1)
    assert counts() == [(3, 0), (1, 1)] and ledger.book().balance()["lost"] == 3000
    assert order in done.warnings[0] and "2026-12-10" in done.warnings[0], "it says which purchase it took"
    with pytest.raises(ConflictError, match="name the purchase of the others"):
        gone(3)
    assert counts() == [(3, 0), (1, 1)]
    gone(2, "cancelled")  # one on its way, one of the same order that was thought to be here
    assert counts() == [(3, 0), (0, 0)]
    ledger.undo()

    second = buy(1, 1, "5.00", "2026-12-12")
    with pytest.raises(ConflictError) as asked:
        gone(1, "not_sent")
    assert order in str(asked.value) and second in str(asked.value) and old not in str(asked.value)
    assert not gone(1, "not_sent", sources=[{"lot": f"{second}:1", "quantity": 1}]).warnings
    assert counts() == [(3, 0), (1, 1), (0, 0)]
    ledger.receive(order)
    gone(4)  # nothing is on its way any more: the oldest first
    assert counts() == [(0, 0), (1, 0), (0, 0)]


def test_three_letters_that_are_no_currency_are_refused(tmp_path):
    ledger = LedgerService(str(tmp_path / "journal.jsonl"))
    entry = dict(type="expense", date="2026-11-07", lines=[{"amount": "9.00", "label": "Sleeves"}])
    with pytest.raises(ValueError, match="'XYZ' is not a currency"):
        ledger.record(TransactionInput(**entry, currency="XYZ", fx_rate="1.5"))
    kept = ledger.record(TransactionInput(**entry, currency="CHF", fx_rate="1.05")).result["id"]
    with pytest.raises(ValueError, match="is not a currency"):
        ledger.update(kept, TransactionInput(**entry, currency="ABC", fx_rate="1.5"))
