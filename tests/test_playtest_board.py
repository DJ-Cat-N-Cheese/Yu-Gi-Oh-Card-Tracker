"""Comprehensive unit & integration tests for Item #11 (#548): Manual 2-Deck Playtest Board."""

from __future__ import annotations

import ast
import copy
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core.models import Deck
from src.services.playtest_engine import (
    PHASE_ORDER,
    Phase,
    PlaytestEngine,
    Position,
    Zone,
)
from src.services.playtest_view_model import (
    classify_visual_frame,
    resolve_card_image_urls,
    serialize_playtest_state,
)
from src.ui.components.playtest_board_assets import PLAYTEST_BOARD_CSS, PLAYTEST_BOARD_JS
from src.ui.deck_builder import DeckBuilderPage, build_playtest_navigation_url
from src.ui.layout import NAV_ITEMS, PALETTE_ROUTES, filter_command_palette_routes
from src.ui.playtest import (
    PLAYTEST_SHORTCUT_JS,
    PlaytestPage,
    _resolve_initial_deck_key,
    card_tile_accessible_label,
    decode_deck_key,
    encode_deck_key,
)


def _sample_deck(name: str, main_start: int = 1000, main_count: int = 10, extra_count: int = 3) -> Deck:
    return Deck(
        name=name,
        main=[main_start + i for i in range(main_count)],
        extra=[main_start + 500 + i for i in range(extra_count)],
        side=[main_start + 900],
    )


def _sample_metadata() -> dict:
    meta = {}
    for cid in range(1000, 1020):
        meta[cid] = {
            "name": f"Main Monster {cid}",
            "type": "Effect Monster",
            "atk": 1800,
            "def": 1200,
        }
    for cid in range(1500, 1510):
        meta[cid] = {
            "name": f"Xyz Boss {cid}",
            "type": "XYZ Monster",
            "atk": 2500,
            "def": 2000,
        }
    for cid in range(2000, 2020):
        meta[cid] = {
            "name": f"P2 Spell {cid}",
            "type": "Spell Card",
            "atk": None,
            "def": None,
        }
    for cid in range(2500, 2510):
        meta[cid] = {
            "name": f"P2 Link {cid}",
            "type": "Link Monster",
            "atk": 2200,
            "def": None,
        }
    return meta


# ---------------------------------------------------------------------------
# Engine initialization, determinism, solo mode, zero source mutation
# ---------------------------------------------------------------------------


def test_seeded_duel_init_and_zero_source_deck_mutation():
    p1 = _sample_deck("Blue-Eyes", main_start=1000, main_count=12, extra_count=3)
    p2 = _sample_deck("Sky Striker", main_start=2000, main_count=12, extra_count=2)
    p1_before = copy.deepcopy(p1.model_dump())
    p2_before = copy.deepcopy(p2.model_dump())
    meta = _sample_metadata()

    e1 = PlaytestEngine()
    s1 = e1.start_duel(p1, p2, seed=42, starting_lp=8000, opening_hand=5, card_metadata=meta)

    e2 = PlaytestEngine()
    s2 = e2.start_duel(p1, p2, seed=42, starting_lp=8000, opening_hand=5, card_metadata=meta)

    assert len(s1.players["p1"].hand) == 5
    assert len(s1.players["p1"].main_deck) == 7
    assert len(s1.players["p1"].extra_deck) == 3
    assert len(s1.players["p2"].hand) == 5
    assert len(s1.players["p2"].main_deck) == 7
    assert len(s1.players["p2"].extra_deck) == 2
    assert s1.is_solo is False

    # Deterministic shuffle with identical seed
    assert [c.card_id for c in s1.players["p1"].hand] == [c.card_id for c in s2.players["p1"].hand]
    assert [c.card_id for c in s1.players["p2"].main_deck] == [c.card_id for c in s2.players["p2"].main_deck]

    # Perform heavy mutations in engine and ensure source Deck models remain untouched
    e1.draw("p1", 2)
    e1.mill("p1", 2)
    e1.move_card(s1.players["p1"].hand[0].instance_id, "p1", Zone.MMZ, target_slot=0)
    e1.move_card(s1.players["p1"].extra_deck[0].instance_id, "p1", Zone.EMZ, target_slot=0)

    assert p1.model_dump() == p1_before
    assert p2.model_dump() == p2_before


def test_solo_goldfish_mode_leaves_p2_empty():
    p1 = _sample_deck("Combo Deck", main_start=1000, main_count=10, extra_count=2)
    engine = PlaytestEngine()
    state = engine.start_duel(p1, p2_deck=None, seed=7, opening_hand=5)

    assert state.is_solo is True
    assert len(state.players["p1"].hand) == 5
    assert len(state.players["p1"].main_deck) == 5
    assert state.players["p2"].hand == []
    assert state.players["p2"].main_deck == []
    assert state.players["p2"].extra_deck == []
    assert state.players["p2"].lp == 8000


