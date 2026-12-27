"""An order that was deleted, and its import too, is known again, and its cards never come twice by themselves. All data is invented."""

import os
import threading
from contextlib import contextmanager

import pytest

from src.core.file_locks import lock_for
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.services.import_drafts.service import ConflictError, DraftChange, OptionsInput, RowChange
from src.services.purchase_import import delete_order_with_cards
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import api, imports, read  # noqa: F401
from tests.test_ledger_api import ok
from tests.test_old_orders import service  # noqa: F401
from tests.test_order_copies import shop  # noqa: F401
from tests.test_order_times import ARRIVED, SENT, save

NO_NUMBER = "\n".join(line for line in ARRIVED.splitlines() if "1900000001" not in line) + "\n"
PROBABLY = "You probably had this order before and deleted it. Its cards were kept."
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
    assert (view.plan.known_again, view.draft.options.mode, view.draft.options.collection) == (KEPT if text is ARRIVED else PROBABLY, "prices_only", "main.json")
    assert view.plan.known_again in view.plan.warnings and view.plan.block_reason is None and view.plan.saves.cards == 0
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
    [knight] = [p for p in read(imports, ARRIVED).plan.rows if p.row.name == "Lonely Knight"]
    assert knight.added == 0
    shop.change(lambda c: c.cards.clear())  # and now none is there any more
    assert read(imports, ARRIVED, collection="main.json").plan.known_again is None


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


@pytest.mark.parametrize("price", [None, 9.0])
def test_cards_that_were_there_before_the_order_do_not_come_twice(shop, imports, gone, price):  # noqa: F811
    """Two dragons were there, the order added four knights and was deleted with its cards."""
    def dragons(collection):
        collection.cards[:] = [CollectionCard(card_id=1001, name="Test Dragon", variants=[CollectionVariant(variant_id="v1001-0", set_code="TDE-EN001", rarity="Ultra Rare", image_id=1001, entries=[
            CollectionEntry(quantity=2, first_edition=True, storage_location="Box", purchase_price=price)])])]
    shop.change(dragons)
    view = read(imports, ARRIVED, collection="main.json", mode="prices_only")
    knights = view.plan.rows[1].row.id
    order = save(imports, imports.change_rows(view.draft.id, RowChange(there=0), row_ids=[knights])).result["transaction_id"]
    assert sum(shop.copies().values()) == 6
    delete_order_with_cards(shop.orders, order, remove_cards=True, history=shop.prices)
    imports.delete(view.draft.id)
    assert shop.copies() == {("Test Dragon", "Box"): 2}
    view = read(imports, ARRIVED, collection="main.json")
    assert view.draft.options.mode == "prices_only" and view.plan.saves.cards == 0
    assert "2 of its 6 cards are still there. The others are only added if you choose it at their line." in view.plan.known_again
    save(imports, imports.change_rows(view.draft.id, RowChange(there=0), row_ids=[knights]))
    assert sum(shop.copies().values()) == 6 and shop.copies()["Test Dragon", "Box"] == 2


@pytest.mark.parametrize("text", [ARRIVED, NO_NUMBER], ids=["number", "no number"])
@pytest.mark.parametrize("throw_away", [True, False])
def test_cards_that_were_kept_and_are_gone_since_come_as_with_a_new_order(shop, imports, gone, text, throw_away):  # noqa: F811
    gone(text, throw_away=throw_away)
    shop.change(lambda c: c.cards.clear())
    view = read(imports, text, collection="main.json")
    assert (view.plan.known_again, view.draft.options.mode, view.plan.block_reason, view.plan.saves.cards) == (None, "add", None, 6)


def test_the_collection_is_gone_or_the_cards_are_in_another_one(shop, imports, gone):  # noqa: F811
    gone()
    cards = shop.store.load_collection("main.json").cards
    shop.store.save_collection(Collection(name="Other", cards=[]), "other.json")
    named = read(imports, ARRIVED, collection="other.json")
    assert named.draft.options.collection == "other.json" and named.plan.known_again == f"{KEPT} They are in main."
    shop.store.delete_collection("main.json")
    view = read(imports, ARRIVED, collection="other.json")
    assert (view.plan.known_again, view.draft.options.mode, view.plan.saves.cards) == (None, "add", 6)
    shop.store.save_collection(Collection(name="Other", cards=cards), "other.json")
    view = read(imports, ARRIVED)
    assert (view.plan.known_again, view.draft.options.mode, view.draft.options.collection) == (KEPT, "prices_only", "other.json")


def test_looking_at_an_import_never_waits_for_the_operations_with_the_journal(shop, imports, gone, monkeypatch):  # noqa: F811
    """Saving takes the lock of the operations first and then that of the journal; the other way round both would wait for ever."""
    gone()
    lock, listed = imports.ledger.journal.lock, imports.operations.list
    seen = []

    def watched(*args, **more):
        seen.append(lock._is_owned())
        return listed(*args, **more)

    monkeypatch.setattr(imports.operations, "list", watched)
    view = read(imports, ARRIVED)
    imports.get(view.draft.id)
    assert seen and not any(seen)


