"""Unit tests for Item #10 (#547): Deck Builder UX overhaul & WCAG 2.2 AA usability polish."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.models import (
    ApiCard,
    ApiCardImage,
    Collection,
    CollectionCard,
    CollectionEntry,
    CollectionVariant,
    Deck,
)
from src.services.deck_analytics import (
    UNASSIGNED_STORAGE_SENTINEL,
    analyze_deck,
    draw_next_card,
    draw_test_hand,
    is_hand_trap_card,
    mulligan_test_hand,
    opening_hand_probability,
    resolve_target_zone,
)
from src.services.search_service import SearchService
from src.ui import theme
from src.ui.layout import (
    COMMAND_PALETTE_SHORTCUT_JS,
    filter_command_palette_routes,
    search_command_palette_cards,
)
from tests.mock_imports import import_with_module_mocks


def _sample_cards():
    bewd = ApiCard(
        id=89631139,
        name="Blue-Eyes White Dragon",
        type="Normal Monster",
        frameType="normal",
        desc="This legendary dragon is a powerful engine of destruction.",
        level=8,
        atk=3000,
        def_=2500,
        archetype="Blue-Eyes",
        card_images=[
            ApiCardImage(id=89631139, image_url="https://ex/1.jpg", image_url_small="https://ex/1s.jpg"),
            ApiCardImage(id=89631140, image_url="https://ex/1a.jpg", image_url_small="https://ex/1as.jpg"),
        ],
    )
    ash = ApiCard(
        id=14558127,
        name="Ash Blossom & Joyous Spring",
        type="Tuner Monster",
        frameType="effect",
        desc="When a card or effect is activated (Quick Effect): You can discard this card; negate that effect.",
        level=3,
        atk=0,
        def_=1800,
        archetype=None,
    )
    spell = ApiCard(
        id=24224830,
        name="Called by the Grave",
        type="Spell Card",
        frameType="spell",
        desc="Target 1 monster in your opponent's GY; banish it.",
        race="Quick-Play",
    )
    imperm = ApiCard(
        id=10045474,
        name="Infinite Impermanence",
        type="Trap Card",
        frameType="trap",
        desc="If you control no cards, you can activate this card from your hand.",
        race="Normal",
    )
    synchro = ApiCard(
        id=59822133,
        name="Blue-Eyes Spirit Dragon",
        type="Synchro Monster",
        frameType="synchro",
        desc="1 Tuner + 1+ non-Tuner Blue-Eyes monsters.",
        level=9,
        atk=2500,
        def_=3000,
        archetype="Blue-Eyes",
    )
    xyz = ApiCard(
        id=26034577,
        name="Superdreadnought Rail Cannon Juggernaut Liebe",
        type="XYZ Monster",
        frameType="xyz",
        desc="Rank 11 Machine Xyz Monster.",
        level=11,
        atk=4000,
        def_=4000,
    )
    link = ApiCard(
        id=29301450,
        name="S:P Little Knight",
        type="Link Monster",
        frameType="link",
        desc="2 Effect Monsters",
        linkval=2,
        atk=1600,
    )
    fusion = ApiCard(
        id=23995346,
        name="Blue-Eyes Ultimate Dragon",
        type="Fusion Monster",
        frameType="fusion",
        desc="3 Blue-Eyes White Dragons.",
        level=12,
        atk=4500,
        def_=3800,
        archetype="Blue-Eyes",
    )
    return {c.id: c for c in (bewd, ash, spell, imperm, synchro, xyz, link, fusion)}


def _sample_collection():
    return Collection(
        name="Test Collection",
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
                            CollectionEntry(quantity=2, storage_location="Trade Binder", storage_position="P1-S1"),
                            CollectionEntry(quantity=1, storage_location=None),
                        ],
                    )
                ],
            ),
            CollectionCard(
                card_id=14558127,
                name="Ash Blossom & Joyous Spring",
                variants=[
                    CollectionVariant(
                        variant_id="v2",
                        set_code="DUDE-EN003",
                        rarity="Ultra Rare",
                        entries=[
                            CollectionEntry(quantity=2, storage_location="Trade Binder", storage_position="P1-S2"),
                        ],
                    )
                ],
            ),
            CollectionCard(
                card_id=59822133,
                name="Blue-Eyes Spirit Dragon",
                variants=[
                    CollectionVariant(
                        variant_id="v3",
                        set_code="SHVI-EN052",
                        rarity="Secret Rare",
                        entries=[
                            CollectionEntry(quantity=1, storage_location="Box A", storage_position="Div: Extra"),
                        ],
                    )
                ],
            ),
        ],
    )


# ---------------------------------------------------------------------------
# 1. Pure Deck Analytics, Ownership Reconciliation & Curve Stats
# ---------------------------------------------------------------------------


def test_analyze_deck_breakdown_curve_archetypes_handtraps_and_ownership():
    cards = _sample_cards()
    col = _sample_collection()
    # Deck uses 1 base BEWD + 2 alt-art BEWD (=3 total), 3 Ash (own 2 -> missing 1),
    # 1 Called by the Grave (own 0 -> missing 1), 2 Imperm (own 0 -> missing 2),
    # Extra: 1 Spirit Dragon (own 1), 1 Xyz (own 0 -> missing 1), 1 Link-2 (own 0 -> missing 1)
    # Side: 1 Fusion (own 0 -> missing 1)
    deck = Deck(
        name="Blue-Eyes Test",
        main=[89631139, 89631140, 89631140, 14558127, 14558127, 14558127, 24224830, 10045474, 10045474],
        extra=[59822133, 26034577, 29301450],
        side=[23995346],
    )

    stats = analyze_deck(deck, cards, collection=col)

    assert stats.main_count == 9
    assert stats.extra_count == 3
    assert stats.side_count == 1
    assert stats.total_count == 13
    assert stats.main_monster_count == 6
    assert stats.main_spell_count == 1
    assert stats.main_trap_count == 2
    assert stats.level_distribution == {3: 3, 8: 3, 9: 1}
    assert stats.rank_distribution == {11: 1}
    assert stats.link_distribution == {2: 1}
    assert stats.curve_summary == {"Lv 3": 3, "Lv 8": 3, "Lv 9": 1, "Rk 11": 1, "Link-2": 1}
    assert stats.archetype_counts["Blue-Eyes"] == 5  # 3 BEWD + 1 Spirit + 1 Ultimate
    assert stats.hand_trap_count == 5  # 3 Ash + 2 Imperm
    assert is_hand_trap_card(cards[14558127]) is True
    assert is_hand_trap_card(cards[10045474]) is True
    assert is_hand_trap_card(cards[89631139]) is False

    # Ownership reconciliation (alt-art 89631140 resolves to base 89631139 where 3 are owned)
    assert stats.has_reference_collection is True
    assert stats.total_needed == 13
    assert stats.total_owned == 6  # 3 BEWD + 2 Ash + 1 Spirit
    assert stats.total_missing == 7
    assert stats.missing_by_card[14558127] == 1
    assert stats.missing_by_card[24224830] == 1
    assert stats.missing_by_card[10045474] == 2
    assert 89631139 not in stats.missing_by_card

    # Storage-filtered ownership ("Trade Binder" only has 2 BEWD + 2 Ash = 4 owned)
    binder_stats = analyze_deck(deck, cards, collection=col, reference_storage="Trade Binder")
    assert binder_stats.total_owned == 4
    assert binder_stats.total_missing == 9
    assert binder_stats.missing_by_card[89631139] == 1

    # Unassigned storage filter (only 1 BEWD is unassigned)
    unassigned_stats = analyze_deck(
        deck, cards, collection=col, reference_storage=UNASSIGNED_STORAGE_SENTINEL
    )
    assert unassigned_stats.total_owned == 1
    assert unassigned_stats.total_missing == 12

    # No reference collection -> all owned
    no_ref = analyze_deck(deck, cards, collection=None)
    assert no_ref.has_reference_collection is False
    assert no_ref.total_owned == 13
    assert no_ref.total_missing == 0


def test_opening_hand_probability_exact_hypergeometric():
    # 40-card deck with 3 copies, drawing 5: 1 - C(37,5)/C(40,5) = 0.3376...
    prob = opening_hand_probability(40, 3, hand_size=5, min_hits=1)
    assert pytest.approx(prob, abs=1e-4) == 0.3376
    assert opening_hand_probability(40, 0, hand_size=5) == 0.0
    assert opening_hand_probability(40, 40, hand_size=5) == 1.0
    assert opening_hand_probability(0, 0, hand_size=5) == 0.0


# ---------------------------------------------------------------------------
# 2. Opening Test-Hand Simulator (Seeded, 6th Draw, Mulligan, Non-Mutating)
# ---------------------------------------------------------------------------


def test_test_hand_simulator_is_seeded_and_never_mutates_deck():
    original_main = list(range(1, 41))
    snapshot = list(original_main)

    h1 = draw_test_hand(original_main, count=5, seed=12345)
    h2 = draw_test_hand(original_main, count=5, seed=12345)
    assert h1.hand == h2.hand
    assert h1.remaining_deck == h2.remaining_deck
    assert len(h1.hand) == 5
    assert len(h1.remaining_deck) == 35
    assert original_main == snapshot  # Never mutated

    # Draw 6th card without mutating h1 or original_main
    h1_after_6th, drawn = draw_next_card(h1)
    assert drawn == h1.remaining_deck[0]
    assert len(h1_after_6th.hand) == 6
    assert len(h1_after_6th.remaining_deck) == 34
    assert len(h1.hand) == 5  # Previous state untouched
    assert original_main == snapshot

    # Mulligan draws a fresh 5-card hand, increments mulligan_count, and preserves original_main
    mull = mulligan_test_hand(original_main, previous_state=h1_after_6th, count=5, seed=99999)
    assert len(mull.hand) == 5
    assert len(mull.remaining_deck) == 35
    assert mull.mulligan_count == 1
    assert mull.hand != h1.hand
    assert original_main == snapshot

    # Exhausted deck edge case
    tiny = draw_test_hand([10, 20], count=5, seed=7)
    assert len(tiny.hand) == 2
    assert tiny.remaining_deck == []
    tiny_next, none_card = draw_next_card(tiny)
    assert none_card is None
    assert tiny_next.hand == tiny.hand


# ---------------------------------------------------------------------------
# 3. Quick-Add Zone Router (Extra Auto-Routing + Side Override + Copy Limits)
# ---------------------------------------------------------------------------


def test_resolve_target_zone_extra_routing_side_override_and_copy_limits():
    cards = _sample_cards()
    deck = Deck(name="RouteTest", main=[89631139, 89631139, 89631139], extra=[], side=[])

    # Fusion / Synchro / Xyz / Link auto-route to 'extra' unless 'side' requested
    for extra_id in (23995346, 59822133, 26034577, 29301450):
        r_auto = resolve_target_zone(cards[extra_id], "auto", current_deck=deck)
        assert r_auto.target_zone == "extra"
        assert r_auto.rerouted is False

        r_main = resolve_target_zone(cards[extra_id], "main", current_deck=deck)
        assert r_main.target_zone == "extra"
        assert r_main.rerouted is True
        assert "Extra Deck" in (r_main.feedback or "")

        r_side = resolve_target_zone(cards[extra_id], "side", current_deck=deck)
        assert r_side.target_zone == "side"
        assert r_side.rerouted is False

    # Main Deck card requested for 'extra' reroutes to 'main'
    r_bewd_extra = resolve_target_zone(cards[89631139], "extra", current_deck=deck)
    assert r_bewd_extra.target_zone == "main"
    assert r_bewd_extra.rerouted is True
    assert r_bewd_extra.exceeds_limit is True  # Already 3 copies in deck
    assert "Copy limit exceeded" in (r_bewd_extra.feedback or "")

    # Classical banlist feedback (Forbidden / Limited)
    r_forbid = resolve_target_zone(
        cards[24224830],
        "main",
        current_deck=deck,
        banlist_map={"24224830": "Forbidden"},
        banlist_type="classical",
    )
    assert r_forbid.max_copies == 0
    assert r_forbid.exceeds_limit is True
    assert "Forbidden" in (r_forbid.feedback or "")


# ---------------------------------------------------------------------------
# 4. Deck Builder UI/UX Contracts (Quick-Add, Accessible Tiles, Persistent Sub-Nav)
# ---------------------------------------------------------------------------


def _build_mocked_deck_builder():
    mock_ui = MagicMock()
    # Make @ui.refreshable preserve the decorated function cleanly
    mock_ui.refreshable = lambda fn: fn
    mock_ui.ui.refreshable = lambda fn: fn
    db_mod = import_with_module_mocks(
        "src.ui.deck_builder",
        {"nicegui": mock_ui, "nicegui.ui": mock_ui},
    )
    return db_mod, mock_ui


def test_deck_builder_quick_add_accessible_tiles_and_persistent_subnav():
    db_mod, mock_ui = _build_mocked_deck_builder()
    cards = _sample_cards()
    col = _sample_collection()

    with patch.object(db_mod, "persistence") as persist_mock, \
         patch.object(db_mod, "config_manager") as cfg_mock, \
         patch.object(db_mod, "image_manager") as img_mock:
        persist_mock.load_ui_state.return_value = {}
        cfg_mock.get_deck_builder_page_size.return_value = 50
        img_mock.image_exists.return_value = False

        page = db_mod.DeckBuilderPage()
        page.api_card_map = cards
        page.alt_art_map = {89631140: 89631139}
        page.state["current_deck"] = Deck(name="Playtest", main=[89631139] * 6, extra=[], side=[])
        page.state["current_deck_name"] = "Playtest"
        page.state["reference_collection"] = col
        page.save_current_deck = AsyncMock()
        page.refresh_zone = MagicMock()
        page.update_zone_headers = MagicMock()
        page.render_header = MagicMock()

        # Quick-add routes Link monster to Extra Deck even if 'main' passed
        route = asyncio.run(page.quick_add_card(cards[29301450], "main"))
        assert route.target_zone == "extra"
        assert 29301450 in page.state["current_deck"].extra

        # Quick-add respects Side Deck explicitly
        route_side = asyncio.run(page.quick_add_card(cards[29301450], "side"))
        assert route_side.target_zone == "side"
        assert 29301450 in page.state["current_deck"].side

        # Accessible tile action bar (-1 / i / +1) + non-color-only unowned indicator
        mock_ui.ui.button.reset_mock()
        mock_ui.ui.label.reset_mock()
        mock_ui.ui.card.reset_mock()
        # 29301450 is unowned in col -> must render dashed border class + '-1' badge + tile action bar
        page._render_deck_card(29301450, "extra", {}, page._get_filtered_owned_map())

        btn_labels = [c.args[0] for c in mock_ui.ui.button.call_args_list if c.args]
        assert "-1" in btn_labels
        assert "i" in btn_labels
        assert "+1" in btn_labels

        label_texts = [c.args[0] for c in mock_ui.ui.label.call_args_list if c.args]
        assert "-1" in label_texts  # Non-color-only missing copy badge

        card_classes = [c.args[0] for c in mock_ui.ui.card.return_value.classes.call_args_list if c.args]
        assert any("oy-deck-tile-missing" in cls for cls in card_classes)

        # Persistent right-pane sub-nav switching & non-mutating test hand
        page.zones_panel = MagicMock()
        page.hand_panel = MagicMock()
        page.pull_panel = MagicMock()
        page.empty_deck_banner = MagicMock()

        main_before = list(page.state["current_deck"].main)
        page.set_right_tab("hand")
        assert page.state["active_right_tab"] == "hand"
        page.zones_panel.set_visibility.assert_called_with(False)
        page.hand_panel.set_visibility.assert_called_with(True)
        page.pull_panel.set_visibility.assert_called_with(False)

        hand_state = page.new_test_hand(seed=42)
        assert hand_state is not None and len(hand_state.hand) == 5
        after_6th = page.draw_sixth_test_card()
        assert after_6th is not None and len(after_6th.hand) == 6
        mull = page.mulligan_current_test_hand(seed=43)
        assert mull is not None and len(mull.hand) == 5 and mull.mulligan_count == 1
        assert page.state["current_deck"].main == main_before  # Deck untouched!

        page.set_right_tab("pull")
        assert page.state["active_right_tab"] == "pull"
        page.pull_panel.set_visibility.assert_called_with(True)

        page.set_right_tab("zones")
        assert page.state["active_right_tab"] == "zones"
        page.zones_panel.set_visibility.assert_called_with(True)


def test_deck_builder_header_decluttered_without_duplicate_save_as():
    db_mod, mock_ui = _build_mocked_deck_builder()

    with patch.object(db_mod, "persistence") as persist_mock, \
         patch.object(db_mod, "config_manager") as cfg_mock:
        persist_mock.load_ui_state.return_value = {}
        cfg_mock.get_deck_builder_page_size.return_value = 50

        page = db_mod.DeckBuilderPage()
        page.state["available_deck_groups"] = ["main"]
        page.state["available_decks"] = ["Test.ydk"]
        page.state["available_banlists"] = ["TCG"]
        page.state["current_banlist_name"] = "TCG"

        mock_ui.ui.button.reset_mock()
        mock_ui.ui.menu_item.reset_mock()
        page.render_header()

        # No duplicate top-level save_as icon buttons
        save_as_btns = [
            c for c in mock_ui.ui.button.call_args_list
            if c.kwargs.get("icon") == "save_as"
        ]
        assert len(save_as_btns) == 0

        # Secondary actions grouped cleanly in Deck Actions menu
        menu_labels = [c.args[0] for c in mock_ui.ui.menu_item.call_args_list if c.args]
        assert "Save Deck" in menu_labels
        assert "Save Deck As…" in menu_labels
        assert "Save Banlist As…" in menu_labels
        assert "Delete Deck" in menu_labels


# ---------------------------------------------------------------------------
# 5. WCAG 2.2 AA Theme Tokens, Focus/Reduced-Motion, and Cmd+K Palette
# ---------------------------------------------------------------------------


def _relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1, l2 = sorted([_relative_luminance(fg_hex), _relative_luminance(bg_hex)], reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def test_wcag_22_aa_theme_tokens_focus_reduced_motion_and_touch_targets():
    css = theme.GLOBAL_CSS
    assert "--oy-muted: #9c95b2;" in css
    assert "--oy-faint: #8f88a6;" in css
    assert ":focus-visible" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert ".btn-accent .kbd" in css
    assert "min-height: 44px;" in css
    assert ".oy-deck-tile-missing" in css
    assert "border: 2px dashed var(--oy-red)" in css

    # Verify WCAG 2.2 AA (>= 4.5:1) contrast of upgraded dark tokens against dark canvas #0a0912
    assert _contrast_ratio("#9c95b2", "#0a0912") >= 4.5
    assert _contrast_ratio("#8f88a6", "#0a0912") >= 4.5


def test_command_palette_route_filter_card_search_and_input_guard():
    # Route filtering
    all_routes = filter_command_palette_routes("")
    assert len(all_routes) >= 10
    deck_routes = filter_command_palette_routes("deck")
    assert any(path == "/decks" for _, path, _ in deck_routes)
    assert filter_command_palette_routes("zzzz-no-such-route") == []

    # Card search with in-memory SearchService
    svc = SearchService()
    svc.build_index(list(_sample_cards().values()), primary_language="en")
    hits = search_command_palette_cards("Blue-Eyes", limit=4, service=svc)
    assert len(hits) >= 1
    assert any("Blue-Eyes" in h["name"] for h in hits)
    assert search_command_palette_cards("a", service=svc) == []  # <2 chars ignored

    # Shortcut JS guards against typing inside INPUT/TEXTAREA/SELECT/contentEditable
    assert "INPUT" in COMMAND_PALETTE_SHORTCUT_JS
    assert "TEXTAREA" in COMMAND_PALETTE_SHORTCUT_JS
    assert "SELECT" in COMMAND_PALETTE_SHORTCUT_JS
    assert "isContentEditable" in COMMAND_PALETTE_SHORTCUT_JS
    assert "metaKey || e.ctrlKey" in COMMAND_PALETTE_SHORTCUT_JS


# ---------------------------------------------------------------------------
# 6. Round 2 Regression Tests (R1-01 through R1-04)
# ---------------------------------------------------------------------------


def test_r1_01_command_palette_creates_search_input_before_results_container():
    import src.ui.layout as layout_mod

    creation_order = []

    def _make_elem(kind):
        el = MagicMock()
        el.__enter__ = MagicMock(return_value=el)
        el.__exit__ = MagicMock(return_value=False)

        def _classes(cls=""):
            if kind == "column" and "max-h-[60vh]" in cls:
                creation_order.append("results_container")
            return el

        el.classes.side_effect = _classes
        el.props.return_value = el
        return el

    def _mock_input(*args, **kwargs):
        creation_order.append("search_input")
        return _make_elem("input")

    def _mock_column(*args, **kwargs):
        return _make_elem("column")

    with patch.object(layout_mod, "ui") as ui_mock:
        ui_mock.dialog.return_value = _make_elem("dialog")
        ui_mock.card.return_value = _make_elem("card")
        ui_mock.row.return_value = _make_elem("row")
        ui_mock.button.return_value = _make_elem("button")
        ui_mock.label.return_value = _make_elem("label")
        ui_mock.icon.return_value = _make_elem("icon")
        ui_mock.input.side_effect = _mock_input
        ui_mock.column.side_effect = _mock_column

        layout_mod._build_command_palette()

    assert "search_input" in creation_order
    assert "results_container" in creation_order
    assert creation_order.index("search_input") < creation_order.index("results_container")


def test_r1_02_mobile_grid_column_minimums_fit_44px_touch_targets_unclipped():
    import re

    mobile_idx = theme.GLOBAL_CSS.find("@media (max-width: 767px)")
    assert mobile_idx != -1
    mobile_block = theme.GLOBAL_CSS[mobile_idx:]

    deck_match = re.search(
        r"#deck-main,\s*#deck-extra,\s*#deck-side\s*\{[^}]*minmax\((\d+)px,\s*1fr\)",
        mobile_block,
    )
    assert deck_match is not None
    assert int(deck_match.group(1)) >= 132  # 3 x 44px tile action buttons fit unclipped

    gallery_match = re.search(
        r"#gallery-list\s*\{[^}]*minmax\((\d+)px,\s*1fr\)",
        mobile_block,
    )
    assert gallery_match is not None
    assert int(gallery_match.group(1)) >= 104  # 2 x 44px quick-add buttons + gap fit unclipped


def test_r1_03_main_deck_mutations_invalidate_stale_test_hand_state():
    db_mod, _ = _build_mocked_deck_builder()
    cards = _sample_cards()

    with patch.object(db_mod, "persistence") as persist_mock, \
         patch.object(db_mod, "config_manager") as cfg_mock:
        persist_mock.load_ui_state.return_value = {}
        cfg_mock.get_deck_builder_page_size.return_value = 50

        page = db_mod.DeckBuilderPage()
        page.api_card_map = cards
        page.state["current_deck"] = Deck(name="HandTest", main=[89631139] * 10, extra=[], side=[])
        page.state["current_deck_name"] = "HandTest"
        page.save_current_deck = AsyncMock()
        page.refresh_zone = MagicMock()
        page.update_zone_headers = MagicMock()
        page.render_header = MagicMock()
        page.refresh_deck_area = MagicMock()
        page.refresh_search_results = MagicMock()
        page.deck_changelog_manager = MagicMock()
        page.pending_log = MagicMock(has_pending=MagicMock(return_value=False))  # saves are mocked (#600)
        page.flush_pending_save = AsyncMock()

        # 1. Add to main clears test_hand_state
        page.new_test_hand(seed=11)
        assert page.state["test_hand_state"] is not None
        asyncio.run(page.add_card_to_deck(14558127, 1, "main"))
        assert page.state["test_hand_state"] is None

        # Switching back to 'hand' draws from the updated 11-card main deck
        page.set_right_tab("hand")
        assert page.state["test_hand_state"] is not None
        assert len(page.state["test_hand_state"].hand) + len(page.state["test_hand_state"].remaining_deck) == 11

        # 2. Remove from main clears test_hand_state
        asyncio.run(page.remove_card_from_deck(14558127, "main"))
        assert page.state["test_hand_state"] is None

        # 3. Drag-and-drop touching main clears test_hand_state
        page.new_test_hand(seed=12)
        assert page.state["test_hand_state"] is not None
        evt = MagicMock()
        evt.args = {
            "detail": {
                "from_zone": "main",
                "to_zone": "side",
                "from_ids": [str(89631139)] * 9,
                "to_ids": [str(89631139)],
                "old_index": 0,
                "new_index": 0,
            }
        }
        asyncio.run(page.handle_deck_change(evt))
        assert page.state["test_hand_state"] is None

        # 4. Undo touching main clears test_hand_state
        page.new_test_hand(seed=13)
        assert page.state["test_hand_state"] is not None
        page._save_deck_copy = AsyncMock()  # the undo is marked only after its save (#600)
        page.deck_changelog_manager.get_last_change.return_value = {
            "action": "ADD",
            "card_data": {"card_id": 89631139, "target_zone": "main"},
            "quantity": 1,
        }
        asyncio.run(page.undo_last_action())
        assert page.state["test_hand_state"] is None

        # 5. Creating a new deck clears test_hand_state
        page.new_test_hand(seed=14)
        assert page.state["test_hand_state"] is not None
        page._add_deck = AsyncMock(return_value="FreshDeck.ydk")
        with patch.object(db_mod, "run", MagicMock(io_bound=AsyncMock(return_value=["FreshDeck.ydk"]))):
            assert asyncio.run(page.create_new_deck("FreshDeck"))
        assert page.state["test_hand_state"] is None


def test_r1_04_downstream_ownership_refresh_and_alt_art_tile_preservation():
    db_mod, _ = _build_mocked_deck_builder()
    cards = _sample_cards()
    col = _sample_collection()

    with patch.object(db_mod, "persistence") as persist_mock, \
         patch.object(db_mod, "config_manager") as cfg_mock:
        persist_mock.load_ui_state.return_value = {}
        cfg_mock.get_deck_builder_page_size.return_value = 50

        page = db_mod.DeckBuilderPage()
        page.api_card_map = cards
        page.alt_art_map = {89631140: 89631139}
        page.state["current_deck"] = Deck(name="AltArtTest", main=[89631140], extra=[], side=[89631139])
        page.state["current_deck_name"] = "AltArtTest"
        page.state["reference_collection"] = col
        page.save_current_deck = AsyncMock()
        page.refresh_zone = MagicMock()
        page.update_zone_headers = MagicMock()
        page.render_header = MagicMock()
        page.deck_changelog_manager = MagicMock()

        # Adding an alt-art copy via quick_add_card preserves alt-art card_id 89631140
        asyncio.run(page.quick_add_card(cards[89631139], "main", card_id_override=89631140))
        assert page.state["current_deck"].main == [89631140, 89631140]

        # Main change with reference_collection refreshes main AND downstream extra/side zones
        refreshed = [c.args[0] for c in page.refresh_zone.call_args_list]
        assert "main" in refreshed
        assert "extra" in refreshed
        assert "side" in refreshed

        # Removing from main also refreshes downstream zones
        page.refresh_zone.reset_mock()
        asyncio.run(page.remove_card_from_deck(89631140, "main"))
        refreshed_after_rm = [c.args[0] for c in page.refresh_zone.call_args_list]
        assert "main" in refreshed_after_rm
        assert "extra" in refreshed_after_rm
        assert "side" in refreshed_after_rm
