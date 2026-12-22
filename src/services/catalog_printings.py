"""What each source says about every printing, by set code: ``data/catalog/``.

* ``printings/<PREFIX>.json``: per set code the card, region, rarities with their sources, first seen dates and
  status, number of artworks. Regional codes (``LOB-G001``, ``LCKC-DE001``) are here too. The card database
  itself only gets printings from the English lists, so ids and screens stay as they are.
* ``announced.json``: printings that are not released yet or not fully known. They are never part of the card
  database, so they cannot be collected, scanned or valued.
* ``review.json``: findings that were not applied, with what the owner decided.

The first two are derived and can be built again from the sources. The owner's decisions cannot: a damaged
``review.json`` stops the updates instead of being replaced.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from typing import Any, Container, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from src.core.file_locks import lock_for
from src.core.work_done import note_saved
from src.services import catalog_sets
from src.services.catalog_base import Texts
from src.services.yugipedia_sets import ENGLISH_REGIONS, Row
from src.services.sources import read_json, read_original, write_json

CATALOG_DIR = os.path.join("data", "catalog")
SCHEMA_VERSION = 1
CONFIRMED, ONE_SOURCE, CONFLICT = "confirmed", "one source", "conflict"
SAFE_PREFIX = re.compile(r"^[A-Z0-9]{1,12}$")


def card_key(name: Optional[str]) -> str:
    """Card names compared across sources: ``Purrely (card)`` is Purrely, quotes and case do not matter."""
    text = re.sub(r"\s*\((card|original|arkana|anime|tcg|ocg)\)$", "", (name or "").strip(), flags=re.I)
    return re.sub(r"[^\w]+", "", text.replace("’", "'").casefold())


class CardIndex:
    """Finds the card of a Yugipedia row: by a set code the catalog knows, else by an unambiguous name."""

    def __init__(self, cards: Iterable[Mapping[str, Any]]):
        by_code, by_name = defaultdict(set), defaultdict(set)
        self.names: Dict[int, str] = {}
        for card in cards:
            self.names[card["id"]] = card["name"]
            by_name[card_key(card["name"])].add(card["id"])
            for s in card.get("card_sets") or []:
                if s.get("set_code"):
                    by_code[s["set_code"].upper()].add(card["id"])
        self.by_code, self.by_name = by_code, by_name

    def find(self, code: Optional[str], name: str) -> Tuple[Optional[int], Optional[str]]:
        """(card id, problem). A code and a name that point to different cards are a problem, not a guess."""
        named = self.by_name.get(card_key(name)) or set()
        coded = self.by_code.get((code or "").upper()) or set()
        both = named & coded
        if len(both) == 1:
            return next(iter(both)), None
        if coded and named:
            return None, f"{code} belongs to another card in the catalog"
        if len(named) == 1:
            return next(iter(named)), None
        if named:
            return None, "several cards have this name"
        if len(coded) == 1 and code:
            return None, f"{code} has another card name in the catalog"
        return None, "card not in the catalog"


def _sources(ygo: Mapping[str, List[Dict[str, Any]]], rows: Iterable[Row], index: CardIndex,
             ) -> Dict[str, Dict[str, Any]]:
    codes: Dict[str, Dict[str, Any]] = {}

    def entry(code: str, region: str) -> Dict[str, Any]:
        return codes.setdefault(code, {"cards": set(), "problems": set(), "region": region, "rarities": {},
                                       "artworks": None, "released": None, "name": None})

    def add(item: Dict[str, Any], rarity: str, source: str, set_name: str) -> None:
        found = item["rarities"].setdefault(rarity, {"sources": set(), "sets": set()})
        found["sources"].add(source)
        found["sets"].add(set_name)

    for code, listed in ygo.items():
        for s in listed:
            item = entry(code, region_of(code))
            item["cards"].add(s["card_id"])
            item["name"] = index.names.get(s["card_id"])
            add(item, s["rarity"], "ygoprodeck", s["set_name"])
    arts: Dict[str, int] = defaultdict(int)
    for row in rows:
        if not row.code:
            continue
        item = entry(row.code, row.region)
        card_id, problem = index.find(row.code, row.card)
        if card_id is None:
            item["problems"].add(problem)
        else:
            item["cards"].add(card_id)
        item["name"] = item["name"] or row.card
        for rarity in row.rarities:
            add(item, rarity, "yugipedia", row.set)
        if row.released:
            item["released"] = min(filter(None, (item["released"], row.released)))
        arts[row.code] += bool(row.other_art)
        item["artworks"] = max(item["artworks"] or 0, row.arts or 0) or None
    for code, extra in arts.items():
        if extra and not codes[code]["artworks"]:
            codes[code]["artworks"] = 1 + extra
    return codes


OLD_REGIONS = {"G": "DE", "F": "FR", "I": "IT", "S": "SP", "P": "PT"}
OTHER_REGIONS = {"DE", "FR", "IT", "SP", "ES", "PT", "JP", "KR", "AE", "SC", "TC"}


def region_of(code: str) -> str:
    """The region a code itself names. Letters that are none belong to the English lists: IOC-SE1, TAMA-IN051, SDY-A024."""
    match = re.match(r"[A-Z0-9]+-(?:([A-Z]{2})|([GFISP])(?=\d))", code.upper())
    found = (match[1] or OLD_REGIONS[match[2]]) if match else "EN"
    return found if found in OTHER_REGIONS else "EN"


def build(ygo: Mapping[str, List[Dict[str, Any]]], rows: Iterable[Row], index: CardIndex,
          today: str) -> Dict[str, Dict[str, Any]]:
    """Per set code what the sources say together. ``ygo`` maps a code to ``{card_id, rarity, set_name}`` rows."""
    result = {}
    for code, item in _sources(ygo, rows, index).items():
        by_source = defaultdict(set)
        for rarity, found in item["rarities"].items():
            for source in found["sources"]:
                by_source[source].add(rarity)
        both = len(by_source) > 1
        rarities = {}
        for rarity, found in sorted(item["rarities"].items()):
            if len(found["sources"]) > 1:
                status = CONFIRMED
            else:
                # The other source knows this code but not this rarity.
                status = CONFLICT if both else ONE_SOURCE
            rarities[rarity] = {"status": status, "sources": {s: today for s in sorted(found["sources"])},
                                "sets": sorted(found["sets"])}
        result[code] = {
            "card_id": next(iter(item["cards"])) if len(item["cards"]) == 1 else None,
            "name": item["name"], "region": item["region"], "rarities": rarities,
            "artworks": item["artworks"], "released": item["released"],
            "problems": sorted(item["problems"]) + (["several cards share this code"] if len(item["cards"]) > 1 else []),
        }
    return result


class Known:
    """What the sources say per set code of the English lists, as text until it is asked for."""

    def __init__(self) -> None:
        self.texts = Texts()
        self.at: Dict[str, int] = {}

    def add(self, codes: Mapping[str, Mapping[str, Any]], wanted: Container[str] = ()) -> None:
        for code, item in codes.items():
            if item["region"] in ENGLISH_REGIONS or code in wanted:
                self.at[code] = len(self.texts)
                self.texts.append(item)

    def get(self, code: str) -> Optional[Dict[str, Any]]:
        return self.texts[self.at[code]] if code in self.at else None

    def items(self) -> Iterator[Tuple[str, Dict[str, Any]]]:
        return ((code, self.texts[number]) for code, number in self.at.items())


class PrintingStore:
    def __init__(self, directory: Optional[str] = None):
        self._directory = directory
        self._doubts: Tuple[Any, Dict[str, Dict[str, Any]]] = (None, {})

    @property
    def directory(self) -> str:
        return self._directory or CATALOG_DIR

    def path(self, name: str) -> str:
        return os.path.join(self.directory, f"{name}.json")

    def prefix_path(self, prefix: str) -> str:
        if not SAFE_PREFIX.match(prefix):
            raise ValueError("Invalid set code")
        return self.path(os.path.join("printings", prefix))

    def lookup(self, code: str) -> Optional[Dict[str, Any]]:
        """What the sources say about one set code, of any region."""
        code = (code or "").strip().upper()
        try:
            data = read_json(self.prefix_path(catalog_sets.prefix_of(code)))
        except ValueError:
            return None
        found = ((data or {}).get("codes") or {}).get(code)
        return {"code": code, **found} if found else None

    def prefix(self, prefix: str) -> Dict[str, Dict[str, Any]]:
        """What the sources say about every code of the sets with this prefix, in all regions."""
        if not SAFE_PREFIX.match(prefix):
            return {}
        return (read_json(self.prefix_path(prefix)) or {}).get("codes") or {}

    def save(self, codes: Mapping[str, Mapping[str, Any]]) -> int:
        """Merge what is known about whole sets: a code or source that is no longer listed stays, first-seen dates are kept. Returns the
        number of files written."""
        grouped: Dict[str, Dict[str, Any]] = defaultdict(dict)
        for code, value in codes.items():
            prefix = catalog_sets.prefix_of(code)
            if SAFE_PREFIX.match(prefix):
                grouped[prefix][code] = value
        written = 0
        for prefix, new in grouped.items():
            path = self.prefix_path(prefix)
            with lock_for(path):
                stored = (read_json(path) or {}).get("codes") or {}
                merged = dict(stored)
                for code, value in new.items():
                    old = (stored.get(code) or {}).get("rarities") or {}
                    rarities = dict(old)
                    for rarity, found in value["rarities"].items():
                        seen = (old.get(rarity) or {}).get("sources") or {}
                        rarities[rarity] = {**found, "sources": {s: seen.get(s, d) for s, d in found["sources"].items()}}
                    merged[code] = {**value, "rarities": rarities}
                if merged != stored:
                    write_json(path, {"schema_version": SCHEMA_VERSION, "codes": merged}, compact=True)
                    written += 1
        return written

    # announced and review -------------------------------------------------

    def announced(self) -> List[Dict[str, Any]]:
        return (read_json(self.path("announced")) or {}).get("printings") or []

    def save_announced(self, printings: List[Dict[str, Any]]) -> None:
        with lock_for(self.path("announced")):
            write_json(self.path("announced"), {"schema_version": SCHEMA_VERSION, "printings": printings})

    def doubts(self) -> Dict[str, Dict[str, Any]]:
        """Codes whose rarities are possibly not all known. Scanner and import ask there instead of assuming.
        Kept until the file changes, because it is asked for every row; callers only read it."""
        try:
            state = os.stat(self.path("doubts"))
        except FileNotFoundError:
            return {}
        version = (self.path("doubts"), state.st_mtime_ns, state.st_size, state.st_ino)
        kept, found = self._doubts
        if kept == version:
            return found
        found = {}
        for language, codes in ((read_json(self.path("doubts")) or {}).get("languages") or {}).items():
            for code, doubt in codes.items():
                found.setdefault(code, {"code": code, **doubt, "languages": []})["languages"].append(language)
        self._doubts = (version, found)
        return found

    def save_doubts(self, language: str, doubts: Mapping[str, Mapping[str, Any]]) -> None:
        with lock_for(self.path("doubts")):
            known = (read_json(self.path("doubts")) or {}).get("languages") or {}
            write_json(self.path("doubts"), {"schema_version": SCHEMA_VERSION, "languages": {**known, language: doubts}})

    def left_out(self) -> List[Dict[str, Any]]:
        """What the sources have and the catalog did not take over, with the reason (``why``), once for all languages. They
        are no questions: they come by themselves, or the owner has decided already."""
        found: Dict[Any, Dict[str, Any]] = {}
        languages = (read_json(self.path("left_out")) or {}).get("languages") or {}
        for language in sorted(languages, key=lambda one: (one != "en", one)):  # the English name, if there is one
            for item in languages[language]:
                why = item.get("why", "no_rarity")  # a file from before there were other reasons
                which = (language, item["field"]) if why == "own_change" else (item["set_code"], item["rarity"])
                found.setdefault((why, item["card_id"], *which), {**item, "why": why})
        for item in self.announced():
            found.setdefault(("announced", item["card_id"], item["set_code"], item["rarity"]), {**item, "why": "announced"})
        return sorted(found.values(), key=lambda item: (item["name"], item.get("set_code") or "", item.get("rarity") or item.get("field") or ""))

    def save_left_out(self, language: str, items: Sequence[Mapping[str, Any]]) -> None:
        with lock_for(self.path("left_out")):
            known = (read_json(self.path("left_out")) or {}).get("languages") or {}
            if known.get(language, []) != items:
                write_json(self.path("left_out"), {"schema_version": SCHEMA_VERSION, "languages": {**known, language: items}})

    def review(self) -> Dict[str, Any]:
        data = read_original(self.path("review")) or {}
        return {"items": data.get("items") or [], "decided": data.get("decided") or {}}

    def save_review(self, language: str, items: List[Dict[str, Any]]) -> int:
        """Replace the open items of a language; what the owner decided stays decided."""
        with lock_for(self.path("review")):
            data = self.review()
            seen = {i["id"]: i.get("seen") for i in data["items"]}
            others = [i for i in data["items"] if i["language"] != language]
            fresh = [{**i, "seen": seen.get(i["id"]) or i["seen"]} for i in items
                     if i["id"] not in data["decided"] and i["group"] not in data["decided"]]
            write_json(self.path("review"), {"schema_version": SCHEMA_VERSION, "items": others + fresh,
                                             "decided": data["decided"]})
            return len(fresh)

    def decide(self, ids: Iterable[str], decision: Optional[str], when: str) -> List[Dict[str, Any]]:
        """Take items off the list (``decision`` applied or dismissed). An id may also be that of a group: the same
        question in several languages."""
        wanted = set(ids)
        with lock_for(self.path("review")):
            data = self.review()
            gone = [i for i in data["items"] if i["id"] in wanted or i.get("group") in wanted]
            for key in {i["id"] for i in gone} | {i["group"] for i in gone if i.get("group") in wanted}:
                data["decided"][key] = {"decision": decision, "at": when}
            write_json(self.path("review"), {"schema_version": SCHEMA_VERSION,
                                             "items": [i for i in data["items"] if i not in gone],
                                             "decided": data["decided"]})
            note_saved()
        return gone

    def take_back(self, keys: Iterable[str], items: Sequence[Mapping[str, Any]]) -> None:
        """Forget decisions and put their questions back on the list."""
        with lock_for(self.path("review")):
            data, keys = self.review(), set(keys)
            there = {i["id"] for i in data["items"]}
            write_json(self.path("review"), {"schema_version": SCHEMA_VERSION,
                                             "items": data["items"] + [i for i in items if i["id"] not in there],
                                             "decided": {k: v for k, v in data["decided"].items() if k not in keys}})

    def record_decisions(self, decisions: Mapping[str, Mapping[str, Any]], when: str) -> None:
        """What the owner decided about existing entries (``catalog_repair``). An undone correction stays undone."""
        with lock_for(self.path("review")):
            data = self.review()
            data["decided"].update({key: {**value, "at": when} for key, value in decisions.items()})
            write_json(self.path("review"), {"schema_version": SCHEMA_VERSION, **data})
            note_saved()  # whatever fails after this, the decision counts
