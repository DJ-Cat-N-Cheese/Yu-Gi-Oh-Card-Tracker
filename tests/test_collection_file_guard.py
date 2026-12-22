"""A collection loaded from one file can never silently replace another file, and
two writers of one file neither lose nor double cards."""

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.persistence import WrongCollectionFileError
from src.core.save_merge import SaveConflictError
from src.core.stack_cost import entry_cost
from tests.page_env import copies, known_cost, make, owned, pages, shown, stacks  # noqa: F401
from tests.test_stack_cost import add


@pytest.fixture
def files(pages):  # noqa: F811
    pages.pm.save_collection(make("A", owned(1, {"quantity": 1}), storages=["X", "Y"]), "a.json")
    pages.pm.save_collection(make("B", owned(1, {"quantity": 9})), "b.json")
    return pages


@pytest.mark.parametrize("force", [False, True])
def test_a_loaded_collection_is_not_written_over_another_file(files, force):
    before = (files.tmp / "collections" / "b.json").read_bytes()
    with pytest.raises(WrongCollectionFileError):
        files.pm.save_collection(files.pm.load_collection("a.json"), "b.json", force=force)
    assert (files.tmp / "collections" / "b.json").read_bytes() == before


def test_the_guard_also_holds_for_copies_and_after_a_first_save(files):
    col = files.pm.load_collection("a.json")
    for candidate in (col.working_copy(), col.model_copy(), col.model_copy(deep=True)):
        with pytest.raises(WrongCollectionFileError):
            files.pm.save_collection(candidate, "b.json")
    new = make("New")
    files.pm.save_collection(new, "new.json")
    with pytest.raises(WrongCollectionFileError):
        files.pm.save_collection(new, "b.json")


def test_save_as_is_possible_when_asked_for_and_then_belongs_to_the_new_file(files):
    col = files.pm.load_collection("a.json")
    files.pm.save_collection(col, "copy.json", save_as=True)
    stacks(col)[0].quantity = 4
    files.pm.save_collection(col, "copy.json")
    assert [copies(files.on_disk(f)) for f in ("a.json", "copy.json")] == [1, 4]


def test_create_refuses_a_name_that_is_taken_in_any_case(files):
    for name in ("a.json", "A.json"):
        with pytest.raises(FileExistsError):
            files.pm.create_collection(make("Other"), name)
    assert copies(files.on_disk("a.json")) == 1


