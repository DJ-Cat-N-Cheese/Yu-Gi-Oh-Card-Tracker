"""Set lists from Yugipedia: which card was printed under which code, in which rarities, region by region.

Yugipedia has one page per set and region (``Set Card Lists:<set> (TCG-DE)``) and one article per set with its
release dates. The API returns 50 pages per request, and one listing request per 500 pages says which of them
changed, so the first fill needs about a hundred requests and a later run only the listing and what is new.

The parsed rows live in ``data/sources/yugipedia_sets.json.gz``, those of a page as one compressed text: 200,000
rows as objects would need some hundred megabytes. Text and data: Yugipedia, CC BY-SA 4.0.
"""

from __future__ import annotations

import calendar
import base64
import json
import re
import zlib
from datetime import date
from typing import Any, Callable, Dict, Iterator, List, Mapping, NamedTuple, Optional, Tuple

from src.services.offload import io_bound
from src.services.sources import SourceClient, SourceError, SourceStore, iso

API = "https://yugipedia.com/api.php"
NAMESPACE = 3006
DOCUMENT = "yugipedia_sets"
PAGES_PER_REQUEST = 50
SAVE_EVERY = 10  # requests between two saves of the first fill
SCHEMA_VERSION = 3

TITLE_RE = re.compile(r"^Set Card Lists:(?P<set>.+) \(TCG-(?P<region>[A-Z]{2})\)(?P<rest>.*)$")
CODE_RE = re.compile(r"^[A-Z0-9]{2,5}-[A-Z]{0,2}[A-Z]?[0-9]{1,4}[A-Z]?$")
PLACEHOLDER_RE = re.compile(r"\?")
ARTWORK_COUNT_RE = re.compile(r"\b(two|three|four|five|six|seven|eight|nine)\s+(?:unique |different )?(?:alternate )?art", re.I)
NUMBERS = {word: n for n, word in enumerate(("two", "three", "four", "five", "six", "seven", "eight", "nine"), 2)}
OTHER_ART_RE = re.compile(r"\b(alternat\w*|new|different|special|international|original)\s+art", re.I)

ABBREVIATIONS = {
    "c": "Common", "n": "Common", "r": "Rare", "sr": "Super Rare", "ur": "Ultra Rare", "scr": "Secret Rare",
    "utr": "Ultimate Rare", "gr": "Ghost Rare", "hgr": "Ghost Rare", "gur": "Gold Rare", "gscr": "Gold Secret Rare",
    "pgr": "Premium Gold Rare", "plr": "Platinum Rare", "plscr": "Platinum Secret Rare",
    "pscr": "Prismatic Secret Rare", "qcscr": "Quarter Century Secret Rare", "str": "Starlight Rare",
    "cr": "Collector's Rare", "sfr": "Starfoil Rare", "shr": "Shatterfoil Rare", "msr": "Mosaic Rare",
    "ssp": "Super Short Print", "sp": "Short Print", "escr": "Extra Secret Rare", "uscr": "Ultra Secret Rare",
    "ggr": "Ghost/Gold Rare", "gmr": "Grand Master Rare", "npr": "Normal Parallel Rare", "spr": "Super Parallel Rare",
    "upr": "Ultra Parallel Rare", "dnpr": "Duel Terminal Normal Parallel Rare",
    "drpr": "Duel Terminal Rare Parallel Rare", "dspr": "Duel Terminal Super Parallel Rare",
    "dupr": "Duel Terminal Ultra Parallel Rare", "10000scr": "10000 Secret Rare",
}


def rarity_name(text: str) -> Optional[str]:
    """The app's name for a rarity or its abbreviation, or None when it is not known."""
    from src.services.catalog_update import normalize_rarity

    key = re.sub(r"\s+", " ", (text or "").replace("\u200e", "")).strip()
    return normalize_rarity(ABBREVIATIONS.get(key.lower(), key))


