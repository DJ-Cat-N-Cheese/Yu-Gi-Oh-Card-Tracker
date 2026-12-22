"""Engine tests for the dueling-simulator style card actions on the playtest board.

Covers PlaytestEngine.play() verbs, attack declarations, New hand, zone labels,
M1/M2 phase labels and privacy-aware action log lines. Pure Python: no NiceGUI,
no real ``data/`` access.
"""

from __future__ import annotations

import pytest

from src.core.models import Deck
from src.services.playtest_engine import (
    PLAY_VERBS,
    Phase,
    PlaytestEngine,
    Position,
    Zone,
    normalize_phase,
    zone_label,
)


def _meta() -> dict:
    meta = {}
    for cid in range(100, 110):
        meta[cid] = {"name": f"Monster {cid}", "type": "Effect Monster", "race": "Warrior", "atk": 1800, "def": 1000}
    meta[110] = {"name": "Field Spell", "type": "Spell Card", "race": "Field"}
    meta[111] = {"name": "Quick Spell", "type": "Spell Card", "race": "Quick-Play"}
    meta[112] = {"name": "Normal Trap", "type": "Trap Card", "race": "Normal"}
    meta[113] = {"name": "Pendulum Guy", "type": "Pendulum Effect Monster", "race": "Spellcaster", "atk": 1500, "def": 800}
    for cid in range(500, 503):
        meta[cid] = {"name": f"Link Boss {cid}", "type": "Link Monster", "race": "Cyberse", "atk": 2300, "def": None}
    return meta


def _deck(main, extra=(500, 501, 502), name="Test Deck") -> Deck:
    return Deck(name=name, main=list(main), extra=list(extra), side=[])


def _engine(main=None, p2_main=None, hand=5) -> PlaytestEngine:
    main = main or [100, 101, 102, 110, 111, 112, 113, 103, 104, 105]
    engine = PlaytestEngine()
    p2 = _deck(p2_main, name="Rival") if p2_main else None
    engine.start_duel(_deck(main), p2, seed=3, opening_hand=hand, reshuffle=False, card_metadata=_meta())
    return engine


def _hand(engine, card_id, player="p1"):
    return next(c for c in engine.state.players[player].hand if c.card_id == card_id)


def test_zone_labels_and_phase_aliases():
    assert zone_label(Zone.MMZ, 1) == "M2"
    assert zone_label(Zone.STZ, 4) == "S5"
    assert zone_label(Zone.EMZ, 0) == "EMZ 1"
    assert zone_label(Zone.FIELD_ZONE) == "Field Zone"
    assert normalize_phase("M1") == Phase.MP1
    assert normalize_phase("m2") == Phase.MP2


def test_normal_summon_to_chosen_zone_logs_simulator_style():
    engine = _engine()
    c = _hand(engine, 100)
    engine.play(c.instance_id, "normal_summon", target_slot=1)
    assert engine.state.players["p1"].mmz[1] is c
    assert c.position == Position.ATK and not c.face_down
    assert engine.state.log[0].message == "Normal Summoned Monster 100 to M2."
    assert engine.state.log[0].actor == "p1"


def test_normal_summon_without_slot_uses_first_free_zone():
    engine = _engine()
    a, b = _hand(engine, 100), _hand(engine, 101)
    engine.play(a.instance_id, "normal_summon", target_slot=0)
    engine.play(b.instance_id, "normal_summon")
    assert engine.state.players["p1"].mmz[1] is b


def test_set_monster_is_face_down_defense_and_redacted_for_opponent():
    engine = _engine()
    c = _hand(engine, 100)
    engine.play(c.instance_id, "set_monster", target_slot=2)
    assert c.position == Position.FACE_DOWN_DEF and c.face_down
    entry = engine.state.log[0]
    assert entry.message == "Set Monster 100 to M3."
    assert entry.message_for("p1") == "Set Monster 100 to M3."
    assert entry.message_for(None) == "Set Monster 100 to M3."
    assert entry.message_for("p2") == "Set a monster to M3."
    assert "Monster 100" not in entry.message_for("p2")


def test_special_summon_def_from_extra_deck_to_emz():
    engine = _engine()
    link = engine.state.players["p1"].extra_deck[0]
    engine.play(link.instance_id, "special_summon_def", target_zone="EMZ", target_slot=1)
    assert engine.state.emz[1] is link
    assert link.position == Position.DEF
    assert engine.state.log[0].message == "Special Summoned Link Boss 500 from Extra Deck to EMZ 2 in DEF."


