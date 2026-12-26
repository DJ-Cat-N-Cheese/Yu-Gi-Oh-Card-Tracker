"""Decides what is wrong with printings that are already there, and whether the right value is certain (docs/Catalog.md).

Pure functions on what the sources say (:class:`Lists`). Three answers: fine, a correction with exactly one possible
target that the sources confirm, or a question with the possible targets. A correction needs two sources, or the list
of a region together with the English code of the same card. Whatever is not on a list and has no candidate is left
alone, and so is a code in a form that may well have been printed: the lists are not complete either.
"""

from __future__ import annotations

import functools
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from src.core import rarities
from src.core.utils import REGION_TO_LANGUAGE_MAP
from src.services.catalog_printings import (OLD_REGIONS, OTHER_REGIONS, SAME_CARD_STOCK, SHOP, PrintingStore, is_wrong,
                                            region_of, sources_of)
from src.services.catalog_sets import prefix_of
from src.services.catalog_update import norm_text

FINE, FIX, ASK, UNKNOWN = "fine", "fix", "ask", "unknown"
Target = Tuple[str, str]  # set code, rarity
# Lists of these regions show cards in this language. NA, EU and AU are English lists, FC is Canadian French.
REGIONS = {"EN": ("EN", "NA", "EU", "AU"), "DE": ("DE",), "FR": ("FR", "FC"), "IT": ("IT",), "ES": ("SP",), "PT": ("PT",)}
# Asian and European English, Asian and other prints: real codes that the lists here do not have.
OTHER_LETTERS = {"A", "C", "E", "J", "K", "AE", "AU", "EU", "NA", "FC", "ES", "ZH", "SE"} | OTHER_REGIONS - {"DE", "FR", "IT", "SP", "PT"}
# Old sets were reprinted, so one card can have several real codes in a language: PSV-G087 and PSV-DE087, PSV-087, -E087 and -EN087.
VERSIONS = {"": "EN", "E": "EN", "EN": "EN", "G": "DE", "DE": "DE", "F": "FR", "FR": "FR", "I": "IT", "IT": "IT", "S": "ES", "SP": "ES", "P": "PT", "PT": "PT"}
ASIAN = {"A", "AE"}  # Asian English prints: never offered in place of another code
CODE = re.compile(r"[A-Z0-9]+-([A-Z]*)(\d+)([A-Z]*)")
VOICES = {"yugipedia": "Yugipedia", "ygoprodeck": "YGOPRODeck", SHOP: "TCGplayer"}
TOPICS = {
    "stock": "Common or Short Print",
    "secret": "Kind of Secret Rare",
    "rarity": "Rarity is not on the list of this set",
    "no_rarity": "Rarity is not known",
    "code": "Set code is not on the list of this set",
    "stacks": "Correcting would join two stacks with different details",
    "left": "Could not be corrected automatically",
    "by_hand": "Entered by hand, but the lists have something else",
    "language": "Set code and language do not match",
    "other_code": "{} copies with an English code",
    "other_language": "English copies with a {} code",
    "version": "Old or new code in {}",
    "used": "Two codes share one inner id that purchases or other files use",
    "name": "Card names",
    "text": "Card texts",
    "values": "Type, attribute and other values",
    "many": "Many corrections at once",
}
QUIET = {"language", "other_code", "other_language"}  # found on the pages of the card database; nothing reminds of them


LANGUAGES = {"EN": "English", "DE": "German", "FR": "French", "IT": "Italian", "ES": "Spanish", "PT": "Portuguese"}


def title_of(topic: str) -> str:
    """``other_code:DE``, ``version:SRL``: some topics are apart for each language or set."""
    kind, _, of = topic.partition(":")
    return TOPICS[kind].format(LANGUAGES.get(of, of))


def is_quiet(topic: str) -> bool:
    return topic.partition(":")[0] in QUIET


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


def letters(set_code: str) -> Optional[str]:
    """Those between the hyphen and the number: ``DE`` in ``GAM-DE050``. None if it is no usual code."""
    parts = _letters((set_code or "").strip().upper())
    return parts[0] if parts else None


