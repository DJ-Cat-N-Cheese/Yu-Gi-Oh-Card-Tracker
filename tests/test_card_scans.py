"""The owner's scans: which printing they show, and that the link to a copy survives everything done to it."""

import io
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src.core.audit import audit
from src.core.audit_snapshots import entry_rows
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.services import backup_service, card_scans as module, scan_journal
from src.services.card_scans import CardScans, OtherPrinting, ScanError
from src.services.history_events import HistoryEvents
from src.services.collection_editor import CollectionEditor
from src.services.collection_operations import EntryRef, edit_entry, move_entry
from src.services.undo_service import UndoService, save_and_log
from tests.api_coverage_helpers import CARDS, env, history  # noqa: F401
from src.api import common

FILE = "main.json"


def picture(color="red", size=(700, 1000), **options):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "JPEG", **options)
    return out.getvalue()


def entry(quantity=1, place="Box", position=None, **fields):
    return CollectionEntry(quantity=quantity, storage_location=place, storage_position=position, **fields)


@pytest.fixture
def store(env):  # noqa: F811
    module._links_checked.clear()
    module._last_purge.clear()
    return CardScans(env.pm)


@pytest.fixture
def start(env):  # noqa: F811
    """Write a collection with these stacks of one printing."""
    def write(*entries, file=FILE):
        env.pm.save_collection(Collection(
            name=file, storage_definitions=[StorageDefinition(name=name) for name in ("Box", "Shelf", "Binder")],
            cards=[CollectionCard(card_id=1, name="Blue-Eyes White Dragon", variants=[CollectionVariant(
                variant_id="v", set_code="LOB-001", rarity="Ultra Rare", image_id=1, entries=list(entries))])]), file)
        return rows(env.pm, file)
    return write


def rows(pm, file=FILE):
    return list(entry_rows(pm.load_collection(file).cards))


def change(pm, operation, file=FILE):
    collection = pm.load_collection(file)
    operation(collection)
    save_and_log(pm, common.changelog_manager, collection, file)


def undo(pm, file=FILE):
    return UndoService.undo_last(pm, common.changelog_manager, file)


def ref(place="Box", **fields):
    return EntryRef(card_id=1, variant_id="v", storage_location=place, **fields)


def move(quantity, source="Box", to="Shelf"):
    return lambda c: move_entry(c, CARDS[0], ref(source), to, quantity)


def key_of(store, scan):
    link = store.get(scan["scan_id"])["link"]
    return None if link is None or link["gone_at"] else link["key"]


# --------------------------------------------------------------------------- records


def test_a_scan_is_one_readable_file_with_two_pictures_without_camera_data(store, start, env):  # noqa: F811
    exif = Image.Exif()
    exif[0x010F] = "Camera Maker"
    [key] = start(entry())
    record = store.add(picture(exif=exif), 1, link={"file": FILE, "key": key}, captured_at="2026-12-01T10:00:00Z",
                       quality="ok")
    folder = env.tmp / "scans" / "cards" / record["scan_id"][:2]
    assert sorted(path.name for path in folder.iterdir()) == [
        f"{record['scan_id']}.json", f"{record['scan_id']}.webp", f"{record['scan_id']}_t.webp"]
    assert json.loads((folder / f"{record['scan_id']}.json").read_text()) == record
    for small, most in ((False, (600, 875)), (True, (180, 263))):
        data, media_type = store.picture(record["scan_id"], small)
        with Image.open(io.BytesIO(data)) as image:
            assert media_type == "image/webp" and image.width <= most[0] and image.height <= most[1]
            assert not image.getexif()
    # The printing comes from the copy.
    assert record["state"] == "assigned" and record["printing"] == {
        "variant_id": "v", "set_code": "LOB-001", "rarity": "Ultra Rare", "language": "EN", "first_edition": False,
        "image_id": 1}
    [line] = history("card_scan", record["scan_id"])
    assert line["action"] == "create"


def test_the_history_tells_a_picture_somebody_added_but_not_the_scan_of_a_saved_card(store, start, env):  # noqa: F811
    def told():
        return [event.summaries for event in HistoryEvents().page()[0] if any("a scan" in one for one in event.summaries)]

    scan = store.add(picture(), 1)
    store.hide([scan["scan_id"]])
    assert told() == [] and len(history("card_scan", scan["scan_id"])) == 2, "the log has both"
    store.add(picture("blue"), 1, strict=True)
    assert told() == [["Kept a scan"]]


