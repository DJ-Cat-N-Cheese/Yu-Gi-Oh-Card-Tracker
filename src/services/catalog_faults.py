"""Decides what is wrong with printings that are already there, and whether the right value is certain (docs/Catalog.md).

Pure functions on what the sources say (:class:`Lists`). Three answers: fine, a correction with exactly one possible
target that the sources confirm, or a question with the possible targets. Whatever is not on a list and has no
candidate is left alone: the lists are not complete either.
"""

from __future__ import annotations

import functools
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from src.core import rarities
from src.core.utils import REGION_TO_LANGUAGE_MAP
from src.services.catalog_auto import SAME_CARD_STOCK
from src.services.catalog_printings import OLD_REGIONS, PrintingStore
from src.services.catalog_sets import prefix_of
from src.services.catalog_update import norm_text

FINE, FIX, ASK, UNKNOWN = "fine", "fix", "ask", "unknown"
Target = Tuple[str, str]  # set code, rarity
# Lists of these regions show cards in this language. NA, EU and AU are English lists, FC is Canadian French.
REGIONS = {"EN": ("EN", "NA", "EU", "AU"), "DE": ("DE",), "FR": ("FR", "FC"), "IT": ("IT",), "ES": ("SP",), "PT": ("PT",)}
CODE = re.compile(r"[A-Z0-9]+-([A-Z]*)(\d+)([A-Z]*)")
TOPICS = {
    "stock": "Common or Short Print",
    "secret": "Kind of Secret Rare",
    "rarity": "Rarity is not on the list of this set",
    "no_rarity": "Rarity is not known",
    "code": "Set code is not on the list of this set",
    "stacks": "Correcting would join two stacks with different details",
    "left": "Could not be corrected automatically",
    "used": "Two codes share one inner id that purchases or other files use",
    "name": "Card names",
    "text": "Card texts",
    "values": "Type, attribute and other values",
}


@dataclass(frozen=True)
class Verdict:
    state: str
    topic: str = ""
    targets: Tuple[Target, ...] = ()
    reason: str = ""


def entry_id(*parts: Any) -> str:
    """The same on every device, so that a decision taken on one counts on all."""
    return hashlib.sha256("|".join(["repair", *map(str, parts)]).encode("utf-8")).hexdigest()[:16]


def printing_id(card_id: int, set_code: str, rarity: str) -> str:
    return entry_id("printing", card_id, (set_code or "").strip().upper(), (rarity or "").strip().lower())


def _letters(code: str) -> Optional[Tuple[str, int, str]]:
    match = CODE.fullmatch(code)
    return (match[1], int(match[2]), match[3]) if match else None


class Lists:
    """What the sources say about whole sets, read from ``data/catalog/printings``."""

    def __init__(self, store: PrintingStore):
        self.of = functools.lru_cache(maxsize=48)(store.prefix)

    def rarities(self, card_id: int, code: str) -> Tuple[Set[str], Set[str]]:
        """(on Yugipedia's list, from any source) for a code that belongs to this card."""
        item = self.of(prefix_of(code)).get(code) or {}
        if item.get("card_id") != card_id:
            return set(), set()
        return {r for r, f in item["rarities"].items() if "yugipedia" in f["sources"]}, set(item["rarities"])

    def complete(self, prefix: str, region: str) -> bool:
        """Whether the list of a region has every number the reference list has: the English one, for an English list
        the German one, else no gap in its own numbers."""
        forms = self._forms(prefix, region)
        other = self._forms(prefix, "DE" if region in REGIONS["EN"] else "EN")
        if not forms:
            return False
        for form, numbers in forms.items():
            wanted = other.get(form) or set(range(min(numbers), max(numbers) + 1))
            if not wanted <= numbers:
                return False
        return True

    def _forms(self, prefix: str, region: str) -> Dict[str, Set[int]]:
        """The numbers per set letters: ``MVP1-DEG17`` counts for ``G``, ``MVP1-DE017`` for the empty form."""
        forms: Dict[str, Set[int]] = {}
        for code, item in self.of(prefix).items():
            parts = _letters(code)
            if parts and item["region"] == region and _on_list(item):
                forms.setdefault(parts[0].removeprefix(region) + parts[2], set()).add(parts[1])
        return forms


