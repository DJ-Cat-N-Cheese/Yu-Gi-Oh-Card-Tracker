"""Order the rarities a code can have, so that the usual one is the first tap in review.

This is how often a rarity is pulled, not something read from the picture. It
only sorts choices for a person and never decides.
"""
from typing import Iterable, Tuple

# From common to rare. A longer name must stand before the shorter one it contains.
_USUAL = ("short print", "common", "super rare", "ultra rare", "platinum secret", "prismatic secret",
          "quarter century", "secret rare", "rare")
_RANK = {"common": 0, "rare": 1, "short print": 2, "super rare": 3, "ultra rare": 4, "secret rare": 5,
         "platinum secret": 6, "prismatic secret": 6, "quarter century": 9}
_SPECIAL = {"ultimate": 8, "collector": 8, "grand master": 10, "ghost": 10, "starlight": 10}
_UNKNOWN = 7


def _rank(rarity: str) -> int:
    name = rarity.casefold()
    for word, rank in _SPECIAL.items():
        if word in name:
            return rank
    known = next((word for word in _USUAL if word in name), None)
    if known == "rare" and name.strip() != "rare":
        return _UNKNOWN
    return _RANK[known] if known else _UNKNOWN


def by_likelihood(rarities: Iterable[str]) -> Tuple[str, ...]:
    """Distinct rarities, usual ones first. Spellings that differ only in case are one rarity."""
    distinct = {}
    for rarity in sorted(rarities):
        distinct.setdefault(rarity.casefold(), rarity)
    return tuple(sorted(distinct.values(), key=lambda rarity: (_rank(rarity), rarity)))
