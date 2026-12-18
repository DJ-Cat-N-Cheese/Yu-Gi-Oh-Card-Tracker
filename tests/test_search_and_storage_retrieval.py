import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.models import (
    ApiCard,
    ApiCardImage,
    ApiCardSet,
    Collection,
    CollectionCard,
    CollectionEntry,
    CollectionVariant,
    Deck,
    StorageDefinition,
)
from src.services.collection_editor import CollectionEditor
import src.services.search_service as search_service_mod
from src.services.search_service import SearchService, fold_search_text
from src.services.storage import (
    StorageService,
    build_deck_pull_list,
    format_binder_position,
    parse_binder_position,
)
from tests.mock_imports import import_with_module_mocks


def _build_large_synthetic_catalog(n_extra: int = 13500):
    """Builds a 13.5k+ synthetic multilingual card catalog for perf & accuracy tests."""
    cards_en = [
        ApiCard(
            id=10000000 + i,
            name=f"Synthetic Dragon Warrior {i}",
            type="Effect Monster",
            frameType="effect",
            desc=f"Synthetic card effect number {i}.",
            archetype="Synthetic",
            card_sets=[
                ApiCardSet(
                    set_name="Synthetic Pack",
                    set_code=f"SYN-EN{i:04d}",
                    set_rarity="Common",
                )
            ],
        )
        for i in range(n_extra)
    ]

    bewd_en = ApiCard(
        id=89631139,
        name="Blue-Eyes White Dragon",
        type="Normal Monster",
        frameType="normal",
        desc="This legendary dragon is a powerful engine of destruction.",
        archetype="Blue-Eyes",
        card_images=[
            ApiCardImage(
                id=89631139,
                image_url="https://example.invalid/89631139.jpg",
                image_url_small="https://example.invalid/89631139_s.jpg",
            ),
            ApiCardImage(
                id=89631140,
                image_url="https://example.invalid/89631140.jpg",
                image_url_small="https://example.invalid/89631140_s.jpg",
            ),
        ],
        card_sets=[
            ApiCardSet(
                set_name="Legend of Blue Eyes White Dragon",
                set_code="LOB-EN001",
                set_rarity="Ultra Rare",
            ),
            ApiCardSet(
                set_name="Legend of Blue Eyes White Dragon",
                set_code="LOB-G001",
                set_rarity="Ultra Rare",
            ),
        ],
    )
    bewd_de = ApiCard(
        id=89631139,
        name="Blauäugiger w. Drache",
        type="Normal Monster",
        frameType="normal",
        desc="Dieser legendäre Drache ist eine mächtige Zerstörungsmaschine.",
        archetype="Blue-Eyes",
        card_sets=[],
    )
    ash_en = ApiCard(
        id=14558127,
        name="Ash Blossom & Joyous Spring",
        type="Tuner Monster",
        frameType="effect",
        desc="When a card or effect is activated that includes any of these effects...",
        archetype="Ghost Girl",
        card_sets=[
            ApiCardSet(
                set_name="25th Anniversary Rarity Collection",
                set_code="RA01-EN008",
                set_rarity="Quarter Century Secret Rare",
            )
        ],
    )
    ash_fr = ApiCard(
        id=14558127,
        name="Floraison de Cendres et Joyeux Printemps",
        type="Tuner Monster",
        frameType="effect",
        desc="Effet...",
        archetype="Ghost Girl",
        card_sets=[],
    )

    cards_en.extend([bewd_en, ash_en])
    return {"en": cards_en, "de": [bewd_de], "fr": [ash_fr]}


