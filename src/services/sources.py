"""Outside data sources of the automatic updates: settings, one polite client, checked downloads, status.

* :class:`UpdateSettings`: what may run (``config.json``, key ``updates``).
* :class:`SourceStore`: ``data/sources/``: the last good download of every document (gzip) and ``status.json``.
* :class:`SourceClient`: every request of the automatic updates goes through it. One request at a time per
  source, a minimum pause, ``Retry-After`` respected, backing off up to a day. A 401/403 stops the source for 15 minutes,
  then an hour, then a day; a block is never worked around. An answer that only refuses this kind of question
  (:func:`refused_question`) stops nothing else. A download is staged, checked, and only then swapped in, so a
  failed one leaves the old data in place.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import logging
import os
import random
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import IO, Any, Awaitable, Callable, Dict, Iterator, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from src.core.file_locks import lock_across_processes, lock_for  # noqa: F401  (lock_for: used by other modules and tests)
from src.services.offload import io_bound

logger = logging.getLogger(__name__)

SOURCES_DIR = os.path.join("data", "sources")
APP_NAME = "OpenYuGi/1.0"
DEFAULT_CONTACT = "https://github.com/DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker"  # the public repository
MAX_BYTES = 200 * 1024 * 1024
MAX_SHRINK = 0.05  # a download with this much less than the last good one is refused
MAX_BACKOFF = 24 * 3600
BUSY_BACKOFF = 6 * 3600  # some data exists for one day only: ask again on the same day
OFFLINE_BACKOFF = 3600  # no connection: nobody was bothered
FIRST_BACKOFF = 15 * 60
REFUSED = "refused the request"  # how the reason of a refusal begins
REFUSED_BACKOFF = (15 * 60, 3600, 24 * 3600)  # after the first, second and every further refusal in a row
SMALLER_DAYS = 3  # a smaller price file is believed when it kept its new size on this many days
SAME_SIZE = 0.01
HELD_FOR = 12 * 3600  # a download that was not finished (crash, full disk) is used again for this long
SPREAD = 45 * 60


@dataclass(frozen=True)
class Source:
    key: str
    title: str
    hosts: tuple
    pause: float  # seconds between two requests
    note: str = ""


SOURCES: Dict[str, Source] = {s.key: s for s in (
    Source("ygoprodeck", "YGOPRODeck", ("db.ygoprodeck.com", "images.ygoprodeck.com"), 0.5, "Cards, printings, texts, OCG and Goat ban lists"),
    Source("yugipedia", "Yugipedia", ("yugipedia.com", "img.yugipedia.com", "ms.yugipedia.com"), 1.1, "Set lists, regional codes, artworks, release dates; "
                                                              "text CC BY-SA 4.0"),
    Source("cardmarket", "Cardmarket price guide", ("downloads.s3.cardmarket.com",), 2.0,
           "Published files with prices in EUR, for private use in this app only"),
    Source("tcgcsv", "TCGCSV", ("tcgcsv.com",), 0.2, "TCGplayer prices in USD"),
    Source("ecb", "European Central Bank", ("www.ecb.europa.eu",), 2.0, "Exchange rates of the euro"),
    Source("konami", "Konami", ("www.yugioh-card.com",), 6.0,
           "TCG ban list and Genesys points only: weekly, daily around an announced date"),
)}


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    """Also ``+0100`` and any number of decimals, which Python 3.10 cannot read by itself."""
    text = re.sub(r"(:\d{2}(?:\.\d+)?[+-]\d{2})(\d{2})$", r"\1:\2", (value or "").strip().replace("Z", "+00:00"))
    text = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- settings


KEEP_DAILY_PRICES = 90  # daily price files younger than this are never removed


class UpdateSettings:
    """``config.json`` → ``updates``. Unknown or damaged values fall back to the defaults."""

    KEY = "updates"

    def __init__(self, manager: Any = None):
        self._manager = manager

    @property
    def manager(self) -> Any:
        if self._manager is None:
            from src.core.config import config_manager

            return config_manager
        return self._manager

    def _stored(self) -> Dict[str, Any]:
        value = self.manager.config.get(self.KEY)
        return value if isinstance(value, dict) else {}

    def get(self) -> Dict[str, Any]:
        stored = self._stored()
        chosen = stored.get("sources") if isinstance(stored.get("sources"), dict) else {}
        contact, days = stored.get("contact"), stored.get("thin_prices_after_days")
        return {
            "enabled": stored.get("enabled") is not False,
            "catalog": stored.get("catalog") is not False,
            "contact": contact.strip() if isinstance(contact, str) and contact.strip() else DEFAULT_CONTACT,
            "sources": {key: chosen.get(key) is not False for key in SOURCES},
            "thin_prices_after_days": days if type(days) is int and days >= KEEP_DAILY_PRICES else 0,
        }

    def update(self, *, enabled: Optional[bool] = None, catalog: Optional[bool] = None, contact: Optional[str] = None,
               sources: Optional[Mapping[str, bool]] = None, thin_prices_after_days: Optional[int] = None) -> Dict[str, Any]:
        """Change the given settings. ValueError for an unknown source or a header that cannot be sent."""
        unknown = set(sources or {}) - set(SOURCES)
        if unknown:
            raise ValueError(f"Unknown source: {', '.join(sorted(unknown))}")
        if contact is not None and (len(contact) > 200 or not contact.isascii() or not contact.isprintable()):
            raise ValueError("Use at most 200 plain characters without line breaks")
        if thin_prices_after_days and thin_prices_after_days < KEEP_DAILY_PRICES:
            raise ValueError(f"Daily price files are kept for at least {KEEP_DAILY_PRICES} days; 0 keeps them for ever")
        manager = self.manager
        with manager._lock:
            stored = dict(self._stored())
            if enabled is not None:
                stored["enabled"] = bool(enabled)
            if catalog is not None:
                stored["catalog"] = bool(catalog)
            if contact is not None:
                stored["contact"] = contact.strip()
            if thin_prices_after_days is not None:
                stored["thin_prices_after_days"] = thin_prices_after_days
            if sources:
                kept = stored.get("sources") if isinstance(stored.get("sources"), dict) else {}
                stored["sources"] = {**kept, **{k: bool(v) for k, v in sources.items()}}
            manager.config[self.KEY] = stored
            manager.save_config()
        return self.get()

    def header(self) -> str:
        """The User-Agent of every request: the app's name and where to reach its makers. Never a browser's."""
        return f"{APP_NAME} (self-hosted card collection app; +{self.get()['contact']})"


def app_user_agent() -> str:
    return UpdateSettings().header()


def refused_until(url: str) -> Optional[str]:
    """For pages fetched on a user's request (a deck, a ban list, a price page): the time until which their
    site is not asked again because it refused the app, else None."""
    until = (SourceStore().status().get(f"page:{urlsplit(url).hostname}") or {}).get("not_before")
    moment = parse_iso(until)
    return until if moment and moment > now() else None


def remember_refusal(url: str, status: int) -> str:
    """A site answered 401 or 403: leave it alone for a day. The app never tries to look like something else."""
    until = iso(now() + timedelta(seconds=MAX_BACKOFF))
    with SourceStore().edit_status(f"page:{urlsplit(url).hostname}") as entry:
        entry.update(last_error=f"{REFUSED} (HTTP {status})", last_error_at=iso(now()), not_before=until)
    return until


def source_enabled(source: str) -> bool:
    return UpdateSettings().get()["sources"][source]


# --------------------------------------------------------------------------- store


class SourceError(Exception):
    """A source could not be read; nothing was changed. ``source`` empty: the message names them itself.
    ``retry_at``: not before this time."""

    def __init__(self, source: str, message: str, retry_at: Optional[datetime] = None):
        super().__init__(f"{SOURCES[source].title if source in SOURCES else source}: {message}" if source else message)
        self.source, self.retry_at = source, retry_at


def write_atomic(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = f"{path}.part"
    with open(part, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)


def write_json(path: str, value: Any, compact: bool = False) -> None:
    layout: Dict[str, Any] = {"separators": (",", ":")} if compact else {"indent": 1, "sort_keys": True}
    write_atomic(path, json.dumps(value, ensure_ascii=False, **layout).encode("utf-8"))


def read_json(path: str) -> Optional[Any]:
    """The document, or None if it is missing or damaged (it is then built again)."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.error("Could not read %s: %s", path, exc)
        return None


