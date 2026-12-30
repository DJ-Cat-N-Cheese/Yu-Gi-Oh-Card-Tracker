"""Deleting an order can take back the prices it gave to copies that were there before. All data is invented."""

import pytest

from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core.stack_cost import entry_cost
from src.services.import_drafts.service import RowChange
from src.services.money_entries import MoneyEntries
from src.services.purchase_import import delete_order_with_cards
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import api, imports, read  # noqa: F401
from tests.test_old_orders import service  # noqa: F401
from tests.test_order_copies import shop  # noqa: F401
from tests.test_order_there import TWO_DRAGONS
from tests.test_order_times import save


@pytest.fixture
def box(shop, imports):  # noqa: F811
    class Box:
        def hold(self, *stacks):
            """(copies, storage, price, copies with that price, day)"""
            shop.store.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1001, name="Test Dragon", variants=[CollectionVariant(
                variant_id="v1001-0", set_code="TDE-EN001", rarity="Ultra Rare", image_id=1001, entries=[
                    CollectionEntry(quantity=n, storage_location=name, purchase_price=price, priced_quantity=priced, purchase_date=day)
                    for n, name, price, priced, day in stacks])])]), "main.json")

        def stacks(self):
            return {e.storage_location: (e.quantity, round(entry_cost(e).total, 4), entry_cost(e).priced, e.purchase_date)
                    for c in shop.store.load_collection("main.json").cards for v in c.variants for e in v.entries}

        def order(self, text=TWO_DRAGONS, there=None, **options):
            view = read(imports, text, collection="main.json", record_purchase=True, **{"mode": "prices_only", **options})
            if there is not None:
                view = imports.change_rows(view.draft.id, RowChange(there=there), row_ids=[1])
            return save(imports, view).result["transaction_id"]

        def delete(self, order, back=True, cards=False):
            return delete_order_with_cards(shop.orders, order, remove_cards=cards, history=shop.prices, restore_prices=back)

        def shown(self, order):
            entries = MoneyEntries(shop.orders)
            entry = entries.with_cards(entries.get(order))
            return entry.prices_given, entry.prices_changed
    return Box()


STACKS = {
    "no price": ([(2, "Box", None, None, None)], 2),
    "two places": ([(1, "Box", None, None, None), (3, "Case", None, None, None)], 2),
    "a part": ([(5, "Box", 1.0, 2, "2026-01-02")], 2),
}


@pytest.mark.parametrize("stacks, copies", STACKS.values(), ids=STACKS)
def test_the_prices_go_back_to_what_stood_there(shop, box, stacks, copies):  # noqa: F811
    box.hold(*stacks)
    before, order = box.stacks(), box.order()
    priced = box.stacks()
    assert priced != before and box.shown(order) == (copies, 0)
    done = box.delete(order)
    assert (done["prices_restored"], done["prices_kept"], done["cards_removed"], done["warnings"]) == (copies, 0, {}, [])
    assert box.stacks() == before
    shop.operations.undo(done["operation_id"])
    assert box.stacks() == priced and box.shown(order) == (copies, 0)


def test_replaced_prices_go_back_too(box):
    box.hold((3, "Box", 1.0, None, "2026-01-02"))
    before, order = box.stacks(), box.order(overwrite_prices=True)
    assert box.stacks()["Box"][:3] == (3, 7.4, 3) and box.shown(order) == (2, 0)
    assert box.delete(order)["prices_restored"] == 2 and box.stacks() == before


def test_not_asked_for_they_stay_and_the_answer_says_so(box):
    box.hold((2, "Box", None, None, None))
    order = box.order()
    priced, done = box.stacks(), box.delete(order, back=False)
    assert (done["prices_restored"], done["prices_kept"]) == (0, 2) and box.stacks() == priced


def test_a_price_changed_by_hand_stays(shop, box):  # noqa: F811
    box.hold((1, "Box", None, None, None), (1, "Case", None, None, None))
    order = box.order()
    shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "purchase_price", 7.5))
    assert box.shown(order) == (1, 1)
    done = box.delete(order)
    assert (done["prices_restored"], done["prices_kept"]) == (1, 1)
    assert "the price of 1 copy was changed since" in done["warnings"][0]
    assert box.stacks()["Box"][:3] == (1, 7.5, 1) and box.stacks()["Case"] == (1, 0, 0, None)


@pytest.mark.parametrize("cards", [True, False])
def test_one_was_there_and_one_was_added_to_the_same_stack(shop, box, cards):  # noqa: F811
    box.hold((1, "Box", None, None, None))
    before, order = box.stacks(), box.order(there=1, default_storage="Box")
    assert box.stacks()["Box"][:3] == (2, 6.4, 2) and box.shown(order) == (1, 0)
    done = box.delete(order, cards=cards)
    assert done["prices_restored"] == 1 and done["warnings"] == []
    assert box.stacks() == before if cards else box.stacks()["Box"][:3] == (2, 3.2, 1)