def test_special_summon_rejects_spell_trap_zone():
    engine = _engine()
    c = _hand(engine, 100)
    with pytest.raises(ValueError):
        engine.play(c.instance_id, "special_summon_atk", target_zone="STZ")
    assert c.zone == Zone.HAND


def test_activate_spell_and_field_spell_and_set_trap():
    engine = _engine()
    quick, field, trap = _hand(engine, 111), _hand(engine, 110), engine.state.players["p1"].main_deck[0]
    engine.play(quick.instance_id, "activate", target_slot=3)
    assert engine.state.players["p1"].stz[3] is quick and not quick.face_down
    assert engine.state.log[0].message == "Activated Quick Spell in S4."

    engine.play(field.instance_id, "activate")
    assert engine.state.players["p1"].field_zone is field
    assert engine.state.log[0].message == "Activated Field Spell in Field Zone."

    # Trap from Deck (e.g. a "Set 1 Trap from your Deck" effect)
    assert trap.card_id == 112
    engine.play(trap.instance_id, "set_st", target_slot=0)
    assert trap.position == Position.FACE_DOWN_ST and trap.face_down
    assert engine.state.log[0].message_for("p2") == "Set a card to S1."

    # Activating the Set card flips it face-up in place
    engine.play(trap.instance_id, "activate")
    assert engine.state.players["p1"].stz[0] is trap and not trap.face_down
    assert engine.state.log[0].message == "Activated Normal Trap in S1."


def test_field_actions_change_position_flip_and_move_zone():
    engine = _engine()
    c = _hand(engine, 100)
    engine.play(c.instance_id, "set_monster", target_slot=0)
    engine.play(c.instance_id, "flip_summon")
    assert c.position == Position.ATK and not c.face_down
    assert engine.state.log[0].message == "Flip Summoned Monster 100 in M1."

    engine.play(c.instance_id, "change_position")
    assert c.position == Position.DEF
    assert engine.state.log[0].message == "Changed Monster 100 in M1 to DEF Position."

    engine.play(c.instance_id, "flip_face_down")
    assert c.face_down and c.position == Position.FACE_DOWN_DEF
    assert engine.state.log[0].message_for("p2") == "Set a card face-down in M1."

    engine.play(c.instance_id, "move_zone", target_slot=4)
    assert engine.state.players["p1"].mmz[4] is c and engine.state.players["p1"].mmz[0] is None
    assert c.position == Position.FACE_DOWN_DEF
    assert engine.state.log[0].message == "Moved a face-down card from M1 to M5."

    with pytest.raises(ValueError):
        engine.play(c.instance_id, "move_zone", target_zone="STZ")
    with pytest.raises(ValueError):
        engine.play(_hand(engine, 101).instance_id, "flip_summon")


def test_off_field_verbs_send_to_gy_banish_hand_deck_extra():
    engine = _engine()
    p1 = engine.state.players["p1"]
    a, b, c = _hand(engine, 100), _hand(engine, 101), _hand(engine, 102)
    engine.play(a.instance_id, "normal_summon")
    engine.play(a.instance_id, "to_gy")
    assert p1.gy[0] is a and engine.state.log[0].message == "Sent Monster 100 from M1 to the GY."

    engine.play(a.instance_id, "banish")
    assert p1.banished[0] is a and engine.state.log[0].message == "Banished Monster 100 from GY."

    engine.play(b.instance_id, "banish_fd")
    assert p1.banished[0] is b and b.face_down
    assert engine.state.log[0].message_for("p2") == "Banished a card from hand face-down."

    engine.play(a.instance_id, "to_hand")
    assert a in p1.hand and engine.state.log[0].message == "Added Monster 100 from banishment to hand."

    engine.play(c.instance_id, "deck_bottom")
    assert p1.main_deck[-1] is c
    assert engine.state.log[0].message_for("p2") == "Placed a card from hand on the bottom of the Deck."
    engine.play(a.instance_id, "deck_top")
    assert p1.main_deck[0] is a

    link = p1.extra_deck[0]
    engine.play(link.instance_id, "special_summon_atk", target_slot=0)
    engine.play(link.instance_id, "to_extra")
    assert p1.extra_deck[0] is link and link.zone == Zone.EXTRA_DECK
    assert engine.state.log[0].message == "Returned Link Boss 500 from M1 to the Extra Deck."