class Unreadable(OSError):
    """A file that nothing can build again is there but cannot be read. Whoever wanted to change it must not write."""


def read_original(path: str, kind: type = dict, fits: Callable[[Any], bool] = lambda value: True) -> Optional[Any]:
    """For documents that cannot be built again: None only if there is no file. A damaged file stays where it is and is
    also copied aside, so that neither a repair by hand nor a later write can lose it. One that does not have the parts
    the caller needs (``fits``) is damaged too."""
    try:
        with open(path, "rb") as handle:
            body = handle.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Unreadable(f"{os.path.basename(path)} cannot be read at the moment ({exc.strerror or exc}); nothing was changed") from exc
    try:
        value = json.loads(body)
        if isinstance(value, kind) and fits(value):
            return value
    except ValueError:
        pass
    aside = f"{path}.damaged-{hashlib.sha256(body).hexdigest()[:8]}"
    if not os.path.exists(aside):
        write_atomic(aside, body)
    raise Unreadable(f"{path} is damaged, so nothing is added to it. Put a good copy from a backup in its place, or move it "
                     f"away to start again; the damaged content is kept in {os.path.basename(aside)}")


def read_or_put_aside(path: str) -> List[Dict[str, Any]]:
    """For a list of the ways back, each with its ``id``: work goes on also if it is damaged. The damaged file is kept
    under another name and a new list begins. A file that cannot be read at the moment stays, and that is an error."""
    def read() -> List[Dict[str, Any]]:
        return read_original(path, list, lambda value: all(isinstance(one, dict) and "id" in one for one in value)) or []

    try:
        return read()
    except Unreadable as exc:
        if isinstance(exc.__cause__, OSError):
            raise
    with lock_for(path):
        try:
            return read()  # somebody else may have begun a new one meanwhile
        except Unreadable as exc:
            if isinstance(exc.__cause__, OSError):
                raise
            os.remove(path)  # :func:`read_original` has its copy
            logger.error("%s was damaged and a new one is begun. The damaged file is kept beside it: %s", path, exc)
    return []


