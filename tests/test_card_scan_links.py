"""Links of scans to copies: they move only if it is certain, and nothing they do holds up a save.

The names of the points are those of the review (`G1-R1-..`)."""

import json
import os
import threading
import time

import pytest

from src.api import common
from src.core import stack_origin
from src.core.audit import audit
from src.core.models import Collection, CollectionCard, CollectionVariant, StorageDefinition
from src.services import backup_service, card_scans as module, scan_journal
from src.services.card_scans import CardScans, ScanError
from src.services.collection_editor import CollectionEditor
from src.services.collection_operations import OperationError, Printing, edit_entry, move_entry
from src.services.undo_service import UndoService
from tests.api_coverage_helpers import CARDS, client, env, history  # noqa: F401
from tests.web_helpers import WEB, server  # noqa: F401
from tests.test_card_scans import (FILE, age, change, entry, key_of, later, match, move, old, picture, ref, rows, start,  # noqa: F401
                                   store, undo)

PRINTING = {"variant_id": "v", "set_code": "LOB-001", "rarity": "Ultra Rare", "language": "EN", "first_edition": False,
            "image_id": 1}
OTHER = {**PRINTING, "variant_id": "w", "set_code": "SDK-001", "rarity": "Common"}
API = "/api/v1"
BATCH = f"{API}/collections/{FILE}"


def at(place, **fields):
    return {"card_id": 1, "variant_id": "v", "condition": "Near Mint", "language": "EN", "first_edition": False,
            "storage_location": place, **fields}


def buy(quantity=1, place="Box", condition="Near Mint"):
    return lambda c: CollectionEditor.apply_change(
        c, CARDS[0], "LOB-001", "Ultra Rare", "EN", quantity, condition, False, image_id=1, variant_id="v", mode="ADD",
        storage_location=place)


@pytest.fixture
def scans(store, start):  # noqa: F811
    """A scan for each of these stacks."""
    def make(*entries):
        return [store.add(picture(), 1, link={"file": FILE, "key": key}) for key in start(*entries)]
    return make


def both_printings(pm):
    pm.save_collection(Collection(name="n", storage_definitions=[StorageDefinition(name=n) for n in ("Box", "Shelf")], cards=[
        CollectionCard(card_id=1, name="Blue-Eyes White Dragon", variants=[
            CollectionVariant(variant_id="v", set_code="LOB-001", rarity="Ultra Rare", image_id=1, entries=[entry(1)]),
            CollectionVariant(variant_id="w", set_code="SDK-001", rarity="Common", image_id=1, entries=[entry(1)])])]), FILE)
    return rows(pm)


# --------------------------------------------------------------------------- 01: several changes in one save


def test_01_a_chain_in_one_batch_moves_each_scan_with_its_own_copy(client, store, scans):  # noqa: F811
    box, shelf = scans(entry(1), entry(1, "Shelf"))
    answer = client.post(f"{BATCH}/batch", json={"operations": [
        {"op": "move", "entry": at("Shelf"), "to_storage": "Binder", "quantity": 1},
        {"op": "move", "entry": at("Box"), "to_storage": "Shelf", "quantity": 1}]})
    assert answer.status_code == 200
    assert "|Shelf|" in key_of(store, box) and "|Binder|" in key_of(store, shelf)


@pytest.mark.parametrize("bought", [{"set_code": "SDK-001", "rarity": "Common", "condition": "Played", "language": "DE"},
                                    {"set_code": "LOB-001", "rarity": "Ultra Rare", "condition": "Near Mint", "language": "EN"}])
def test_01_a_trade_is_not_a_move_even_if_the_new_card_looks_the_same(client, store, scans, bought):  # noqa: F811
    [box] = scans(entry(1))
    answer = client.post(f"{BATCH}/batch", json={"operations": [
        {"op": "remove", "entry": at("Box")},
        {"op": "add", "card_id": 1, "quantity": 1, "storage_location": "Shelf", "image_id": 1, "not_in_catalog": True, **bought}]})
    assert answer.status_code == 200
    assert store.get(box["scan_id"])["link"]["gone_at"]


def test_01_sold_and_bought_again_in_the_same_place_is_another_copy(store, scans, env):  # noqa: F811
    [box] = scans(entry(1))

    def swap(collection):
        edit_entry(collection, ref(), {"quantity": 0})
        buy()(collection)
    change(env.pm, swap)
    assert key_of(store, box) is None


def test_01_a_changed_copy_of_an_old_page_is_not_guessed(store, scans, env):  # noqa: F811
    """Both the page and somebody else changed this card: the merged file does not say which copy is which."""
    [box] = scans(entry(1))
    page = env.pm.load_collection(FILE)
    move(1)(page)
    change(env.pm, buy(1, "Shelf"))
    env.pm.save_collection(page, FILE)
    assert key_of(store, box) is None


def test_01_a_page_that_was_edited_while_it_was_saved_keeps_its_links(store, scans, env):  # noqa: F811
    [box] = scans(entry(1))
    page = env.pm.load_collection(FILE)
    move(1)(page)
    frozen = page.working_copy()
    move(1, "Shelf", "Binder")(page)  # typed while the copy is written
    env.pm.save_collection(frozen, FILE)
    page.adopt_base(frozen)
    env.pm.save_collection(page, FILE)
    assert "|Binder|" in key_of(store, box)


