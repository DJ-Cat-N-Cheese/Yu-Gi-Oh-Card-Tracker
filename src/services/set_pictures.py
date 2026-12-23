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
from typing import Any, Awaitable, Callable, Dict, Iterator, List, Mapping, Optional
from urllib.parse import urlsplit

from PIL import Image

from src.core.audit import audit
from src.services import card_pictures, catalog_sets, image_sync, set_picture_files, sources
from src.services.image_manager import image_manager
from src.services.jobs import JobKind, JobRun, jobs
from src.services.offload import io_bound
from src.services.ygo_api import SETS_API_URL, ygo_service

logger = logging.getLogger(__name__)

FROM_YGOPRODECK, FROM_YUGIPEDIA = "set_pictures", "set_pictures_yugipedia"
MIN_HEIGHT = 240  # smaller ones are not worth showing, see ``ImageManager.check_image_resolution``
MAX_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000
SIZE = (640, 1040)  # sharp on the set page at double resolution
TITLES_PER_REQUEST = 50
WIDTH = 500
YUGIPEDIA_API = "https://yugipedia.com/api.php"


def _key(one: Mapping[str, Any]) -> str:
    """Every set has a file of its own, also if its code belongs to several."""
    return one.get("id") or one["code"]


def _sets() -> List[Dict[str, Any]]:
    """In a fixed order, so that a run can go on after its last one."""
    found = {_key(one): one for one in asyncio.run(ygo_service.get_all_sets_info()) if one.get("code")}
    return [{**found[key], "key": key} for key in sorted(found)]


def _is_main(one: Mapping[str, Any]) -> bool:
    """YGOPRODeck has one picture per code. It shows the main set of the code, whichever set it is listed with."""
    return bool(one.get("primary", True))


def loaded_path(one: Mapping[str, Any]) -> Optional[str]:
    """The picture that was loaded for exactly this set."""
    path = image_manager.get_set_image_path(_key(one))
    if _is_main(one):
        return path if os.path.isfile(path) else None
    # Earlier versions kept the picture of the main set under the id of the others too. Only Yugipedia's are their own.
    return path if os.path.isfile(path) and _key(one) in _known() else None


def _stored_path(one: Mapping[str, Any]) -> Optional[str]:
    return own_path(one["picture"]) if one.get("picture") else loaded_path(one)


async def shown_path(ref: str, once: Callable[[str, Callable[[], Awaitable[Optional[str]]]], Awaitable[Optional[str]]]) -> Optional[str]:
    """The picture for a code or the id of a set: its own, or that of the main set it is a part of, else ``None``.
    ``once`` runs a download, by key."""
    try:
        one = await ygo_service.get_set_info(ref)
    except (OSError, ValueError):  # the list of sets is not here and cannot be loaded; a stored picture needs none
        one = None
    if one is None:
        path = image_manager.get_set_image_path(ref)
        return path if catalog_sets.SEPARATOR not in ref and await io_bound(os.path.isfile, path) else None
    path = await io_bound(_stored_path, one)
    if path is None and not _is_main(one):
        main = await ygo_service.get_set_info(one["code"])
        if main and _is_main(main) and catalog_sets.belongs_to(one.get("name"), main.get("name")):
            one, path = main, await io_bound(_stored_path, main)
    if path is None and _is_main(one) and one.get("image"):
        path = await once(f"set/{_key(one)}", lambda: image_manager.ensure_set_image(_key(one), one["image"]))
    return path


async def keep_imported(one: Mapping[str, Any], address: str) -> None:
    """Load the picture of a set that somebody imports, if it has none."""
    if await io_bound(loaded_path, one):
        return
    key = _key(one)
    await io_bound(set_picture_files.put_aside, image_manager.get_set_image_path(key))  # that of another set, from an earlier version
    if await image_manager.ensure_set_image(key, address):
        await io_bound(lambda: sources.write_json(_known_path(), {**_known(), key: address}))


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


def _scaled(content: bytes) -> bytes:
    """As large as it is shown, with a transparent background if it has one. The originals have up to 10 million pixels."""
    with Image.open(io.BytesIO(content)) as picture:
        clear = "A" in picture.getbands() or "transparency" in picture.info
        found = picture.convert("RGBA" if clear else "RGB")
        found.thumbnail(SIZE, Image.Resampling.LANCZOS)
        out = io.BytesIO()
        found.save(out, "WEBP", quality=88)
        return out.getvalue()