class SourceStore:
    def __init__(self, directory: Optional[str] = None):
        self._directory = directory
        self._spread: Optional[int] = None

    @property
    def directory(self) -> str:
        return self._directory or SOURCES_DIR

    def write_problem(self) -> Optional[str]:
        """Text for people if this folder cannot be written, else None. Changes nothing."""
        folder = os.path.abspath(self.directory)
        while not os.path.exists(folder) and os.path.dirname(folder) != folder:
            folder = os.path.dirname(folder)
        return None if os.access(folder, os.W_OK | os.X_OK) else (
            "The data folder cannot be written, so nothing can be updated. Check its permissions.")

    @property
    def status_path(self) -> str:
        return os.path.join(self.directory, "status.json")

    def document_path(self, name: str) -> str:
        return os.path.join(self.directory, f"{name}.json.gz")

    def read(self, name: str, object_hook: Optional[Callable[[Dict[str, Any]], Any]] = None,
             parse: Optional[Callable[[IO[bytes]], Any]] = None) -> Optional[Any]:
        """The last good download, or None. ``object_hook``: as in ``json.loads``, to keep only what is needed;
        ``parse``: reads the document from the open file instead of ``json.loads``."""
        try:
            with gzip.open(self.document_path(name), "rb") as handle:
                return parse(handle) if parse else json.loads(handle.read(), object_hook=object_hook)
        except FileNotFoundError:
            return None
        except (OSError, EOFError, ValueError, KeyError, TypeError) as exc:
            logger.error("Stored download %s is damaged: %s", name, exc)
            return None

    def intact(self, name: str) -> bool:
        """Whether the last good download is there and can be read (checksum, without parsing it)."""
        try:
            with gzip.open(self.document_path(name), "rb") as handle:
                while handle.read(1024 * 1024):
                    pass
            return True
        except (OSError, EOFError, ValueError):
            return False

    def held_path(self, name: str) -> str:
        return os.path.join(self.directory, f"{name}.new.gz")

    def hold(self, source: str, name: str, body: bytes, facts: Mapping[str, Any]) -> None:
        """Keep a download that was not used yet, so that a crash does not mean fetching it again."""
        write_atomic(self.held_path(name), gzip.compress(body, 6, mtime=0))
        with self.edit_status(source) as entry:
            entry.setdefault("held", {})[name] = dict(facts)

    def held(self, source: str, name: str, moment: datetime) -> Optional[tuple]:
        """``(body, facts)`` of a recent download that was not used yet."""
        facts = ((self.status().get(source) or {}).get("held") or {}).get(name)
        fetched = parse_iso(facts.get("fetched_at")) if facts else None
        if not fetched or abs((moment - fetched).total_seconds()) > HELD_FOR:
            return None
        try:
            with gzip.open(self.held_path(name), "rb") as handle:
                return handle.read(), facts
        except (OSError, EOFError, ValueError):
            return None

    def drop_held(self, source: str, name: str) -> None:
        with self.edit_status(source) as entry:
            (entry.get("held") or {}).pop(name, None)
        try:
            os.remove(self.held_path(name))
        except FileNotFoundError:
            pass

    def smaller(self, source: str, name: str, count: int, before: int, day: str) -> List[str]:
        """Note that a file is clearly smaller than the last good one. Returns the days on which it had this size
        without a normal one in between; from ``SMALLER_DAYS`` on it is believed."""
        with self.edit_status(source) as entry:
            noted = entry.setdefault("smaller", {})
            old = noted.get(name) or {}
            days = old.get("days", []) if abs(count - old.get("count", 0)) <= count * SAME_SIZE else []
            noted[name] = {"count": count, "before": before, "days": sorted({*days, day})}
            return noted[name]["days"]

    def normal_again(self, source: str, name: str) -> None:
        if name in ((self.status().get(source) or {}).get("smaller") or {}):
            with self.edit_status(source) as entry:
                entry["smaller"].pop(name, None)

    def spread(self) -> timedelta:
        """A fixed random delay of this installation, so that not all of them ask in the same minute."""
        path = os.path.join(self.directory, "installation.json")
        seconds = (read_json(path) or {}).get("delay")
        if not isinstance(seconds, (int, float)) or not 0 <= seconds <= SPREAD:
            seconds = self._spread = random.randint(0, SPREAD) if self._spread is None else self._spread
            try:
                write_json(path, {"delay": seconds})
            except OSError:  # kept in memory until the folder can be written
                pass
        return timedelta(seconds=seconds)

    def write(self, name: str, body: bytes) -> None:
        write_atomic(self.document_path(name), gzip.compress(body, 6, mtime=0))

    def status(self) -> Dict[str, Any]:
        value = read_json(self.status_path)
        return value if isinstance(value, dict) else {}

    @contextmanager
    def edit_status(self, source: str) -> Iterator[Dict[str, Any]]:
        # Update jobs in a child process write it too (services/job_child.py).
        with lock_across_processes(self.status_path):
            status = self.status()
            entry = status.setdefault(source, {})
            yield entry
            write_json(self.status_path, status)


