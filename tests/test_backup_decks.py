"""A backup has every deck, also of a moment when decks are moved, and it can always be restored."""

import json
import os
import threading
import zipfile

import pytest

from src.core.models import Deck
from src.core.persistence import PersistenceManager
from src.services import backup_service
from src.services.deck_library import DeckLibraryService


@pytest.fixture
def library(tmp_path):
    data = tmp_path / "data"
    (data / "collections").mkdir(parents=True)
    (data / "decks").mkdir()
    return DeckLibraryService(PersistenceManager(data_dir=str(data / "collections"), decks_dir=str(data / "decks")))


def export(tmp_path, name="b.zip"):
    path = tmp_path / "out" / name
    manifest = backup_service.export_bundle(str(path), str(tmp_path / "data"), check_overlay=False)
    with zipfile.ZipFile(path) as bundle:
        return manifest, {n.removeprefix("data/"): bundle.read(n).decode() for n in bundle.namelist() if "/decks/" in n}


def is_packed_now(rel, options):
    """The files are listed twice: once for those that are copied together, once for the rest."""
    return (options.get("include_images") is False) == backup_service._belongs_together(rel)


def test_a_deck_that_moves_during_a_backup_is_in_it_with_its_notes(library, tmp_path, monkeypatch):
    library.add_deck(Deck(main=[1]), "First", "A")
    library.add_deck(Deck(main=[2]), "D", "Z")
    library.set_notes("D", "mine", "Z")
    listed, moving = backup_service.iter_data_files, []

    def move_while_listing(*args, **kwargs):
        for rel, path in listed(*args, **kwargs):
            yield rel, path
            if rel == "decks/A/First.ydk" and not moving and is_packed_now(rel, kwargs):  # A is done, Z is not
                moving.append(threading.Thread(target=library.move_deck, args=("D", "Z", "A")))
                moving[0].start()
                moving[0].join(0.5)

    monkeypatch.setattr(backup_service, "iter_data_files", move_while_listing)
    _manifest, decks = export(tmp_path)
    moving[0].join()
    found = [name for name in decks if name.endswith("/D.ydk")]
    assert len(found) == 1
    details = json.loads(decks["decks/.deck_library.json"])["decks"]
    assert details[found[0].removeprefix("decks/")]["notes"] == "mine"
    assert os.path.exists(tmp_path / "data" / "decks" / "A" / "D.ydk")


@pytest.mark.parametrize("gone", ["decks/B.ydk", "decks/B.txt"])
def test_a_file_that_vanishes_does_not_end_a_backup(library, tmp_path, monkeypatch, gone):
    for name in "ABC":
        library.add_deck(Deck(main=[1]), name)
    (tmp_path / "data" / "decks" / "B.txt").write_text("")
    listed = backup_service.iter_data_files

    def vanish(*args, **kwargs):
        for rel, path in listed(*args, **kwargs):
            if rel == gone and is_packed_now(rel, kwargs):
                os.remove(path)
            yield rel, path

    monkeypatch.setattr(backup_service, "iter_data_files", vanish)
    manifest, decks = export(tmp_path)
    assert gone not in decks and {"decks/A.ydk", "decks/C.ydk"} <= set(decks)
    assert gone not in [entry["path"] for entry in manifest["files"]]
    assert backup_service.verify_bundle(str(tmp_path / "out" / "b.zip"))["files"] == len(manifest["files"])


@pytest.mark.skipif(os.sep == "\\", reason="no such name on Windows")
def test_a_name_that_cannot_be_restored_is_left_out_and_told(library, tmp_path):
    library.add_deck(Deck(main=[1]), "A")
    (tmp_path / "data" / "decks" / "odd\\name.ydk").write_text("#main\n1\n")
    manifest, decks = export(tmp_path)
    assert [entry["path"] for entry in manifest["left_out"]] == ["decks/odd\\name.ydk"]
    assert backup_service.left_out_files(str(tmp_path / "data")) == manifest["left_out"]
    restored = tmp_path / "restored"
    assert backup_service.restore_bundle(str(tmp_path / "out" / "b.zip"), str(restored))["verified"]
    assert (restored / "decks" / "A.ydk").exists()