def test_the_same_id_adds_once_and_the_same_picture_twice_is_two_scans(store):
    scan_id = "ab" * 16
    first = store.add(picture(), 1, scan_id=scan_id)
    assert store.add(picture("blue"), 2, scan_id=scan_id) == first
    second = store.add(picture(), 1)
    assert second["sha256"] == first["sha256"] and second["scan_id"] != first["scan_id"]
    assert len(store.all()) == 2


def test_a_repeat_works_after_the_copy_is_gone(store, start, env):  # noqa: F811
    [key] = start(entry())
    once = store.add(picture(), 1, link={"file": FILE, "key": key}, scan_id="cd" * 16)
    change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 0}))
    assert store.add(picture(), 1, link={"file": FILE, "key": key}, scan_id="cd" * 16)["scan_id"] == once["scan_id"]


@pytest.mark.parametrize("scan_id", ["../../../etc/passwd", "AB" * 16, "ab"])
def test_only_real_ids_become_file_names(store, scan_id):
    with pytest.raises(KeyError):
        store.add(picture(), 1, scan_id=scan_id)


def test_what_is_no_picture_is_refused_and_leaves_nothing(store, env):  # noqa: F811
    with pytest.raises(ScanError):
        store.add(b"<svg onload=alert(1)>", 1)
    assert store.all() == [] and not (env.tmp / "scans").exists()


def test_a_damaged_record_hides_no_other_and_is_not_overwritten(store, env):  # noqa: F811
    good, bad = store.add(picture(), 1), store.add(picture(), 1)
    path = env.tmp / "scans" / "cards" / bad["scan_id"][:2] / f"{bad['scan_id']}.json"
    path.write_text("{")
    module._folders.clear()
    assert [record["scan_id"] for record in store.all()] == [good["scan_id"]]
    with pytest.raises(ScanError):
        store.add(picture(), 1, scan_id=bad["scan_id"])
    assert path.read_text() == "{"


# --------------------------------------------------------------------------- the link follows the copy


@pytest.fixture
def linked(store, start):
    def make(*entries, at=0):
        keys = start(*entries)
        return store.add(picture(), 1, link={"file": FILE, "key": keys[at]}), keys[at]
    return make


def test_a_whole_stack_that_moves_takes_its_scan_along_and_undo_brings_it_back(store, linked, env):  # noqa: F811
    scan, box = linked(entry(2))
    change(env.pm, move(2))
    [shelf] = rows(env.pm)
    assert shelf != box and key_of(store, scan) == shelf
    undo(env.pm)
    assert key_of(store, scan) == box


@pytest.mark.parametrize("fields", [{"condition": "Played"}, {"language": "DE"}, {"first_edition": True},
                                    {"storage_position": "P1-S2"}, {"storage_location": None}])
def test_an_edited_stack_keeps_its_scan(store, linked, env, fields):  # noqa: F811
    scan, box = linked(entry(3))
    change(env.pm, lambda c: edit_entry(c, ref(), fields))
    assert key_of(store, scan) == rows(env.pm)[0] != box
    undo(env.pm)
    assert key_of(store, scan) == box


def test_after_a_split_the_scan_stays_with_the_old_stack(store, linked, env):  # noqa: F811
    scan, box = linked(entry(3))
    change(env.pm, move(1))
    assert len(rows(env.pm)) == 2 and key_of(store, scan) == box


def test_two_stacks_that_become_one_keep_both_scans_and_undo_parts_them(store, linked, env):  # noqa: F811
    first, box = linked(entry(1), entry(1, "Shelf"))
    shelf = rows(env.pm)[1]
    second = store.add(picture("blue"), 1, link={"file": FILE, "key": shelf})
    change(env.pm, move(1))
    assert key_of(store, first) == key_of(store, second) == shelf
    undo(env.pm)
    assert key_of(store, first) == box and key_of(store, second) == shelf


