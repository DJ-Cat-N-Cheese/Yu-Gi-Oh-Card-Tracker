"""``POST /collections/merge``: a new collection from two, which stay as they are."""

from datetime import datetime, timedelta, timezone

import pytest

from src.api import common
from src.core import audit as audit_module
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.core.persistence import PersistenceManager
from src.services.collection_merges import CollectionMerges
from src.services.importers.merger import CollectionMerger
from src.services.purchases_service import PurchaseItem, PurchaseOrderInput, PurchasesService
from tests.api_coverage_helpers import client, env, history  # noqa: F401
from tests.ledger_helpers import card, collection_with, world  # noqa: F401
from tests.test_card_scans import change, entry, move, picture, start, store  # noqa: F401
from tests.test_ledger_results import _apart, _notes, _split, results  # noqa: F401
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

    def step(merge_id, what, status=200):
        answer = client.post(f"/api/v1/collections/merges/{merge_id}/{what}", json={}, headers=WEB)
        assert answer.status_code == status, answer.text
        return answer.json()

    merge.store, merge.step, merge.client = store, step, client
    return merge


def _stacks(collection):
    return [(e.storage_location, e.quantity, e.purchase_price) for c in collection.cards for v in c.variants for e in v.entries]


def test_a_merge_after_clock_rollback_still_follows_an_earlier_copy(api, monkeypatch):
    stamp = datetime(2030, 5, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(audit_module, "_utc_now", lambda: stamp)
    before = audit_module.audit.record("collection", "One.json", "update")["timestamp"]
    stamp -= timedelta(days=35)
    merge_id = api().json()["merge_id"]
    audit_module.audit.set_directory(audit_module.audit.directory)  # restart before deleting the old files
    audit_module.audit.recover()
    api.step(merge_id, "delete-sources")
    way = CollectionMerges(api.store).way("One.json", before)
    assert [leg.names.every() for leg in way] == [{"One.json"}, {"Both.json"}]


def test_a_storage_of_the_same_name_gets_a_new_one_and_both_collections_stay(api):
    before = [api.store.load_collection(name).model_dump() for name in ("One.json", "Two.json")]
    answer = api()
    assert (answer.json()["file"], answer.json()["copies"]) == ("Both.json", 4)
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


def test_a_new_collection_can_get_the_storages_of_another_one_without_its_cards(api):
    binder = StorageDefinition(name="Binder", type="Binder", layout_type="binder", pages=4, rows=3, cols=3, description="Rares")
    box = StorageDefinition(name="Long box", layout_type="box", dividers=["A", "B"])
    old = StorageDefinition(name="Old display", type="Sealed Product")
    source = _collection("Boxes", 2, 1.0, "")
    source.storage_definitions = [binder, box, old]
    api.store.create_collection(source, "Boxes.json")

    def create(status=201, **body):
        answer = api.client.post("/api/v1/collections", json=body, headers=WEB)
        assert answer.status_code == status, answer.text
        return answer.json()

    create(name="New", storages_from="Boxes.json")
    made = api.store.load_collection("New.json")
    assert made.storage_definitions == [binder, box] and made.cards == []
    assert api.store.load_collection("Boxes.json").storage_definitions == [binder, box, old]
    create(name="Plain")
    assert api.store.load_collection("Plain.json").storage_definitions == []
    create(404, name="Other", storages_from="Gone.json")
    with open(f"{api.store.data_dir}/Damaged.json", "w", encoding="utf-8") as file:
        file.write("{half")
    create(422, name="Other", storages_from="Damaged.json")
    create(409, name="new", storages_from="Boxes.json")
    assert not [name for name in api.store.list_collections() if name.startswith("Other")]


def _files(api):
    return sorted(api.store.list_collections())


def _bytes(api, name):
    with open(f"{api.store.data_dir}/{name}", "rb") as file:
        return file.read()


def test_the_two_old_ones_go_and_come_back_byte_for_byte(api):
    before = [_bytes(api, name) for name in ("One.json", "Two.json")]
    merge_id = api().json()["merge_id"]
    assert sorted(api.step(merge_id, "delete-sources")["files"]) == ["One.json", "Two.json"]
    assert _files(api) == ["Both.json"]
    refused = api.step(merge_id, "undo", 409)
    assert refused["code"] == "conflict" and _files(api) == ["Both.json"]  # else every copy would be lost
    api.step(merge_id, "restore-sources")
    assert [_bytes(api, name) for name in ("One.json", "Two.json")] == before
    assert "already" in api.step(merge_id, "restore-sources", 409)["detail"]
    api.step(merge_id, "undo")
    assert _files(api) == ["One.json", "Two.json"]


def test_merges_whose_old_ones_still_count_are_listed(api):
    merge_id = api().json()["merge_id"]

    def listed():
        return [(one["merge_id"], one["file"], sorted(one["left"]), one["changed"]) for one in api.client.get("/api/v1/collections/merges").json()["merges"]]

    assert listed() == [(merge_id, "Both.json", ["One.json", "Two.json"], [])]
    api.store.update_collection("Two.json", lambda c: setattr(c.cards[0].variants[0].entries[0], "quantity", 5) or True)
    assert listed()[0][3] == ["Two.json"]
    api.store.delete_collection("Two.json")
    assert listed() == [(merge_id, "Both.json", ["One.json"], [])]
    api.step(merge_id, "delete-sources")
    assert listed() == []


def test_nothing_is_deleted_if_an_old_one_was_changed_since(api):
    merge_id = api().json()["merge_id"]
    api.store.update_collection("Two.json", lambda c: setattr(c.cards[0].variants[0].entries[0], "quantity", 9) or True)
    assert "Two was changed" in api.step(merge_id, "delete-sources", 409)["detail"]
    assert _files(api) == ["Both.json", "One.json", "Two.json"]


def test_a_new_collection_with_the_old_name_is_not_overwritten(api):
    merge_id = api().json()["merge_id"]
    api.step(merge_id, "delete-sources")
    api.store.create_collection(_collection("One", 7, 1.0, "new"), "One.json")
    assert "One" in api.step(merge_id, "restore-sources", 409)["detail"]
    assert _files(api) == ["Both.json", "One.json"] and _stacks(api.store.load_collection("One.json")) == [("Box", 7, 1.0)]


def test_if_the_second_cannot_be_deleted_the_first_comes_back(api, monkeypatch):
    merge_id = api().json()["merge_id"]
    delete = api.store.delete_collection

    def failing(name, *more):
        if name == "Two.json":
            raise OSError("disk")
        delete(name, *more)
    monkeypatch.setattr(api.store, "delete_collection", failing)
    with pytest.raises(OSError):
        CollectionMerges(api.store).delete_sources(merge_id)
    assert _files(api) == ["Both.json", "One.json", "Two.json"]


def test_undo_of_a_merge_refuses_after_a_change_and_follows_a_new_name(api):
    merge_id = api().json()["merge_id"]
    api.store.rename_collection("Both.json", "All.json")
    api.store.update_collection("All.json", lambda c: setattr(c.cards[0].variants[0].entries[0], "quantity", 5) or True)
    assert "changed since" in api.step(merge_id, "undo", 409)["detail"]
    api.step(merge_id, "delete-sources")
    assert _files(api) == ["All.json"]
    assert api.step("0" * 32, "undo", 404)["code"] == "not_found"


# --------------------------------------------------------------------------- scans


@pytest.fixture
def scanned(store, start, env):  # noqa: F811
    """A scan of each copy; both files have a stack in "Box", and the second one also in "Shelf"."""
    [first] = start(entry(1), file="First.json")
    second = start(entry(2), entry(1, "Shelf"), file="Second.json")
    scans = [store.add(picture(), 1, link={"file": file, "key": key})
             for file, key in (("First.json", first), *(("Second.json", key) for key in second))]

    def merge(client, first="First.json", second="Second.json", name="Both", same_storage="rename"):  # noqa: F811
        answer = client.post("/api/v1/collections/merge", json={"first": first, "second": second, "name": name, "same_storage": same_storage})
        assert answer.status_code == 201, answer.text
        return answer.json()["merge_id"]
    return scans, merge


def _links(store, scans):  # noqa: F811
    return [(link and (link["file"], link["key"].split("|")[5], bool(link["gone_at"]))) for link in (store.get(scan["scan_id"])["link"] for scan in scans)]


HOME = [("First.json", "Box", False), ("Second.json", "Box", False), ("Second.json", "Shelf", False)]


@pytest.mark.parametrize("same_storage, second", [("rename", "Box (Second.json)"), ("first", "Box")])
def test_scans_go_with_their_copies_and_come_back(client, store, scanned, env, same_storage, second):  # noqa: F811
    scans, merge = scanned
    merge_id = merge(client, same_storage=same_storage)
    assert _links(store, scans) == HOME  # while the old ones are there
    there = [("Both.json", "Box", False), ("Both.json", second, False), ("Both.json", second.replace("Box", "Shelf"), False)]
    for _ in range(2):  # also the second time
        assert client.post(f"/api/v1/collections/merges/{merge_id}/delete-sources").status_code == 200
        assert _links(store, scans) == there
        assert client.post(f"/api/v1/collections/merges/{merge_id}/restore-sources").status_code == 200
        assert _links(store, scans) == HOME
    change(env.pm, move(1, "Shelf", "Binder"), "Second.json")
    assert _links(store, scans)[2] == ("Second.json", "Binder", False)  # they follow their copies as before


def test_scans_follow_the_merged_collection_from_then_on(client, store, scanned, env):  # noqa: F811
    scans, merge = scanned
    merge(client, same_storage="first")
    for name in ("First.json", "Second.json"):  # one by one, as every collection is deleted
        assert client.delete(f"/api/v1/collections/{name}").status_code == 200
    assert _links(store, scans)[0] == ("Both.json", "Box", False) and _links(store, scans)[2] == ("Both.json", "Shelf", False)
    change(env.pm, move(1, "Shelf", "Box"), "Both.json")
    assert _links(store, scans)[2] == ("Both.json", "Box", False)
    env.pm.rename_collection("Both.json", "All.json")
    assert {link[0] for link in _links(store, scans)} == {"All.json"}


def test_a_copy_that_was_moved_after_the_merge_is_found_if_it_is_the_only_one(client, store, scanned, start, env):  # noqa: F811
    scans, merge = scanned
    start(entry(1, "Binder", condition="Played"), file="Third.json")
    merge(client, second="Third.json")
    change(env.pm, move(1), "Both.json")
    assert client.delete("/api/v1/collections/First.json").status_code == 200
    assert _links(store, scans)[0] == ("Both.json", "Shelf", False)


def test_a_merged_collection_can_be_merged_again(client, store, scanned, start):  # noqa: F811
    scans, merge = scanned
    start(entry(1, "Binder"), file="Third.json")
    merge(client)
    merge(client, "Both.json", "Third.json", "All")
    for name in ("Both.json", "First.json", "Second.json"):
        assert client.delete(f"/api/v1/collections/{name}").status_code == 200
    assert {(link[0], link[2]) for link in _links(store, scans)} == {("All.json", False)}


def test_a_scan_is_unclear_and_not_sold_if_nobody_knows_the_stack(client, store, scanned, env):  # noqa: F811
    scans, merge = scanned
    merge(client, same_storage="first")
    change(env.pm, move(1, "Shelf", "Binder"), "Second.json")
    assert client.delete("/api/v1/collections/Second.json").status_code == 200
    assert _links(store, scans)[2] is None


def test_without_a_merge_a_deleted_collection_takes_its_copies_with_it(client, store, scanned):  # noqa: F811
    scans, merge = scanned
    merge_id = merge(client)
    assert client.post(f"/api/v1/collections/merges/{merge_id}/undo").status_code == 200
    assert client.delete("/api/v1/collections/First.json").status_code == 200
    assert _links(store, scans)[0] == ("First.json", "Box", True)


# --------------------------------------------------------------------------- purchases


def test_purchases_follow_the_copies_and_come_back(world, results, monkeypatch):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    service = PurchasesService(str(world.path) + "-purchases", world.ledger)
    for file, price in (("a.json", 1.0), ("b.json", 90.0), ("c.json", 50.0)):
        collection_with(world, {card(1): 1}, file)
        service.create_order(PurchaseOrderInput(order_date="2026-10-03", items=[PurchaseItem(
            card_id=1001, variant_id=card(1).variant_id, card_name="Test Card 1", set_code="TDE-EN001", rarity="Common", unit_price=price, collection=file)]))
    _apart(world)
    apart, whole = _split(results, "a.json", "b.json", "c.json"), results.results().totals.money
    assert apart == [(100, 4900), (9000, -4000), (5000, 0)]
    moved = ({}, {})
    merged = CollectionMerger.merge(*map(world.store.load_collection, ("a.json", "b.json")), moved=moved)
    world.store.create_collection(merged, "ab.json")
    merges = CollectionMerges(world.store)
    merge_id = merges.add("ab.json", dict(zip(("a.json", "b.json"), moved)))
    merges.delete_sources(merge_id)
    assert _split(results, "ab.json", "c.json") == [(9100, 900), (5000, 0)] and not _notes(results, "c.json")
    assert results.results().totals.money == whole
    merges.restore_sources(merge_id)
    merges.undo(merge_id)
    assert _split(results, "a.json", "b.json", "c.json") == apart and not _notes(results, "a.json")
    assert results.results().totals.money == whole


def test_scans_come_back_also_after_the_merged_collection_was_deleted(client, store, scanned):  # noqa: F811
    scans, merge = scanned
    merge_id = merge(client)
    assert client.post(f"/api/v1/collections/merges/{merge_id}/delete-sources").status_code == 200
    assert client.delete("/api/v1/collections/Both.json").status_code == 200
    assert all(link[2] for link in _links(store, scans))
    assert client.post(f"/api/v1/collections/merges/{merge_id}/restore-sources").status_code == 200
    assert _links(store, scans) == HOME


# --------------------------------------------------------------------------- a server that stops in the middle


class Stopped(BaseException):
    """Nothing after this point is run, as if the process had been killed."""


STEPS = ["_tell_scans", "remove", "_remember_collection_snapshot", "record", "deleted", "back", "_atomic_write_text"]


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("nth", [1, 2])
@pytest.mark.parametrize("place", STEPS)
@pytest.mark.parametrize("what", ["delete-sources", "restore-sources"])
def test_a_step_can_be_repeated_wherever_the_server_stopped(client, store, scanned, env, monkeypatch, what, place, nth, after):  # noqa: F811
    from src.core import audit_snapshots, persistence

    scans, merge = scanned
    merge_id, url = merge(client), "/api/v1/collections/merges"
    before = {name: _content(env, name) for name in env.pm.list_collections()}
    assert client.post(f"{url}/{merge_id}/delete-sources").status_code == 200
    away = _links(store, scans)
    if what == "delete-sources":
        assert client.post(f"{url}/{merge_id}/restore-sources").status_code == 200
        assert _links(store, scans) == HOME
    owner, name = {"remove": (persistence.os, "remove"), "record": (audit_snapshots, "record_collection_change"),
                   "deleted": (CollectionMerges, "deleted"), "back": (CollectionMerges, "back")}.get(place, (type(env.pm), place))
    real, seen = getattr(owner, name), []

    def stop(*args, **more):
        if place != "remove" or str(args[0]).endswith(("First.json", "Second.json")):
            seen.append(args)
        if len(seen) != nth:
            return real(*args, **more)
        if after:
            real(*args, **more)
        raise Stopped

    merges = CollectionMerges(env.pm)
    step = merges.delete_sources if what == "delete-sources" else merges.restore_sources
    with monkeypatch.context() as patch:
        patch.setattr(owner, name, stop if name in ("remove", "record_collection_change") else (lambda self, *args, **more: stop(self, *args, **more)))
        patch.setattr(CollectionMerges, "restore_sources", merges.restore_sources.__func__ if what != "delete-sources" else _killed)
        try:
            step(merge_id)
        except Stopped:
            pass
    from src.services import card_scans
    card_scans._links_checked.clear()  # as after a start
    _links(store, scans)
    answer = client.post(f"{url}/{merge_id}/{what}")
    assert answer.status_code == 200 or "already" in answer.text, answer.text
    if what == "delete-sources":
        assert env.pm.list_collections() == ["Both.json"] and _links(store, scans) == away
        assert client.post(f"{url}/{merge_id}/restore-sources").status_code == 200
    assert {name: _content(env, name) for name in env.pm.list_collections()} == before
    assert _links(store, scans) == HOME
    assert client.post(f"{url}/{merge_id}/undo").status_code == 200


def _killed(*_):
    raise Stopped


def _content(env, name):  # noqa: F811
    with open(f"{env.pm.data_dir}/{name}", "rb") as file:
        return file.read()


@pytest.mark.parametrize("step", ["undo", "restore-sources"])
def test_giving_up_after_a_stop_before_the_deletion_takes_the_scans_back(client, store, scanned, env, monkeypatch, step):  # noqa: F811
    scans, merge = scanned
    merge_id = merge(client)
    with monkeypatch.context() as patch:
        patch.setattr("src.core.persistence.os.remove", _killed)
        patch.setattr(CollectionMerges, "restore_sources", _killed)
        with pytest.raises(Stopped):
            CollectionMerges(env.pm).delete_sources(merge_id)
    _links(store, scans)
    client.post(f"/api/v1/collections/merges/{merge_id}/{step}")
    assert _links(store, scans) == HOME
    assert sorted(env.pm.list_collections())[-2:] == ["First.json", "Second.json"]