def _sample_collection() -> Collection:
    return Collection(
        name="Test Collection",
        storage_definitions=[
            StorageDefinition(
                name="Trade Binder",
                type="Binder",
                layout_type="binder",
                pages=20,
                rows=3,
                cols=3,
            ),
            StorageDefinition(
                name="Bulk Box A",
                type="Box",
                layout_type="box",
                dividers=["Handtraps", "Staples"],
            ),
        ],
        cards=[
            CollectionCard(
                card_id=89631139,
                name="Blue-Eyes White Dragon",
                variants=[
                    CollectionVariant(
                        variant_id="v_bewd_lob",
                        set_code="LOB-EN001",
                        rarity="Ultra Rare",
                        entries=[
                            CollectionEntry(
                                condition="Near Mint",
                                language="EN",
                                first_edition=True,
                                quantity=2,
                                storage_location="Trade Binder",
                                storage_position="P3-S5",
                            )
                        ],
                    )
                ],
            ),
            CollectionCard(
                card_id=14558127,
                name="Ash Blossom & Joyous Spring",
                variants=[
                    CollectionVariant(
                        variant_id="v_ash_ra01",
                        set_code="RA01-EN008",
                        rarity="Quarter Century Secret Rare",
                        entries=[
                            CollectionEntry(
                                condition="Near Mint",
                                language="EN",
                                first_edition=True,
                                quantity=3,
                                storage_location="Bulk Box A",
                                storage_position="Div: Handtraps",
                            )
                        ],
                    )
                ],
            ),
        ],
    )


def test_fold_search_text_diacritics():
    assert fold_search_text("Blauäugiger w. Drache") == "blauaugiger w drache"
    assert fold_search_text("Weißer Drache") == "weisser drache"
    assert fold_search_text("Blue-Eyes White Dragon") == "blue eyes white dragon"


def test_fuzzy_multilingual_search_under_50ms_on_13500_cards():
    catalog = _build_large_synthetic_catalog(13500)
    col = _sample_collection()
    svc = SearchService()
    svc.build_index(catalog, primary_language="en")

    # Warm-up any interpreter caches
    svc.search("Blue-Eyes", collection=col, limit=5)

    queries_and_expected = [
        ("Blue Eys", 89631139, "name"),
        ("Blauäugiger", 89631139, "name"),
        ("Blauaugiger", 89631139, "name"),
        ("Floraison de Cendres", 14558127, "name"),
        ("89631139", 89631139, "passcode"),
        ("89631140", 89631139, "passcode"),  # alt-art passcode
        ("LOB-EN001", 89631139, "set_code"),
        ("LOB-G001", 89631139, "set_code"),
        ("LOB-DE001", 89631139, "set_code"),  # format-safe cross-language set code
        ("Blue-Eyes", 89631139, "name"),
        ("Ghost Girl", 14558127, "archetype"),
        ("Quarter Century Secret Rare", 14558127, "rarity"),
        ("Trade Binder", 89631139, "storage"),
        ("P3-S5", 89631139, "storage"),
        ("Div: Handtraps", 14558127, "storage"),
    ]

    for query, expected_id, expected_field in queries_and_expected:
        t0 = time.perf_counter()
        hits = svc.search(query, collection=col, limit=10)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert hits, f"Expected hit for query {query!r}"
        assert hits[0].card_id == expected_id, f"Query {query!r} returned {hits[0].card_id}, expected {expected_id}"
        assert hits[0].match_field == expected_field, f"Query {query!r} matched via {hits[0].match_field}"
        assert elapsed_ms < 50.0, f"Query {query!r} took {elapsed_ms:.2f}ms (budget: <50ms)"

    # Verify ownership & storage breakdown enrichment
    bewd_hit = svc.search("89631139", collection=col, limit=1)[0]
    assert bewd_hit.owned_quantity == 2
    assert len(bewd_hit.storage_locations) == 1
    assert bewd_hit.storage_locations[0].storage_location == "Trade Binder"
    assert bewd_hit.storage_locations[0].storage_position == "P3-S5"


