"""``POST /collections/merge``: a new collection from two, which stay as they are."""

import pytest

from src.api import common
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.core.persistence import PersistenceManager
from tests.web_helpers import WEB, server  # noqa: F401


def _collection(name, quantity, price, box):
    entry = CollectionEntry(quantity=quantity, storage_location="Box", purchase_price=price)
    variant = CollectionVariant(variant_id="v1", set_code="AAA-EN001", rarity="Rare", entries=[entry])
    return Collection(name=name, cards=[CollectionCard(card_id=1, name="Test Dragon", variants=[variant])],
                      storage_definitions=[StorageDefinition(name="Box", type="Box", description=box)])


@pytest.fixture
def api(server, tmp_path, monkeypatch):  # noqa: F811
    store = PersistenceManager(str(tmp_path / "collections"))
    monkeypatch.setattr(common, "persistence_manager", lambda: store)
    store.create_collection(_collection("One", 1, 4.0, "first"), "One.json")
    store.create_collection(_collection("Two", 3, 8.0, "second"), "Two.json")
    client = server.browser()

    def merge(status=201, **body):
        answer = client.post("/api/v1/collections/merge", json={"first": "One.json", "second": "Two.json", "name": "Both", **body}, headers=WEB)
        assert answer.status_code == status, answer.text
        return answer

    merge.store = store
    return merge


def _stacks(collection):
    return [(e.storage_location, e.quantity, e.purchase_price) for c in collection.cards for v in c.variants for e in v.entries]


def test_a_storage_of_the_same_name_gets_a_new_one_and_both_collections_stay(api):
    before = [api.store.load_collection(name).model_dump() for name in ("One.json", "Two.json")]
    answer = api()
    assert answer.json() == {"file": "Both.json", "copies": 4}
    both = api.store.load_collection("Both.json")
    assert answer.headers["ETag"] == f'"{api.store.collection_revision("Both.json")}"'
    assert _stacks(both) == [("Box", 1, 4.0), ("Box (Two)", 3, 8.0)]
    assert [api.store.load_collection(name).model_dump() for name in ("One.json", "Two.json")] == before


@pytest.mark.parametrize("storage, copies, box, price", [("first", "average", "first", 7.0), ("second", "first", "second", 4.0)])
def test_one_storage_and_one_stack(api, storage, copies, box, price):
    api(same_storage=storage, same_copies=copies)
    both = api.store.load_collection("Both.json")
    assert _stacks(both) == [("Box", 4, price)]
    assert [s.description for s in both.storage_definitions] == [box]


def test_what_cannot_be_merged_names_its_field(api):
    assert api(422, second="One.json").json()["field"] == "second"
    assert api(404, second="Gone.json").json()["field"] == "second"
    assert api(409, name="Two").json()["field"] == "name"
    assert sorted(api.store.list_collections()) == ["One.json", "Two.json"]