class Lists:
    """What the sources say about whole sets, read from ``data/catalog/printings``."""

    def __init__(self, store: PrintingStore):
        self.of = functools.lru_cache(maxsize=48)(store.prefix)

    def rarities(self, card_id: int, code: str) -> Tuple[Set[str], Set[str]]:
        """(on Yugipedia's list, from any source) for a code that belongs to this card."""
        item = self.item(card_id, code) or {"rarities": {}}
        return {r for r, f in item["rarities"].items() if "yugipedia" in f["sources"]}, set(item["rarities"])

    def item(self, card_id: int, code: str) -> Optional[Dict[str, Any]]:
        """What the sources say about a code, if it belongs to this card."""
        item = self.of(prefix_of(code)).get(code) or {}
        return item if item.get("card_id") == card_id else None

    def is_wrong(self, card_id: int, code: str, rarity: str) -> bool:
        """Whether a rarity is a slip of one source, or of none, that two others contradict: ``catalog_printings.is_wrong``."""
        item, found = self.item(card_id, code), rarities.find(rarity)
        return item is not None and found is not None and is_wrong(item, found.name)

    def possible(self, card_id: int, code: str) -> List[str]:
        """The rarities in which this code can exist: on a list now and not shown to be wrong. TCGplayer's own ones count too,
        but it calls every short print a common."""
        item = self.item(card_id, code)
        if item is None:
            return []
        listed = [r for r, f in item["rarities"].items() if not f.get("gone") and not is_wrong(item, r)]
        shop = [r for r in (item.get("shop") or {}).get(SHOP, ()) if r not in listed and not is_wrong(item, r) and not (
            r.lower() in SAME_CARD_STOCK and any(o.lower() in SAME_CARD_STOCK for o in listed))]
        return sorted([*listed, *shop], key=rarities.order)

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
        return _judge_rarity(lists, card_id, code, set_code, rarity, listed, known)
    if code in lists.of(prefix_of(code)):
        return Verdict(UNKNOWN)  # the sources give this code to another card, or do not agree on one
    return _judge_code(lists, card_id, code, rarity, set(languages))


def all_against(lists: Lists, card_id: int, set_code: str, rarity: str, target: Target) -> bool:
    """Whether an entry by hand is certainly a slip: no source has it, and all three have exactly the same one thing instead."""
    mine, name = lists.item(card_id, (set_code or "").strip().upper()), rarities.find(rarity)
    there = lists.item(card_id, target[0])
    if there is None or name is None or mine and sources_of(mine, name.name):
        return False
    names = {*there["rarities"], *(there.get("shop") or {}).get(SHOP, ())}
    return all({n for n in names if voice in sources_of(there, n)} == {target[1]} for voice in VOICES)


def language_mismatch(lists: Lists, card_id: int, set_code: str, rarity: str, language: str) -> Optional[Tuple[str, List[Target]]]:
    """For a copy in a language that its set code is not for: the language of the code, and the printings of this card in
    the language of the copy, of every version (``MRD-G045`` and ``MRD-DE045``). None if nothing contradicts: also if the set has no code for that language, since many old
    sets had one code for all."""
    code = (set_code or "").strip().upper()
    item = lists.item(card_id, code)
    if item is None or language not in REGIONS or item["region"] in REGIONS[language]:
        return None
    said = next((spoken for spoken, regions in REGIONS.items() if item["region"] in regions), None)
    number = (_letters(code) or ("", -1, ""))[1]
    codes = {c: other for c, other in lists.of(prefix_of(code)).items() if other["card_id"] == card_id and other["region"] in REGIONS[language]
             and letters(c) not in ASIAN and any(not found.get("gone") for found in other["rarities"].values())}
    same = {c for c in codes if (_letters(c) or ("", -1, ""))[1] == number}
    if said is None or not same and not letters(code):
        return None
    name = right_name(rarity, *lists.rarities(card_id, code)) or rarity
    return said, [(c, r) for c in sorted(same) for r in ([name] if name in lists.possible(card_id, c) else lists.possible(card_id, c))]


def right_name(rarity: str, listed: Set[str], known: Set[str]) -> Optional[str]:
    """The one name of a rarity that is written differently. ``Cr`` can mean two things, so a short form needs the list."""
    found = rarities.find(rarity)
    if found is None or found.name not in known:
        return None
    short = {rarities.key(r) for r in (found.short, found.yugipedia)} - {rarities.key(found.name)}
    return found.name if found.name in listed or rarities.key(rarity) not in short else None


