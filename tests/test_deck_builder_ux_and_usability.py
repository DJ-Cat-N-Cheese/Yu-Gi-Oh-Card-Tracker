"""Unit tests for Item #10 (#547): Deck Builder UX overhaul & WCAG 2.2 AA usability polish."""

from __future__ import annotations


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
    mulligan_test_hand,
    opening_hand_probability,
    resolve_target_zone,
)
from src.services.hand_traps import is_hand_trap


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
        desc="Negate the effects of 1 monster your opponent controls. If you control no cards, you can activate this card from your hand.",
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
    assert is_hand_trap(cards[14558127]) is True
    assert is_hand_trap(cards[10045474]) is True
    assert is_hand_trap(cards[89631139]) is False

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
# 5. WCAG 2.2 AA Theme Tokens, Focus/Reduced-Motion, and Cmd+K Palette


# ---------------------------------------------------------------------------
# 6. Round 2 Regression Tests (R1-01 through R1-04)
# ---------------------------------------------------------------------------