def test_selling_a_part_changes_nothing_and_the_last_copy_leaves_the_scan_behind(store, linked, env):  # noqa: F811
    scan, box = linked(entry(2))
    change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 1}))
    assert key_of(store, scan) == box
    change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 0}))
    kept = store.get(scan["scan_id"])
    assert kept["link"]["gone_at"] and kept["link"]["key"] == box and kept["deleted_at"] is None
    undo(env.pm)
    assert key_of(store, scan) == box
    undo(env.pm)
    assert key_of(store, scan) == box


def test_a_new_copy_does_not_get_the_scan_of_the_sold_one(store, linked, env):  # noqa: F811
    scan, box = linked(entry(1))
    change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 0}))
    buy = lambda c: CollectionEditor.apply_change(  # noqa: E731
        c, CARDS[0], "LOB-001", "Ultra Rare", "EN", 2, "Near Mint", False, image_id=1, variant_id="v",
        storage_location="Box")
    change(env.pm, buy)
    assert rows(env.pm) == [box] and key_of(store, scan) is None
    change(env.pm, lambda c: edit_entry(c, ref(), {"quantity": 1}))
    undo(env.pm)  # looks exactly like taking back the first sale
    assert key_of(store, scan) is None
    undo(env.pm)
    undo(env.pm)
    assert key_of(store, scan) == box


def test_undoing_several_changes_one_after_the_other(store, linked, env):  # noqa: F811
    scan, box = linked(entry(1))
    change(env.pm, move(1))
    change(env.pm, move(1, "Shelf", "Binder"))
    change(env.pm, move(1, "Binder", "Box"))
    assert key_of(store, scan) == box
    keys = []
    for _ in range(3):
        undo(env.pm)
        keys.append(key_of(store, scan) == rows(env.pm)[0])
    assert keys == [True] * 3 and key_of(store, scan) == box


def test_a_renamed_place_a_removed_place_and_a_renamed_collection(store, linked, env):  # noqa: F811
    scan, _ = linked(entry(1), entry(1, condition="Played"))
    change(env.pm, lambda c: CollectionEditor.rename_storage_location(c, "Box", "Drawer"))
    assert "Drawer" in key_of(store, scan) and "Near Mint" in key_of(store, scan)
    change(env.pm, lambda c: CollectionEditor.clear_storage_location(c, "Drawer"))
    assert key_of(store, scan) in rows(env.pm) and "Near Mint" in key_of(store, scan)
    env.pm.rename_collection(FILE, "other.json")
    assert store.get(scan["scan_id"])["link"]["file"] == "other.json"
    undo(env.pm, "other.json")
    assert "Drawer" in key_of(store, scan)


def test_a_deleted_collection_leaves_the_scan_and_a_new_one_of_that_name_gets_none(store, linked, start, env):  # noqa: F811
    scan, box = linked(entry(1))
    env.pm.delete_collection(FILE)
    assert key_of(store, scan) is None and len(store.all()) == 1
    assert start(entry(1)) == [box] and key_of(store, scan) is None


def test_an_unclear_change_loosens_the_link(store, linked, env):  # noqa: F811
    scan, _ = linked(entry(2))

    def both(collection):
        move(1)(collection)
        move(1, to="Binder")(collection)
    change(env.pm, both)
    kept = store.get(scan["scan_id"])
    assert kept["link"] is None and kept["link_unclear"] and kept["printing"]
    undo(env.pm)  # now it is clear again
    assert "Box" in key_of(store, scan) and not store.get(scan["scan_id"])["link_unclear"]


def test_two_equal_stacks_that_swap_take_their_scans_along(store, linked, env):  # noqa: F811
    scan, box = linked(entry(1), entry(1, "Shelf"))

    def swap(collection):
        one, two = collection.cards[0].variants[0].entries
        one.storage_location, two.storage_location = two.storage_location, one.storage_location
    change(env.pm, swap)
    assert "Shelf" in key_of(store, scan) and rows(env.pm)[1] == box


def test_selling_one_stack_while_another_moves_is_not_guessed(store, linked, env):  # noqa: F811
    scan, _ = linked(entry(1), entry(1, "Shelf"))

    def both(collection):
        edit_entry(collection, ref(), {"quantity": 0})
        move(1, "Shelf", "Binder")(collection)
    change(env.pm, both)
    assert key_of(store, scan) is None


