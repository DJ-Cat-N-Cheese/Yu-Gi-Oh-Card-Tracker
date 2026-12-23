"""A collection and a purchase can name the same printing by different ids; it counts once everywhere. All cards are invented."""

from types import SimpleNamespace

import pytest

from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.services import operations, printing_ids
from src.services.ledger.model import ItemRef
from src.services.printing_correction import follow
from src.services.collection_operations import Correction
from src.services.results_service import ResultsService
from src.services.sales import ApplyTo, SaleService, StackChoice
from src.services.money_entries import MoneyEntries
from src.services.operations import Operations
from src.services.sealed.yugioh import CardInput
from tests.ledger_helpers import check_results, tx, world  # noqa: F401

MAIN, OTHER = 1, 1001


def printing(variant_id, code="TST-EN001", rarity="Ultra Rare", image=MAIN):
    return CardInput(card_id=1, variant_id=variant_id, name="Azure Dragon", set_code=code, rarity=rarity, image_id=image)


LISTED, IN_FILE = printing("listed"), printing("in-file", rarity="ultra rare", image=None)
GERMAN, GERMAN_IN_FILE = printing("german", code="TST-DE001"), printing("german-in-file", code="TST-DE001", image=None)


@pytest.fixture(autouse=True)
def lines(monkeypatch):
    """The printings of the card in the catalog, by id: artwork. Add one to have two artworks with the same code."""
    listed = {"listed": MAIN}
    card = SimpleNamespace(id=1, name="Azure Dragon", card_images=[SimpleNamespace(id=MAIN), SimpleNamespace(id=OTHER)])
    service = SimpleNamespace(times_shown={}, get_card=lambda number: card if number == 1 else None)

    def show():
        card.card_sets = [SimpleNamespace(variant_id=name, set_code="TST-EN001", set_rarity="Ultra Rare", image_id=image) for name, image in listed.items()]
        service.times_shown["en"] = service.times_shown.get("en", 0) + 1

    def add(name, image):
        listed[name] = image
        show()

    show()
    monkeypatch.setattr(printing_ids.printing_ids, "_catalog", lambda: service)
    return add


def put(world, *held, file="main.json"):  # noqa: F811
    variants = [CollectionVariant(variant_id=p.variant_id, set_code=p.set_code, rarity=p.rarity, image_id=p.image_id, entries=[
        CollectionEntry(quantity=copies, condition="Near Mint", language="EN", first_edition=False)]) for p, copies in held]
    world.store.save_collection(Collection(name=file, cards=[CollectionCard(card_id=1, name="Azure Dragon", variants=variants)]), file)


def buy(world, bought, quantity=2, amount="20.00"):  # noqa: F811
    return world.ledger.record(tx("buy", {"item": bought.item(), "quantity": quantity, "amount": amount}, date="2026-10-03"))


def copies(world, **more):  # noqa: F811
    found = ResultsService(world.ledger, world.store).results(**more)
    return found, {name: count for name, count in found.totals.copies.items() if count}


@pytest.mark.parametrize("bought, held", [(LISTED, IN_FILE), (IN_FILE, LISTED), (GERMAN, GERMAN_IN_FILE)])
def test_one_printing_under_two_ids_counts_once(world, bought, held):  # noqa: F811
    buy(world, bought)
    put(world, (held, 2))
    found, count = copies(world, by="item")
    assert count == {"copies_bought": 2, "copies_held": 2} and "copies_held" not in found.totals.unknown and not found.notes
    assert [line.key for line in found.lines] == [f"card:1/{held.variant_id}"]  # one line, named as in the collection
    for name in (bought.variant_id, held.variant_id):  # and the same answer under either id
        assert ResultsService(world.ledger, world.store).item("card", f"1/{name}").totals.copies["copies_held"] == 2
    check_results(world, ResultsService(world.ledger, world.store))


def test_two_files_with_two_ids_share_the_purchase(world):  # noqa: F811
    buy(world, LISTED, 3, "30.00")
    put(world, (IN_FILE, 1))
    put(world, (LISTED, 2), file="second.json")
    first, second = (copies(world, collections=[name])[0].totals for name in ("main.json", "second.json"))
    assert (first.copies["copies_held"], second.copies["copies_held"]) == (1, 2)
    assert (first.money["held_cost"], second.money["held_cost"]) == (1000, 2000) \
        and "copies_held" not in {**first.unknown, **second.unknown}


