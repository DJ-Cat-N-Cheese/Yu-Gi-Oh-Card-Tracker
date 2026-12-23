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
from typing import Any, Awaitable, Callable, Container, Dict, Iterator, List, Mapping, Optional, Set, Tuple
from urllib.parse import unquote, urlsplit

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
NO_THUMBNAIL = 200  # YGOPRODeck has pictures of 100 pixels width for most sets
BETTER = 1.1  # a new picture takes the place of the one that is here if it is that much better
PICKED, GOOD, FOREIGN, SIGN = 1.5, 1.0, 0.6, 0.3  # what counts of a picture somebody has picked, of the product, in another language, of a mere logo
LOOK_AGAIN = timedelta(days=21)  # a new set often gets its picture weeks later
NEW = timedelta(days=200)  # until then its first picture may be of the announcement
A_DAY = 60  # pictures that are asked for by themselves
TITLES_PER_REQUEST = 50
PARTS = 20  # an answer about so many sets comes in up to three
WIDTH = 500
YUGIPEDIA_API = "https://yugipedia.com/api.php"

_worked_out: Tuple[Optional[int], Dict[str, str]] = (None, {})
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
    # Earlier versions kept the picture of the main set under the id of the others too. Only those with an address are their own.
    return path if os.path.isfile(path) and (_known().get(_key(one)) or {}).get("from") else None


def _stored_path(one: Mapping[str, Any]) -> Optional[str]:
    return own_path(one["picture"]) if one.get("picture") else loaded_path(one)


async def shown_path(ref: str, once: Callable[..., Awaitable[Optional[str]]]) -> Optional[str]:
    """The picture for a code or the id of a set: its own, or that of the main set it is a part of, else ``None``.
    ``once`` runs a download, by key, and is told its address."""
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
    if found and not await io_bound(_is_sign, one):
        return found
    main = (await io_bound(_mains, await ygo_service.get_all_sets_info())).get(_key(one))
    return await _own(main, once) or found if main else found


def _mains(sets: List[Dict[str, Any]]) -> Mapping[str, Mapping[str, Any]]:
    """Which set stands for which other one, worked out once per list."""
    global _worked_out
    seen = hash(tuple((one.get("id"), one.get("code"), one.get("name"), one.get("primary")) for one in sets))
    found = _worked_out
    if found[0] != seen:
        found = _worked_out = seen, {key: _key(main) for key, main in choice.mains(sets).items()}
    by_key = {_key(one): one for one in sets if one.get("code")}
    return {key: by_key[main] for key, main in found[1].items() if main in by_key}


def _is_sign(one: Mapping[str, Any]) -> bool:
    """Whether its own picture is a mere logo. The product of the main set says more."""
    return not one.get("picture") and (_known().get(_key(one)) or {}).get("worth") == SIGN


async def _own(one: Mapping[str, Any], once: Callable[..., Awaitable[Optional[str]]]) -> Optional[str]:
    path = await io_bound(_stored_path, one)
    if path is None and _is_main(one) and one.get("image"):
        path = await once(f"set/{_key(one)}", lambda: image_manager.ensure_set_image(_key(one), one["image"]), one["image"])
    return path