def test_a_link_follows_a_save_that_merges_another_page(store, linked, env):  # noqa: F811
    scan, _ = linked(entry(1))
    stale = env.pm.load_collection(FILE)
    change(env.pm, move(1))
    stale.description = "changed on an old page"
    env.pm.save_collection(stale, FILE)
    assert key_of(store, scan) == rows(env.pm)[0] and "Shelf" in key_of(store, scan)


# --------------------------------------------------------------------------- faults, restoring, clean-up


def test_a_fault_of_the_scans_never_stops_a_save_and_is_caught_up_later(store, linked, env, monkeypatch):  # noqa: F811
    scan, box = linked(entry(1))
    real, broken = open, [True]

    def failing(path, *args, **kwargs):
        if broken[0] and str(path).endswith(scan_journal.JOURNAL):
            raise OSError("disk")
        return real(path, *args, **kwargs)
    monkeypatch.setattr(scan_journal, "open", failing, raising=False)
    change(env.pm, move(1))
    assert store.all()[0]["link"]["key"] == box
    broken[0] = False
    assert key_of(store, scan) == rows(env.pm)[0] != box


def test_a_save_does_not_touch_the_records(store, linked, env, monkeypatch):  # noqa: F811
    linked(entry(1))
    monkeypatch.setattr(CardScans, "_load", lambda self: pytest.fail("a save must not wait for the scans"))
    change(env.pm, move(1))
    assert (env.tmp / "scans" / scan_journal.JOURNAL).exists()


def test_a_crash_while_catching_up_does_nothing_twice(store, linked, env, monkeypatch):  # noqa: F811
    scan, box = linked(entry(1))
    change(env.pm, move(1))
    change(env.pm, move(1, "Shelf", "Box"))
    journal = env.tmp / "scans" / scan_journal.JOURNAL
    content = journal.read_bytes()
    assert key_of(store, scan) == box and not journal.exists()
    lines = len(history("card_scan", scan["scan_id"]))
    journal.write_bytes(content + b'\n{"half')
    assert key_of(store, scan) == box and len(history("card_scan", scan["scan_id"])) == lines
    assert not journal.exists()


def test_the_history_says_who_moved_the_copy(store, linked, env):  # noqa: F811
    from src.core.actor_context import Actor, acting_as
    scan, _ = linked(entry(1))
    with acting_as(Actor(kind="api_key", name="helper", source="api")):
        change(env.pm, move(1))
    store.all()
    line = history("card_scan", scan["scan_id"])[0]
    assert line["actor"]["name"] == "helper"
    assert line["correlation_id"] == next(e for e in history() if e["entity_type"].startswith("collection")
                                          and e["actor"]["name"] == "helper")["correlation_id"]


def test_a_backup_brings_back_scans_with_their_links(store, linked, env):  # noqa: F811
    scan, box = linked(entry(1))
    old_file = env.tmp / "scans" / "card_images" / "1.jpg"
    old_file.parent.mkdir()
    old_file.write_bytes(picture())
    bundle = str(env.tmp.parent / f"{env.tmp.name}.zip")
    backup_service.export_bundle(bundle, str(env.tmp))
    change(env.pm, move(1))
    store.delete(scan["scan_id"])
    backup_service.restore_bundle(bundle, str(env.tmp))
    module._folders.clear()  # the app starts again after a restore
    module._links_checked.clear()
    assert [record["scan_id"] for record in store.all()] == [scan["scan_id"]]
    assert key_of(store, scan) == box == rows(env.pm)[0]
    assert store.picture(scan["scan_id"]) and old_file.read_bytes() == picture()


def test_a_collection_file_replaced_from_outside_loosens_the_link_at_the_next_start(store, linked, env):  # noqa: F811
    scan, box = linked(entry(1))
    path = env.tmp / "collections" / FILE
    path.write_text(path.read_text().replace('"Box"', '"Attic"'))
    module._links_checked.clear()
    assert key_of(store, scan) is None


def age(env, scan, days):  # noqa: F811
    path = env.tmp / "scans" / "cards" / scan["scan_id"][:2] / f"{scan['scan_id']}.json"
    record = json.loads(path.read_text())
    record["deleted_at"] = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    path.write_text(json.dumps(record))
    module._folders.clear()
    module._last_purge.clear()
    return path


def later(store, hours):
    """The app has been running for so many more hours."""
    module._last_purge[store.records] = module.time.monotonic() - hours * 3600


