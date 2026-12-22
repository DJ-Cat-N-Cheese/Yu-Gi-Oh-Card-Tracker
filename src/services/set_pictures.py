"""Two jobs an admin starts: the list of sets with its pictures from YGOPRODeck, and the pictures of Yugipedia.

They ask one thing at a time, as politely as every other request of the app (``sources.fetch``), so a first run takes
minutes. A picture that is there stays until a better one has arrived whole. A run that was interrupted goes on where it
was; one that is started again only fetches what is new.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import tempfile
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlsplit

from PIL import Image

from src.core.audit import audit
from src.services import card_pictures, catalog_sets, image_sync, sources
from src.services.image_manager import image_manager
from src.services.jobs import JobKind, JobRun, jobs
from src.services.ygo_api import SETS_API_URL, ygo_service

logger = logging.getLogger(__name__)

FROM_YGOPRODECK, FROM_YUGIPEDIA = "set_pictures", "set_pictures_yugipedia"
MIN_HEIGHT = 240  # smaller ones are not worth showing, see ``ImageManager.check_image_resolution``
MAX_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000
TITLES_PER_REQUEST = 50
WIDTH = 500
YUGIPEDIA_API = "https://yugipedia.com/api.php"


def _sets() -> List[Dict[str, Any]]:
    """In a fixed order, so that a run can go on after its last one. Sets that share a picture count once."""
    found = {catalog_sets.image_key(one): one for one in asyncio.run(ygo_service.get_all_sets_info()) if one.get("code")}
    return [{**found[key], "key": key} for key in sorted(found)]


def own_path(name: str) -> str:
    return os.path.join(image_manager.sets_dir, "own", name)


def store_own(content: bytes) -> str:
    """Keep a picture that somebody chose for a set, beside the loaded one, so that an undo shows that again.
    Returns its file name; the same picture has the same."""
    card_pictures.check(content)
    data = image_sync.to_jpeg(content, WIDTH)
    name = f"{hashlib.sha256(data).hexdigest()[:24]}.jpg"
    image_sync.write_image(os.path.dirname(own_path(name)), name, data)
    return name


def _good(content: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(content)) as picture:
            if picture.width * picture.height > MAX_PIXELS or picture.height < MIN_HEIGHT:
                return False
            picture.load()
            return True
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


def _save(key: str, content: bytes) -> None:
    path = image_manager.get_set_image_path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def _fetch_picture(url: str) -> Optional[bytes]:
    """``None`` if there is none at this address. A source that refuses or is away ends the run (``SourceError``)."""
    try:
        sources.SourceClient.source_for(url)
    except ValueError:
        logger.warning("A set picture is on an unknown site: %s", urlsplit(url).hostname)
        return None
    response = sources.fetch(url)
    if response.status_code in (401, 403, 429) or response.status_code >= 500:
        raise RuntimeError(f"{urlsplit(url).hostname} answered with an error ({response.status_code}). Try again later")
    if response.status_code != 200 or len(response.content) > MAX_BYTES or not _good(response.content):
        return None
    return response.content


def _go_on(job: JobRun, todo: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    job.total = len(todo)
    left = [one for one in todo if job.position is None or one["key"] > job.position]
    job.done = len(todo) - len(left)
    return left


def _next(job: JobRun, one: Dict[str, Any], result: str) -> None:
    job.counts[result] += 1
    job.done += 1
    job.position = one["key"]


def _tell_history(job: JobRun, source: str) -> None:
    if job.counts["loaded"]:
        audit.record("images", "set_pictures", "sync", after=dict(job.counts), summary=f"Loaded {job.counts['loaded']} set pictures from {source}")


def _from_ygoprodeck(job: JobRun) -> Iterator[None]:
    if job.position is None:
        job.step = "Loading the list of sets"
        yield
        response = sources.fetch(SETS_API_URL)
        if response.status_code != 200:
            raise RuntimeError(f"YGOPRODeck answered with an error ({response.status_code}). Try again later")
        asyncio.run(ygo_service.store_set_list(response.json()))
    job.step = "Loading pictures"
    try:
        for one in _go_on(job, _sets()):
            path = image_manager.get_set_image_path(one["key"])
            if os.path.exists(path) and image_manager.check_image_resolution(path):
                _next(job, one, "there")
            else:
                content = _fetch_picture(one["image"]) if one.get("image") else None
                if content:
                    _save(one["key"], content)
                _next(job, one, "loaded" if content else "without")
            yield
    finally:
        _tell_history(job, "YGOPRODeck")


# --------------------------------------------------------------------------- Yugipedia


def _known_path() -> str:
    """Which address the picture of a set came from, so that a later run only loads what is new."""
    return os.path.join(sources.SOURCES_DIR, "set_pictures.json")


def _addresses(sets: List[Dict[str, Any]]) -> Dict[str, str]:
    """The picture of each set's article, by picture key."""
    titles = {one["key"]: one["name"].replace("|", " ") for one in sets}
    response = sources.fetch(YUGIPEDIA_API, {
        "action": "query", "format": "json", "formatversion": 2, "redirects": 1, "prop": "pageimages",
        "pithumbsize": WIDTH, "pilimit": TITLES_PER_REQUEST, "titles": "|".join(titles.values())})
    if response.status_code != 200:
        raise RuntimeError(f"Yugipedia answered with an error ({response.status_code}). Try again later")
    query = response.json().get("query") or {}
    pictures = {page["title"]: page["thumbnail"]["source"] for page in query.get("pages") or [] if page.get("thumbnail")}
    for step in ("normalized", "redirects"):
        moved = {move["from"]: move["to"] for move in query.get(step) or []}
        titles = {key: moved.get(title, title) for key, title in titles.items()}
    return {key: pictures[title] for key, title in titles.items() if title in pictures}


def _from_yugipedia(job: JobRun) -> Iterator[None]:
    job.step = "Loading pictures"
    todo = _go_on(job, [one for one in _sets() if one.get("name")])
    known = sources.read_json(_known_path())
    known = known if isinstance(known, dict) else {}
    try:
        for start in range(0, len(todo), TITLES_PER_REQUEST):
            some = todo[start:start + TITLES_PER_REQUEST]
            addresses = _addresses(some)
            yield
            for one in some:
                address = addresses.get(one["key"])
                if address is None:
                    _next(job, one, "without")
                elif known.get(one["key"]) == address and image_manager.set_image_exists(one["key"]):
                    _next(job, one, "there")
                else:
                    content = _fetch_picture(address)
                    if content:
                        _save(one["key"], content)
                        known[one["key"]] = address
                    _next(job, one, "loaded" if content else "without")
                    yield
            sources.write_json(_known_path(), known)
    finally:
        _tell_history(job, "Yugipedia")


jobs.register(JobKind(FROM_YGOPRODECK, "Set list and pictures", _from_ygoprodeck))
jobs.register(JobKind(FROM_YUGIPEDIA, "Set pictures from Yugipedia", _from_yugipedia))