def _judge_rarity(lists: Lists, card_id: int, code: str, set_code: str, rarity: str, listed: Set[str], known: Set[str]) -> Verdict:
    name = right_name(rarity, listed, known)
    if name and not lists.is_wrong(card_id, code, name):
        return Verdict(FINE) if name == rarity and code == set_code else Verdict(FIX, "spelling", ((code, name),), "one name per rarity")
    possible = lists.possible(card_id, code)
    if not listed and not name or not possible:
        return Verdict(UNKNOWN)
    targets = tuple((code, r) for r in possible)
    if rarities.is_junk(rarity):
        if len(targets) == 1:
            return Verdict(FIX, "no_rarity", targets, "the only rarity on the list of this set")
        return Verdict(ASK, "no_rarity", targets, "several rarities are possible")
    if rarities.find(rarity) is None:
        return Verdict(UNKNOWN)  # perhaps only new to this app
    mine = rarities.find(rarity).name
    if mine in possible:  # only a shop has it, but that is enough to leave it alone
        return Verdict(FINE)
    if {mine.lower(), *(r.lower() for r in possible)} <= SAME_CARD_STOCK:
        only = _stock_word(lists, card_id, code)
        if only not in possible:
            return Verdict(FINE, "stock")  # nobody can see it on the card, so there is nothing to ask
        return Verdict(FIX, "stock", ((code, only),), "the same card, and every list that marks short prints in this set has this")
    elif "Secret" in mine and any("Secret" in r for r in possible):
        topic = "secret"
    else:
        topic = "rarity"
    if len(targets) == 1:
        reason = _why_certain(lists, card_id, code, mine, possible[0])
        if reason:
            return Verdict(FIX, topic, targets, reason)
    return Verdict(ASK, topic, targets, "the list of this set has another rarity")


@functools.lru_cache(maxsize=4096)
def _version(code: str) -> Optional[Tuple[str, Tuple[str, int, str]]]:
    """``GAM-DEI002`` -> the version of the set (``DE``) and the place in it, which is the same in every language."""
    parts = _letters(code)
    if parts is None:
        return None
    form = next((v for v in sorted(VERSIONS, key=len, reverse=True) if v and parts[0].startswith(v) and region_of(f"X-{v}1") == region_of(code)), "")
    return form, (parts[0][len(form):], *parts[1:])


def _stock_word(lists: Lists, card_id: int, code: str) -> Optional[str]:
    """"Common" or a kind of short print: the one word on which two sources agree for this code and the English ones in its place.
    None if a list has another word, or only one source speaks. A list that marks no short print in the whole set says
    nothing, nor does TCGplayer, which never marks one."""
    mine = _version(code)
    says: Dict[Tuple[str, str], Set[str]] = {}  # the list of a source for one version of the set -> its words for this place
    marks: Set[Tuple[str, str]] = set()
    for other, item in lists.of(prefix_of(code)).items():
        version = _version(other)
        if mine is None or version is None:
            continue
        is_here = item["card_id"] == card_id and version[1] == mine[1] and (other == code or VERSIONS[version[0]] == "EN")
        for rarity in item["rarities"]:
            for source in sources_of(item, rarity) - {SHOP}:
                if rarity.lower() in SAME_CARD_STOCK - {"common"}:
                    marks.add((source, version[0]))
                if is_here:
                    says.setdefault((source, version[0]), set()).add(rarity)
    heard = {voice: words for voice, words in says.items() if voice in marks}
    every = set().union(*heard.values())
    return every.pop() if len(every) == 1 and len({source for source, _ in heard}) > 1 else None


def _why_certain(lists: Lists, card_id: int, code: str, mine: str, only: str) -> Optional[str]:
    """Why the only rarity that a code can have is the right one for a copy with another; None if a slip in the list is as
    likely as one of the owner."""
    if len(sources_of(lists.item(card_id, code) or {"rarities": {}}, only)) > 1:
        return "two sources have only this rarity"
    region, parts = region_of(code), _letters(code)
    if region != "EN" and parts and parts[0].startswith(region):
        english = f"{prefix_of(code)}-EN{code.partition('-')[2][len(region):]}"
        there = lists.item(card_id, english)
        if there and only in lists.possible(card_id, english) and mine not in lists.possible(card_id, english) and len(sources_of(there, only)) > 1:
            return "the list for this region has only this rarity, and the English code has it too"
    return None


def _judge_code(lists: Lists, card_id: int, code: str, rarity: str, languages: Set[str]) -> Verdict:
    """A code on no list. Old sets were printed with several codes per language, and the list of one of them can be missing.
    So in a set that shows a sign of that, a code that can be such a version is never corrected without a question, and
    one is asked only if a single other code is possible."""
    verdict, form = _closest_code(lists, card_id, code, rarity, languages), letters(code)
    if form not in VERSIONS or verdict.state not in (FIX, ASK) or not _is_old(lists, prefix_of(code)):
        return verdict
    if len({target for target, _ in verdict.targets}) != 1 or VERSIONS[form] not in {"EN", *languages}:
        return Verdict(UNKNOWN)
    return Verdict(ASK, f"version:{prefix_of(code)}", verdict.targets, "old sets can have a second code for one language, and the lists here may lack it")


