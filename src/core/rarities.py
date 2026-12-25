"""The one table of rarities: full name, short form, order, other spellings.

Everything that names, shortens, sorts or reads a rarity uses it. ``name`` is what the catalog stores, ``short``
the form in data, ``badge`` and ``tiny`` what the app shows, ``yugipedia`` the form in Yugipedia's lists and file names when it differs. The order is from
the most to the least special and is only for sorting; it says nothing about prices.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class Rarity:
    name: str
    short: str
    yugipedia: str = ""
    aliases: Tuple[str, ...] = ()
    explanation: str = ""

    @property
    def yugipedia_short(self) -> str:
        return self.yugipedia or self.short

    @property
    def badge(self) -> str:
        """Words, except for the five short forms that everybody knows."""
        if self.short in ("C", "R", "SR", "UR", "ScR"):
            return self.short
        if self.short == "QCScR":
            return "Quarter Century"
        return self.name.removesuffix(" Parallel Rare" if self.name.startswith("Duel Terminal") else " Rare")

    @property
    def tiny(self) -> str:
        """For places without room for words, such as small card pictures."""
        return self.yugipedia_short


def _r(name: str, short: str, explanation: str = "", aliases: str = "", yugipedia: str = "") -> Rarity:
    return Rarity(name, short, yugipedia, tuple(a.strip() for a in aliases.split(",") if a.strip()), explanation)


RARITIES: List[Rarity] = [
    _r("Ghost Rare", "GR", "Pale, three-dimensional holographic picture"),
    _r("Grand Master Rare", "GMR", "Gold relief foil of the Mystic and Master sets"),
    _r("Starlight Rare", "StR", "Whole card in horizontal rainbow foil"),
    _r("10000 Secret Rare", "10000ScR", "Special foil of Ten Thousand Dragon"),
    _r("Quarter Century Secret Rare", "QCScR", "Secret Rare with the 25th anniversary mark",
       "QCC, QSCR, QCR, Quarter Century Rare"),
    _r("Prismatic Secret Rare", "PScR", "Secret Rare with a finer, crossed pattern"),
    _r("Prismatic Ultimate Rare", "PUR", "Ultimate Rare with a prismatic finish"),
    _r("Prismatic Collector's Rare", "PCR", "Collector's Rare with a prismatic finish"),
    _r("Collector's Rare", "CR", "Fine relief lines over the whole picture", "Collectors Rare"),
    _r("Ultimate Rare", "UtR", "Embossed picture, name and frame in relief", "Relief, Ultimate"),
    _r("Ultra Secret Rare", "UScR", "Mix of Ultra and Secret Rare"),
    _r("Secret Rare", "ScR", "Rainbow name, picture in crossed glitter lines", "SE, SER"),
    _r("Platinum Secret Rare", "PS", "Secret Rare in silver", yugipedia="PlScR"),
    _r("Platinum Rare", "PlR", "Silver name and frame"),
    _r("Extra Secret Rare", "EScR", "Secret Rare with straight lines", "Extra Secret"),
    _r("Pharaoh's Rare", "PhR", "Hieroglyphs in the foil",
       "Ultra Rare (Pharaoh's Rare), Ultra Pharaoh's Rare, Ultra Pharaohs Rare", yugipedia="URPR"),
    _r("Secret Pharaoh's Rare", "ScPhR", "Secret Rare with hieroglyphs in the foil",
       "Secret Rare (Pharaoh's Rare)", yugipedia="ScRPR"),
    _r("Ultra Rare", "UR", "Gold name, picture in foil"),
    _r("Super Rare", "SR", "Normal name, picture in foil", "SUR"),
    _r("Premium Gold Rare", "PG", "Gold name, frame and picture", "PGR", yugipedia="PGR"),
    _r("Gold Secret Rare", "GScR", "Gold frame with a Secret Rare picture", "Gold Secret"),
    _r("Ghost/Gold Rare", "GGR", "Ghost Rare picture in a gold frame"),
    _r("Gold Rare", "GUR", "Gold name and frame"),
    _r("Mosaic Rare", "MSR", "Foil in small squares over the whole card"),
    _r("Starfoil Rare", "SFR", "Foil with small stars over the whole card", "Starfoil"),
    _r("Shatterfoil Rare", "SHR", "Foil like broken glass over the whole card", "Shatterfoil"),
    _r("Duel Terminal Ultra Parallel Rare", "DUPR", "Ultra Rare with the Duel Terminal scale pattern"),
    _r("Duel Terminal Super Parallel Rare", "DSPR", "Super Rare with the Duel Terminal scale pattern"),
    _r("Duel Terminal Rare Parallel Rare", "DRPR", "Rare with the Duel Terminal scale pattern"),
    _r("Duel Terminal Normal Rare Parallel Rare", "DNRPR", "Short print with the Duel Terminal scale pattern"),
    _r("Duel Terminal Normal Parallel Rare", "DNPR", "Common with the Duel Terminal scale pattern"),
    _r("Secret Parallel Rare", "ScPR", "Secret Rare with foil over the whole card"),
    _r("Ultra Parallel Rare", "UPR", "Ultra Rare with foil over the whole card"),
    _r("Super Parallel Rare", "SPR", "Super Rare with foil over the whole card"),
    _r("Parallel Rare", "PR", "Foil over the whole card"),
    _r("Normal Parallel Rare", "NPR", "Common with foil over the whole card"),
    _r("Holographic Rare", "HGR", "Holographic picture"),
    _r("Rare", "R", "Silver name, picture without foil"),
    _r("Super Short Print", "SSP", "Common that is printed much less often than the others"),
    _r("Short Print", "SP", "Common that is printed less often than the others"),
    _r("Common", "C", "No foil", "Normal, N"),
]

BY_NAME: Dict[str, Rarity] = {r.name: r for r in RARITIES}


def key(text: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9/]", "", (text or "").lower())


@functools.lru_cache(maxsize=1)
def _known() -> Dict[str, Rarity]:
    found: Dict[str, Rarity] = {}
    for spelling in (lambda r: (r.name,), lambda r: r.aliases, lambda r: (r.short,), lambda r: (r.yugipedia,)):
        for rarity in RARITIES:
            for text in spelling(rarity):
                if text:
                    found.setdefault(key(text), rarity)
    return found


def find(text: Optional[str]) -> Optional[Rarity]:
    """The rarity behind a name, short form or other spelling; None for anything else ("New", "2", ...)."""
    return _known().get(key(text))


def is_junk(name: Optional[str]) -> bool:
    """Text that a source puts where the rarity belongs: "New", "European debut", "Reprint", a number, nothing. Such a
    printing has no known rarity: never price it or offer it as a choice. A rarity that is only new to this table
    is not junk."""
    return not find(name) and bool(re.fullmatch(r"\d*|new( art(work)?)?|reprint|force-smw|(european|oceanian|european & oceanian) debut", (name or "").strip().lower()))


def order(name: Optional[str]) -> int:
    """Position in the table; unknown ones come last."""
    rarity = find(name)
    return RARITIES.index(rarity) if rarity else len(RARITIES)