def test_seeded_coin_and_die_determinism():
    p1 = _sample_deck("Test", main_count=6)
    e1 = PlaytestEngine()
    e2 = PlaytestEngine()
    e1.start_duel(p1, seed=1337)
    e2.start_duel(p1, seed=1337)

    coins_1 = [e1.flip_coin() for _ in range(8)]
    dice_1 = [e1.roll_die() for _ in range(8)]
    coins_2 = [e2.flip_coin() for _ in range(8)]
    dice_2 = [e2.roll_die() for _ in range(8)]

    assert coins_1 == coins_2
    assert dice_1 == dice_2
    assert all(c in ("HEADS", "TAILS") for c in coins_1)
    assert all(1 <= d <= 6 for d in dice_1)


# ---------------------------------------------------------------------------
# Deck actions: draw, mill, excavate, shuffle
# ---------------------------------------------------------------------------


def test_draw_mill_excavate_shuffle_and_deck_out():
    p1 = _sample_deck("DeckOps", main_start=1000, main_count=8, extra_count=0)
    engine = PlaytestEngine()
    engine.start_duel(p1, seed=99, opening_hand=5, reshuffle=False)

    # Top 3 remaining are 1005, 1006, 1007
    peeked = engine.excavate("p1", 3)
    assert [c.card_id for c in peeked] == [1005, 1006, 1007]
    # Excavate must not remove cards from deck
    assert [c.card_id for c in engine.state.players["p1"].main_deck] == [1005, 1006, 1007]

    drawn = engine.draw("p1", 1)
    assert len(drawn) == 1 and drawn[0].card_id == 1005
    milled = engine.mill("p1", 2)
    assert [c.card_id for c in milled] == [1006, 1007]
    assert len(engine.state.players["p1"].main_deck) == 0
    assert len(engine.state.players["p1"].gy) == 2

    # Deck out returns empty list gracefully
    assert engine.draw("p1", 1) == []
    assert "Deck Out" in engine.state.log[0].message

    engine.mark_deck_searched("p1")
    assert engine.state.players["p1"].deck_searched is True
    engine.shuffle_deck("p1")
    assert engine.state.players["p1"].deck_searched is False


# ---------------------------------------------------------------------------
# All Master Rule 5 zone moves, slot validation, and position flips
# ---------------------------------------------------------------------------


def test_all_zone_moves_slot_validation_and_positions():
    p1 = _sample_deck("MR5", main_start=1000, main_count=10, extra_count=3)
    engine = PlaytestEngine()
    engine.start_duel(p1, seed=11, opening_hand=6, reshuffle=False)

    hand = engine.state.players["p1"].hand
    c0, c1, c2, c3, c4, c5 = hand[0], hand[1], hand[2], hand[3], hand[4], hand[5]
    ex0, ex1, ex2 = engine.state.players["p1"].extra_deck

    # MMZ explicit & auto slot
    engine.move_card(c0.instance_id, "p1", Zone.MMZ, target_slot=0, position=Position.ATK)
    assert engine.state.players["p1"].mmz[0].instance_id == c0.instance_id

    # Occupied slot rejected
    with pytest.raises(ValueError, match="already occupied"):
        engine.move_card(c1.instance_id, "p1", Zone.MMZ, target_slot=0)

    # Out-of-bounds slot rejected
    with pytest.raises(ValueError, match="0..4"):
        engine.move_card(c1.instance_id, "p1", Zone.MMZ, target_slot=5)

    # STZ face-down set
    engine.move_card(c1.instance_id, "p1", Zone.STZ, target_slot=2, face_down=True)
    assert engine.state.players["p1"].stz[2].position == Position.FACE_DOWN_ST
    assert engine.state.players["p1"].stz[2].face_down is True

    # Field Zone replacement sends previous Field Spell to owner's GY
    engine.move_card(c2.instance_id, "p1", Zone.FIELD_ZONE)
    assert engine.state.players["p1"].field_zone.instance_id == c2.instance_id
    engine.move_card(c3.instance_id, "p1", Zone.FIELD_ZONE)
    assert engine.state.players["p1"].field_zone.instance_id == c3.instance_id
    assert any(c.instance_id == c2.instance_id for c in engine.state.players["p1"].gy)

    # EMZ 0 & 1 + full EMZ validation
    engine.move_card(ex0.instance_id, "p1", Zone.EMZ, target_slot=0)
    engine.move_card(ex1.instance_id, "p1", Zone.EMZ, target_slot=1)
    with pytest.raises(ValueError, match="Extra Monster Zones are occupied"):
        engine.move_card(ex2.instance_id, "p1", Zone.EMZ)

    # Banished face-down & face-up
    engine.move_card(c4.instance_id, "p1", Zone.BANISHED, face_down=True)
    assert engine.state.players["p1"].banished[0].face_down is True
    engine.move_card(c5.instance_id, "p1", Zone.BANISHED, face_down=False)
    assert engine.state.players["p1"].banished[0].face_down is False

    # Deck top & Deck bottom & Extra Deck return
    engine.move_card(c4.instance_id, "p1", Zone.MAIN_DECK, deck_position="top")
    assert engine.state.players["p1"].main_deck[0].instance_id == c4.instance_id
    engine.move_card(c5.instance_id, "p1", Zone.MAIN_DECK, deck_position="bottom")
    assert engine.state.players["p1"].main_deck[-1].instance_id == c5.instance_id
    engine.move_card(ex0.instance_id, "p1", Zone.EXTRA_DECK)
    assert engine.state.players["p1"].extra_deck[0].instance_id == ex0.instance_id

    # Position flips
    engine.set_position(c0.instance_id, Position.DEF)
    assert c0.position == Position.DEF and c0.face_down is False
    engine.toggle_face_down(c0.instance_id)
    assert c0.position == Position.FACE_DOWN_DEF and c0.face_down is True
    engine.toggle_battle_position(c0.instance_id)
    assert c0.position == Position.FACE_DOWN_ATK and c0.face_down is True
    engine.toggle_face_down(c0.instance_id)
    assert c0.position == Position.ATK and c0.face_down is False


