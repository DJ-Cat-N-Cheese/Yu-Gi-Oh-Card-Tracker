"""Card image sync (#621): the right image file for every printing.

Replaces the old "Download all images" buttons. Every image file the app can
show is named after an *image id*: ``data/images/<image_id>.jpg`` (the small
image used in lists and grids) and ``data/images/<image_id>_high.jpg`` (the
large one used in detail views). Those paths stay as they were; this module
only decides, per image id, where the right picture comes from and fetches the
files that are missing.

Sources, per image id:

* **YGOPRODeck** (``images.ygoprodeck.com``): every artwork in the catalog's
  ``card_images`` (including alternate artworks, which have their own id).
* **Yugipedia** (``ms.yugipedia.com``, via the MediaWiki API): artworks whose
  catalog URL already points at Yugipedia (cards imported from Yugipedia), and
  printing-specific image ids that YGOPRODeck has no picture for (ids that
  only printings or collection entries reference). Those are looked up by
  card name, set code, region and rarity (Yugipedia's file names follow
  ``<Name>-<SET>-<REGION>-<RARITY>-<EDITION>[-<ART>].png``).

What it never does: delete or overwrite a valid local file. Files it cannot
resolve stay as they are and are listed as ``local_only`` in the report (copy
them from another install with ``GET /api/v1/images/{filename}``).

It is polite: a configurable User-Agent naming the app, low concurrency, a
minimum interval per host, backoff on 429/503 (honouring ``Retry-After``),
and ``maxlag`` on every MediaWiki API call. It is resumable: valid files are
skipped (size and image-type check), and Yugipedia lookups are cached in the
index file ``data/image_sources.json``, which also records the source, URL
and attribution of every image fetched.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import shutil
import tempfile
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple
from urllib.parse import urlsplit

from src.core import rarities
from src.core.file_locks import lock_for
from src.services.art_sources import CODE_RE
from src.services.sources import reason as plain_reason

logger = logging.getLogger(__name__)

IMAGES_DIR = os.path.join("data", "images")
INDEX_FILE = os.path.join("data", "image_sources.json")
LANGUAGES = ("en", "de", "fr", "it", "pt")
SCHEMA_VERSION = 1

DEFAULT_USER_AGENT = (
    "OpenYuGi/1.0 (self-hosted Yu-Gi-Oh! collection manager; card image sync; "
    "+https://github.com/DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker)"
)
USER_AGENT_ENV = "OPENYUGI_IMAGE_SYNC_USER_AGENT"

YGOPRODECK_HOSTS = {"images.ygoprodeck.com"}
YUGIPEDIA_HOSTS = {"ms.yugipedia.com", "yugipedia.com"}
YUGIPEDIA_API = "https://yugipedia.com/api.php"
YUGIPEDIA_FILE_PAGE = "https://yugipedia.com/wiki/File:"
KONAMI_CARD_URL = "https://www.db.yugioh-card.com/yugiohdb/card_search.action?ope=2&request_locale=en&cid="

MAX_IMAGE_BYTES = 15 * 1024 * 1024
SMALL_WIDTH = 168  # YGOPRODeck's cards_small width; used when scaling a Yugipedia original
MAX_LIST = 500  # entries per list in a report
NO_KONAMI_ROWS = "no stored Konami print rows (the app does not read Konami's card pages)"
NO_IMAGE_ID = "no image id in the catalog"

ATTRIBUTION = {
    "ygoprodeck": "Card image from YGOPRODeck (images.ygoprodeck.com). Card artwork © Konami.",
    "ygoresources": "Artwork from YGOResources (artworks.ygoresources.com); art version from the official "
                    "Konami card database. Card artwork © Konami.",
    "yugipedia": "Card image from Yugipedia (yugipedia.com). Card artwork © Konami.",
}
SOURCES = ("ygoprodeck", "ygoresources", "yugipedia")

EDITION_RANK = {"1E": 0, "UE": 1, "LE": 2}

FILENAME_RE = re.compile(r"^(?P<id>[0-9]{1,12})(?P<high>_high)?\.(?P<ext>jpg|png)$")


# --------------------------------------------------------------------------- HTTP


@dataclass
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


unanswered: ContextVar[Optional[List[str]]] = ContextVar("unanswered", default=None)


def note_error(error: BaseException) -> None:
    """Tell whoever wants a picture that its site gave no answer at all, not even that there is none."""
    import aiohttp

    told = unanswered.get()
    causes = (error, error.__cause__)
    if told is not None and any(isinstance(one, (aiohttp.ClientError, TimeoutError)) and not isinstance(one, ValueError) for one in causes):
        told.append(type(error).__name__)


class HttpClient(Protocol):
    async def get(self, url: str, params: Optional[Mapping[str, Any]] = None,
                  max_bytes: int = MAX_IMAGE_BYTES) -> HttpResponse: ...


MAX_REDIRECTS = 4


class WrongAddress(ValueError):
    """The picture is somewhere the client may not ask."""


class AiohttpClient:
    """The real HTTP client: one session, a User-Agent, a timeout and a body cap."""

    def __init__(self, user_agent: str, timeout: float = 30.0, allowed: Optional[Callable[[str], bool]] = None):
        self.allowed = allowed  # with it, every address is checked, also after a redirect
        self.user_agent = user_agent
        self.timeout = timeout
        self._session = None

    async def get(self, url: str, params: Optional[Mapping[str, Any]] = None,
                  max_bytes: int = MAX_IMAGE_BYTES) -> HttpResponse:
        """``WrongAddress`` if ``allowed`` does not take the address, or one that it leads on to."""
        import aiohttp
        from yarl import URL

        from src.services.remote_picture import public_connector  # a card of one's own can name any address

        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=public_connector(),
                headers={"User-Agent": self.user_agent}, timeout=aiohttp.ClientTimeout(total=self.timeout))
        if self.allowed is not None:
            for _ in range(MAX_REDIRECTS + 1):
                if not self.allowed(url):
                    raise WrongAddress(f"Refusing to load from {urlsplit(url).hostname}")
                async with self._session.get(url, params=params, allow_redirects=False) as response:
                    if response.status not in (301, 302, 303, 307, 308) or not response.headers.get("Location"):
                        return await self._read(response, max_bytes)
                    url, params = str(response.url.join(URL(response.headers["Location"]))), None
            raise WrongAddress("The address leads on to too many others")
        async with self._session.get(url, params=params, allow_redirects=True) as response:
            return await self._read(response, max_bytes)

    @staticmethod
    async def _read(response: Any, max_bytes: int) -> HttpResponse:
        # read(n) returns what has arrived so far, not n bytes: read until the end or the cap.
        chunks: List[bytes] = []
        size = 0
        async for chunk in response.content.iter_chunked(64 * 1024):
            chunks.append(chunk)
            size += len(chunk)
            if size > max_bytes:
                break
        return HttpResponse(response.status, dict(response.headers), b"".join(chunks))

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None


SITE_NAMES = {"ygoprodeck": "YGOPRODeck", "yugipedia": "Yugipedia", "ygoresources": "YGOResources", "konami": "Konami"}


class Stopped(RuntimeError):
    """A person stopped the run while a site was not answering."""


class PoliteFetcher:
    """Per-host minimum interval and concurrency, retries with backoff on 429/5xx."""

    def __init__(self, client: HttpClient, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 clock: Callable[[], float] = time.monotonic, host_limits: Optional[Dict[str, Tuple[int, float]]] = None,
                 retries: int = 4, max_backoff: float = 60.0, allow_other: bool = False, slow_after: float = 10.0):
        self.client = client
        self.slow_after = slow_after
        self.on_slow: Optional[Callable[[Optional[str]], None]] = None  # the site waited for, then None
        self.stopped: Callable[[], bool] = lambda: False  # asked once a second while a request takes long
        self.sleep = sleep
        self.clock = clock
        # host group -> (concurrency, minimum seconds between request starts)
        self.host_limits = host_limits or {"ygoprodeck": (4, 0.1), "yugipedia": (1, 1.0),
                                           "ygoresources": (2, 0.5), "konami": (1, 6.0)}
        self.retries = retries
        self.max_backoff = max_backoff
        self.allow_other = allow_other  # the views' on-demand downloads may use other hosts
        self._semaphores: Dict[str, asyncio.Semaphore] = {}
        self._last_start: Dict[str, float] = {}
        self._locks: Dict[str, asyncio.Lock] = {}
        self.requests: List[str] = []  # URLs requested, for reports and tests

    @staticmethod
    def group(url: str) -> str:
        host = (urlsplit(url).hostname or "").lower()
        if host in YGOPRODECK_HOSTS or host.endswith(".ygoprodeck.com"):
            return "ygoprodeck"
        if host in YUGIPEDIA_HOSTS or host.endswith(".yugipedia.com"):
            return "yugipedia"
        if host == "ygoresources.com" or host.endswith(".ygoresources.com"):
            return "ygoresources"
        if host == "www.db.yugioh-card.com":
            return "konami"
        return "other"

    async def _wait_turn(self, group: str, interval: float) -> None:
        lock = self._locks.setdefault(group, asyncio.Lock())
        async with lock:
            last = self._last_start.get(group)
            now = self.clock()
            if last is not None and now - last < interval:
                await self.sleep(interval - (now - last))
            self._last_start[group] = self.clock()

    async def get(self, url: str, params: Optional[Mapping[str, Any]] = None,
                  max_bytes: int = MAX_IMAGE_BYTES) -> HttpResponse:
        group = self.group(url)
        if group == "other" and not self.allow_other:
            raise ValueError(f"Refusing to fetch from an unknown host: {urlsplit(url).hostname}")
        concurrency, interval = self.host_limits.get(group, (2, 0.5))
        semaphore = self._semaphores.setdefault(group, asyncio.Semaphore(concurrency))
        attempt = 0
        async with semaphore:
            while True:
                await self._wait_turn(group, interval)
                self.requests.append(url)
                response = await self._answer(group, url, params, max_bytes)
                lagged = group == "yugipedia" and _is_maxlag(response)
                if response.status not in (429, 500, 502, 503, 504) and not lagged:
                    return response
                attempt += 1
                if attempt > self.retries:
                    return response
                await self.sleep(_backoff(response, attempt, self.max_backoff))

    async def _answer(self, group: str, url: str, params: Optional[Mapping[str, Any]], max_bytes: int) -> HttpResponse:
        """One request. If it takes long, ``on_slow`` hears which site it is."""
        if self.on_slow is None:
            return await self.client.get(url, params, max_bytes=max_bytes)
        request = asyncio.ensure_future(self.client.get(url, params, max_bytes=max_bytes))
        slow = False
        try:
            wait = self.slow_after
            while not (await asyncio.wait({request}, timeout=wait))[0]:
                if self.stopped():
                    raise Stopped("Stopped")
                if not slow:
                    slow, wait = True, min(1.0, self.slow_after)
                    self.on_slow(SITE_NAMES.get(group) or urlsplit(url).hostname)
            return request.result()
        finally:
            request.cancel()  # nothing happens if it is done
            if slow:
                self.on_slow(None)


def _is_maxlag(response: HttpResponse) -> bool:
    if response.status != 200 or not response.body.startswith(b"{"):
        return False
    try:
        data = json.loads(response.body)
    except ValueError:
        return False
    return isinstance(data, dict) and (data.get("error") or {}).get("code") == "maxlag"


def _backoff(response: HttpResponse, attempt: int, cap: float) -> float:
    retry_after = (response.headers or {}).get("Retry-After") or (response.headers or {}).get("retry-after")
    if retry_after:
        try:
            return min(cap, max(1.0, float(retry_after)))
        except ValueError:
            pass
    return min(cap, 2.0 ** attempt)


# --------------------------------------------------------------------------- image checks


def image_info(data: bytes) -> Optional[Tuple[str, int, int]]:
    """(format, width, height) if ``data`` is a complete JPEG/PNG/WebP/GIF image, else None."""
    if not data:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").upper()
            size = img.size
            img.verify()
        if fmt not in ("JPEG", "PNG", "WEBP", "GIF"):
            return None
        with Image.open(io.BytesIO(data)) as img:
            img.load()  # catches truncated files that verify() lets through
        return fmt, size[0], size[1]
    except Exception:
        return None


def file_is_valid(path: str) -> bool:
    try:
        if os.path.getsize(path) == 0:
            return False
        with open(path, "rb") as handle:
            return image_info(handle.read()) is not None
    except OSError:
        return False


def to_jpeg(data: bytes, width: Optional[int] = None) -> bytes:
    """Re-encode as JPEG (the app serves ``.jpg``), optionally scaled to ``width``."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        img = img.convert("RGBA") if img.mode in ("P", "LA") else img
        if img.mode == "RGBA":
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[-1])
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")
        if width and img.width > width:
            height = round(img.height * width / img.width)
            img = img.resize((width, height), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=90)
        return out.getvalue()


