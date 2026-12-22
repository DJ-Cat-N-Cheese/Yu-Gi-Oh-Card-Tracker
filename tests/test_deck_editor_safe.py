"""The deck editor page never loses a deck or its notes: the real page and its button functions, without a browser."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.models import Deck
from src.services.deck_library import DeckLibraryService
from tests.api_coverage_helpers import client, env, history  # noqa: F401
from tests.mock_imports import import_with_module_mocks


@pytest.fixture
def page(client, env, monkeypatch):  # noqa: F811
    seen = SimpleNamespace(buttons={}, inputs=[], selects=[], uploads=[], messages=[])

    def field(found, value):
        element = MagicMock(value=value)
        element.classes.return_value = element.props.return_value = element
        found.append(element)
        return element

    def refreshable(render):
        render.refresh = MagicMock()
        return render

    ui = MagicMock()
    ui.refreshable.side_effect = refreshable
    ui.button.side_effect = lambda text="", **k: (seen.buttons.update({text: k.get("on_click")}), MagicMock())[1]
    ui.input.side_effect = lambda label="", value="", **k: field(seen.inputs, value)
    ui.select.side_effect = lambda options=None, value=None, **k: field(seen.selects, value)
    ui.upload.side_effect = lambda on_upload=None, **k: (seen.uploads.append(on_upload), MagicMock())[1]
    ui.notify.side_effect = lambda text, **k: seen.messages.append(text)

    async def io_bound(func, *args, **kwargs):
        return func(*args, **kwargs)

    run = SimpleNamespace(io_bound=io_bound)
    module = import_with_module_mocks("src.ui.deck_builder", {"nicegui": MagicMock(ui=ui, run=run)})
    env.library = DeckLibraryService(env.pm)
    monkeypatch.setattr(module, "persistence", env.pm)
    monkeypatch.setattr(module, "deck_library_service", env.library)
    monkeypatch.setattr(env.pm, "save_ui_state", lambda state: None)
    monkeypatch.setattr(env.pm, "load_ui_state", lambda: {})
    shown = module.DeckBuilderPage()
    shown.library_view = MagicMock(refresh_data=AsyncMock())
    shown.set_workspace, shown.refresh_deck_area = AsyncMock(), MagicMock()
    render_header = shown.render_header
    shown.render_header = MagicMock()
    shown.state.update(available_deck_groups=env.pm.list_deck_groups(), current_deck_group="main", available_decks=[])
    shown.seen, shown.module, shown.env, shown.real_header = seen, module, env, render_header
    return shown


def add(page, name, *cards, folder="main", notes=""):
    page.env.library.add_deck(Deck(main=list(cards)), name, folder)
    if notes:
        page.env.library.set_notes(name, notes, folder)
        page.env.library.toggle_favorite(name, folder)


def decks(page):
    """Cards and notes of every deck, as after a restart."""
    return {entry.key: (page.env.pm.load_deck(entry.filename, entry.folder).main, entry.notes)
            for entry in DeckLibraryService(page.env.pm).list_deck_entries()}


def test_move_takes_the_notes_along(page):
    add(page, "D", 1, notes="mine")
    page.env.pm.create_deck_group("Tour")
    page.state["available_deck_groups"] = page.env.pm.list_deck_groups()

    async def move():
        await page.load_deck("D.ydk")
        page.open_move_deck_dialog()
        await page.seen.buttons["Move"]()

    asyncio.run(move())
    assert decks(page) == {"Tour/D.ydk": ([1], "mine")}
    add(page, "D", 2)
    assert decks(page) == {"Tour/D.ydk": ([1], "mine"), "main/D.ydk": ([2], "")}


def test_delete_takes_the_notes_with_it(page):
    add(page, "D", 1, notes="old")

    async def delete():
        await page.load_deck("D.ydk")
        await page.delete_current_deck()
        await page.seen.buttons["Delete"]()

    asyncio.run(delete())
    assert decks(page) == {}
    page.env.pm.save_deck(Deck(main=[2]), "D.ydk")  # whatever way it is made
    assert decks(page) == {"main/D.ydk": ([2], "")}


def test_a_refused_delete_keeps_the_unsaved_cards(page, monkeypatch):
    add(page, "D", 1)
    monkeypatch.setattr(page.env.pm, "delete_deck", MagicMock(side_effect=PermissionError(13, "Permission denied")))
    page._save_debounce_seconds = 0

    async def delete():
        await page.load_deck("D.ydk")
        page.state["current_deck"].main.append(5)
        page.schedule_deck_save(60)
        await page.delete_current_deck()
        await page.seen.buttons["Delete"]()
        await page.flush_pending_save()

    asyncio.run(delete())
    assert decks(page) == {"main/D.ydk": ([1, 5], "")}
    assert "Permission denied" in page.seen.messages[-1]


def test_create_never_replaces_a_deck_made_meanwhile(page):
    add(page, "Mine", 9)
    asyncio.run(page.load_deck("Mine.ydk"))
    add(page, "D", 1, 1, folder="Tour")  # by another device; this page has not seen it
    page.open_new_deck_dialog(target_folder="Tour")
    page.seen.inputs[0].value = "d"
    asyncio.run(page.seen.buttons["Create"]())
    assert decks(page) == {"main/Mine.ydk": ([9], ""), "Tour/D.ydk": ([1, 1], "")}
    assert "already exists" in page.seen.messages[-1]
    # the page still shows the deck it had, in its own folder
    assert (page.state["current_deck_group"], page.state["current_deck_name"]) == ("main", "Mine")


@pytest.mark.parametrize("way", ["create", "link"])
def test_a_deck_that_appears_at_the_last_moment_is_not_replaced(page, monkeypatch, way):
    add(page, "D", 1, 1, notes="theirs")
    monkeypatch.setattr(page.env.pm, "list_decks", lambda group="main": [])  # read just before it was there
    monkeypatch.setattr(page.module, "fetch_ygoprodeck_deck", AsyncMock(return_value=Deck(name="D", main=[2])))
    page.open_new_deck_dialog()
    page.seen.inputs[0].value, page.seen.inputs[-1].value = "D", "https://ygoprodeck.com/deck/d-1"
    asyncio.run(page.seen.buttons["Create" if way == "create" else "Import"]())
    assert decks(page)["main/D.ydk"] == ([1, 1], "theirs")
    assert len(decks(page)) == (1 if way == "create" else 2)


def test_create_opens_the_new_deck(page):
    page.open_new_deck_dialog(target_folder="Tour")
    page.seen.inputs[0].value = "New"
    asyncio.run(page.seen.buttons["Create"]())
    page.state["current_deck"].main.append(3)
    asyncio.run(page.save_current_deck())
    assert decks(page) == {"Tour/New.ydk": ([3], "")}


@pytest.mark.parametrize("name", ["D.ydk", "d.YDK"])
def test_importing_a_file_never_replaces_a_deck(page, name):
    add(page, "D", 1, notes="mine")
    upload = MagicMock()
    upload.name = name
    upload.content.read = AsyncMock(return_value=b"#main\n2\n")

    async def twice():
        for _ in range(2):
            page.open_new_deck_dialog()
            await page.seen.uploads[-1](upload)

    asyncio.run(twice())
    stem = name[:-4]
    assert decks(page) == {"main/D.ydk": ([1], "mine"), f"main/{stem} (2).ydk": ([2], ""),
                           f"main/{stem} (3).ydk": ([2], "")}
    assert f"imported as '{stem} (3)'" in page.seen.messages[-1]
    assert page.state["current_deck_name"] == f"{stem} (3)"


def test_importing_a_link_never_replaces_a_deck(page, monkeypatch):
    add(page, "D", 1)
    monkeypatch.setattr(page.module, "fetch_ygoprodeck_deck", AsyncMock(return_value=Deck(name="D", main=[2])))
    page.open_new_deck_dialog()
    page.seen.inputs[-1].value = "https://ygoprodeck.com/deck/d-1"
    asyncio.run(page.seen.buttons["Import"]())
    assert decks(page) == {"main/D.ydk": ([1], ""), "main/D (2).ydk": ([2], "")}
    assert "imported as 'D (2)'" in page.seen.messages[-1]


def save_as(page, name):
    """Open "Save Deck As" from the header and press Save."""
    menu = {}
    page.module.ui.menu_item.side_effect = lambda text="", on_click=None, **k: (menu.update({text: on_click}), MagicMock())[1]
    page.real_header()

    async def press():
        opened = menu["Save Deck As…"]()
        if asyncio.iscoroutine(opened):
            await opened
        page.seen.inputs[-1].value = name
        await page.seen.buttons["Save"]()
        await page.flush_pending_save()

    asyncio.run(press())


def test_save_as_never_replaces_a_deck_made_meanwhile(page):
    add(page, "A", 1)
    asyncio.run(page.load_deck("A.ydk"))
    add(page, "B", 2, 2)  # by another device
    page.state["current_deck"].main.append(5)
    page.schedule_deck_save()
    save_as(page, "B")
    assert decks(page) == {"main/A.ydk": ([1, 5], ""), "main/B.ydk": ([2, 2], "")}  # the unsaved card is not lost
    assert "already exists" in page.seen.messages[-1]
    save_as(page, "C")
    page.state["current_deck"].main.append(6)
    asyncio.run(page.save_current_deck())
    assert decks(page)["main/A.ydk"][0] == [1, 5] and decks(page)["main/C.ydk"][0] == [1, 5, 6]


def test_a_new_group_goes_through_the_deck_library(page):
    page.env.library.create_folder("Other")
    page.open_new_group_dialog()
    page.seen.inputs[-1].value = "Tour"
    asyncio.run(page.seen.buttons["Create"]())
    assert page.env.pm.list_deck_groups() == ["Other", "Tour", "main"]
    assert "Tour" in page.env.library._load_metadata()["folders"]
