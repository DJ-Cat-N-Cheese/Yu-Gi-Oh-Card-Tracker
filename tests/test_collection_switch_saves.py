"""Pending edits and switching collections (#583): a save writes the collection it
was scheduled for, to the file it was scheduled for, whatever the user does next."""

import asyncio
from types import SimpleNamespace

import pytest

from src.services import collection_autosave
from src.ui import save_conflict
from tests.page_env import KINDS, copies, make, owned, pages, shown  # noqa: F401


@pytest.fixture(params=KINDS)
def kind(request):
    return request.param


@pytest.fixture
def files(pages):
    for name, quantity in (("a", 1), ("b", 9)):
        pages.pm.save_collection(make(name.upper(), owned(1, {"quantity": quantity})), f"{name}.json")
    pages.content = lambda: {f: (c := pages.on_disk(f)).name + str(copies(c)) for f in pages.pm.list_collections()}
    return pages


def slow_load(env, monkeypatch, delays):
    """Loading takes ``delays[file]`` seconds."""
    import time
    load = env.pm.load_collection

    def slow(name):
        time.sleep(delays.get(name, 0))
        return load(name)

    monkeypatch.setattr(env.pm, "load_collection", slow)


def test_switching_saves_the_waiting_edit_first(files, kind):
    async def go():
        tab = await files.open(kind, "a.json")
        tab.edit(quantity=5)
        await tab.switch("b.json")
        assert files.content() == {"a.json": "A5", "b.json": "B9"}
        assert copies(tab.collection) == 9
        assert files.log.get_last_change("a.json")["quantity"] == 4 and not files.log.get_last_change("b.json")

    asyncio.run(go())


def test_a_save_due_while_the_next_collection_loads_goes_to_its_own_file(files, kind, monkeypatch):
    async def go():
        tab = await files.open(kind, "a.json")
        slow_load(files, monkeypatch, {"b.json": 0.2})
        tab.edit(quantity=5)
        await tab.switch("b.json")
        await asyncio.sleep(0.15)
        assert files.content() == {"a.json": "A5", "b.json": "B9"}

    asyncio.run(go())


def test_quick_a_b_a_shows_a_and_keeps_every_edit(files, kind, monkeypatch):
    """B loads slowly and finishes last: it must not appear under A's name."""
    async def go():
        tab = await files.open(kind, "a.json")
        slow_load(files, monkeypatch, {"b.json": 0.2})
        tab.edit(quantity=5)
        to_b = asyncio.create_task(tab.switch("b.json"))
        await asyncio.sleep(0.05)
        await tab.switch("a.json")
        await to_b
        assert tab.filename == "a.json" and copies(tab.collection) == 5
        tab.edit(quantity=6)
        await asyncio.sleep(0.2)
        assert files.content() == {"a.json": "A6", "b.json": "B9"}

    asyncio.run(go())


def test_no_edit_is_possible_while_a_collection_loads(files, kind, monkeypatch):
    async def go():
        tab = await files.open(kind, "a.json")
        slow_load(files, monkeypatch, {"b.json": 0.15})
        switching = asyncio.create_task(tab.switch("b.json"))
        await asyncio.sleep(0.05)
        assert tab.page.editing() is None
        await switching
        assert tab.page.editing()[1] == "b.json"

    asyncio.run(go())


def test_a_failed_load_leaves_no_collection_under_the_new_name(files, kind):
    async def go():
        tab = await files.open(kind, "a.json")
        path = files.tmp / "collections" / "b.json"
        path.write_text("{broken")
        await tab.switch("b.json")
        assert tab.collection is None and tab.page.editing() is None
        assert path.read_text() == "{broken"
        assert "Expecting property name" in shown(files.ui)
        await tab.switch("a.json")  # and the page works again
        assert copies(tab.collection) == 1

    asyncio.run(go())