def test_01_marks_are_never_written_to_a_file(scans, env):  # noqa: F811
    scans(entry(1))
    change(env.pm, move(1))
    assert "_marks" not in (env.tmp / "collections" / FILE).read_text()


# --------------------------------------------------------------------------- 02: undo


def test_02_undo_leaves_what_a_person_linked_since(store, scans, env):  # noqa: F811
    box, _ = scans(entry(1), entry(1, "Binder", condition="Played"))
    change(env.pm, move(1))
    printed = next(key for key in rows(env.pm) if "Shelf" in key)
    assert key_of(store, box) == printed
    other = env.pm.load_collection(FILE)
    buy(1, "Attic", "Near Mint")(other)
    env.pm.save_collection(other, FILE)  # not in the changelog
    attic = next(key for key in rows(env.pm) if "Attic" in key)
    store.link(box["scan_id"], FILE, attic)
    undo(env.pm)
    assert key_of(store, box) == attic


def test_02_undo_does_not_join_a_scan_with_another_printing(store, env):  # noqa: F811
    lob, sdk = both_printings(env.pm)
    scan = store.add(picture(), 1, link={"file": FILE, "key": lob})
    change(env.pm, move(1))
    store.assign(scan["scan_id"], 1, OTHER)
    assert key_of(store, scan) == sdk
    undo(env.pm)
    assert store.get(scan["scan_id"])["printing"]["set_code"] == "SDK-001" and key_of(store, scan) == sdk


def test_02_undo_puts_back_only_what_this_change_did(client, store, scans, env):  # noqa: F811
    box, shelf = scans(entry(1), entry(1, "Shelf"))
    for name, new in (("Box", "Old box"), ("Shelf", "Box")):  # writes no line for undo
        assert client.patch(f"{BATCH}/storage/{name}", json={"name": new}).status_code == 200
    change(env.pm, lambda c: edit_entry(c, ref("Box"), {"quantity": 2}))
    undo(env.pm)
    assert "|Old box|" in key_of(store, box) and "|Box|" in key_of(store, shelf)


# --------------------------------------------------------------------------- 04: a save never waits


@pytest.mark.parametrize("what", ["link", "add", "assign", "job"])
def test_04_a_save_does_not_wait_for_slow_scans(store, scans, old, env, monkeypatch, what):  # noqa: F811
    [scan] = scans(entry(1))
    change(env.pm, move(1))
    [key] = rows(env.pm)
    inside, go_on = threading.Event(), threading.Event()
    real = CardScans._store

    def slow(self, *args, **kwargs):
        inside.set()
        go_on.wait(10)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(CardScans, "_store", slow)
    act = {"link": lambda: store.link(scan["scan_id"], FILE, key), "assign": lambda: store.assign(scan["scan_id"], 1, PRINTING),
           "add": lambda: store.add(picture(), 1, link={"file": FILE, "key": key}), "job": lambda: store.save(old(), match(), 1)}[what]
    thread = threading.Thread(target=act)
    thread.start()
    try:
        assert inside.wait(5)
        saved = threading.Event()
        saver = threading.Thread(target=lambda: (change(env.pm, move(1, "Shelf", "Binder")), saved.set()))
        saver.start()
        assert saved.wait(5), "the save waited for the scans"
    finally:
        go_on.set()
        thread.join()
    monkeypatch.undo()
    assert "|Binder|" in key_of(store, scan)


def test_04_many_waiting_saves_write_each_record_once(store, start, env, monkeypatch):  # noqa: F811
    [key] = start(entry(5))
    scans = [store.add(picture(size=(60, 88)), 1, link={"file": FILE, "key": key}) for _ in range(10)]
    for number in range(20):
        change(env.pm, move(5, *(("Box", "Shelf") if number % 2 == 0 else ("Shelf", "Box"))))
    change(env.pm, move(5))
    env.pm.rename_collection(FILE, "other.json")
    written, read = [], []
    real, load = env.pm._atomic_write_text, CardScans._load_folder
    monkeypatch.setattr(env.pm, "_atomic_write_text", lambda path, write: (written.append(path), real(path, write))[1])
    monkeypatch.setattr(CardScans, "_load_folder", staticmethod(lambda folder: (read.append(folder), load(folder))[1]))
    store.all()
    records = [path for path in written if f"{os.sep}cards{os.sep}" in path]
    assert len(records) == len(set(records)) == 10
    monkeypatch.undo()
    assert all(store.get(scan["scan_id"])["link"] == {"file": "other.json", "key": key.replace("|Box|", "|Shelf|"), "gone_at": None}
               for scan in scans)


# --------------------------------------------------------------------------- 06: removing for good