# ---------------------------------------------------------------------------
# Xyz materials, Tokens, Counters
# ---------------------------------------------------------------------------


def test_xyz_attach_detach_and_auto_detach_on_leave_field():
    p1 = _sample_deck("XyzTest", main_start=1000, main_count=8, extra_count=2)
    engine = PlaytestEngine()
    engine.start_duel(p1, seed=5, opening_hand=5, card_metadata=_sample_metadata())

    xyz_card = engine.state.players["p1"].extra_deck[0]
    m1 = engine.state.players["p1"].hand[0]
    m2 = engine.state.players["p1"].hand[1]

    engine.move_card(xyz_card.instance_id, "p1", Zone.EMZ, target_slot=0)
    engine.attach_material(m1.instance_id, xyz_card.instance_id)
    engine.attach_material(m2.instance_id, xyz_card.instance_id)

    assert len(xyz_card.attached_xyz) == 2
    assert m1.zone == Zone.XYZ_MATERIAL
    assert engine.find_card(m1.instance_id) is m1

    # Detach m1 to GY
    engine.detach_material(m1.instance_id, Zone.GY)
    assert len(xyz_card.attached_xyz) == 1
    assert engine.state.players["p1"].gy[0].instance_id == m1.instance_id

    # Moving Xyz boss off field auto-detaches remaining material (m2) to owner's GY
    engine.move_card(xyz_card.instance_id, "p1", Zone.GY)
    assert xyz_card.attached_xyz == []
    gy_ids = {c.instance_id for c in engine.state.players["p1"].gy}
    assert {m1.instance_id, m2.instance_id, xyz_card.instance_id}.issubset(gy_ids)


def test_tokens_vanish_on_leave_field_and_counters():
    p1 = _sample_deck("TokenCounters", main_count=6, extra_count=1)
    engine = PlaytestEngine()
    engine.start_duel(p1, seed=3, opening_hand=5)

    tok = engine.spawn_token("p1", slot=1, name="Sheep Token", atk=0, def_=0)
    assert engine.state.players["p1"].mmz[1].instance_id == tok.instance_id
    assert tok.is_token is True

    # Tokens cannot be attached as Xyz materials
    mon = engine.state.players["p1"].hand[0]
    engine.move_card(mon.instance_id, "p1", Zone.MMZ, target_slot=0)
    with pytest.raises(ValueError, match="Tokens cannot be attached"):
        engine.attach_material(tok.instance_id, mon.instance_id)

    # Counters on monster
    assert engine.adjust_counters(mon.instance_id, "spell", 2) == 2
    assert engine.adjust_counters(mon.instance_id, "spell", -1) == 1
    assert engine.adjust_counters(mon.instance_id, "spell", -5) == 0
    assert "spell" not in mon.counters

    # Moving token off-field vanishes it cleanly without cluttering GY
    engine.move_card(tok.instance_id, "p1", Zone.GY)
    assert engine.state.players["p1"].mmz[1] is None
    assert engine.state.players["p1"].gy == []
    assert engine.find_card(tok.instance_id) is None

    # Direct remove_token
    tok2 = engine.spawn_token("p1", slot=2, name="Mecha Token", atk=500, def_=500)
    engine.remove_token(tok2.instance_id)
    assert engine.state.players["p1"].mmz[2] is None


# ---------------------------------------------------------------------------
# LP, Phase/Turn progression, Reset, Undo/Redo
# ---------------------------------------------------------------------------


