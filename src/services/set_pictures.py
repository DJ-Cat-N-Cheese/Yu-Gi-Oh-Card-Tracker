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
from dataclasses import dataclass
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
BETTER = 1.1  # a new picture takes the place of the one that is here if it is that much better
GOOD, FOREIGN, SIGN = 1.0, 0.6, 0.3  # what counts of a picture of the product, of one in another language, of a mere logo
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
    """What was found for each set: ``from`` which address its picture came, how much of it counts (``worth``), what was
    ``tried`` last at each source, and ``at`` which day. In earlier versions only the address."""
    return os.path.join(sources.SOURCES_DIR, set_picture_files.KNOWN)


def _known() -> Dict[str, Dict[str, Any]]:
    known = sources.read_json(_known_path())
    if not isinstance(known, dict):
        return {}
    return {key: entry if isinstance(entry, dict) else {"from": entry} for key, entry in known.items()}


def _note(key: str, entry: Mapping[str, Any]) -> None:
    with _noting:
        known = _known()
        known[key] = {**entry, "at": date.today().isoformat()}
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


@dataclass(frozen=True)
class Offer:
    """A picture that a source has for a set, before it is loaded."""

    address: str
    worth: float = GOOD


Offers = Dict[str, List[Offer]]  # by key of the set, the best first


def _of_yugipedia(some: List[Dict[str, Any]], sets: List[Dict[str, Any]]) -> Offers:
    pages = _pages(some)
    return {one["key"]: _files(one, pages.get(one["key"]) or {}, sets) for one in some}


# Every source says for up to 50 sets what it has. A picture is then taken for how good it is, whatever source it is from.
# A source that is new here is asked for every set, also where another one had something before.
SOURCES: Dict[str, Callable[[List[Dict[str, Any]], List[Dict[str, Any]]], Offers]] = {"yugipedia": _of_yugipedia}


def _files(one: Mapping[str, Any], page: Mapping[str, Any], sets: Iterable[Mapping[str, Any]]) -> List[Offer]:
    """Two files to try, the best first. A mere logo is none for a set that is a part of another one: the product of that
    one says more."""
    products, signs = choice.files_of(page)
    chosen = choice.CHOSEN.get(one["key"])
    names = list(dict.fromkeys([*([chosen] if chosen else []), *products]))[:2]
    if names:
        return [Offer(choice.address(name), FOREIGN if choice.is_foreign(name) else GOOD) for name in names]
    return [] if choice.main_of(one, sets) else [Offer(choice.address(name), SIGN) for name in signs[:1]]


def _load(one: Dict[str, Any], offers: Mapping[str, List[Offer]], sets: List[Dict[str, Any]]) -> str:
    """Load the picture of one set if there is a better one than what is here: ``loaded``, ``there`` or ``without``.
    ``offers`` by source."""
    key, here = one["key"], loaded_path(one)
    entry = {"from": None, "worth": GOOD, "tried": {}, **(_known().get(key) or {})} if here else {"from": None, "worth": 0.0, "tried": {}}
    if here and not entry.get("at"):  # stored before pictures were prepared
        _prepare_again(one, here)
    for listed in offers.values():
        same = next((offer for offer in listed if _same_file(entry["from"], offer.address)), None)
        if here and same:
            entry.update({"from": same.address, "worth": same.worth})
    if here and not any(offers.values()) and entry["from"] and _main_shows(one, sets):
        os.unlink(here)  # a logo from an earlier version, where the main set shows the product
        here, entry = None, {"from": None, "worth": 0.0, "tried": {}}
    best, content, tried = _quality(here) * entry["worth"], None, dict(entry["tried"])
    for source, listed in offers.items():
        # An English one that comes later is looked at, also if the one in another language is still listed.
        addresses = [offer.address for offer in listed if offer.worth >= listed[0].worth]
        if here and entry["from"] in addresses or tried.get(source) in addresses:
            continue
        tried[source] = None
        for offer in listed:
            found = _fetch_picture(offer.address)
            if found is None:  # a source can name a file that nobody has uploaded
                continue
            tried[source] = offer.address
            value = product_picture.quality(found) * offer.worth
            if value > best * BETTER:
                best, content = value, found
                entry.update({"from": offer.address, "worth": offer.worth})
            break
    if content:
        _save(one, content)
    _note(key, {**entry, "tried": tried})
    return "loaded" if content else "there" if here and any([entry["from"], *tried.values()]) else "without"


def _main_shows(one: Mapping[str, Any], sets: List[Dict[str, Any]]) -> bool:
    main = choice.main_of(one, sets)
    return main is not None and _stored_path(main) is not None


def _quality(path: Optional[str]) -> float:
    if path is None:
        return 0.0
    try:
        with open(path, "rb") as handle:
            return product_picture.quality(handle.read())
    except (OSError, ValueError, SyntaxError):  # what cannot be read is worth nothing
        return 0.0


def _offers(some: List[Dict[str, Any]], sets: List[Dict[str, Any]]) -> Dict[str, Dict[str, List[Offer]]]:
    """By key of the set and source."""
    answers = {source: ask(some, sets) for source, ask in SOURCES.items()}
    return {one["key"]: {source: answer.get(one["key"]) or [] for source, answer in answers.items()} for one in some}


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
            offers = _offers(some, sets)
            yield
            for one in some:
                _next(job, one, _load(one, offers[one["key"]], sets))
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
        settled = entry.get("worth") == GOOD and entry.get("from") and not fresh
        asked = looked is not None and set(entry.get("tried") or {}) >= set(SOURCES)
        if one.get("name") and not one.get("picture") and (not asked or not settled and today - looked >= LOOK_AGAIN):
            due.append(one)
    due.sort(key=lambda one: str(one.get("date") or ""), reverse=True)
    return sorted(due, key=lambda one: (one["key"] not in _viewed, loaded_path(one) is not None))


def _some(job: JobRun) -> Iterator[None]:
    sets = _sets()
    todo = _due(sets, date.today())
    try:
        for start in range(0, len(todo), TITLES_PER_REQUEST):
            some = todo[start:start + TITLES_PER_REQUEST]
            offers = _offers(some, sets)
            yield
            for one in some:
                job.counts[_load(one, offers[one["key"]], sets)] += 1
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