def test_deleted_scans_wait_30_days_and_are_then_removed(store, env):  # noqa: F811
    scan, other = store.add(picture(), 1), store.add(picture(), 1)
    store.delete(scan["scan_id"])
    age(env, scan, 29)
    assert [record["scan_id"] for record in store.all(deleted=True)] == [scan["scan_id"]]
    assert len(store.all()) == 1
    assert store.bring_back(scan["scan_id"])["deleted_at"] is None
    store.delete(scan["scan_id"])
    path = age(env, scan, 31)
    assert len(store.all(deleted=True)) == 1  # the calendar says 30 days, the app has not run for so long yet
    later(store, 29 * 24)
    assert len(store.all(deleted=True)) == 1 and path.exists()
    later(store, 25)
    assert store.all(deleted=True) == [] and list(path.parent.glob(f"{scan['scan_id']}*")) == []
    assert store.picture(other["scan_id"])
    assert history("card_scan", scan["scan_id"])[0]["action"] == "remove"


# --------------------------------------------------------------------------- old pictures


def match(state="certain", **fields):
    values = {"card_id": 1, "variant_id": "v", "set_code": "LOB-001", "rarity": "Ultra Rare", "language": "EN",
              "first_edition": False, "image_id": 1, "read_code": "LOB-001", "other_name": None, "reasons": (),
              "suggestions": (), **fields}
    return SimpleNamespace(state=state, **values)


@pytest.fixture
def old(env):  # noqa: F811
    import hashlib

    def write(name="1(1).jpg", color="red"):
        path = env.tmp / "scans" / "card_images" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(picture(color))
        return SimpleNamespace(name=name, card_id=1, sha256=hashlib.sha256(picture(color)).hexdigest())
    return write


def test_a_certain_old_scan_gets_its_printing_and_its_only_copy(store, start, old, env):  # noqa: F811
    [key] = start(entry(3))
    scan = old()
    before = (env.tmp / "scans" / "card_images" / scan.name).stat()
    assert not store.settled(scan, 1)
    for _ in range(2):
        store.save(scan, match(), 1)
    [record] = store.all()
    assert record["state"] == "assigned" and record["link"]["key"] == key and record["date_from"] == "file"
    assert store.settled(scan, 2)
    assert store.picture(record["scan_id"])[0] == picture() and store.picture(record["scan_id"], small=True)
    after = (env.tmp / "scans" / "card_images" / scan.name).stat()
    assert (before.st_mtime_ns, before.st_size, before.st_ino) == (after.st_mtime_ns, after.st_size, after.st_ino)


def test_several_different_copies_of_the_printing_give_no_link(store, start, old):
    start(entry(1), entry(1, "Shelf"))
    store.save(old(), match(), 1)
    [record] = store.all()
    assert record["state"] == "assigned" and record["link"] is None


@pytest.mark.parametrize("unlike", [{"language": "DE", "set_code": "LOB-DE001"}, {"first_edition": True},
                                    {"rarity": "Rare"}, {"image_id": 1001}])
def test_a_copy_of_another_printing_is_not_linked(store, start, old, unlike):
    start(entry(1))
    store.save(old(), match(**unlike), 1)
    assert store.all()[0]["link"] is None


@pytest.mark.parametrize("found", [match("open", reasons=("two_rarities",)), match("other_card", other_name="Kuriboh"),
                                   match(first_edition=None), match(language=None), match(rarity=None)])
def test_what_is_not_certain_stays_open_and_a_newer_matcher_tries_again(store, start, old, found):
    start(entry(1))
    scan = old()
    store.save(scan, found, 1)
    [record] = store.all()
    assert record["state"] == "open" and record["printing"] is None and record["link"] is None
    assert store.settled(scan, 1) and not store.settled(scan, 2)
    store.save(scan, match(), 2)
    [record] = store.all()
    assert record["state"] == "assigned" and record["reasons"] == [] and record["read"] is None


def test_what_a_person_said_is_not_changed_by_the_job(store, start, old):
    start(entry(1))
    scan = old()
    store.save(scan, match("open"), 1)
    scan_id = store.all()[0]["scan_id"]
    store.assign(scan_id, 1, None)
    store.assign(scan_id, 1, {**match().__dict__, "rarity": "Rare"})
    store.save(scan, match(), 9)
    assert store.get(scan_id)["printing"]["rarity"] == "Rare"
    store.delete(scan_id)
    store.save(scan, match(), 10)
    assert store.all() == []