def test_06_a_wrong_clock_removes_nothing(store, env, monkeypatch):  # noqa: F811
    scan = store.add(picture(), 1)
    store.delete(scan["scan_id"])
    real = module.datetime

    class Later(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + module.timedelta(days=3650)
    monkeypatch.setattr(module, "datetime", Later)
    store.all()
    later(store, 5)
    store.all()
    monkeypatch.undo()
    later(store, 2)
    assert [one["scan_id"] for one in store.all(deleted=True)] == [scan["scan_id"]]
    later(store, 31 * 24)  # the app has run for 30 days, but the calendar does not say so
    assert len(store.all(deleted=True)) == 1


def test_06_a_scan_deleted_while_the_clock_was_wrong_stays_for_30_days(store, env, monkeypatch):  # noqa: F811
    """G1-R2-03: the clock says 1970 at the deletion and is set right afterwards."""
    scan = store.add(picture(), 1)
    real = module.datetime

    class Early(real):
        @classmethod
        def now(cls, tz=None):
            return real(1970, 1, 2, tzinfo=tz)
    with monkeypatch.context() as patch:
        patch.setattr(module, "datetime", Early)
        store.delete(scan["scan_id"])
    store.all()
    later(store, 30)
    assert [one["scan_id"] for one in store.all(deleted=True)] == [scan["scan_id"]]
    assert store.bring_back(scan["scan_id"])["deleted_at"] is None and len(store.all()) == 1
    store.delete(scan["scan_id"])
    age(env, scan, 20000)
    store.all()
    later(store, 31 * 24)
    assert store.all(deleted=True) == []
    with pytest.raises(module.UnknownScan):
        store.get(scan["scan_id"])


def test_06_a_record_that_changed_on_the_disk_is_not_removed(store, env):  # noqa: F811
    scan = store.add(picture(), 1)
    store.delete(scan["scan_id"])
    path = age(env, scan, 31)
    store.all()
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "deleted_at": None, "due": None}))  # the folder looks the same
    later(store, 31 * 24)
    store.all()
    assert path.exists()


def test_06_the_running_time_counts_over_restarts(store, env):  # noqa: F811
    scan = store.add(picture(), 1)
    store.delete(scan["scan_id"])
    path = age(env, scan, 31)
    store.all()
    for hours in (15 * 24, 14 * 24):
        later(store, hours)
        store.all()
        module._last_purge.clear()  # the app starts again
        store.all()
        assert path.exists()
    later(store, 25)
    store.all()
    assert not path.exists()


# --------------------------------------------------------------------------- 07: damaged records


@pytest.mark.parametrize("bad", ["missing", "oops"])
@pytest.mark.parametrize("field", ["superseded", "deleted_at", "captured_at", "followed", "link", "trail", "source_file", "printing",
                                   "redo", "due"])
def test_07_a_damaged_record_is_left_out_counted_and_kept(client, store, env, field, bad):  # noqa: F811
    good, scan = store.add(picture(), 1), store.add(picture(), 1)
    path = env.tmp / "scans" / "cards" / scan["scan_id"][:2] / f"{scan['scan_id']}.json"
    record = json.loads(path.read_text())
    if bad == "missing":
        del record[field]
    else:
        record[field] = "oops"
    path.write_text(json.dumps(record))
    module._folders.clear()
    module._last_purge.clear()
    module._links_checked.clear()
    shown = [one["scan_id"] for one in store.all()]
    assert good["scan_id"] in shown and json.loads(path.read_text()) == record
    fine = bad == "missing" and field in ("redo", "due") or bad == "oops" and field in ("captured_at", "followed", "source_file")
    assert (scan["scan_id"] in shown) == fine
    assert store.damaged() == ([] if fine else [scan["scan_id"]])
    overview = client.get("/api/v1/card-pictures").json()
    assert overview["damaged_scans"] == (0 if fine else 1)


@pytest.mark.parametrize("line", ["[]", '{"at": 1}', '"x"', "null", '{"half'])
def test_07_a_damaged_line_does_not_stop_the_others(store, scans, env, line):  # noqa: F811
    [box] = scans(entry(1))
    change(env.pm, move(1))
    journal = env.tmp / "scans" / scan_journal.JOURNAL
    journal.write_text(line + "\n" + journal.read_text())
    assert "|Shelf|" in key_of(store, box) and not scan_journal.is_waiting(store.folder)


# --------------------------------------------------------------------------- 08: a line is missing


def test_08_after_a_lost_line_a_link_is_loosened_if_the_copy_is_not_the_only_one(store, scans, env, monkeypatch):  # noqa: F811
    [box] = scans(entry(1))
    real = open

    def full(path, *args, **kwargs):
        if str(path).endswith(scan_journal.JOURNAL):
            raise OSError(28, "No space left on device")
        return real(path, *args, **kwargs)
    monkeypatch.setattr(scan_journal, "open", full, raising=False)
    change(env.pm, move(1))
    monkeypatch.undo()
    scan_journal._unwritten.clear()  # the app starts again
    change(env.pm, buy())
    kept = store.get(box["scan_id"])
    assert kept["link"] is None and kept["link_unclear"] and kept["printing"]
    change(env.pm, buy(1, "Binder"))  # and from here on it goes on as before
    assert store.link(box["scan_id"], FILE, rows(env.pm)[0])["link_unclear"] is False


def test_08_after_a_lost_line_the_only_copy_keeps_its_scan(store, scans, env, monkeypatch):  # noqa: F811
    [box] = scans(entry(2))
    monkeypatch.setattr(scan_journal, "_note", lambda *args, **more: None)
    change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 1}))
    monkeypatch.undo()
    change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 3}))
    assert key_of(store, box) == rows(env.pm)[0]