def _on_list(item: Mapping[str, Any]) -> bool:
    return any("yugipedia" in found["sources"] for found in item["rarities"].values())


def judge(lists: Lists, card_id: int, set_code: str, rarity: str, languages: Iterable[str]) -> Verdict:
    """What to do with one printing. ``languages``: those of the copies, or of the code if there are none."""
    code = (set_code or "").strip().upper()
    if not code or "-" not in code:
        return Verdict(UNKNOWN)
    listed, known = lists.rarities(card_id, code)
    if known:
        return _judge_rarity(code, set_code, rarity, listed, known)
    if code in lists.of(prefix_of(code)):
        return Verdict(UNKNOWN)  # the sources give this code to another card, or do not agree on one
    return _judge_code(lists, card_id, code, rarity, set(languages))


def right_name(rarity: str, listed: Set[str], known: Set[str]) -> Optional[str]:
    """The one name of a rarity that is written differently. ``Cr`` can mean two things, so a short form needs the list."""
    found = rarities.find(rarity)
    if found is None or found.name not in known:
        return None
    short = {rarities.key(r) for r in (found.short, found.yugipedia)} - {rarities.key(found.name)}
    return found.name if found.name in listed or rarities.key(rarity) not in short else None


def _judge_rarity(code: str, set_code: str, rarity: str, listed: Set[str], known: Set[str]) -> Verdict:
    name = right_name(rarity, listed, known)
    if name:
        return Verdict(FINE) if name == rarity and code == set_code else Verdict(FIX, "spelling", ((code, name),), "one name per rarity")
    if not listed:
        return Verdict(UNKNOWN)
    targets = tuple((code, r) for r in sorted(known, key=rarities.order))
    if rarities.is_junk(rarity):
        if len(targets) == 1:
            return Verdict(FIX, "no_rarity", targets, "the only rarity on the list of this set")
        return Verdict(ASK, "no_rarity", targets, "several rarities are possible")
    if rarities.find(rarity) is None:
        return Verdict(UNKNOWN)  # perhaps only new to this app
    mine = rarities.find(rarity).name
    if {mine.lower(), *(r.lower() for r in known)} <= SAME_CARD_STOCK:
        topic = "stock"
    elif "Secret" in mine and any("Secret" in r for r in known):
        topic = "secret"
    else:
        topic = "rarity"
    return Verdict(ASK, topic, targets, "the list of this set has another rarity")


def _judge_code(lists: Lists, card_id: int, code: str, rarity: str, languages: Set[str]) -> Verdict:
    """A code on no list. Certain only if the list for the language is complete, no code of the set is written this way,
    and exactly one code there has the same card, number and rarity."""
    prefix, parts = prefix_of(code), _letters(code)
    codes = lists.of(prefix)
    if parts is None or not codes:
        return Verdict(UNKNOWN)
    letters, number, _ = parts
    every = {region for found in REGIONS.values() for region in found}
    regions = {region for language in languages for region in REGIONS.get(language, ())} or every
    same = sorted(c for c, item in codes.items() if item["card_id"] == card_id and item["region"] in regions
                  and _on_list(item) and (_letters(c) or ("", -1, ""))[1] == number)
    found = rarities.find(rarity)
    # One number can have several forms with a rarity each, such as DE, DEG and DES: the rarity tells which it is.
    targets: List[Target] = [(c, found.name) for c in same if found and found.name in lists.rarities(card_id, c)[0]]
    if not targets:
        targets = [(c, r) for c in same for r in sorted(lists.rarities(card_id, c)[0], key=rarities.order)]
    if not targets:
        return Verdict(UNKNOWN)
    if len(targets) > 1:
        return Verdict(ASK, "code", tuple(targets), "several codes or rarities are possible")
    target, name = targets[0]
    region = codes[target]["region"]
    if found and found.name != name:
        reason = "the possible code has another rarity"
    elif not found or rarity != name:
        reason = "the rarity is not certain itself, so it does not show which code is right"
    elif letters and not language_of(code) and not (
            # GD17 for DED17, GEN047 for DE047
            letters[0] in OLD_REGIONS and letters[1:] in ("EN", (_letters(target) or ("",))[0].removeprefix(region))):
        reason = "these letters are no region, but can be right, such as SE for Special Edition"
    elif len(languages) != 1:
        reason = "the copies are in several languages" if languages else "the language is not known"
    elif any((_letters(c) or ("",))[0] == letters for c in codes):
        reason = "other codes of this set are written this way"
    elif len(letters) < 2 and any(not c.partition("-")[2].startswith(region) for c, item in codes.items() if item["region"] == region):
        reason = "this set was also printed with codes in the old form"
    elif letters[:2] == region and not target.partition("-")[2].startswith(region):
        reason = "the list has it only in the old form; there may be a later printing"
    elif not lists.complete(prefix, region):
        reason = "the list of this set is not complete"
    else:
        return Verdict(FIX, "code", tuple(targets), "the only code with this card, number, language and rarity; none of the set is written the old way")
    return Verdict(ASK, "code", tuple(targets), reason)


