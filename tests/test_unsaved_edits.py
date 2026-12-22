"""A save that fails is tried again, and at the latest offered at the next start (no edit is lost silently)."""

import asyncio
import errno
import inspect
import os

import pytest

from src.core.save_merge import SaveConflictError
from src.services import collection_autosave, unsaved_edits
from src.ui import save_conflict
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


def test_a_refused_save_is_not_repeated_but_kept_when_the_app_stops(files, monkeypatch):  # noqa: F811
    monkeypatch.setattr(collection_autosave, "RETRY_FIRST", 0.01)
    asked = []
    monkeypatch.setattr(save_conflict, "_ask", lambda *args, **_kw: asked.append(args))
    go_into_conflict(files, flush_first=True)
    assert len(asked) == 1
    (kept,) = unsaved_edits.waiting(files.pm)
    with pytest.raises(SaveConflictError):
        unsaved_edits.restore(files.pm, files.log, kept["name"])


def go_into_conflict(files, flush_first=False, answer=None):  # noqa: F811
    """This page sets Played, someone else saved Damaged; then the app stops."""
    async def go():
        tab = await files.open("collection", "a.json")
        other = files.pm.load_collection("a.json")
        stacks(other)[0].condition = "Damaged"
        files.pm.save_collection(other, "a.json")
        tab.edit(condition="Played")
        if flush_first or answer:
            assert not await tab.page.flush_pending_save()
            await asyncio.sleep(0.05)
        if answer:
            await click(files.ui, answer)
        await collection_autosave.flush_all()

    asyncio.run(go())


def test_a_conflict_first_seen_when_the_app_stops_is_kept(files):  # noqa: F811
    go_into_conflict(files)
    assert [k["collection"] for k in unsaved_edits.waiting(files.pm)] == ["a.json"]
    assert stacks(files.on_disk("a.json"))[0].condition == "Damaged"


@pytest.mark.parametrize("answer, saved, kept", [("Cancel", "Damaged", 1), ("Reload", "Damaged", 0),
                                                 ("Overwrite with mine", "Played", 0)])
def test_only_an_unanswered_conflict_is_kept(files, answer, saved, kept):  # noqa: F811
    go_into_conflict(files, answer=answer)
    assert stacks(files.on_disk("a.json"))[0].condition == saved
    assert len(unsaved_edits.waiting(files.pm)) == kept


def test_edits_of_another_file_are_never_kept_for_this_one(files):  # noqa: F811
    async def go():
        page = (await files.open("collection", "a.json")).page
        page.autosave.mark_unsaved(files.pm.load_collection("a.json"), "b.json")
        await collection_autosave.flush_all()

    asyncio.run(go())
    assert unsaved_edits.waiting(files.pm) == [] and copies(files.on_disk("b.json")) == 9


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
    name = fail_until_stopped(files, disk)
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
    name = fail_until_stopped(files, disk)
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
    name = fail_until_stopped(files, disk)
    disk.full = True
    with pytest.raises(OSError):
        unsaved_edits.restore(files.pm, files.log, name)
    disk.full = False
    assert [k["interrupted"] for k in unsaved_edits.waiting(files.pm)] == [False]
    unsaved_edits.restore(files.pm, files.log, name)
    assert copies(files.on_disk("a.json")) == 7


def test_a_damaged_file_is_shown_and_hides_no_other(files, disk):  # noqa: F811
    good = fail_until_stopped(files, disk)
    damaged = ["", "{", "[]", "null", "[" * 100_000, '{"collection":"a.json"}', '{"collection":"a.json","content":1,"base":null}',
               '{"collection":"a.json","content":{"name":"q"},"base":{}}', '{"collection":5,"content":{"name":"q"}}']
    for i, text in enumerate(damaged):
        (files.tmp / "collections" / f"a.json.{i}.unsaved").write_text(text)
    (files.tmp / "collections" / "a.json.x.unsaved").write_bytes(b"\xff\xfe")
    kept = unsaved_edits.waiting(files.pm)
    assert len(kept) == len(damaged) + 2
    assert [k["name"] for k in kept if k["collection"]] == [good]
    save_conflict.unsaved_edits_banner()
    labels = [str(call.args[0]) for call in files.ui.label.call_args_list]
    assert sum("cannot be read" in text for text in labels) == len(damaged) + 1
    assert any("a.json.0.unsaved" in text for text in labels)
    assert len(buttons(files.ui, "Save them now")) == 1  # nothing to save in the damaged ones


# --------------------------------------------------------------------------- the banner's own buttons


def buttons(ui, text):
    return [call.kwargs["on_click"] for call in ui.button.call_args_list if call.args and call.args[0] == text]


async def click(ui, text):
    """Click the newest button with this text (the confirm button of the banner has none at first)."""
    result = buttons(ui, text)[-1]()
    if inspect.isawaitable(result):
        await result


def question(ui):
    return str(ui.label.return_value.classes.return_value.set_text.call_args.args[0])


def use_banner(files, *clicks):  # noqa: F811
    files.ui.reset_mock()
    files.ui.context.client.__exit__.return_value = False
    save_conflict.unsaved_edits_banner()

    async def go():
        for text in clicks:
            await click(files.ui, text)

    asyncio.run(go())


CONFIRM = ""


def test_banner_saves(files, disk):  # noqa: F811
    fail_until_stopped(files, disk)
    use_banner(files, "Save them now")
    assert copies(files.on_disk("a.json")) == 7 and unsaved_edits.waiting(files.pm) == []
    files.ui.navigate.reload.assert_called_once()


def test_banner_saves_anyway_after_a_conflict(files):  # noqa: F811
    go_into_conflict(files)
    use_banner(files, "Save them now")
    assert "Saving anyway" in question(files.ui) and len(unsaved_edits.waiting(files.pm)) == 1
    use_banner(files, "Save them now", CONFIRM)
    assert stacks(files.on_disk("a.json"))[0].condition == "Played" and unsaved_edits.waiting(files.pm) == []


def test_banner_cancel_changes_nothing(files):  # noqa: F811
    go_into_conflict(files)
    use_banner(files, "Save them now", "Cancel")
    files.ui.dialog.return_value.__enter__.return_value.close.assert_called()
    assert stacks(files.on_disk("a.json"))[0].condition == "Damaged" and len(unsaved_edits.waiting(files.pm)) == 1


def test_banner_discards_only_after_the_question(files, disk):  # noqa: F811
    fail_until_stopped(files, disk)
    use_banner(files, "Discard")
    assert "cannot be undone" in question(files.ui) and len(unsaved_edits.waiting(files.pm)) == 1
    use_banner(files, "Discard", CONFIRM)
    assert unsaved_edits.waiting(files.pm) == [] and copies(files.on_disk("a.json")) == 1


def test_banner_says_saved_if_only_the_removal_failed_and_asks_before_saving_again(files, disk, stuck):  # noqa: F811
    fail_until_stopped(files, disk)
    use_banner(files, "Save them now")
    assert "are saved" in str(files.ui.label.call_args.args[0]) and "Not saved" not in shown(files.ui)
    use_banner(files, "Save them now")
    assert "count added copies twice" in question(files.ui) and copies(files.on_disk("a.json")) == 7


def test_banner_tells_a_failure(files, disk):  # noqa: F811
    fail_until_stopped(files, disk)
    disk.full = True
    use_banner(files, "Save them now")
    assert "Not saved" in shown(files.ui) and len(unsaved_edits.waiting(files.pm)) == 1
