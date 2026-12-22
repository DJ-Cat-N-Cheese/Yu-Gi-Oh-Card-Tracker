"""Comprehensive tests for Item #14 (#562):
Nested Deck Folders, Indexed DeckLibraryService & Snappy Deck Builder Performance.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.models import (
    ApiCard,
    ApiCardSet,
    Collection,
    CollectionCard,
    CollectionEntry,
    CollectionVariant,
    Deck,
)
from src.core.persistence import MAX_DECK_FOLDER_DEPTH, PersistenceManager
from src.services.deck_library import DeckLibraryService, SIDECAR_FILENAME
from src.ui.playtest import (
    _list_all_decks_sync,
    _resolve_initial_deck_key,
    decode_deck_key,
    encode_deck_key,
    format_deck_option_label,
)
from tests.mock_imports import import_with_module_mocks


def _make_pm(tmp_path) -> PersistenceManager:
    return PersistenceManager(
        data_dir=str(tmp_path / "collections"),
        decks_dir=str(tmp_path / "decks"),
    )


def _sample_deck(name: str = "BlueEyes", main_ids=None, extra_ids=None, side_ids=None) -> Deck:
    return Deck(
        name=name,
        main=list(main_ids if main_ids is not None else [89631139, 89631139, 89631139, 14558127]),
        extra=list(extra_ids if extra_ids is not None else [59822133]),
        side=list(side_ids if side_ids is not None else [10045474]),
    )


# ---------------------------------------------------------------------------
# 1. Nested Deck Folders, Security & Atomic Persistence
# ---------------------------------------------------------------------------


def test_lazy_default_persistence_does_not_create_data_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pm = PersistenceManager()
    assert not (tmp_path / "data").exists()
    assert pm.list_collections() == []
    assert pm.list_deck_groups() == ["main"]
    assert pm.list_decks("main") == []
    assert not (tmp_path / "data").exists()


def test_nested_folder_creation_and_recursive_listing(tmp_path):
    pm = _make_pm(tmp_path)

    assert pm.create_deck_group("Tournament/2026") == "Tournament/2026"
    assert pm.create_deck_group("Casual/Goat Format") == "Casual/Goat Format"
    deep = "L1/L2/L3/L4/L5"
    assert pm.create_deck_group(deep) == deep

    groups = pm.list_deck_groups()
    assert "main" in groups
    assert "Tournament" in groups
    assert "Tournament/2026" in groups
    assert "Casual/Goat Format" in groups
    assert deep in groups
    assert groups == sorted(groups)


@pytest.mark.parametrize(
    "bad_group",
    [
        "../escape",
        "Tournament/../escape",
        "/leading",
        "trailing/",
        "Tournament//2026",
        "Tournament\\2026",
        ".hidden",
        "Tournament/.deck_library.json",
        ".deck_library.json",
        "main/Subfolder",
        "L1/L2/L3/L4/L5/L6",  # exceeds MAX_DECK_FOLDER_DEPTH (5)
        "evil\0name",
        "%2e%2e%2fescape",
        "．．／escape",
        "C:/Windows",
        ".",
        "..",
    ],
)
def test_normalize_deck_group_rejects_traversal_and_invalid_paths(tmp_path, bad_group):
    pm = _make_pm(tmp_path)
    with pytest.raises(ValueError):
        pm.normalize_deck_group(bad_group)
    with pytest.raises(ValueError):
        pm.create_deck_group(bad_group)


def test_symlink_escaping_decks_dir_is_rejected_and_not_listed(tmp_path):
    pm = _make_pm(tmp_path)
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    link_path = tmp_path / "decks" / "EscapeLink"
    os.symlink(str(outside), str(link_path))

    assert "EscapeLink" not in pm.list_deck_groups()
    with pytest.raises(ValueError, match="escapes decks directory"):
        pm.save_deck(_sample_deck("Test"), "Test.ydk", "EscapeLink")


def test_rename_deck_group_guards_and_nested_relocation(tmp_path):
    pm = _make_pm(tmp_path)
    pm.save_deck(_sample_deck("Alpha"), "Alpha.ydk", "Tournament/2026")
    pm.create_deck_group("Archive")

    # Reject renaming 'main', moving into own descendant, or colliding target
    with pytest.raises(ValueError):
        pm.rename_deck_group("main", "Other")
    with pytest.raises(ValueError):
        pm.rename_deck_group("Tournament", "main")
    with pytest.raises(ValueError, match="descendant"):
        pm.rename_deck_group("Tournament", "Tournament/2026/Sub")
    with pytest.raises(FileExistsError):
        pm.rename_deck_group("Tournament", "Archive")

    # Valid nested rename
    assert pm.rename_deck_group("Tournament", "Competitive") == "Competitive"
    assert "Competitive/2026" in pm.list_deck_groups()
    assert "Tournament" not in pm.list_deck_groups()
    assert pm.load_deck("Alpha.ydk", "Competitive/2026").main == [89631139, 89631139, 89631139, 14558127]


def test_delete_deck_group_move_to_main_with_collision_suffixing(tmp_path):
    pm = _make_pm(tmp_path)
    pm.save_deck(_sample_deck("MainCopy", main_ids=[1]), "Shared.ydk", "main")
    pm.save_deck(_sample_deck("SubCopy1", main_ids=[2]), "Shared.ydk", "Season/Spring")
    pm.save_deck(_sample_deck("SubCopy2", main_ids=[3]), "Shared.ydk", "Season/Summer")
    pm.save_deck(_sample_deck("Unique", main_ids=[4]), "Unique.ydk", "Season")

    with pytest.raises(ValueError):
        pm.delete_deck_group("main", mode="move_to_main")
    with pytest.raises(ValueError):
        pm.delete_deck_group("Season", mode="invalid_mode")

    moved = pm.delete_deck_group("Season", mode="move_to_main")
    assert len(moved) == 3
    assert "Season" not in pm.list_deck_groups()
    assert "Season/Spring" not in pm.list_deck_groups()

    main_decks = set(pm.list_decks("main"))
    assert {"Shared.ydk", "Shared (2).ydk", "Shared (3).ydk", "Unique.ydk"} == main_decks
    assert pm.load_deck("Shared.ydk", "main").main == [1]
    assert pm.load_deck("Unique.ydk", "main").main == [4]


def test_delete_deck_group_delete_contents(tmp_path):
    pm = _make_pm(tmp_path)
    pm.save_deck(_sample_deck("ToDelete"), "ToDelete.ydk", "Temp/Nested")

    moved = pm.delete_deck_group("Temp", mode="delete_contents")
    assert moved == []
    assert "Temp" not in pm.list_deck_groups()
    assert pm.list_decks("main") == []


def test_deck_rename_duplicate_and_move_across_nested_folders(tmp_path):
    pm = _make_pm(tmp_path)
    pm.save_deck(_sample_deck("BlueEyes", main_ids=[89631139]), "BlueEyes.ydk", "Tournament/2026")
    pm.save_deck(_sample_deck("Existing", main_ids=[46986414]), "Existing.ydk", "Tournament/2026")

    # Case-insensitive collision rejected on rename
    with pytest.raises(FileExistsError):
        pm.rename_deck("BlueEyes.ydk", "existing.ydk", group="Tournament/2026")

    # Atomic rename succeeds
    assert pm.rename_deck("BlueEyes.ydk", "BlueEyes Chaos.ydk", group="Tournament/2026") == "BlueEyes Chaos.ydk"
    assert "BlueEyes Chaos.ydk" in pm.list_decks("Tournament/2026")
    assert "BlueEyes.ydk" not in pm.list_decks("Tournament/2026")

    # Duplicate auto-generates "(Copy).ydk" and "(Copy 2).ydk"
    copy1 = pm.duplicate_deck("BlueEyes Chaos.ydk", group="Tournament/2026")
    copy2 = pm.duplicate_deck("BlueEyes Chaos.ydk", group="Tournament/2026")
    assert copy1 == "BlueEyes Chaos (Copy).ydk"
    assert copy2 == "BlueEyes Chaos (Copy 2).ydk"
    assert pm.load_deck(copy1, "Tournament/2026").main == [89631139]

    # Move across nested folders
    pm.move_deck(copy1, "Tournament/2026", "Casual/Fun")
    assert copy1 not in pm.list_decks("Tournament/2026")
    assert copy1 in pm.list_decks("Casual/Fun")


# ---------------------------------------------------------------------------
# 2. DeckLibraryService: Metadata Sync, Tree, Ownership & 200-Deck Benchmark
# ---------------------------------------------------------------------------


def test_deck_library_metadata_sync_across_folder_and_deck_mutations(tmp_path):
    pm = _make_pm(tmp_path)
    lib = DeckLibraryService(pm)

    lib.create_folder("Tournament/2026", color="#7c3aed", icon="emoji_events", description="Regionals")
    pm.save_deck(_sample_deck("Dragon", main_ids=[89631139, 89631139], extra_ids=[59822133]), "Dragon.ydk", "Tournament/2026")
    pm.save_deck(_sample_deck("Control", main_ids=[14558127]), "Control.ydk", "Tournament")

    assert lib.toggle_favorite("Dragon.ydk", "Tournament/2026") is True
    assert lib.set_cover_card("Dragon.ydk", 89631139, "Tournament/2026") == 89631139
    assert lib.set_tags("Dragon.ydk", ["Blue-Eyes", "TCG", "blue-eyes"], "Tournament/2026") == ["Blue-Eyes", "TCG"]
    assert lib.set_notes("Dragon.ydk", "Side in Lancea", "Tournament/2026", format_label="TCG") == "Side in Lancea"

    # Rename folder -> folder style AND nested deck metadata must remap atomically
    lib.rename_folder("Tournament", "Events")
    entries = lib.list_deck_entries(folder="Events", include_subfolders=True)
    dragon = next(e for e in entries if e.display_name == "Dragon")
    assert dragon.folder == "Events/2026"
    assert dragon.favorite is True
    assert dragon.cover_card_id == 89631139
    assert dragon.tags == ["Blue-Eyes", "TCG"]
    assert dragon.notes == "Side in Lancea"
    assert dragon.format_label == "TCG"

    # Verify folder tree counts and style preservation
    tree = lib.get_folder_tree()
    events_node = next(n for n in tree if n.path == "Events")
    assert events_node.direct_count == 1
    assert events_node.total_count == 2
    sub_node = events_node.children[0]
    assert sub_node.path == "Events/2026"
    assert sub_node.depth == 1
    assert sub_node.color == "#7c3aed"
    assert sub_node.icon == "emoji_events"
    assert sub_node.direct_count == 1
    assert sub_node.total_count == 1

    # Duplicate deck clones metadata with favorite=False
    dup_name = lib.duplicate_deck("Dragon.ydk", folder="Events/2026")
    assert dup_name == "Dragon (Copy).ydk"
    dup_entry = next(e for e in lib.list_deck_entries(folder="Events/2026") if e.filename == dup_name)
    assert dup_entry.tags == ["Blue-Eyes", "TCG"]
    assert dup_entry.favorite is False

    # Rename deck preserves metadata
    lib.rename_deck("Dragon.ydk", "BlueEyesPrime.ydk", folder="Events/2026")
    prime = next(e for e in lib.list_deck_entries(folder="Events/2026") if e.filename == "BlueEyesPrime.ydk")
    assert prime.favorite is True
    assert prime.tags == ["Blue-Eyes", "TCG"]

    # Delete folder with move_to_main remaps metadata to main
    lib.delete_folder("Events", mode="move_to_main")
    main_entries = lib.list_deck_entries(folder="main")
    moved_prime = next(e for e in main_entries if e.filename == "BlueEyesPrime.ydk")
    assert moved_prime.folder == "main"
    assert moved_prime.favorite is True
    assert moved_prime.tags == ["Blue-Eyes", "TCG"]

    # Bulk move & bulk delete
    lib.create_folder("Archive")
    move_res = lib.bulk_move_decks([("main", "BlueEyesPrime.ydk"), ("main", dup_name)], "Archive")
    assert len(move_res["moved"]) == 2
    assert move_res["errors"] == []
    assert len(lib.list_deck_entries(folder="Archive")) == 2

    del_res = lib.bulk_delete_decks([("Archive", dup_name)])
    assert len(del_res["deleted"]) == 1
    assert len(lib.list_deck_entries(folder="Archive")) == 1


def test_deck_library_sidecar_atomic_write_and_corrupt_recovery(tmp_path):
    pm = _make_pm(tmp_path)
    lib = DeckLibraryService(pm)
    pm.save_deck(_sample_deck("Safe"), "Safe.ydk")
    lib.toggle_favorite("Safe.ydk")

    sidecar = tmp_path / "decks" / SIDECAR_FILENAME
    assert sidecar.exists()
    original_json = sidecar.read_text(encoding="utf-8")

    # Failure during os.replace preserves existing sidecar and cleans .tmp
    with patch("src.core.persistence.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            lib.set_tags("Safe.ydk", ["ShouldFail"])

    assert sidecar.read_text(encoding="utf-8") == original_json
    assert [p.name for p in (tmp_path / "decks").iterdir() if p.name.endswith(".tmp")] == []

    # Corrupt sidecar recovers cleanly without crashing
    sidecar.write_text("{corrupt-json", encoding="utf-8")
    lib._meta_stat = None
    entries = lib.list_deck_entries()
    assert len(entries) == 1
    assert entries[0].display_name == "Safe"
    assert json.loads(sidecar.read_text(encoding="utf-8"))["version"] == 1


def test_deck_library_200_deck_benchmark_mtime_invalidation_and_queries(tmp_path):
    pm = _make_pm(tmp_path)
    lib = DeckLibraryService(pm)

    folders = ["main", "Tournament/2025", "Tournament/2026", "Casual/Goat", "Casual/Edison"]
    for f in folders:
        if f != "main":
            pm.create_deck_group(f)

    # Create 200 realistic decks (~45 cards each) across nested folders
    ydk_body_template = (
        "#created by OpenYugi\n#main\n"
        + "\n".join(str(89631139 if j % 2 == 0 else 14558127) for j in range(40))
        + "\n#extra\n59822133\n59822133\n29301450\n!side\n10045474\n10045474\n"
    )
    for i in range(200):
        grp = folders[i % len(folders)]
        pm.save_deck_content(ydk_body_template, f"Deck_{i:03d}.ydk", grp)

    owned_map = {89631139: 20, 14558127: 2, 59822133: 1, 10045474: 2}

    # Cold scan builds sidecar cache
    cold_entries = lib.list_deck_entries(owned_map=owned_map)
    assert len(cold_entries) == 200
    assert cold_entries[0].total_count == 45
    # Owned: 20x 89631139 + 2x 14558127 + 1x 59822133 + 2x 10045474 = 25 / 45 = 55.6%
    assert cold_entries[0].owned_count == 25
    assert cold_entries[0].ownership_pct == 55.6
    # Auto-picked cover card prefers first Extra Deck card
    assert cold_entries[0].cover_card_id == 59822133

    # Warm cached listing must complete in <20ms (target <10ms)
    t0 = time.perf_counter()
    warm_entries = lib.list_deck_entries(owned_map=owned_map)
    warm_ms = (time.perf_counter() - t0) * 1000.0
    assert len(warm_entries) == 200
    assert warm_ms < 20.0, f"Warm 200-deck scan took {warm_ms:.2f}ms (budget <20ms)"

    # Verify mtime_ns invalidation: edit 1 deck and verify only that deck updates
    pm.save_deck(Deck(name="Deck_000", main=[111, 222, 333], extra=[], side=[]), "Deck_000.ydk", "main")
    refreshed = lib.list_deck_entries(owned_map={111: 1, 222: 1, 333: 1})
    d0 = next(e for e in refreshed if e.filename == "Deck_000.ydk")
    assert d0.main_count == 3
    assert d0.extra_count == 0
    assert d0.total_count == 3
    assert d0.owned_count == 3
    assert d0.ownership_pct == 100.0
    assert d0.cover_card_id == 111

    # Verify folder tree counts sum to 200
    tree = lib.get_folder_tree()
    assert sum(n.total_count for n in tree) == 200

    # Verify search, favorites, and sort modes
    lib.toggle_favorite("Deck_005.ydk", folders[5 % len(folders)])
    favs = lib.list_deck_entries(favorites_only=True)
    assert [e.filename for e in favs] == ["Deck_005.ydk"]

    by_name = lib.list_deck_entries(sort_by="name")
    assert by_name[0].filename == "Deck_000.ydk"
    assert by_name[-1].filename == "Deck_199.ydk"

    by_own = lib.list_deck_entries(owned_map={111: 1, 222: 1, 333: 1}, sort_by="ownership")
    assert by_own[0].filename == "Deck_000.ydk"

    searched = lib.list_deck_entries(search_query="Deck_042")
    assert [e.filename for e in searched] == ["Deck_042.ydk"]


# ---------------------------------------------------------------------------
# 3. Deck Builder O(1) Ownership Cache, SearchService & Debounced Save
# ---------------------------------------------------------------------------


def test_deck_builder_cached_ownership_search_and_debounced_save(tmp_path):
    mock_ui = MagicMock()
    db_mod = import_with_module_mocks(
        "src.ui.deck_builder",
        {"nicegui": mock_ui, "nicegui.ui": mock_ui, "nicegui.run": mock_ui.run},
    )

    pm = _make_pm(tmp_path)

    async def fake_io_bound(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    c1 = ApiCard(
        id=89631139,
        name="Blue-Eyes White Dragon",
        type="Normal Monster",
        frameType="normal",
        desc="Legendary dragon",
        card_sets=[ApiCardSet(set_name="LOB", set_code="LOB-EN001", set_rarity="Ultra Rare")],
    )
    c2 = ApiCard(
        id=14558127,
        name="Ash Blossom & Joyous Spring",
        type="Tuner Monster",
        frameType="effect",
        desc="Discard to negate",
    )
    col = Collection(
        name="Main",
        cards=[
            CollectionCard(
                card_id=89631139,
                name="Blue-Eyes White Dragon",
                variants=[
                    CollectionVariant(
                        variant_id="v1",
                        set_code="LOB-EN001",
                        rarity="Ultra Rare",
                        entries=[
                            CollectionEntry(quantity=2, storage_location="Binder A"),
                            CollectionEntry(quantity=1, storage_location=None),
                        ],
                    )
                ],
            )
        ],
    )

    with patch.object(db_mod, "persistence", pm), \
         patch.object(db_mod, "config_manager") as cfg_mock, \
         patch.object(db_mod, "run") as run_mock:
        cfg_mock.get_deck_builder_page_size.return_value = 60
        cfg_mock.get_language.return_value = "en"
        run_mock.io_bound = AsyncMock(side_effect=fake_io_bound)

        page = db_mod.DeckBuilderPage()
        page.refresh_zone = MagicMock()
        page.update_zone_headers = MagicMock()
        page.render_header = MagicMock()
        page.refresh_search_results = MagicMock()
        page.prepare_current_page_images = AsyncMock()
        page.deck_changelog_manager = MagicMock()

        # 1. O(1) ownership cache reuses exact dict on repeated calls
        page.state["reference_collection"] = col
        page.state["reference_storage"] = None
        m1 = page._get_filtered_owned_map()
        m2 = page._get_filtered_owned_map()
        assert m1 == {89631139: 3}
        assert m1 is m2

        # Storage switch invalidates cache automatically
        page.state["reference_storage"] = "Binder A"
        m3 = page._get_filtered_owned_map()
        assert m3 == {89631139: 2}
        assert m3 is not m1

        # 2. Cached SearchService gallery integration reuses index
        page.state["all_api_cards"] = [c1, c2]
        page.api_card_map = {c1.id: c1, c2.id: c2}
        page.state["search_text"] = "Blue Eys"  # typo-tolerant fuzzy query
        asyncio.run(page.apply_filters())
        assert [c.id for c in page.state["filtered_items"]] == [89631139]
        first_svc = page._gallery_search_service

        page.state["search_text"] = "Ash"
        asyncio.run(page.apply_filters())
        assert [c.id for c in page.state["filtered_items"]] == [14558127]
        assert page._gallery_search_service is first_svc

        # 3. Debounced coalescing save merges 3 rapid adds into 1 disk write
        page.state["current_deck"] = Deck(name="FastDeck")
        page.state["current_deck_name"] = "FastDeck"
        page.state["current_deck_group"] = "Tournament/2026"
        page._save_debounce_seconds = 0.05

        async def _rapid_adds():
            await page.add_card_to_deck(89631139, 1, "main")
            await page.add_card_to_deck(89631139, 1, "main")
            await page.add_card_to_deck(14558127, 1, "main")
            # Immediate flush before timer fires
            await page.flush_pending_save()

        asyncio.run(_rapid_adds())
        assert run_mock.io_bound.await_count == 1
        saved = pm.load_deck("FastDeck.ydk", "Tournament/2026")
        assert saved.main == [89631139, 89631139, 14558127]


# ---------------------------------------------------------------------------
# 4. Playtest Nested Folder Listing & Formatting
# ---------------------------------------------------------------------------


def test_playtest_nested_folder_listing_and_labels(tmp_path):
    pm = _make_pm(tmp_path)
    pm.save_deck(_sample_deck("RootDeck"), "RootDeck.ydk", "main")
    pm.save_deck(_sample_deck("NestedDeck"), "NestedDeck.ydk", "Tournament/2026")

    with patch("src.ui.playtest.persistence", pm):
        all_decks = _list_all_decks_sync()

    keys = [k for k, _, _ in all_decks]
    assert encode_deck_key("main", "RootDeck.ydk") in keys
    assert encode_deck_key("Tournament/2026", "NestedDeck.ydk") in keys
    assert decode_deck_key(encode_deck_key("Tournament/2026", "NestedDeck.ydk")) == (
        "Tournament/2026",
        "NestedDeck.ydk",
    )

    assert format_deck_option_label("main", "RootDeck.ydk") == "RootDeck"
    assert format_deck_option_label("Tournament/2026", "NestedDeck.ydk") == "Tournament/2026/NestedDeck"

    resolved = _resolve_initial_deck_key(all_decks, "NestedDeck", "Tournament/2026")
    assert resolved == encode_deck_key("Tournament/2026", "NestedDeck.ydk")


# ---------------------------------------------------------------------------
# 5. Review Round 1 Regression Tests (R1-01 .. R1-04)
# ---------------------------------------------------------------------------


def test_r1_01_debounced_save_cancelled_on_delete_and_flushed_on_create_and_group_switch(tmp_path):
    mock_ui = MagicMock()
    captured_buttons = {}

    def _capture_button(label, *args, **kwargs):
        if "on_click" in kwargs:
            captured_buttons[label] = kwargs["on_click"]
        return MagicMock()

    mock_ui.button.side_effect = _capture_button
    input_mock = MagicMock()
    input_mock.value = "NewGroup"
    mock_ui.input.return_value = input_mock

    db_mod = import_with_module_mocks(
        "src.ui.deck_builder",
        {"nicegui": mock_ui, "nicegui.ui": mock_ui, "nicegui.run": mock_ui.run},
    )

    pm = _make_pm(tmp_path)
    pm.save_deck(Deck(name="DeckA", main=[1]), "DeckA.ydk", "main")
    pm.save_deck(Deck(name="DeckB", main=[2]), "DeckB.ydk", "main")

    async def fake_io_bound(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    with patch.object(db_mod, "persistence", pm), \
         patch.object(db_mod, "deck_library_service", DeckLibraryService(pm)), \
         patch.object(db_mod, "config_manager") as cfg_mock, \
         patch.object(db_mod, "run") as run_mock, \
         patch.object(db_mod, "ui", mock_ui):
        cfg_mock.get_deck_builder_page_size.return_value = 60
        run_mock.io_bound = AsyncMock(side_effect=fake_io_bound)

        page = db_mod.DeckBuilderPage()
        page.refresh_zone = MagicMock()
        page.update_zone_headers = MagicMock()
        page.render_header = MagicMock()
        page.refresh_deck_area = MagicMock()
        page.deck_changelog_manager = MagicMock()
        page._save_debounce_seconds = 0.05

        async def _run_scenario():
            # (a) Deleting DeckA with a pending debounced save must NOT resurrect DeckA.ydk
            page.state["current_deck_group"] = "main"
            page.state["available_decks"] = ["DeckA.ydk", "DeckB.ydk"]
            page.state["current_deck"] = Deck(name="DeckA", main=[1])
            page.state["current_deck_name"] = "DeckA"

            await page.add_card_to_deck(89631139, 1, "main")
            assert page._pending_save_payload is not None

            await page.delete_current_deck()
            confirm_delete = captured_buttons["Delete"]
            await confirm_delete()
            await asyncio.sleep(0.1)

            assert not (tmp_path / "decks" / "DeckA.ydk").exists()
            assert page.state["current_deck_name"] == "DeckB"

            # (b) Creating DeckC while DeckB has pending edits must flush DeckB to disk
            await page.add_card_to_deck(89631139, 1, "main")
            await page.add_card_to_deck(46986414, 1, "main")
            await page.create_new_deck("DeckC")

            assert pm.load_deck("DeckB.ydk", "main").main == [2, 89631139, 46986414]
            assert (tmp_path / "decks" / "DeckC.ydk").exists()

            # (c) Creating a new group while DeckC has pending edits must flush DeckC to disk
            await page.add_card_to_deck(14558127, 1, "main")
            page.open_new_group_dialog()
            create_group_cb = captured_buttons["Create"]
            await create_group_cb()

            assert pm.load_deck("DeckC.ydk", "main").main == [14558127]
            assert page.state["current_deck_group"] == "NewGroup"

        asyncio.run(_run_scenario())


def test_r1_02_symlink_ydk_file_and_symlink_group_rejected(tmp_path):
    pm = _make_pm(tmp_path)
    outside = tmp_path / "outside.ydk"
    outside.write_text("#main\n99999999\n", encoding="utf-8")

    evil_link = tmp_path / "decks" / "evil.ydk"
    os.symlink(str(outside), str(evil_link))

    with pytest.raises(ValueError, match="escapes decks directory"):
        pm.load_deck("evil.ydk", "main")
    with pytest.raises(ValueError, match="escapes decks directory"):
        pm.save_deck(_sample_deck("Overwrite"), "evil.ydk", "main")
    with pytest.raises(ValueError, match="escapes decks directory"):
        pm.save_deck_content("#main\n1\n", "evil.ydk", "main")
    with pytest.raises(ValueError, match="escapes decks directory"):
        pm.delete_deck("evil.ydk", "main")
    with pytest.raises(ValueError, match="escapes decks directory"):
        pm.rename_deck("evil.ydk", "renamed.ydk", "main")
    with pytest.raises(ValueError, match="escapes decks directory"):
        pm.duplicate_deck("evil.ydk", group="main")
    with pytest.raises(ValueError, match="escapes decks directory"):
        pm.move_deck("evil.ydk", "main", "Other")

    # Outside file must be completely untouched
    assert outside.exists()
    assert outside.read_text(encoding="utf-8") == "#main\n99999999\n"

    # Internal symlink group must also be rejected by delete_deck_group and rename_deck_group
    pm.save_deck(_sample_deck("Real"), "Real.ydk", "RealGroup")
    internal_link = tmp_path / "decks" / "InternalLink"
    os.symlink(str(tmp_path / "decks" / "RealGroup"), str(internal_link))

    with pytest.raises(ValueError, match="symlink"):
        pm.delete_deck_group("InternalLink", mode="delete_contents")
    with pytest.raises(ValueError, match="symlink"):
        pm.rename_deck_group("InternalLink", "RenamedLink")

    assert pm.load_deck("Real.ydk", "RealGroup").main == [89631139, 89631139, 89631139, 14558127]


def test_r1_03_rename_deck_group_rejects_subtree_depth_overflow(tmp_path):
    pm = _make_pm(tmp_path)
    pm.save_deck(_sample_deck("Deep"), "Deep.ydk", "A/B/C/D/E")

    with pytest.raises(ValueError, match="maximum folder depth"):
        pm.rename_deck_group("A/B/C", "X/Y/Z/W")

    assert "A/B/C/D/E" in pm.list_deck_groups()
    assert pm.load_deck("Deep.ydk", "A/B/C/D/E").main == [89631139, 89631139, 89631139, 14558127]


def test_r1_04_move_deck_missing_source_does_not_create_destination_dir(tmp_path):
    pm = _make_pm(tmp_path)

    with pytest.raises(FileNotFoundError):
        pm.move_deck("nonexistent.ydk", "main", "GhostTarget")

    assert not (tmp_path / "decks" / "GhostTarget").exists()
    assert "GhostTarget" not in pm.list_deck_groups()