def test_search_difflib_fallback_without_rapidfuzz(monkeypatch):
    catalog = _build_large_synthetic_catalog(13500)
    svc = SearchService()
    svc.build_index(catalog, primary_language="en")

    monkeypatch.setattr(search_service_mod, "HAS_RAPIDFUZZ", False)

    # Warm-up trigram index for typo query
    typo_hits = svc.search("Blue Eys", limit=5)
    assert typo_hits
    assert typo_hits[0].card_id == 89631139

    de_hits = svc.search("Blauäugiger", limit=5)
    assert de_hits
    assert de_hits[0].card_id == 89631139

    # R1-03: High-cardinality substring query must short-circuit fuzzy scan and stay fast under difflib
    t0 = time.perf_counter()
    broad_hits = svc.search("Synthetic Dragon", limit=20)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(broad_hits) == 20
    assert elapsed_ms < 250.0, f"difflib high-cardinality query took {elapsed_ms:.2f}ms (budget: <250ms)"


def test_legacy_collection_json_backward_compatibility(tmp_path):
    legacy_payload = {
        "name": "Legacy Collection",
        "description": "Pre-layout schema",
        "storage_definitions": [
            {"name": "Old Binder", "type": "Binder", "description": "No layout fields"}
        ],
        "cards": [
            {
                "card_id": 46986414,
                "name": "Dark Magician",
                "variants": [
                    {
                        "variant_id": "legacy_var_1",
                        "set_code": "LOB-EN005",
                        "rarity": "Ultra Rare",
                        "image_id": 46986414,
                        "entries": [
                            {
                                "condition": "Near Mint",
                                "language": "EN",
                                "first_edition": True,
                                "quantity": 2,
                                "storage_location": "Old Binder",
                                "purchase_price": 0.0,
                                "market_value": 0.0,
                                "purchase_date": None,
                            }
                        ],
                    }
                ],
            }
        ],
    }

    legacy_file = tmp_path / "legacy.json"
    legacy_file.write_text(json.dumps(legacy_payload), encoding="utf-8")

    loaded = Collection.model_validate_json(legacy_file.read_text(encoding="utf-8"))
    assert loaded.name == "Legacy Collection"
    assert len(loaded.storage_definitions) == 1
    sd = loaded.storage_definitions[0]
    assert sd.layout_type == "none"
    assert sd.pages is None
    assert sd.rows is None
    assert sd.cols is None
    assert sd.dividers == []

    entry = loaded.cards[0].variants[0].entries[0]
    assert entry.storage_location == "Old Binder"
    assert entry.storage_position is None