@pytest.mark.parametrize("what", ["move", "condition", "undo", "sale"])
def test_r3_01_a_stack_that_is_gone_without_a_line_is_unclear_and_never_sold(store, scans, env, monkeypatch, what):  # noqa: F811
    """The app ended between the collection file and the line for the scans."""
    [box] = scans(entry(1))
    if what == "undo":
        change(env.pm, move(1))
    store.all()
    with monkeypatch.context() as patch:
        patch.setattr(scan_journal, "_note", lambda *args, **more: None)
        if what == "undo":
            undo(env.pm)
        else:
            change(env.pm, {"move": move(1), "condition": lambda c: edit_entry(c, ref(), {"condition": "Played"}),
                            "sale": lambda c: edit_entry(c, ref(), {"quantity": 0})}[what])
    module._links_checked.clear()
    record = store.get(box["scan_id"])
    assert record["link"] is None and record["link_unclear"] and record["printing"]


def test_08_the_clock_does_not_matter(store, scans, env, monkeypatch):  # noqa: F811
    [box] = scans(entry(1))
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 3600)
    change(env.pm, move(1))
    assert "|Shelf|" in key_of(store, box)
    monkeypatch.setattr(time, "time", real)
    change(env.pm, move(1, "Shelf", "Binder"))
    change(env.pm, buy(1, "Shelf"))
    assert "|Binder|" in key_of(store, box)


def test_08_a_file_replaced_while_the_app_runs_is_noticed_when_linking(store, scans, env):  # noqa: F811
    [box] = scans(entry(1))
    path = env.tmp / "collections" / FILE
    path.write_text(path.read_text().replace('"Box"', '"Attic"'))
    [key] = rows(env.pm)
    assert store.link(box["scan_id"], FILE, key)["link"]["key"] == key
    change(env.pm, lambda c: edit_entry(c, ref("Attic"), {"condition": "Played"}))
    assert "Played" in key_of(store, box)


# --------------------------------------------------------------------------- 09 to 13, 16


def test_09_no_artwork_named_is_the_main_one(store, old, env):  # noqa: F811
    env.pm.save_collection(Collection(name="n", cards=[CollectionCard(card_id=1, name="B", variants=[CollectionVariant(
        variant_id="v", set_code="LOB-001", rarity="Ultra Rare", image_id=None, entries=[entry(1)])])]), FILE)
    [key] = rows(env.pm)
    scan = store.add(picture(), 1, printing=PRINTING)
    assert store.link(scan["scan_id"], FILE, key)["link"]["key"] == key
    store.save(old(), match(), 1)
    assert [one["link"]["key"] for one in store.all()] == [key, key]
    with pytest.raises(ScanError):
        store.link(store.add(picture(), 1, printing={**PRINTING, "image_id": 1001})["scan_id"], FILE, key)


@pytest.mark.parametrize("more, reason", [
    ({"printing": {**PRINTING, "set_code": "LOB-DE001"}}, "contradiction"),
    ({"printing": {**PRINTING, "language": "Klingon"}}, "contradiction"),
    ({"printing": OTHER, "link": True}, "other_printing"),
])
def test_10_a_scan_of_a_session_is_kept_to_be_checked(store, start, more, reason):  # noqa: F811
    [key] = start(entry(1))
    scan = store.add(picture(), 1, **{**more, **({"link": {"file": FILE, "key": key}} if "link" in more else {})})
    assert (scan["state"], scan["reasons"], scan["link"]) == ("open", [reason], None)
    assert scan["read"]["set_code"] == more["printing"]["set_code"] and store.picture(scan["scan_id"])
    assert store.assign(scan["scan_id"], 1, PRINTING)["reasons"] == []


def test_10_a_scan_whose_copy_is_gone_already_is_kept_with_its_printing(store, start):  # noqa: F811
    start(entry(1))
    scan = store.add(picture(), 1, printing=PRINTING, link={"file": FILE, "key": "gone"})
    assert scan["state"] == "assigned" and scan["link"] is None


def test_11_undoing_a_run_takes_back_the_scans_whose_copies_moved_and_names_the_rest(client, store, start, old, env):  # noqa: F811
    start(entry(1))
    with audit.batch() as run:
        for number, color in enumerate(("red", "blue", "green")):
            store.save(old(f"1({number}).jpg", color), match(), 1)
    change(env.pm, move(1))
    by_hand = store.all()[0]["scan_id"]
    store.assign(by_hand, 1, {**PRINTING, "rarity": "Common"})
    answer = client.post("/api/v1/card-scans/undo", json={"correlation_id": run}).json()
    assert answer["total"] == 2 and [one["scan_id"] for one in answer["left"]] == [by_hand] and answer["left"][0]["reason"]
    assert store.get(by_hand)["printing"]["rarity"] == "Common"
    assert {one["state"] for one in store.all() if one["scan_id"] != by_hand} == {"open"}


def test_11_an_undone_link_goes_back_to_where_its_copy_is_by_now(store, scans, env):  # noqa: F811
    box, played = scans(entry(1), entry(1, "Binder", condition="Played"))
    with audit.batch() as by_hand:
        store.link(box["scan_id"], FILE, store.get(played["scan_id"])["link"]["key"], other_printing=True)
    change(env.pm, move(1))
    store.undo(by_hand)
    assert "|Shelf|" in key_of(store, box)