def test_play_is_undoable_and_rejects_unknown_verbs():
    engine = _engine()
    c = _hand(engine, 100)
    engine.play(c.instance_id, "normal_summon", target_slot=2)
    assert engine.undo() is True
    assert engine.find_card(c.instance_id).zone == Zone.HAND
    with pytest.raises(ValueError):
        engine.play(c.instance_id, "explode")
    with pytest.raises(KeyError):
        engine.play("nope", "to_gy")
    assert set(PLAY_VERBS) >= {"normal_summon", "set_monster", "special_summon_atk", "activate", "to_gy", "banish"}


def test_occupied_zone_is_rejected_without_state_change():
    engine = _engine()
    a, b = _hand(engine, 100), _hand(engine, 101)
    engine.play(a.instance_id, "normal_summon", target_slot=0)
    undo_depth = len(engine._undo_stack)
    with pytest.raises(ValueError):
        engine.play(b.instance_id, "normal_summon", target_slot=0)
    assert b.zone == Zone.HAND
    assert len(engine._undo_stack) == undo_depth


def test_declare_attack_direct_and_on_monster():
    engine = _engine(p2_main=[100, 101, 102, 103, 104, 105])
    a = _hand(engine, 100)
    t = engine.state.players["p2"].hand[0]
    engine.play(a.instance_id, "normal_summon", target_slot=0)
    engine.play(t.instance_id, "set_monster", target_slot=2)
    engine.declare_attack(a.instance_id)
    assert engine.state.log[0].message == "Monster 100 attacks directly."
    engine.declare_attack(a.instance_id, t.instance_id)
    assert engine.state.log[0].message == "Monster 100 attacks a face-down monster in M3."
    with pytest.raises(ValueError):
        engine.declare_attack(_hand(engine, 101).instance_id)


def test_new_hand_shuffles_hand_back_and_draws_five():
    engine = _engine(main=list(range(100, 110)) + [110, 111])
    p1 = engine.state.players["p1"]
    total = len(p1.hand) + len(p1.main_deck)
    drawn = engine.new_hand("p1")
    assert len(drawn) == 5 and len(p1.hand) == 5
    assert len(p1.hand) + len(p1.main_deck) == total
    assert all(c.zone == Zone.HAND for c in p1.hand)
    assert all(c.zone == Zone.MAIN_DECK for c in p1.main_deck)
    assert "new hand of 5" in engine.state.log[0].message
    assert engine.undo() is True
    assert len(p1.hand) == 5 and len(p1.hand) + len(p1.main_deck) == total


def test_draw_log_is_redacted_for_opponent_view():
    engine = _engine()
    top = engine.state.players["p1"].main_deck[0]
    engine.draw("p1")
    entry = engine.state.log[0]
    assert entry.message == f"Drew {top.name}."
    assert entry.message_for("p2") == "Drew a card."
    assert entry.turn_label == "T1 DP"
    engine.set_phase("MP1")
    assert engine.state.log[0].turn_label == "T1 M1"
    assert engine.state.log[0].message == "Entered the Main Phase 1."


def test_card_metadata_subtype_and_pendulum_flags():
    engine = _engine()
    assert _hand(engine, 110).is_field_spell is True
    assert _hand(engine, 111).is_field_spell is False
    link = engine.state.players["p1"].extra_deck[0]
    assert link.is_extra_deck_monster is True
    pend = next(c for c in engine.state.players["p1"].main_deck if c.card_id == 113)
    assert pend.is_pendulum is True


# ---------------------------------------------------------------------------
# View-model: action kinds, type line, phase labels, per-perspective log
# ---------------------------------------------------------------------------

from src.services.playtest_view_model import card_action_kind, serialize_playtest_state  # noqa: E402


def test_card_action_kind_classification():
    engine = _engine()
    assert card_action_kind(_hand(engine, 100)) == "monster"
    assert card_action_kind(_hand(engine, 110)) == "field_spell"
    assert card_action_kind(_hand(engine, 111)) == "spell"
    assert card_action_kind(engine.state.players["p1"].extra_deck[0]) == "extra_monster"
    trap = next(c for c in engine.state.players["p1"].main_deck if c.card_id == 112)
    assert card_action_kind(trap) == "trap"
    tok = engine.spawn_token("p1")
    assert card_action_kind(tok) == "token"


