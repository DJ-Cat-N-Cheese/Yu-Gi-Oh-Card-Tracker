"""Hand traps are recognised by the text of the card. The texts are invented, in the wording of the real ones."""

import pytest

from src.core.models import ApiCard
from src.services import hand_traps
from src.services.hand_traps import is_hand_trap

MONSTER = "Effect Monster"
TRAP = "Trap Card"


def card(desc, type=MONSTER, card_id=1):
    return ApiCard(id=card_id, name="Invented", type=type, frameType="effect", desc=desc)


HAND_TRAPS = {
    "answers an activation": "When your opponent activates a card or effect (Quick Effect): You can discard this card; negate that effect.",
    "at any time": "(Quick Effect): You can send this card from your hand to the GY, then target 1 face-up monster your opponent controls; "
                   "negate its effects until the end of this turn.",
    "draws for each summon": "During either player's turn: You can discard this card; this turn, each time your opponent Special Summons a monster(s), draw 1 card.",
    "comes out of either graveyard": "You can target 1 LIGHT monster in either GY; banish it, and if you do, Special Summon this card from your hand. "
                                     "This is a Quick Effect if your opponent controls a monster.",
    "stops an attack": "When an opponent's monster declares a direct attack: You can Special Summon this card from your hand, then end the Battle Phase.",
    "any attack": "When a monster declares an attack: You can Special Summon this card from your hand, and if you do, negate that attack.",
    "takes the attack": "When an opponent's monster declares an attack: You can Special Summon this card from your hand, and if you do, change the attack target to this card.",
    "no damage, old wording": "During damage calculation: You can discard this card; you take no battle damage from that battle.",
    "old wording without a colon": "During damage calculation, you can send this card from your hand to the Graveyard to prevent a \"Bird\" monster you control "
                                   "from being destroyed by this battle.",
    "stronger in battle": "During the Damage Step, when your \"Bird\" monster battles (Quick Effect): You can discard this card; that monster gains 1000 ATK.",
    "only in its own deck": "When your opponent activates a card or effect, while you control a \"Bird\" monster (Quick Effect): You can discard this card; negate the activation.",
    "destroys when it arrives": "If your opponent activates a monster effect on the field: You can Special Summon this card from your hand. "
                                "If this card is Special Summoned: You can target 1 monster your opponent controls; destroy it.",
    "stops something when it arrives from the hand": "If your opponent Special Summons a monster(s): You can Special Summon this card from your hand. "
                                                    "If this card is Special Summoned from the hand: You can negate the effects of 1 monster your opponent controls.",
    "puts a card away": "If a face-up monster(s) you control is destroyed by an opponent's card effect: You can Special Summon this card from your hand, "
                        "then you can place 1 Spell/Trap from the field on top of the Deck.",
    "destroys and then builds": "When your opponent activates a monster effect (Quick Effect): You can reveal this card in your hand; destroy that monster, "
                                "and if you do, Special Summon 1 monster from your hand.",
    "destroys as many as it summoned": "During the turn a card(s) was destroyed (Quick Effect): You can reveal this card in your hand; Special Summon up to 3 monsters "
                                       "from your hand, then you can destroy up to that many cards on the field.",
}
NONE = {
    "no effect": "A bird that lives in the hand of a giant.",
    "own turn": "You can discard this card; destroy 1 monster your opponent controls.",
    "own Main Phase": "During your Main Phase: You can discard this card, then target 1 card your opponent controls; destroy it.",
    "only summons itself": "During the Main Phase (Quick Effect): You can Special Summon this card from your hand.",
    "only summons itself in an attack": "When an opponent's monster declares an attack: You can Special Summon this card from your hand.",
    "protects only itself": "When an opponent's monster declares an attack: You can Special Summon this card from your hand, and if you do, it cannot be destroyed by battle.",
    "searches": "(Quick Effect): You can discard this card; add 1 \"Bird\" monster from your Deck to your hand.",
    "fuses": "During the Main Phase (Quick Effect): You can reveal this card in your hand; Fusion Summon 1 \"Bird\" monster, using monsters from your hand.",
    "own event": "If you Special Summon a monster(s): You can Special Summon this card from your hand.",
    "destroys a card of one's own": "(Quick Effect): You can Special Summon this card from your hand, then you can destroy 1 \"Bird\", or 1 monster that mentions it, in your Monster Zone.",
    "only damage": "(Quick Effect): You can discard this card; inflict 500 damage to your opponent.",
    "from the field": "When your opponent activates a card or effect (Quick Effect): You can Tribute this card; negate the activation.",
    "from the graveyard": "When your opponent activates a card or effect (Quick Effect): You can banish this card from your GY; negate the activation.",
    "with a partner from the graveyard": "During your opponent's turn: You can banish 1 \"Bird\" monster and this card from your Graveyard; you take no battle damage this turn.",
    "discards another card": "When your opponent activates a card or effect (Quick Effect): You can discard 1 card; negate the activation.",
    "two effects, neither does it all": "You can discard this card; draw 1 card. When your opponent activates a card or effect (Quick Effect): You can Tribute 1 monster; negate that effect.",
}


