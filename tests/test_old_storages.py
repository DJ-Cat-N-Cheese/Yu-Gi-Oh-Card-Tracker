"""Storages of the old type "Sealed Product" become products. Names and prices are invented."""

import pytest

from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.services import operations as operations_module
from src.services.results_service import ResultsService
from src.services.sealed import old_storages
from src.services.sealed.old_storages import Conversion
from tests.ledger_helpers import world  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401

DISPLAY = StorageDefinition(name="Test Defenders Display", type="Sealed Product", set_code="TDE", description="Shelf 2")


@pytest.fixture
def old(world):  # noqa: F811
    card = CollectionCard(card_id=1, name="Test Dragon", variants=[CollectionVariant(
        variant_id="v1", set_code="TDE-EN001", rarity="Rare", entries=[CollectionEntry(quantity=2, storage_location="Opened tin")])])
    world.store.save_collection(Collection(name="main", cards=[card], storage_definitions=[
        StorageDefinition(name="Box"), DISPLAY, StorageDefinition(name="Opened tin", type="Sealed Product"),
        StorageDefinition(name="Binder", type="Binder")]), "main.json")
    return lambda: [(s.name, s.type) for s in world.store.load_collection("main.json").storage_definitions]


BEFORE = [("Box", "Box"), ("Test Defenders Display", "Sealed Product"), ("Opened tin", "Sealed Product"), ("Binder", "Binder")]


def body(storage="Test Defenders Display", **more):
    return {"collection": "main.json", "storage": storage, "quantity": 2, "new_product": {"name": storage, "type": "booster_box"}, **more}


def test_only_the_old_type_is_offered_and_looking_changes_nothing(world, old, api):  # noqa: F811
    display, tin = ok(api("GET", "/sealed/old-storages", scope="read"))["storages"]
    assert (display["storage"], display["proposal"]["type"], display["proposal"]["set_codes"], display["cards"]) == (DISPLAY.name, "booster_box", ["TDE"], 0)
    assert (tin["proposal"]["type"], tin["cards"], tin["product_id"]) == ("tin", 2, None)
    assert old() == BEFORE and not world.ledger.book().lots


def test_converting_and_undoing_an_empty_storage(world, old, api):  # noqa: F811
    done = ok(api("POST", "/sealed/old-storages/convert", body(total="90.00", date="2026-11-02"), key="k"), 201)
    assert old() == [BEFORE[0], *BEFORE[2:]] and done["product"]["stock"]["sealed"] == 2 and not done["warnings"]
    assert ok(api("POST", "/sealed/old-storages/convert", body(total="90.00", date="2026-11-02"), key="k"), 201)["replayed"]
    assert api("POST", "/sealed/old-storages/convert", body()).status_code == 404
    [entry] = [e for e in ok(api("GET", "/undo?scope=ledger"))["operations"] if e["id"] == done["operation_id"]]
    assert entry["possible"] and entry["affects"] == ["collection", "ledger"]
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert old() == BEFORE and not world.ledger.book().lots
    assert world.store.load_collection("main.json").storage_definitions[1] == DISPLAY


def test_a_storage_with_cards_stays_as_a_box(world, old, api):  # noqa: F811
    done = ok(api("POST", "/sealed/old-storages/convert", body("Opened tin")), 201)
    assert old()[2] == ("Opened tin", "Box") and "2 cards lie" in done["warnings"][0]
    assert done["product"]["stock"]["unknown_cost_copies"] == 2  # no price given: unknown, not free
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert old() == BEFORE


def test_existing_product_and_what_is_refused(world, old, api):  # noqa: F811
    product = world.product(name=DISPLAY.name)
    assert ok(api("GET", "/sealed/old-storages", scope="read"))["storages"][0]["product_id"] == product
    again = api("POST", "/sealed/old-storages/convert", body())
    assert again.status_code == 409 and "already exists" in again.text
    assert api("POST", "/sealed/old-storages/convert", body("Box")).status_code == 409
    assert api("POST", "/sealed/old-storages/convert", body(product_id=product)).status_code == 422
    assert api("POST", "/sealed/old-storages/convert", body(), scope="read").status_code == 403
    assert old() == BEFORE and not world.ledger.book().lots
    ok(api("POST", "/sealed/old-storages/convert", {**body(product_id=product), "new_product": None}), 201)
    assert world.ledger.book().lots and len(old()) == 3