def test_simultaneous_creations_of_one_name_make_one_file(files):
    created = []

    def create(n):
        try:
            files.pm.create_collection(make(f"N{n}"), "same.json")
            created.append(n)
        except FileExistsError:
            pass

    threads = [threading.Thread(target=create, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(created) == 1 and files.on_disk("same.json").name == f"N{created[0]}"


# ------------------------------------------------------------------ two writers


def two_tabs(files, storages, **entry):
    files.pm.save_collection(make("C", owned(1, entry), storages=storages), "c.json")
    return files.pm.load_collection("c.json"), files.pm.load_collection("c.json")


def test_the_same_move_in_two_tabs_does_not_double_the_cards(files):
    for col in two_tabs(files, ["X", "Y"], quantity=3, storage_location="X", purchase_price=2.0):
        stacks(col)[0].storage_location = "Y"
        files.pm.save_collection(col, "c.json")
    (entry,) = stacks(files.on_disk("c.json"))
    assert (entry.quantity, entry.storage_location, entry_cost(entry).total) == (3, "Y", 6.0)


def test_moving_the_same_copies_to_two_places_is_a_conflict(files):
    one, two = two_tabs(files, ["X", "Y", "Z"], quantity=3, storage_location="X")
    stacks(one)[0].storage_location, stacks(two)[0].storage_location = "Y", "Z"
    files.pm.save_collection(one, "c.json")
    with pytest.raises(SaveConflictError):
        files.pm.save_collection(two, "c.json")
    assert copies(files.on_disk("c.json")) == 3
    files.pm.save_collection(two, "c.json", force=True)
    assert copies(files.on_disk("c.json")) == 3


def test_purchases_in_two_tabs_add_up(files):
    one, two = files.pm.load_collection("a.json"), files.pm.load_collection("a.json")
    add(one, 1, purchase_price=5.0)
    add(two, 2, purchase_price=2.0)
    files.pm.save_collection(one, "a.json")
    files.pm.save_collection(two, "a.json")
    assert (copies(files.on_disk("a.json")), known_cost(files.on_disk("a.json"))) == (4, 9.0)


# ------------------------------------------------------------------ import page


def import_page(files):
    from src.services.import_session import ImportSession
    from src.services.review_queue import ReviewQueueService
    from src.ui import import_tools
    from tests.test_purchase_import_e2e import CSV, _sample_cards, _StubYgoService

    page = import_tools.UnifiedImportController(
        review_queue=ReviewQueueService(storage_path=str(files.tmp / "queue.json")))
    page.session = ImportSession(_StubYgoService(_sample_cards()),
                                 review_queue=ReviewQueueService(storage_path=str(files.tmp / "queue2.json")))
    page.selected_collection = "a.json"
    page.session.stage_input(CSV, filename="cards.csv", target_collection=files.pm.load_collection("a.json"))
    page.order_meta = None
    page.import_mode = "ADD"
    return page


def set_first(files, quantity):
    """An edit made somewhere else."""
    col = files.pm.load_collection("a.json")
    next(c for c in col.cards if c.card_id == 1).variants[0].entries[0].quantity = quantity
    files.pm.save_collection(col, "a.json")


def test_undo_import_keeps_what_was_changed_since(files):
    async def go():
        page = import_page(files)
        await page.commit_import()
        assert copies(files.on_disk("a.json")) == 4
        set_first(files, 6)
        await page.undo_last_import()
        assert ([c.card_id for c in files.on_disk("a.json").cards], copies(files.on_disk("a.json"))) == ([1], 6)
        assert files.log.load_history("a.json") == []

    asyncio.run(go())


def test_undo_import_after_undo_last_takes_nothing_twice(files):
    async def go():
        page = import_page(files)
        await page.commit_import()
        await (await files.open("collection", "a.json")).undo()
        assert copies(files.on_disk("a.json")) == 1
        set_first(files, 5)
        await page.undo_last_import()
        assert copies(files.on_disk("a.json")) == 5 and "already taken back" in shown(files.ui)

    asyncio.run(go())


def test_an_import_never_goes_to_a_collection_selected_meanwhile(files, monkeypatch):
    load = files.pm.load_collection
    page = import_page(files)

    def switch_while_loading(name):
        page.selected_collection = "b.json"
        return load(name)

    with monkeypatch.context() as patched:
        patched.setattr(files.pm, "load_collection", switch_while_loading)
        asyncio.run(page.commit_import())
    assert (copies(files.on_disk("a.json")), copies(files.on_disk("b.json"))) == (1, 9)
    assert "nothing was imported" in shown(files.ui)


# ------------------------------------------------------------------ scan page


def scan_page(*scans):
    from src.ui import scan

    page = scan.ScanPage.__new__(scan.ScanPage)
    page.target_collection_file = "a.json"
    page.recent_collection = make("Recent Scans", *scans)
    page.pending_review_count = 0
    for name in ("state_machine", "render_session_stats", "check_undo_add_all_availability"):
        setattr(page, name, MagicMock())
    page.save_recent_scans_async = AsyncMock()
    page.load_data = AsyncMock()
    return page


def test_add_all_from_scan_adds_once_on_a_double_click_and_keeps_new_scans(files, monkeypatch):
    page = scan_page(owned(1, {"quantity": 2}))
    write = files.pm._atomic_write_text

    def write_while_scanning(*args):
        add(page.recent_collection, 1)
        page.target_collection_file = "b.json"  # another target is picked meanwhile
        return write(*args)

    async def go():
        with monkeypatch.context() as patched:
            patched.setattr(files.pm, "_atomic_write_text", write_while_scanning)
            await asyncio.gather(page.commit_cards(), page.commit_cards())
        assert (copies(files.on_disk("a.json")), copies(files.on_disk("b.json"))) == (3, 9)
        assert copies(page.recent_collection) == 1
        page.target_collection_file = "a.json"
        await page.undo_add_all()
        assert (copies(files.on_disk("a.json")), copies(page.recent_collection)) == (1, 3)

    asyncio.run(go())


@pytest.mark.parametrize("tabs", [1, 2])
def test_undoing_add_all_twice_puts_the_scans_back_once(files, tabs):
    async def go():
        page = scan_page(owned(1, {"quantity": 2}))
        await page.commit_cards()
        assert copies(files.on_disk("a.json")) == 3
        other = page if tabs == 1 else scan_page()
        await asyncio.gather(page.undo_add_all(), other.undo_add_all())
        assert copies(files.on_disk("a.json")) == 1
        assert sum(copies(p.recent_collection) for p in {id(p): p for p in (page, other)}.values()) == 2

    asyncio.run(go())


def test_a_conflict_while_adding_scans_or_importing_offers_no_overwrite(files, monkeypatch):
    """It would save the cards while the page still lists them: the next click adds them again."""
    from src.ui import save_conflict

    asked = []
    monkeypatch.setattr(save_conflict, "_ask", lambda *_args, can_overwrite: asked.append(can_overwrite))
    monkeypatch.setattr(files.pm, "save_collection", MagicMock(side_effect=SaveConflictError("a.json", ["x"])))

    async def go():
        scans, importing = scan_page(owned(1, {"quantity": 2})), import_page(files)
        waiting = len(importing.session.get_committable_items())
        await scans.commit_cards()
        await importing.commit_import()
        assert asked == [False, False]
        assert copies(scans.recent_collection) == 2 and len(importing.session.get_committable_items()) == waiting > 0
        assert files.log.load_history("a.json") == []

    asyncio.run(go())