def test_lp_phase_turn_progression_and_reset():
    p1 = _sample_deck("DuelFlow", main_count=8, extra_count=1)
    p2 = _sample_deck("Opponent", main_start=2000, main_count=8, extra_count=1)
    engine = PlaytestEngine()
    engine.start_duel(p1, p2, seed=21, starting_lp=8000, opening_hand=5)

    assert engine.adjust_lp("p1", -1500, "delta") == 6500
    assert engine.adjust_lp("p1", 0, "halve") == 3250
    assert engine.adjust_lp("p1", 3251, "set") == 3251
    assert engine.adjust_lp("p1", 0, "halve") == 1626  # round up on odd LP
    assert engine.adjust_lp("p1", -9999, "delta") == 0

    # Walk all 6 phases then roll into Turn 2 (P2)
    assert engine.state.turn == 1 and engine.state.active_player == "p1"
    for expected_phase in PHASE_ORDER[1:]:
        assert engine.next_phase() == expected_phase
    assert engine.next_phase() == Phase.DP
    assert engine.state.turn == 2 and engine.state.active_player == "p2"

    # Reset duel restores LP, turn, phase, and is undoable
    engine.reset_duel(reshuffle=True, seed=21)
    assert engine.state.turn == 1
    assert engine.state.players["p1"].lp == 8000
    assert engine.undo() is True
    assert engine.state.turn == 2
    assert engine.state.players["p1"].lp == 0


def test_full_undo_redo_roundtrip_across_complex_sequence():
    p1 = _sample_deck("UndoRedo", main_start=1000, main_count=10, extra_count=2)
    engine = PlaytestEngine(max_history=50)
    engine.start_duel(p1, seed=101, opening_hand=5)

    initial_hand_ids = [c.instance_id for c in engine.state.players["p1"].hand]
    xyz_id = engine.state.players["p1"].extra_deck[0].instance_id
    mat_id = initial_hand_ids[0]

    # Multi-step sequence: summon Xyz, attach material, spawn token, add counters,
    # vanish token, halve LP, advance phase, flip coin
    engine.move_card(xyz_id, "p1", Zone.EMZ, target_slot=0)
    engine.attach_material(mat_id, xyz_id)
    tok = engine.spawn_token("p1", slot=0, name="Token A", atk=1000, def_=1000)
    engine.adjust_counters(xyz_id, "generic", 3)
    engine.move_card(tok.instance_id, "p1", Zone.BANISHED)  # token vanishes
    engine.adjust_lp("p1", 0, "halve")
    engine.next_phase()
    coin_1 = engine.flip_coin()

    # Undo all 8 steps back to start
    steps = 0
    while engine.undo():
        steps += 1
    assert steps == 8
    assert engine.can_undo is False
    assert engine.can_redo is True
    assert engine.state.players["p1"].lp == 8000
    assert engine.state.emz == [None, None]
    assert [c.instance_id for c in engine.state.players["p1"].hand] == initial_hand_ids
    assert engine.state.last_coin is None

    # Redo all 8 steps and verify identical final state
    redone = 0
    while engine.redo():
        redone += 1
    assert redone == 8
    assert engine.can_redo is False
    assert engine.state.players["p1"].lp == 4000
    assert engine.state.emz[0].instance_id == xyz_id
    assert len(engine.state.emz[0].attached_xyz) == 1
    assert engine.state.emz[0].total_counters == 3
    assert engine.state.players["p1"].mmz[0] is None  # token vanished again
    assert engine.state.last_coin == coin_1

    # Undo coin flip and re-flip: RNG state restored so result is identical
    assert engine.undo() is True
    assert engine.flip_coin() == coin_1


# ---------------------------------------------------------------------------
# Pure-Python engine boundary, route registration, Quick Jump, Deck Builder launch
# ---------------------------------------------------------------------------


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_playtest_engine_has_zero_ui_or_ml_imports():
    engine_path = REPO_ROOT / "src" / "services" / "playtest_engine.py"
    tree = ast.parse(engine_path.read_text(encoding="utf-8"))
    forbidden = {"nicegui", "cv2", "torch", "ultralytics", "easyocr", "doctr", "scipy"}
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported.isdisjoint(forbidden)


def test_nav_palette_and_route_registration():
    assert ("Playtest Board", "/playtest") in NAV_ITEMS
    assert any(path == "/playtest" for _label, path, _desc in PALETTE_ROUTES)

    matches = filter_command_palette_routes("playtest")
    assert any(path == "/playtest" for _label, path, _desc in matches)

    main_src = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
    assert "@ui.page('/playtest')" in main_src
    assert "playtest_page(" in main_src


