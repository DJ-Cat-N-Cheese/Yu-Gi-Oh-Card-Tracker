"""Random use of everything at once: foreign money, unknown prices, tins with promos, cases, undo.

From the code review. After every step the money is added up again from the raw records.
"""

import random

import pytest

from src.services.ledger.book import LedgerError, build_book
from src.services.ledger.model import Hold, Pull, Transaction
from src.services.ledger.money import convert
from src.services.ledger.service import ConflictError, LedgerService, NotFoundError, TransactionInput
from src.services.results_service import ResultsService
from src.services.sealed.openings import Assignment, FinishOpening, IncompleteOpening, MissingValues, OpeningChange
from src.services.sealed.products import FixedCard, ProductInput
from tests.ledger_helpers import card, check_results, thing, world  # noqa: F401

REFUSED = (LedgerError, ConflictError, NotFoundError, IncompleteOpening, MissingValues)


def content(records):
    return {key: {k: v for k, v in value.items() if k != "revision"} for key, value in records.items()}


def paid(entry):
    """What an order cost in base cents, as far as it is known; computed here, not by the ledger."""
    known = [row.amount for row in entry.lines if row.amount is not None]
    extras = sum(e.amount for e in entry.extras)
    if len(known) == len(entry.lines):
        return convert(sum(known) + extras, entry.currency, entry.fx_rate) or 0
    return sum(convert(part, entry.currency, entry.fx_rate) or 0 for part in (sum(known), extras))


