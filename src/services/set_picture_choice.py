"""Which file of a set's article on Yugipedia shows the set best. It goes by the names of the files, which follow a rule
there (``CODE-BoosterEN.png``), so that sets that come out later need nobody to look at them.

The picture the article itself shows first is the right one nearly always. Another file takes its place only if that is no
picture of the product: a logo, a poster, or one from another language.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import quote

from src.services.catalog_sets import belongs_to, name_key, stem

FILES = "https://img.yugipedia.com"
LITERAL = "',()*;:@&=+$-_.~"  # what stays as it is in these addresses

# Files somebody has looked at: set id -> name of the file. Only the name; every installation loads it. The rule reads the
# article wrong, or a larger or cleaner file stands further down in it. ``None``: the article has no picture of the product.
CHOSEN: Mapping[str, Optional[str]] = {
    "BLMM~battles-of-legend-monster-mayhem": "BLMM-4PackBoxNA-Blue.png",
    "BP01~battle-pack-epic-dawn": "BP01-BoosterBoxEN.png",
    "CT09~collectible-tins-2012-wave-1": "CT09-PromoEN-Ver1.png",
    "GFTP~ghosts-from-the-past": None,
    "JOTL~judgment-of-the-light-deluxe-edition": "JOTL-DeluxeEdition-PromoEN.png",
    "LOB~legend-of-blue-eyes-white-dragon": "LOB-BoosterNA.png",
    "MOV2~yu-gi-oh-3d-bonds-beyond-time-theater-distribution-card": "B2 YGO3D Poster-edit.jpg",
    "PT03~pharaoh-tour-2007-promotional-cards": "Pharaoh Tour logo.png",
    "RP01~retro-pack": "RP01-BoosterNA.png",
    "SD09~structure-deck-dinosaur-s-rage": "SD09-DeckEN2.png",
    "SD3~structure-deck-blaze-of-destruction": "SD3-DeckEN2.png",
    "SD5~structure-deck-warrior-s-triumph": "SD5-DeckEN2.png",
    "SD6~structure-deck-spellcaster-s-judgment": "SD6-DeckEN2.png",
    "SD7~structure-deck-invincible-fortress": "SD7-CoverEN.png",
    "SD8~structure-deck-lord-of-the-storm": "SD8-DeckEN2.png",
    "SDK~starter-deck-kaiba": "SDK-DeckAU.png",
    "SDY~starter-deck-yugi": "SDY-DeckAU.png",
    "YSDJ~starter-deck-jaden-yuki": "YSDJ-DeckEN2.png",
    "YSDS~starter-deck-syrus-truesdale": "YSDS-DeckEN2.png",
}

ENGLISH = re.compile(r"(?<![A-Za-z])(EN|NA|EU|AU|OC)(?![a-z])|(?<=[a-z])(EN|NA|EU|AU|OC)(?![a-z])")
OTHER = re.compile(r"(?<![A-Z])(JP|JA|KR|DE|FR|IT|ES|SP|PT|TC|SC|AS|FC|LA)(?![A-Za-z])")
# What is no picture of a product, but still says which set it is.
SIGN = re.compile(r"logo|poster|sneak|symbol|backing|banner|onlinead|\bback\b|\bad\b", re.I)
# What stands in articles for any reason, but not for the set. AE is the Asian edition, with the Japanese logo.
NOT_IT = re.compile(r"^(Yu-Gi-Oh! (TCG|OCG|Trading)|Yugioh logo|Zexal|Asian|Flag|Yugipedia|Ambox|Icon)|(?<![A-Z])AE(?![A-Za-z])|\.(svg|gif|ogg|pdf)$", re.I)
# How the name of a set goes on that is only another way to get the same one.
PART = re.compile(r"[\s:,(-]*(sneak peek|premiere|launch event|special (edition|set)|(super|deluxe|advance) edition|mega pack|plus$|por\))")
KINDS = ("booster", "box", "tin", "deck", "promo")


def is_sign(name: str) -> bool:
    return bool(SIGN.search(name))


def is_foreign(name: str) -> bool:
    return bool(OTHER.search(name)) and not ENGLISH.search(name)


def _rank(name: str, main: bool) -> Optional[Tuple[int, ...]]:
    """Smaller is better. ``None``: shows nothing of the set."""
    if NOT_IT.search(name):
        return None
    sign = is_sign(name)
    foreign = is_foreign(name)
    kind = next((at for at, word in enumerate(KINDS) if word in name.lower()), len(KINDS))
    return sign, foreign, not main, kind, not ENGLISH.search(name)


def files_of(page: Mapping[str, Any]) -> Tuple[List[str], List[str]]:
    """The files of a page of the answer to ``prop=pageimages|images``, the best first: those that show a product, and
    those that are a mere sign of the set."""
    first = str(page.get("pageimage") or "").replace("_", " ")
    names = {first, *(str(one.get("title") or "").partition(":")[2].replace("_", " ") for one in page.get("images") or [])} - {""}
    ranked = sorted((rank, name) for name in names if (rank := _rank(name, name == first)))
    return [name for rank, name in ranked if not rank[0]], [name for rank, name in ranked if rank[0]]


def address(name: str) -> str:
    """Where MediaWiki keeps a file, so that nobody has to be asked for it."""
    name = name.replace(" ", "_")
    digest = hashlib.md5(name.encode("utf-8")).hexdigest()  # nosec: no secret, a folder
    return f"{FILES}/{digest[0]}/{digest[:2]}/{quote(name, safe=LITERAL)}"


def mains(sets: Iterable[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
    """By id: the set whose product stands for that one, "Alpha Set" for "Alpha Set Sneak Peek Participation Card". Under a
    code of its own a name that only goes on, like "Alpha Set 2", is a product of its own and not here."""
    listed = [one for one in sets if one.get("name") and one.get("code")]
    by_stem: Dict[str, List[Mapping[str, Any]]] = {}
    for one in listed:
        by_stem.setdefault(stem(one["name"]), []).append(one)
    found = {}
    for one in listed:
        whole = name_key(one["name"])
        for end in range(len(whole), 0, -1):
            others = [other for other in by_stem.get(whole[:end], []) if len(other["name"]) < len(one["name"]) and belongs_to(one["name"], other["name"])
                      and (other["code"] == one["code"] and not whole[end:].startswith(".") or PART.match(whole[end:]))]
            if others:
                found[one.get("id") or one["code"]] = max(others, key=lambda other: (other["code"] == one["code"], other.get("primary", True)))
                break
    return found