def test_deck_builder_playtest_launch_wiring_and_helpers():
    assert build_playtest_navigation_url(None) == "/playtest"
    assert build_playtest_navigation_url("Blue-Eyes", "main") == "/playtest?p1=Blue-Eyes&p1_group=main"
    assert build_playtest_navigation_url("My Deck", "meta") == "/playtest?p1=My+Deck&p1_group=meta"

    # Verify DeckBuilderPage.open_in_playtest navigates with active deck as P1
    dummy = object.__new__(DeckBuilderPage)
    dummy.state = {"current_deck_name": "Tenpai", "current_deck_group": "competitive"}
    with patch("src.ui.deck_builder.ui.navigate.to") as nav_mock:
        dummy.open_in_playtest()
        nav_mock.assert_called_once_with("/playtest?p1=Tenpai&p1_group=competitive")

    # Deck key helpers & initial deck resolution
    k = encode_deck_key("meta", "Tenpai.ydk")
    assert decode_deck_key(k) == ("meta", "Tenpai.ydk")
    available = [
        encode_deck_key("main", "Blue-Eyes.ydk"),
        encode_deck_key("meta", "Tenpai.ydk"),
    ]
    available_tuples = [(key, *decode_deck_key(key)) for key in available]
    assert _resolve_initial_deck_key(available_tuples, "Tenpai", "meta") == k
    assert _resolve_initial_deck_key(available_tuples, "Blue-Eyes", None) == available[0]

    # Shortcut JS includes strict input-focus guard
    assert "INPUT" in PLAYTEST_SHORTCUT_JS
    assert "TEXTAREA" in PLAYTEST_SHORTCUT_JS
    assert "SELECT" in PLAYTEST_SHORTCUT_JS
    assert "isContentEditable" in PLAYTEST_SHORTCUT_JS


# ---------------------------------------------------------------------------
# Round 1 review regression tests (R1-01, R1-02, R1-03)
# ---------------------------------------------------------------------------


def test_r1_01_cannot_attach_material_to_token_and_remove_token_preserves_overlays():
    p1 = _sample_deck("TokenSafety", main_start=1000, main_count=6, extra_count=0)
    engine = PlaytestEngine()
    engine.start_duel(p1, seed=12, opening_hand=5)

    tok = engine.spawn_token("p1", slot=0, name="Guard Token", atk=0, def_=0)
    real_card = engine.state.players["p1"].hand[0]

    with pytest.raises(ValueError, match="Cannot attach Xyz materials to a token"):
        engine.attach_material(real_card.instance_id, tok.instance_id)

    # Defensive check: even if a token had an overlay, remove_token detaches it to owner's GY
    moved_real, _ = engine._find_and_remove_card(real_card.instance_id)
    moved_real.zone = Zone.XYZ_MATERIAL
    tok.attached_xyz.append(moved_real)

    engine.remove_token(tok.instance_id)
    assert engine.state.players["p1"].mmz[0] is None
    assert any(c.instance_id == real_card.instance_id for c in engine.state.players["p1"].gy)
    assert engine.find_card(real_card.instance_id) is not None


def test_r1_02_face_down_and_hidden_cards_do_not_leak_card_name():
    p1 = _sample_deck("SecretCards", main_start=1000, main_count=6, extra_count=0)
    engine = PlaytestEngine()
    engine.start_duel(p1, seed=13, opening_hand=5, card_metadata=_sample_metadata())

    hand_card = engine.state.players["p1"].hand[0]
    secret_name = hand_card.name

    # Visible face-up card exposes its name
    assert card_tile_accessible_label(hand_card, hide_face=False) == secret_name

    # Hidden opponent hand card must not leak name
    hidden_label = card_tile_accessible_label(hand_card, hide_face=True)
    assert hidden_label == "Hidden card"
    assert secret_name not in hidden_label

    # Face-down card on field must not leak name
    engine.move_card(hand_card.instance_id, "p1", Zone.STZ, target_slot=0, face_down=True)
    fd_label = card_tile_accessible_label(hand_card, hide_face=False)
    assert fd_label == "Face-down card"
    assert secret_name not in fd_label


def test_r1_03_excavate_sequential_resolution_keeps_remaining_cards():
    p1 = _sample_deck("ExcavateSeq", main_start=1000, main_count=10, extra_count=0)
    page = PlaytestPage()
    page.engine.start_duel(p1, seed=14, opening_hand=5, reshuffle=False)
    page.duel_started = True
    page.refresh_all = lambda: None  # avoid NiceGUI client context

    page.excavate_top("p1", 3)
    assert len(page.excavated_cards) == 3
    c1, c2, c3 = page.excavated_cards

    # Move 1st excavated card to Hand -> 2nd and 3rd remain actionable
    assert page._safe_action(page.engine.move_card, c1.instance_id, "p1", Zone.HAND) is True
    assert [c.instance_id for c in page.excavated_cards] == [c2.instance_id, c3.instance_id]

    # Move 2nd excavated card to Deck Bottom -> only 3rd remains
    assert page._safe_action(
        page.engine.move_card, c2.instance_id, "p1", Zone.MAIN_DECK, deck_position="bottom"
    ) is True
    assert [c.instance_id for c in page.excavated_cards] == [c3.instance_id]

    # Move 3rd excavated card to GY -> excavated list clears cleanly
    assert page._safe_action(page.engine.move_card, c3.instance_id, "p1", Zone.GY) is True
    assert page.excavated_cards == []
    assert page.excavated_player is None

    # Shuffle and undo also clear excavated list
    page.excavate_top("p1", 2)
    assert len(page.excavated_cards) == 2
    assert page._safe_action(page.engine.shuffle_deck, "p1") is True
    assert page.excavated_cards == []

    page.excavate_top("p1", 2)
    assert len(page.excavated_cards) == 2
    assert page._do_undo() is True
    assert page.excavated_cards == []



