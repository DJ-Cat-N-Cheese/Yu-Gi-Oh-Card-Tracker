"""A sale takes its copies out of the collection in the same operation. Cards, shops and prices are invented."""

import pytest

from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.services.results_service import ResultsService
from tests.ledger_helpers import card, check_results, line, tx, world  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401

DRAGON = card(1, first_edition=None)


@pytest.fixture
def owned(world):  # noqa: F811
    """Dragon: 3 in Box A, 2 in Box B. Returns how many lie where."""
    entries = [CollectionEntry(quantity=3, condition="Near Mint", language="EN", first_edition=False, storage_location="Box A", purchase_price=1.0),
               CollectionEntry(quantity=2, condition="Near Mint", language="EN", first_edition=False, storage_location="Box B")]
    world.store.save_collection(Collection(name="main", storage_definitions=[StorageDefinition(name="Box A"), StorageDefinition(name="Box B")], cards=[
        CollectionCard(card_id=DRAGON.card_id, name=DRAGON.name, variants=[CollectionVariant(
            variant_id=DRAGON.variant_id, set_code=DRAGON.set_code, rarity=DRAGON.rarity, entries=entries)])]), "main.json")
    world.ledger.record(tx("buy", {"item": DRAGON.item(), "quantity": 5, "amount": "5.00"}))
    return lambda: {e.storage_location: e.quantity for c in world.store.load_collection("main.json").cards for v in c.variants for e in v.entries}


def sale(quantity, *entries, item=None, automatic=False, **more):
    return {"type": "sell", "date": "2026-12-21", "lines": [{"item": (item or DRAGON.item()).model_dump(), "quantity": quantity, "amount": "9.00"}],
            "apply_to": {"collection": "main.json", **({} if automatic else {"entries": list(entries)})}, **more}


def stack(quantity, storage, number=0):
    return {"line": number, "quantity": quantity, "condition": "Near Mint", "language": "EN", "first_edition": False, "storage": storage}


def sold(world):  # noqa: F811
    return sum(lot.used for lot in world.ledger.book().lots.values())


def test_a_sale_and_its_undo_change_both(world, owned, api):  # noqa: F811
    done = ok(api("POST", "/ledger/transactions", sale(4, stack(3, "Box A"), stack(1, "Box B")), key="k"), 201)
    assert (owned(), sold(world), done["warnings"]) == ({"Box B": 1}, 4, [])
    again = ok(api("POST", "/ledger/transactions", sale(4, stack(3, "Box A"), stack(1, "Box B")), key="k"), 201)
    assert again["replayed"] and again["transaction"]["id"] == done["transaction"]["id"] and sold(world) == 4
    check_results(world, ResultsService(world.ledger, world.store))
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert (owned(), sold(world)) == ({"Box A": 3, "Box B": 2}, 0)
    [entry] = [e for c in world.store.load_collection("main.json").cards for v in c.variants for e in v.entries if e.storage_location == "Box A"]
    assert entry.purchase_price == 1.0


def test_the_stack_is_only_chosen_by_itself_if_there_is_one_choice(world, owned, api):  # noqa: F811
    asked = api("POST", "/ledger/transactions", sale(1, automatic=True))
    assert asked.status_code == 409 and "3 in Box A" in asked.json()["detail"]["message"] and "2 in Box B" in asked.json()["detail"]["message"]
    assert (owned(), sold(world)) == ({"Box A": 3, "Box B": 2}, 0)
    ok(api("POST", "/ledger/transactions", sale(5, automatic=True)), 201)  # all of them
    assert (owned(), sold(world)) == ({}, 5)


@pytest.mark.parametrize("given, status, says", [
    (sale(4, stack(4, "Box A")), 409, "only 3 of 4 copies are in 'main', Box A, now"), (sale(1, stack(1, "Box C")), 409, "only 0 of 1"),
    (sale(1, stack(2, "Box A")), 422, "more copies chosen"), (sale(1, stack(1, "Box A", 7)), 422, "Line 7"),
    (sale(1, stack(1, "Box A"), item=card(1, region="DE").item()), 409, "only 0 of 1"),
    ({**sale(1, stack(1, "Box A")), "type": "buy"}, 422, "No card"),
    ({**sale(1, stack(1, "Box A")), "apply_to": {"collection": "gone.json", "entries": []}}, 409, "collection 'gone' does not exist any more. Nothing was saved")])