def test_12_the_job_reads_each_collection_once(store, start, old, env, monkeypatch):  # noqa: F811
    for name in (FILE, "b.json", "c.json"):
        start(entry(1), file=name)
    module._collections.clear()
    loads, real = [], env.pm.load_collection
    monkeypatch.setattr(env.pm, "load_collection", lambda name: (loads.append(name), real(name))[1])
    for number in range(5):
        store.save(old(f"1({number}).jpg", ("red", "blue", "green", "white", "black")[number]), match(), 1)
    assert sorted(loads) == ["b.json", "c.json", FILE]
    assert len(store.all()) == 5 and all(one["link"] is None for one in store.all())


def test_13_the_first_picture_comes_back_and_the_persons_word_still_holds(store, old):  # noqa: F811
    first = old()
    store.save(first, match("open"), 1)
    scan_id = store.all()[0]["scan_id"]
    store.assign(scan_id, 1, {**PRINTING, "rarity": "Common"})
    store.save(old(color="blue"), match("open"), 1)
    assert [one["scan_id"] for one in store.all()] != [scan_id]
    store.save(old(), match(), 1)
    [shown] = store.all()
    assert (shown["scan_id"], shown["printing"]["rarity"], shown["decided_by"]) == (scan_id, "Common", "person")
    assert store.settled(first, 9)


def test_16_waiting_lines_look_through_the_folders_once(store, scans, env, monkeypatch):  # noqa: F811
    scans(entry(1))
    reads, real = [], module._checked

    for number in range(50):
        change(env.pm, move(1, *(("Box", "Shelf") if number % 2 == 0 else ("Shelf", "Box"))))
    looked, load = [], CardScans._store_now
    monkeypatch.setattr(module, "_checked", lambda *args: (reads.append(1), real(*args))[1])
    monkeypatch.setattr(CardScans, "_store_now", lambda self: (looked.append(1), load(self))[1])
    store.all()
    assert len(looked) < 10 and len(reads) <= 1


# --------------------------------------------------------------------------- undoing a saved session, restoring


def test_hiding_the_scans_of_an_undone_saving(store, scans, env):  # noqa: F811
    [kept] = scans(entry(1))
    deleted = store.delete(store.add(picture(), 1)["scan_id"])
    store.assign(kept["scan_id"], 1, {**PRINTING, "rarity": "Common"})
    change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 0}))
    ids = [kept["scan_id"], deleted["scan_id"], "ab" * 16]
    assert [one["scan_id"] for one in store.hide(ids)] == [kept["scan_id"]]
    assert store.hide(ids) == [] and store.all() == []
    assert [one["scan_id"] for one in store.all(deleted=True)] == [deleted["scan_id"]]  # a person did that
    assert store.get(kept["scan_id"])["deleted_at"] is None
    assert store.bring_back(kept["scan_id"])["printing"]["rarity"] == "Common" and len(store.all()) == 1


@pytest.mark.parametrize("collection_is_there", [True, False])
def test_restoring_into_a_folder_with_waiting_lines_links_nothing_wrongly(store, scans, env, collection_is_there):  # noqa: F811
    [box] = scans(entry(1))
    change(env.pm, move(1))  # its line waits in the backup
    bundle = str(env.tmp.parent / f"{env.tmp.name}-merge.zip")
    backup_service.export_bundle(bundle, str(env.tmp))
    assert "|Shelf|" in key_of(store, box)
    change(env.pm, move(1, "Shelf", "Binder"))
    change(env.pm, buy(1, "Shelf"))
    if not collection_is_there:
        (env.tmp / "collections" / FILE).unlink()
    backup_service.restore_bundle(bundle, str(env.tmp), mode="merge")
    for kept in (module._folders, module._links_checked, module._collections, scan_journal._unwritten):
        kept.clear()  # the app starts again after a restore
    link = store.get(box["scan_id"])["link"]
    if collection_is_there:
        assert link is None or "|Binder|" in link["key"]
    else:
        assert link is None or link["gone_at"] or link["key"] in rows(env.pm)


def test_every_change_of_a_page_is_told_from_its_marks():
    collection = Collection(name="n", storage_definitions=[StorageDefinition(name=n) for n in ("Box", "Shelf")], cards=[CollectionCard(
        card_id=1, name="B", variants=[CollectionVariant(variant_id="v", set_code="LOB-001", rarity="Ultra Rare", image_id=1,
                                                         entries=[entry(3), entry(1, "Shelf")])])])
    stack_origin.remember(collection)
    copy = collection.working_copy()
    assert copy._stack_keys == collection._stack_keys
    assert [one._marks for one in copy.cards[0].variants[0].entries] == [one._marks for one in collection.cards[0].variants[0].entries]
    move_entry(copy, CARDS[0], ref(), "Shelf", 3)
    [merged] = copy.cards[0].variants[0].entries
    assert len(merged._marks) == 2 and merged.quantity == 4


# --------------------------------------------------------------------------- operations that also change the ledger


@pytest.fixture
def combined(env, monkeypatch):  # noqa: F811
    from src.services import operations
    from src.services.ledger.service import LedgerService
    service = operations.Operations(str(env.tmp / "operations"), ledger=LedgerService(str(env.tmp / "ledger" / "journal.jsonl")),
                                    store=env.pm, changelog=common.changelog_manager)
    monkeypatch.setattr(operations, "operations", service)
    return service


