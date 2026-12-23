"""The picture of every set. Two jobs an admin starts: the list of sets with its pictures from YGOPRODeck, and those of
Yugipedia. Besides, every day a few sets get theirs by themselves (:func:`look`), the ones without a picture first.
Which file it is: ``set_picture_choice``. How it is stored: ``product_picture``.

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
import threading
from datetime import date, timedelta
from typing import Any, Awaitable, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlsplit

from PIL import Image

from src.core.audit import audit
from src.services import card_pictures, catalog_sets, image_sync, product_picture, set_picture_files, sources
from src.services import set_picture_choice as choice
from src.services.image_manager import image_manager
from src.services.jobs import JobKind, JobRun, jobs
from src.services.offload import io_bound
from src.services.ygo_api import SETS_API_URL, ygo_service

logger = logging.getLogger(__name__)

FROM_YGOPRODECK, FROM_YUGIPEDIA = "set_pictures", "set_pictures_yugipedia"
MAX_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000
SMALLEST = 130  # the longer side: a small picture of the right product is better than none
LARGER = 1.5  # YGOPRODeck's picture stays if it shows the same that much larger
LOOK_AGAIN = timedelta(days=21)  # a new set often gets its picture weeks later
NEW = timedelta(days=200)  # until then its first picture may be of the announcement
A_DAY = 60  # pictures that are loaded by themselves
TITLES_PER_REQUEST = 50
WIDTH = 500
YUGIPEDIA_API = "https://yugipedia.com/api.php"

_viewed: Set[str] = set()  # which sets somebody has looked at since the start: theirs come first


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
    if len(_viewed) < 5000:
        _viewed.add(_key(one))
    found = await _own(one, once)
    if found is None:
        main = choice.main_of(one, await ygo_service.get_all_sets_info())
        found = await _own(main, once) if main else None
    return found


async def _own(one: Mapping[str, Any], once: Callable[..., Awaitable[Optional[str]]]) -> Optional[str]:
    path = await io_bound(_stored_path, one)
    if path is None and _is_main(one) and one.get("image"):
        path = await once(f"set/{_key(one)}", lambda: image_manager.ensure_set_image(_key(one), one["image"]))
    return path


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


def _prepared(content: bytes) -> Optional[bytes]:
    """The picture as it is stored. ``None`` if it cannot be read or is too small or too large."""
    try:
        with Image.open(io.BytesIO(content)) as picture:
            if picture.width * picture.height > MAX_PIXELS or max(picture.size) < SMALLEST:
                return None
        return product_picture.prepare(content)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def _much_larger(this: bytes, other: bytes) -> bool:
    """Whether ``this`` shows the same as ``other`` and is much larger. A box around the product is no gain."""
    with Image.open(io.BytesIO(this)) as mine, Image.open(io.BytesIO(other)) as yours:
        same = 0.8 < (mine.width / mine.height) / (yours.width / yours.height) < 1.25
        return same and mine.height > LARGER * yours.height and ("A" in mine.getbands() or "A" not in yours.getbands())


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
    return _prepared(response.content) if response.status_code == 200 else None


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
        for one in _go_on(job, [one for one in _sets() if _is_main(one)]):
            if loaded_path(one):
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


_noting = threading.Lock()


def _known_path() -> str:
    """What was found for each set: ``from`` which address its picture came (``null``: none was found), ``at`` which day,
    and whether it is ``good``. Up to version 1 only the address."""
    return os.path.join(sources.SOURCES_DIR, set_picture_files.KNOWN)


def _known() -> Dict[str, Dict[str, Any]]:
    known = sources.read_json(_known_path())
    if not isinstance(known, dict):
        return {}
    return {key: entry if isinstance(entry, dict) else {"from": entry} for key, entry in known.items()}


def _note(key: str, address: Optional[str], good: bool = False) -> None:
    with _noting:
        known = _known()
        known[key] = {"from": address, "at": date.today().isoformat(), "good": good}
        sources.write_json(_known_path(), known)


def _pages(sets: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The article of each set with the names of its files, by picture key. Addresses follow from the names, and scaled
    pictures are not made for programs, so nothing else has to be asked."""
    titles = {one["key"]: " ".join(one["name"].replace("|", " ").split()) for one in sets}
    found: Dict[str, Dict[str, Any]] = {}
    moves: Dict[str, Dict[str, str]] = {"normalized": {}, "redirects": {}}
    more: Mapping[str, Any] = {}
    while True:
        response = sources.fetch(YUGIPEDIA_API, {
            "action": "query", "format": "json", "formatversion": 2, "redirects": 1, "prop": "pageimages|images",
            "piprop": "name", "pilimit": TITLES_PER_REQUEST, "imlimit": 500, "maxlag": 5,
            "titles": "|".join(dict.fromkeys(titles.values())), **more})
        if response.status_code != 200:
            raise RuntimeError(f"Yugipedia answered with an error ({response.status_code}). Try again later")
        answer = response.json()
        if answer.get("query") is None:
            raise RuntimeError("Yugipedia is busy. Try again later")
        for page in answer["query"].get("pages") or []:
            one = found.setdefault(page["title"], {"images": []})
            one["images"] += page.get("images") or []
            one["pageimage"] = page.get("pageimage") or one.get("pageimage")
        for step, moved in moves.items():
            moved.update({move["from"]: move["to"] for move in answer["query"].get(step) or []})
        more = answer.get("continue") or {}
        if not more:
            break
    for moved in moves.values():
        titles = {key: moved.get(title, title) for key, title in titles.items()}
    return {key: found[title] for key, title in titles.items() if title in found}