def test_a_file_with_new_content_is_a_new_scan(store, old):
    store.save(old(), match(), 1)
    new = old(color="blue")
    assert not store.settled(new, 1)
    store.save(new, match("open"), 1)
    [record] = store.all()
    assert record["sha256"] == new.sha256 and store.all(deleted=True) == []


def test_a_deleted_old_scan_is_only_hidden_forever(store, old, env):  # noqa: F811
    scan = old()
    store.save(scan, match(), 1)
    record = store.all()[0]
    store.delete(record["scan_id"])
    path = age(env, record, 400)
    assert len(store.all(deleted=True)) == 1
    later(store, 30 * 24)
    assert store.all() == store.all(deleted=True) == []
    assert path.exists() and (env.tmp / "scans" / "card_images" / scan.name).exists() and store.settled(scan, 1)


def test_no_picture_from_another_folder(store, old, env):  # noqa: F811
    store.save(old(), match(), 1)
    record = store.all()[0]
    (env.tmp / "scans" / "card_images" / "1(1).jpg").unlink()
    os.symlink(env.tmp / "collections", env.tmp / "scans" / "card_images" / "1(1).jpg")
    assert store.picture(record["scan_id"]) is None


# --------------------------------------------------------------------------- by hand


def test_moving_a_scan_to_a_copy(store, start, env):  # noqa: F811
    box, shelf = start(entry(1), entry(1, "Shelf", language="DE"))
    scan = store.add(picture(), 1)["scan_id"]
    assert store.link(scan, FILE, box)["state"] == "assigned"
    with pytest.raises(OtherPrinting):
        store.link(scan, FILE, shelf)
    assert store.get(scan)["link"]["key"] == box
    assert store.link(scan, None)["link"] is None and store.get(scan)["printing"]
    with pytest.raises(ScanError):
        store.link(scan, FILE, "nothing")


def test_undo_of_a_group_and_not_after_another_change(store, start, old):
    start(entry(1))
    with audit.batch("Matching old scans") as run:
        store.save(old("1.jpg"), match(), 1)
        store.save(old("1(1).jpg", "blue"), match(), 1)
    assert len(store.undo(run)) == 2
    assert {record["state"] for record in store.all()} == {"open"}
    assert store.settled(old("1.jpg"), 5)  # not done again by the job
    with audit.batch() as change_id:
        store.assign(store.all()[0]["scan_id"], 1, vars(match()))
    store.delete(store.all()[0]["scan_id"])
    store.delete(store.all()[0]["scan_id"])
    with pytest.raises(ScanError):
        store.undo(change_id)


@pytest.mark.parametrize("kind", ["user", "api_key"])
def test_undoing_the_saving_of_a_scan_hides_it_for_good_or_until_it_is_done_again(store, start, env, kind):  # noqa: F811
    from src.core.actor_context import Actor, acting_as
    [key] = start(entry())
    with audit.batch() as saving:
        scan = store.add(picture(), 1, link={"file": FILE, "key": key})
    with acting_as(Actor(kind=kind, name="x", source="api")):
        [hidden] = store.undo(saving)
    assert hidden["hidden"] and hidden["deleted_at"] is None
    assert store.all() == store.all(deleted=True) == []
    path = env.tmp / "scans" / "cards" / scan["scan_id"][:2] / f"{scan['scan_id']}.json"
    old = (datetime.now(timezone.utc) - timedelta(days=4000)).timestamp()
    for file in path.parent.iterdir():
        os.utime(file, (old, old))
    module._folders.clear()
    module._last_purge.clear()
    assert store.all() == [] and len(list(path.parent.glob(f"{scan['scan_id']}*"))) == 3
    undone = history("card_scan", scan["scan_id"])[0]
    assert undone["action"] == "undo" and undone["actor"]["kind"] == kind
    store.undo(undone["correlation_id"])
    [back] = store.all()
    assert back["printing"] == scan["printing"] and key_of(store, scan) == key
    store.undo(saving)  # and once more
    assert store.all() == []
    assert store.bring_back(scan["scan_id"])["hidden"] is False and len(store.all()) == 1


