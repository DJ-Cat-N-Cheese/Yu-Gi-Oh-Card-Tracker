"""Deleting a whole collection, and Undo: everything that belongs to it goes along and comes back."""

import pytest

from src.core.changelog_manager import changelog_manager
from src.services.deleted_collections import KEEP, DeletedCollections
from src.services.purchases_service import PurchaseItem, PurchaseOrderInput, PurchasesService
from tests.api_coverage_helpers import client, env, history  # noqa: F401
from tests.ledger_helpers import card, collection_with, world  # noqa: F401
from tests.test_api_merge import HOME, _links, api, scanned  # noqa: F401
from tests.test_card_scans import change, entry, move, picture, start, store  # noqa: F401
from tests.test_ledger_results import _apart, _split, results  # noqa: F401
from tests.web_helpers import WEB, server  # noqa: F401

API = "/api/v1/collections"


@pytest.fixture(autouse=True)
def own_log(tmp_path, monkeypatch):
    monkeypatch.setattr(changelog_manager, "data_dir", str(tmp_path / "logs"))


def delete(client, name):  # noqa: F811
    answer = client.delete(f"{API}/{name}")
    assert answer.status_code == 200, answer.text
    return answer.json()


def restore(client, deleted_id, status=200):  # noqa: F811
    answer = client.post(f"{API}/deleted/{deleted_id}/restore")
    assert answer.status_code == status, answer.text
    return answer.json()


def test_the_file_its_scans_and_its_undo_come_back(client, store, scanned, env):  # noqa: F811
    scans, _ = scanned
    change(env.pm, move(1, "Shelf", "Binder"), "Second.json")
    changelog_manager.log_change("Second.json", "ADD", {"card_id": 1}, 1)
    links, before, log = _links(store, scans), _text(env, "Second.json"), _log("Second.json")
    gone = delete(client, "Second.json")
    assert gone["copies"] == 3 and "Second.json" not in env.pm.list_collections()
    assert [link[2] for link in _links(store, scans)] == [False, True, True]
    assert _log("Second.json") is None  # a new one of this name starts without the changes of this one
    assert restore(client, gone["deleted_id"])["files"] == ["Second.json"]
    assert (_links(store, scans), _text(env, "Second.json")) == (links, before)
    assert _log("Second.json") == log
    restore(client, gone["deleted_id"], 404)  # not twice


def _text(env, name):  # noqa: F811
    with open(f"{env.pm.data_dir}/{name}", encoding="utf-8") as file:
        return file.read()


def _log(name):
    try:
        with open(changelog_manager._get_filepath(name), encoding="utf-8") as file:
            return file.read()
    except FileNotFoundError:
        return None


def test_the_last_one_can_go_and_another_of_its_name_is_not_overwritten(client, store, scanned, env):  # noqa: F811
    ids = [delete(client, name)["deleted_id"] for name in env.pm.list_collections()]
    assert client.get(API).json()["collections"] == []
    assert client.get("/api/v1/home").status_code == 200
    first = next(one for one in ids if '"First.json"' in open(f"{DeletedCollections(env.pm).folder}/{one}.json").read())
    assert client.post(API, json={"name": "FIRST"}).status_code == 201
    assert "another collection called First" in restore(client, first, 409)["detail"]
    assert env.pm.load_collection("FIRST.json").cards == []
    assert client.post(f"{API}/FIRST.json/rename", json={"new_name": "New"}).status_code == 200
    restore(client, first)  # refusing did not lose it
    assert _links(store, scanned[0])[0] == HOME[0]


def test_a_wrong_id_and_a_changed_collection_change_nothing(client, scanned, env):  # noqa: F811
    for wrong in ("x", "0" * 32, "..%2F..%2Fconfig"):
        assert client.post(f"{API}/deleted/{wrong}/restore").status_code in (404, 405)
    answer = client.delete(f"{API}/First.json", headers={"If-Match": '"old"'})
    assert answer.status_code in (409, 412) and "First.json" in env.pm.list_collections()
    assert DeletedCollections(env.pm)._ids() == []
    assert client.delete(f"{API}/Nope.json").status_code == 404


def test_only_the_latest_are_kept(env):  # noqa: F811
    from src.core.models import Collection

    kept = DeletedCollections(env.pm)
    ids = []
    for _ in range(KEEP + 2):
        env.pm.create_collection(Collection(name="Short"), "Short.json")
        ids.append(kept.delete("Short.json").id)
    assert len(kept._ids()) == KEEP and set(kept._ids()) <= set(ids)


def test_sources_and_result_of_a_merge_come_back_one_by_one(client, store, scanned, env):  # noqa: F811
    scans, merge = scanned
    merge_id = merge(client)
    first = delete(client, "First.json")["deleted_id"]
    assert _links(store, scans)[0][0] == "Both.json"
    restore(client, first)
    assert _links(store, scans) == HOME
    both = delete(client, "Both.json")["deleted_id"]
    restore(client, both)
    assert client.post(f"{API}/merges/{merge_id}/undo").status_code == 200  # the record knows all three again
    assert sorted(env.pm.list_collections())[:2] == ["First.json", "Second.json"] and "Both.json" not in env.pm.list_collections()


def test_what_was_paid_follows_a_new_name_and_comes_back(world, results):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    service = PurchasesService(str(world.path) + "-purchases", world.ledger)
    collection_with(world, {card(1): 1}, "a.json")
    service.create_order(PurchaseOrderInput(order_date="2026-10-03", items=[PurchaseItem(
        card_id=1001, variant_id=card(1).variant_id, card_name="Test Card 1", set_code="TDE-EN001", rarity="Common", unit_price=1.0, collection="a.json")]))
    _apart(world)
    before = _split(results, "a.json")
    assert before == [(100, 4900)]
    world.store.rename_collection("a.json", "B.json")
    assert _split(results, "B.json") == before
    deleted = DeletedCollections(world.store)
    gone = deleted.delete("B.json")
    assert gone.copies == 1
    deleted.restore(gone.id)
    assert _split(results, "B.json") == before


def test_the_export_of_everything_can_be_imported_again(client, scanned):  # noqa: F811
    from src.services.importers.adapters import JsonBackupAdapter

    content, reader = client.get(f"{API}/Second.json").content, JsonBackupAdapter()
    assert reader.can_handle(content, "Second.json")
    read = reader.parse(content, "Second.json")
    assert (sum(record.quantity for record in read.records), read.failed_rows) == (3, [])


@pytest.mark.parametrize("after", [False, True])
def test_deleting_and_bringing_back_go_on_after_the_server_stopped(client, store, scanned, env, monkeypatch, after):  # noqa: F811
    from src.core import audit_snapshots
    from src.services import card_scans

    real, before = audit_snapshots.record_collection_change, _text(env, "Second.json")

    def stop(*args, **more):
        if after:
            real(*args, **more)
        raise KeyboardInterrupt

    def stopped(work, *args):
        with monkeypatch.context() as patch:
            patch.setattr(audit_snapshots, "record_collection_change", stop)
            with pytest.raises(KeyboardInterrupt):
                work(*args)
        card_scans._links_checked.clear()  # as after a start
        _links(store, scanned[0])

    stopped(DeletedCollections(env.pm).delete, "Second.json")
    gone = delete(client, "Second.json")
    assert gone["copies"] == 3 and len(DeletedCollections(env.pm)._ids()) == 1
    stopped(DeletedCollections(env.pm).restore, gone["deleted_id"])
    restore(client, gone["deleted_id"])
    assert _text(env, "Second.json") == before and _links(store, scanned[0]) == HOME
    assert client.delete(f"{API}/Nope.json").status_code == 404