def test_storage_positioning_move_rename_and_safe_delete():
    with patch("os.makedirs"):
        storage_svc = StorageService()

    col = Collection(name="Pos Test", storage_definitions=[], cards=[])
    assert storage_svc.add_storage(
        col,
        "Trade Binder",
        "Binder",
        "Main trade binder",
        layout_type="binder",
        pages=10,
        rows=3,
        cols=3,
    )
    assert storage_svc.add_storage(
        col,
        "Bulk Box",
        "Box",
        "Playables",
        layout_type="box",
        dividers=["Handtraps", "Staples"],
    )

    bewd = ApiCard(id=89631139, name="Blue-Eyes White Dragon", type="Normal Monster", frameType="normal", desc="...")
    # Add 2 copies to P1-S1 and 1 copy to P2-S3
    assert CollectionEditor.apply_change(
        col, bewd, "LOB-EN001", "Ultra Rare", "EN", 2, "Near Mint", True,
        mode="ADD", storage_location="Trade Binder", storage_position="P1-S1"
    )
    assert CollectionEditor.apply_change(
        col, bewd, "LOB-EN001", "Ultra Rare", "EN", 1, "Near Mint", True,
        mode="ADD", storage_location="Trade Binder", storage_position="P2-S3"
    )

    assert CollectionEditor.get_quantity(
        col, bewd.id, set_code="LOB-EN001", rarity="Ultra Rare",
        language="EN", condition="Near Mint", first_edition=True,
        storage_location="Trade Binder", storage_position="P1-S1"
    ) == 2
    assert CollectionEditor.get_quantity(
        col, bewd.id, set_code="LOB-EN001", rarity="Ultra Rare",
        language="EN", condition="Near Mint", first_edition=True,
        storage_location="Trade Binder", storage_position="P2-S3"
    ) == 1

    # Move 1 copy from P1-S1 to P2-S3 within the same binder
    assert CollectionEditor.move_card(
        col, bewd, "LOB-EN001", "Ultra Rare", "EN", "Near Mint", True,
        from_storage="Trade Binder", to_storage="Trade Binder",
        quantity=1, from_position="P1-S1", to_position="P2-S3"
    )
    assert CollectionEditor.get_quantity(
        col, bewd.id, set_code="LOB-EN001", rarity="Ultra Rare",
        language="EN", condition="Near Mint", first_edition=True,
        storage_location="Trade Binder", storage_position="P1-S1"
    ) == 1
    assert CollectionEditor.get_quantity(
        col, bewd.id, set_code="LOB-EN001", rarity="Ultra Rare",
        language="EN", condition="Near Mint", first_edition=True,
        storage_location="Trade Binder", storage_position="P2-S3"
    ) == 2

    # Rename storage preserves storage_position
    assert storage_svc.update_storage(
        col, "Trade Binder", "Prime Binder", "Binder", "Renamed", None, None,
        layout_type="binder", pages=12, rows=3, cols=3
    )
    assert CollectionEditor.rename_storage_location(col, "Trade Binder", "Prime Binder")
    entries = col.cards[0].variants[0].entries
    assert all(e.storage_location == "Prime Binder" for e in entries)
    assert {e.storage_position for e in entries} == {"P1-S1", "P2-S3"}

    # R1-02: Invalid or self-referential remap_to must raise ValueError without mutating collection
    with pytest.raises(ValueError):
        storage_svc.delete_storage(col, "Prime Binder", remap_to="NonExistentBox")
    with pytest.raises(ValueError):
        storage_svc.delete_storage(col, "Prime Binder", remap_to="Prime Binder")
    assert storage_svc.get_storage(col, "Prime Binder") is not None
    assert all(e.storage_location == "Prime Binder" for e in col.cards[0].variants[0].entries)

    # Safe delete with remap_to="Bulk Box" merges entries cleanly and clears obsolete binder positions
    assert storage_svc.delete_storage(col, "Prime Binder", remap_to="Bulk Box")
    assert storage_svc.get_storage(col, "Prime Binder") is None
    entries_after_remap = col.cards[0].variants[0].entries
    assert len(entries_after_remap) == 1
    assert entries_after_remap[0].quantity == 3
    assert entries_after_remap[0].storage_location == "Bulk Box"
    assert entries_after_remap[0].storage_position is None

    # Safe delete without remap clears storage_location & storage_position to None (zero orphaned refs)
    assert storage_svc.delete_storage(col, "Bulk Box")
    entries_after_clear = col.cards[0].variants[0].entries
    assert len(entries_after_clear) == 1
    assert entries_after_clear[0].quantity == 3
    assert entries_after_clear[0].storage_location is None
    assert entries_after_clear[0].storage_position is None

    # Verify helper parsing/formatting
    assert parse_binder_position("P3-S5") == (3, 5)
    assert parse_binder_position("Div: Handtraps") is None
    assert format_binder_position(3, 5) == "P3-S5"