def _is_old(lists: Lists, prefix: str) -> bool:
    """Any code of the set with one letter or none, from any source."""
    return any(form is not None and len(form) < 2 for form in map(letters, lists.of(prefix)))


def _closest_code(lists: Lists, card_id: int, code: str, rarity: str, languages: Set[str]) -> Verdict:
    """What a code on no list should be. Certain only if the list for the language is complete, no code of the set is written this way,
    and exactly one code there has the same card, number and rarity."""
    prefix, parts = prefix_of(code), _letters(code)
    codes = lists.of(prefix)
    if parts is None or not codes:
        return Verdict(UNKNOWN)
    letters, number, _ = parts
    every = {region for found in REGIONS.values() for region in found}
    regions = {region for language in languages for region in REGIONS.get(language, ())} or every
    same = sorted(c for c, item in codes.items() if item["card_id"] == card_id and item["region"] in regions
                  and (_letters(c) or ("",))[0] not in ASIAN and _on_list(item) and (_letters(c) or ("", -1, ""))[1] == number)
    found = rarities.find(rarity)
    if letters in VERSIONS and any((_letters(c) or ("?",))[0] == letters for c in codes):
        # The set has this version: another one is no correction, even if the list lacks this card.
        same = [c for c in same if VERSIONS.get(_letters(c)[0]) != VERSIONS[letters]]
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
    elif letters in OTHER_LETTERS:
        return Verdict(UNKNOWN)  # printed for another region, whose list is missing
    elif letters[:2] == region and not target.partition("-")[2].startswith(region):
        return Verdict(UNKNOWN)  # the list has it only in the old form; there may be a later printing
    elif len(languages) != 1:
        reason = "the copies are in several languages" if languages else "the language is not known"
    elif any((_letters(c) or ("",))[0] == letters for c in codes):
        reason = "other codes of this set are written this way"
    elif len(letters) < 2 and any(not c.partition("-")[2].startswith(region) for c, item in codes.items() if item["region"] == region):
        return Verdict(UNKNOWN)  # this set was also printed with codes in the old form
    elif not lists.complete(prefix, region) and not (len(letters) > 1 and _only_place(lists, card_id, target)):
        reason = "the list of this set is not complete"
    else:
        return Verdict(FIX, "code", tuple(targets), "the only code with this card, number, language and rarity; none of the set is written the old way")
    return Verdict(ASK, "code", tuple(targets), reason)


def _only_place(lists: Lists, card_id: int, code: str) -> bool:
    """Whether the complete English list has the card once, at the number that a regional code names."""
    prefix, region = prefix_of(code), region_of(code)
    number = code.partition("-")[2]
    mine = [c for c, item in lists.of(prefix).items() if item["card_id"] == card_id and item["region"] == "EN" and _on_list(item)]
    return region != "EN" and number.startswith(region) and mine == [f"{prefix}-EN{number[len(region):]}"] and lists.complete(prefix, "EN")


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
                language: str, is_import: bool = False, by_hand: bool = False) -> Verdict:
    """A value of a card in the local edits against both sources. What the owner typed stays. ``is_import``: it was in
    the database before local edits were kept apart, so it came with an earlier import; it goes if both sources
    contradict it. ``by_hand``: the history says that somebody typed it."""
    theirs = upstream.get(name)
    if by_hand or yugipedia is None or mine == theirs or theirs in (None, "", []) and name != "level":
        return Verdict(FINE)
    agreed = "both sources agree on another value"
    other = FIX if is_import else FINE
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
        return Verdict(other, "name", reason=agreed) if said and said.strip() == theirs.strip() != str(mine).strip() else Verdict(FINE)
    if name == "desc":
        same = language == "en" and norm_text(yugipedia.get("desc")) == norm_text(theirs) != norm_text(mine)
        return Verdict(other, "text", reason=agreed) if same else Verdict(FINE)
    if name == "typeline":
        def plain(types: Any) -> Set[str]:
            return {str(t).strip().lower() for t in types or []}
        return Verdict(other, "values", reason=agreed) if plain(yugipedia.get("types")) == plain(theirs) != plain(mine) else Verdict(FINE)
    if name in ("race", "attribute", "level", "atk", "def", "scale", "linkval") and name in yugipedia:
        def same_value(a: Any, b: Any) -> bool:
            return (a or 0) == (b or 0) if name == "level" else str(a).lower() == str(b).lower()
        if same_value(yugipedia[name], theirs) and not same_value(mine, theirs):
            return Verdict(other, "values", reason=agreed)
    return Verdict(FINE)