def _templates(wikitext: str) -> List[str]:
    """The bodies of every ``{{Set list|...}}``, nested templates included."""
    found = []
    for match in re.finditer(r"\{\{\s*Set list\s*(?=[|\n}])", wikitext, re.I):
        depth, i = 1, match.end()
        while i < len(wikitext) and depth:
            pair = wikitext[i:i + 2]
            if pair in ("{{", "}}"):
                depth += 1 if pair == "{{" else -1
                i += 2
            else:
                i += 1
        found.append(wikitext[match.end():i - 2 if not depth else i])
    return found


def _split_rarities(text: str) -> List[str]:
    return [part for part in (p.strip() for p in (text or "").split(",")) if part]


def parse_set_list(wikitext: str) -> List[Dict[str, Any]]:
    """Rows ``{code, card, rarities, unknown, arts, other_art}``. ``unknown`` keeps rarity names the app does not
    know, ``code`` is None for a placeholder such as ``SDHF-EN???``. ``arts`` is a stated number of artworks."""
    rows = []
    for body in _templates(re.sub(r"<!--.*?-->", "", wikitext, flags=re.S)):
        defaults: List[str] = []
        lines: List[str] = []
        for part in body.split("\n"):
            head = part.strip()
            if head.startswith("|"):
                for option in head.strip("|").split("|"):
                    key, eq, value = option.partition("=")
                    if eq and key.strip().lower() == "rarities":
                        defaults = _split_rarities(value)
                continue
            if head:
                lines.append(head)
        for line in lines:
            row, _, extra = line.partition("//")
            fields = [f.replace("\u200e", "").strip() for f in row.split(";")]
            if len(fields) < 2 or not fields[1]:
                continue
            code = fields[0].upper()
            if not CODE_RE.match(code):
                if not PLACEHOLDER_RE.search(code):
                    continue
                code = None
            given = _split_rarities(fields[2]) if len(fields) > 2 else []
            names = given or defaults
            rarities = [rarity_name(n) for n in names]
            count = ARTWORK_COUNT_RE.search(extra)
            rows.append({
                "code": code, "card": fields[1],
                "rarities": sorted({r for r in rarities if r}),
                "unknown": sorted({n for n, r in zip(names, rarities) if not r}),
                "arts": NUMBERS[count.group(1).lower()] if count else None,
                "other_art": bool(OTHER_ART_RE.search(extra)) and not count,
            })
    return rows


MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
DATE_RE = re.compile(r"(?:(?P<month>[A-Za-z]+)\s+)?(?:(?P<day>\d{1,2}),?\s+)?(?P<year>\d{4})")


def parse_date(text: str) -> Optional[str]:
    """``March 9, 2018`` -> ``2018-03-09``. A month or year alone counts as its last day, so that nothing is
    taken for released too early."""
    match = DATE_RE.search(re.sub(r"<[^>]*>", " ", text or ""))
    if not match:
        return None
    year, month = int(match["year"]), MONTHS.get((match["month"] or "").lower())
    if match["month"] and not month:
        return None
    month = month or 12
    try:
        return date(year, month, int(match["day"] or calendar.monthrange(year, month)[1])).isoformat()
    except ValueError:
        return None


def parse_release_dates(wikitext: str) -> Dict[str, str]:
    """``{"NA": "2018-03-09", "DE": ...}`` from the set's infobox."""
    found = {}
    for match in re.finditer(r"^\s*\|\s*([a-z/]+)_release_date\s*=[ \t]*(.*)$", wikitext, re.M | re.I):
        value = parse_date(match.group(2))
        for region in match.group(1).upper().split("/") if value else ():
            found[region] = value
    return found


ENGLISH_REGIONS = ("EN", "NA", "EU", "OC", "AU")


def release_date(dates: Mapping[str, str], region: str) -> Optional[str]:
    """First release in a region of the set lists. For English lists the first of the English-speaking ones."""
    if region in ENGLISH_REGIONS:
        own = [dates[region]] if region not in ("EN",) and region in dates else []
        values = own or [dates[r] for r in ENGLISH_REGIONS if r in dates]
        return min(values) if values else None
    return dates.get(region)


