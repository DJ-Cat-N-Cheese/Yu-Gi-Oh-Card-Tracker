"""Which artwork a printing has, and where its picture is (#621, art-version join).

The join, decided on the issue:

1. passcode -> Konami card id: YGOPRODeck ``cardinfo.php?misc=yes`` (``misc_info[0].konami_id``),
   batched, cached per passcode.
2. Konami card page (the official card database) -> for every print row the set
   code, rarity and the Konami art id (``pack_iid_N``). The site has bot
   protection: one page at a time, several seconds apart, cached per card and
   refreshed rarely.
3. Konami id + art id -> YGOResources ``manifest.json`` -> image URL (``bestTCG``,
   else ``bestArt``). The manifest is fetched once and cached slimmed down;
   image paths are only ever taken from it, and images are fetched on demand.

The caller falls back to a Yugipedia gallery file, then a YGOPRODeck image.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from src.core.file_locks import lock_for

logger = logging.getLogger(__name__)

YGOPRODECK_CARDINFO = "https://db.ygoprodeck.com/api/v7/cardinfo.php"
KONAMI_CARD_PAGE = "https://www.db.yugioh-card.com/yugiohdb/card_search.action"
YGORESOURCES_MANIFEST = "https://artworks.ygoresources.com/manifest.json"

MANIFEST_CACHE = os.path.join("data", "image_cache", "ygoresources_manifest.json")
MANIFEST_MAX_AGE = 30 * 24 * 3600
KONAMI_MAX_AGE = 180 * 24 * 3600
MANIFEST_MAX_BYTES = 64 * 1024 * 1024
MISC_BATCH = 50
FULL_LIST_FROM = 200  # more passcodes than this: fetch YGOPRODeck's whole list once
MISC_ALL_MAX_BYTES = 80 * 1024 * 1024
CUSTOM_ID_START = 100_000_000  # real passcodes have at most 8 digits

ROW_RE = re.compile(r'<div class="t_row\s+pack_iid_(\d+)\s*">(.*?)<!--\s*\.icon\s*-->', re.S)
CARD_NUMBER_RE = re.compile(r'class="card_number">\s*(.*?)\s*</div>', re.S)
PACK_NAME_RE = re.compile(r'class="pack_name[^"]*"\s*>\s*(.*?)\s*</div>', re.S)
DATE_RE = re.compile(r'class="time">\s*(.*?)\s*</div>', re.S)
RARITY_RE = re.compile(r'<div class="lr_icon[^"]*"[^>]*>.*?<span[^>]*>\s*(.*?)\s*</span>', re.S)
CODE_RE = re.compile(r"^(?P<prefix>[A-Za-z0-9]+)-(?P<region>[A-Za-z]{0,2})(?P<num>[A-Za-z]?[0-9]+[A-Za-z]?)$")


@dataclass(frozen=True)
class KonamiPrint:
    art_id: int
    set_code: str
    rarity: str
    pack: str = ""
    date: str = ""


def parse_konami_card_page(text: str) -> List[KonamiPrint]:
    """The print rows of a Konami card page (``card_search.action?ope=2``)."""
    rows: List[KonamiPrint] = []
    for art_id, block in ROW_RE.findall(text or ""):
        number = CARD_NUMBER_RE.search(block)
        rarity = RARITY_RE.search(block)
        pack = PACK_NAME_RE.search(block)
        date = DATE_RE.search(block)
        rows.append(KonamiPrint(
            art_id=int(art_id),
            set_code=html.unescape(number.group(1)).strip() if number else "",
            rarity=html.unescape(rarity.group(1)).strip() if rarity else "",
            pack=html.unescape(pack.group(1)).strip() if pack else "",
            date=date.group(1).strip() if date else "",
        ))
    return rows


def looks_like_konami_card_page(text: str) -> bool:
    return "t_row" in (text or "") and "card_number" in text


def code_key(set_code: str) -> str:
    """Set code without the region: ``RA03-EN019`` and ``RA03-DE019`` both give ``RA03-019``."""
    match = CODE_RE.match((set_code or "").strip())
    if not match:
        return (set_code or "").strip().upper()
    return f"{match.group('prefix').upper()}-{match.group('num').upper()}"


def rarity_key(rarity: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (rarity or "").lower())


# Catalog (YGOPRODeck) rarity -> Konami's names for the same printings, tried in order when the
# exact name has no row. From real mismatches (Dark Magician, Blue-Eyes White Dragon pages).
RARITY_ALIASES: Dict[str, Tuple[str, ...]] = {
    "goldsecretrare": ("goldsecret",),
    "ultrarare": ("ultrarareduelistsagaversion",),  # DUSA
    "extrasecretrare": ("platinumsecretrare", "extrasecret"),  # 2020/2021 tins
    "prismaticsecretrare": ("secretrare",),  # DDS, PCY, PCK
    "ghostgoldrare": ("ghostrare", "goldghostrare"),
    "duelterminalnormalparallelrare": ("normalparallelrare", "common", "normal"),
    "duelterminalrareparallelrare": ("rareparallelrare", "rare"),
    "duelterminalsuperparallelrare": ("superparallelrare", "superrare"),
    "duelterminalultraparallelrare": ("ultraparallelrare", "ultrarare"),
    "shortprint": ("common",),
    "supershortprint": ("common",),
    "starfoilrare": ("starfoil",),
    "shatterfoilrare": ("shatterfoil",),
    "mosaicrare": ("mosaic",),
}


@dataclass
class PrintingArts:
    arts: Set[int]
    how: str  # "rarity", "alias:<konami rarity>", "set code" or "none"
    konami_rarities: Tuple[str, ...] = ()  # the Konami rarities of this set code (for unmatched reports)


def match_printing(rows: Iterable[KonamiPrint], set_code: str, rarity: str) -> PrintingArts:
    """Konami art ids of one printing: set code (region ignored), then rarity by name, alias, or
    -- when every Konami row of the set code has the same single art -- the set code alone."""
    code = code_key(set_code)
    same_code = [row for row in rows if code_key(row.set_code) == code]
    if not same_code:
        return PrintingArts(set(), "none")
    by_rarity: Dict[str, Set[int]] = {}
    for row in same_code:
        by_rarity.setdefault(rarity_key(row.rarity), set()).add(row.art_id)
    wanted = rarity_key(rarity)
    if wanted in by_rarity:
        return PrintingArts(by_rarity[wanted], "rarity")
    for alias in RARITY_ALIASES.get(wanted, ()):
        if alias in by_rarity:
            return PrintingArts(by_rarity[alias], f"alias:{alias}")
    all_arts = {row.art_id for row in same_code}
    rarities = tuple(sorted({row.rarity for row in same_code}))
    if len(all_arts) == 1:
        return PrintingArts(all_arts, "set code", rarities)
    return PrintingArts(set(), "none", rarities)


def arts_for_printing(rows: Iterable[KonamiPrint], set_code: str, rarity: str) -> Set[int]:
    """Konami art ids of one printing (see :func:`match_printing`)."""
    return match_printing(list(rows), set_code, rarity).arts


def choose_art(printing_arts: Set[int], image_id: int, group_ids: Sequence[int], passcode: Optional[int],
               catalog_artworks: Sequence[int]) -> Tuple[Optional[int], str]:
    """The Konami art id of ``image_id``, one printing of a card.

    ``group_ids``: every image id the catalog lists for this printing (set code and
    rarity); ``catalog_artworks``: the card's own artworks (YGOPRODeck ids).
    Konami art 1 is the card's original artwork, the YGOPRODeck image named after
    the passcode. The art id is only chosen when it is certain:

    * the printing has one art: that one;
    * the printing has several arts, ``image_id`` is the only id of the printing that
      is not a catalog artwork, and the other ids are just the passcode's image (art 1):
      the one remaining art.

    Returns (art id or None, reason).
    """
    if not printing_arts:
        return None, "the Konami database lists no print of this set code and rarity"
    if len(printing_arts) == 1:
        return next(iter(printing_arts)), "the only art of this printing"
    known = [i for i in group_ids if i != image_id and i in set(catalog_artworks)]
    unknown = [i for i in group_ids if i not in set(catalog_artworks)]
    if image_id in catalog_artworks:
        if image_id == passcode and 1 in printing_arts:
            return 1, "the passcode's image is the original art"
        return None, "several arts; YGOPRODeck alternate ids do not say which Konami art they are"
    if unknown == [image_id] and known and all(i == passcode for i in known) and 1 in printing_arts:
        remaining = sorted(printing_arts - {1})
        if len(remaining) == 1:
            return remaining[0], "the printing's other art (the original art has its own image)"
    return None, f"several arts ({', '.join(str(a) for a in sorted(printing_arts))}) for this printing"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _age_seconds(stamp: Optional[str]) -> float:
    if not stamp:
        return float("inf")
    try:
        return time.time() - datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return float("inf")


def _write_json(path: str, data: Any) -> None:
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    with lock_for(path):
        fd, temp = tempfile.mkstemp(prefix=".cache.", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, separators=(",", ":"), sort_keys=True)
            os.replace(temp, path)
        except BaseException:
            if os.path.exists(temp):
                os.remove(temp)
            raise


def slim_manifest(manifest: Mapping[str, Any]) -> Dict[str, Dict[str, str]]:
    """``{konami id: {art id: https URL}}`` from the full manifest (bestTCG, else bestArt)."""
    out: Dict[str, Dict[str, str]] = {}
    for konami_id, arts in (manifest.get("cards") or {}).items():
        if not isinstance(arts, dict):
            continue
        for art_id, info in arts.items():
            if not isinstance(info, dict):
                continue
            path = info.get("bestTCG") or info.get("bestArt")
            if not isinstance(path, str) or not path:
                continue
            url = "https:" + path if path.startswith("//") else path
            if not url.startswith("https://") or ".ygoresources.com/" not in url:
                continue
            out.setdefault(str(konami_id), {})[str(art_id)] = url
    return out


class ArtSources:
    """Konami ids, Konami print rows and the YGOResources manifest, cached.

    ``index`` is the image sync's :class:`~src.services.image_sync.SourceIndex`
    (its ``data`` dict keeps ``konami_ids`` and ``konami_cards``)."""

    def __init__(self, fetcher, index, manifest_path: Optional[str] = None):
        self.fetcher = fetcher
        self.index = index
        self.manifest_path = manifest_path or MANIFEST_CACHE
        self._manifest: Optional[Dict[str, Dict[str, str]]] = None
        self.konami_blocked: Optional[str] = None  # set when the Konami site refuses us
        self.lookups = 0  # network lookups made (for the lookup budget)
        self.manifest_failed = False
        index.data.setdefault("konami_ids", {})
        index.data.setdefault("konami_cards", {})

    # ---- 1. passcode -> Konami id

    async def konami_ids(self, passcodes: Iterable[int], budget: Optional[int] = None) -> Dict[int, Optional[int]]:
        cache = self.index.data["konami_ids"]
        wanted = []
        for passcode in sorted({int(p) for p in passcodes if str(int(p)) not in cache}):
            if passcode >= CUSTOM_ID_START:
                # Ids the app makes for custom cards (9 digits) are no passcodes: nothing to ask.
                cache[str(passcode)] = {"konami_id": None, "ygoprodeck": False, "checked_at": _now(),
                                        "reason": "custom card id"}
            else:
                wanted.append(passcode)
        if len(wanted) > FULL_LIST_FROM:
            await self._misc_all(wanted, budget)
        else:
            for start in range(0, len(wanted), MISC_BATCH):
                await self._misc(wanted[start:start + MISC_BATCH], budget)
        return {int(p): (cache.get(str(int(p))) or {}).get("konami_id") for p in passcodes}

    async def _misc_all(self, wanted: Sequence[int], budget: Optional[int]) -> None:
        """Many passcodes: one request for YGOPRODeck's whole list (about 25 MB) instead of hundreds."""
        if budget is not None and self.lookups >= budget:
            return
        self.lookups += 1
        response = await self.fetcher.get(YGOPRODECK_CARDINFO, {"misc": "yes"}, max_bytes=MISC_ALL_MAX_BYTES)
        if response.status != 200:
            return
        try:
            cards = json.loads(response.body).get("data") or []
        except ValueError:
            return
        cache = self.index.data["konami_ids"]
        known: Dict[int, Optional[int]] = {}
        for card in cards:
            konami_id = ((card.get("misc_info") or [{}])[0] or {}).get("konami_id")
            # A card's id can change at YGOPRODeck (Dark Magician is 46986420 there now, 46986414 in
            # older catalogs): every image id of the card is a passcode of it.
            for passcode in [card.get("id")] + [img.get("id") for img in card.get("card_images") or []]:
                if isinstance(passcode, int):
                    known.setdefault(passcode, konami_id)
        stamp = _now()
        for passcode in wanted:
            if passcode in known:
                cache[str(passcode)] = {"konami_id": known[passcode], "ygoprodeck": True, "checked_at": stamp}
            else:
                cache[str(passcode)] = {"konami_id": None, "ygoprodeck": False, "checked_at": stamp,
                                        "reason": "unknown to YGOPRODeck"}

    async def _misc(self, batch: Sequence[int], budget: Optional[int]) -> None:
        if not batch or (budget is not None and self.lookups >= budget):
            return
        self.lookups += 1
        response = await self.fetcher.get(YGOPRODECK_CARDINFO, {"id": ",".join(map(str, batch)), "misc": "yes"})
        if response.status == 400 and len(batch) > 1:
            # YGOPRODeck answers 400 when any id is unknown: split the batch to find it.
            middle = len(batch) // 2
            await self._misc(batch[:middle], budget)
            await self._misc(batch[middle:], budget)
            return
        self._store_misc(response, batch)

    def _store_misc(self, response, batch: Sequence[int]) -> None:
        cache = self.index.data["konami_ids"]
        if response.status == 400:
            for passcode in batch:
                cache[str(passcode)] = {"konami_id": None, "ygoprodeck": False, "checked_at": _now(),
                                        "reason": "unknown to YGOPRODeck"}
            return
        if response.status != 200:
            return  # not cached: tried again next run
        try:
            cards = json.loads(response.body).get("data") or []
        except ValueError:
            return
        found = {}
        for card in cards:
            misc = (card.get("misc_info") or [{}])[0]
            found[int(card.get("id"))] = misc.get("konami_id")
        for passcode in batch:
            cache[str(passcode)] = {"konami_id": found.get(passcode), "ygoprodeck": passcode in found,
                                    "checked_at": _now()}

    # ---- 2. Konami card page -> print rows

    async def konami_prints(self, konami_id: int, budget: Optional[int] = None) -> Optional[List[KonamiPrint]]:
        cache = self.index.data["konami_cards"]
        cached = cache.get(str(konami_id))
        if cached and _age_seconds(cached.get("fetched_at")) < KONAMI_MAX_AGE:
            return [KonamiPrint(*row) for row in cached.get("rows") or []]
        if self.konami_blocked or (budget is not None and self.lookups >= budget):
            return [KonamiPrint(*row) for row in cached["rows"]] if cached else None
        self.lookups += 1
        response = await self.fetcher.get(KONAMI_CARD_PAGE, {"ope": "2", "cid": str(konami_id), "request_locale": "en"})
        text = response.body.decode("utf-8", "replace") if response.status == 200 else ""
        if not looks_like_konami_card_page(text):
            # Bot protection, maintenance or a changed page: stop asking for this run.
            self.konami_blocked = f"Konami card database answered {response.status} without print rows"
            return [KonamiPrint(*row) for row in cached["rows"]] if cached else None
        rows = parse_konami_card_page(text)
        cache[str(konami_id)] = {"fetched_at": _now(),
                                 "rows": [[r.art_id, r.set_code, r.rarity, r.pack, r.date] for r in rows]}
        return rows

    # ---- 3. art id -> image URL

    async def manifest(self, budget: Optional[int] = None) -> Optional[Dict[str, Dict[str, str]]]:
        if self._manifest is not None or self.manifest_failed:
            return self._manifest
        cached = None
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as handle:
                cached = json.load(handle)
        except (OSError, ValueError):
            cached = None
        if cached and _age_seconds(cached.get("fetched_at")) < MANIFEST_MAX_AGE:
            self._manifest = cached.get("cards") or {}
            return self._manifest
        if budget is not None and self.lookups >= budget:
            return (cached or {}).get("cards") if cached else None  # not remembered: fetched when allowed
        self.lookups += 1
        self.manifest_failed = True  # until it parses: one try per run
        response = await self.fetcher.get(YGORESOURCES_MANIFEST, max_bytes=MANIFEST_MAX_BYTES)
        if response.status == 200:
            try:
                slim = slim_manifest(json.loads(response.body))
            except ValueError:
                slim = None
            if slim:
                _write_json(self.manifest_path, {"fetched_at": _now(), "source": YGORESOURCES_MANIFEST,
                                                 "cards": slim})
                self._manifest = slim
                self.manifest_failed = False
                return slim
        self._manifest = (cached or {}).get("cards") if cached else None
        return self._manifest

    async def art_url(self, konami_id: int, art_id: int, budget: Optional[int] = None) -> Optional[str]:
        manifest = await self.manifest(budget)
        if not manifest:
            return None
        return (manifest.get(str(konami_id)) or {}).get(str(art_id))
