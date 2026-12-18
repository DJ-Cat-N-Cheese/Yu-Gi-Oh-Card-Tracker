"""Comprehensive tests for Item #15 (#563) Deck Manager & Folder Explorer UI."""

from __future__ import annotations

import asyncio
import os
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.models import Deck
from src.core.persistence import PersistenceManager
from src.services.deck_library import DeckLibraryService
from src.ui.components.deck_library_view import (
    DeckLibraryController,
    build_folder_color_map,
    deck_monogram,
    escape_text,
    flatten_folder_tree,
    format_relative_time,
    parse_deck_key,
    sanitize_folder_color,
)
from src.ui.deck_builder import DeckBuilderPage


def _make_controller(tmp_path) -> tuple[PersistenceManager, DeckLibraryService, DeckLibraryController]:
    pm = PersistenceManager(
        data_dir=str(tmp_path / "collections"),
        decks_dir=str(tmp_path / "decks"),
    )
    svc = DeckLibraryService(pm)
    ctrl = DeckLibraryController(svc)
    return pm, svc, ctrl


def _seed_sample_library(pm: PersistenceManager, svc: DeckLibraryService) -> None:
    svc.create_folder("Meta", color="#cba6f7", description="Competitive lists")
    svc.create_folder("Meta/TCG", color="#89b4fa", description="TCG format")
    svc.create_folder("Fun", color="#6fcf7c", description="Casual decks")

    # Root deck
    pm.save_deck(Deck(name="Blue-Eyes", main=[89631139] * 40, extra=[23995346] * 5), "Blue-Eyes.ydk", "main")
    # Meta root deck
    pm.save_deck(Deck(name="Snake-Eye", main=[1001] * 42, extra=[2001] * 15, side=[3001] * 15), "Snake-Eye.ydk", "Meta")
    # Meta/TCG nested deck
    pm.save_deck(Deck(name="Yubel", main=[1002] * 45, extra=[2002] * 15, side=[3002] * 10), "Yubel.ydk", "Meta/TCG")
    # Fun deck
    pm.save_deck(Deck(name="Dark Magician", main=[46986414] * 38, extra=[2003] * 10), "Dark Magician.ydk", "Fun")

    svc.toggle_favorite("Yubel.ydk", folder="Meta/TCG")
    svc.set_tags("Yubel.ydk", ["Meta", "Combo", "Regional"], folder="Meta/TCG")
    svc.set_notes("Yubel.ydk", "Strong going first vs Fire decks", folder="Meta/TCG", format_label="TCG")
    svc.set_tags("Blue-Eyes.ydk", ["Classic", "Dragon"], folder="main")


# ---------------------------------------------------------------------------
# Pure-Python Formatting, XSS Escaping & Color Sanitization Tests
# ---------------------------------------------------------------------------


def test_xss_escaping_neutralizes_malicious_payloads():
    payloads = [
        '<script>alert("xss")</script>',
        '" onmouseover="alert(1)" data-x="',
        "<img src=x onerror=alert('pwn')>",
        "Deck & <Folder> 'Test'",
    ]
    for raw in payloads:
        escaped = escape_text(raw)
        assert "<script" not in escaped
        assert "<img" not in escaped
        assert "<" not in escaped
        assert ">" not in escaped
        assert '"' not in escaped
        assert "'" not in escaped


def test_sanitize_folder_color_blocks_css_injection():
    assert sanitize_folder_color("#CBA6F7") == "#cba6f7"
    assert sanitize_folder_color(" #abc ") == "#abc"
    assert sanitize_folder_color("#123456") == "#123456"

    malicious = [
        "red; background-image: url(javascript:alert(1))",
        "#cba6f7; position: fixed",
        "expression(alert(1))",
        "javascript:alert(1)",
        "#12345",
        "#gggggg",
        "",
        None,
    ]
    for bad in malicious:
        assert sanitize_folder_color(bad) == ""


