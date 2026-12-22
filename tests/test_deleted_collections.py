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


def restore(client, deleted_id, status=200, **body):  # noqa: F811
    answer = client.post(f"{API}/deleted/{deleted_id}/restore", **({"json": body} if body else {}))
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


def test_two_names_are_the_same_where_a_mac_or_windows_says_so(client, scanned, env):  # noqa: F811
    from src.core.models import Collection

    for name, *others in (("Straße", "STRASSE", "strasse"), ("Caf\u00e9", "Cafe\u0301", "CAFE\u0301"), ("\u01f0", "J\u030c")):
        file = f"{name}.json"
        env.pm.create_collection(Collection(name=name, description="mine"), file)
        gone = delete(client, "Second.json")["deleted_id"] if "Second.json" in env.pm.list_collections() else None
        for other in others:
            assert client.post(API, json={"name": other}).status_code == 409
            assert client.post(f"{API}/First.json/rename", json={"new_name": other}).status_code == 409
            assert client.post(f"{API}/merge", json={"first": "First.json", "second": file, "name": other}).status_code == 409
            if gone:
                restore(client, gone, 409, name=other)
        assert env.pm.load_collection(file).description == "mine" and f"{others[0]}.json" not in env.pm.list_collections()
        assert client.post(f"{API}/{file}/rename", json={"new_name": others[0]}).status_code == 200  # its own name, written otherwise
        assert env.pm.load_collection(f"{others[0]}.json").description == "mine"


def test_a_new_file_never_takes_the_place_of_another(env, scanned, monkeypatch):  # noqa: F811
    """Also if the comparison of names misses something: the file system decides."""
    from src.core import persistence
    from src.core.models import Collection, Deck

    before = _text(env, "First.json")
    env.pm.save_deck(Deck(name="A", main=[1]), "A.ydk")
    monkeypatch.setattr(persistence, "_names_like", lambda *_: [])
    for without_links in (False, True):
        if without_links:
            monkeypatch.setattr(persistence.os, "link", _no_links)
        with pytest.raises(FileExistsError):
            env.pm.create_collection(Collection(name="x"), "First.json")
        with pytest.raises(FileExistsError):
            env.pm.rename_collection("Second.json", "First.json")
        env.pm.save_deck(Deck(name="B", main=[2]), "B.ydk")
        for change in (lambda: env.pm.rename_deck("B.ydk", "A.ydk"), lambda: env.pm.duplicate_deck("B.ydk", "A.ydk"),
                       lambda: env.pm.save_deck(Deck(name="A", main=[2]), "A.ydk", create=True)):
            with pytest.raises(FileExistsError):
                change()
    assert _text(env, "First.json") == before and "Second.json" in env.pm.list_collections()
    assert env.pm.load_deck("A.ydk").main == [1] and env.pm.load_deck("B.ydk").main == [2]
    env.pm.create_collection(Collection(name="New"), "New.json")
    assert env.pm.load_collection("New.json").name == "New"


def _no_links(*_):
    raise OSError("not here")


@pytest.mark.parametrize("name", ["CON", "nul", "com1.x", "a:b", "a?b", "a*b", "<a>", 'a"b', "a|b", "a\tb", "a\nb", "trail.", "\u00e4" * 120, "x" * 251, "a\x00b"])
def test_a_name_that_some_system_refuses_is_not_given(client, scanned, env, name):  # noqa: F811
    before = env.pm.list_collections()
    assert client.post(API, json={"name": name}).status_code in (400, 422)
    assert client.post(f"{API}/First.json/rename", json={"new_name": name}).status_code in (400, 422)
    assert env.pm.list_collections() == before


def test_an_old_file_keeps_such_a_name_and_can_get_a_better_one(client, scanned, env):  # noqa: F811
    with open(f"{env.pm.data_dir}/con.json", "w", encoding="utf-8") as file:
        file.write(_text(env, "First.json"))
    assert client.get(f"{API}/con.json").status_code == 200
    restore(client, delete(client, "con.json")["deleted_id"])
    assert client.post(f"{API}/con.json/rename", json={"new_name": "Con cards"}).status_code == 200


def test_the_list_and_a_new_name_for_one_whose_name_is_taken(client, store, scanned, env):  # noqa: F811
    scans, _ = scanned
    changelog_manager.log_change("Second.json", "ADD", {"card_id": 1}, 1)
    links, before, log = _links(store, scans), _text(env, "Second.json"), _log("Second.json")
    gone = delete(client, "Second.json")["deleted_id"]
    assert client.post(API, json={"name": "Second"}).status_code == 201
    first = client.get(f"{API}/deleted").json()["collections"][0]
    assert (first["deleted_id"], first["file"], first["copies"], first["taken"]) == (gone, "Second.json", 3, True)
    restore(client, gone, 409)
    assert restore(client, gone, name="Second again")["files"] == ["Second again.json"]
    assert (_text(env, "Second again.json"), _log("Second again.json"), _log("Second.json")) == (before, log, None)
    assert _links(store, scans) == [("Second again.json", *link[1:]) if link[0] == "Second.json" else link for link in links]
    assert client.get(f"{API}/deleted").json()["collections"] == []
    change(env.pm, move(1, "Shelf", "Binder"), "Second again.json")
    assert not any(link[2] for link in _links(store, scans))  # they follow on under the new name