def without_picture(sets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The sets whose picture a page would load from the address in the list of sets."""
    return [one for one in sets if one.get("code") and one.get("image") and _is_main(one) and _stored_path(one) is None]


def keep(one: Mapping[str, Any], content: bytes) -> bool:
    """Store the picture from the list of sets. ``False`` if it is too small. One that has arrived meanwhile stays."""
    prepared = _prepared(content, NO_THUMBNAIL)
    if prepared and loaded_path(one) is None:
        _save(one, prepared)
    return prepared is not None


async def keep_imported(one: Mapping[str, Any], address: str) -> None:
    """Load the picture of a set that somebody imports, if it has none."""
    if await io_bound(loaded_path, one):
        return
    key = _key(one)
    await io_bound(set_picture_files.put_aside, image_manager.get_set_image_path(key))  # that of another set, from an earlier version
    if await image_manager.ensure_set_image(key, address):
        await io_bound(_write_entry, key, {"from": address})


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


def _prepared(content: bytes, smallest: int = SMALLEST) -> Optional[bytes]:
    """The picture as it is stored. ``None`` if it cannot be read or is too small or too large."""
    try:
        with Image.open(io.BytesIO(content)) as picture:
            if picture.width * picture.height > MAX_PIXELS or max(picture.size) < smallest:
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


def _fetch_picture(url: str, smallest: int = SMALLEST) -> Optional[bytes]:
    """``None`` if there is none at this address. A source that refuses or is away ends the run (``SourceError``)."""
    try:
        sources.SourceClient.source_for(url)
    except ValueError:
        logger.warning("A set picture is on an unknown site: %s", urlsplit(url).hostname)
        return None
    response = sources.fetch(url, most=MAX_BYTES)
    if response.status_code in (401, 403, 429) or response.status_code >= 500:
        raise RuntimeError(f"{urlsplit(url).hostname} answered with an error ({response.status_code}). Try again later")
    return _prepared(response.content, smallest) if response.status_code == 200 else None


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
            if loaded_path(one):
                _next(job, one, "there")
            else:
                content = _fetch_picture(one["image"], NO_THUMBNAIL) if one.get("image") else None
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
    entries = {key: entry if isinstance(entry, dict) else {"from": entry} for key, entry in known.items()}
    return {key: {"worth": _worth(entry.get("from")), **entry} for key, entry in entries.items()}


def _worth(address: Optional[str]) -> float:
    name = unquote(str(address or "").rsplit("/", 1)[-1])
    return SIGN if choice.is_sign(name) else FOREIGN if choice.is_foreign(name) else GOOD


def _write_entry(key: str, entry: Mapping[str, Any]) -> None:
    with _noting:
        sources.write_json(_known_path(), {**_known(), key: dict(entry)})


def _pages(sets: List[Dict[str, Any]], early: bool = False) -> Dict[str, Dict[str, Any]]:
    """The article of each set with the names of its files, by picture key. Addresses follow from the names, and scaled
    pictures are not made for programs, so nothing else has to be asked."""
    titles = {one["key"]: " ".join(one["name"].replace("|", " ").split()) for one in sets}
    found: Dict[str, Dict[str, Any]] = {}
    moves: Dict[str, Dict[str, str]] = {"normalized": {}, "redirects": {}}
    more: Mapping[str, Any] = {}
    for _ in range(PARTS):
        response = sources.fetch(YUGIPEDIA_API, {
            "action": "query", "format": "json", "formatversion": 2, "redirects": 1, "prop": "pageimages|images",
            "piprop": "name", "pilimit": TITLES_PER_REQUEST, "imlimit": 500, "maxlag": 5,
            "titles": "|".join(dict.fromkeys(titles.values())), **more}, early=early and not more)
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
        if not answer.get("continue") or answer["continue"] == more:
            break
        more = answer["continue"]
    else:
        logger.warning("Yugipedia has more to say about %d sets than is asked for", len(sets))
    for moved in moves.values():
        titles = {key: moved.get(title, title) for key, title in titles.items()}
    return {key: found[title] for key, title in titles.items() if title in found}


@dataclass(frozen=True)
class Offer:
    """A picture that a source has for a set, before it is loaded."""

    address: str
    worth: float = GOOD


Offers = Dict[str, List[Offer]]  # by key of the set, the best first


def _of_yugipedia(some: List[Dict[str, Any]], early: bool) -> Offers:
    pages = _pages(some, early)
    return {key: _files(key, page) for key, page in pages.items()}


# What each source has for up to 50 sets. ``early``: a person has just started this. A picture is then taken for how good it
# is, whatever source it is from. A source that is new here is asked for every set, also where another one had something.
SOURCES: Dict[str, Callable[[List[Dict[str, Any]], bool], Offers]] = {"yugipedia": _of_yugipedia}


def _files(key: str, page: Mapping[str, Any]) -> List[Offer]:
    """Two files to try, the best first, or a mere logo."""
    products, signs = choice.files_of(page)
    if key in choice.CHOSEN and choice.CHOSEN[key] is None:
        return []
    chosen = [choice.CHOSEN[key]] if key in choice.CHOSEN else []
    names = list(dict.fromkeys([*chosen, *products]))[:2] or signs[:1]
    return [Offer(address, PICKED if name in chosen else _worth(address)) for name in names if (address := choice.address(name))]


def _load(one: Dict[str, Any], offers: Mapping[str, List[Offer]], asked: Optional[List[str]] = None) -> str:
    """Load the picture of one set if there is a better one than what is here: ``loaded``, ``there`` or ``without``.
    ``offers`` by source. What is here never goes without a better one. ``asked`` gets the addresses that were asked for."""
    key, here = one["key"], loaded_path(one)
    nothing = {"from": None, "worth": GOOD, "tried": {}}
    entry = {**nothing, **(_known().get(key) or {})} if here else nothing
    if here and entry["from"] and key in choice.CHOSEN and choice.CHOSEN[key] is None:  # a card, from an earlier version
        set_picture_files.put_aside(here)
        here, entry = None, nothing
    if here and (not entry.get("at") or not _is_webp(here)):  # not prepared yet
        _prepare_again(one, here)
    for listed in offers.values():
        same = next((offer for offer in listed if _same_file(entry["from"], offer.address)), None)
        if here and same:
            entry.update({"from": same.address, "worth": same.worth})
    # Any picture of the product is better than a logo.
    best, content, tried = 0.0 if entry["worth"] == SIGN else _quality(here) * entry["worth"], None, dict(entry["tried"])
    for source, listed in offers.items():
        # An English one that comes later is looked at, also if the one in another language is still listed.
        addresses = [offer.address for offer in listed if offer.worth >= listed[0].worth]
        known = next((address for address in (entry["from"], tried.get(source)) if address in addresses), None)
        if here and known:
            tried[source] = known
            continue
        tried[source] = None
        for offer in listed:
            # A logo only fills an empty place, another language also that of a logo or of another language.
            if (here or content) and (offer.worth == SIGN or offer.worth == FOREIGN and entry["worth"] > FOREIGN):
                break
            if asked is not None:
                asked.append(offer.address)
            found = _fetch_picture(offer.address)
            if found is None:  # a source can name a file that nobody has uploaded
                continue
            tried[source] = offer.address
            value = product_picture.quality(found) * offer.worth
            if value > best * BETTER or offer.worth >= GOOD and entry["worth"] == FOREIGN:
                best, content = value, found
                entry.update({"from": offer.address, "worth": offer.worth})
            break
    if content:
        _save(one, content)
    _write_entry(key, {**entry, "tried": tried, "at": date.today().isoformat()})
    return "loaded" if content else "there" if here and any([entry["from"], *tried.values()]) else "without"


def _quality(path: Optional[str]) -> float:
    if path is None:
        return 0.0
    try:
        with open(path, "rb") as handle:
            return product_picture.quality(handle.read())
    except (OSError, ValueError, SyntaxError):  # what cannot be read is worth nothing
        return 0.0


def _offers(some: List[Dict[str, Any]], parts: Container[str], early: bool = False) -> Dict[str, Dict[str, List[Offer]]]:
    """By key of the set and source. A mere logo is none for the ``parts`` of another set, whose product says more."""
    answers = {source: ask(some, early) for source, ask in SOURCES.items()}
    return {one["key"]: {source: [offer for offer in answer.get(one["key"]) or [] if offer.worth != SIGN or one["key"] not in parts]
                         for source, answer in answers.items()} for one in some}


def _same_file(earlier: Optional[str], address: str) -> bool:
    """Also if ``earlier`` is the address of a scaled one, ``…/thumb/a/ab/Name.png/500px-Name.png``: 500 pixels do."""
    return bool(earlier) and (earlier == address or f"/{address.rsplit('/', 1)[1]}/" in earlier)


def _is_webp(path: str) -> bool:
    with open(path, "rb") as handle:
        return handle.read(12)[8:] == b"WEBP"


def _prepare_again(one: Mapping[str, Any], path: str) -> None:
    with open(path, "rb") as handle:
        content = _prepared(handle.read())
    if content:
        _save(one, content)


def _from_yugipedia(job: JobRun) -> Iterator[None]:
    job.step = "Loading pictures"
    sets = _sets()
    todo, parts = _go_on(job, [one for one in sets if one.get("name")]), _mains(sets)
    try:
        for start in range(0, len(todo), TITLES_PER_REQUEST):
            some = todo[start:start + TITLES_PER_REQUEST]
            offers = _offers(some, parts, early=not job.by_itself)
            yield
            for one in some:
                _next(job, one, _load(one, offers[one["key"]]))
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
        settled = entry.get("worth", 0) >= (PICKED if choice.CHOSEN.get(one["key"]) else GOOD) and entry.get("from") and not fresh
        asked = looked is not None and set(entry.get("tried") or {}) >= set(SOURCES)
        if one.get("name") and not one.get("picture") and (not asked or not settled and today - looked >= LOOK_AGAIN):
            due.append(one)
    due.sort(key=lambda one: str(one.get("date") or ""), reverse=True)
    return sorted(due, key=lambda one: (one["key"] not in _viewed, loaded_path(one) is not None))


def _some(job: JobRun) -> Iterator[None]:
    sets, asked = _sets(), []
    todo, parts = _due(sets, date.today()), _mains(sets)
    try:
        for start in range(0, len(todo), TITLES_PER_REQUEST):
            some = todo[start:start + TITLES_PER_REQUEST]
            offers = _offers(some, parts)
            yield
            for one in some:
                job.counts[_load(one, offers[one["key"]], asked)] += 1
                yield
                if len(asked) >= A_DAY:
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