def run(service, work):
    from src.services.operations import Parts

    def prepare(collection):
        work(collection)
        return Parts({}, "Something fictional")
    return service.run("test", prepare, collection=FILE, uses_ledger=False).operation_id


@pytest.mark.parametrize("by", ["operation", "change"])
def test_undoing_an_operation_brings_back_its_scans_and_no_others(store, scans, env, combined, by):  # noqa: F811
    box, played = scans(entry(1), entry(1, "Binder", condition="Played"))
    done = run(combined, lambda c: edit_entry(c, ref(), {"quantity": 0}))
    assert key_of(store, box) is None
    change(env.pm, lambda c: move_entry(c, CARDS[0], ref("Binder", condition="Played"), "Shelf", 1))
    if by == "operation":
        combined.undo(done)
    else:
        number = next(one["id"] for one in common.changelog_manager.load_history(FILE) if one.get("operation_id") == done)
        UndoService.undo_change(env.pm, common.changelog_manager, FILE, number)
    assert "|Box|" in key_of(store, box) and "|Shelf|" in key_of(store, played)


def test_undoing_an_operation_leaves_what_a_person_linked_since(store, scans, env, combined):  # noqa: F811
    box, _ = scans(entry(1), entry(1, "Binder", condition="Played"))
    done = run(combined, move(1))
    assert "|Shelf|" in key_of(store, box)
    change(env.pm, buy(1, "Binder"))
    store.link(box["scan_id"], FILE, next(key for key in rows(env.pm) if "|Near Mint|" in key and "|Binder|" in key))
    combined.undo(done)
    assert "|Binder|" in key_of(store, box)


def test_undoing_an_older_change_puts_back_only_its_own_scans(store, scans, env):  # noqa: F811
    box, played = scans(entry(1), entry(1, "Binder", condition="Played"))
    change(env.pm, move(1))
    first = common.changelog_manager.get_last_change(FILE)["id"]
    change(env.pm, lambda c: move_entry(c, CARDS[0], ref("Binder", condition="Played"), "Shelf", 1))
    assert UndoService.undo_change(env.pm, common.changelog_manager, FILE, first)
    assert "|Box|" in key_of(store, box) and "|Shelf|" in key_of(store, played)


# --------------------------------------------------------------------------- review round 2


def test_r2_01_a_signed_in_person_undoes_a_change_and_the_scan_goes_back(store, scans, env, combined, server):  # noqa: F811
    """Through the whole app with a session: the sign-in of an API key opens a history group, a session does not."""
    box, shelf = scans(entry(1), entry(1, "Shelf", condition="Played"))
    browser = server.browser()
    at_box = {"card_id": 1, "variant_id": "v", "condition": "Near Mint", "language": "EN", "first_edition": False,
              "storage_location": "Box"}
    for path, body in (("entries/move", {"entry": at_box, "to_storage": "Binder", "quantity": 1}),
                       ("batch", {"operations": [{"op": "move", "entry": at_box, "to_storage": "Binder", "quantity": 1}]})):
        sent = browser.post(f"{API}/collections/{FILE}/{path}", json=body, headers=WEB)
        assert sent.status_code == 200, sent.text
        assert "|Binder|" in key_of(store, box)
        undone = browser.post(f"{API}/undo", json={"scope": f"collection:{FILE}"}, headers=WEB)
        assert undone.status_code == 200, undone.text
        assert "|Box|" in key_of(store, box) and "|Shelf|" in key_of(store, shelf)


@pytest.mark.parametrize("more", [(), (entry(1, "Binder"),)])
def test_r2_02_undoing_several_moves_of_one_save(store, scans, env, more):  # noqa: F811
    """The stack a scan left is filled by another one: it has as many copies as before, but is another."""
    box, shelf, *_ = scans(entry(1), entry(1, "Shelf"), *more)

    def both(collection):
        move(1, "Shelf", "Binder")(collection)
        move(1, "Box", "Shelf")(collection)
    change(env.pm, both)
    assert "|Binder|" in key_of(store, shelf) and "|Shelf|" in key_of(store, box)
    undo(env.pm)
    assert "|Shelf|" in key_of(store, shelf) and "|Box|" in key_of(store, box)


@pytest.mark.parametrize("group", ["known", "unknown"])
def test_r2_04_an_undo_makes_a_link_unclear_and_never_sold(client, store, scans, env, group):  # noqa: F811
    scans(entry(1))
    change(env.pm, move(1))
    if group == "unknown":  # a line written before the undo log named the group
        path = common.changelog_manager._get_filepath(FILE)
        with open(path, encoding="utf-8") as file:
            text = file.read()
        with open(path, "w", encoding="utf-8") as file:
            file.write(text.replace('"correlation_id"', '"was"'))
    scan = store.add(picture(), 1, link={"file": FILE, "key": rows(env.pm)[0]})
    undo(env.pm)
    record = store.get(scan["scan_id"])
    assert record["link"] is None and record["link_unclear"]
    assert scan["scan_id"] in [one["scan_id"] for one in client.get(f"{API}/card-scans?unclear=true").json()["items"]]
    assert sum(one["scans"] for one in client.get(f"{API}/card-pictures").json()["scans"]) == 2  # nobody sold it