def test_serializer_exposes_kind_typeline_and_phase_labels(tmp_path):
    meta = _meta()
    meta[100]["typeline"] = ["Warrior", "Effect"]
    engine = PlaytestEngine()
    engine.start_duel(_deck([100, 101, 102, 103, 104, 105]), seed=1, reshuffle=False, card_metadata=meta)
    st = serialize_playtest_state(engine, card_lookup=meta, images_dir=str(tmp_path), alt_img_dir=str(tmp_path))
    first = st["players"]["p1"]["hand"][0]
    assert first["kind"] == "monster"
    assert first["typeline"] == ["Warrior", "Effect"]
    assert st["phase_labels"]["MP1"] == "M1" and st["phase_labels"]["MP2"] == "M2"
    assert st["phase_names"]["BP"] == "Battle Phase"


def test_serializer_log_is_redacted_per_perspective(tmp_path):
    meta = _meta()
    engine = PlaytestEngine()
    engine.start_duel(
        _deck([100, 101, 102, 103, 104, 105]),
        _deck([106, 107, 108, 109, 100, 101], name="Rival"),
        seed=1,
        reshuffle=False,
        card_metadata=meta,
    )
    secret = engine.state.players["p2"].hand[0]
    engine.play(secret.instance_id, "set_monster", target_slot=0)
    kw = dict(card_lookup=meta, images_dir=str(tmp_path), alt_img_dir=str(tmp_path))
    as_p1 = serialize_playtest_state(engine, perspective="p1", **kw)
    as_p2 = serialize_playtest_state(engine, perspective="p2", **kw)
    both = serialize_playtest_state(engine, perspective="both", **kw)
    assert as_p1["log"][0]["message"] == "Set a monster to M1."
    assert secret.name not in str(as_p1["log"])
    assert as_p2["log"][0]["message"] == f"Set {secret.name} to M1."
    assert both["log"][0]["message"] == f"Set {secret.name} to M1."
    assert as_p1["log"][0]["actor"] == "p2"
    # Masked opponent card exposes no action kind either
    assert as_p1["players"]["p2"]["mmz"][0]["kind"] == "hidden"


def test_detach_material_logs_host_and_destination():
    engine = _engine()
    link = engine.state.players["p1"].extra_deck[0]
    mat = _hand(engine, 100)
    engine.play(link.instance_id, "special_summon_atk", target_zone="EMZ", target_slot=0)
    engine.attach_material(mat.instance_id, link.instance_id)
    engine.detach_material(mat.instance_id, "GY")
    assert engine.state.players["p1"].gy[0] is mat
    assert engine.state.log[0].message == "Detached Monster 100 from Link Boss 500 to GY."


def test_alternate_art_passcode_keeps_metadata_and_its_own_artwork():
    from src.core.models import ApiCard, ApiCardImage

    base = ApiCard(
        id=14558127, name="Ash Blossom & Joyous Spring", type="Effect Monster", frameType="effect",
        desc="Hand trap.", race="Zombie", atk=0, def_=1800, level=3, attribute="FIRE",
        card_images=[
            ApiCardImage(id=14558127, image_url="https://img.example/a.jpg", image_url_small="https://img.example/a_s.jpg"),
            ApiCardImage(id=14558128, image_url="https://img.example/b.jpg", image_url_small="https://img.example/b_s.jpg"),
        ],
    )
    lookup = {14558127: base, 14558128: base}  # what ygo_service.get_card_index() provides
    engine = PlaytestEngine()
    engine.start_duel(_deck([14558128] * 3, extra=()), seed=1, opening_hand=1, card_metadata=lookup)
    card = engine.state.players["p1"].hand[0]
    assert card.name == "Ash Blossom & Joyous Spring"
    assert card.image_id == 14558128


# ---------------------------------------------------------------------------
# Review round 1 regression tests
# ---------------------------------------------------------------------------