def test_helper_formatters():
    now = 1_700_000_000.0
    assert format_relative_time(0, now=now) == "—"
    assert format_relative_time(now - 10, now=now) == "Just now"
    assert format_relative_time(now - 300, now=now) == "5m ago"
    assert format_relative_time(now - 7200, now=now) == "2h ago"
    assert format_relative_time(now - 3 * 86400, now=now) == "3d ago"
    assert format_relative_time(now - 65 * 86400, now=now) == "2mo ago"
    assert format_relative_time(now - 400 * 86400, now=now) == "1y ago"

    assert deck_monogram("Blue-Eyes White Dragon") == "BE"
    assert deck_monogram("Yubel") == "YU"
    assert deck_monogram("!!!") == "DK"

    assert parse_deck_key("Meta/TCG/Yubel.ydk") == ("Meta/TCG", "Yubel.ydk")
    assert parse_deck_key("main/Blue-Eyes.ydk") == ("main", "Blue-Eyes.ydk")
    assert parse_deck_key("Solo.ydk") == ("main", "Solo.ydk")


# ---------------------------------------------------------------------------
# DeckLibraryController Filtering, Sorting, Folder & Bulk Operations
# ---------------------------------------------------------------------------


def test_controller_folder_filtering_and_nested_subfolders(tmp_path):
    pm, svc, ctrl = _make_controller(tmp_path)
    _seed_sample_library(pm, svc)

    # All decks
    decks = ctrl.refresh()
    assert len(decks) == 4
    assert ctrl.total_decks_count == 4
    assert ctrl.favorites_count == 1
    assert ctrl.main_count == 1
    # Top-level folder with children auto-expands on first load
    assert "Meta" in ctrl.expanded_folders

    # Favorites smart view
    ctrl.set_scope("favorites")
    favs = ctrl.refresh()
    assert [d.display_name for d in favs] == ["Yubel"]

    # Main (root) smart view
    ctrl.set_scope("main")
    root_decks = ctrl.refresh()
    assert [d.display_name for d in root_decks] == ["Blue-Eyes"]

    # Nested folder inclusion ON (default)
    ctrl.set_scope("Meta")
    ctrl.set_include_subfolders(True)
    meta_all = ctrl.refresh()
    assert {d.display_name for d in meta_all} == {"Snake-Eye", "Yubel"}

    # Nested folder inclusion OFF
    ctrl.set_include_subfolders(False)
    meta_direct = ctrl.refresh()
    assert [d.display_name for d in meta_direct] == ["Snake-Eye"]

    # Leaf subfolder
    ctrl.set_scope("Meta/TCG")
    tcg_only = ctrl.refresh()
    assert [d.display_name for d in tcg_only] == ["Yubel"]
    assert ctrl.active_target_folder() == "Meta/TCG"

    ctrl.set_scope("all")
    assert ctrl.active_target_folder() == "main"