# --------------------------------------------------------------------------- client


@dataclass
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes


Transport = Callable[[str, Optional[Mapping[str, Any]], Mapping[str, str]], Awaitable[Response]]


async def aiohttp_transport(url: str, params: Optional[Mapping[str, Any]], headers: Mapping[str, str]) -> Response:
    """One GET. Redirects are not followed: a source that moved is reported, not chased to another host."""
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=300, sock_connect=30, sock_read=60)
    async with aiohttp.ClientSession(headers=dict(headers), timeout=timeout) as session:
        async with session.get(url, params=params, allow_redirects=False) as response:
            chunks: List[bytes] = []
            size = 0
            async for chunk in response.content.iter_chunked(256 * 1024):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("the download is larger than expected")
                chunks.append(chunk)
            return Response(response.status, dict(response.headers), b"".join(chunks))


@dataclass
class Checked:
    """What a check found in a parsed download. ``count`` is compared with the last good one."""
    count: int
    problem: Optional[str] = None
    day: Optional[str] = None  # publication day, if the file says it


class Spacing:
    """When each source may be asked next. One for the whole app, whoever asks."""

    def __init__(self) -> None:
        self._next: Dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, source: Source) -> float:
        """Take the next turn; the seconds until then."""
        with self._lock:
            moment = time.monotonic()
            turn = max(moment, self._next.get(source.key, moment))
            self._next[source.key] = turn + source.pause
            return turn - moment

    def answered(self, source: Source) -> None:
        with self._lock:
            self._next[source.key] = max(self._next.get(source.key, 0.0), time.monotonic() + source.pause)