def test_r1_01_counter_on_face_down_card_is_redacted_for_opponent(tmp_path):
    meta = _meta()
    engine = PlaytestEngine()
    engine.start_duel(
        _deck([100, 101, 102, 103, 104, 105]),
        _deck([112, 111, 106, 107, 108, 109], name="Rival"),
        seed=1, reshuffle=False, card_metadata=meta,
    )
    secret = engine.state.players["p2"].hand[0]  # Normal Trap
    engine.play(secret.instance_id, "set_st", target_slot=0)
    engine.adjust_counters(secret.instance_id, "generic", 1)
    kw = dict(card_lookup=meta, images_dir=str(tmp_path), alt_img_dir=str(tmp_path))
    as_p1 = serialize_playtest_state(engine, perspective="p1", **kw)
    assert as_p1["log"][0]["message"] == "Counters (generic) on a face-down card in S1: +1 → 1."
    assert "Normal Trap" not in str(as_p1["log"])
    as_p2 = serialize_playtest_state(engine, perspective="p2", **kw)
    assert as_p2["log"][0]["message"] == "Counters (generic) on Normal Trap: +1 → 1."
    both = serialize_playtest_state(engine, perspective="both", **kw)
    assert "Normal Trap" in both["log"][0]["message"]
    # Face-up card: no redaction needed
    engine.play(secret.instance_id, "flip_face_up")
    engine.adjust_counters(secret.instance_id, "generic", 1)
    assert engine.state.log[0].public_message is None


def test_r1_03_face_down_monster_cannot_change_position():
    engine = _engine()
    c = _hand(engine, 100)
    engine.play(c.instance_id, "set_monster", target_slot=0)
    depth = len(engine._undo_stack)
    with pytest.raises(ValueError):
        engine.play(c.instance_id, "change_position")
    assert c.position == Position.FACE_DOWN_DEF and len(engine._undo_stack) == depth
    engine.play(c.instance_id, "flip_summon")
    engine.play(c.instance_id, "change_position")
    assert c.position == Position.DEF and not c.face_down


def test_r1_04_activate_hand_monster_logs_and_stays_in_hand():
    engine = _engine()
    c = _hand(engine, 100)
    engine.play(c.instance_id, "activate")
    assert c.zone == Zone.HAND and c in engine.state.players["p1"].hand
    entry = engine.state.log[0]
    assert entry.message == "Activated Monster 100 from hand."
    assert entry.public_message is None  # an activation reveals the card
    assert engine.undo() is True


def test_r1_05_engine_validates_destinations_like_the_menus():
    engine = _engine()
    quick, field, mon = _hand(engine, 111), _hand(engine, 110), _hand(engine, 100)
    with pytest.raises(ValueError):
        engine.play(quick.instance_id, "activate", target_zone="FIELD_ZONE")
    with pytest.raises(ValueError):
        engine.play(field.instance_id, "set_st", target_zone="STZ")
    with pytest.raises(ValueError):
        engine.play(mon.instance_id, "set_st", target_zone="FIELD_ZONE")
    with pytest.raises(ValueError):
        engine.play(mon.instance_id, "set_st")
    with pytest.raises(ValueError):
        engine.play(quick.instance_id, "normal_summon")
    assert all(c.zone == Zone.HAND for c in (quick, field, mon))
    # Pendulum monsters may still go to the Spell & Trap Zone as a Scale
    pend = next(c for c in engine.state.players["p1"].main_deck if c.card_id == 113)
    engine.play(pend.instance_id, "activate", target_zone="STZ", target_slot=0)
    assert engine.state.players["p1"].stz[0] is pend
    # Face-down monsters cannot attack
    engine.play(mon.instance_id, "set_monster", target_slot=0)
    with pytest.raises(ValueError):
        engine.declare_attack(mon.instance_id)


# ---------------------------------------------------------------------------
# Review round 2 regression tests
# ---------------------------------------------------------------------------


def _two_players():
    engine = PlaytestEngine()
    engine.start_duel(_deck([100, 101, 102, 110, 111, 112, 113, 103, 104, 105]),
                      _deck([100, 101, 102, 103, 104, 105], name="Rival"), seed=5, reshuffle=False, card_metadata=_meta())
    return engine