def test_controller_search_tags_and_sort_modes(tmp_path):
    pm, svc, ctrl = _make_controller(tmp_path)
    _seed_sample_library(pm, svc)

    # Search by notes
    ctrl.set_search("fire decks")
    assert [d.display_name for d in ctrl.refresh()] == ["Yubel"]

    # Search by folder path
    ctrl.set_search("meta/tcg")
    assert [d.display_name for d in ctrl.refresh()] == ["Yubel"]

    # Search by tag
    ctrl.set_search("dragon")
    assert [d.display_name for d in ctrl.refresh()] == ["Blue-Eyes"]

    # Explicit tag filter
    ctrl.set_search("")
    ctrl.set_tag_filter("Combo")
    assert [d.display_name for d in ctrl.refresh()] == ["Yubel"]
    ctrl.set_tag_filter(None)

    # Sort: name_asc
    ctrl.set_sort("name_asc")
    assert [d.display_name for d in ctrl.refresh()] == [
        "Blue-Eyes",
        "Dark Magician",
        "Snake-Eye",
        "Yubel",
    ]

    # Sort: main_size (Yubel=45, Snake-Eye=42, Blue-Eyes=40, Dark Magician=38)
    ctrl.set_sort("main_size")
    assert [d.display_name for d in ctrl.refresh()] == [
        "Yubel",
        "Snake-Eye",
        "Blue-Eyes",
        "Dark Magician",
    ]

    # Sort: ownership (Blue-Eyes owns 40/45 = 88.9%, Dark Magician owns 38/48 = 79.2%)
    owned_map = {89631139: 40, 46986414: 38}
    ctrl.set_sort("ownership")
    ordered = ctrl.refresh(owned_map=owned_map)
    assert ordered[0].display_name == "Blue-Eyes"
    assert ordered[1].display_name == "Dark Magician"
    assert ordered[0].ownership_pct > ordered[1].ownership_pct

    # Sort: favorites_updated puts favorite first
    ctrl.set_sort("favorites_updated")
    ordered_fav = ctrl.refresh()
    assert ordered_fav[0].display_name == "Yubel"
    assert ordered_fav[0].favorite is True


def test_controller_folder_lifecycle_create_rename_recolor_delete(tmp_path):
    pm, svc, ctrl = _make_controller(tmp_path)
    _seed_sample_library(pm, svc)
    ctrl.refresh()

    # Create nested folder with malicious color ignored, valid color saved
    created = ctrl.create_folder("Edison", parent_folder="Fun", color="#e8b34d", description="2010")
    assert created == "Fun/Edison"
    assert ctrl.active_scope == "Fun/Edison"
    assert "Fun" in ctrl.expanded_folders

    ctrl.refresh()
    flat = flatten_folder_tree(ctrl.folder_tree, include_main=True)
    color_map = build_folder_color_map(ctrl.folder_tree)
    assert any(n.path == "Fun/Edison" for n in flat)
    assert color_map["Fun/Edison"] == "#e8b34d"

    # Recolor folder
    ctrl.recolor_folder("Fun/Edison", "#f38ba8")
    ctrl.refresh()
    assert ctrl.folder_color_map["Fun/Edison"] == "#f38ba8"

    # Rename leaf folder preserves parent path and updates active_scope
    renamed = ctrl.rename_folder("Fun/Edison", "Goat")
    assert renamed == "Fun/Goat"
    assert ctrl.active_scope == "Fun/Goat"

    # Delete Meta folder in move_to_main mode keeps Snake-Eye and Yubel safely in main
    ctrl.set_scope("Meta/TCG")
    moved = ctrl.delete_folder("Meta", mode="move_to_main")
    assert len(moved) == 2
    assert ctrl.active_scope == "main"
    ctrl.refresh()
    main_names = {d.display_name for d in ctrl.decks}
    assert {"Blue-Eyes", "Snake-Eye", "Yubel"}.issubset(main_names)

    # Delete Fun folder in delete_contents mode removes Fun & Dark Magician
    ctrl.set_scope("Fun")
    ctrl.delete_folder("Fun", mode="delete_contents")
    assert ctrl.active_scope == "all"
    ctrl.refresh()
    all_names = {d.display_name for d in ctrl.decks}
    assert "Dark Magician" not in all_names