def test_consolidated_view_filter_storage():
    mock_ui = MagicMock()
    collection_module = import_with_module_mocks(
        "src.ui.collection",
        {"nicegui": mock_ui, "nicegui.ui": mock_ui},
    )

    with patch.object(collection_module, "persistence") as mock_pers, \
         patch.object(collection_module, "config_manager") as mock_cfg:
        mock_pers.list_collections.return_value = []
        mock_pers.load_ui_state.return_value = {}
        mock_cfg.get_language.return_value = "en"

        page = collection_module.CollectionPage()
        page.render_card_display = MagicMock()
        page.render_card_display.refresh = MagicMock()

        async def _noop():
            return None

        page.prepare_current_page_images = MagicMock(side_effect=_noop)

        c1 = ApiCard(id=1, name="Card In Binder", type="Normal Monster", frameType="normal", desc="...")
        c2 = ApiCard(id=2, name="Card In Box", type="Normal Monster", frameType="normal", desc="...")
        c3 = ApiCard(id=3, name="Card Unassigned", type="Normal Monster", frameType="normal", desc="...")
        c4 = ApiCard(id=4, name="Card Unowned", type="Normal Monster", frameType="normal", desc="...")

        owned_details = {
            1: CollectionCard(
                card_id=1,
                name="Card In Binder",
                variants=[
                    CollectionVariant(
                        variant_id="v1",
                        set_code="TST-EN001",
                        rarity="Common",
                        entries=[
                            CollectionEntry(quantity=2, storage_location="Trade Binder", storage_position="P1-S1"),
                            CollectionEntry(quantity=1, storage_location="Bulk Box"),
                        ],
                    )
                ],
            ),
            2: CollectionCard(
                card_id=2,
                name="Card In Box",
                variants=[
                    CollectionVariant(
                        variant_id="v2",
                        set_code="TST-EN002",
                        rarity="Common",
                        entries=[CollectionEntry(quantity=3, storage_location="Bulk Box")],
                    )
                ],
            ),
            3: CollectionCard(
                card_id=3,
                name="Card Unassigned",
                variants=[
                    CollectionVariant(
                        variant_id="v3",
                        set_code="TST-EN003",
                        rarity="Common",
                        entries=[CollectionEntry(quantity=1, storage_location=None)],
                    )
                ],
            ),
        }

        page.state["view_scope"] = "consolidated"
        page.state["filter_card_type"] = []
        page.state["cards_consolidated"] = collection_module.build_consolidated_vms([c1, c2, c3, c4], owned_details)

        # Filter to Trade Binder only: should match only c1 with visible quantity 2 (not 3)
        page.state["filter_storage"] = ["Trade Binder"]
        asyncio.run(page.apply_filters())
        filtered = page.state["filtered_items"]
        assert [vm.api_card.id for vm in filtered] == [1]
        assert filtered[0].owned_quantity == 2

        # Filter to Bulk Box only: should match c1 (qty 1) and c2 (qty 3)
        page.state["filter_storage"] = ["Bulk Box"]
        asyncio.run(page.apply_filters())
        filtered = page.state["filtered_items"]
        assert sorted((vm.api_card.id, vm.owned_quantity) for vm in filtered) == [(1, 1), (2, 3)]

        # Filter to 'None' (Unassigned): should match only c3
        page.state["filter_storage"] = ["None"]
        asyncio.run(page.apply_filters())
        filtered = page.state["filtered_items"]
        assert [vm.api_card.id for vm in filtered] == [3]