def test_undo_refuses_when_the_storage_was_changed_since(world, old, api):  # noqa: F811
    done = ok(api("POST", "/sealed/old-storages/convert", body("Opened tin")), 201)
    collection = world.store.load_collection("main.json")
    collection.storage_definitions[2].description = "changed by hand"
    world.store.save_collection(collection, "main.json")
    refused = api("POST", "/undo", {"operation_id": done["operation_id"]})
    assert refused.status_code == 409 and "changed since" in refused.text and world.ledger.book().lots


@pytest.mark.parametrize("storage", ["Test Defenders Display", "Opened tin"])
def test_interrupted_after_the_ledger_it_is_finished_later(world, old, monkeypatch, storage):  # noqa: F811
    monkeypatch.setattr(operations_module, "RETRY_SECONDS", 3600.0)
    real = world.store.save_collection

    def broken(collection, filename, before_replace=None, **more):
        if before_replace:
            before_replace(None)
        raise SystemExit("stopped")

    monkeypatch.setattr(world.store, "save_collection", broken)
    monkeypatch.setattr(world.operations, "_settle", lambda record, exc: (_ for _ in ()).throw(exc))  # nothing runs after a crash
    with pytest.raises(SystemExit):
        old_storages.convert(Conversion(**body(storage)))
    monkeypatch.undo()
    monkeypatch.setattr(operations_module, "RETRY_SECONDS", 3600.0)
    assert old() == BEFORE and world.store.save_collection == real
    fresh = operations_module.Operations(world.operations.directory, ledger=world.ledger, store=world.store, changelog=world.operations.changelog)
    assert fresh.recover() == 0
    assert (storage, "Sealed Product") not in old() and world.ledger.book().lots


def test_the_description_stays_with_the_entry_and_two_of_one_name_are_refused(world, old, api):  # noqa: F811
    done = ok(api("POST", "/sealed/old-storages/convert", body()), 201)
    [entry] = world.ledger.list()
    assert entry.note == "Shelf 2" and done["product"]["stock"]["known_cost"] is None
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    world.store.update_collection("main.json", lambda c: c.storage_definitions.append(DISPLAY.model_copy()) or True)
    refused = api("POST", "/sealed/old-storages/convert", body())
    assert refused.status_code == 409 and "2 storages called" in refused.text and not world.ledger.book().lots


def test_a_price_for_a_converted_storage_can_follow_later_in_euro(world, old, api):  # noqa: F811
    ok(api("POST", "/sealed/old-storages/convert", body(currency="USD")), 201)
    service = ResultsService(world.ledger, world.store)
    service.record_opening_amount("90.00", "2026-12-22")
    assert sum(lot.cost or 0 for lot in world.ledger.lots()) == 9000


def test_a_storage_is_kept_as_one_and_undo_brings_the_question_back(world, old, api):  # noqa: F811
    kept = ok(api("POST", "/sealed/old-storages/keep", {"collection": "main.json", "storage": "Opened tin"}, key="k"))
    assert old() == [*BEFORE[:2], ("Opened tin", "Box"), BEFORE[3]] and not world.products.stock()
    assert ok(api("POST", "/sealed/old-storages/keep", {"collection": "main.json", "storage": "Opened tin"}, key="k"))["replayed"]
    assert [s["storage"] for s in ok(api("GET", "/sealed/old-storages", scope="read"))["storages"]] == [DISPLAY.name]
    assert api("POST", "/sealed/old-storages/keep", {"collection": "main.json", "storage": "Opened tin"}).status_code == 409
    assert api("POST", "/sealed/old-storages/keep", {"collection": "main.json", "storage": "Nothing"}).status_code == 404
    ok(api("POST", "/undo", {"operation_id": kept["operation_id"]}))
    assert old() == BEFORE