def fail_to_record(env, monkeypatch, meanwhile=lambda: None):  # noqa: F811
    """The last change is undone, but the undo cannot be recorded."""
    with monkeypatch.context() as patch:
        patch.setattr(common.changelog_manager, "undo_change", lambda *args, **kwargs: meanwhile())
        with pytest.raises(ValueError, match="could not be recorded"):
            UndoService.undo_last(env.pm, common.changelog_manager, FILE)


@pytest.mark.parametrize("look", [False, True], ids=["at once", "the scans were read in between"])
@pytest.mark.parametrize("what", ["move", "sale", "merge", "part"])
def test_r3_02_an_undo_that_cannot_be_recorded_leaves_the_links_as_they_were(store, scans, env, monkeypatch, what, look):  # noqa: F811
    [box, *others] = scans(entry(2), entry(1, "Shelf"), entry(1, "Shelf", condition="Played"))
    change(env.pm, {"move": move(2, to="Binder"), "sale": lambda c: edit_entry(c, ref(), {"quantity": 0}),
                    "merge": move(2), "part": move(1)}[what])
    before = {one["scan_id"]: store.get(one["scan_id"]) for one in (box, *others)}
    stacks = rows(env.pm)
    fail_to_record(env, monkeypatch, lambda: store.all() and None if look else None)
    assert rows(env.pm) == stacks
    same = ("link", "link_unclear", "trail", "printing", "hidden")
    for scan_id, old in before.items():  # noqa: F402
        assert {name: store.get(scan_id)[name] for name in same} == {name: old[name] for name in same}
    undo(env.pm)  # the next try works, and brings back the links of before the change
    assert "|Box|" in key_of(store, box) and not store.get(box["scan_id"])["link"]["gone_at"]
    assert all("|Shelf|" in key_of(store, other) for other in others)


def test_r3_02_without_the_line_of_the_undo_a_link_is_unclear_and_never_sold(store, scans, env, monkeypatch):  # noqa: F811
    [box] = scans(entry(1))
    change(env.pm, move(1))

    def lose():
        state = json.loads((env.tmp / "scans" / module.STATE).read_text()) if store.all() else {}
        (env.tmp / "scans" / module.STATE).write_text(json.dumps({**state, "undone": None}))
    fail_to_record(env, monkeypatch, lose)
    record = store.get(box["scan_id"])
    assert record["link"] is None and record["link_unclear"]


@pytest.mark.parametrize("code, language, right", [
    ("IOC-SE1", "EN", True), ("IOC-SE4", "EN", True), ("TAMA-IN051", "EN", True),
    ("LOB-G001", "EN", False), ("LOB-S001", "EN", False), ("LOB-SP001", "EN", False), ("LOB-DE001", "EN", False),
    ("LOB-E001", "EN", True), ("LOB-E001", "DE", False), ("LOB-G001", "DE", True), ("LOB-KR001", "KR", True),
    *((code, language, language == "DE") for language in ("DE", "EN") for code in (
        "LDK2-GJ15", "LDK2-GJ19", "LDK2-GY01", "L5DD-GC23", "L5DD-GC31", "LEDD-GA22", "MVP1-GG09", "DCR-GEN047", "DCR-GEN048"))])
def test_r2_05_letters_that_are_part_of_the_number_are_no_region(code, language, right):
    assert (module.contradiction(None, {"set_code": code, "language": language}) is None) == right
    if code[4:6] in ("SE", "IN"):
        assert module.printing_of({"set_code": code, "language": "EN", "rarity": "Common"})["set_code"] == code


def test_bringing_back_for_a_session_leaves_what_a_person_deleted(store):  # noqa: F811
    hidden, deleted = store.add(picture(), 1)["scan_id"], store.add(picture(), 1)["scan_id"]
    store.hide([hidden])
    store.delete(deleted)
    assert store.bring_back(hidden, only_hidden=True)["hidden"] is False
    with pytest.raises(ScanError):
        store.bring_back(deleted, only_hidden=True)
    assert [one["scan_id"] for one in store.all(deleted=True)] == [deleted]
    assert store.bring_back(deleted)["deleted_at"] is None


def test_r2_01_a_saved_session_some_moves_and_both_undone(store, env, combined):  # noqa: F811
    """A session of several cards is saved as one operation, some are moved by another one, then both are taken back."""
    env.pm.save_collection(Collection(name="m", storage_definitions=[
        StorageDefinition(name=name) for name in ("Box", "Shelf", "Binder")], cards=[]), FILE)
    places = [("Box", "Near Mint"), ("Shelf", "Near Mint"), ("Box", "Played"), ("Binder", "Played")]
    session = run(combined, lambda c: [buy(2, place, condition)(c) for place, condition in places])
    keys = {place: f"1|v|{place[1]}|EN|unl|{place[0]}|" for place in places}
    linked = {place: store.add(picture(), 1, link={"file": FILE, "key": key}) for place, key in keys.items()}

    def some_moves(collection):  # the first fills the place the second has left
        move_entry(collection, CARDS[0], ref("Shelf"), "Binder", 2)
        move_entry(collection, CARDS[0], ref("Box"), "Shelf", 2)
        move_entry(collection, CARDS[0], ref("Binder", condition="Played"), "Box", 2)
    moves = run(combined, some_moves)
    went = {**keys, places[0]: keys[places[1]], places[1]: "1|v|Near Mint|EN|unl|Binder|", places[3]: keys[places[2]]}
    assert {place: key_of(store, scan) for place, scan in linked.items()} == went
    with pytest.raises(ValueError):
        combined.undo(session)  # its copies are elsewhere by now
    assert {place: key_of(store, scan) for place, scan in linked.items()} == went
    combined.undo(moves)
    assert {place: key_of(store, scan) for place, scan in linked.items()} == keys
    combined.undo(session)
    assert rows(env.pm) == [] and all(
        store.get(scan["scan_id"])["link"] is None and store.get(scan["scan_id"])["link_unclear"] for scan in linked.values())