@pytest.mark.parametrize("seed", range(20))
def test_money_adds_up_whatever_happens(world, seed):
    rng, ledger, opened = random.Random(1000 + seed), world.ledger, world.openings
    world.prices.cents = {str(1000 + n): rng.choice([0, 1, 5, 700, 90000]) for n in range(1, 40) if n % 3}
    promos = [FixedCard(item=card(1, "PRM").item()), FixedCard(item=card(2, "PRM").item(), quantity=2)]
    kinds = [world.product(name="A", packs=2, cards=3),
             world.product(name="T", type="tin", packs=3, cards=3, sets=("TDE", "TDF"), fixed_cards=promos),
             world.product(name="U", packs=2, cards=None)]
    pack = world.product(name="P", type="booster_pack", packs=1, cards=3, sets=("TDE", "TDF"))
    if rng.random() < 0.5:
        world.prices.cents[pack] = rng.choice([0, 250])
    case = world.products.create(ProductInput(name="C", type="case", boxes_per_case=rng.choice([2, 3]),
                                              contains_product_id=kinds[0])).result["id"]

    def money():
        return rng.choice([{}, {}, {"currency": "USD", "fx_rate": "0.9137"}, {"currency": "JPY", "fx_rate": "0.0061"},
                           {"currency": "USD"}])

    def amount(currency, limit=60):
        whole = rng.randrange(limit * (100 if currency.get("currency") == "JPY" else 1))
        return str(whole) if currency.get("currency") == "JPY" else f"{whole}.{rng.randrange(100):02d}"

    def item():
        return rng.choice([thing("a"), thing("b"), world.products.get(rng.choice([*kinds, case])).item(rng.choice([None, "EN"]))])

    def adjust(**row):
        ledger.record(TransactionInput(type="adjust", date="2026-12-21", lines=[row]))

    def buy():
        currency = money()
        ledger.record(TransactionInput(type="buy", date="2026-12-01", lines=[
            {"item": item(), "quantity": rng.randrange(1, 4), "amount": rng.choice([None, *[amount(currency)] * 4])}
            for _ in range(rng.randrange(1, 4))], extras=[
            {"kind": "shipping", "amount": amount(currency, 5)}, {"kind": "discount", "amount": amount(currency, 3)}], **currency))

    def sell():
        lots, currency = [lot for lot in ledger.lots() if lot.remaining], money()
        if lots:
            lot = rng.choice(lots)
            ledger.record(TransactionInput(type="sell", date="2026-12-21", lines=[
                {"item": lot.item, "quantity": rng.randrange(1, lot.remaining + 2), "amount": amount(currency)}],
                extras=[{"kind": "fee", "amount": amount(currency, 9)}], **currency))

    def refund():
        lots = ledger.lots()
        if lots:
            lot = rng.choice(lots)
            adjust(item=lot.item, quantity=0, amount="0.37", reason="refund", sources=[{"lot": lot.id, "quantity": 0}])

    def lose():
        lots = [lot for lot in ledger.lots() if lot.remaining]
        if lots:
            adjust(item=rng.choice(lots).item, quantity=1, reason=rng.choice(["lost", "missing"]), amount=rng.choice([None, "0.50"]))

    def start():
        world.start(rng.choice(kinds), allow_unknown=True, method=rng.choice(["value", "equal"]))

    def unpack():
        opened.unpack_case(case, date="2026-12-02")

    def views(with_cards=False):
        return [v for v in opened.views() if v.pulls or not with_cards]

    def scan():
        if views():
            world.assign(*[card(rng.randrange(1, 40), rng.choice(["TDE", "TDF", "PRM"])) for _ in range(3)],
                         opening_id=rng.choice(views()).transaction.id, pack=rng.choice([None, None, 0, 1, 2]))

    def wait():
        waiting = [h.source_ref for v in opened.views() for h in v.holds]
        if waiting and rng.random() < 0.6:
            ref = rng.choice(waiting)
            rng.choice([lambda: opened.drop_holds([ref]), lambda: opened.assign([Assignment(
                card=card(rng.randrange(1, 40), rng.choice(["TDE", "TDF"])), source_ref=ref)])])()
        elif views():
            opened.hold(f"hold-{rng.randrange(10**9)}", opening_id=rng.choice([None, rng.choice(views()).transaction.id]))

    def correct():
        if views(True):
            view = rng.choice(views(True))
            opening, pull = view.transaction.id, rng.choice(view.pulls).id
            rng.choice([lambda: opened.move([pull], rng.choice(views()).transaction.id), lambda: opened.release([pull]),
                        lambda: opened.set_pack(opening, 1, actual_cards=rng.choice([None, 5])),
                        lambda: opened.correct_card(pull, card=card(rng.randrange(1, 40))),
                        lambda: opened.change(opening, OpeningChange(packs=4)),
                        lambda: opened.change(opening, OpeningChange(pack_value=rng.choice([None, "0", "3.10"]))),
                        lambda: opened.take_packs(opening, 1), lambda: opened.return_packs(opening, 1),
                        lambda: opened.tick_fixed(opening)])()

    def end():
        if views():
            opening = rng.choice(views()).transaction.id
            rng.choice([*[lambda: opened.finish(opening, accept_unrecorded=True)] * 3,
                        lambda: opened.finish(opening, FinishOpening(packs_left="sold", sold_for="2.01", missing_cards=2,
                                                                     accept_missing_cards=True)),
                        lambda: opened.reopen(opening), lambda: opened.cancel(opening)])()

    def undo():
        ledger.undo(rng.choice(ledger.operations(15))["id"])

    def undo_at_once():
        before, count = dict(ledger.journal.records), len(ledger.journal.operations)
        try:
            rng.choice([buy, scan, wait, correct, end, sell])()
        finally:
            if len(ledger.journal.operations) == count + 1:
                ledger.undo(ledger.journal.operations[-1].id)
            assert content(ledger.journal.records) == content(before)

    def edit():
        orders = ledger.list(type="buy")
        if orders:
            old = rng.choice(orders)
            ledger.update(old.id, TransactionInput(type="buy", date=old.date, currency=old.currency, fx_rate=old.fx_rate, lines=[
                {"id": row.id, "item": row.item, "quantity": row.quantity, "amount": "444" if old.currency == "JPY" else "33.33"}
                for row in old.lines]))

    results = ResultsService(ledger, world.store)
    steps, done = [buy, buy, sell, refund, lose, start, start, unpack, scan, scan, scan, wait, wait, correct, correct, end, undo,
                   undo_at_once, edit], 0
    for _ in range(130):
        step, before = rng.choice(steps), dict(ledger.journal.records)
        try:
            step()
            done += 1
        except REFUSED:
            assert content(ledger.journal.records) == content(before)
        book = ledger.book()
        assert book == build_book(ledger.records("tx", Transaction), ledger.records("pull", Pull), ledger.records("hold", Hold)), step.__name__
        balance = book.balance()
        assert balance["difference"] == 0
        assert balance["acquired"] + balance["discounts_waiting"] == sum(paid(entry) for entry in ledger.list(type="buy"))
        assert all(lot.cost is None or lot.cost >= 0 for lot in book.lots.values()), step.__name__
        check_results(world, results)
        for view in views():
            result = view.result
            if result.cost is not None:
                if result.split_rule == "unknown":
                    assert result.not_shared == result.cost and set(view.costs.values()) <= {None}
                    assert result.progress.unit_size is None and not any(u.count for u in result.progress.units)
                    continue
                assert result.not_shared == 0
                parts = [result.recorded_cost, result.unopened_cost, result.unrecorded_cost or 0, result.taken_cost]
                assert sum(parts) == result.cost and min(parts) >= 0 and 0 <= result.fixed_cost <= result.cost
                back = sum(book.lots[p.id].refunded for p in view.pulls)  # for a box out of a case
                assert sum(view.costs.values()) + back == result.recorded_cost + result.taken_cost
        assert all(m.cost is None and m.result is None for m in book.movements if m.lot is None)
    fresh = LedgerService(world.path)
    assert fresh.book().balance() == ledger.book().balance() and fresh.journal.records == ledger.journal.records
    assert done > 50