SPACING = Spacing()


PAUSED = "waiting after an error"


def reason(exc: BaseException) -> str:
    """Why something failed, for people: no names of classes, addresses or hosts."""
    import aiohttp
    import requests

    if isinstance(exc, (requests.RequestException, aiohttp.ClientConnectionError, ConnectionError, TimeoutError, asyncio.TimeoutError)):
        return "No answer"
    if isinstance(exc, json.JSONDecodeError):
        return "The answer cannot be read"
    return ((getattr(exc, "strerror", None) or str(exc))[:500] or type(exc).__name__)


# What sources say to a question that they answer to nobody. Every other refusal may mean the app.
REFUSED_QUESTIONS = frozenset({"thumbsize-blocked"})


def refused_question(status: int, body: bytes) -> Optional[str]:
    """What a source says about a question it answers to nobody. It answers others as before."""
    code, info = _error(body) if status in (200, 400, 401, 403) else ("", "")
    return f"{code}: {info}"[:300] if code in REFUSED_QUESTIONS else None


def _error(body: bytes) -> Tuple[str, str]:
    """Code and text of an error of MediaWiki, which can come with status 200 too."""
    if not isinstance(body, bytes) or len(body) > 64 * 1024 or not body.lstrip().startswith(b"{"):
        return "", ""
    try:
        error = json.loads(body).get("error")
    except ValueError:
        return "", ""
    return (str(error.get("code") or ""), str(error.get("info") or "")) if isinstance(error, dict) else ("", "")


def _is_block(code: str) -> bool:
    """Whether an error that came with status 200 says that the app is not wanted, or not now."""
    return bool(re.search(r"block|denied|limit|throttl|forbidden|unauthori[sz]ed", code)) and code not in REFUSED_QUESTIONS


def _body(response: Any, most: int) -> None:
    """Read at most ``most`` bytes of a ``requests`` response. A longer one counts as empty."""
    body = b""
    for chunk in response.iter_content(64 * 1024):
        body += chunk
        if len(body) > most:
            response.close()
            body = b""
            break
    response._content = body