@pytest.mark.parametrize("later", [None, "2026-11-12"])
def test_deleting_an_order_also_removes_its_day_from_the_older_copies(shop, box, later):  # noqa: F811
    box.hold((2, "Box", 1.0, None, None))
    order = box.order(mode="add", default_storage="Box")
    assert box.shown(order) == (0, 0) and box.stacks()["Box"][3] == "2026-11-03"
    if later:
        shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "purchase_date", later))
    before = box.stacks()
    done = box.delete(order, cards=True)
    assert done["prices_restored"] == done["prices_kept"] == 0
    assert box.stacks()["Box"] == (2, 2.0, 2, later)
    shop.operations.undo(done["operation_id"])
    assert box.stacks() == before


def test_an_order_that_only_added_cards_offers_nothing(box):
    box.hold((2, "Box", 1.0, None, "2026-01-02"))
    order = box.order(mode="add", default_storage="Box")
    assert box.stacks()["Box"][:3] == (4, 8.4, 4) and box.shown(order) == (0, 0)
    assert box.delete(order)["prices_restored"] == 0 and box.stacks()["Box"][:3] == (4, 8.4, 4)


def test_through_the_api(shop, box, api, monkeypatch):  # noqa: F811
    from src.api import routes_purchases
    from src.services.pricing_service import pricing_service
    box.hold((2, "Box", None, None, None))
    before, order = box.stacks(), box.order()
    monkeypatch.setattr(routes_purchases, "purchases_service", shop.orders)
    monkeypatch.setattr(pricing_service, "history", shop.prices)
    answer = api("DELETE", f"/purchases/{order}?remove_cards=false&restore_prices=true")
    assert answer.status_code == 200, answer.text
    assert (answer.json()["prices_restored"], answer.json()["prices_kept"]) == (2, 0) and box.stacks() == before


@pytest.mark.parametrize("with_cards", [False, True])
def test_a_whole_stack_keeps_the_order_history_when_moved(shop, box, with_cards):  # noqa: F811
    box.hold((2, "Box", 1.0 if with_cards else None, None, None))
    order = box.order(mode="add" if with_cards else "prices_only", default_storage="Box")
    for place in ("Shelf", "Binder"):
        shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "storage_location", place))
    priced = box.stacks()
    done = box.delete(order, cards=with_cards)
    assert done["warnings"] == []
    assert box.stacks() == {"Binder": (2, 2.0 if with_cards else 0, 2 if with_cards else 0, None)}
    shop.operations.undo(done["operation_id"])
    assert box.stacks() == priced


def test_another_stack_with_the_same_price_is_not_evidence_of_a_move(shop, box):  # noqa: F811
    box.hold((2, "Box", None, None, None))
    order = box.order()

    def copy(collection):
        entries = collection.cards[0].variants[0].entries
        entries.append(entries[0].model_copy(update={"storage_location": "Case"}))

    shop.change(copy)
    shop.change(lambda c: c.cards[0].variants[0].entries.pop(0))
    before = box.stacks()
    assert box.shown(order) == (0, 2)
    assert box.delete(order)["prices_kept"] == 2
    assert box.stacks() == before


def test_replacing_a_stack_with_an_identical_one_keeps_the_new_price(shop, box):  # noqa: F811
    box.hold((2, "Box", None, None, None))
    order = box.order()
    original = shop.store.load_collection("main.json").model_copy(deep=True).cards
    shop.change(lambda c: c.cards.clear())
    shop.change(lambda c: c.cards.extend(original))
    before = box.stacks()
    assert before == {"Box": (2, 6.4, 2, "2026-11-03")}
    assert box.shown(order) == (0, 2)
    assert box.delete(order)["prices_kept"] == 2
    assert box.stacks() == before


def test_a_separate_unpriced_copy_added_to_the_same_stack_keeps_the_price_traceable(shop, box):  # noqa: F811
    box.hold((3, "Box", None, None, None))
    order = box.order()
    shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "quantity", 4))
    assert box.shown(order) == (2, 0)
    assert box.delete(order)["prices_restored"] == 2
    assert box.stacks() == {"Box": (4, 0, 0, None)}


def test_priced_copies_taken_out_and_replaced_before_a_move_are_not_the_order(shop, box):  # noqa: F811
    box.hold((2, "Box", None, None, None))
    order = box.order()
    for quantity in (1, 2):
        shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "quantity", quantity))
    shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "storage_location", "Other"))
    before = box.stacks()
    assert before == {"Other": (2, 6.4, 2, "2026-11-03")}
    assert box.shown(order) == (0, 2)
    assert box.delete(order)["prices_kept"] == 2
    assert box.stacks() == before


SECOND = TWO_DRAGONS.replace("#9200009", "#9200010").replace("03.11.2026", "05.11.2026").replace("3,20", "5,00") \
    .replace("6,40", "10,00").replace("7,40", "11,00")