# --------------------------------------------------------------------------- a printing is corrected

RIGHT = Printing("SDK-001", "Ultra Rare", 1)
BOUGHT = {"purchase_price": 12.5, "purchase_date": "2026-03-04", "market_value": 20.0, "scanned_at": "2026-03-05T10:00:00"}


def stacks_of(pm):
    return {(v.set_code, e.storage_location): e for c in pm.load_collection(FILE).cards for v in c.variants for e in v.entries}


def test_correcting_the_printing_keeps_scan_cost_and_dates_and_can_be_undone(store, scans, env):  # noqa: F811
    [scan] = scans(entry(2, **BOUGHT))
    printing = store.get(scan["scan_id"])["printing"]
    change(env.pm, lambda c: edit_entry(c, ref(), {"condition": "Played"}, printing=RIGHT))
    assert list(stacks_of(env.pm)) == [("SDK-001", "Box")]
    right = stacks_of(env.pm)["SDK-001", "Box"]
    assert {name: getattr(right, name) for name in BOUGHT} == BOUGHT and (right.quantity, right.condition) == (2, "Played")
    assert key_of(store, scan) == rows(env.pm)[0]
    assert store.get(scan["scan_id"])["printing"] == {**printing, "set_code": "SDK-001", "variant_id": key_of(store, scan).split("|")[1]}
    undo(env.pm)
    assert store.get(scan["scan_id"])["printing"] == printing
    back = stacks_of(env.pm)["LOB-001", "Box"]
    assert {name: getattr(back, name) for name in BOUGHT} == BOUGHT and back.condition == "Near Mint"
    assert key_of(store, scan) == rows(env.pm)[0]


def test_correcting_some_copies_shares_the_cost_and_guesses_no_scan(store, scans, env):  # noqa: F811
    [scan] = scans(entry(3, **BOUGHT))
    change(env.pm, lambda c: edit_entry(c, ref(), {}, copies=1, printing=RIGHT))
    old, new = stacks_of(env.pm)["LOB-001", "Box"], stacks_of(env.pm)["SDK-001", "Box"]
    assert (old.quantity, new.quantity) == (2, 1)
    assert old.purchase_price == new.purchase_price == 12.5 and new.purchase_date == "2026-03-04"
    assert new.scanned_at == BOUGHT["scanned_at"]
    assert "|v|" in key_of(store, scan)  # as after every split: it stays with the old stack


def test_corrected_copies_join_equal_ones_and_wrong_numbers_are_refused(store, scans, env):  # noqa: F811
    scans(entry(2, purchase_price=10.0), entry(1, "Shelf", purchase_price=4.0))
    change(env.pm, lambda c: edit_entry(c, ref(), {"storage_location": "Shelf"}, copies=1))
    assert {place: (e.quantity, e.purchase_price) for (_, place), e in stacks_of(env.pm).items()} == {"Box": (1, 10.0), "Shelf": (2, 7.0)}
    before = rows(env.pm)
    for wrong in ({"copies": 2}, {"copies": 0}):
        with pytest.raises(OperationError, match="copies must be"):
            change(env.pm, lambda c, wrong=wrong: edit_entry(c, ref(), {}, **wrong))
    with pytest.raises(OperationError, match="step of its own"):
        change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 5}, printing=RIGHT))
    assert rows(env.pm) == before


def test_a_batch_corrects_a_printing(client, store, scans, env):  # noqa: F811
    [scan] = scans(entry(1, **BOUGHT))
    answer = client.post(f"{BATCH}/batch", json={"operations": [
        {"op": "edit", "entry": at("Box"), "changes": {}, "printing": {"set_code": "SDK-001", "rarity": "Ultra Rare", "image_id": 1, "not_in_catalog": True}}]})
    assert answer.status_code == 200, answer.text
    assert ("SDK-001", "Box") in stacks_of(env.pm) and key_of(store, scan) == rows(env.pm)[0]


def test_a_scan_shows_the_language_and_edition_its_copy_was_corrected_to(store, scans, env):  # noqa: F811
    [scan] = scans(entry(1))
    change(env.pm, lambda c: edit_entry(c, ref(), {"language": "DE", "first_edition": True}))
    printing = store.get(scan["scan_id"])["printing"]
    assert (printing["language"], printing["first_edition"]) == ("DE", True)
    change(env.pm, lambda c: edit_entry(c, ref(language="DE", first_edition=True), {"storage_location": "Shelf"}))
    assert store.get(scan["scan_id"])["printing"] == printing