# ---------------------------------------------------------------------------
# Visual YGOPro-Style Playtest Board Overhaul tests (Item #16 / #564)
# ---------------------------------------------------------------------------


def test_playtest_view_model_has_zero_ui_or_ml_imports():
    vm_path = REPO_ROOT / "src" / "services" / "playtest_view_model.py"
    tree = ast.parse(vm_path.read_text(encoding="utf-8"))
    forbidden = {"nicegui", "cv2", "torch", "ultralytics", "easyocr", "doctr", "scipy"}
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported.isdisjoint(forbidden)


def test_serialize_playtest_state_art_urls_frames_def_rotation_and_xyz(tmp_path):
    img_dir = tmp_path / "images"
    alt_dir = tmp_path / "img"
    img_dir.mkdir()
    alt_dir.mkdir()

    # Seed primary and fallback art files in temp dirs only
    (img_dir / "1000.jpg").write_bytes(b"jpg-primary")
    (alt_dir / "1000.jpg").write_bytes(b"jpg-fallback")
    (alt_dir / "1001.jpg").write_bytes(b"jpg-alt-only")

    assert resolve_card_image_urls(1000, 1000, str(img_dir), str(alt_dir)) == (
        "/images/1000.jpg",
        "/data/img/1000.jpg",
    )
    assert resolve_card_image_urls(1001, 1001, str(img_dir), str(alt_dir)) == (
        "/data/img/1001.jpg",
        None,
    )
    assert resolve_card_image_urls(9999, 9999, str(img_dir), str(alt_dir)) == (None, None)

    # Verify visual frame classification across all Yu-Gi-Oh! card types
    assert classify_visual_frame("monster", "Normal Monster", "normal") == "normal"
    assert classify_visual_frame("monster", "Effect Monster", "effect") == "effect"
    assert classify_visual_frame("monster", "Ritual Effect Monster", "ritual") == "ritual"
    assert classify_visual_frame("fusion", "Fusion Monster", "fusion") == "fusion"
    assert classify_visual_frame("synchro", "Synchro Monster", "synchro") == "synchro"
    assert classify_visual_frame("xyz", "XYZ Monster", "xyz") == "xyz"
    assert classify_visual_frame("link", "Link Monster", "link") == "link"
    assert classify_visual_frame("spell", "Spell Card", "spell") == "spell"
    assert classify_visual_frame("trap", "Trap Card", "trap") == "trap"
    assert classify_visual_frame("token", "Token", "token", is_token=True) == "token"

    p1 = _sample_deck("VisualDeck", main_start=1000, main_count=10, extra_count=2)
    meta = _sample_metadata()
    meta[1000]["desc"] = "Test monster effect text."
    meta[1000]["level"] = 4
    meta[1000]["attribute"] = "LIGHT"
    meta[1000]["race"] = "Dragon"

    engine = PlaytestEngine()
    engine.start_duel(p1, seed=42, opening_hand=5, reshuffle=False, card_metadata=meta)

    c0 = engine.state.players["p1"].hand[0]  # card_id 1000
    c1 = engine.state.players["p1"].hand[1]  # card_id 1001
    c2 = engine.state.players["p1"].hand[2]
    c3 = engine.state.players["p1"].hand[3]
    xyz = engine.state.players["p1"].extra_deck[0]  # card_id 1500

    # Place c0 in MMZ 0 in DEF (90° rotation flag = True), c1 to GY, c2 banished face-down, xyz in EMZ 0 with c3 attached
    engine.move_card(c0.instance_id, "p1", Zone.MMZ, target_slot=0, position=Position.DEF)
    engine.adjust_counters(c0.instance_id, "spell", 2)
    engine.move_card(c1.instance_id, "p1", Zone.GY)
    engine.move_card(c2.instance_id, "p1", Zone.BANISHED, face_down=True)
    engine.move_card(xyz.instance_id, "p1", Zone.EMZ, target_slot=0, position=Position.ATK)
    engine.attach_material(c3.instance_id, xyz.instance_id)

    payload = serialize_playtest_state(
        engine,
        card_lookup=meta,
        perspective="both",
        images_dir=str(img_dir),
        alt_img_dir=str(alt_dir),
    )

    mmz0 = payload["players"]["p1"]["mmz"][0]
    assert mmz0["img"] == "/images/1000.jpg"
    assert mmz0["fallback_img"] == "/data/img/1000.jpg"
    assert mmz0["is_def"] is True
    assert mmz0["frame"] == "effect"
    assert mmz0["total_counters"] == 2
    assert mmz0["desc"] == "Test monster effect text."
    assert mmz0["attribute"] == "LIGHT"

    emz0 = payload["emz"][0]
    assert emz0["frame"] == "xyz"
    assert emz0["is_def"] is False
    assert emz0["xyz_count"] == 1
    assert emz0["xyz_materials"][0]["id"] == c3.instance_id

    # GY top card exposes real art; face-down Banished top card stays masked on pile
    gy_top = payload["players"]["p1"]["gy_top"]
    assert gy_top is not None
    assert gy_top["img"] == "/data/img/1001.jpg"
    ban_top = payload["players"]["p1"]["banished_top"]
    assert ban_top is not None
    assert ban_top["face_down"] is True
    assert ban_top["frame"] == "back"
    assert ban_top["img"] is None