def _save(one: Mapping[str, Any], content: bytes) -> None:
    path = image_manager.get_set_image_path(_key(one))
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
    response = sources.fetch(url, most=MAX_BYTES)
    if response.status_code in (401, 403, 429) or response.status_code >= 500:
        raise RuntimeError(f"{urlsplit(url).hostname} answered with an error ({response.status_code}). Try again later")
    if response.status_code != 200 or not _good(response.content):
        return None
    return _scaled(response.content)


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
        response = sources.fetch(SETS_API_URL, early=not job.by_itself)
        if response.status_code != 200:
            raise RuntimeError(f"YGOPRODeck answered with an error ({response.status_code}). Try again later")
        asyncio.run(ygo_service.store_set_list(response.json()))
    job.step = "Loading pictures"
    try:
        for one in _go_on(job, [one for one in _sets() if _is_main(one)]):
            path = loaded_path(one)
            if path and image_manager.check_image_resolution(path):
                _next(job, one, "there")
            else:
                content = _fetch_picture(one["image"]) if one.get("image") else None
                if content:
                    _save(one, content)
                _next(job, one, "loaded" if content else "without")
            yield
    finally:
        _tell_history(job, "YGOPRODeck")


# --------------------------------------------------------------------------- Yugipedia


def _known_path() -> str:
    """Which address the picture of a set came from, so that a later run only loads what is new."""
    return os.path.join(sources.SOURCES_DIR, set_picture_files.KNOWN)


def _known() -> Dict[str, str]:
    known = sources.read_json(_known_path())
    return known if isinstance(known, dict) else {}


def _addresses(sets: List[Dict[str, Any]], early: bool = False) -> Dict[str, str]:
    """The picture of each set's article, by picture key. Always the original: Yugipedia makes no scaled ones for programs."""
    titles = {one["key"]: one["name"].replace("|", " ") for one in sets}
    response = sources.fetch(YUGIPEDIA_API, {
        "action": "query", "format": "json", "formatversion": 2, "redirects": 1, "prop": "pageimages",
        "piprop": "original", "maxlag": 5, "pilimit": TITLES_PER_REQUEST, "titles": "|".join(titles.values())}, early=early)
    if response.status_code != 200:
        raise RuntimeError(f"Yugipedia answered with an error ({response.status_code}). Try again later")
    query = response.json().get("query")
    if query is None:
        raise RuntimeError("Yugipedia is busy. Try again later")
    pictures = {page["title"]: page["original"]["source"] for page in query.get("pages") or [] if page.get("original")}
    for step in ("normalized", "redirects"):
        moved = {move["from"]: move["to"] for move in query.get(step) or []}
        titles = {key: moved.get(title, title) for key, title in titles.items()}
    return {key: pictures[title] for key, title in titles.items() if title in pictures}


def _from_yugipedia(job: JobRun) -> Iterator[None]:
    job.step = "Loading pictures"
    todo = _go_on(job, [one for one in _sets() if one.get("name")])
    known = _known()
    try:
        for start in range(0, len(todo), TITLES_PER_REQUEST):
            some = todo[start:start + TITLES_PER_REQUEST]
            addresses = _addresses(some, early=not job.by_itself)
            yield
            for one in some:
                address = addresses.get(one["key"])
                if address is None:
                    _next(job, one, "without")
                elif address == known.get(one["key"]) and loaded_path(one):
                    _next(job, one, "there")
                else:
                    content = _fetch_picture(address)
                    if content:
                        _save(one, content)
                        known[one["key"]] = address
                    _next(job, one, "loaded" if content else "without")
                    yield
            sources.write_json(_known_path(), known)
    finally:
        sources.write_json(_known_path(), known)
        _tell_history(job, "Yugipedia")


jobs.register(JobKind(FROM_YGOPRODECK, "Set list and pictures", _from_ygoprodeck))
jobs.register(JobKind(FROM_YUGIPEDIA, "Set pictures from Yugipedia", _from_yugipedia))