def test_controller_bulk_select_move_delete_and_deck_metadata(tmp_path):
    pm, svc, ctrl = _make_controller(tmp_path)
    _seed_sample_library(pm, svc)
    ctrl.refresh()

    # Select all visible
    assert ctrl.select_all_visible() == 4
    ctrl.toggle_select("Meta/TCG/Yubel.ydk", False)
    assert len(ctrl.selected_keys) == 3

    # Clear & select 2 decks to bulk move into Fun
    ctrl.clear_selection()
    ctrl.toggle_select("main/Blue-Eyes.ydk")
    ctrl.toggle_select("Meta/Snake-Eye.ydk")
    res = ctrl.bulk_move_selected("Fun")
    assert len(res["moved"]) == 2
    assert res["errors"] == []
    assert len(ctrl.selected_keys) == 0

    ctrl.set_scope("Fun")
    fun_decks = ctrl.refresh()
    assert {d.display_name for d in fun_decks} == {"Blue-Eyes", "Snake-Eye", "Dark Magician"}

    # Duplicate, rename, metadata update
    cloned = ctrl.duplicate_deck("Fun", "Blue-Eyes.ydk")
    assert cloned.endswith(".ydk")
    renamed = ctrl.rename_deck("Fun", cloned, "Blue-Eyes Primite")
    assert renamed == "Blue-Eyes Primite.ydk"
    ctrl.update_deck_metadata(
        "Fun",
        renamed,
        tags=["Dragon", "<script>alert(1)</script>"],
        cover_card_id=89631139,
        notes="Updated notes",
        format_label="TCG",
    )

    ctrl.refresh()
    primite = next(d for d in ctrl.decks if d.display_name == "Blue-Eyes Primite")
    assert primite.cover_card_id == 89631139
    assert primite.notes == "Updated notes"
    assert primite.format_label == "TCG"
    # Verify XSS-safe escaping of malicious tag
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in [escape_text(t) for t in primite.tags]

    # Bulk delete 2 decks
    ctrl.toggle_select("Fun/Blue-Eyes Primite.ydk")
    ctrl.toggle_select("Fun/Dark Magician.ydk")
    del_res = ctrl.bulk_delete_selected()
    assert len(del_res["deleted"]) == 2
    assert len(ctrl.selected_keys) == 0
    ctrl.refresh()
    assert {d.display_name for d in ctrl.decks} == {"Blue-Eyes", "Snake-Eye"}


# ---------------------------------------------------------------------------
# DeckBuilderPage Workspace Switching & Pending-Save Flush Safety
# ---------------------------------------------------------------------------


def _make_stubbed_page(**kwargs) -> DeckBuilderPage:
    with patch("src.ui.deck_builder.ui") as mock_ui, patch(
        "src.ui.deck_builder.persistence.load_ui_state", return_value={}
    ):
        mock_ui.add_head_html = MagicMock()
        mock_ui.add_body_html = MagicMock()
        page = DeckBuilderPage(**kwargs)
    return page


def test_workspace_defaults_and_query_param_routing():
    # Default opens in Deck Library
    p_default = _make_stubbed_page()
    assert p_default.state["active_workspace"] == "library"

    # Explicit deck query param jumps straight to Deck Editor
    p_deck = _make_stubbed_page(initial_deck="Yubel", initial_group="Meta/TCG")
    assert p_deck.state["active_workspace"] == "editor"
    assert p_deck._initial_deck_param == "Yubel"
    assert p_deck._initial_group_param == "Meta/TCG"

    # Explicit view=editor jumps straight to Deck Editor
    p_view = _make_stubbed_page(initial_view="editor")
    assert p_view.state["active_workspace"] == "editor"


def test_switch_editor_to_library_flushes_pending_save(tmp_path):
    pm = PersistenceManager(
        data_dir=str(tmp_path / "collections"),
        decks_dir=str(tmp_path / "decks"),
    )
    svc = DeckLibraryService(pm)
    pm.save_deck(Deck(name="FlushDeck", main=[1001]), "FlushDeck.ydk", "main")

    page = _make_stubbed_page(initial_view="editor")
    page.library_view.controller = DeckLibraryController(svc)
    page.render_workspace_topbar = MagicMock()
    page.render_header = MagicMock()
    page.state["current_deck"] = Deck(name="FlushDeck", main=[1001, 1002])
    page.state["current_deck_name"] = "FlushDeck"
    page.state["current_deck_group"] = "main"
    page._pending_save_payload = (Deck(name="FlushDeck", main=[1001, 1002]), "FlushDeck.ydk", "main")

    async def _fake_io(fn, *a, **kw):
        return fn(*a, **kw)

    async def _run():
        with patch("src.ui.deck_builder.persistence", pm), patch(
            "src.ui.deck_builder.run.io_bound", side_effect=_fake_io
        ), patch(
            "src.ui.components.deck_library_view.run.io_bound",
            side_effect=_fake_io,
        ):
            await page.set_workspace("library")

    asyncio.run(_run())

    assert page.state["active_workspace"] == "library"
    assert page._pending_save_payload is None
    # Verify the flushed edit reached disk and was indexed by DeckLibraryView
    reloaded = pm.load_deck("FlushDeck.ydk", "main")
    assert reloaded.main == [1001, 1002]
    assert page.library_view.controller.decks[0].main_count == 2


