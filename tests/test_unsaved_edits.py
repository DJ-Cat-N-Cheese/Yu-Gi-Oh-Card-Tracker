"""A save that fails is tried again, and at the latest offered at the next start (no edit is lost silently)."""

import contextlib
import errno
import os
import threading

import pytest

from src.core.save_merge import SaveConflictError
from src.services import unsaved_edits
from tests.collection_env import copies, env, stacks  # noqa: F401
from tests.test_collection_file_guard import files  # noqa: F401


@pytest.fixture
def disk(files, monkeypatch):  # noqa: F811
    """A disk that can be full, for collection files only."""
    real = files.pm._atomic_write_text

    class Disk:
        full = False
        attempts = 0

    def write(path, writer):
        if path.endswith(".json") and Disk.full:
            Disk.attempts += 1
            raise OSError(errno.ENOSPC, "No space left on device")
        real(path, writer)

    monkeypatch.setattr(files.pm, "_atomic_write_text", write)
    return Disk


def keep(files, **changes):  # noqa: F811
    """What a version with the pages of that time left behind: edits it could not save before it stopped."""
    col = files.pm.load_collection("a.json")
    for field, value in (changes or {"quantity": 7}).items():
        setattr(stacks(col)[0], field, value)
    unsaved_edits.keep(files.pm, col, "a.json")
    (kept,) = unsaved_edits.waiting(files.pm)
    assert kept["collection"] == "a.json" and copies(files.on_disk("a.json")) == 1
    assert sorted(files.pm.list_collections()) == ["a.json", "b.json"]
    return kept["name"]


def test_what_cannot_be_saved_at_the_end_is_offered_at_the_next_start(files, disk):  # noqa: F811
    name = keep(files)
    other = files.pm.load_collection("a.json")
    other.description = "changed since"
    files.pm.save_collection(other, "a.json")
    assert unsaved_edits.restore(files.pm, files.log, name) == "a.json"
    saved = files.on_disk("a.json")
    assert copies(saved) == 7 and saved.description == "changed since"
    assert unsaved_edits.waiting(files.pm) == []
    assert files.log.get_last_change("a.json")["description"] == "Edits kept from the last run"
    with pytest.raises(FileNotFoundError):  # a second click does nothing
        unsaved_edits.restore(files.pm, files.log, name)


def test_kept_edits_never_overwrite_newer_ones_unasked(files, disk):  # noqa: F811
    name = keep(files, condition="Played")
    other = files.pm.load_collection("a.json")
    stacks(other)[0].condition = "Damaged"
    files.pm.save_collection(other, "a.json")
    with pytest.raises(SaveConflictError) as conflict:
        unsaved_edits.restore(files.pm, files.log, name)
    assert stacks(files.on_disk("a.json"))[0].condition == "Damaged" and len(unsaved_edits.waiting(files.pm)) == 1
    unsaved_edits.restore(files.pm, files.log, name, force=True, confirmed=conflict.value)
    assert [(e.condition, e.quantity) for e in stacks(files.on_disk("a.json"))] == [("Played", 1)]


def test_only_recovery_files_can_be_read_or_discarded(files, disk):  # noqa: F811
    name = keep(files)
    for wrong in ("a.json", f"../{name}", "../../x.unsaved"):
        with pytest.raises(ValueError):
            unsaved_edits.discard(files.pm, wrong)
    unsaved_edits.discard(files.pm, name)
    assert unsaved_edits.waiting(files.pm) == [] and copies(files.on_disk("a.json")) == 1


# --------------------------------------------------------------------------- never twice