def test_build_deck_pull_list_grouped_and_missing():
    bewd_api = ApiCard(
        id=89631139,
        name="Blue-Eyes White Dragon",
        type="Normal Monster",
        frameType="normal",
        desc="...",
        card_images=[
            ApiCardImage(id=89631139, image_url="u1", image_url_small="s1"),
            ApiCardImage(id=89631140, image_url="u2", image_url_small="s2"),
        ],
    )
    ash_api = ApiCard(id=14558127, name="Ash Blossom & Joyous Spring", type="Tuner Monster", frameType="effect", desc="...")
    imperm_api = ApiCard(id=10045474, name="Infinite Impermanence", type="Trap Card", frameType="trap", desc="...")
    baronne_api = ApiCard(id=84815190, name="Baronne de Fleur", type="Synchro Monster", frameType="synchro", desc="...")

    col = Collection(
        name="Main",
        cards=[
            CollectionCard(
                card_id=89631139,
                name="Blue-Eyes White Dragon",
                variants=[
                    CollectionVariant(
                        variant_id="v_bewd",
                        set_code="LOB-EN001",
                        rarity="Ultra Rare",
                        entries=[
                            CollectionEntry(quantity=2, storage_location="Trade Binder", storage_position="P2-S1"),
                            CollectionEntry(quantity=1, storage_location="Bulk Box A", storage_position="Div: Dragons"),
                        ],
                    )
                ],
            ),
            CollectionCard(
                card_id=14558127,
                name="Ash Blossom & Joyous Spring",
                variants=[
                    CollectionVariant(
                        variant_id="v_ash",
                        set_code="RA01-EN008",
                        rarity="Secret Rare",
                        entries=[
                            CollectionEntry(quantity=2, storage_location="Trade Binder", storage_position="P1-S3"),
                        ],
                    )
                ],
            ),
            CollectionCard(
                card_id=84815190,
                name="Baronne de Fleur",
                variants=[
                    CollectionVariant(
                        variant_id="v_baronne",
                        set_code="MAZE-EN051",
                        rarity="Ultra Rare",
                        entries=[
                            CollectionEntry(quantity=1, storage_location=None),
                        ],
                    )
                ],
            ),
        ],
    )

    # Deck needs: 3 Blue-Eyes (including 1 alt-art ID 89631140), 3 Ash (only own 2), 2 Imperm (own 0), 1 Baronne (extra, unassigned)
    deck = Deck(
        name="Blue-Eyes Control",
        main=[89631139, 89631139, 89631140, 14558127, 14558127, 14558127, 10045474, 10045474],
        extra=[84815190],
        side=[],
    )

    api_map = {c.id: c for c in [bewd_api, ash_api, imperm_api, baronne_api]}
    pull = build_deck_pull_list(deck, col, api_map)

    assert pull.deck_name == "Blue-Eyes Control"
    assert pull.total_cards_needed == 9
    assert pull.total_cards_owned == 6
    assert pull.total_cards_missing == 3

    # Groups ordered: Bulk Box A, Trade Binder, Unassigned (None last)
    assert [g.display_name for g in pull.groups] == ["Bulk Box A", "Trade Binder", "Unassigned"]

    # Within Trade Binder: P1-S3 (Ash x2) comes before P2-S1 (Blue-Eyes x2)
    binder_group = next(g for g in pull.groups if g.display_name == "Trade Binder")
    assert [(e.card_name, e.storage_position, e.quantity_to_pull) for e in binder_group.entries] == [
        ("Ash Blossom & Joyous Spring", "P1-S3", 2),
        ("Blue-Eyes White Dragon", "P2-S1", 2),
    ]

    # Bulk Box A supplies the 3rd Blue-Eyes copy
    box_group = next(g for g in pull.groups if g.display_name == "Bulk Box A")
    assert [(e.card_name, e.storage_position, e.quantity_to_pull) for e in box_group.entries] == [
        ("Blue-Eyes White Dragon", "Div: Dragons", 1),
    ]

    # Missing cards: 1 Ash Blossom, 2 Infinite Impermanence
    assert [(m.card_name, m.missing, m.owned, m.needed) for m in pull.missing_cards] == [
        ("Ash Blossom & Joyous Spring", 1, 2, 3),
        ("Infinite Impermanence", 2, 0, 2),
    ]

    # 2-argument call without api_cards_by_id also works cleanly
    simple_deck = Deck(name="Simple", main=[89631139, 99999999])
    simple_pull = build_deck_pull_list(simple_deck, col)
    assert simple_pull.total_cards_owned == 1
    assert simple_pull.total_cards_missing == 1
    assert simple_pull.missing_cards[0].card_name == "Card #99999999"