def _files(one: Mapping[str, Any], page: Mapping[str, Any], sets: Iterable[Mapping[str, Any]]) -> Tuple[List[str], bool]:
    """The files to try, the best first, and whether they show a product. A mere logo is none for a set that is a part of
    another one: the product of that one says more."""
    products, signs = choice.files_of(page)
    chosen = choice.CHOSEN.get(one["key"])
    if chosen or products:
        return list(dict.fromkeys([*([chosen] if chosen else []), *products]))[:2], True
    return ([] if choice.main_of(one, sets) else signs[:1]), False


def _load(one: Dict[str, Any], page: Mapping[str, Any], sets: List[Dict[str, Any]]) -> str:
    """Load the picture of one set if it is not here: ``loaded``, ``there`` or ``without``."""
    key, before = one["key"], _known()
    here = loaded_path(one)
    earlier = before.get(key) or {}
    files, good = _files(one, page, sets)
    addresses = [choice.address(name) for name in files]
    same = next((one for one in addresses if _same_file(earlier.get("from"), one)), None) if here else None
    if here and same:
        if "good" not in earlier:  # stored before pictures were prepared
            _prepare_again(one, here)
        _note(key, same, good)
        return "there"
    for address in addresses:
        content = _fetch_picture(address)
        if content is None:  # an article can name a file that nobody has uploaded
            continue
        if here and not earlier.get("from"):
            with open(here, "rb") as handle:
                other = _prepared(handle.read())
            if other and _much_larger(other, content):
                content = other
        _save(one, content)
        _note(key, address, good)
        return "loaded"
    if here and not files and earlier.get("from"):  # a logo from an earlier version, where the main set shows the product
        main = choice.main_of(one, sets)
        if main and _stored_path(main):
            os.unlink(here)
            here = None
    if here and "good" not in earlier:
        _prepare_again(one, here)
    _note(key, earlier.get("from") if here else None)
    return "without"


def _same_file(earlier: Optional[str], address: str) -> bool:
    """Also if ``earlier`` is the address of a scaled one, ``…/thumb/a/ab/Name.png/500px-Name.png``: 500 pixels do."""
    return bool(earlier) and (earlier == address or f"/{address.rsplit('/', 1)[1]}/" in earlier)


def _prepare_again(one: Mapping[str, Any], path: str) -> None:
    with open(path, "rb") as handle:
        content = _prepared(handle.read())
    if content:
        _save(one, content)


def _from_yugipedia(job: JobRun) -> Iterator[None]:
    job.step = "Loading pictures"
    sets = _sets()
    todo = _go_on(job, [one for one in sets if one.get("name")])
    try:
        for start in range(0, len(todo), TITLES_PER_REQUEST):
            some = todo[start:start + TITLES_PER_REQUEST]
            pages = _pages(some)
            yield
            for one in some:
                _next(job, one, _load(one, pages.get(one["key"]) or {}, sets))
                yield
    finally:
        _tell_history(job, "Yugipedia")


# --------------------------------------------------------------------------- by itself


def _due(sets: List[Dict[str, Any]], today: date) -> List[Dict[str, Any]]:
    """Sets to look for now: first those that somebody has looked at, of these the ones without a picture, then the newest."""
    known, due = _known(), []
    for one in sets:
        entry = known.get(one["key"]) or {}
        try:
            looked = date.fromisoformat(entry.get("at") or "")
        except ValueError:
            looked = None
        fresh = str(one.get("date") or "9999") > (today - NEW).isoformat()
        settled = entry.get("good") and not fresh
        if one.get("name") and not one.get("picture") and (looked is None or not settled and today - looked >= LOOK_AGAIN):
            due.append(one)
    due.sort(key=lambda one: str(one.get("date") or ""), reverse=True)
    return sorted(due, key=lambda one: (one["key"] not in _viewed, loaded_path(one) is not None))


def _some(job: JobRun) -> Iterator[None]:
    sets = _sets()
    todo = _due(sets, date.today())
    try:
        for start in range(0, len(todo), TITLES_PER_REQUEST):
            some = todo[start:start + TITLES_PER_REQUEST]
            pages = _pages(some)
            yield
            for one in some:
                job.counts[_load(one, pages.get(one["key"]) or {}, sets)] += 1
                yield
                if job.counts["loaded"] >= A_DAY:
                    return
    finally:
        _tell_history(job, "Yugipedia")


async def look(report: Callable[[str], None]) -> Dict[str, Any]:
    """The daily look for pictures: new sets, and again after some weeks those that had none. Never more than a few at once."""
    job = JobRun(FROM_YUGIPEDIA, "Set pictures")
    steps = _some(job)
    while await io_bound(next, steps, steps) is not steps:
        if job.counts["loaded"]:
            report(f"{job.counts['loaded']} loaded")
    return dict(job.counts)


jobs.register(JobKind(FROM_YGOPRODECK, "Set list and pictures", _from_ygoprodeck))
jobs.register(JobKind(FROM_YUGIPEDIA, "Set pictures from Yugipedia", _from_yugipedia))