def test_serialize_playtest_state_strict_opponent_hidden_masking(tmp_path):
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    (img_dir / "1000.jpg").write_bytes(b"p1-img")
    (img_dir / "2000.jpg").write_bytes(b"p2-img")

    p1 = _sample_deck("Hero", main_start=1000, main_count=8, extra_count=2)
    p2 = _sample_deck("Rival", main_start=2000, main_count=8, extra_count=2)
    meta = _sample_metadata()
    meta[2000]["desc"] = "TOP SECRET OPPONENT EFFECT"
    meta[1000]["desc"] = "P1 OWN SECRET EFFECT"

    engine = PlaytestEngine()
    engine.start_duel(p1, p2, seed=7, opening_hand=5, reshuffle=False, card_metadata=meta)

    p1_set = engine.state.players["p1"].hand[0]  # 1000
    p2_set = engine.state.players["p2"].hand[0]  # 2000
    engine.move_card(p1_set.instance_id, "p1", Zone.STZ, target_slot=0, face_down=True)
    engine.move_card(p2_set.instance_id, "p2", Zone.STZ, target_slot=0, face_down=True)

    # P1 perspective: P2's hand, P2's face-down STZ, and P2's decks must NOT leak anything
    state_p1 = serialize_playtest_state(
        engine, card_lookup=meta, perspective="p1", images_dir=str(img_dir), alt_img_dir=str(tmp_path)
    )
    assert state_p1["bottom_player"] == "p1"
    assert state_p1["top_player"] == "p2"

    p2_stz0 = state_p1["players"]["p2"]["stz"][0]
    assert p2_stz0["name"] == "Face-down card"
    assert p2_stz0["card_id"] == 0
    assert p2_stz0["img"] is None
    assert p2_stz0["desc"] == ""
    assert p2_stz0["frame"] == "back"
    assert p2_stz0["peek"] is None
    assert "2000" not in str(p2_stz0)
    assert "TOP SECRET" not in str(p2_stz0)

    for h_card in state_p1["players"]["p2"]["hand"]:
        assert h_card["name"] == "Hidden card"
        assert h_card["card_id"] == 0
        assert h_card["img"] is None
        assert h_card["peek"] is None

    for d_card in state_p1["players"]["p2"]["piles"]["MAIN_DECK"]:
        assert d_card["card_id"] == 0
        assert d_card["peek"] is None

    # P1's OWN face-down card keeps masked tile label/frame but includes peek for P1's zoom inspector
    p1_stz0 = state_p1["players"]["p1"]["stz"][0]
    assert p1_stz0["name"] == "Face-down card"
    assert p1_stz0["frame"] == "back"
    assert p1_stz0["peek"] is not None
    assert p1_stz0["peek"]["name"] == "Main Monster 1000"
    assert p1_stz0["peek"]["img"] == "/images/1000.jpg"
    assert p1_stz0["peek"]["desc"] == "P1 OWN SECRET EFFECT"

    # P2 perspective flips board and masks P1's hidden cards instead
    state_p2 = serialize_playtest_state(
        engine, card_lookup=meta, perspective="p2", images_dir=str(img_dir), alt_img_dir=str(tmp_path)
    )
    assert state_p2["bottom_player"] == "p2"
    assert state_p2["top_player"] == "p1"
    assert state_p2["players"]["p1"]["stz"][0]["peek"] is None
    assert state_p2["players"]["p1"]["stz"][0]["img"] is None
    assert state_p2["players"]["p2"]["stz"][0]["peek"]["name"] == "P2 Spell 2000"