def test_r2_01_field_to_field_drag_keeps_face_down_state_and_redacts_log(tmp_path):
    eng = _two_players()
    st_card = next(c for c in eng.state.players["p2"].hand)
    mon = eng.state.players["p2"].hand[1]
    eng.play(st_card.instance_id, "set_monster", target_slot=0)  # face-down DEF monster
    eng.move_card(mon.instance_id, "p2", "STZ", target_slot=0, face_down=True)  # Set S/T
    # What a drop sends: no position / face_down
    eng.move_card(st_card.instance_id, "p2", "MMZ", target_slot=3)
    eng.move_card(mon.instance_id, "p2", "STZ", target_slot=2)
    assert eng.state.players["p2"].mmz[3] is st_card
    assert st_card.face_down and st_card.position == Position.FACE_DOWN_DEF
    assert eng.state.players["p2"].stz[2] is mon
    assert mon.face_down and mon.position == Position.FACE_DOWN_ST
    kw = dict(card_lookup=_meta(), images_dir=str(tmp_path), alt_img_dir=str(tmp_path))
    as_p1 = serialize_playtest_state(eng, perspective="p1", **kw)
    assert as_p1["log"][0]["message"] == "Moved a card from S1 to S3."
    assert as_p1["log"][1]["message"] == "Moved a card from M1 to M4."
    for name in (st_card.name, mon.name):
        assert name not in str(as_p1["log"]) and name not in str(as_p1["players"]["p2"])
    as_p2 = serialize_playtest_state(eng, perspective="p2", **kw)
    assert as_p2["log"][0]["message"] == f"Moved {mon.name} from S1 to S3."


def test_r2_01_field_drag_keeps_face_up_position_and_explicit_position_still_wins():
    eng = _engine()
    c = _hand(eng, 100)
    eng.play(c.instance_id, "special_summon_def", target_slot=0)
    eng.move_card(c.instance_id, "p1", "MMZ", target_slot=2)
    assert c.position == Position.DEF and not c.face_down
    eng.move_card(c.instance_id, "p1", "EMZ", target_slot=0, position="ATK")
    assert c.position == Position.ATK
    # Face-down Set monster dragged into the Spell & Trap Zone stays face-down (as a Set card)
    eng.play(c.instance_id, "flip_face_down")
    eng.move_card(c.instance_id, "p1", "STZ", target_slot=1)
    assert c.face_down and c.position == Position.FACE_DOWN_ST


def test_r2_01_other_drag_paths_never_name_hidden_cards_for_the_opponent(tmp_path):
    eng = _two_players()
    p2 = eng.state.players["p2"]
    a, b, c = p2.hand[0], p2.hand[1], p2.hand[2]
    deck_top = p2.main_deck[0]
    eng.move_card(a.instance_id, "p2", "STZ", target_slot=0, face_down=True)  # Set
    eng.move_card(a.instance_id, "p2", "HAND")  # face-down field -> hand
    eng.move_card(deck_top.instance_id, "p2", "HAND")  # Deck -> hand
    eng.move_card(b.instance_id, "p2", "MAIN_DECK")  # hand -> Deck
    eng.move_card(c.instance_id, "p2", "BANISHED", face_down=True)  # hand -> banished face-down
    eng.move_card(c.instance_id, "p2", "HAND")  # face-down banished -> hand
    kw = dict(card_lookup=_meta(), images_dir=str(tmp_path), alt_img_dir=str(tmp_path))
    log = serialize_playtest_state(eng, perspective="p1", **kw)["log"]
    text = " ".join(e["message"] for e in log[:6])
    for card in (a, b, c, deck_top):
        assert card.name not in text, card.name
    # Playing a card face-up from hand legitimately reveals it
    eng.move_card(b.instance_id, "p2", "MMZ", target_slot=4)
    assert b.name in serialize_playtest_state(eng, perspective="p1", **kw)["log"][0]["message"]


def test_r2_02_counter_type_is_plain_text_and_invalid_types_are_rejected():
    eng = _engine()
    c = _hand(eng, 100)
    eng.play(c.instance_id, "normal_summon", target_slot=0)
    depth = len(eng._undo_stack)
    for bad in ("x{", "{0}", "{}", "a" * 25, "<b>", "-lead", "x\ny"):
        with pytest.raises(ValueError):
            eng.adjust_counters(c.instance_id, bad, 1)
    assert c.counters == {} and len(eng._undo_stack) == depth
    assert eng.adjust_counters(c.instance_id, "Spell Counter", 2) == 2
    assert eng.state.log[0].message == "Counters (Spell Counter) on Monster 100: +2 → 2."