def test_an_edit_that_cannot_be_saved_stops_the_switch(files, kind, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    async def go():
        tab = await files.open(kind, "a.json")
        with monkeypatch.context() as broken:
            broken.setattr(files.pm, "_atomic_write_text", full)
            tab.edit(quantity=5)
            await tab.switch("b.json")
            assert tab.filename == "a.json" and copies(tab.collection) == 5  # still there to be saved
            assert "not switched" in shown(files.ui)
            assert files.log.get_last_change("a.json") is None
        await tab.switch("b.json")
        assert files.content() == {"a.json": "A5", "b.json": "B9"}

    asyncio.run(go())


def test_edits_before_and_during_a_save_are_all_saved(files, kind, monkeypatch):
    import time
    write = files.pm._atomic_write_text

    async def go():
        tab = await files.open(kind, "a.json")
        monkeypatch.setattr(files.pm, "_atomic_write_text", lambda *a: (time.sleep(0.1), write(*a)))
        tab.edit(quantity=5)
        saving = asyncio.create_task(tab.page.flush_pending_save())
        await asyncio.sleep(0.04)
        tab.edit(quantity=7)  # while the first save is being written
        assert await saving
        assert files.content()["a.json"] == "A5"
        await asyncio.sleep(0.4)
        assert files.content()["a.json"] == "A7"
        assert [c["quantity"] for c in files.log.load_history("a.json")] == [4, 2]

    asyncio.run(go())


def test_closing_the_tab_does_not_lose_the_edit(files, kind):
    async def go():
        tab = await files.open(kind, "a.json")
        tab.edit(quantity=5)
        files.ui.context.client.__enter__.side_effect = RuntimeError("client deleted")
        files.ui.notify.side_effect = RuntimeError("client deleted")
        tab.page._save_client = None  # nothing but the autosave registry holds the page now
        del tab
        await asyncio.sleep(0.25)
        assert files.content()["a.json"] == "A5"

    asyncio.run(go())


def test_stopping_the_app_saves_waiting_edits(files, kind, monkeypatch):
    monkeypatch.setattr(collection_autosave, "SAVE_DELAY", 60)

    async def go():
        tab = await files.open(kind, "a.json")
        tab.edit(quantity=5)
        await collection_autosave.flush_all()
        assert files.content()["a.json"] == "A5"

    asyncio.run(go())


def test_the_save_at_shutdown_really_runs(files, monkeypatch):
    """NiceGUI skips ``run.io_bound`` while it stops and returns ``None``: the save
    was reported as done, but nothing was written (found with a running app)."""
    from nicegui import core, run

    from src.services import async_utils

    monkeypatch.setattr(async_utils, "run", run)
    monkeypatch.setattr(core, "app", SimpleNamespace(is_stopping=True))
    monkeypatch.setattr(save_conflict, "io_bound", async_utils.io_bound)

    async def go():
        tab = await files.open("collection", "a.json")
        tab.edit(quantity=5)
        await collection_autosave.flush_all()
        assert files.content()["a.json"] == "A5"

    asyncio.run(go())


def test_two_tabs_on_different_pages_keep_both_edits(files):
    async def go():
        files.pm.save_collection(make("C", owned(1, {"quantity": 1}), owned(2, {"quantity": 1}, code="TST-EN002")),
                                 "c.json")
        one, two = await files.open("collection", "c.json"), await files.open("storage", "c.json")
        one.edit(quantity=5)
        col, name = two.page.editing()
        two.page.record(col, name, [2], lambda: setattr(col.cards[1].variants[0].entries[0], "quantity", 3), "Edited")
        two.page.schedule_collection_save(col, name)
        await asyncio.sleep(0.4)
        assert [e.variants[0].total_quantity for e in files.on_disk("c.json").cards] == [5, 3]

    asyncio.run(go())


def test_two_tabs_cannot_undo_the_same_change_twice(files):
    async def go():
        one, two = await files.open("collection", "a.json"), await files.open("bulk_add", "a.json")
        for quantity in (5, 7):
            one.edit(quantity=quantity)
            await one.page.flush_pending_save()
        await asyncio.gather(one.undo(), two.undo())
        assert files.content()["a.json"] == "A1"
        assert files.log.load_history("a.json") == []
        assert not await one.undo()

    asyncio.run(go())


def test_undo_saves_the_waiting_edit_first_and_reverts_it(files, kind):
    async def go():
        tab = await files.open(kind, "a.json")
        tab.edit(quantity=5)
        await tab.undo()
        assert files.content()["a.json"] == "A1" and copies(tab.collection) == 1

    asyncio.run(go())


def test_creating_a_collection_never_replaces_an_existing_one(files, kind):
    async def go():
        tab = await files.open(kind, "a.json")
        assert await tab.page.create_collection("B") is None  # same file as b.json on Windows and macOS
        assert "already exists" in shown(files.ui)
        assert await tab.page.create_collection("New") == "New.json"
        assert files.content() == {"a.json": "A1", "b.json": "B9", "New.json": "New0"}

    asyncio.run(go())