def test_visual_board_action_dispatcher_drag_drop_and_all_actions():
    p1 = _sample_deck("ActionHero", main_start=1000, main_count=12, extra_count=2)
    p2 = _sample_deck("ActionRival", main_start=2000, main_count=12, extra_count=2)
    page = PlaytestPage()
    page.api_card_map = _sample_metadata()
    page.engine.start_duel(p1, p2, seed=22, opening_hand=5, reshuffle=False, card_metadata=page.api_card_map)
    page.duel_started = True
    page.refresh_all = lambda: setattr(page, "last_serialized_state", page.build_view_payload())

    c0 = page.engine.state.players["p1"].hand[0]
    c1 = page.engine.state.players["p1"].hand[1]
    ex0 = page.engine.state.players["p1"].extra_deck[0]

    # Drag-drop move to MMZ slot 2 in DEF
    assert page.handle_board_action({
        "action": "move",
        "instance_id": c0.instance_id,
        "target_player": "p1",
        "target_zone": "MMZ",
        "target_slot": 2,
        "position": "DEF",
    }) is True
    assert page.engine.state.players["p1"].mmz[2].instance_id == c0.instance_id
    assert page.engine.state.players["p1"].mmz[2].position == Position.DEF

    # Extra Deck -> EMZ 0
    assert page.handle_board_action({
        "action": "move",
        "instance_id": ex0.instance_id,
        "target_player": "p1",
        "target_zone": "EMZ",
        "target_slot": 0,
    }) is True
    assert page.engine.state.emz[0].instance_id == ex0.instance_id

    # Attach Xyz material & detach
    assert page.handle_board_action({
        "action": "attach_material",
        "source_id": c1.instance_id,
        "target_xyz_id": ex0.instance_id,
    }) is True
    assert len(ex0.attached_xyz) == 1
    assert page.handle_board_action({
        "action": "detach_material",
        "material_id": c1.instance_id,
        "target_zone": "GY",
    }) is True
    assert len(ex0.attached_xyz) == 0
    assert page.engine.state.players["p1"].gy[0].instance_id == c1.instance_id

    # Flip, position, counters, token spawn & remove
    assert page.handle_board_action({"action": "toggle_face_down", "instance_id": c0.instance_id}) is True
    assert c0.face_down is True
    assert page.handle_board_action({"action": "set_position", "instance_id": c0.instance_id, "position": "ATK"}) is True
    assert c0.position == Position.ATK and c0.face_down is False
    assert page.handle_board_action({"action": "adjust_counters", "instance_id": c0.instance_id, "delta": 2}) is True
    assert c0.total_counters == 2

    assert page.handle_board_action({"action": "spawn_token", "player": "p1", "name": "VisToken", "atk": 500, "def_": 500}) is True
    tok = next(c for c in page.engine.state.players["p1"].mmz if c and c.is_token)
    assert page.handle_board_action({"action": "remove_token", "instance_id": tok.instance_id}) is True
    assert page.engine.find_card(tok.instance_id) is None

    # LP delta & halve, phases & turns, draw/mill/excavate/shuffle, coin/die, undo/redo
    assert page.handle_board_action({"action": "adjust_lp", "player": "p1", "delta": -1000, "mode": "delta"}) is True
    assert page.engine.state.players["p1"].lp == 7000
    assert page.handle_board_action({"action": "adjust_lp", "player": "p1", "delta": 0, "mode": "halve"}) is True
    assert page.engine.state.players["p1"].lp == 3500
    assert page.handle_board_action({"action": "set_phase", "phase": "MP1"}) is True
    assert page.engine.state.phase == Phase.MP1
    assert page.handle_board_action({"action": "next_turn"}) is True
    assert page.engine.state.turn == 2 and page.engine.state.active_player == "p2"
    assert page.handle_board_action({"action": "draw", "player": "p1", "count": 1}) is True
    assert page.handle_board_action({"action": "mill", "player": "p1", "count": 1}) is True
    assert page.handle_board_action({"action": "excavate", "player": "p1", "count": 3}) is True
    assert len(page.excavated_cards) == 3
    assert page.handle_board_action({"action": "shuffle", "player": "p1"}) is True
    assert page.excavated_cards == []
    assert page.handle_board_action({"action": "flip_coin"}) is True
    assert page.engine.state.last_coin in ("HEADS", "TAILS")
    assert page.handle_board_action({"action": "roll_die"}) is True
    assert 1 <= page.engine.state.last_die <= 6
    assert page.handle_board_action({"action": "undo"}) is True
    assert page.handle_board_action({"action": "redo"}) is True
    assert page.handle_board_action({"action": "clear_log"}) is True
    assert page.engine.state.log == []


def test_visual_board_assets_xss_svg_and_controls():
    assert "function escapeHtml(" in PLAYTEST_BOARD_JS
    assert "<svg viewBox=" in PLAYTEST_BOARD_JS
    assert "dragstart" in PLAYTEST_BOARD_JS
    assert "dragover" in PLAYTEST_BOARD_JS
    assert "drop" in PLAYTEST_BOARD_JS
    assert "oy-vp-modal-search-input" in PLAYTEST_BOARD_JS
    assert "rotate(-90deg)" in PLAYTEST_BOARD_CSS
    assert "--fan-rot" in PLAYTEST_BOARD_CSS