NORMAL_WIDTH = 421  # what the largest tile needs on a sharp screen
REPLACED_DIR = ".replaced"  # inside the images folder: backups of files the sync replaced


def write_image(images_dir: str, filename: str, data: bytes, replace: bool = False) -> bool:
    """Write atomically. A valid existing file is kept, unless ``replace``: then it is first copied
    to ``<images>/.replaced/<name>.<time>`` (a backup), and replaced. Returns whether it wrote."""
    path = os.path.join(images_dir, filename)
    os.makedirs(images_dir, exist_ok=True)
    with lock_for(path):
        if os.path.exists(path) and file_is_valid(path):
            if not replace:
                return False
            backups = os.path.join(images_dir, REPLACED_DIR)
            os.makedirs(backups, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            shutil.copy2(path, os.path.join(backups, f"{filename}.{stamp}"))
        fd, temp = tempfile.mkstemp(prefix=".sync-", suffix=".part", dir=images_dir)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.chmod(temp, 0o644)  # like the other image files (mkstemp makes 0600)
            os.replace(temp, path)
        except BaseException:
            if os.path.exists(temp):
                os.remove(temp)
            raise
    return True


LEAST_WIDTH = 100  # the pictures that the sources of the catalog have are wider


def _is_linked(image_id: int, url: str) -> bool:
    """The owner chose this address, for a card of their own: any size is right."""
    from src.services.sources import SourceClient
    from src.services.ygo_api import ygo_service

    try:
        SourceClient.source_for(url)
    except ValueError:
        return True
    doc, _ = ygo_service.overlay.load_with_fallback()
    own = (entry.get("card") for cards in doc["languages"].values() for entry in (cards.get("cards") or {}).values())
    return any(image_id in (card.get("id"), *(image.get("id") for image in card.get("card_images") or [])) for card in own if card)


def store_picture(images_dir: str, filename: str, body: bytes, high: bool, url: str) -> bool:
    """Keep a downloaded card picture as the pages show it: JPEG, the small one not too wide. False: it is not a
    complete picture, or too small to be a card of the catalog."""
    info = image_info(body) if len(body) <= MAX_IMAGE_BYTES else None
    if info is None or info[1] < LEAST_WIDTH and not _is_linked(validate_image_filename(filename)[0], url):
        return False
    width = None if high else NORMAL_WIDTH  # some sources only have the original
    fits = info[0] == "JPEG" and (width is None or info[1] <= width)
    write_image(images_dir, filename, body if fits else to_jpeg(body, width))
    return True


# The views fetch a page of images while the user waits: higher limits for YGOPRODeck's CDN.
VIEW_HOST_LIMITS = {"ygoprodeck": (8, 0.05), "yugipedia": (1, 1.0), "ygoresources": (2, 0.5), "konami": (1, 6.0),
                    "other": (2, 0.5)}


async def fetch_images(images_dir: str, url_map: Mapping[int, str], high: bool,
                       progress: Optional[Callable[[float], None]] = None) -> Dict[int, bool]:
    """On-demand downloads for the views (#621 R1-06): polite fetcher with the app's User-Agent,
    complete-image check, JPEG on disk, atomic write that never replaces a valid file. A picture that cannot be had,
    also one without a number (an old scan can lack it), is ``False`` and never stops the others."""
    from src.services.async_utils import io_bound

    client = AiohttpClient(configured_user_agent())
    fetcher = PoliteFetcher(client, host_limits=VIEW_HOST_LIMITS, retries=2, max_backoff=10.0, allow_other=True)
    results: Dict[int, bool] = {}
    done = 0

    async def one(image_id: int, url: str) -> None:
        nonlocal done
        ok = False
        try:
            filename = image_filename(image_id, high)
            response = await fetcher.get(url)
            ok = response.status == 200 and await io_bound(store_picture, images_dir, filename, response.body, high, url)
            if not ok:
                logger.warning("Image %s from %s: HTTP %s, not a complete image of a card", image_id, url, response.status)
        except Exception as exc:  # one bad image must not stop the page
            logger.warning("Image %s from %s failed: %s", image_id, url, exc)
            note_error(exc)
        results[image_id] = ok
        done += 1
        if progress:
            progress(done / max(1, len(url_map)))

    try:
        await asyncio.gather(*(one(i, u) for i, u in url_map.items() if u))
    finally:
        await client.close()
    return results


def image_filename(image_id: int, high: bool) -> str:
    return f"{int(image_id)}{'_high' if high else ''}.jpg"


def validate_image_filename(filename: str) -> Tuple[int, bool]:
    """Strict check for ``<digits>[_high].jpg|png``; raises ValueError otherwise."""
    match = FILENAME_RE.match(filename or "")
    if not match:
        raise ValueError("Invalid image file name (expected <image_id>.jpg or <image_id>_high.jpg)")
    return int(match.group("id")), bool(match.group("high"))


# --------------------------------------------------------------------------- Yugipedia names


def yugipedia_name(card_name: str) -> str:
    """Yugipedia's file-name form of a card name: letters and digits only."""
    return "".join(ch for ch in card_name if ch.isalnum())


def split_set_code(set_code: str) -> Optional[Tuple[str, str]]:
    """``RA03-EN019`` -> (``RA03``, ``EN``); a code without region (``LOB-001``) -> (``LOB``, ``EN``)."""
    match = CODE_RE.match((set_code or "").strip())
    if not match:
        return None
    region = (match.group("region") or "EN").upper()
    return match.group("prefix").upper(), region


def rarity_abbr(rarity: Optional[str], rarity_code: Optional[str]) -> Optional[str]:
    """Yugipedia's rarity abbreviation. The rarity name wins: YGOPRODeck's codes differ
    from Yugipedia's for several rarities (``(PS)`` is Yugipedia's ``PlScR``)."""
    named = rarities.find(rarity)
    if named:
        return named.yugipedia_short
    code = (rarity_code or "").strip().strip("()").strip()
    return code or None


def _art_suffix(name: str) -> str:
    """The artwork part of a Yugipedia file name (``-AA``, ``-2``), '' for the main artwork."""
    stem = name.rsplit(".", 1)[0]
    parts = stem.split("-")
    # Name-SET-REGION-RARITY-EDITION[-ART]
    return parts[5] if len(parts) > 5 else ""


def pick_yugipedia_file(prefix: str, rarity: Optional[str], files: Sequence[Mapping[str, Any]],
                        alternate: bool = False) -> Tuple[Optional[Mapping[str, Any]], List[str]]:
    """Choose the file for one printing among ``allimages`` results.

    Returns (file, []) when exactly one artwork matches the rarity (best edition
    wins), or (None, candidates) when several artworks match (ambiguous) or
    none does (empty list). ``alternate``: the printing's main artwork already
    has its own (YGOPRODeck) image id, so this id is the printing's other
    artwork; with exactly two artworks (main and one ``-AA``/``-2``), that one.
    """
    pattern = re.compile(re.escape(prefix) + r"-(?P<rar>[A-Za-z0-9']+)(?:-(?P<ed>[A-Z0-9]+))?(?:-(?P<art>[A-Za-z0-9]+))?\.(png|jpg|jpeg)$")
    groups: Dict[str, List[Tuple[int, Mapping[str, Any]]]] = {}
    for item in files:
        match = pattern.match(item.get("name") or "")
        if not match:
            continue
        if rarity and match.group("rar") != rarity:
            continue
        edition = match.group("ed") or ""
        if edition in ("OP", "DT", "PP"):  # official proxies and similar
            continue
        art = match.group("art") or ""
        groups.setdefault(art, []).append((EDITION_RANK.get(edition, 5), item))
    if alternate and len(groups) == 2 and "" in groups:
        groups = {art: entries for art, entries in groups.items() if art}
    if len(groups) == 1:
        ranked = sorted(next(iter(groups.values())), key=lambda pair: (pair[0], pair[1].get("name")))
        return ranked[0][1], []
    candidates = sorted(item.get("name") for entries in groups.values() for _, item in entries)
    return None, candidates


# --------------------------------------------------------------------------- planning


@dataclass
class Printing:
    language: str
    set_code: str
    rarity: str
    rarity_code: Optional[str] = None
    variant_id: Optional[str] = None
    origin: str = "catalog"  # or "collection:<file>"
    alternate: bool = False  # the same printing also lists the card's catalog artwork
    group_ids: Tuple[int, ...] = ()  # every image id the catalog lists for this set code and rarity

    def brief(self) -> Dict[str, Any]:
        return {"language": self.language, "set_code": self.set_code, "rarity": self.rarity,
                "origin": self.origin}


@dataclass
class Target:
    """One image id the app can show."""

    image_id: int
    card_id: Optional[int] = None
    card_name: Optional[str] = None
    ygoprodeck: Optional[Tuple[str, str]] = None  # (small url, large url)
    yugipedia_url: Optional[Tuple[str, str]] = None  # (large url, small url) from the catalog
    printings: List[Printing] = field(default_factory=list)
    artwork: bool = False  # listed in a card's card_images
    catalog_artworks: Tuple[int, ...] = ()  # the card's own artworks (card_images ids)

    def source(self) -> Optional[str]:
        if self.ygoprodeck:
            return "ygoprodeck"
        if self.yugipedia_url:
            return "yugipedia"
        if self.printings and self.card_id:
            return "lookup"  # printing-specific: Konami art id, then Yugipedia, then YGOPRODeck
        return None


@dataclass
class Plan:
    targets: Dict[int, Target]
    printings_total: int
    printing_image: List[Tuple[Printing, Optional[int], Optional[int], Optional[str]]]  # (printing, image id, card id, name)
    cards: int
    languages: List[str]
    artworks_of: Dict[int, Tuple[int, ...]] = field(default_factory=dict)  # card id -> catalog artwork ids


def _host(url: Optional[str]) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def build_plan(catalog: Mapping[str, Sequence[Any]], collections: Mapping[str, Any] = None) -> Plan:
    """Collect every image id from the catalog (all languages) and the collections."""
    targets: Dict[int, Target] = {}
    names: Dict[int, str] = {}
    printing_image: List[Tuple[Printing, Optional[int], Optional[int], Optional[str]]] = []
    languages = [lang for lang in LANGUAGES if lang in catalog] + [lang for lang in catalog if lang not in LANGUAGES]
    english = {getattr(c, "id", None): c for c in catalog.get("en", [])}
    cards_seen = set()
    groups_of: Dict[int, Dict[Tuple[str, str], Tuple[int, ...]]] = {}
    artworks_of: Dict[int, Tuple[int, ...]] = {}

    def target(image_id: int) -> Target:
        return targets.setdefault(int(image_id), Target(image_id=int(image_id)))

    for lang in languages:
        for card in catalog[lang]:
            cards_seen.add(card.id)
            name = getattr(english.get(card.id), "name", None) or card.name
            names.setdefault(card.id, name)
            images = list(card.card_images or [])
            for img in images:
                t = target(img.id if img.id is not None else card.id)
                t.artwork = True
                t.card_id = t.card_id or card.id
                t.card_name = t.card_name or name
                large, small = img.image_url or "", img.image_url_small or ""
                if _host(large) in YGOPRODECK_HOSTS or _host(small) in YGOPRODECK_HOSTS:
                    t.ygoprodeck = t.ygoprodeck or (small or large, large or small)
                elif _host(large) in YUGIPEDIA_HOSTS or _host(small) in YUGIPEDIA_HOSTS:
                    t.yugipedia_url = t.yugipedia_url or (large or small, small or large)
            # Without any artwork the app shows /images/<card id>.jpg (see the collection views).
            default_id = images[0].id if images else card.id
            artwork_ids = {img.id for img in images}
            # Printings (set code + rarity) that also list one of the card's catalog artworks.
            with_artwork = {(row.set_code, row.set_rarity) for row in card.card_sets or []
                            if (row.image_id if row.image_id is not None else default_id) in artwork_ids}
            group_lists: Dict[Tuple[str, str], List[int]] = {}
            for row in card.card_sets or []:
                ids = group_lists.setdefault((row.set_code, row.set_rarity), [])
                row_id = row.image_id if row.image_id is not None else default_id
                if row_id not in ids:
                    ids.append(row_id)
            groups = {key: tuple(ids) for key, ids in group_lists.items()}
            if lang == "en" or card.id not in groups_of:
                groups_of[card.id] = groups
                artworks_of[card.id] = tuple(artwork_ids)
            for s in card.card_sets or []:
                image_id = s.image_id if s.image_id is not None else default_id
                printing = Printing(lang, s.set_code, s.set_rarity, s.set_rarity_code, s.variant_id,
                                    alternate=image_id not in artwork_ids and (s.set_code, s.set_rarity) in with_artwork,
                                    group_ids=groups.get((s.set_code, s.set_rarity), (image_id,)))
                printing_image.append((printing, image_id, card.id, name))
                if image_id is not None:
                    t = target(image_id)
                    t.card_id = t.card_id or card.id
                    t.card_name = t.card_name or name
                    t.catalog_artworks = t.catalog_artworks or tuple(artwork_ids)
                    t.printings.append(printing)

    for filename, collection in (collections or {}).items():
        for card in getattr(collection, "cards", []) or []:
            for variant in card.variants or []:
                if variant.image_id is None:
                    continue
                t = target(variant.image_id)
                t.card_id = t.card_id or card.card_id
                t.card_name = t.card_name or names.get(card.card_id) or card.name
                t.catalog_artworks = t.catalog_artworks or artworks_of.get(card.card_id, ())
                if not t.artwork:
                    group = (groups_of.get(card.card_id) or {}).get((variant.set_code, variant.rarity)) or ()
                    if variant.image_id not in group:
                        group = tuple(group) + (variant.image_id,)
                    t.printings.append(Printing("en", variant.set_code, variant.rarity, None, variant.variant_id,
                                                origin=f"collection:{filename}", group_ids=group))

    return Plan(targets=targets, printings_total=len(printing_image), printing_image=printing_image,
                cards=len(cards_seen), languages=languages, artworks_of=artworks_of)


# --------------------------------------------------------------------------- index


# images: source, URL and attribution per file; lookups: Yugipedia answers; konami_ids: passcode ->
# Konami id; konami_cards: print rows per Konami card page; printings: art id per printing (variant);
# art_overrides: image id -> Konami art id set by hand, never changed by the sync.
INDEX_SECTIONS = ("images", "lookups", "konami_ids", "konami_cards", "printings", "art_overrides")


class SourceIndex:
    """``data/image_sources.json``: where every image came from, and the cached lookups."""

    def __init__(self, path: Optional[str] = None):
        self.path = path or INDEX_FILE
        self.data: Dict[str, Any] = {"schema_version": SCHEMA_VERSION, **{key: {} for key in INDEX_SECTIONS}}
        self.load()

    def load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                for key in INDEX_SECTIONS:
                    if isinstance(loaded.get(key), dict):
                        self.data[key] = dict(loaded[key])
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            logger.warning("Could not read %s (%s); starting a new index", self.path, exc)

    def save(self) -> None:
        folder = os.path.dirname(self.path) or "."
        os.makedirs(folder, exist_ok=True)
        with lock_for(self.path):
            fd, temp = tempfile.mkstemp(prefix=".image_sources.", suffix=".tmp", dir=folder)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(self.data, handle, indent=1, sort_keys=True)
                os.replace(temp, self.path)
            except BaseException:
                if os.path.exists(temp):
                    os.remove(temp)
                raise

    def record(self, filename: str, source: str, url: str, data: bytes, page: Optional[str] = None,
               art: Optional[int] = None) -> None:
        entry = {
            "source": source, "url": url, "attribution": ATTRIBUTION.get(source, ""),
            "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if page:
            entry["page"] = page
        if art is not None:
            entry["art"] = art
        self.data["images"][filename] = entry

    def get(self, filename: str) -> Optional[Dict[str, Any]]:
        return self.data["images"].get(filename)

    def lookup(self, key: str) -> Optional[Dict[str, Any]]:
        return self.data["lookups"].get(key)

    def remember(self, key: str, value: Dict[str, Any]) -> None:
        self.data["lookups"][key] = {**value, "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


_INDEX_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _index_data(path: str) -> Dict[str, Any]:
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    cached = _INDEX_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
    except (OSError, ValueError):
        data = {}
    # Lookup for the views: (card id, set code, rarity, image id) -> art image id.
    arts: Dict[Tuple[int, str, str, int], int] = {}
    for entry in (data.get("printings") or {}).values():
        if entry.get("status") == "art_mismatch" and entry.get("art_id") and entry.get("konami_id"):
            arts[(entry["card_id"], entry["set_code"], entry["rarity"], entry["image_id"])] = \
                art_image_id(entry["konami_id"], entry["art_id"])
        elif entry.get("status") == "yugipedia" and entry.get("shown_image_id"):
            arts[(entry["card_id"], entry["set_code"], entry["rarity"], entry["image_id"])] = entry["shown_image_id"]
    data["_display"] = arts
    _INDEX_CACHE[path] = (mtime, data)
    return data


def _index_images(path: str) -> Dict[str, Any]:
    return _index_data(path).get("images") or {}


ART_IMAGE_BASE = 1_000_000_000  # 10-digit ids: never a passcode (8 digits) nor an app-made id (9 digits)
YUGIPEDIA_IMAGE_BASE = 2_000_000_000  # pictures of printings that Konami's database does not list (#628)


def yugipedia_image_id(file_name: str) -> int:
    """Stable image id for one Yugipedia file."""
    return YUGIPEDIA_IMAGE_BASE + int(hashlib.sha256(file_name.encode("utf-8")).hexdigest(), 16) % 100_000_000


def art_image_id(konami_id: int, art_id: int) -> int:
    """Stable image id for one Konami art of a card: data/images/<id>.jpg holds its picture."""
    return ART_IMAGE_BASE + int(konami_id) * 100 + int(art_id)


def display_image_id(card_id: Optional[int], set_code: Optional[str], rarity: Optional[str],
                     image_id: Optional[int], index_path: Optional[str] = None) -> Optional[int]:
    """The image id a view should show for a printing: the confirmed Konami art when the
    catalog's image is another art (and the sync has fetched that art's file), else ``image_id``."""
    if not image_id or not card_id:
        return image_id
    try:
        art = _index_data(index_path or INDEX_FILE).get("_display", {}).get((card_id, set_code, rarity, image_id))
        if art and os.path.exists(os.path.join(IMAGES_DIR, image_filename(art, False))):
            return art
    except Exception:  # a view must never fail over this
        pass
    return image_id


def source_of_url(url: Optional[str]) -> Optional[str]:
    group = PoliteFetcher.group(url) if url else "other"
    return group if group in ATTRIBUTION else None


def attribution_for(image_id: int, high: bool = False, index_path: Optional[str] = None,
                    fallback_url: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Source and attribution of an image, for the detail views (None if unknown).

    From the index for synced files; else from ``fallback_url`` (the catalog URL shown)."""
    images = _index_images(index_path or INDEX_FILE) if image_id else {}
    entry = images.get(image_filename(image_id, high)) or images.get(image_filename(image_id, not high)) if images else None
    if entry:
        return {"source": entry.get("source"), "url": entry.get("page") or entry.get("url"),
                "attribution": entry.get("attribution")}
    source = source_of_url(fallback_url)
    if source:
        return {"source": source, "url": fallback_url, "attribution": ATTRIBUTION[source]}
    return None


# --------------------------------------------------------------------------- the sync


@dataclass
class SyncOptions:
    dry_run: bool = True
    high_res: bool = False
    max_downloads: Optional[int] = None
    yugipedia: bool = True  # fall back to Yugipedia gallery files
    konami: bool = True  # look up art versions in the Konami card database
    max_lookups: Optional[int] = None  # network lookups (not image files) for this run; the rest next run
    user_agent: Optional[str] = None


class ImageSync:
    def __init__(self, fetcher: PoliteFetcher, images_dir: Optional[str] = None, index: Optional[SourceIndex] = None,
                 manifest_path: Optional[str] = None):
        self.fetcher = fetcher
        self.images_dir = images_dir or IMAGES_DIR
        self.index = index or SourceIndex()
        self.cancelled = False
        from src.services.art_sources import ArtSources

        self.art = ArtSources(fetcher, self.index, manifest_path=manifest_path)
        self.max_lookups: Optional[int] = None
        self.index.data.setdefault("printings", {})
        self.index.data.setdefault("art_overrides", {})

    def _budget_left(self) -> bool:
        return self.max_lookups is None or self.art.lookups < self.max_lookups

    def multi_art_cards(self, plan: Plan) -> List[int]:
        """Cards with more than one artwork (catalog or YGOResources), catalog ones first."""
        manifest = self.art._manifest or {}
        konami = self.index.data["konami_ids"]
        catalog_multi, manifest_multi = [], []
        for card_id, artworks in sorted(plan.artworks_of.items()):
            if len(artworks) > 1:
                catalog_multi.append(card_id)
                continue
            konami_id = (konami.get(str(card_id)) or {}).get("konami_id")
            if konami_id and len(manifest.get(str(konami_id)) or {}) > 1:
                manifest_multi.append(card_id)
        return catalog_multi + manifest_multi

    async def check_printing_arts(self, plan: Plan, options: SyncOptions) -> Dict[int, Dict[str, Any]]:
        """For every printing of a multi-art card that shows a catalog artwork: is it the art Konami
        lists for that printing? Keyed by position in ``plan.printing_image``.

        Konami art 1 is the passcode's image. A printing showing the passcode image is
        ``confirmed`` when Konami lists only art 1 for it, ``art_mismatch`` when it lists other art(s)
        only, ``ambiguous`` when several arts including art 1. A printing showing a YGOPRODeck
        alternate id is ``art_mismatch`` when Konami lists only art 1, else ``unverified`` (no
        source says which Konami art an alternate id is). ``pending``: page not fetched yet;
        ``unmatched``: no Konami row for the set code and rarity."""
        from src.services.art_sources import match_printing

        await self.art.manifest(self.max_lookups)
        by_card: Dict[int, List[int]] = {}
        for position, (_, image_id, card_id, _) in enumerate(plan.printing_image):
            if card_id is not None and image_id in plan.artworks_of.get(card_id, ()):
                by_card.setdefault(card_id, []).append(position)
        result: Dict[int, Dict[str, Any]] = {}
        check = self._report_art_check = {"cards": 0, "checked": 0, "pending": 0, "confirmed": 0,
                                          "unmatched_rarities": {}}
        saved_at = self.art.lookups
        for card_id in self.multi_art_cards(plan):
            positions = by_card.get(card_id)
            if not positions or self.cancelled:
                continue
            check["cards"] += 1
            if self.art.lookups - saved_at >= 10:
                self.index.save()
                saved_at = self.art.lookups
            konami_id = (self.index.data["konami_ids"].get(str(card_id)) or {}).get("konami_id")
            rows = await self.art.konami_prints(konami_id) if konami_id else None
            if rows is None:
                check["pending"] += 1
                why = ("no Konami id for this card" if not konami_id and str(card_id) in self.index.data["konami_ids"]
                       else NO_KONAMI_ROWS if konami_id else "Konami id not looked up yet (lookup budget)")
                status = "unverified" if konami_id or str(card_id) in self.index.data["konami_ids"] else "pending"
                for position in positions:
                    result[position] = {"status": status, "detail": {"reason": why}}
                continue
            check["checked"] += 1
            for position in positions:
                printing, image_id, _, _ = plan.printing_image[position]
                match = match_printing(rows, printing.set_code, printing.rarity)
                arts = sorted(match.arts)
                detail: Dict[str, Any] = {"konami_id": konami_id, "arts": arts, "matched_by": match.how}
                if not arts:
                    status = "unmatched"
                    detail["konami_rarities"] = list(match.konami_rarities)
                    key = f"{printing.rarity} -> {', '.join(match.konami_rarities) or 'no row for the set code'}"
                    check["unmatched_rarities"][key] = check["unmatched_rarities"].get(key, 0) + 1
                elif image_id == card_id:
                    if arts == [1]:
                        status = "confirmed"
                    elif 1 in arts:
                        # Several arts: confirmed when the catalog lists one variant per art for this
                        # printing (the passcode image being art 1), else it is not known which.
                        status = "confirmed" if len(printing.group_ids) == len(arts) else "ambiguous"
                    else:
                        status = "art_mismatch"
                else:
                    status = "art_mismatch" if arts == [1] else "unverified"
                if status == "art_mismatch":
                    urls = {a: (await self.art.art_url(konami_id, a, self.max_lookups)) for a in arts}
                    detail["art_images"] = {str(a): u for a, u in urls.items() if u}
                    detail["reason"] = (f"shows art 1 (the passcode image); Konami lists art {', '.join(map(str, arts))}"
                                        if image_id == card_id else "shows an alternate art; Konami lists only art 1")
                result[position] = {"status": status, "detail": detail}
                if status == "confirmed":
                    check["confirmed"] += 1
                key = printing.variant_id or f"{card_id}|{printing.language}|{printing.set_code}|{printing.rarity}|{image_id}"
                self.index.data["printings"][key] = {
                    "card_id": card_id, "set_code": printing.set_code, "rarity": printing.rarity,
                    "language": printing.language, "image_id": image_id, "konami_id": konami_id,
                    "art_id": arts[0] if len(arts) == 1 else (1 if status == "confirmed" else None),
                    "arts": arts, "status": status,
                    "art_source": "konami", "matched_by": match.how}
        return result

    async def resolve_art(self, target: Target, options: SyncOptions) -> Dict[str, Any]:
        """Printing-specific image id: Konami art id -> YGOResources, else Yugipedia, else YGOPRODeck."""
        from src.services.art_sources import arts_for_printing, choose_art

        notes: List[str] = []
        konami_id = None
        known = (self.index.data["konami_ids"].get(str(target.card_id)) or {})
        if options.konami and target.card_id:
            if str(target.card_id) not in self.index.data["konami_ids"] and not self._budget_left():
                return {"status": "pending", "reason": "lookup budget of this run used up; run again to continue"}
            konami_id = (await self.art.konami_ids([target.card_id], self.max_lookups)).get(target.card_id)
            known = (self.index.data["konami_ids"].get(str(target.card_id)) or {})
            if not konami_id:
                notes.append("no Konami id for this passcode" if known else "Konami id not looked up yet")
        if konami_id:
            rows = await self.art.konami_prints(konami_id)
            if rows is None:
                notes.append(NO_KONAMI_ROWS)
            else:
                override = self.index.data["art_overrides"].get(str(target.image_id))
                arts: Dict[int, List[Printing]] = {}
                reasons: List[str] = []
                for printing in target.printings:
                    art, why = choose_art(arts_for_printing(rows, printing.set_code, printing.rarity),
                                          target.image_id, printing.group_ids, target.card_id, target.catalog_artworks)
                    if art:
                        arts.setdefault(art, []).append(printing)
                    else:
                        reasons.append(why)
                art_id = None
                how = "konami"
                if override is not None:
                    art_id, how = int(override), "manual override"
                elif len(arts) == 1:
                    art_id = next(iter(arts))
                elif len(arts) > 1:
                    return {"status": "ambiguous", "candidates": [f"Konami art {a}" for a in sorted(arts)],
                            "reason": "the printings sharing this image id have different Konami arts"}
                if art_id is not None:
                    for printing in target.printings:
                        key = printing.variant_id or f"{target.card_id}|{printing.set_code}|{printing.rarity}|{target.image_id}"
                        self.index.data["printings"][key] = {
                            "card_id": target.card_id, "set_code": printing.set_code, "rarity": printing.rarity,
                            "language": printing.language, "image_id": target.image_id, "konami_id": konami_id,
                            "art_id": art_id, "art_source": how}
                    url = await self.art.art_url(konami_id, art_id, self.max_lookups)
                    if url is None and self.art._manifest is None and not self._budget_left():
                        return {"status": "pending", "reason": "lookup budget of this run used up; run again to continue"}
                    if url:
                        return {"status": "found", "source": "ygoresources", "url": url, "konami_id": konami_id,
                                "art_id": art_id, "page": f"{KONAMI_CARD_URL}{konami_id}"}
                    notes.append(f"YGOResources has no image for Konami art {art_id}")
                elif reasons:
                    notes.append(reasons[0])
        if options.yugipedia and target.card_name:
            result = await self.resolve_lookup(target)
            if result.get("status") == "found":
                return {**result, "source": "yugipedia"}
            if result.get("status") == "pending":
                return result
            notes.append(result.get("reason") or "no Yugipedia image")
            if result.get("status") == "ambiguous" and not (target.image_id == target.card_id and known.get("ygoprodeck")):
                return {**result, "reason": "; ".join(notes)}
        if target.image_id == target.card_id and not target.catalog_artworks and known.get("ygoprodeck"):
            # A card the catalog has no artwork for, but YGOPRODeck knows: its image by passcode.
            return {"status": "found", "source": "ygoprodeck",
                    "small": f"https://images.ygoprodeck.com/images/cards_small/{target.card_id}.jpg",
                    "large": f"https://images.ygoprodeck.com/images/cards/{target.card_id}.jpg"}
        return {"status": "missing", "reason": "; ".join(notes) or "no source has an image for this printing"}

    # ---- Yugipedia lookups

    async def lookup_printing(self, card_name: str, printing: Printing) -> Dict[str, Any]:
        """Find the Yugipedia file for one printing (cached in the index)."""
        parts = split_set_code(printing.set_code)
        abbr = rarity_abbr(printing.rarity, printing.rarity_code)
        if not parts or not card_name:
            return {"status": "missing", "reason": "set code or card name cannot be mapped to a Yugipedia file name"}
        prefix = f"{yugipedia_name(card_name)}-{parts[0]}-{parts[1]}"
        key = f"{prefix}|{abbr or ''}{'|alt' if printing.alternate else ''}"
        cached = self.index.lookup(key)
        if cached:
            return cached
        if not self._budget_left():
            return {"status": "pending", "reason": "lookup budget of this run used up; run again to continue"}
        self.art.lookups += 1
        response = await self.fetcher.get(YUGIPEDIA_API, {
            "action": "query", "list": "allimages", "aiprefix": prefix + "-", "aiprop": "url|size|mime",
            "ailimit": "50", "format": "json", "maxlag": "5",
        })
        if response.status != 200:
            return {"status": "error", "reason": f"Yugipedia API answered {response.status}"}
        try:
            files = (json.loads(response.body).get("query") or {}).get("allimages") or []
        except ValueError:
            return {"status": "error", "reason": "Yugipedia API answer was not JSON"}
        chosen, candidates = pick_yugipedia_file(prefix, abbr, files, alternate=printing.alternate)
        if chosen:
            result = {"status": "found", "file": chosen["name"], "url": chosen["url"],
                      "page": YUGIPEDIA_FILE_PAGE + chosen["name"]}
        elif candidates:
            result = {"status": "ambiguous", "candidates": candidates[:20],
                      "reason": "several artworks on Yugipedia match this printing"}
        else:
            result = {"status": "missing", "reason": f"no Yugipedia image for {prefix} ({abbr or 'any rarity'})"}
        self.index.remember(key, result)
        return result

    async def resolve_lookup(self, target: Target) -> Dict[str, Any]:
        """Resolve a printing-only image id: every printing that uses it must agree on one file."""
        # The owner's own copy (a collection entry) first, then English printings.
        printings = sorted(target.printings, key=lambda p: (not p.origin.startswith("collection:"),
                                                            p.language != "en", p.set_code, p.rarity))
        found: Dict[str, Dict[str, Any]] = {}
        last: Dict[str, Any] = {"status": "missing", "reason": "no printing to look up"}
        for printing in printings[:4]:
            result = await self.lookup_printing(target.card_name or "", printing)
            last = result
            if result.get("status") == "found":
                found[result["file"]] = result
            elif result.get("status") in ("ambiguous", "error", "pending"):
                return result
        if len(found) == 1:
            return next(iter(found.values()))
        if len(found) > 1:
            arts = {_art_suffix(name) for name in found}
            if len(arts) == 1:
                # Same artwork, only the foil differs between the printings: take the first
                # printing's (the owner's copy if a collection uses this image id).
                first = next(iter(found.values()))
                return {**first, "note": "printings sharing this image id differ only in rarity; "
                                         f"used {first['file']}"}
            return {"status": "ambiguous", "candidates": sorted(found),
                    "reason": "the printings sharing this image id show different Yugipedia artworks"}
        return last

    # ---- files

    def _path(self, filename: str) -> str:
        return os.path.join(self.images_dir, filename)

    def _write(self, filename: str, data: bytes, replace: bool = False) -> bool:
        return write_image(self.images_dir, filename, data, replace=replace)

    async def _download(self, url: str) -> bytes:
        response = await self.fetcher.get(url)
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        if len(response.body) > MAX_IMAGE_BYTES:
            raise RuntimeError("image larger than 15 MB")
        if image_info(response.body) is None:
            raise RuntimeError("not a complete image")
        return response.body

    # ---- run

    def _needed(self, image_id: int, high_res: bool) -> List[Tuple[str, bool]]:
        names = [(image_filename(image_id, False), False)]
        if high_res:
            names.append((image_filename(image_id, True), True))
        return names

    async def run(self, plan: Plan, options: SyncOptions,
                  progress: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
        started = time.monotonic()
        report = _new_report(plan, options)
        resolved: Dict[int, Tuple[str, Dict[str, Any]]] = {}  # image id -> (source, info)
        unresolved: Dict[int, Dict[str, Any]] = {}
        self.max_lookups = options.max_lookups
        if options.konami:
            # Konami ids for every card (the art check needs them): batched, or one full list.
            passcodes = set(plan.artworks_of) | {t.card_id for t in plan.targets.values()
                                                 if t.source() == "lookup" and t.card_id}
            await self.art.konami_ids(passcodes, self.max_lookups)

        # 1. resolve every image id
        saved_at = self.art.lookups
        for looked, (image_id, target) in enumerate(sorted(plan.targets.items())):
            if progress:
                progress({"step": "Looking up", "done": looked, "total": len(plan.targets)})
            if self.art.lookups - saved_at >= 20:
                self.index.save()  # resumable even if the run is stopped
                saved_at = self.art.lookups
            source = target.source()
            if source == "ygoprodeck":
                resolved[image_id] = ("ygoprodeck", {"small": target.ygoprodeck[0], "large": target.ygoprodeck[1]})
            elif source == "yugipedia":
                large, small = target.yugipedia_url
                resolved[image_id] = ("yugipedia", {"large": large, "small": small, "page": None})
            elif source == "lookup":
                files_present = all(os.path.exists(self._path(n)) and file_is_valid(self._path(n))
                                    for n, _ in self._needed(image_id, options.high_res))
                if files_present and not self.index.get(image_filename(image_id, False)):
                    # Present already and not from a sync (e.g. an upload): kept, nothing to look up.
                    unresolved[image_id] = {"status": "local", "reason": "local file; no catalog URL"}
                    continue
                result = await self.resolve_art(target, options)
                if result.get("status") == "found":
                    found_source = result["source"]
                    if found_source == "ygoprodeck":
                        resolved[image_id] = ("ygoprodeck", {"small": result["small"], "large": result["large"]})
                    else:
                        resolved[image_id] = (found_source, {"large": result["url"], "small": None,
                                                             "page": result.get("page"), "art": result.get("art_id")})
                else:
                    unresolved[image_id] = result
            else:
                unresolved[image_id] = {"status": "missing", "reason": "no image URL and no printing to look up"}
            if self.cancelled:
                break
        else:
            if progress:
                progress({"step": "Looking up", "done": len(plan.targets), "total": len(plan.targets)})

        # 1b. which art every printing of a multi-art card has (Konami), before counting it
        art_status = await self.check_printing_arts(plan, options) if options.konami and not self.cancelled else {}

        # 1c. the confirmed arts the catalog's images do not show get their own files (stable ids)
        for checked in art_status.values():
            detail = checked["detail"]
            if checked["status"] == "art_mismatch" and len(detail.get("arts") or []) == 1:
                art = detail["arts"][0]
                url = (detail.get("art_images") or {}).get(str(art))
                art_id_img = art_image_id(detail["konami_id"], art)
                if url and art_id_img not in resolved:
                    resolved[art_id_img] = ("ygoresources", {"large": url, "small": None, "art": art,
                                                             "page": f"{KONAMI_CARD_URL}{detail['konami_id']}"})
                    plan.targets.setdefault(art_id_img, Target(image_id=art_id_img))
                    report["images"]["art_files"] += 1

        # 1d. a printing that Konami does not list shows the card's default art: Yugipedia's picture of it is better
        for position, checked in art_status.items():
            if checked["status"] != "unmatched" or not options.yugipedia or self.cancelled:
                continue
            printing, image_id, card_id, name = plan.printing_image[position]
            if image_id != card_id or len(printing.group_ids) > 1 or not name:
                continue
            try:
                found = await self.lookup_printing(name, printing)
            except Exception as exc:  # noqa: BLE001 - a better picture is not worth the run
                found = {"status": "error", "reason": str(exc)}
            if found.get("status") == "error":
                logger.warning("Yugipedia is not asked for further printings in this run: %s", found.get("reason"))
                break
            if found.get("status") != "found":
                continue
            shown = yugipedia_image_id(found["file"])
            if shown not in resolved:
                resolved[shown] = ("yugipedia", {"large": found["url"], "small": None, "page": found.get("page")})
                plan.targets.setdefault(shown, Target(image_id=shown))
                report["images"]["art_files"] += 1
            checked.update(status="yugipedia", shown_image_id=shown)
            key = printing.variant_id or f"{card_id}|{printing.language}|{printing.set_code}|{printing.rarity}|{image_id}"
            self.index.data["printings"][key].update(status="yugipedia", art_source="yugipedia", shown_image_id=shown)

        # 2. local state
        known = set(plan.targets)
        present = to_fetch = 0
        work: List[Tuple[int, str, bool, bool]] = []  # image id, file, large, replace
        overrides = self.index.data["art_overrides"]
        for image_id, (source, info) in sorted(resolved.items()):
            report["images"]["by_source"][source] += 1
            for filename, high in self._needed(image_id, options.high_res):
                path = self._path(filename)
                if os.path.exists(path) and file_is_valid(path):
                    recorded = self.index.get(filename)
                    planned_art = info.get("art")
                    if (recorded and planned_art is not None and recorded.get("art") is not None
                            and recorded.get("art") != planned_art and str(image_id) not in overrides):
                        # The sync wrote this file for another Konami art than the one now confirmed:
                        # replace it (the old file is kept under .replaced/). A changed URL or host
                        # alone never replaces a file.
                        report["images"]["replace"] += 1
                        _append(report["would_replace"] if options.dry_run else report["replaced"],
                                {"file": filename, "was_art": recorded.get("art"), "now_art": planned_art,
                                 "now": _planned_url(source, info, high)})
                        work.append((image_id, filename, high, True))
                        continue
                    present += 1
                    continue
                to_fetch += 1
                if os.path.exists(path):
                    report["images"]["repair"] += 1
                work.append((image_id, filename, high, False))
        for image_id, info in sorted(unresolved.items()):
            target = plan.targets[image_id]
            local = [n for n, _ in self._needed(image_id, options.high_res)
                     if os.path.exists(self._path(n)) and file_is_valid(self._path(n))]
            entry = {"image_id": image_id, "card_id": target.card_id, "name": target.card_name,
                     "printings": [p.brief() for p in target.printings[:5]], "reason": info.get("reason")}
            if local:
                report["images"]["local_only"] += 1
                _append(report["local_only"], {"files": local, **entry})
            elif info.get("status") == "ambiguous":
                report["images"]["ambiguous"] += 1
                _append(report["ambiguous"], {**entry, "candidates": info.get("candidates")})
            elif info.get("status") == "pending":
                report["images"]["pending"] += 1
                _append(report["pending"], entry)
            else:
                report["images"]["missing"] += 1
                _append(report["missing"], entry)
        # files on disk that no catalog entry or collection uses
        if os.path.isdir(self.images_dir):
            for name in sorted(os.listdir(self.images_dir)):
                match = FILENAME_RE.match(name)
                if match and int(match.group("id")) not in known and int(match.group("id")) < ART_IMAGE_BASE:
                    report["images"]["local_only_unreferenced"] += 1
                    _append(report["local_only"], {"files": [name], "reason": "not used by the catalog or a collection"})
        report["images"]["present_files"] = present
        report["images"]["files_to_fetch"] = to_fetch

        # 3. printings
        status_of: Dict[int, str] = {i: s for i, (s, _) in resolved.items()}
        for position, (printing, image_id, card_id, name) in enumerate(plan.printing_image):
            if image_id is None:
                report["printings"]["missing"] += 1
                report["printings"]["missing_reasons"][NO_IMAGE_ID] = \
                    report["printings"]["missing_reasons"].get(NO_IMAGE_ID, 0) + 1
                _append(report["printings_missing"], {"card_id": card_id, "name": name, **printing.brief(),
                                                      "reason": NO_IMAGE_ID})
                continue
            checked = art_status.get(position)
            if checked and checked["status"] == "art_mismatch" and len(checked["detail"].get("arts") or []) == 1:
                art_file = art_image_id(checked["detail"]["konami_id"], checked["detail"]["arts"][0])
                if art_file in resolved:  # the views show this art's own file for the printing
                    report["printings"]["by_source"][resolved[art_file][0]] += 1
                    report["printings"]["art_applied"] += 1
                    _append(report["printings_art_mismatch"], {"card_id": card_id, "name": name, **printing.brief(),
                                                               "image_id": image_id, "shown_image_id": art_file,
                                                               "applied": True, **checked["detail"]})
                    continue
            if checked and checked["status"] == "yugipedia":
                report["printings"]["by_source"]["yugipedia"] += 1
                report["printings"]["yugipedia_fallback"] += 1
                _append(report["printings_yugipedia"], {"card_id": card_id, "name": name, **printing.brief(), "image_id": image_id,
                                                        "shown_image_id": checked["shown_image_id"], **checked["detail"]})
                continue
            if checked and checked["status"] != "confirmed":
                # Multi-art card: the printing counts as resolved only once its art is confirmed.
                kind = checked["status"]
                report["printings"][kind] += 1
                if kind in ("art_mismatch", "ambiguous", "unmatched"):
                    _append(report["printings_" + kind], {"card_id": card_id, "name": name, **printing.brief(),
                                                          "image_id": image_id, **checked["detail"]})
                continue
            source = status_of.get(image_id)
            if source:
                report["printings"]["by_source"][source] += 1
                continue
            info = unresolved.get(image_id, {})
            kind = "local_only" if any(os.path.exists(self._path(n)) for n, _ in self._needed(image_id, False)) \
                else (info.get("status") if info.get("status") in ("ambiguous", "pending") else "missing")
            report["printings"][kind] += 1
            if kind == "missing":
                reason = info.get("reason") or "unresolved"
                reasons = report["printings"]["missing_reasons"]
                reasons[_reason_key(reason)] = reasons.get(_reason_key(reason), 0) + 1
                _append(report["printings_missing"], {"card_id": card_id, "name": name, **printing.brief(),
                                                      "image_id": image_id, "reason": reason})

        # 4. download
        if not options.dry_run:
            budget = options.max_downloads
            done = 0
            yugipedia_cache: Dict[int, bytes] = {}
            for image_id, filename, high, replace in work:
                if self.cancelled or (budget is not None and report["download"]["downloaded"] >= budget):
                    report["download"]["stopped_early"] = True
                    break
                source, info = resolved[image_id]
                try:
                    if source == "ygoprodeck":
                        url = info["large"] if high else info["small"]
                        data = await self._download(url)
                        if image_info(data)[0] != "JPEG":
                            data = to_jpeg(data)
                        page = None
                    else:
                        url = info["large"]
                        if image_id not in yugipedia_cache:
                            yugipedia_cache[image_id] = await self._download(url)
                        original = yugipedia_cache[image_id]
                        data = to_jpeg(original, None if high else SMALL_WIDTH)
                        page = info.get("page")
                    if self._write(filename, data, replace=replace):
                        self.index.record(filename, source, url, data, page, art=info.get("art"))
                        report["download"]["downloaded"] += 1
                        report["download"]["by_source"][source] += 1
                    else:
                        report["download"]["skipped_existing"] += 1
                except Exception as exc:  # network errors, bad images: report and go on
                    report["download"]["failed"] += 1
                    _append(report["failed"], {"file": filename, "source": source, "error": str(exc)[:200]})
                done += 1
                if progress:
                    progress({"done": done, "total": len(work), "file": filename})
                if done % 50 == 0:
                    self.index.save()
        self.index.save()
        report["art_check"] = getattr(self, "_report_art_check", report["art_check"])
        groups = [PoliteFetcher.group(u) for u in self.fetcher.requests]
        report["requests"] = {"total": len(groups), "lookups": self.art.lookups,
                              **{g: groups.count(g) for g in ("ygoprodeck", "konami", "ygoresources", "yugipedia")}}
        report["seconds"] = round(time.monotonic() - started, 1)
        report["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        report["cancelled"] = self.cancelled
        return report


def _planned_url(source: str, info: Mapping[str, Any], high: bool) -> Optional[str]:
    """The URL the sync would fetch this file from (as recorded in the index)."""
    if source == "ygoprodeck":
        return info.get("large") if high else info.get("small")
    return info.get("large")


def _reason_key(reason: str) -> str:
    """Group reasons for the counts: the first source's reason, without card details."""
    first = reason.split(";")[0].strip()
    if first.startswith("no Yugipedia image for"):
        return "no Yugipedia image for this printing"
    if first.startswith("several arts ("):
        return "several Konami arts for this printing"
    return first


def _append(items: List[Any], item: Any) -> None:
    if len(items) < MAX_LIST:
        items.append(item)


def _new_report(plan: Plan, options: SyncOptions) -> Dict[str, Any]:
    zero = lambda: {source: 0 for source in SOURCES}  # noqa: E731
    return {
        "dry_run": options.dry_run, "high_res": options.high_res,
        "catalog": {"languages": plan.languages, "cards": plan.cards, "printings": plan.printings_total,
                    "image_ids": len(plan.targets)},
        "images": {"by_source": zero(), "missing": 0, "ambiguous": 0, "pending": 0, "local_only": 0, "replace": 0, "art_files": 0,
                   "local_only_unreferenced": 0, "present_files": 0, "files_to_fetch": 0, "repair": 0},
        "printings": {"by_source": zero(), "missing": 0, "ambiguous": 0, "pending": 0, "local_only": 0,
                      "art_mismatch": 0, "unverified": 0, "unmatched": 0, "art_applied": 0, "yugipedia_fallback": 0,
                      "missing_reasons": {}},
        "art_check": {"cards": 0, "checked": 0, "pending": 0, "confirmed": 0, "unmatched_rarities": {}},
        "download": {"downloaded": 0, "by_source": zero(), "failed": 0, "skipped_existing": 0, "stopped_early": False},
        "missing": [], "ambiguous": [], "pending": [], "local_only": [], "printings_missing": [], "failed": [],
        "printings_art_mismatch": [], "printings_ambiguous": [], "printings_unmatched": [], "printings_yugipedia": [],
        "would_replace": [], "replaced": [],
        "attribution": ATTRIBUTION,
        "notes": [
            "Files are never deleted. A valid file is only replaced when the sync wrote it for another Konami "
            "art than the confirmed one (a copy is kept in .replaced/); unresolvable files are listed as local_only.",
            "Copy local_only files from another install with GET /api/v1/images/{filename}.",
        ],
    }


def configured_user_agent(explicit: Optional[str] = None) -> str:
    value = (explicit or os.environ.get(USER_AGENT_ENV) or "").strip()
    if not value:
        try:
            from src.core.config import config_manager

            value = str(config_manager.config.get("image_sync_user_agent") or "").strip()
        except Exception:
            value = ""
    value = value or DEFAULT_USER_AGENT
    if not value.startswith("OpenYuGi"):
        value = f"OpenYuGi/1.0 {value}"
    return value[:300]


MAX_LOOKUPS_ENV = "OPENYUGI_IMAGE_SYNC_MAX_LOOKUPS"


def configured_max_lookups() -> Optional[int]:
    """Default lookup budget per run (``OPENYUGI_IMAGE_SYNC_MAX_LOOKUPS``; 0: only cached answers)."""
    value = (os.environ.get(MAX_LOOKUPS_ENV) or "").strip()
    return int(value) if value.isdigit() else None


# --------------------------------------------------------------------------- job (one at a time)


class SyncJob:
    """The app-wide sync: one run at a time, status and last report for the UI and the API."""

    def __init__(self):
        self.running = False
        self.status: Dict[str, Any] = {"state": "idle"}
        self.last_report: Optional[Dict[str, Any]] = None
        self._sync: Optional[ImageSync] = None
        self._cancel_asked = False  # before there was a sync to cancel
        self._task: Optional[asyncio.Task] = None

    async def load_inputs(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        from src.core.persistence import persistence
        from src.services.async_utils import io_bound
        from src.services.ygo_api import ygo_service

        catalog: Dict[str, Any] = {}
        for lang in LANGUAGES:
            if os.path.exists(ygo_service._get_db_file(lang)):  # never trigger a database download
                catalog[lang] = await ygo_service.load_card_database(lang)
        collections: Dict[str, Any] = {}
        for filename in await io_bound(persistence.list_collections):
            try:
                collections[filename] = await io_bound(persistence.load_collection, filename)
            except Exception as exc:
                logger.warning("Image sync: skipped collection %s (%s)", filename, exc)
        return catalog, collections

    def _make(self, options: SyncOptions, client: Optional[HttpClient] = None) -> Tuple[ImageSync, Optional[AiohttpClient]]:
        owned = None
        if client is None:
            owned = AiohttpClient(configured_user_agent(options.user_agent))
            client = owned
        return ImageSync(PoliteFetcher(client)), owned

    async def run(self, options: SyncOptions, client: Optional[HttpClient] = None,
                  progress: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
        if self.running:
            raise RuntimeError("An image sync is already running")
        self.running = True
        return await self._execute(options, client, progress)

    async def _execute(self, options: SyncOptions, client: Optional[HttpClient] = None,
                       progress: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
        if options.max_lookups is None:
            options.max_lookups = configured_max_lookups()
        self.status = {"state": "running", "dry_run": options.dry_run, "done": 0, "total": None}
        from src.services.jobs import jobs

        with jobs.follow("image_sync", "Looking for missing card pictures" if options.dry_run else "Fetching card pictures",
                         cancel=self.cancel) as job:
            def silent(site: Optional[str]) -> None:
                job.step = f"{site} does not answer" if site else None
                jobs.tell_now(job)

            def tell(info: Dict[str, Any]) -> None:
                job.done, job.total, job.step = info.get("done") or 0, info.get("total"), info.get("step")
                jobs.tell(job)
                if progress:
                    progress(info)

            report = await self._work(options, client, tell, silent)
            job.counts.update({name: value for name, value in report["download"].items()
                               if isinstance(value, int) and not isinstance(value, bool)})
            if report.get("cancelled"):
                job.state = "cancelled"
            return report

    async def _work(self, options: SyncOptions, client: Optional[HttpClient], progress: Callable[[Dict[str, Any]], None],
                    silent: Callable[[Optional[str]], None]) -> Dict[str, Any]:
        owned = None
        try:
            catalog, collections = await self.load_inputs()
            plan = build_plan(catalog, collections)
            self._sync, owned = self._make(options, client)
            self._sync.cancelled = self._cancel_asked
            self._sync.fetcher.on_slow = silent
            self._sync.fetcher.stopped = lambda: self._cancel_asked

            def on_progress(info: Dict[str, Any]) -> None:
                self.status.update({name: value for name, value in info.items() if name != "step"})
                progress(info)

            report = await self._sync.run(plan, options, on_progress)
            self.last_report = report
            if not options.dry_run and report["download"]["downloaded"]:
                from src.core.audit import audit

                audit.record("images", "card_images", "sync", after=report["download"],
                             summary=f"Image sync downloaded {report['download']['downloaded']} file(s)",
                             metadata={"by_source": report["download"]["by_source"]})
            self.status = {"state": "cancelled" if report.get("cancelled") else "finished",
                           "dry_run": options.dry_run, "finished_at": report.get("finished_at")}
            return report
        except Exception as exc:
            if self._cancel_asked:  # what fails after Stop, a request given up, is no failure
                self.status = {"state": "cancelled", "dry_run": options.dry_run}
                return {"cancelled": True, "download": {}}
            self.status = {"state": "failed", "error": plain_reason(exc)[:300]}
            raise
        finally:
            self.running = self._cancel_asked = False
            self._sync = None
            if owned is not None:
                await owned.close()

    def start(self, options: SyncOptions) -> None:
        """Run in the background (for the API and the UI)."""
        if self.running:
            raise RuntimeError("An image sync is already running")
        self.running = True

        async def runner() -> None:
            try:
                await self._execute(options)
            except Exception as exc:
                logger.error("Image sync failed: %s", exc)

        self._task = asyncio.get_running_loop().create_task(runner())

    def cancel(self) -> bool:
        if not self.running:
            return False
        self._cancel_asked = True
        if self._sync is not None:
            self._sync.cancelled = True
        return True


sync_job = SyncJob()