def test_the_links_of_a_deleted_one_do_not_go_with_another_of_its_name(client, store, scanned, env):  # noqa: F811
    links = _links(store, scanned[0])
    gone = delete(client, "Second.json")["deleted_id"]
    assert client.post(API, json={"name": "Second"}).status_code == 201
    assert client.post(f"{API}/Second.json/rename", json={"new_name": "Other"}).status_code == 200
    restore(client, gone)
    assert _links(store, scanned[0]) == links


def test_what_was_paid_goes_along_to_a_new_name_while_another_has_the_old_one(world, results):  # noqa: F811
    world.prices.cents = {"1001": 5000}
    service = PurchasesService(str(world.path) + "-purchases", world.ledger)
    collection_with(world, {card(1): 1}, "a.json")
    service.create_order(PurchaseOrderInput(order_date="2026-10-03", items=[PurchaseItem(
        card_id=1001, variant_id=card(1).variant_id, card_name="Test Card 1", set_code="TDE-EN001", rarity="Common", unit_price=1.0, collection="a.json")]))
    _apart(world)
    before, deleted = _split(results, "a.json"), DeletedCollections(world.store)
    gone = deleted.delete("a.json")
    collection_with(world, {card(1): 1}, "a.json")
    deleted.restore(gone.id, "b.json")
    assert _split(results, "b.json") == before
    assert _split(results, "a.json") != before  # these copies are others


def test_the_value_of_each_deleted_one_comes_back_to_it(tmp_path):
    from types import SimpleNamespace

    from src.services.collection_values import CollectionTotals, write_json

    totals = CollectionTotals(SimpleNamespace(archive=SimpleNamespace(directory=str(tmp_path))), lambda: None)
    days = {}
    for number in (1, 2):
        document = totals._document()
        document["collections"]["a.json"] = days[number] = {f"2026-12-0{number}": {"cents": number}}
        write_json(totals.path, document)
        totals.close("a.json", f"change-{number}")
    totals.reopen("a.json", "b.json", "change-1")
    totals.reopen("a.json", "a.json", "change-2")
    assert (totals.history("b.json"), totals.history("a.json")) == (days[1], days[2])


def test_a_start_completes_what_was_cut_off(client, store, scanned, env, monkeypatch):  # noqa: F811
    """The server can stop after any single write; the next start judges by the files that are there."""
    from src.services import card_scans

    scans, _ = scanned
    links, before = _links(store, scans), _text(env, "Second.json")
    kept, seen = DeletedCollections(env.pm), set()
    for number in range(1, 60):
        for step in ("delete", "restore"):
            gone = kept.delete("Second.json").id if step == "restore" else None
            with monkeypatch.context() as patch:
                stops = _stop_after(patch, number)
                try:
                    kept.restore(gone) if gone else kept.delete("Second.json")
                except KeyboardInterrupt:
                    pass
            card_scans._links_checked.clear()
            if stops[0] >= number:
                seen.add((step, number))
            kept.finish()
            there = "Second.json" in env.pm.list_collections()
            assert there or len(kept.list()) == 1, (step, number)
            if not there:
                assert [link[2] for link in _links(store, scans)] == [False, True, True], (step, number)
                kept.restore(kept.list()[0].id)
            assert (_text(env, "Second.json"), _links(store, scans)) == (before, links), (step, number)
            assert kept.list() == [], (step, number)
        if not any(seen_number == number for _, seen_number in seen):
            break
    assert len(seen) > 10


def _stop_after(patch, number):
    """Every change of a file counts; after this many the server is gone, and nothing it still tries has an effect."""
    import os

    from src.core.audit import audit
    from src.services import scan_journal

    done = [0]
    for name in ("replace", "link", "remove"):
        def step(*args, real=getattr(os, name), **more):
            if done[0] >= number:
                raise KeyboardInterrupt
            if not str(args[0]).endswith(".lock"):
                done[0] += 1
            return real(*args, **more)
        patch.setattr(os, name, step)
    for place, name in ((scan_journal, "_note"), (audit, "record")):
        def note(*args, real=getattr(place, name), **more):
            if done[0] >= number:
                raise KeyboardInterrupt
            done[0] += 1
            return real(*args, **more)
        patch.setattr(place, name, note)
    return done


def test_several_deleted_in_one_second_stand_in_their_order(env):  # noqa: F811
    from src.core.models import Collection
    deleted = DeletedCollections(env.pm)
    names = [f"Fast {number}.json" for number in range(8)]
    for name in names:
        env.pm.save_collection(Collection(name=name[:-5], cards=[]), name)
    ids = [deleted.delete(name).id for name in names]
    assert [one.file for one in deleted.list()][:8] == names[::-1]
    old = f"{ids[0][:14]}-{'f' * 32}"  # as an earlier version wrote it: before those of the same second
    with open(deleted._path(ids[0]), encoding="utf-8") as file:
        text = file.read()
    with open(deleted._path(old), "w", encoding="utf-8") as file:
        file.write(text.replace(ids[0], old).replace("Fast 0.json", "Old.json"))
    assert [one.file for one in deleted.list()][7:9] == ["Fast 0.json", "Old.json"]
    assert deleted.restore(old) == "Old.json"