# --------------------------------------------------------------------------- sync


def pack_rows(rows: List[Dict[str, Any]]) -> str:
    """The rows of a page as compressed text: all pages together are 28 MB otherwise, in memory twice that."""
    return base64.b64encode(zlib.compress(json.dumps(rows).encode("ascii"))).decode("ascii")


def unpack_rows(text: str) -> List[Dict[str, Any]]:
    return json.loads(zlib.decompress(base64.b64decode(text)))


def empty() -> Dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "pages": {}, "sets": {}, "complete": False}


def stored(store: SourceStore) -> Dict[str, Any]:
    """The lists as of the last run; empty if there was none or a former version of the app wrote them."""
    data = store.read(DOCUMENT)
    return data if isinstance(data, dict) and data.get("schema_version") == SCHEMA_VERSION else empty()


class YugipediaSets:
    """Keeps the parsed set lists up to date. Safe to stop at any time: a run continues where the last ended."""

    def __init__(self, client: SourceClient, today: Callable[[], str]):
        self.client, self.today = client, today

    async def _save(self, data: Mapping[str, Any]) -> None:
        def write() -> None:
            self.client.store.write(DOCUMENT, json.dumps(data, ensure_ascii=False).encode("utf-8"))

        await io_bound(write)

    async def _query(self, **params: Any) -> Dict[str, Any]:
        data = await self.client.json(API, {"action": "query", "format": "json", "formatversion": 2,
                                            "maxlag": 5, **params})
        if not isinstance(data, dict) or "error" in data or not isinstance(data.get("query", {}), dict):
            code = (data.get("error") or {}).get("code") if isinstance(data, dict) else None
            raise SourceError("yugipedia", f"the API answered with an error ({code or 'unknown'})")
        return data

    async def listing(self) -> Dict[str, int]:
        """``{title: revision}`` of every TCG set list."""
        found: Dict[str, int] = {}
        more: Dict[str, Any] = {}
        while True:
            data = await self._query(generator="allpages", gapnamespace=NAMESPACE, gaplimit=500, prop="info", **more)
            for page in data.get("query", {}).get("pages") or []:
                if TITLE_RE.match(page.get("title") or "") and page.get("lastrevid"):
                    found[page["title"]] = int(page["lastrevid"])
            more = data.get("continue") or {}
            if not more:
                return found

    async def _contents(self, titles: List[str], **extra: Any) -> Dict[str, tuple]:
        """``{asked title: (revision, wikitext)}``; a missing page is left out."""
        found, names, more = {}, {t: t for t in titles}, {}
        while True:
            data = await self._query(titles="|".join(titles), prop="revisions", rvprop="ids|content", rvslots="main",
                                     **extra, **more)
            query = data.get("query") or {}
            for step in (query.get("normalized") or []) + (query.get("redirects") or []):
                for asked, current in names.items():
                    if current == step["from"]:
                        names[asked] = step["to"]
            pages = {p["title"]: p for p in query.get("pages") or [] if p.get("revisions")}
            for asked, title in names.items():
                if title in pages:
                    revision = pages[title]["revisions"][0]
                    found[asked] = (int(revision["revid"]), revision["slots"]["main"].get("content") or "")
            more = data.get("continue") or {}
            if not more:
                return found

    async def sync(self, progress: Callable[[str], None] = lambda _: None) -> Dict[str, Any]:
        """Bring the stored lists up to date and return them. ``changed`` in the result counts new or edited lists."""
        data = await io_bound(stored, self.client.store)
        pages = data["pages"]
        listed = await self.listing()
        if data["complete"] and len(listed) < len(pages) * 0.95:
            raise SourceError("yugipedia", f"lists only {len(listed)} set lists, {len(pages)} are stored")
        stale = [t for t, revision in listed.items() if (pages.get(t) or {}).get("revision") != revision]
        for n, start in enumerate(range(0, len(stale), PAGES_PER_REQUEST), 1):
            batch = stale[start:start + PAGES_PER_REQUEST]
            for title, (revision, text) in (await self._contents(batch)).items():
                rows = parse_set_list(text)
                old = pages.get(title) or {}
                if old.get("count") and len(rows) < old["count"] * 0.5:
                    continue  # emptied or vandalised: keep the last good list and look again next time
                pages[title] = {"revision": revision, "count": len(rows), "rows": pack_rows(rows)}
            progress(f"{min(start + PAGES_PER_REQUEST, len(stale))} of {len(stale)} set lists")
            if n % SAVE_EVERY == 0:
                await self._save(data)
        before = json.dumps(data["sets"], sort_keys=True)
        await self._sync_dates(data, progress)
        dates_changed = json.dumps(data["sets"], sort_keys=True) != before
        data.update(complete=True, checked_at=iso(self.client.clock()))
        await self._save(data)
        await self.client.succeeded("yugipedia")
        return {**data, "changed": len(stale), "dates_changed": dates_changed}

    async def _sync_dates(self, data: Dict[str, Any], progress: Callable[[str], None]) -> None:
        """Release dates of sets that are new or not out everywhere yet."""
        names = sorted({TITLE_RE.match(t)["set"] for t in data["pages"]})
        today = self.today()
        wanted = [n for n in names if n not in data["sets"]
                  or not data["sets"][n] or max(data["sets"][n].values()) >= today]
        for start in range(0, len(wanted), PAGES_PER_REQUEST):
            batch = wanted[start:start + PAGES_PER_REQUEST]
            found = await self._contents(batch, rvsection=0, redirects=1)
            for name in batch:
                dates = parse_release_dates(found[name][1]) if name in found else {}
                if dates or name not in data["sets"]:
                    data["sets"][name] = dates
            progress(f"release dates: {min(start + PAGES_PER_REQUEST, len(wanted))} of {len(wanted)} sets")