def test_library_mutation_hooks_sync_active_editor_deck(tmp_path):
    pm = PersistenceManager(
        data_dir=str(tmp_path / "collections"),
        decks_dir=str(tmp_path / "decks"),
    )
    pm.save_deck(Deck(name="ActiveDeck", main=[1001]), "ActiveDeck.ydk", "main")

    page = _make_stubbed_page(initial_view="editor")
    page.render_workspace_topbar = MagicMock()
    page.render_header = MagicMock()
    page.state["current_deck"] = Deck(name="ActiveDeck", main=[1001])
    page.state["current_deck_name"] = "ActiveDeck"
    page.state["current_deck_group"] = "main"
    page.refresh_deck_area = MagicMock()

    async def _fake_io(fn, *a, **kw):
        return fn(*a, **kw)

    async def _run():
        with patch("src.ui.deck_builder.persistence", pm), patch(
            "src.ui.deck_builder.run.io_bound", side_effect=_fake_io
        ):
            # 1. Rename active deck -> updates editor state
            await page._handle_library_mutation_complete(
                "rename_deck",
                {
                    "folder": "main",
                    "old_filename": "ActiveDeck.ydk",
                    "new_filename": "RenamedDeck.ydk",
                },
            )
            assert page.state["current_deck_name"] == "RenamedDeck"
            assert page.state["current_deck"].name == "RenamedDeck"

            # 2. Move active deck -> updates editor group
            await page._handle_library_mutation_complete(
                "move_deck",
                {
                    "old_folder": "main",
                    "new_folder": "Meta/TCG",
                    "filename": "RenamedDeck.ydk",
                },
            )
            assert page.state["current_deck_group"] == "Meta/TCG"

            # 3. Rename parent folder -> remaps nested editor group
            await page._handle_library_mutation_complete(
                "rename_folder",
                {"old_folder": "Meta", "new_folder": "Competitive"},
            )
            assert page.state["current_deck_group"] == "Competitive/TCG"

            # 4. Delete active deck -> cancels pending save and clears editor
            page._pending_save_payload = (page.state["current_deck"], "RenamedDeck.ydk", "Competitive/TCG")
            await page._handle_before_library_mutation(
                {"Competitive/TCG/RenamedDeck.ydk"}, is_delete=True
            )
            assert page._pending_save_payload is None

            await page._handle_library_mutation_complete(
                "delete_decks",
                {"deleted": [("Competitive/TCG", "RenamedDeck.ydk")]},
            )
            assert page.state["current_deck"] is None
            assert page.state["current_deck_name"] is None

    asyncio.run(_run())