def test_a_change_waits_for_the_operations_before_the_drafts(shop, imports, gone, monkeypatch):  # noqa: F811
    """The same with the lock of the drafts: saving an import holds that of the operations when it takes it."""
    gone()
    view, seen = read(imports, ARRIVED), []
    drafts, theirs = lock_for(os.path.join(imports.directory, ".lock")), imports.operations.reading()
    listed = imports.operations.list

    def watched(*args, **more):
        if drafts._is_owned():
            got = []
            other = threading.Thread(target=lambda: got.append(theirs.acquire(blocking=False)))  # held here already, so nobody else gets it
            other.start(), other.join()
            seen.append(theirs._is_owned() and got == [False])
        return listed(*args, **more)

    real = imports._writing

    @contextmanager
    def writing():
        with real():
            order.append(theirs._is_owned())
            yield

    order = []
    monkeypatch.setattr(imports.operations, "list", watched)
    monkeypatch.setattr(imports, "_writing", writing)
    imports.change_rows(view.draft.id, RowChange(there=0), row_ids=[view.plan.rows[0].row.id])
    imports.change(view.draft.id, DraftChange(options=OptionsInput(mode="add")))
    assert order == [True, True] and seen and all(seen)
    seen.clear()
    imports.create(ARRIVED.encode(), "", request_id="one")
    assert imports.create(ARRIVED.encode(), "", request_id="one")[1] and seen == []


@pytest.mark.parametrize("change", ["inner id", "artwork", "ambiguous"])
def test_a_kept_printing_with_a_new_id_can_receive_its_price_again(shop, imports, gone, change):  # noqa: F811
    shop.store.save_collection(Collection(name="Main"), "main.json")
    gone()

    def other(collection):
        for card in collection.cards:
            for variant in list(card.variants):
                variant.variant_id = "own-" + variant.variant_id
                for entry in variant.entries:
                    entry.purchase_price = None
                if change == "artwork":
                    variant.image_id = 9999
                elif change == "ambiguous":
                    card.variants.append(variant.model_copy(deep=True, update={"variant_id": "another-" + variant.variant_id}))
    shop.change(other)
    before = shop.copies()
    view = read(imports, ARRIVED, collection="main.json")
    assert view.plan.present.found == (6 if change == "inner id" else 0)
    save(imports, view)
    assert shop.copies() == before
    prices = {e.purchase_price for card in shop.store.load_collection("main.json").cards for v in card.variants for e in v.entries}
    assert prices == ({3.0, 1.05} if change == "inner id" else {None})


@pytest.mark.parametrize("change", ["inner id", "printing"])
def test_cards_whose_printing_is_called_otherwise_since_do_not_come_twice(shop, imports, gone, change):  # noqa: F811
    gone()

    def other(collection):
        for card in collection.cards:
            for variant in card.variants:
                variant.variant_id = "own-" + variant.variant_id
                if change == "printing":
                    variant.set_code, variant.rarity = "XYZ-EN099", "Common"
    shop.change(other)
    view, before = read(imports, ARRIVED, collection="main.json"), shop.copies()
    assert view.draft.options.mode == "prices_only" and view.plan.saves.cards == 0
    assert view.plan.known_again == (KEPT if change == "inner id" else KEPT.replace("Its cards were kept.", "Its cards are only there in another printing. They are only added if you choose it at their line."))
    save(imports, view)
    assert shop.copies() == before


def test_discarding_an_import_without_a_purchase_does_not_forget_the_document(shop, imports):  # noqa: F811
    view = read(imports, ARRIVED, collection="main.json", record_purchase=False)
    save(imports, view)
    there = shop.copies()
    imports.delete(view.draft.id)
    same = read(imports, ARRIVED, collection="main.json")
    assert same.plan.block_reason == "This order was saved before, so its cards may be there already."
    assert same.plan.duplicate_of is None and not imports._entries().purchases.list_orders()
    with pytest.raises(ConflictError):
        save(imports, same)
    assert shop.copies() == there
    other = read(imports, ARRIVED.replace("1900000001", "1900000002"), collection="main.json")
    assert other.plan.block_reason is None


def test_an_undone_import_without_a_purchase_does_not_block_the_document(shop, imports):  # noqa: F811
    view = read(imports, ARRIVED, collection="main.json", record_purchase=False)
    before = shop.copies()
    done = save(imports, view)
    imports.delete(view.draft.id)
    imports.operations.undo(done.operation_id)
    assert shop.copies() == before
    assert read(imports, ARRIVED, collection="main.json").plan.block_reason is None
