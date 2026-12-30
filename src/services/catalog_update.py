"""Reviewed catalog update (#632): Yugipedia and YGOPRODeck compared with the catalog, applied selectively.

Replaces the blind "Update card database" refresh. One run:

1. fetches YGOPRODeck's card list per language into a staging cache (the catalog files are not touched);
2. fetches the TCG cards from Yugipedia with Semantic MediaWiki ``ask`` queries, 500 cards per request,
   paged by passcode (about 30 requests for the whole TCG; cached and resumable);
3. compares, per card and field, the current catalog (overlay applied) with both sources and writes a
   dry-run report (``data/catalog_update/report.json``);
4. applies the items the owner selects (all, per category or per item) through the catalog's audited
   edit functions, so every change is in the history, undoable, and kept in the overlay.

Field rules (conservative, see ``docs/Catalog.md``):

* Yugipedia is preferred for names and stats (attribute, level/rank, ATK, DEF, link rating, scale,
  type/property, archetype). A YGOPRODeck change that Yugipedia does not confirm is **not** proposed; it
  is listed as a conflict instead.
* Card text: YGOPRODeck's text (it keeps the formatting) is proposed only when Yugipedia's text says
  the same after markup is removed.
* Fields with a local edit (overlay) are never proposed.
* New cards and printings come from YGOPRODeck (ids, images, set codes); a new card is only proposed
  when Yugipedia lists it as released in the TCG (#631). Unreleased ones are reported and skipped.
* Suspicious values are flagged and not selected by default: ``DEF None -> 0`` and similar.
"""

from __future__ import annotations

import contextlib
import gzip
import html
import json
import logging
import os
import re
import tempfile
import zlib
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from src.core import rarities
from src.core.file_locks import lock_for
from src.core.process_lock import LockTimeout, catalog_lock_file
from src.services.offload import turn
from src.services.sources import read_or_put_aside, write_atomic

logger = logging.getLogger(__name__)

LANGUAGES = ("en", "de", "fr", "it", "pt")
CACHE_DIR = os.path.join("data", "catalog_update")
YGOPRODECK_API = "https://db.ygoprodeck.com/api/v7/cardinfo.php"
YUGIPEDIA_API = "https://yugipedia.com/api.php"
PAGE_SIZE = 500
YP_NAME_PROPS = {"en": "English name", "de": "German name", "fr": "French name", "it": "Italian name",
                 "pt": "Portuguese name"}
YP_PRINTOUTS = ["Password", "English name", "Card type", "Attribute", "Level", "Rank", "Link Rating",
                "Pendulum Scale", "ATK string", "DEF string", "Link Arrows", "Archseries", "Types", "Lore",
                "German name", "French name", "Italian name", "Portuguese name", "TCG status", "Property"]
