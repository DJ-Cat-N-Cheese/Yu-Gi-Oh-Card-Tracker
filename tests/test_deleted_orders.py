"""An order that was deleted, and its import too, is known again, and its cards never come twice by themselves. All data is invented."""

import pytest

from src.services.import_drafts.service import ConflictError, DraftChange, OptionsInput
from src.services.purchase_import import delete_order_with_cards
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import api, imports, read  # noqa: F401
from tests.test_ledger_api import ok
from tests.test_old_orders import service  # noqa: F401
from tests.test_order_copies import shop  # noqa: F401
from tests.test_order_times import ARRIVED, SENT, save

NO_NUMBER = "\n".join(line for line in ARRIVED.splitlines() if "1900000001" not in line) + "\n"
KEPT = "You had this order before and deleted it. Its cards were kept."


@pytest.fixture
def gone(shop, imports):  # noqa: F811
    """Save an order, delete it and its import. Returns the copies before, with it, and after."""
    def delete(text=ARRIVED, take=False, throw_away=True, **options):
        before = shop.copies()
        view = read(imports, text, collection="main.json", **options)
        order = save(imports, view).result["transaction_id"]
        there = shop.copies()
        delete_order_with_cards(shop.orders, order, remove_cards=take, history=shop.prices)
        if throw_away:
            imports.delete(view.draft.id)
        return before, there, shop.copies()
    return delete


@pytest.mark.parametrize("throw_away", [True, False])
@pytest.mark.parametrize("text", [ARRIVED, NO_NUMBER], ids=["number", "no number"])
def test_cards_that_were_kept_do_not_come_twice(shop, imports, gone, text, throw_away):  # noqa: F811
    before, there, after = gone(text, throw_away=throw_away)
    assert there == after != before
    view = read(imports, text)
    assert bool(view.draft.order.reference) == (text is ARRIVED)
    assert (view.plan.known_again, view.draft.options.mode, view.draft.options.collection) == (KEPT, "prices_only", "main.json")
    assert KEPT in view.plan.warnings and view.plan.block_reason is None and view.plan.saves.cards == 0
    done = save(imports, view)
    assert shop.copies() == there and len(imports._entries().purchases.list_orders()) == 1
    assert read(imports, text).plan.duplicate_of == done.result["transaction_id"]  # recorded again: the usual answer


@pytest.mark.parametrize("throw_away", [True, False])
@pytest.mark.parametrize("text", [ARRIVED, NO_NUMBER], ids=["number", "no number"])
def test_cards_that_went_with_the_order_come_as_with_a_new_one(shop, imports, gone, text, throw_away):  # noqa: F811
    before, there, after = gone(text, take=True, throw_away=throw_away)
    assert before == after != there
    view = read(imports, text, collection="main.json")
    assert (view.plan.known_again, view.draft.options.mode, view.plan.block_reason) == (None, "add", None)
    save(imports, view)
    assert shop.copies() == there


def test_a_second_set_only_if_somebody_says_so(shop, imports, gone):  # noqa: F811
    _, there, _ = gone()
    view = read(imports, ARRIVED, collection="main.json", mode="add")  # a script that always sends it
    assert view.plan.block_reason.startswith(KEPT)
    with pytest.raises(ConflictError):
        save(imports, view)
    assert shop.copies() == there
    view = imports.change(view.draft.id, DraftChange(options=OptionsInput(again=True)))
    assert view.plan.block_reason is None and view.plan.saves.cards == 6
    save(imports, view)
    assert sum(shop.copies().values()) == sum(there.values()) + 6


def test_deleted_twice_the_first_cards_are_still_there(shop, imports, gone):  # noqa: F811
    gone()
    _, there, after = gone(mode="prices_only", take=True)  # it brought none, so none can go
    assert there == after and read(imports, ARRIVED).plan.known_again == KEPT


def test_some_that_could_not_be_taken_out(shop, imports):  # noqa: F811
    order = shop.order()
    shop.change(lambda c: setattr(next(e for card in c.cards if card.name == "Lonely Knight" for v in card.variants for e in v.entries), "quantity", 1))
    assert shop.delete(order)["warnings"]
    assert "Some of its cards were kept." in read(imports, ARRIVED).plan.known_again


def test_what_never_arrived_and_what_was_undone_was_not_kept(shop, imports):  # noqa: F811
    order = shop.order(SENT, arrived=False)
    delete_order_with_cards(shop.orders, order, remove_cards=False, history=shop.prices)
    [head] = imports.list()
    imports.delete(head.id)
    assert read(imports, ARRIVED).plan.known_again is None
    done = save(imports, read(imports, ARRIVED, collection="main.json"))
    imports.operations.undo(done.operation_id)
    view = read(imports, ARRIVED, collection="main.json")
    assert view.plan.known_again is None and view.plan.block_reason is None


def test_an_undone_deletion_and_another_order_of_the_seller(shop, imports, gone):  # noqa: F811
    order = shop.order()
    done = delete_order_with_cards(shop.orders, order, remove_cards=False, history=shop.prices)
    other = read(imports, ARRIVED.replace("1900000001", "1900000002"), collection="main.json")
    assert other.plan.known_again is None and other.draft.options.mode == "add"
    imports.operations.undo(done["operation_id"])
    again = read(imports, ARRIVED)
    assert again.plan.known_again is None and again.plan.duplicate_of == order


def test_the_api_says_it_and_keeps_the_copies(shop, imports, gone, api):  # noqa: F811
    _, there, _ = gone()
    draft = ok(api("POST", "/imports", {"text": ARRIVED}), 201)
    assert draft["order"]["known_again"] == KEPT and draft["warnings"][0] == KEPT and draft["options"]["mode"] == "prices_only"
    ok(api("POST", f"/imports/{draft['id']}/commit", {"revision": draft["revision"], "base": draft["base"]}))
    assert shop.copies() == there