@pytest.mark.parametrize("first_deleted", [0, 1])
def test_two_orders_priced_one_stack_and_either_can_go_first(box, first_deleted):
    box.hold((4, "Box", None, None, None))
    before = box.stacks()
    orders = [box.order(), box.order(SECOND)]
    assert box.stacks()["Box"][:3] == (4, 16.4, 4)
    first, second = orders[first_deleted], orders[1 - first_deleted]
    assert box.shown(first) == (2, 0)
    done = box.delete(first)
    assert (done["prices_restored"], done["prices_kept"], done["warnings"]) == (2, 0, [])
    assert box.stacks()["Box"][:3] == ((4, 10.0, 2) if first_deleted == 0 else (4, 6.4, 2))
    assert box.shown(second) == (2, 0)
    assert box.delete(second)["prices_restored"] == 2
    assert box.stacks()["Box"][:3] == before["Box"][:3]


def test_a_price_changed_by_hand_after_two_orders_stays(shop, box):  # noqa: F811
    box.hold((4, "Box", None, None, None))
    first = box.order()
    box.order(SECOND)
    shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "purchase_price", 7.5))
    assert box.shown(first) == (0, 2)
    assert box.delete(first)["prices_kept"] == 2 and box.stacks()["Box"][:3] == (4, 30.0, 4)


def _order_into_the_box(box, imports, **options):  # noqa: F811
    """A second purchase whose copies are those in the box."""
    view = read(imports, SECOND, collection="main.json", record_purchase=True, mode="prices_only", **options)
    view = imports.change_rows(view.draft.id, RowChange(storage="Box"), row_ids=[1])
    return save(imports, view).result["transaction_id"]


# What the box holds, and what it holds after both orders: the second one replaced the first one's prices, all or partly.
REPLACED = {"all": ([(2, "Box", None, None, None), (2, "Case", None, None, None)], (2, 10.0, 2)),
            "partly": ([(3, "Box", None, None, None), (1, "Case", None, None, None)], None)}


@pytest.mark.parametrize("since", ["nothing", "moved", "one gone"])
@pytest.mark.parametrize("stacks, priced", REPLACED.values(), ids=REPLACED)
def test_prices_that_a_later_order_replaced_are_not_touched_by_deleting_the_first(shop, box, imports, stacks, priced, since):  # noqa: F811
    box.hold(*stacks)
    first = box.order(default_storage="Box")
    second = _order_into_the_box(box, imports, overwrite_prices=True)
    if since == "moved":
        shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "storage_location", "Shelf"))
    if since == "one gone":
        shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "quantity", c.cards[0].variants[0].entries[0].quantity - 1))
    before = box.stacks()
    if priced and since == "nothing":
        assert before["Box"][:3] == priced
    done = box.delete(first)
    place = "Shelf" if since == "moved" else "Box"
    assert box.stacks()[place][:3] == before[place][:3]  # neither lost nor changed into a price that nobody paid
    assert done["prices_kept"] and "was changed since, or cannot be told apart" in done["warnings"][0]
    assert box.delete(second)["prices_kept"] >= 0


@pytest.mark.parametrize("since", ["nothing", "moved"])
@pytest.mark.parametrize("stacks, priced", REPLACED.values(), ids=REPLACED)
def test_the_later_order_that_replaced_prices_can_go_first(shop, box, imports, stacks, priced, since):  # noqa: F811
    box.hold(*stacks)
    start = box.stacks()
    first = box.order(default_storage="Box")
    after_first = box.stacks()
    second = _order_into_the_box(box, imports, overwrite_prices=True)
    if since == "moved":
        shop.change(lambda c: setattr(c.cards[0].variants[0].entries[0], "storage_location", "Shelf"))
    place = "Shelf" if since == "moved" else "Box"
    assert box.delete(second)["warnings"] == [] and box.stacks()[place][:3] == after_first["Box"][:3]
    assert box.delete(first)["warnings"] == [] and box.stacks()[place][:3] == start["Box"][:3]


@pytest.mark.parametrize("first", [True, False], ids=["small first", "small last"])
def test_a_price_goes_back_to_the_spelling_that_got_it(shop, box, first):  # noqa: F811
    box.hold((2, "Box", None, None, None))
    order = box.order()

    def beside(collection):
        entries = collection.cards[0].variants[0].entries
        entries.insert(0 if first else 1, entries[0].model_copy(update={"language": "en", "quantity": 1, "purchase_price": 9.0}))

    def stacks():
        return sorted((e.language, e.quantity, entry_cost(e).priced, round(entry_cost(e).total, 4))
                      for e in shop.store.load_collection("main.json").cards[0].variants[0].entries)

    shop.change(beside)
    priced = stacks()
    done = box.delete(order)
    assert (done["prices_restored"], done["prices_kept"], done["warnings"]) == (2, 0, [])
    assert stacks() == [("EN", 2, 0, 0), priced[1]]
    shop.operations.undo(done["operation_id"])
    assert stacks() == priced