def test_two_names_that_are_one_on_a_mac_do_not_spoil_a_backup(library, tmp_path, monkeypatch):
    library.add_deck(Deck(main=[1]), "A")
    path = str(tmp_path / "data" / "decks" / "A.ydk")
    monkeypatch.setattr(backup_service, "iter_data_files", lambda *a, **k: [("decks/A.ydk", path), ("decks/a.ydk", path)])
    manifest, decks = export(tmp_path)
    assert [entry["path"] for entry in manifest["left_out"]] == ["decks/a.ydk"]
    backup_service.verify_bundle(str(tmp_path / "out" / "b.zip"))


def test_a_deck_that_another_process_moves_during_a_backup_is_in_it(library, tmp_path, monkeypatch):
    for name in ("First", "Second"):
        library.add_deck(Deck(main=[1]), name, "Z")
    decks_dir, copy2, moves = tmp_path / "data" / "decks", backup_service.shutil.copy2, []

    def copy_while_moving(source, target):
        result = copy2(source, target)
        if source.endswith("First.ydk") and not moves:  # another process knows nothing of our lock
            (decks_dir / "A").mkdir()
            os.replace(decks_dir / "Z" / "Second.ydk", decks_dir / "A" / "Second.ydk")
            moves.append(1)
        return result

    monkeypatch.setattr(backup_service.shutil, "copy2", copy_while_moving)
    _manifest, decks = export(tmp_path)
    assert moves and {name for name in decks if name.endswith(".ydk")} == {"decks/Z/First.ydk", "decks/A/Second.ydk"}


def test_no_backup_that_only_looks_complete_while_decks_never_stand_still(library, tmp_path, monkeypatch):
    library.add_deck(Deck(main=[1]), "First", "main")
    copy2, count = backup_service.shutil.copy2, iter(range(10**6))

    def copy_and_change(source, target):
        if source.endswith("First.ydk"):
            os.utime(source, ns=(next(count), next(count)))
        return copy2(source, target)

    monkeypatch.setattr(backup_service.shutil, "copy2", copy_and_change)
    monkeypatch.setattr(backup_service, "DECK_TRIES", 3)
    with pytest.raises(backup_service.BackupError, match="keeps changing decks"):
        export(tmp_path)
    assert os.listdir(tmp_path / "out") == []


@pytest.mark.parametrize("damage", [{"missing_since": "long ago"}, {"missing_since": None}, {"cover_card_id": ""}, {"cover_card_id": []}, {"cover_card_id": {}}])
def test_damaged_details_of_one_deck_do_not_hide_the_others(library, tmp_path, damage):
    for name in ("Good", "Bad"):
        library.add_deck(Deck(main=[1]), name, "main")
        library.set_notes(name, "mine", "main")
    path = tmp_path / "data" / "decks" / ".deck_library.json"
    details = json.loads(path.read_text())
    details["decks"]["main/Bad.ydk"].update(damage)
    path.write_text(json.dumps(details))
    fresh = DeckLibraryService(PersistenceManager(data_dir=str(tmp_path / "data" / "collections"), decks_dir=str(tmp_path / "data" / "decks")))
    assert {entry.filename: entry.notes for entry in fresh.list_deck_entries()}["Good.ydk"] == "mine"
    assert len(fresh.list_deck_entries()) == 2


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_restored_deck_keeps_the_time_it_was_last_changed(library, tmp_path, mode):
    library.add_deck(Deck(main=[1]), "Old")
    then = 1_700_000_000
    os.utime(tmp_path / "data" / "decks" / "Old.ydk", (then, then))
    export(tmp_path)
    restored = tmp_path / "restored"
    backup_service.restore_bundle(str(tmp_path / "out" / "b.zip"), str(restored), mode=mode)
    assert abs(os.path.getmtime(restored / "decks" / "Old.ydk") - then) <= 2  # a zip file knows even seconds
