"""A save that fails is tried again, and at the latest offered at the next start (no edit is lost silently)."""

import asyncio
import errno
import inspect

import pytest

from src.core.save_merge import SaveConflictError
from src.services import collection_autosave, unsaved_edits
from tests.page_env import KINDS, copies, pages, shown, stacks  # noqa: F401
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
    monkeypatch.setattr(collection_autosave, "RETRY_FIRST", 0.02)
    monkeypatch.setattr(collection_autosave, "RETRY_LONGEST", 0.08)
    return Disk


@pytest.mark.parametrize("kind", KINDS)
def test_a_failed_save_is_repeated_until_it_works(files, disk, kind):  # noqa: F811
    async def go():
        tab = await files.open(kind, "a.json")
        disk.full = True
        tab.edit(quantity=7)
        await asyncio.sleep(0.4)
        assert disk.attempts >= 3 and copies(files.on_disk("a.json")) == 1
        assert shown(files.ui).count("Not saved yet") == 1  # told once, not with every attempt
        disk.full = False
        await asyncio.sleep(0.2)
        assert copies(files.on_disk("a.json")) == 7 and "Saved now" in shown(files.ui)
        attempts = disk.attempts
        await asyncio.sleep(0.2)
        assert disk.attempts == attempts and not collection_autosave._with_unsaved_edits

    asyncio.run(go())


@pytest.mark.parametrize("kind", KINDS)
def test_a_failed_save_is_tried_again_when_the_app_stops(files, disk, kind, monkeypatch):  # noqa: F811
    monkeypatch.setattr(collection_autosave, "RETRY_FIRST", 60)

    async def go():
        tab = await files.open(kind, "a.json")
        disk.full = True
        tab.edit(quantity=7)
        await tab.switch("b.json")
        assert tab.filename == "a.json" and copies(tab.collection) == 7
        disk.full = False
        await collection_autosave.flush_all()
        assert copies(files.on_disk("a.json")) == 7 and unsaved_edits.waiting(files.pm) == []

    asyncio.run(go())


def fail_until_stopped(files, disk, **changes):  # noqa: F811
    async def go():
        tab = await files.open("collection", "a.json")
        disk.full = True
        tab.edit(**(changes or {"quantity": 7}))
        await tab.page.flush_pending_save()
        await collection_autosave.flush_all()
        disk.full = False

    asyncio.run(go())
    (kept,) = unsaved_edits.waiting(files.pm)
    assert kept["collection"] == "a.json" and copies(files.on_disk("a.json")) == 1
    assert sorted(files.pm.list_collections()) == ["a.json", "b.json"]
    return kept["name"]


def test_what_cannot_be_saved_at_the_end_is_offered_at_the_next_start(files, disk):  # noqa: F811
    name = fail_until_stopped(files, disk)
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


def test_the_shutdown_hook_takes_no_argument():
    """NiceGUI passes its app to a shutdown hook that accepts one (found with a running app)."""
    assert not inspect.signature(collection_autosave.flush_all).parameters


def test_kept_edits_never_overwrite_newer_ones_unasked(files, disk):  # noqa: F811
    name = fail_until_stopped(files, disk, condition="Played")
    other = files.pm.load_collection("a.json")
    stacks(other)[0].condition = "Damaged"
    files.pm.save_collection(other, "a.json")
    with pytest.raises(SaveConflictError) as conflict:
        unsaved_edits.restore(files.pm, files.log, name)
    assert stacks(files.on_disk("a.json"))[0].condition == "Damaged" and len(unsaved_edits.waiting(files.pm)) == 1
    unsaved_edits.restore(files.pm, files.log, name, force=True, confirmed=conflict.value)
    assert [(e.condition, e.quantity) for e in stacks(files.on_disk("a.json"))] == [("Played", 1)]


def test_only_recovery_files_can_be_read_or_discarded(files, disk):  # noqa: F811
    name = fail_until_stopped(files, disk)
    for wrong in ("a.json", f"../{name}", "../../x.unsaved"):
        with pytest.raises(ValueError):
            unsaved_edits.discard(files.pm, wrong)
    unsaved_edits.discard(files.pm, name)
    assert unsaved_edits.waiting(files.pm) == [] and copies(files.on_disk("a.json")) == 1


def test_a_refused_save_waits_for_the_user_and_is_not_repeated(monkeypatch):
    calls = []

    async def write(_collection, filename):
        calls.append(filename)
        raise SaveConflictError(filename, ["x"])

    monkeypatch.setattr(collection_autosave, "RETRY_FIRST", 0.01)

    async def go():
        autosave = collection_autosave.CollectionAutosave(write)
        autosave.mark_unsaved(object(), "a.json")
        with pytest.raises(SaveConflictError):
            await autosave.flush()
        await asyncio.sleep(0.05)
        await collection_autosave.flush_all()
        assert calls == ["a.json"] and autosave.pending

    asyncio.run(go())