STAT_FIELDS = ("attribute", "level", "atk", "def", "linkval", "scale", "race", "archetype")
UNRELEASED_STATUSES = {"not yet released", "unreleased", "illegal"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json(path: str, data: Any) -> None:
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    with lock_for(path):
        fd, temp = tempfile.mkstemp(prefix=".tmp.", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            os.chmod(temp, 0o644)
            os.replace(temp, path)
        except BaseException:
            if os.path.exists(temp):
                os.remove(temp)
            raise


def _read_json(path: str) -> Optional[Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


KEEP_APPLIED = 50  # applies in ``applied.json``; each older one is in a file of its own
WAIT_FOR_BACKUP = 120.0  # seconds: a backup copies all files that belong together


# --------------------------------------------------------------------------- Yugipedia records


def strip_markup(text: str) -> str:
    """Wiki text -> plain text: ``[[a|b]]`` -> b, ``[[a]]`` -> a, ``<br />`` -> newline, no ''/'''."""
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text or "")
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("'''", "").replace("''", "")
    return html.unescape(text)


def norm_text(text: Optional[str]) -> str:
    """For comparing card texts: letters and digits only, lower case (quotes, bullets, spacing differ)."""
    return re.sub(r"[^0-9a-z]", "", strip_markup(text or "").lower())


def _first(values: Sequence[Any]) -> Any:
    if not values:
        return None
    value = values[0]
    return value.get("fulltext") if isinstance(value, dict) else value


def _all(values: Sequence[Any]) -> List[str]:
    return [v.get("fulltext") if isinstance(v, dict) else str(v) for v in values or []]


def _stat(value: Any) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    return int(text) if re.fullmatch(r"-?\d+", text) else None  # "?" -> unknown (None)


def yugipedia_record(title: str, printouts: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """One SMW result -> the catalog's field names. None without a usable passcode."""
    password = _first(printouts.get("Password"))
    if not password or not str(password).isdigit():
        return None
    card_type = _first(printouts.get("Card type")) or ""
    record: Dict[str, Any] = {"id": int(password), "page": title,
                              "names": {lang: html.unescape(str(_first(printouts.get(prop)))) if printouts.get(prop) else None
                                        for lang, prop in YP_NAME_PROPS.items()},
                              "desc": _first(printouts.get("Lore")) or "",
                              "status": (_first(printouts.get("TCG status")) or "").strip(),
                              "archetypes": _all(printouts.get("Archseries"))}
    if card_type == "Monster Card":
        types = strip_markup(_first(printouts.get("Types")) or "")
        link = _first(printouts.get("Link Rating"))
        record.update({
            "kind": "monster",
            "attribute": (_first(printouts.get("Attribute")) or "").upper() or None,
            "level": _first(printouts.get("Level")) or _first(printouts.get("Rank")),
            "linkval": link,
            "atk": _stat(_first(printouts.get("ATK string"))),
            "def": None if link else _stat(_first(printouts.get("DEF string"))),
            "atk_unknown": _first(printouts.get("ATK string")) == "?",
            "def_unknown": _first(printouts.get("DEF string")) == "?",
            "scale": _first(printouts.get("Pendulum Scale")),
            "race": types.split("/")[0].strip() or None,
            "types": [t.strip() for t in types.split("/") if t.strip()],
            "link": bool(link),
        })
    elif card_type in ("Spell Card", "Trap Card"):
        prop = _first(printouts.get("Property")) or ""
        race = re.sub(r"\s+(Spell|Trap) Card$", "", prop).strip() or None
        record.update({"kind": "spell" if card_type == "Spell Card" else "trap", "attribute": None, "level": None,
                       "linkval": None, "atk": None, "def": None, "scale": None, "race": race, "link": False})
    else:
        record["kind"] = "other"
    return record


def is_released(record: Optional[Mapping[str, Any]]) -> Optional[bool]:
    """TCG release by Yugipedia's TCG status (#631 hook). None: unknown (not on Yugipedia)."""
    if not record:
        return None
    status = (record.get("status") or "").lower()
    return bool(status) and status not in UNRELEASED_STATUSES


class YugipediaCatalog:
    """All TCG cards from Yugipedia, 500 per ``ask`` request, paged by passcode, cached and resumable."""

    def __init__(self, fetcher, cache_path: Optional[str] = None):
        self.fetcher = fetcher
        self.cache_path = cache_path or os.path.join(CACHE_DIR, "yugipedia_cards.json")
        self.data = _read_json(self.cache_path) or {"cards": {}, "cursor": "", "done": False}
        self.requests = 0

    @property
    def cards(self) -> Dict[int, Dict[str, Any]]:
        return {int(k): v for k, v in self.data["cards"].items()}

    async def fetch(self, budget: Optional[int] = None, refresh: bool = False) -> bool:
        """Fetch pages until done or the request budget is used. Returns whether the list is complete."""
        if refresh:
            self.data = {"cards": {}, "cursor": "", "done": False}
        while not self.data.get("done"):
            if budget is not None and self.requests >= budget:
                return False
            cursor = self.data.get("cursor") or ""
            condition = "[[Medium::TCG]][[Password::+]]" + (f"[[Password::>{cursor}]]" if cursor else "")
            query = "|".join([condition] + [f"?{p}" for p in YP_PRINTOUTS] +
                             [f"limit={PAGE_SIZE}", "sort=Password", "order=asc"])
            self.requests += 1
            response = await self.fetcher.get(YUGIPEDIA_API, {"action": "ask", "query": query, "format": "json",
                                                              "maxlag": "5"}, max_bytes=40 * 1024 * 1024)
            if response.status != 200:
                raise RuntimeError(f"Yugipedia answered {response.status}")
            body = json.loads(response.body)
            if "error" in body:
                raise RuntimeError(f"Yugipedia: {body['error'].get('info') or body['error']}")
            results = (body.get("query") or {}).get("results") or {}
            last = cursor
            for title, item in results.items():
                password = _first(item.get("printouts", {}).get("Password"))
                record = yugipedia_record(title, item.get("printouts") or {})
                if password:
                    last = max(last, str(password))
                if record:
                    # Several pages can carry one passcode (anime, video games): the TCG card page wins,
                    # which is the one without a parenthesised suffix.
                    known = self.data["cards"].get(str(record["id"]))
                    if not known or "(" in known.get("page", "") and "(" not in title:
                        self.data["cards"][str(record["id"])] = record
            # The ">" condition can skip equal passcodes; a short page or no progress means done.
            self.data["cursor"] = last
            self.data["done"] = len(results) < PAGE_SIZE or last == cursor
            self.data["fetched_at"] = _now()
            _write_json(self.cache_path, self.data)
        return True


# --------------------------------------------------------------------------- Yugipedia printings

NOT_ARCHETYPES = {"signature move", "recolored counterpart", "cosmic synchro monster"}
# Yugipedia groupings that are not archetypes: "Zombie counterpart", "... support", "... (series)" (#637).
NOT_ARCHETYPE_SUFFIXES = (" counterpart", " support", "(series)")
SET_DATE_PROPS = ["English release date", "Worldwide English release date", "North American English release date",
                  "European English release date", "English (EN) release date", "Oceanic English release date"]
CODE_PREFIX_RE = re.compile(r"^([A-Za-z0-9]+-[A-Za-z]{0,2})(?=[A-Za-z]?\d)")
SET_LIST_RE = re.compile(r"^Set Card Lists:(?P<set>.+) \(TCG-(?P<region>[A-Z]+)\)")
PATTERNS_PER_QUERY = 2  # Yugipedia refuses larger wildcard disjunctions (query size limit)
NAMES_PER_QUERY = 10


def normalize_rarity(rarity: Optional[str]) -> Optional[str]:
    """Canonical rarity name, or None for an unknown one ("2", "New", ...)."""
    known = rarities.find(rarity)
    return known.name if known else None


def code_pattern(code: str) -> Optional[str]:
    match = CODE_PREFIX_RE.match((code or "").strip())
    return match.group(1).upper() if match else None


def _date(value: Any) -> Optional[str]:
    """SMW date printout -> ``YYYY-MM-DD``."""
    if isinstance(value, dict):
        raw = value.get("raw") or ""
        parts = raw.split("/")
        if len(parts) >= 4 and parts[0] == "1":
            try:
                return f"{int(parts[1]):04d}-{int(parts[2]):02d}-{int(parts[3]):02d}"
            except ValueError:
                return None
        stamp = value.get("timestamp")
        if stamp:
            return datetime.fromtimestamp(int(stamp), timezone.utc).date().isoformat()
    return None


class YugipediaPrintings:
    """TCG printings (set code -> rarities and set) from Yugipedia's set card lists, and the English release
    date of those sets. Only the set code prefixes a report needs are asked (``[[Card number::~LOB-EN*]]``),
    several per request; cached per prefix and per set."""

    def __init__(self, fetcher, cache_path: Optional[str] = None):
        self.fetcher = fetcher
        self.cache_path = cache_path or os.path.join(CACHE_DIR, "yugipedia_printings.json")
        self.data = _read_json(self.cache_path) or {}
        for key in ("patterns", "codes", "sets"):
            self.data.setdefault(key, {})
        self.requests = 0
        self.fallback_dates: Dict[str, Optional[str]] = {}  # set prefix -> date (the app's YGOPRODeck set list)

    def load_fallback_dates(self, sets_file: str) -> None:
        data = _read_json(sets_file) or {}
        if isinstance(data, dict):
            self.fallback_dates = {k.upper(): (v or {}).get("date") for k, v in data.items() if isinstance(v, dict)}

    async def _ask(self, query: str) -> Dict[str, Any]:
        self.requests += 1
        response = await self.fetcher.get(YUGIPEDIA_API, {"action": "ask", "query": query, "format": "json",
                                                          "maxlag": "5"}, max_bytes=40 * 1024 * 1024)
        if response.status != 200:
            raise RuntimeError(f"Yugipedia answered {response.status}")
        body = json.loads(response.body)
        if "error" in body:
            raise RuntimeError(f"Yugipedia: {body['error'].get('info') or body['error']}")
        return (body.get("query") or {}).get("results") or {}

    async def fetch(self, codes: Iterable[str], budget: Optional[int] = None) -> bool:
        """Fetch what ``codes`` need. Returns whether everything needed is cached."""
        codes = list(codes)
        need: Dict[str, int] = {}
        for p in (code_pattern(c) for c in codes):
            if p and p not in self.data["patterns"]:
                need[p] = need.get(p, 0) + 1
        patterns = sorted(need, key=lambda p: (-need[p], p))  # most needed first: a small budget checks most
        # One request stays for the set release dates.
        pattern_budget = None if budget is None else budget - 1
        complete = True
        for start in range(0, len(patterns), PATTERNS_PER_QUERY):
            group = patterns[start:start + PATTERNS_PER_QUERY]
            condition = " OR ".join(f"[[Card number::~{p}*]]" for p in group)
            offset = 0
            rows_seen: List[Tuple[str, Dict[str, Any]]] = []
            while True:
                if pattern_budget is not None and self.requests >= pattern_budget:
                    complete = False
                    break
                rows = await self._ask(f"{condition}|?Card number|?Rarity|limit={PAGE_SIZE}|offset={offset}"
                                       "|sort=Card number")
                rows_seen.extend(rows.items())
                if len(rows) < PAGE_SIZE:
                    break
                offset += PAGE_SIZE
            if not complete:
                break  # a prefix is only recorded when all its pages were read
            for title, item in rows_seen:
                match = SET_LIST_RE.match(title)
                code = _first((item.get("printouts") or {}).get("Card number"))
                if not match or not code:
                    continue
                entry = self.data["codes"].setdefault(str(code).upper(), [])
                entry.append({"set": match.group("set"), "rarities": _all(item["printouts"].get("Rarity"))})
            for p in group:
                self.data["patterns"][p] = _now()
            _write_json(self.cache_path, self.data)
        sets = sorted({e["set"] for c in codes for e in self.data["codes"].get(str(c).upper(), [])}
                      - set(self.data["sets"]))
        for start in range(0, len(sets), NAMES_PER_QUERY):
            if budget is not None and self.requests >= budget:
                _write_json(self.cache_path, self.data)
                return False
            group = sets[start:start + NAMES_PER_QUERY]
            rows = await self._ask(" OR ".join(f"[[{name}]]" for name in group) + "|"
                                   + "|".join(f"?{p}" for p in SET_DATE_PROPS) + f"|limit={PAGE_SIZE}")
            for title, item in rows.items():
                dates = [d for p in SET_DATE_PROPS for d in (_date(v) for v in (item.get("printouts") or {}).get(p) or [])
                         if d]
                self.data["sets"][title] = min(dates) if dates else None
            for name in group:
                self.data["sets"].setdefault(name, None)  # asked; no date (or another page title)
            _write_json(self.cache_path, self.data)
        _write_json(self.cache_path, self.data)
        return complete

    def lookup(self, code: str) -> List[Dict[str, Any]]:
        """[{set, rarities, date}] for a set code; [] when Yugipedia does not list it."""
        return [{**e, "date": self.data["sets"].get(e["set"])} for e in self.data["codes"].get(str(code).upper(), [])]

    def asked(self, code: str) -> bool:
        return code_pattern(code) in self.data["patterns"]


def check_printing(code: str, rarity: Optional[str], printings: Optional["YugipediaPrintings"],
                   today: str) -> Tuple[str, Optional[str], Optional[str]]:
    """(status, reason, canonical rarity). status: ok, review, unknown_rarity, unreleased."""
    canonical = normalize_rarity(rarity)
    if canonical is None:
        return "unknown_rarity", f"unknown rarity {rarity!r}", None
    if printings is None or not printings.asked(code):
        return "review", "not checked against Yugipedia", canonical
    rows = [r for r in printings.lookup(code) if canonical.lower() in {x.lower() for x in r["rarities"]}]
    if not rows:
        listed = sorted({x for r in printings.lookup(code) for x in r["rarities"]})
        return "review", ("Yugipedia lists " + ", ".join(listed) if listed
                          else "Yugipedia does not list this set code"), canonical
    dates = sorted(r["date"] for r in rows if r.get("date"))
    if not dates and printings.fallback_dates.get(code.split("-")[0].upper()):
        dates = [printings.fallback_dates[code.split("-")[0].upper()]]
    if not dates:
        return "review", "release date unknown", canonical
    if dates[0] > today:
        return "unreleased", f"released {dates[0]}", canonical
    return "ok", None, canonical


def candidate_codes(current: Mapping[str, Sequence[Any]], ygo: Mapping[str, Sequence[Any]]) -> List[str]:
    """Set codes of printings (and new cards) a report could propose: what the Yugipedia printing check needs."""
    codes = set()
    for language, cards in ygo.items():
        now = {c.id: c for c in current.get(language) or []}
        for card in cards:
            old = now.get(card.id)
            have = {(s.set_code, (s.set_rarity or "").lower()) for s in old.card_sets} if old else set()
            codes.update(s.set_code for s in card.card_sets
                         if s.set_code and (s.set_code, (s.set_rarity or "").lower()) not in have)
    return sorted(codes)


# --------------------------------------------------------------------------- YGOPRODeck staging


class YgoprodeckStaging:
    """YGOPRODeck's card list per language, kept apart from the catalog files."""

    def __init__(self, fetcher, cache_dir: Optional[str] = None):
        self.fetcher = fetcher
        self.cache_dir = cache_dir or CACHE_DIR
        self.requests = 0

    def path(self, language: str) -> str:
        return os.path.join(self.cache_dir, f"ygoprodeck_{language}.json")

    async def fetch(self, language: str, refresh: bool = False, budget: Optional[int] = None) -> Optional[List[Any]]:
        from src.services.ygo_api import parse_cards_data

        cached = _read_json(self.path(language))
        if cached is None or refresh:
            if budget is not None and self.requests >= budget:
                return None
            self.requests += 1
            params = {} if language == "en" else {"language": language}
            response = await self.fetcher.get(YGOPRODECK_API, params, max_bytes=120 * 1024 * 1024)
            if response.status != 200:
                raise RuntimeError(f"YGOPRODeck answered {response.status}")
            cached = {"fetched_at": _now(), "data": json.loads(response.body).get("data") or []}
            _write_json(self.path(language), cached)
        return prepare_cards(parse_cards_data(cached.get("data") or []))


def prepare_cards(cards: List[Any]) -> List[Any]:
    """Like the old refresh: cards without printings are skipped; printings get the card's first image
    and the stable variant id, so a printing added here is the one a later download brings."""
    from src.core.utils import generate_variant_id

    kept = []
    for card in cards:
        if not card.card_sets:
            continue
        default_image = card.card_images[0].id if card.card_images else None
        for s in card.card_sets:
            if s.image_id is None:
                s.image_id = default_image
            s.variant_id = generate_variant_id(card.id, s.set_code, s.set_rarity, s.image_id, s.set_name)
        kept.append(card)
    return kept


# --------------------------------------------------------------------------- the diff


def _value(card: Any, field: str) -> Any:
    return getattr(card, "def_" if field == "def" else field, None)


def _eq(field: str, a: Any, b: Any) -> bool:
    a = None if a == "" else a
    b = None if b == "" else b
    if field == "level" and a in (None, 0) and b in (None, 0):
        return True  # level-less monsters (Link, Ultimaya Tzolkin): stored as 0 or None
    if field in ("desc",):
        return norm_text(a) == norm_text(b)
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().lower() == b.strip().lower()
    return a == b


def _no_value(field: str, a: Any, b: Any, yp: Mapping[str, Any]) -> bool:
    """None and 0 both mean "no such value" for a Link monster's DEF/Level and a Spell/Trap's stats."""
    applies = field in ("level", "def") and yp.get("link") or field in ("atk", "def", "level") and yp.get("kind") in ("spell", "trap")
    return bool(applies) and a in (None, 0) and b in (None, 0)


def archetype_review(value: Optional[str], yp: Mapping[str, Any]) -> Optional[str]:
    """Why an archetype Yugipedia lists is not preselected: it is a series or a pseudo-archetype there."""
    if not value:
        return None
    key = _archetype_key(value)
    exact = [a for a in yp.get("archetypes") or [] if _archetype_key(a) == key]
    if key in NOT_ARCHETYPES or key.endswith(NOT_ARCHETYPE_SUFFIXES) or not exact \
            or all(a.strip().lower().endswith(NOT_ARCHETYPE_SUFFIXES) for a in exact):
        return "Yugipedia lists it as a series or grouping, not an archetype"
    return None


def _archetype_key(name: str) -> str:
    return re.sub(r"\s*\((archetype|series)\)$", "", name.strip()).lower()


def _proposed(field: str, current: Any, ygo: Any, yp: Mapping[str, Any]) -> Tuple[Any, str]:
    """(value Yugipedia supports, how) for one stat field; ``(current, "")`` when no change is supported."""
    if field == "archetype":
        # Yugipedia's "Archseries" lists every naming series a card belongs to (also "Recolored
        # counterpart" and the like), so it only confirms: YGOPRODeck's value is proposed when Yugipedia
        # lists it; Yugipedia alone never sets an archetype.
        archetypes = {_archetype_key(a) for a in yp.get("archetypes") or []}
        if ygo and _archetype_key(ygo) in archetypes:
            return ygo, "ygoprodeck, listed by yugipedia"
        return current, ""
    if field not in yp:
        return current, ""
    if yp.get(field) is None and _no_value(field, current, None, yp):
        return current, ""  # no such value: None and 0 are the same here (the catalog keeps its convention)
    if field == "atk" and yp.get("atk_unknown") or field == "def" and yp.get("def_unknown"):
        return current, ""  # "?" on Yugipedia; the catalog's convention is kept
    return yp[field], "yugipedia"


def build_report(current: Mapping[str, Sequence[Any]], ygo: Mapping[str, Sequence[Any]],
                 yp_cards: Mapping[int, Mapping[str, Any]], overlay_doc: Optional[Mapping[str, Any]] = None,
                 released_only: bool = True, printings: Optional[YugipediaPrintings] = None,
                 today: Optional[str] = None) -> Dict[str, Any]:
    """The dry-run report: one item per proposed change, with both sources' values and flags."""
    items: List[Dict[str, Any]] = []
    today = today or datetime.now(timezone.utc).date().isoformat()
    info = {"conflicts": [], "unreleased_skipped": [], "local_edit_kept": 0, "not_on_yugipedia": 0,
            "local_disagrees": [], "not_importable": []}

    def not_importable(language: str, card_id: int, name: str, code: str, rarity: Optional[str]) -> None:
        # Never importable: a rarity the app does not know ("New", "2", typos the mapping cannot fix) (#638).
        info["not_importable"].append({"language": language, "card_id": card_id, "name": name, "set_code": code,
                                       "rarity": rarity, "reason": "Not importable: unknown rarity"})

    def local_disagrees(language: str, card_id: int, name: str, field: str, value: Any, yp_value: Any) -> None:
        # A local edit is never overwritten; listed when Yugipedia says otherwise (e.g. an edit that came
        # from an earlier blind refresh), so it can be reviewed and forgotten by hand.
        info["local_disagrees"].append({"language": language, "card_id": card_id, "name": name, "field": field,
                                        "local": value, "yugipedia": yp_value})
    languages = overlay_doc.get("languages", {}) if overlay_doc else {}

    def add(category: str, language: str, card_id: int, name: str, **extra: Any) -> None:
        item = {"id": f"{category}:{language}:{card_id}" + (f":{extra['field']}" if "field" in extra else "")
                + (f":{extra['set_code']}:{extra['rarity']}" if category == "new_printing" else ""),
                "category": category, "language": language, "card_id": card_id, "name": name, **extra}
        if not item.get("suspicious") and item.get("agree") is False:
            item["review"] = "sources disagree: Yugipedia differs from YGOPRODeck"
        item.setdefault("selected", not (item.get("suspicious") or item.get("review")))
        items.append(item)

    for language in languages_in(current, ygo):
        edited = {int(cid): set((entry.get("fields") or {}).keys())
                  for cid, entry in ((languages.get(language) or {}).get("cards") or {}).items()}
        now = {c.id: c for c in current.get(language) or []}
        from src.services.catalog_duplicates import duplicate_ids

        dups = set(duplicate_ids(current.get(language) or []))  # #641: never proposed until merged
        if dups:
            info.setdefault("duplicates", {})[language] = sorted(dups)
        fresh = {c.id: c for c in ygo.get(language) or []}
        for card_id, new in sorted(fresh.items()):
            if card_id in dups:
                continue
            yp = yp_cards.get(card_id)
            old = now.get(card_id)
            if old is None:
                released = is_released(yp)
                if released_only and not released:
                    info["unreleased_skipped"].append({"language": language, "card_id": card_id, "name": new.name,
                                                       "reason": "not on Yugipedia" if yp is None
                                                       else f"Yugipedia TCG status: {yp.get('status') or 'none'}"})
                    continue
                keep, unreleased = [], []
                for s in new.card_sets:
                    status, reason, canonical = check_printing(s.set_code, s.set_rarity, printings, today)
                    if status == "ok":
                        keep.append([s.set_code, s.set_rarity])
                    elif status == "unknown_rarity":
                        not_importable(language, card_id, new.name, s.set_code, s.set_rarity)
                    elif status == "unreleased":
                        unreleased.append(f"{s.set_code} ({reason})")
                if not keep and unreleased and released_only:
                    info["unreleased_skipped"].append({"language": language, "card_id": card_id, "name": new.name,
                                                       "reason": "printings not released yet: " + ", ".join(unreleased[:3])})
                    continue
                add("new_card", language, card_id, new.name, printings=len(keep), keep_printings=keep,
                    rarity_name=", ".join(sorted({normalize_rarity(r) or r for _, r in keep})),
                    **({} if keep else {"review": "no printing confirmed by Yugipedia"}))
                continue
            local = edited.get(card_id, set())
            # names: per language from Yugipedia
            yp_name = (yp or {}).get("names", {}).get(language) if yp else None
            if "name" in local:
                info["local_edit_kept"] += 1
                if yp_name and old.name.strip() != yp_name.strip():
                    local_disagrees(language, card_id, old.name, "name", old.name, yp_name)
            elif yp_name and old.name.strip() != yp_name.strip():
                add("rename", language, card_id, old.name, field="name", current=old.name, proposed=yp_name,
                    ygoprodeck=new.name, yugipedia=yp_name, agree=new.name.strip() == yp_name.strip())
            elif yp_name and old.name.strip() != new.name.strip():
                info["conflicts"].append({"language": language, "card_id": card_id, "name": old.name, "field": "name",
                                          "current": old.name, "ygoprodeck": new.name, "yugipedia": yp_name,
                                          "reason": "YGOPRODeck renamed it; Yugipedia keeps the current name"})
            elif not yp_name and old.name.strip() != new.name.strip():
                info["conflicts"].append({"language": language, "card_id": card_id, "field": "name",
                                          "current": old.name, "ygoprodeck": new.name, "yugipedia": None,
                                          "reason": "YGOPRODeck renamed it; Yugipedia has no name to confirm"})
            if yp is None:
                info["not_on_yugipedia"] += 1
            if yp is not None:  # stats do not depend on the language; texts are compared in English only
                for field in STAT_FIELDS:
                    cur, ygo_value = _value(old, field), _value(new, field)
                    target, how = _proposed(field, cur, ygo_value, yp)
                    if field in local:
                        info["local_edit_kept"] += 1
                        if not _eq(field, cur, target):
                            local_disagrees(language, card_id, old.name, field, cur, target)
                        continue
                    if not _eq(field, cur, target):
                        suspicious = _suspicious(field, cur, target, yp)
                        extra = {"review": archetype_review(target, yp)} if field == "archetype" else {}
                        add("field", language, card_id, old.name, field=field, current=cur, proposed=target,
                            ygoprodeck=ygo_value, yugipedia=yp.get(field) if field != "archetype" else yp.get("archetypes"),
                            agree=_eq(field, ygo_value, target), suspicious=suspicious,
                            **{k: v for k, v in extra.items() if v})
                    elif not _eq(field, ygo_value, cur) and not _no_value(field, ygo_value, cur, yp):
                        info["conflicts"].append({"language": language, "card_id": card_id, "name": old.name,
                                                  "field": field, "current": cur, "ygoprodeck": ygo_value,
                                                  "yugipedia": yp.get(field) if field != "archetype" else yp.get("archetypes"),
                                                  "reason": "YGOPRODeck changed it; Yugipedia agrees with the catalog"})
                if language == "en" and "desc" not in local and not _eq("desc", old.desc, new.desc):
                    if _eq("desc", new.desc, yp.get("desc")):
                        add("text", language, card_id, old.name, field="desc", current=old.desc, proposed=new.desc,
                            ygoprodeck=new.desc, yugipedia=strip_markup(yp.get("desc") or ""), agree=True)
                    else:
                        info["conflicts"].append({"language": language, "card_id": card_id, "name": old.name,
                                                  "field": "desc", "reason": "texts differ; Yugipedia does not confirm"})
            # new printings: in YGOPRODeck, not in the catalog (by set code and rarity)
            have = {(s.set_code, (s.set_rarity or "").lower()) for s in old.card_sets}
            for s in new.card_sets:
                key = (s.set_code, (s.set_rarity or "").lower())
                if key in have:
                    continue
                have.add(key)
                status, reason, canonical = check_printing(s.set_code, s.set_rarity, printings, today)
                if canonical and (s.set_code, canonical.lower()) in have and canonical.lower() != key[1]:
                    continue  # only the spelling differs ("PLatinum Secret Rare"): already there
                if status == "unreleased" and released_only:
                    info["unreleased_skipped"].append({"language": language, "card_id": card_id, "name": old.name,
                                                       "set_code": s.set_code, "rarity": s.set_rarity,
                                                       "reason": f"printing not released yet: {reason}"})
                    continue
                if status == "unknown_rarity":
                    not_importable(language, card_id, old.name, s.set_code, s.set_rarity)
                    continue
                flag = {"review": reason} if status != "ok" else {}
                add("new_printing", language, card_id, old.name, set_code=s.set_code, rarity=s.set_rarity,
                    rarity_name=canonical, set_name=s.set_name, image_id=s.image_id, **flag)

    return {
        "created_at": _now(), "released_only": released_only,
        **count_items(items),
        "conflicts": len(info["conflicts"]), "local_disagrees": len(info["local_disagrees"]), "unreleased_skipped": len(info["unreleased_skipped"]),
        "local_edit_kept": info["local_edit_kept"], "not_on_yugipedia": info["not_on_yugipedia"],
        "yugipedia_cards": len(yp_cards), "duplicate_passcodes": info.get("duplicates") or {}, "printings_checked": printings is not None,
        "language_note": _language_note(items),
        "items": items, "conflict_items": info["conflicts"][:2000],
        "unreleased_items": info["unreleased_skipped"][:2000],
        "local_disagree_items": info["local_disagrees"][:2000],
        "not_importable": len(info["not_importable"]),
        "not_importable_items": info["not_importable"][:5000],
    }


def _language_note(items: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """R1-05: one sentence when the other languages' files lag behind English."""
    printings = {lang: sum(1 for i in items if i["language"] == lang and i["category"] == "new_printing")
                 for lang in LANGUAGES}
    lagging = [lang for lang in LANGUAGES[1:] if printings[lang] > max(50, 2 * printings["en"])]
    if not lagging:
        return None
    return (f"The {', '.join(lagging)} card files are older than the English one: they lack many printings English "
            f"already has ({', '.join(f'{lang} {printings[lang]}' for lang in lagging)} vs en {printings['en']}). "
            "That is expected after updating English only, not an error.")


def count_items(items: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Counts per category (fields per field), per language, and suspicious items."""
    counts: Dict[str, int] = {}
    by_language: Dict[str, int] = {}
    for item in items:
        key = item["category"] if item["category"] != "field" else f"field:{item['field']}"
        counts[key] = counts.get(key, 0) + 1
        by_language[item["language"]] = by_language.get(item["language"], 0) + 1
    return {"counts": dict(sorted(counts.items())), "by_language": by_language,
            "suspicious": sum(1 for i in items if i.get("suspicious")),
            "review": sum(1 for i in items if i.get("review")),
            "preselected": sum(1 for i in items if i.get("selected")),
            # #638: safe = what "Select only safe" picks (preselected: known rarity, Yugipedia-confirmed,
            # released, sources agree, nothing suspicious); everything else needs a review.
            "safe": sum(1 for i in items if is_safe(i)),
            "needs_review": sum(1 for i in items if not is_safe(i))}


def is_safe(item: Mapping[str, Any]) -> bool:
    if not item.get("selected") or item.get("suspicious") or item.get("review"):
        return False
    if item["category"] == "new_printing":
        return normalize_rarity(item.get("rarity")) is not None
    return True


def importable(item: Mapping[str, Any]) -> bool:
    """Unknown rarities are never importable, also from an older report (#638)."""
    if item["category"] == "new_printing":
        return normalize_rarity(item.get("rarity")) is not None
    return True


def languages_in(*maps: Mapping[str, Any]) -> List[str]:
    found = {lang for m in maps for lang in m}
    return [lang for lang in LANGUAGES if lang in found] + sorted(found - set(LANGUAGES))


def _suspicious(field: str, current: Any, proposed: Any, yp: Mapping[str, Any]) -> Optional[str]:
    # DEF/ATK None -> 0 confirmed by Yugipedia for a non-Link monster is a real 0 (e.g. Uria), not flagged.
    if field == "def" and yp.get("link") and proposed is not None:
        return "Link monsters have no DEF"
    if field in ("atk", "def", "level", "attribute") and yp.get("kind") in ("spell", "trap") and proposed is not None:
        return f"Spells and Traps have no {field}"
    if current is not None and proposed is None:
        return f"Yugipedia has no {field}"
    return None


# --------------------------------------------------------------------------- report file and apply


def report_path(cache_dir: Optional[str] = None) -> str:
    return os.path.join(cache_dir or CACHE_DIR, "report.json")


def save_report(report: Mapping[str, Any], cache_dir: Optional[str] = None) -> None:
    _write_json(report_path(cache_dir), report)


def load_report(cache_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    return _read_json(report_path(cache_dir))


def select_items(report: Mapping[str, Any], ids: Optional[Iterable[str]] = None,
                 categories: Optional[Iterable[str]] = None, include_flagged: bool = False,
                 safe_only: bool = False) -> List[Dict[str, Any]]:
    """Items to apply: exactly ``ids``; else by category (``field`` or ``field:def`` style) or all, then
    only the preselected ones (not suspicious, sources agree) unless ``include_flagged``."""
    items = [i for i in report.get("items") or [] if importable(i) and (not safe_only or is_safe(i))]
    if ids is not None:
        wanted = set(ids)
        return [i for i in items if i["id"] in wanted]
    if categories is not None:
        wanted = set(categories)
        picked = [i for i in items if i["category"] in wanted
                  or (i["category"] == "field" and f"field:{i['field']}" in wanted)]
    else:
        picked = list(items)
    return [i for i in picked if include_flagged or i.get("selected")]


async def apply_items(items: Sequence[Mapping[str, Any]], ygo: Mapping[str, Sequence[Any]],
                      service=None) -> Dict[str, Any]:
    """Apply through ``ygo_service.apply_reviewed_update``: per language one overlay change (one history
    entry, undoable) and one save."""
    if service is None:
        from src.services.ygo_api import ygo_service as service

    fresh = {lang: {c.id: c for c in cards} for lang, cards in ygo.items()}
    result: Dict[str, Any] = {"fields": 0, "cards": 0, "printings": 0, "skipped": [], "languages": {}}
    for language in languages_in({i["language"]: 1 for i in items}):
        fields: Dict[int, Dict[str, Any]] = {}
        expected: Dict[int, Dict[str, Any]] = {}
        new_cards, new_printings = [], []
        for item in items:
            if item["language"] != language:
                continue
            if item["category"] in ("rename", "field", "text"):
                fields.setdefault(item["card_id"], {})[item["field"]] = item["proposed"]
                expected.setdefault(item["card_id"], {})[item["field"]] = item.get("current")
                continue
            card = fresh.get(language, {}).get(item["card_id"])
            if card is None:
                result["skipped"].append({"id": item["id"], "reason": "no longer in the YGOPRODeck download"})
            elif item["category"] == "new_card":
                copy_ = card.model_copy(deep=True)
                if item.get("keep_printings") is not None:
                    keep = {tuple(k) for k in item["keep_printings"]}
                    copy_.card_sets = [s for s in copy_.card_sets if (s.set_code, s.set_rarity) in keep]
                for s in copy_.card_sets:
                    s.set_rarity = normalize_rarity(s.set_rarity) or s.set_rarity
                new_cards.append(copy_)
            elif item["category"] == "new_printing" and not importable(item):
                result["skipped"].append({"id": item["id"], "reason": "Not importable: unknown rarity"})
            elif item["category"] == "new_printing":
                match = next((s for s in card.card_sets if s.set_code == item["set_code"]
                              and s.set_rarity == item["rarity"]), None)
                if match is None:
                    result["skipped"].append({"id": item["id"], "reason": "printing no longer listed"})
                else:
                    variant = match.model_copy(deep=True)
                    variant.set_rarity = normalize_rarity(variant.set_rarity) or variant.set_rarity
                    new_printings.append((item["card_id"], variant))
        done = await service.apply_reviewed_update(fields, new_cards, new_printings, language=language,
                                                   expected=expected)
        if done.get("undo"):
            result.setdefault("undo", []).append(done["undo"])
        result["languages"][language] = {k: done[k] for k in ("fields", "cards", "printings")}
        for key in ("fields", "cards", "printings"):
            result[key] += done[key]
        result["skipped"].extend(done["skipped"])
    return result


# --------------------------------------------------------------------------- job (one at a time)

MAX_REQUESTS_ENV = "OPENYUGI_CATALOG_UPDATE_MAX_REQUESTS"


def configured_max_requests() -> Optional[int]:
    """Request budget per check (``OPENYUGI_CATALOG_UPDATE_MAX_REQUESTS``; 0: cached answers only)."""
    value = (os.environ.get(MAX_REQUESTS_ENV) or "").strip()
    return int(value) if value.isdigit() else None


# What the page shows for them; "ygoprodeck <language>" has no fixed text.
STEPS = {"yugipedia": "Card details", "yugipedia printings": "Printings", "comparing": "Comparing with your catalog"}


class UpdateJob:
    """Check (fetch + dry-run report) runs in the background; apply works on the saved report."""

    def __init__(self, cache_dir: Optional[str] = None, service=None):
        self.cache_dir = cache_dir or CACHE_DIR
        self.service = service  # default: the app's ygo_service
        self.running = False
        self.status: Dict[str, Any] = {"state": "idle"}
        self._task = None

    def _service(self):
        if self.service is not None:
            return self.service
        from src.services.ygo_api import ygo_service

        return ygo_service

    def _fetcher(self, client=None):
        from src.services.image_sync import AiohttpClient, PoliteFetcher, configured_user_agent

        owned = None
        if client is None:
            owned = client = AiohttpClient(configured_user_agent(), timeout=180.0)
        return PoliteFetcher(client), owned

    async def check(self, languages: Optional[Sequence[str]] = None, refresh: bool = False,
                    max_requests: Optional[int] = None, released_only: bool = True, client=None) -> Dict[str, Any]:
        """Fetch both sources (cached unless ``refresh``) and write the dry-run report. Changes nothing."""
        from src.services.jobs import jobs

        if self.running:
            raise RuntimeError("A catalog update check is already running")
        self.running = True
        with jobs.follow("catalog_check", "Looking for catalog updates") as job:
            def tell(step: str) -> None:
                self.status["step"] = step
                job.step = STEPS.get(step) or f"Card list {step.split()[-1].upper()}"
                jobs.tell(job)

            report = await self._check(languages, refresh, max_requests, released_only, client, tell)
            job.counts["found"] = len(report.get("items") or [])
            return report

    async def _check(self, languages: Optional[Sequence[str]], refresh: bool, max_requests: Optional[int],
                     released_only: bool, client: Any, tell: Callable[[str], None]) -> Dict[str, Any]:
        from src.services.async_utils import io_bound

        ygo_service = self._service()
        budget = configured_max_requests() if max_requests is None else max_requests
        languages = [lang for lang in (languages or LANGUAGES) if lang in LANGUAGES]
        self.status = {"state": "running", "started_at": _now()}
        tell("yugipedia")
        fetcher, owned = self._fetcher(client)
        try:
            yp = YugipediaCatalog(fetcher, os.path.join(self.cache_dir, "yugipedia_cards.json"))
            complete = await yp.fetch(budget=budget, refresh=refresh)
            staging = YgoprodeckStaging(fetcher, self.cache_dir)
            current, fresh, missing = {}, {}, []
            for lang in languages:
                tell(f"ygoprodeck {lang}")
                left = None if budget is None else max(0, budget - yp.requests - staging.requests) + staging.requests
                cards = await staging.fetch(lang, refresh=refresh, budget=left)
                if cards is None:
                    missing.append(lang)
                    continue
                fresh[lang] = cards
                if os.path.exists(ygo_service._get_db_file(lang)):  # never trigger a download
                    current[lang] = await ygo_service.load_card_database(lang)
            tell("yugipedia printings")
            printings = YugipediaPrintings(fetcher, os.path.join(self.cache_dir, "yugipedia_printings.json"))
            from src.services import ygo_api

            printings.load_fallback_dates(ygo_api.SETS_FILE)
            if refresh:
                printings.data = {"patterns": {}, "codes": {}, "sets": {}}
            left = None if budget is None else max(0, budget - yp.requests - staging.requests)
            printings_complete = await printings.fetch(candidate_codes(current, fresh), budget=left)
            tell("comparing")
            overlay_doc = await io_bound(ygo_service.overlay.load)
            report = await io_bound(build_report, current, fresh, yp.cards if complete else {}, overlay_doc,
                                    released_only, printings)
            report["printings_complete"] = printings_complete
            report.update({"languages": sorted(fresh), "pending_languages": missing,
                           "yugipedia_complete": complete, "requests": len(fetcher.requests)})
            if not complete:
                # Without the full Yugipedia list nothing can be confirmed: no items are proposed.
                report["items"] = []
                report["counts"] = {}
                report["note"] = "Yugipedia list incomplete (request budget); run the check again to resume."
            await io_bound(save_report, report, self.cache_dir)
            self.status = {"state": "done", "finished_at": _now(), "requests": len(fetcher.requests)}
            return report
        except Exception as exc:
            self.status = {"state": "failed", "error": str(exc)[:300], "finished_at": _now()}
            raise
        finally:
            self.running = False
            if owned is not None:
                await owned.close()

    def start(self, **kwargs: Any) -> None:
        import asyncio

        if self.running:
            raise RuntimeError("A catalog update check is already running")

        async def runner() -> None:
            try:
                await self.check(**kwargs)
            except Exception as exc:
                logger.warning("Catalog update check failed: %s", exc)

        self.status = {"state": "running", "step": "starting", "started_at": _now()}
        self._task = asyncio.get_running_loop().create_task(runner())

    def report(self) -> Optional[Dict[str, Any]]:
        return load_report(self.cache_dir)

    async def apply(self, ids: Optional[Iterable[str]] = None, categories: Optional[Iterable[str]] = None,
                    include_flagged: bool = False, dry_run: bool = False, safe_only: bool = False) -> Dict[str, Any]:
        """Apply items of the saved report. Applied items are removed from the report."""
        from src.services.async_utils import io_bound

        if self.running:
            raise RuntimeError("A catalog update check is running")
        report = await io_bound(load_report, self.cache_dir)
        if not report:
            raise LookupError("No catalog update report; run a check first")
        picked = select_items(report, ids, categories, include_flagged or ids is not None, safe_only)
        if dry_run:
            return {"dry_run": True, "would_apply": len(picked), "items": picked[:200]}
        languages = sorted({i["language"] for i in picked})
        staging = YgoprodeckStaging(None, self.cache_dir)
        fresh = {}
        for lang in languages:
            if any(i["language"] == lang and i["category"] in ("new_card", "new_printing") for i in picked):
                fresh[lang] = await staging.fetch(lang, budget=0) or []
        async with self._no_backup_meanwhile():
            result = await apply_items(picked, fresh, self._service())
            undo = result.pop("undo", [])
            if undo:
                await io_bound(self._save_undo, {"id": undo[0]["id"], "at": _now(), "parts": undo})
        result["undo_id"] = undo[0]["id"] if undo else None
        failed = {(s.get("card_id"), s.get("field")) for s in result["skipped"] if s.get("field")}
        done = {i["id"] for i in picked if (i["card_id"], i.get("field")) not in failed}
        report["items"] = [i for i in report.get("items") or [] if i["id"] not in done]
        report.update(count_items(report["items"]))
        report.setdefault("applied", []).append({"at": _now(), "count": len(done), "undo_id": result["undo_id"],
                                                 **{k: result[k] for k in ("fields", "cards", "printings")}})
        await io_bound(save_report, report, self.cache_dir)
        return {"dry_run": False, "selected": len(picked), **result}


    # ----------------------------------------------------------------------- undo

    @contextlib.asynccontextmanager
    async def _no_backup_meanwhile(self):
        """A backup has the own changes and the ways back of the same moment."""
        path = catalog_lock_file(os.path.dirname(self._service()._get_db_file("en")))
        async with contextlib.AsyncExitStack() as held:
            try:
                await held.enter_async_context(turn(path, WAIT_FOR_BACKUP))
            except LockTimeout:
                raise RuntimeError("A backup or a catalog update is running at the moment; try again after it") from None
            yield

    def _records(self) -> List[Dict[str, Any]]:
        return read_or_put_aside(self._undo_path())

    def _undo_path(self) -> str:
        return os.path.join(self.cache_dir, "applied.json")

    def applied(self) -> List[Dict[str, Any]]:
        """Applies that can be undone, newest last (summaries only)."""
        return [{"id": a["id"], "at": a["at"], "undone": a.get("undone"),
                 "summary": "; ".join(p["summary"] for p in a["parts"])} for a in self._records()]

    def _save_undo(self, record: Dict[str, Any]) -> None:
        records = self._records()
        records.append(record)
        for old in records[:-KEEP_APPLIED]:
            stamp, name = (re.sub(r"[^0-9A-Za-z-]", "", str(old[key])) for key in ("at", "id"))
            self._save_older(os.path.join(self.cache_dir, "applied", f"{stamp}_{name}.json.gz"), old)
        _write_json(self._undo_path(), records[-KEEP_APPLIED:])

    @staticmethod
    def _save_older(path: str, record: Mapping[str, Any]) -> None:
        write_atomic(path, gzip.compress(json.dumps(record, ensure_ascii=False).encode("utf-8"), 6))

    def _open_older(self, apply_id: Optional[str]) -> Tuple[str, Optional[Dict[str, Any]]]:
        """The newest of the older applies that is not undone, or the one with this name."""
        folder = os.path.join(self.cache_dir, "applied")
        for name in sorted(os.listdir(folder), reverse=True) if os.path.isdir(folder) else []:
            if not name.endswith(f"_{apply_id}.json.gz" if apply_id else ".json.gz"):
                continue
            try:
                with gzip.open(os.path.join(folder, name), "rb") as handle:
                    record = json.loads(handle.read())
            except (OSError, EOFError, ValueError, zlib.error) as exc:
                logger.error("An older apply cannot be read and is left where it is: %s (%s)", name, exc)
                continue
            if not record.get("undone"):
                return os.path.join(folder, name), record
        return "", None

    async def undo(self, apply_id: Optional[str] = None) -> Dict[str, Any]:
        """Undo one apply (default: the last one not undone yet): values back, added cards and printings removed.
        Cards changed again since the apply are left alone and listed under ``kept``."""
        from src.services.async_utils import io_bound

        async with self._no_backup_meanwhile():
            return await self._undo(apply_id)

    async def _undo(self, apply_id: Optional[str]) -> Dict[str, Any]:
        from src.services.async_utils import io_bound

        records = await io_bound(self._records)
        open_records = [r for r in records if not r.get("undone")]
        record = next((r for r in open_records if r["id"] == apply_id), None) if apply_id else (
            open_records[-1] if open_records else None)
        older = ""
        if record is None:
            older, record = await io_bound(self._open_older, apply_id)
        if record is None:
            raise LookupError("Nothing to undo" if not apply_id else f"No apply {apply_id} to undo")
        service = self._service()
        result = {"id": record["id"], "reverted": 0, "kept": []}
        for part in record["parts"]:
            done = await service.undo_reviewed_update(part, language=part["language"])
            result["reverted"] += done["reverted"]
            result["kept"].extend(f'{part["language"]}:{cid}' for cid in done["kept"])
        record["undone"] = _now()
        if older:
            await io_bound(self._save_older, older, record)
        else:
            await io_bound(_write_json, self._undo_path(), records)
        return result


update_job = UpdateJob()