def test_r1_01_bulk_move_matches_active_deck_by_group_and_filename(tmp_path):
    pm, svc, ctrl = _make_controller(tmp_path)
    svc.create_folder("Meta")
    svc.create_folder("Meta/TCG")
    svc.create_folder("Fun")
    svc.create_folder("Archive")
    pm.save_deck(Deck(name="Blue-Eyes", main=[89631139]), "Blue-Eyes.ydk", "Meta/TCG")
    pm.save_deck(Deck(name="Blue-Eyes", main=[1001]), "Blue-Eyes.ydk", "Fun")

    page = _make_stubbed_page(initial_view="editor")
    page.render_workspace_topbar = MagicMock()
    page.render_header = MagicMock()
    page.state["current_deck"] = Deck(name="Blue-Eyes", main=[89631139])
    page.state["current_deck_name"] = "Blue-Eyes"
    page.state["current_deck_group"] = "Meta/TCG"

    async def _fake_io(fn, *a, **kw):
        return fn(*a, **kw)

    async def _run():
        with patch("src.ui.deck_builder.persistence", pm), patch(
            "src.ui.deck_builder.run.io_bound", side_effect=_fake_io
        ):
            # 1. Bulk-move same-named deck from Fun -> Archive: active Meta/TCG deck must NOT be remapped
            ctrl.toggle_select("Fun/Blue-Eyes.ydk")
            source_items = list(ctrl.selected_items())
            res = ctrl.bulk_move_selected("Archive")
            assert res["errors"] == []
            await page._handle_library_mutation_complete(
                "bulk_move",
                {"destination": "Archive", "source_items": source_items, "result": res},
            )
            assert page.state["current_deck_group"] == "Meta/TCG"

            # 2. Bulk-move active Meta/TCG/Blue-Eyes.ydk -> Archive collides (error): must NOT remap
            ctrl.toggle_select("Meta/TCG/Blue-Eyes.ydk")
            source_items_err = list(ctrl.selected_items())
            res_err = ctrl.bulk_move_selected("Archive")
            assert len(res_err["errors"]) == 1
            await page._handle_library_mutation_complete(
                "bulk_move",
                {"destination": "Archive", "source_items": source_items_err, "result": res_err},
            )
            assert page.state["current_deck_group"] == "Meta/TCG"

            # 3. Bulk-move active Meta/TCG/Blue-Eyes.ydk -> Fun succeeds: MUST remap to Fun
            ctrl.clear_selection()
            ctrl.toggle_select("Meta/TCG/Blue-Eyes.ydk")
            source_items_ok = list(ctrl.selected_items())
            res_ok = ctrl.bulk_move_selected("Fun")
            assert res_ok["errors"] == []
            assert res_ok["moved"] == [("Fun", "Blue-Eyes.ydk")]
            await page._handle_library_mutation_complete(
                "bulk_move",
                {"destination": "Fun", "source_items": source_items_ok, "result": res_ok},
            )
            assert page.state["current_deck_group"] == "Fun"
            assert pm.load_ui_state().get("deck_builder_last_deck_group") == "Fun"

    asyncio.run(_run())


def test_r1_02_delete_folder_move_to_main_collision_updates_active_deck_name(tmp_path):
    pm, svc, ctrl = _make_controller(tmp_path)
    svc.create_folder("Meta")
    svc.create_folder("Meta/TCG")
    pm.save_deck(Deck(name="Blue-Eyes", main=[89631139]), "Blue-Eyes.ydk", "main")
    pm.save_deck(Deck(name="Blue-Eyes", main=[1002]), "Blue-Eyes.ydk", "Meta/TCG")

    page = _make_stubbed_page(initial_view="editor")
    page.render_workspace_topbar = MagicMock()
    page.render_header = MagicMock()
    page.state["current_deck"] = Deck(name="Blue-Eyes", main=[1002])
    page.state["current_deck_name"] = "Blue-Eyes"
    page.state["current_deck_group"] = "Meta/TCG"

    async def _fake_io(fn, *a, **kw):
        return fn(*a, **kw)

    async def _run():
        with patch("src.ui.deck_builder.persistence", pm), patch(
            "src.ui.deck_builder.run.io_bound", side_effect=_fake_io
        ):
            moved = ctrl.delete_folder("Meta", mode="move_to_main")
            assert moved == [("Meta/TCG", "Blue-Eyes.ydk", "Blue-Eyes (2).ydk")]
            await page._handle_library_mutation_complete(
                "delete_folder",
                {"folder": "Meta", "mode": "move_to_main", "moved": moved},
            )

    asyncio.run(_run())

    assert page.state["current_deck_group"] == "main"
    assert page.state["current_deck_name"] == "Blue-Eyes (2)"
    assert page.state["current_deck"].name == "Blue-Eyes (2)"
    ui_state = pm.load_ui_state()
    assert ui_state.get("deck_builder_last_deck_group") == "main"
    assert ui_state.get("deck_builder_last_deck") == "Blue-Eyes (2)"
    # Original main/Blue-Eyes.ydk remains untouched
    assert pm.load_deck("Blue-Eyes.ydk", "main").main == [89631139]
    assert pm.load_deck("Blue-Eyes (2).ydk", "main").main == [1002]