def test_undoing_a_bring_back_does_not_start_the_old_30_days_again(store, env):  # noqa: F811
    scan = store.add(picture(), 1)
    store.delete(scan["scan_id"])
    path = age(env, scan, 29)
    with audit.batch() as change_id:
        store.bring_back(scan["scan_id"])
    record = json.loads(path.read_text())
    record["trail"][-1]["before"]["deleted_at"] = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    path.write_text(json.dumps(record))  # as if two months had passed
    module._folders.clear()
    [undone] = store.undo(change_id)
    module._last_purge.clear()
    assert store.all() == [] and undone["hidden"] and undone["deleted_at"] is None and path.exists()


def test_undoing_a_deletion_shows_the_scan(store):
    scan = store.add(picture(), 1)
    with audit.batch() as change_id:
        store.delete(scan["scan_id"])
    store.undo(change_id)
    assert len(store.all()) == 1 and store.all(deleted=True) == []


def test_a_record_from_before_scans_could_be_hidden_is_read(store, env):  # noqa: F811
    scan = store.add(picture(), 1)
    path = env.tmp / "scans" / "cards" / scan["scan_id"][:2] / f"{scan['scan_id']}.json"
    path.write_text(json.dumps({name: value for name, value in scan.items() if name not in ("hidden", "redo")}))
    module._folders.clear()
    assert [one["scan_id"] for one in store.all()] == [scan["scan_id"]]
    assert store.delete(scan["scan_id"])["deleted_at"]


@pytest.mark.parametrize("moment", ["the folder is listed", "the records are put together"])
def test_what_is_written_while_another_request_reads_is_there_afterwards(store, monkeypatch, moment):
    first, second = "ab" + "0" * 30, "ab" + "1" * 30
    store.add(picture(), 1, scan_id=first)
    module._folders.clear()
    module._stores.clear()
    folder = os.path.join(store.records, "ab")
    reading, go_on = threading.Event(), threading.Event()
    listdir, look, index = os.listdir, os.stat, CardScans._index

    def wait_here():
        if threading.current_thread() is reader and not reading.is_set():
            reading.set()
            go_on.wait(10)

    def slow_listdir(path="."):
        names = listdir(path)
        if path == folder:
            wait_here()
        return names

    def slow_index(kept, record):
        wait_here()
        index(kept, record)

    def coarse_stat(path, *args, **kwargs):  # Linux moves the time stamp of a folder only every few milliseconds
        found = look(path, *args, **kwargs)
        return SimpleNamespace(st_mtime_ns=1, st_mode=found.st_mode) if path == folder else found

    def write():
        if moment == "the folder is listed":
            store.add(picture("blue"), 1, scan_id=second)
        else:
            store.delete(first)

    if moment == "the folder is listed":
        monkeypatch.setattr(os, "listdir", slow_listdir)
        monkeypatch.setattr(os, "stat", coarse_stat)
    else:
        monkeypatch.setattr(CardScans, "_index", staticmethod(slow_index))
    reader = threading.Thread(target=lambda: store.get(first))
    writer = threading.Thread(target=write)
    reader.start()
    assert reading.wait(10)
    writer.start()
    writer.join(1)  # it may have to wait for the reader
    go_on.set()
    reader.join(10)
    writer.join(10)
    assert not reader.is_alive() and not writer.is_alive()
    if moment == "the folder is listed":
        assert {record["scan_id"] for record in store.all()} == {first, second}
    else:
        assert store.get(first)["deleted_at"]


def test_a_record_changed_by_another_program_within_one_tick_of_the_clock_is_seen(store):
    scan_id = store.add(picture(), 1)["scan_id"]
    path = Path(store._path(scan_id))
    folder = path.parent
    young = time.time_ns() + 10 ** 10  # as young as a stamp can be, however slow this machine is
    os.utime(folder, ns=(young, young))
    assert store.get(scan_id)["deleted_at"] is None
    record = {**json.loads(path.read_text(encoding="utf-8")), "deleted_at": "2026-01-01T00:00:00Z"}
    changed = path.with_suffix(".new")
    changed.write_text(json.dumps(record), encoding="utf-8")
    os.replace(changed, path)
    os.utime(folder, ns=(young, young))  # the clock did not move between the two
    assert store.get(scan_id)["deleted_at"] == record["deleted_at"]