def language_of(set_code: str) -> Set[str]:
    """The language a code itself names: ``SP17-G037`` is German."""
    parts = _letters((set_code or "").strip().upper())
    letters = parts[0] if parts else ""
    found = REGION_TO_LANGUAGE_MAP.get(letters[:2]) or REGION_TO_LANGUAGE_MAP.get(letters)
    return {found} if found in REGIONS else set()


# card fields -----------------------------------------------------------------

SPECIAL_TYPES = ("fusion", "synchro", "xyz", "link", "ritual", "pendulum", "tuner", "flip", "gemini", "toon", "union", "spirit")
IMPORTED_TYPES = {"type": "Effect Monster", "frameType": "effect"}  # what an earlier Yugipedia import wrote for every monster


def _kinds(*texts: Any) -> Set[str]:
    words = set(re.findall(r"[a-z]+", " ".join(str(t or "") for t in texts).lower()))
    return {kind for kind in SPECIAL_TYPES if kind in words}


def judge_field(name: str, mine: Any, upstream: Mapping[str, Any], yugipedia: Optional[Mapping[str, Any]],
                language: str) -> Verdict:
    """A value of a card in the local edits against both sources. Only a value that an earlier import is known to have
    written wrongly, and that both sources contradict, is certain; any other difference is a question."""
    theirs = upstream.get(name)
    if yugipedia is None or mine == theirs or theirs in (None, "", []) and name != "level":
        return Verdict(FINE)
    agreed = "both sources agree on another value"
    if name == "level":
        if yugipedia.get("link") and theirs in (None, 0) and mine and mine == upstream.get("linkval") == yugipedia.get("linkval"):
            return Verdict(FIX, "values", reason="the link rating was stored as level")
    if name in IMPORTED_TYPES and yugipedia.get("kind") == "monster":
        kinds = _kinds(*(yugipedia.get("types") or []))
        if mine == IMPORTED_TYPES[name] and kinds and _kinds(upstream.get("type"), upstream.get("frameType")) == kinds:
            return Verdict(FIX, "values", reason="an earlier import stored every monster as a plain effect monster")
        return Verdict(FINE)
    if name == "name":
        said = (yugipedia.get("names") or {}).get(language)
        return Verdict(ASK, "name", reason=agreed) if said and said.strip() == theirs.strip() != str(mine).strip() else Verdict(FINE)
    if name == "desc":
        same = language == "en" and norm_text(yugipedia.get("desc")) == norm_text(theirs) != norm_text(mine)
        return Verdict(ASK, "text", reason=agreed) if same else Verdict(FINE)
    if name == "typeline":
        def plain(types: Any) -> Set[str]:
            return {str(t).strip().lower() for t in types or []}
        return Verdict(ASK, "values", reason=agreed) if plain(yugipedia.get("types")) == plain(theirs) != plain(mine) else Verdict(FINE)
    if name in ("race", "attribute", "level", "atk", "def", "scale", "linkval") and name in yugipedia:
        def same_value(a: Any, b: Any) -> bool:
            return (a or 0) == (b or 0) if name == "level" else str(a).lower() == str(b).lower()
        if same_value(yugipedia[name], theirs) and not same_value(mine, theirs):
            return Verdict(ASK, "values", reason=agreed)
    return Verdict(FINE)