async def cards(client: SourceClient, ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """Names and stats of a few cards by passcode, as the reviewed update reads them."""
    from src.services.catalog_update import NAMES_PER_QUERY, YP_PRINTOUTS, yugipedia_record

    found: Dict[int, Dict[str, Any]] = {}
    for start in range(0, len(ids), NAMES_PER_QUERY):
        wanted = "||".join(f"{number:08d}" for number in ids[start:start + NAMES_PER_QUERY])
        query = "|".join([f"[[Medium::TCG]][[Password::{wanted}]]", *(f"?{p}" for p in YP_PRINTOUTS), "limit=50"])
        data = await client.json(API, {"action": "ask", "query": query, "format": "json", "maxlag": 5})
        if not isinstance(data, dict) or "error" in data:
            raise SourceError("yugipedia", "the API answered a question about cards with an error")
        results = (data.get("query") or {}).get("results") or {}
        for title, item in results.items() if isinstance(results, dict) else ():
            record = yugipedia_record(title, item.get("printouts") or {})
            # Several pages can carry one passcode; the card's own page has no bracketed suffix.
            if record and (record["id"] not in found or "(" not in title):
                found[record["id"]] = record
    return found


class Row(NamedTuple):
    """One line of a set list."""

    code: Optional[str]
    card: str
    rarities: Tuple[str, ...]
    arts: Optional[int]
    other_art: bool
    set: str
    region: str
    released: Optional[str]


def printings(data: Mapping[str, Any]) -> Iterator[Row]:
    """Every row of every list with its set, region and release date, one after the other. Empties ``data``."""
    for title in list(data["pages"]):
        rows = unpack_rows(data["pages"].pop(title)["rows"])
        match = TITLE_RE.match(title)
        released = release_date(data["sets"].get(match["set"]) or {}, match["region"])
        for row in rows:
            yield Row(row["code"], row["card"], tuple(row["rarities"]), row["arts"], row["other_art"],
                      match["set"], match["region"], released)