def test_languages_stay_two_printings(world):  # noqa: F811
    buy(world, LISTED)
    put(world, (GERMAN_IN_FILE, 2))
    found, count = copies(world)
    assert count == {"copies_bought": 2, "copies_held": 4, "copies_not_in_collection": 2} and not found.notes


def test_another_artwork_is_never_merged_but_said(world, lines):  # noqa: F811
    buy(world, printing("other", image=OTHER))
    put(world, (LISTED, 2))
    found, count = copies(world)
    assert count["copies_held"] == 4 and "2 cards are in your collection with another artwork" in found.notes[0]


def test_no_artwork_is_the_only_one_the_code_has_and_open_with_two(world, lines):  # noqa: F811
    unnamed = CardInput(card_id=1, variant_id="unnamed", name="Azure Dragon", set_code="TST-EN001", rarity="Ultra Rare")
    buy(world, LISTED)
    put(world, (unnamed, 2))
    assert copies(world)[1]["copies_held"] == 2
    lines("alternative", OTHER)
    found, count = copies(world)
    assert count["copies_held"] == 4 and "or without one" in found.notes[0]
    assert "or without one" in " ".join(ResultsService(world.ledger, world.store).item("card", "1").notes)


def test_a_sale_from_the_collection_finds_its_purchase_and_leaves_the_file(world, tmp_path):  # noqa: F811
    buy(world, LISTED)
    put(world, (IN_FILE, 2))
    sales = SaleService(Operations(str(tmp_path / "operations"), ledger=world.ledger, store=world.store))
    for item, left in ((IN_FILE, 1), (LISTED, 0)):  # named as in the file, and as in the purchase
        done = sales.record(tx("sell", {"item": item.item(), "quantity": 1, "amount": "15.00"}, date="2026-10-05"), ApplyTo(collection="main.json"))
        assert not done.result.get("warnings")
        assert sum(v.total_quantity for c in world.store.load_collection("main.json").cards for v in c.variants) == left
    found, count = copies(world)
    assert count == {"copies_bought": 2, "copies_sold": 2} and found.totals.money["realized"] == 1000


def test_the_sale_window_offers_the_purchase_under_the_id_of_the_file(world):  # noqa: F811
    buy(world, GERMAN)
    put(world, (GERMAN_IN_FILE, 2))
    file = world.store.load_collection("main.json")
    offered = MoneyEntries(SimpleNamespace(ledger=world.ledger)).sale_options(ItemRef(kind="card", key="1/german-in-file"), quantity=1, amount="15.00", costs=None,
                                                            currency="EUR", fx_rate=None, date="2026-10-05", collection=file)
    assert [(one.available, one.cost, one.result) for one in offered.choices] == [(2, 1000, 500)] and len(offered.stacks) == 1


def test_a_sale_that_is_edited_keeps_its_purchase_after_the_catalog_was_loaded_again(world, lines):  # noqa: F811
    """The window sends the id alone and names no collection."""
    buy(world, GERMAN)
    sale = world.ledger.record(tx("sell", {"item": GERMAN_IN_FILE.item(), "quantity": 1, "amount": "15.00"}, date="2026-10-05")).result["id"]
    alone = ItemRef(kind="card", key="1/german-in-file")
    for _ in range(2):
        offered = MoneyEntries(SimpleNamespace(ledger=world.ledger)).sale_options(
            alone, quantity=1, amount="15.00", costs=None, currency="EUR", fx_rate=None, date="2026-10-05", without=sale)
        assert [(one.available, one.cost) for one in offered.choices] == [(2, 1000)]
        assert len(world.ledger.lots(kind="card", key="1/german-in-file")) == 1
        lines("listed", MAIN)


def test_an_id_that_only_a_collection_has_finds_its_purchase(world, monkeypatch):  # noqa: F811
    buy(world, GERMAN)
    put(world, (GERMAN_IN_FILE, 2))
    monkeypatch.setattr(operations, "operations", SimpleNamespace(store=world.store))
    offered = MoneyEntries(SimpleNamespace(ledger=world.ledger)).sale_options(
        ItemRef(kind="card", key="1/german-in-file"), quantity=1, amount=None, costs=None, currency="EUR", fx_rate=None, date="2026-10-05")
    assert [one.available for one in offered.choices] == [2]