@pytest.mark.parametrize("text", HAND_TRAPS.values(), ids=HAND_TRAPS.keys())
def test_hand_traps(text):
    assert is_hand_trap(card(text))


@pytest.mark.parametrize("text", NONE.values(), ids=NONE.keys())
def test_no_hand_traps(text):
    assert not is_hand_trap(card(text))


def test_traps_and_quick_play_spells_from_the_hand():
    stop = "Target 1 monster your opponent controls; negate its effects."
    assert is_hand_trap(card(f"{stop} If you control no cards, you can activate this card from your hand.", TRAP))
    assert not is_hand_trap(card(stop, TRAP))
    assert not is_hand_trap(card("Special Summon 1 \"Bird\" monster from your Deck. If you control no cards, you can activate this card from your hand.", TRAP))
    assert not is_hand_trap(card(f"{stop} During your turn, you can activate this card from your hand.", TRAP))
    assert is_hand_trap(card(f"{stop} You can activate this card from your hand during your opponent's turn.", "Spell Card"))
    assert not is_hand_trap(card(stop, "Spell Card"))


def test_only_the_monster_effect_of_a_pendulum_monster_counts():
    stop = "When your opponent activates a card or effect (Quick Effect): You can discard this card; negate that effect."
    other = "Once per turn: You can draw 1 card."
    kind = "Pendulum Effect Monster"
    assert is_hand_trap(card(f"[ Pendulum Effect ]\n{other}\n\n[ Monster Effect ]\n{stop}", kind))
    assert not is_hand_trap(card(f"[ Pendulum Effect ]\n{stop}\n\n[ Monster Effect ]\n{other}", kind))


def test_cards_of_the_extra_deck_are_none():
    for kind in ("Fusion Monster", "Synchro Tuner Monster", "XYZ Monster", "Link Monster", "Token"):
        assert not is_hand_trap(card(HAND_TRAPS["answers an activation"], kind))


def test_unreadable_cards_are_none_and_no_error():
    assert not is_hand_trap(None)
    assert not is_hand_trap(card(""))
    assert not is_hand_trap(card("Wenn dein Gegner eine Karte aktiviert: Du kannst diese Karte abwerfen; annulliere den Effekt."))
    assert not is_hand_trap(card(HAND_TRAPS["answers an activation"], "Something New"))
    assert not is_hand_trap(card(": ● . ( ; [ Monster Effect ]"))


def test_a_corrected_text_counts_at_once():
    found = card(HAND_TRAPS["answers an activation"])
    assert is_hand_trap(found)
    found.desc = NONE["searches"]
    assert not is_hand_trap(found)


def test_exceptions_go_before_the_text(monkeypatch):
    monkeypatch.setattr(hand_traps, "EXCEPTIONS", {7: (True, "the text does not tell"), 8: (False, "the text misleads")})
    assert is_hand_trap(card(NONE["searches"], card_id=7))
    assert not is_hand_trap(card(HAND_TRAPS["answers an activation"], card_id=8))


def test_every_exception_has_a_reason():
    assert all(reason.strip() for _, reason in hand_traps.EXCEPTIONS.values())