def test_storage_page_right_click_and_undo_preserves_storage_position(tmp_path):
    """R1-01: Right-clicking a specific slotted stack removes that exact stack in UI & backend, and Undo restores its slot."""
    from src.core.changelog_manager import ChangelogManager

    mock_ui = MagicMock()
    storage_module = import_with_module_mocks(
        "src.ui.storage",
        {"nicegui": mock_ui, "nicegui.ui": mock_ui},
    )

    isolated_changelog = ChangelogManager(str(tmp_path / "changelogs"))
    bewd = ApiCard(
        id=89631139,
        name="Blue-Eyes White Dragon",
        type="Normal Monster",
        frameType="normal",
        desc="...",
        card_sets=[ApiCardSet(set_name="LOB", set_code="LOB-EN001", set_rarity="Ultra Rare")],
    )
    col = Collection(
        name="Binder Test",
        storage_definitions=[
            StorageDefinition(name="Trade Binder", type="Binder", layout_type="binder", pages=10, rows=3, cols=3)
        ],
        cards=[],
    )
    CollectionEditor.apply_change(
        col, bewd, "LOB-EN001", "Ultra Rare", "EN", 1, "Near Mint", True,
        variant_id="v_bewd", mode="ADD", storage_location="Trade Binder", storage_position="P1-S1"
    )
    CollectionEditor.apply_change(
        col, bewd, "LOB-EN001", "Ultra Rare", "EN", 1, "Near Mint", True,
        variant_id="v_bewd", mode="ADD", storage_location="Trade Binder", storage_position="P2-S4"
    )

    with patch.object(storage_module, "persistence") as mock_pers, \
         patch.object(storage_module, "config_manager") as mock_cfg, \
         patch.object(storage_module, "changelog_manager", isolated_changelog), \
         patch.object(storage_module, "ygo_service") as mock_ygo:
        mock_pers.list_collections.return_value = ["binder_test.json"]
        mock_pers.load_ui_state.return_value = {}
        mock_cfg.get_language.return_value = "en"
        mock_ygo._cards_cache = {"en": [bewd]}

        page = storage_module.StoragePage()
        page.state["current_collection"] = col
        page.state["selected_collection_file"] = "binder_test.json"
        page.state["current_storage"] = {"name": "Trade Binder", "layout_type": "binder", "pages": 10, "rows": 3, "cols": 3}
        page.state["in_storage_only"] = True
        page.schedule_save = MagicMock()
        page.render_detail_grid = MagicMock()
        page.render_detail_grid.refresh = MagicMock()
        page.render_pagination_controls = MagicMock()
        page.render_pagination_controls.refresh = MagicMock()
        page.render_undo_button = MagicMock()
        page.render_undo_button.refresh = MagicMock()

        row_p1 = storage_module.StorageRow(
            api_card=bewd, set_code="LOB-EN001", set_name="LOB", rarity="Ultra Rare",
            image_url="", quantity=1, language="EN", condition="Near Mint", first_edition=True,
            image_id=None, variant_id="v_bewd", storage_location="Trade Binder", storage_position="P1-S1",
        )
        row_p2 = storage_module.StorageRow(
            api_card=bewd, set_code="LOB-EN001", set_name="LOB", rarity="Ultra Rare",
            image_url="", quantity=1, language="EN", condition="Near Mint", first_edition=True,
            image_id=None, variant_id="v_bewd", storage_location="Trade Binder", storage_position="P2-S4",
        )
        page.state["rows"] = [row_p1, row_p2]

        # Right-click P2-S4: must remove P2-S4 (not P1-S1) in both backend and UI rows
        asyncio.run(page.handle_right_click(None, row_p2))

        backend_binder_positions = sorted(
            e.storage_position
            for e in col.cards[0].variants[0].entries
            if e.storage_location == "Trade Binder"
        )
        assert backend_binder_positions == ["P1-S1"]
        assert [r.storage_position for r in page.state["rows"]] == ["P1-S1"]

        # Undo: must restore P2-S4 in both backend and UI rows. The undo is
        # saved before it is marked done (#600); the save is mocked here.
        from src.ui import save_conflict
        with patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)):
            asyncio.run(page.undo_last_action())

        col = page.state["current_collection"]
        backend_binder_positions_after_undo = sorted(
            e.storage_position
            for e in col.cards[0].variants[0].entries
            if e.storage_location == "Trade Binder"
        )
        assert backend_binder_positions_after_undo == ["P1-S1", "P2-S4"]
        assert sorted(r.storage_position for r in page.state["rows"]) == ["P1-S1", "P2-S4"]