def test_what_does_not_fit_changes_nothing(world, owned, api, given, status, says):  # noqa: F811
    answer = api("POST", "/ledger/transactions", given)
    assert answer.status_code == status and says in answer.text
    assert (owned(), sold(world), len(world.ledger.list())) == ({"Box A": 3, "Box B": 2}, 0, 1)


def test_copies_that_are_not_in_the_collection_are_named(world, owned, api):  # noqa: F811
    done = ok(api("POST", "/ledger/transactions", sale(4, stack(3, "Box A"))), 201)
    assert any("1 of 4 copies were not taken out" in w for w in done["warnings"]) and owned() == {"Box B": 2}


def test_a_ledger_that_refuses_keeps_the_collection(world, owned, api):  # noqa: F811
    refused = api("POST", "/ledger/transactions", {**sale(5, automatic=True), "type": "adjust", "date": "2026-11-01", "lines": [
        {"item": DRAGON.item().model_dump(), "quantity": 5, "reason": "lost"}]})  # lost before it was bought
    assert refused.status_code == 409 and owned() == {"Box A": 3, "Box B": 2} and not world.operations.pending()


def test_without_the_collection_and_with_a_reused_key(world, owned, api):  # noqa: F811
    plain = {k: v for k, v in sale(1).items() if k != "apply_to"}
    ok(api("POST", "/ledger/transactions", plain, key="a"), 201)
    assert (owned(), sold(world)) == ({"Box A": 3, "Box B": 2}, 1)
    assert api("POST", "/ledger/transactions", sale(1, stack(1, "Box A")), key="a").status_code == 409
    ok(api("POST", "/ledger/transactions", sale(1, stack(1, "Box A")), key="b"), 201)
    assert api("POST", "/ledger/transactions", plain, key="b").status_code == 409
    assert (owned(), sold(world)) == ({"Box A": 2, "Box B": 2}, 2)


def test_removing_only_the_entry_says_that_the_copies_stay_out(world, owned, api):  # noqa: F811
    done = ok(api("POST", "/ledger/transactions", sale(1, stack(1, "Box A"))), 201)
    gone = ok(api("DELETE", f"/ledger/transactions/{done['transaction']['id']}"))
    assert "do not come back" in gone["warnings"][0] and owned() == {"Box A": 2, "Box B": 2}
    assert not ok(api("DELETE", f"/ledger/transactions/{world.ledger.list()[0].id}"))["warnings"]


def two_spellings(world, order):  # noqa: F811
    """One place with a stack spelled ``en`` (bought for 1 in 2025) and one ``EN`` (for 5 in 2026), in this order."""
    collection = world.store.load_collection("main.json")
    stacks = {"en": CollectionEntry(quantity=1, language="en", storage_location="Box A", purchase_price=1.0, purchase_date="2025-01-01"),
              "EN": CollectionEntry(quantity=1, language="EN", storage_location="Box A", purchase_price=5.0, purchase_date="2026-01-01")}
    collection.cards[0].variants[0].entries = [stacks[one] for one in order]
    world.store.save_collection(collection, "main.json")


def spelled(world):  # noqa: F811
    return sorted((e.language, e.quantity, e.purchase_price, e.purchase_date)
                  for c in world.store.load_collection("main.json").cards for v in c.variants for e in v.entries)


BOTH = [("EN", 1, 5.0, "2026-01-01"), ("en", 1, 1.0, "2025-01-01")]


@pytest.mark.parametrize("chosen", ["en", "EN"])
@pytest.mark.parametrize("order", [("en", "EN"), ("EN", "en")], ids=["small first", "capitals first"])
def test_the_chosen_spelling_leaves(world, owned, api, order, chosen):  # noqa: F811
    two_spellings(world, order)
    done = ok(api("POST", "/ledger/transactions", sale(1, {**stack(1, "Box A"), "language": chosen})), 201)
    assert spelled(world) == [one for one in BOTH if one[0] != chosen]
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert spelled(world) == BOTH


@pytest.mark.parametrize("order", [("en", "EN"), ("EN", "en")], ids=["small first", "capitals first"])
def test_a_chosen_stack_that_holds_too_little_is_not_topped_up_from_the_other(world, owned, api, order):  # noqa: F811
    two_spellings(world, order)
    asked = api("POST", "/ledger/transactions", sale(2, stack(2, "Box A")))
    assert asked.status_code == 409 and "only 1 of 2" in asked.text and spelled(world) == BOTH
