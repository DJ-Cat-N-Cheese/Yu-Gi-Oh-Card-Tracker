"""The words of the card game and the app: what each filter offers and how it is named for people.

``id`` is the value in the catalog or the collection file; ``label`` needs no prior knowledge. The browser gets
these lists from ``GET /api/v1/app/vocabulary`` and keeps none of its own.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

from src.core.constants import (CARD_CONDITIONS, CONDITION_ABBREVIATIONS, RARITY_ABBREVIATIONS, RARITY_RANKING)

Term = Dict[str, str]

# Other spellings found in card lists. Different upper and lower case needs no entry.
RARITY_ALIASES: Dict[str, List[str]] = {
    "Extra Secret Rare": ["Extra Secret"],
    "Starfoil Rare": ["Starfoil"],
    "Collector's Rare": ["Collectors Rare"],
}

CARD_KINDS: List[Term] = [
    {"id": "monster", "label": "Monster"},
    {"id": "spell", "label": "Spell"},
    {"id": "trap", "label": "Trap"},
    {"id": "skill", "label": "Skill card (Speed Duel)"},
    {"id": "token", "label": "Token"},
]

# A monster can be in several; a filter with two of them means both.
MONSTER_CATEGORIES: List[Term] = [
    {"id": "Normal", "label": "Normal (no effect)"},
    {"id": "Effect", "label": "Effect"},
    {"id": "Ritual", "label": "Ritual"},
    {"id": "Fusion", "label": "Fusion"},
    {"id": "Synchro", "label": "Synchro"},
    {"id": "XYZ", "label": "Xyz"},
    {"id": "Link", "label": "Link"},
    {"id": "Pendulum", "label": "Pendulum"},
    {"id": "Tuner", "label": "Tuner"},
    {"id": "Flip", "label": "Flip"},
    {"id": "Spirit", "label": "Spirit"},
    {"id": "Union", "label": "Union"},
    {"id": "Gemini", "label": "Gemini"},
    {"id": "Toon", "label": "Toon"},
]

ATTRIBUTES: List[Term] = [{"id": name, "label": name.capitalize()}
                          for name in ("DARK", "LIGHT", "EARTH", "WATER", "FIRE", "WIND", "DIVINE")]

SPELL_TRAP_TYPES: List[Term] = [
    {"id": "Normal", "label": "Normal"},
    {"id": "Quick-Play", "label": "Quick-Play"},
    {"id": "Continuous", "label": "Continuous"},
    {"id": "Equip", "label": "Equip"},
    {"id": "Field", "label": "Field"},
    {"id": "Ritual", "label": "Ritual"},
    {"id": "Counter", "label": "Counter"},
]

LANGUAGES: List[Term] = [
    {"id": "EN", "label": "English"},
    {"id": "DE", "label": "German"},
    {"id": "FR", "label": "French"},
    {"id": "IT", "label": "Italian"},
    {"id": "ES", "label": "Spanish"},
    {"id": "PT", "label": "Portuguese"},
    {"id": "JP", "label": "Japanese"},
    {"id": "KR", "label": "Korean"},
    {"id": "ZH", "label": "Chinese"},
    {"id": "CN", "label": "Chinese (China)"},
    {"id": "SC", "label": "Chinese (simplified)"},
    {"id": "TC", "label": "Chinese (traditional)"},
    {"id": "AE", "label": "English (Asian print)"},
    {"id": "GB", "label": "English (British)"},
]


def rarities() -> List[Dict[str, object]]:
    """Every known rarity, the most special first."""
    names = [*RARITY_RANKING, *(name for name in RARITY_ABBREVIATIONS if name not in RARITY_RANKING)]
    return [{"id": name, "label": name, "short": RARITY_ABBREVIATIONS[name], "aliases": RARITY_ALIASES.get(name, [])}
            for name in names]


def conditions() -> List[Dict[str, str]]:
    return [{"id": name, "label": name, "short": CONDITION_ABBREVIATIONS[name]} for name in CARD_CONDITIONS]


def card_kind(card_type: str) -> str:
    """The kind of a catalog type such as ``Synchro Tuner Monster``."""
    for word, kind in _KIND_WORDS:
        if word in card_type:
            return kind
    return "monster"


_KIND_WORDS: Tuple[Tuple[str, str], ...] = (("Spell", "spell"), ("Trap", "trap"), ("Skill", "skill"), ("Token", "token"))