def fetch(url: str, params: Optional[Mapping[str, Any]] = None, timeout: float = 120, most: Optional[int] = None,
          early: bool = False) -> Any:
    """One request for something a person asked for, outside the daily job: the first card database, a list of
    decks. Same name, spacing and respect for a refusal as every other request. Blocks: for worker threads.
    Returns the ``requests`` response whatever its status. ``most``: a longer answer is not read and comes back empty.
    ``early``: a person has just asked for it, so a source that refused the app is asked once more before its waiting time
    is over."""
    import requests

    client = SourceClient()
    source = client.source_for(url)
    entry = client.store.status().get(source.key) or {}
    until = client.blocked_until(source.key)
    once_more = False
    if until and not str(entry.get("last_error")).startswith("no answer"):  # being offline earlier is no reason to wait
        once_more = early and client.once_more(source.key)
        if not once_more:
            raise SourceError(source.key, PAUSED, until)
    time.sleep(SPACING.wait(source))
    try:
        response = requests.get(url, params=params, headers={"User-Agent": client.settings.header()}, timeout=timeout,
                                **({} if most is None else {"stream": True}))
        if most is not None:
            _body(response, most)
    finally:
        SPACING.answered(source)
    status, body = response.status_code, getattr(response, "content", b"")
    question, code = refused_question(status, body), _error(body)[0]
    if question:
        logger.warning("%s does not answer this question: %s", source.title, question)
    elif status in (401, 403) or status == 200 and _is_block(code):
        if not once_more:
            client.note_failure(source.key, f"{REFUSED} (HTTP {status})", refused=True)
    elif status == 429 or status >= 500:
        client.note_failure(source.key, f"busy (HTTP {status})")
    elif status == 200 and not code and entry.get("refusals"):
        client.answers_again(source.key, entry.get("not_before"))
    return response