@pytest.fixture
def stuck(monkeypatch):
    """The recovery file cannot be removed (Windows: another program has it open)."""
    real = os.remove

    def remove(path, *args, **kwargs):
        if str(path).endswith(".unsaved"):
            raise PermissionError(errno.EACCES, "in use", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(unsaved_edits.os, "remove", remove)


def test_edits_are_not_applied_twice_if_the_file_cannot_be_removed(files, disk, stuck):  # noqa: F811
    name = keep(files)
    with pytest.raises(unsaved_edits.SavedButNotRemovedError, match="are saved"):
        unsaved_edits.restore(files.pm, files.log, name)
    with pytest.raises(FileNotFoundError):
        unsaved_edits.restore(files.pm, files.log, name)
    (left,) = unsaved_edits.waiting(files.pm)
    assert left["interrupted"]
    with pytest.raises(unsaved_edits.InterruptedSaveError):
        unsaved_edits.restore(files.pm, files.log, left["name"])
    assert copies(files.on_disk("a.json")) == 7


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_crash_while_saving_is_never_followed_by_a_silent_second_save(files, disk, monkeypatch, when):  # noqa: F811
    name = keep(files)
    real = unsaved_edits.save_and_log

    def crash(*args, **kwargs):
        if when == "after":
            real(*args, **kwargs)
        monkeypatch.setattr(unsaved_edits.os, "rename", lambda *_a: None)  # a dead process cleans nothing up
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(unsaved_edits, "save_and_log", crash)
        with pytest.raises(KeyboardInterrupt):
            unsaved_edits.restore(files.pm, files.log, name)
    (left,) = unsaved_edits.waiting(files.pm)
    with pytest.raises(unsaved_edits.InterruptedSaveError):
        unsaved_edits.restore(files.pm, files.log, left["name"])
    assert copies(files.on_disk("a.json")) == (1 if when == "before" else 7)
    if when == "before":  # the user looked and says that they are missing
        unsaved_edits.restore(files.pm, files.log, left["name"], despite_interruption=True)
        assert copies(files.on_disk("a.json")) == 7 and unsaved_edits.waiting(files.pm) == []


def test_a_save_that_fails_again_can_simply_be_repeated(files, disk):  # noqa: F811
    name = keep(files)
    disk.full = True
    with pytest.raises(OSError):
        unsaved_edits.restore(files.pm, files.log, name)
    disk.full = False
    assert [k["interrupted"] for k in unsaved_edits.waiting(files.pm)] == [False]
    unsaved_edits.restore(files.pm, files.log, name)
    assert copies(files.on_disk("a.json")) == 7


def test_a_damaged_file_is_shown_and_hides_no_other(files, disk):  # noqa: F811
    good = keep(files)
    damaged = ["", "{", "[]", "null", "[" * 100_000, '{"collection":"a.json"}', '{"collection":"a.json","content":1,"base":null}',
               '{"collection":"a.json","content":{"name":"q"},"base":{}}', '{"collection":5,"content":{"name":"q"}}']
    for i, text in enumerate(damaged):
        (files.tmp / "collections" / f"a.json.{i}.unsaved").write_text(text)
    (files.tmp / "collections" / "a.json.x.unsaved").write_bytes(b"\xff\xfe")
    kept = unsaved_edits.waiting(files.pm)
    assert len(kept) == len(damaged) + 2
    assert [k["name"] for k in kept if k["collection"]] == [good]


@pytest.mark.parametrize("saved", [False, True])
def test_a_file_that_is_being_saved_keeps_its_name_in_the_list(files, disk, monkeypatch, saved):  # noqa: F811
    """The page that waits for the answer looks for the file it has opened; under another name it would close its window."""
    name = keep(files)
    held, go_on, listing, listed = threading.Event(), threading.Event(), threading.Event(), []

    def slow(persistence, *args, **kwargs):
        held.set()
        assert go_on.wait(10)
        if saved:
            return []
        raise SaveConflictError("a.json", [])

    monkeypatch.setattr(unsaved_edits, "save_and_log", slow)

    def save():
        with contextlib.suppress(SaveConflictError):
            unsaved_edits.restore(files.pm, files.log, name)

    def look():
        listing.set()
        listed.append(unsaved_edits.waiting(files.pm))

    saving, looking = threading.Thread(target=save), threading.Thread(target=look)
    saving.start()
    assert held.wait(10) and not os.path.exists(os.path.join(files.pm.data_dir, name))
    looking.start()
    assert listing.wait(10)
    looking.join(0.3)
    go_on.set()
    saving.join(10)
    looking.join(10)
    assert listed == [[] if saved else [{"name": name, "collection": "a.json", "interrupted": False, "problem": None, "why": None}]]


def test_a_file_renamed_right_after_the_look_into_the_folder_is_not_left_out(files, disk, monkeypatch):  # noqa: F811
    name = keep(files)
    real, path = os.listdir, os.path.join(files.pm.data_dir, name)
    left_over = name[:-len(unsaved_edits.SUFFIX)] + unsaved_edits.SAVING

    def listdir(folder):
        found = real(folder)
        if os.path.exists(path):
            os.rename(path, os.path.join(files.pm.data_dir, left_over))
        return found

    monkeypatch.setattr(os, "listdir", listdir)
    assert unsaved_edits.waiting(files.pm) == [{"name": left_over, "collection": "a.json", "interrupted": True, "problem": None, "why": None}]