def test_a_deleted_sale_can_come_back_after_the_catalog_changed(world, lines):  # noqa: F811
    unnamed = ItemRef(kind="card", key="1/unnamed", info={"set_code": "TST-EN001", "rarity": "Ultra Rare"})
    buy(world, LISTED)
    sale = world.ledger.record(tx("sell", {"item": unnamed, "quantity": 1, "amount": "9.00"}, date="2026-10-05")).result["id"]
    gone = world.ledger.void(sale)
    lines("alternative", OTHER)
    assert world.ledger.blocks_undo(gone.operation_id) is None
    world.ledger.undo(gone.operation_id)
    assert sum(lot.used for lot in world.ledger.book().lots.values()) == 1


def test_two_files_with_the_same_cards_under_two_ids_are_named(world):  # noqa: F811
    put(world, (GERMAN, 2))
    put(world, (GERMAN_IN_FILE, 2), file="second.json")
    [same] = copies(world)[0].overlaps
    assert (same.stacks, same.copies) == (1, 2)


@pytest.mark.parametrize("asked", [(1, 2), (2, 1), (3,)])
def test_a_sale_takes_a_printing_that_the_file_has_under_two_ids(world, tmp_path, asked):  # noqa: F811
    buy(world, LISTED, 3, "30.00")
    put(world, (IN_FILE, 2), (LISTED, 1))
    chosen = [StackChoice(line=0, quantity=count, condition="Near Mint", language="EN", first_edition=False) for count in asked]
    SaleService(Operations(str(tmp_path / "operations"), ledger=world.ledger, store=world.store)).record(
        tx("sell", {"item": LISTED.item(), "quantity": 3, "amount": "45.00"}, date="2026-10-05"), ApplyTo(collection="main.json", entries=chosen))
    assert not world.store.load_collection("main.json").cards


def test_a_sale_cannot_name_the_purchase_of_another_printing(world):  # noqa: F811
    done = buy(world, GERMAN)
    with pytest.raises(ValueError, match="different item"):
        world.ledger.record(tx("sell", {"item": LISTED.item(), "quantity": 1, "amount": "9.00", "sources": [
            {"lot": f"{done.result['id']}:1", "quantity": 1}]}, date="2026-10-05"))


def test_the_book_still_adds_up_when_the_catalog_changes(world, lines):  # noqa: F811
    buy(world, LISTED)
    unnamed = ItemRef(kind="card", key="1/unnamed", info={"set_code": "TST-EN001", "rarity": "Ultra Rare"})
    world.ledger.record(tx("sell", {"item": unnamed, "quantity": 1, "amount": "9.00"}, date="2026-10-05"))
    lines("alternative", OTHER)  # now nobody could say that the two were the same
    buy(world, LISTED, 1, "9.00")
    assert sum(lot.used for lot in world.ledger.book().lots.values()) == 1


def test_a_purchase_cannot_become_another_printing_under_its_sale(world):  # noqa: F811
    done = buy(world, LISTED)
    world.ledger.record(tx("sell", {"item": IN_FILE.item(), "quantity": 1, "amount": "9.00"}, date="2026-10-05"))
    with pytest.raises(ValueError, match="different item"):
        world.ledger.update(done.result["id"], tx("buy", {"id": "1", "item": GERMAN.item(), "quantity": 2, "amount": "20.00"}, date="2026-10-03"))


def test_a_corrected_card_takes_its_purchase_along(world):  # noqa: F811
    buy(world, GERMAN)
    put(world, (GERMAN_IN_FILE, 2))
    done = follow(world.ledger, world.store, "main.json", [Correction(
        card_id=1, name="Azure Dragon", old_id=GERMAN_IN_FILE.variant_id, new_id="listed", set_code="TST-EN001", rarity="Ultra Rare", image_id=MAIN, copies=2,
        condition="Near Mint", first_edition=False, old_language="EN", language="EN")])
    done("key")
    assert {lot.item.key for lot in world.ledger.book().lots.values() if lot.on_hand} == {"1/listed"}


def test_without_the_catalog_only_equal_ids_are_the_same():
    unknown = ItemRef(kind="card", key="2/a", info={"set_code": "TST-EN002", "rarity": "Rare"})
    assert not unknown.same_item(unknown.model_copy(update={"key": "2/b"})) and unknown.same_item(unknown.model_copy(update={"info": {}}))