class SourceClient:
    def __init__(self, store: Optional[SourceStore] = None, settings: Optional[UpdateSettings] = None,
                 transport: Optional[Transport] = None, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 clock: Callable[[], datetime] = now):
        self.store = store or SourceStore()
        self.settings = settings or UpdateSettings()
        self.transport = transport or aiohttp_transport
        self.sleep, self.clock = sleep, clock
        self._spacing = Spacing() if transport else SPACING
        self._locks: Dict[str, asyncio.Lock] = {}
        self._held: Dict[str, tuple] = {}  # facts of downloads that were checked but not yet used

    @staticmethod
    def source_for(url: str) -> Source:
        parts = urlsplit(url)
        for source in SOURCES.values():
            if parts.scheme == "https" and (parts.hostname or "").lower() in source.hosts:
                return source
        raise ValueError(f"Refusing to fetch from an unknown address: {parts.scheme}://{parts.hostname}")

    def blocked_until(self, source: str) -> Optional[datetime]:
        until = parse_iso((self.store.status().get(source) or {}).get("not_before"))
        return until if until and until > self.clock() else None

    async def get(self, url: str, params: Optional[Mapping[str, Any]] = None,
                  headers: Optional[Mapping[str, str]] = None, missing_ok: bool = False) -> Response:
        """One request. SourceError when the source is off, backing off, or answers with an error; with
        ``missing_ok`` a 404 is an answer like any other."""
        source = self.source_for(url)
        if not self.settings.get()["sources"][source.key]:
            raise SourceError(source.key, "switched off")
        async with self._locks.setdefault(source.key, asyncio.Lock()):
            until = await io_bound(self.blocked_until, source.key)
            if until:
                raise SourceError(source.key, PAUSED, until)
            pause = self._spacing.wait(source)
            if pause > 0:
                await self.sleep(pause)
            try:
                response = await self.transport(url, params, {"User-Agent": self.settings.header(), **(headers or {})})
            except Exception as exc:
                logger.warning("%s did not answer: %s: %s", source.title, type(exc).__name__, exc)
                raise await self._failed(source.key, "no answer", longest=OFFLINE_BACKOFF) from exc
            finally:
                self._spacing.answered(source)
            status = response.status
            question = refused_question(status, response.body)
            if question:
                raise SourceError(source.key, f"does not answer this question ({question})")
            if status in (401, 403) or status == 200 and _is_block(_error(response.body)[0]):
                raise await self._failed(source.key, f"{REFUSED} (HTTP {status})", refused=True)
            if status == 429 or status >= 500 or self._lagging(response):
                raise await self._failed(source.key, f"busy (HTTP {status})", retry_after=self._retry_after(response))
            if status not in (200, 304) and not (missing_ok and status == 404):
                raise await self._failed(source.key, f"unexpected answer (HTTP {status})")
        # Without the parameters: they can say what somebody owns.
        logger.info("Fetched from %s: %s (HTTP %s, %.1f kB)", source.key, urlsplit(url).path, status, len(response.body) / 1000)
        return response

    @staticmethod
    def _lagging(response: Response) -> bool:
        return response.body[:200].lstrip().startswith(b'{"error"') and b'"maxlag"' in response.body[:400]

    def _retry_after(self, response: Response) -> Optional[float]:
        value = next((v for k, v in response.headers.items() if k.lower() == "retry-after"), None)
        if not value:
            return None
        try:
            return float(value)
        except ValueError:
            pass
        try:
            return (parsedate_to_datetime(value) - self.clock()).total_seconds()
        except (TypeError, ValueError):
            return None

    async def _failed(self, source: str, message: str, retry_after: Optional[float] = None,
                      refused: bool = False, longest: float = BUSY_BACKOFF) -> SourceError:
        return SourceError(source, message, await io_bound(self.note_failure, source, message, retry_after, refused, longest))

    def note_failure(self, source: str, message: str, retry_after: Optional[float] = None,
                     refused: bool = False, longest: float = BUSY_BACKOFF) -> datetime:
        """Until when the source is left alone. Questions that were on their way together count once, and nothing makes a
        wait shorter that has begun."""
        moment = self.clock()
        with self.store.edit_status(source) as entry:
            waiting = parse_iso(entry.get("not_before"))
            waiting = waiting if waiting and waiting > moment else None
            after_refusal = waiting is not None and str(entry.get("last_error")).startswith(REFUSED)
            if after_refusal and refused:
                return waiting
            if waiting is None:
                entry["failures"] = int(entry.get("failures") or 0) + 1
            if refused:
                entry["refusals"] = int(entry.get("refusals") or 0) + 1
                wait = float(REFUSED_BACKOFF[min(entry["refusals"], len(REFUSED_BACKOFF)) - 1])
            else:
                wait = min(float(MAX_BACKOFF),
                           max(retry_after or 0.0, min(longest, FIRST_BACKOFF * 2.0 ** min(entry["failures"] - 1, 10))))
            until = max(moment + timedelta(seconds=wait), waiting or moment)
            entry["not_before"] = iso(until)
            if not after_refusal:
                entry.update(last_error=message, last_error_at=iso(moment))
        return until

    def once_more(self, source: str) -> bool:
        """Whether a person may ask before the waiting time after a refusal is over: once in that time."""
        with self.store.edit_status(source) as entry:
            free = str(entry.get("last_error")).startswith(REFUSED) and entry.get("asked_in") != entry.get("last_error_at")
            if free:
                entry["asked_in"] = entry.get("last_error_at")
        return free

    def answers_again(self, source: str, waited_until: Optional[str] = None) -> None:
        """``waited_until``: only if nothing has been refused since."""
        with self.store.edit_status(source) as entry:
            if waited_until is not None and entry.get("not_before") != waited_until:
                return
            entry["failures"] = 0
            for key in ("last_error", "last_error_at", "not_before", "refusals", "asked_in"):
                entry.pop(key, None)

    async def succeeded(self, source: str) -> None:
        def record() -> None:
            self.answers_again(source)
            with self.store.edit_status(source) as entry:
                entry["last_success"] = iso(self.clock())

        await io_bound(record)

    async def json(self, url: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        """A small JSON answer that is not kept."""
        response = await self.get(url, params)
        try:
            return await io_bound(json.loads, response.body)
        except ValueError as exc:
            raise await self._failed(self.source_for(url).key, "the answer is not JSON") from exc

    async def download(self, name: str, url: str, params: Optional[Mapping[str, Any]] = None, *,
                       check: Callable[[Any], Checked], accept_smaller: bool = False,
                       reuse: bool = True, parse: Optional[Callable[[IO[bytes]], Any]] = None,
                       on_refused: Optional[Callable[[bytes], None]] = None) -> Optional[Any]:
        """Download, check and hold a document without storing it: call :meth:`keep` once it was used.
        None when the source says that nothing changed. A download that fails its check, or has more than 5 %
        fewer entries than the last good one, raises SourceError and leaves the old one in place; with
        ``accept_smaller`` it is believed on the third day with the same size (then :meth:`held` has ``smaller_than``).
        ``reuse``: whether a download that was not finished lately may be used again instead of asking.
        ``parse`` reads the body into the document and raises ValueError if it cannot.
        ``on_refused`` (called off the event loop) gets the body of a refused download."""
        source = self.source_for(url).key
        entry = ((await io_bound(self.store.status)).get(source) or {}).get("documents", {}).get(name) or {}
        headers = {}
        left = await io_bound(self.store.held, source, name, self.clock()) if reuse else None
        if left:
            body, facts = left
        else:
            if (entry.get("etag") or entry.get("modified")) and await io_bound(self.store.intact, name):
                headers = {h: entry[k] for h, k in (("If-None-Match", "etag"), ("If-Modified-Since", "modified"))
                           if entry.get(k)}
            response = await self.get(url, params, headers)
            if response.status == 304:
                await self.succeeded(source)
                return None
            header, body = {k.lower(): v for k, v in response.headers.items()}, response.body
            facts = {"etag": header.get("etag"), "modified": header.get("last-modified"),
                     "fetched_at": iso(self.clock()), "bytes": len(body)}
            await io_bound(self.store.hold, source, name, body, facts)
        before, shrunk = int(entry.get("count") or 0), False

        def examine() -> Any:
            nonlocal shrunk
            value = parse(io.BytesIO(body)) if parse else json.loads(body)
            found = check(value)
            if found.problem:
                raise ValueError(found.problem)
            more: Dict[str, Any] = {"count": found.count}
            if before and found.count < before * (1 - MAX_SHRINK):
                days = self.store.smaller(source, name, found.count, before,
                                          found.day or self.clock().date().isoformat()) if accept_smaller else []
                if len(days) < SMALLER_DAYS:
                    shrunk = accept_smaller  # the same file will not have grown in 15 minutes
                    raise ValueError(f"only {found.count} entries, the last good download had {before}")
                more.update(smaller_than=before, smaller_days=days)
            return value, more

        try:
            value, more = await io_bound(examine)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            if on_refused:
                await io_bound(on_refused, body)
            await io_bound(self.store.drop_held, source, name)
            raise await self._failed(source, f"download refused: {reason(exc)}"[:300],
                                     retry_after=BUSY_BACKOFF if shrunk else None) from exc
        self._held[name] = (source, {**facts, **more})
        return value

    def held(self, name: str) -> Dict[str, Any]:
        """What is known about a download between :meth:`download` and :meth:`keep`."""
        return self._held[name][1]

    async def keep(self, name: str, **facts: Any) -> None:
        """Swap a held download in as the last good one; ``facts`` are stored in its status entry."""
        source, meta = self._held.pop(name)
        meta.update(facts)

        def store() -> None:
            os.replace(self.store.held_path(name), self.store.document_path(name))
            with self.store.edit_status(source) as entry:
                entry.setdefault("documents", {})[name] = meta
                (entry.get("held") or {}).pop(name, None)
                (entry.get("smaller") or {}).pop(name, None)

        await io_bound(store)
        await self.succeeded(source)