def test_r1_03_delete_folder_delete_contents_only_cancels_saves_inside_subtree(tmp_path):
    pm, svc, _ctrl = _make_controller(tmp_path)
    svc.create_folder("Archive")
    svc.create_folder("Meta")
    svc.create_folder("Meta/TCG")
    svc.create_folder("Meta2")
    pm.save_deck(Deck(name="Blue-Eyes", main=[89631139]), "Blue-Eyes.ydk", "main")
    pm.save_deck(Deck(name="Other", main=[2001]), "Other.ydk", "Meta2")
    pm.save_deck(Deck(name="Yubel", main=[1002]), "Yubel.ydk", "Meta/TCG")

    page = _make_stubbed_page(initial_view="editor")
    page.render_workspace_topbar = MagicMock()
    page.render_header = MagicMock()

    async def _fake_io(fn, *a, **kw):
        return fn(*a, **kw)

    async def _run():
        with patch("src.ui.deck_builder.persistence", pm), patch(
            "src.ui.deck_builder.run.io_bound", side_effect=_fake_io
        ):
            # 1. Deleting unrelated folder Archive flushes pending save on main/Blue-Eyes.ydk
            page.state["current_deck"] = Deck(name="Blue-Eyes", main=[89631139, 1001])
            page.state["current_deck_name"] = "Blue-Eyes"
            page.state["current_deck_group"] = "main"
            page._pending_save_payload = (
                Deck(name="Blue-Eyes", main=[89631139, 1001]),
                "Blue-Eyes.ydk",
                "main",
            )
            await page.library_view._notify_before_mutation(
                None, True, affected_folder="Archive"
            )
            assert page._pending_save_payload is None
            assert pm.load_deck("Blue-Eyes.ydk", "main").main == [89631139, 1001]

            # 2. Deleting Meta does NOT cancel pending save on sibling prefix Meta2/Other.ydk
            page.state["current_deck"] = Deck(name="Other", main=[2001, 9999])
            page.state["current_deck_name"] = "Other"
            page.state["current_deck_group"] = "Meta2"
            page._pending_save_payload = (
                Deck(name="Other", main=[2001, 9999]),
                "Other.ydk",
                "Meta2",
            )
            await page.library_view._notify_before_mutation(
                None, True, affected_folder="Meta"
            )
            assert page._pending_save_payload is None
            assert pm.load_deck("Other.ydk", "Meta2").main == [2001, 9999]

            # 3. Deleting Meta DOES cancel pending save on nested Meta/TCG/Yubel.ydk
            page.state["current_deck"] = Deck(name="Yubel", main=[1002, 7777])
            page.state["current_deck_name"] = "Yubel"
            page.state["current_deck_group"] = "Meta/TCG"
            page._pending_save_payload = (
                Deck(name="Yubel", main=[1002, 7777]),
                "Yubel.ydk",
                "Meta/TCG",
            )
            await page.library_view._notify_before_mutation(
                None, True, affected_folder="Meta"
            )
            assert page._pending_save_payload is None
            # Pending edit was canceled, NOT written to disk
            assert pm.load_deck("Yubel.ydk", "Meta/TCG").main == [1002]

    asyncio.run(_run())
