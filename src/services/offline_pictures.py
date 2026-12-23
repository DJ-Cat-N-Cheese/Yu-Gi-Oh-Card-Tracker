"""Everything for use without a connection: the button "Download everything for offline use" on the page Updates.

Loads what the pages would load one by one: the small and the large picture of every artwork in the card database, and
the pictures of the sets. They go to the same files, from the same addresses. Only a person starts it. It asks one thing at a
time and shares the pauses of the other requests (``sources.SPACING``), so it takes hours; pages that want a picture
meanwhile do not wait for it. What is here is never loaded again, so a run that was stopped goes on with the next one.

The pace: YGOPRODeck allows 20 questions a second to its API, but gives no number for pictures, only that whoever loads
"a very high volume of images per second" is blocked. So it stays at the pause that every request to it has.

After a refusal or no answer it waits some minutes and goes on with the next picture. After several in a row it ends, and
says why. A missing picture is no refusal: YGOPRODeck answers 404 for it (asked on 23 December 2026). After many of these in
a row it asks for up to three that did come before. Only if one comes are the others really missing, and noted. Its refusals stop nothing else: prices and cards come from other addresses.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import shutil
from collections import deque
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.audit import audit
from src.services import background, image_sync, set_pictures, sources, ygo_api
from src.services.image_manager import image_manager
from src.services.jobs import OPEN, JobRun, jobs
from src.services.offload import io_bound
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)

KIND = "offline_pictures"
TITLE = "Offline download"
FROM = ("ygoprodeck", "yugipedia")  # pictures of other sites load when a page shows them
SMALL, LARGE, SET = 28_000, 187_000, 275_000  # bytes: averages of a real collection
ANSWER_SECONDS = 0.15  # an answer takes about so long; then comes the pause of its source
SPARE = 1_000_000_000  # stays free on the disk
WAITS = {"refused": (300, 600, 1200, 1800), "silent": (10, 60, 300, 600)}  # seconds, after the first, second ... in a row
LONGEST_WAIT = 3600  # a site that wants to be left alone for longer ends the run
NOT_THERE = "offline_pictures.json"  # in the folder of the sources: file names that no source has, and when that was seen
LOOK_AGAIN = timedelta(days=21)
MOST_MISSING = 20  # in a row, then it is checked whether the source still has any
CONTROLS = 3  # so many that are known to have been there are asked for, until one comes


class NotNow(Exception):
    """It cannot start. The text is for people."""


@dataclass(frozen=True)
class Wanted:
    name: str  # of the file
    path: str
    url: str
    size: int  # estimated
    seconds: float  # estimated
    keep: Callable[[bytes], bool]  # False: not good enough
    sort: str  # those of one sort are in one place at the source, so they can be away together


@dataclass(frozen=True)
class Trouble:
    kind: str  # of WAITS
    words: str
    wait: float = 0  # what the site asks for


def _source(url: Optional[str]) -> Optional[sources.Source]:
    try:
        source = sources.SourceClient.source_for(url or "")
    except ValueError:
        return None
    return source if source.key in FROM else None


def _not_there() -> Dict[str, str]:
    known = sources.read_json(os.path.join(sources.SOURCES_DIR, NOT_THERE))
    since = (date.today() - LOOK_AGAIN).isoformat()
    return {name: str(day) for name, day in known.items() if str(day) > since} if isinstance(known, dict) else {}


def _note_not_there(names: List[str]) -> None:
    if names:
        day = date.today().isoformat()
        sources.write_json(os.path.join(sources.SOURCES_DIR, NOT_THERE), {**_not_there(), **{name: day for name in names}})


def _stored(folder: str) -> set:
    try:
        with os.scandir(folder) as files:
            return {one.name for one in files if one.name.endswith(".jpg") and one.stat().st_size > 0}
    except FileNotFoundError:
        return set()


@dataclass
class Missing:
    todo: List[Wanted]
    not_available: int  # no source had them lately
    known: Dict[str, List[str]]  # by sort: the addresses of pictures that did come from there
    has_lists: bool = True  # without the list of cards or sets nobody knows what is missing


def _list(cards: List[Any], sets: List[Dict[str, Any]]) -> Missing:
    """What is missing, the small pictures first: they are on every page."""
    known: Dict[str, List[str]] = {}
    unavailable = set()
    folder, gone = image_manager.images_dir, _not_there()
    here = _stored(folder)
    small, large = {}, {}
    for card in cards:
        for image in card.card_images or []:
            for found, url, high in ((small, image.image_url_small, False), (large, image.image_url, True)):
                source = _source(url)
                if image.id is None or image.id in found or source is None:
                    continue
                name = image_sync.image_filename(image.id, high)
                sort = f"{source.key} {'large' if high else 'small'}"
                if name in here:
                    known.setdefault(sort, []).append(url)
                elif name in gone:
                    unavailable.add(name)
                else:
                    found[image.id] = Wanted(name, os.path.join(folder, name), url, LARGE if high else SMALL, source.pause + ANSWER_SECONDS,
                                             lambda body, name=name, high=high, url=url: image_sync.store_picture(folder, name, body, high, url), sort)
    covers = []
    for one in set_pictures.without_picture(sets):
        path = image_manager.get_set_image_path(one.get("id") or one["code"])
        name = f"sets/{os.path.basename(path)}"
        source = _source(one["image"])
        if source and name in gone:
            unavailable.add(name)
        elif source:
            covers.append(Wanted(name, path, one["image"], SET, source.pause + ANSWER_SECONDS, lambda body, one=one: set_pictures.keep(one, body), f"{source.key} sets"))
    return Missing([*small.values(), *covers, *large.values()], len(unavailable), known)


async def _missing(ask: bool) -> Missing:
    """``ask``: the list of sets may be loaded if it is not here. The card database itself never is."""
    has_cards, has_sets = [await io_bound(os.path.exists, path) for path in (ygo_service._get_db_file("en"), ygo_api.SETS_FILE)]
    cards = await ygo_service.load_card_database() if has_cards else []
    try:
        sets = await ygo_service.get_all_sets_info() if ask or has_sets else []
    except (OSError, ValueError, sources.SourceError):  # not here, and there is no connection
        sets = []
    missing = await io_bound(_list, cards, sets)
    missing.has_lists = has_cards and has_sets
    return missing


def _free() -> int:
    return shutil.disk_usage(image_manager.images_dir).free


def _gigabytes(size: int) -> str:
    return f"{size / 1e9:.1f} GB"


class Download:
    """One run at a time, beside the other jobs: it would hold them up for hours."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._run: Optional[JobRun] = None
        self._stop = asyncio.Event()
        self._starting = asyncio.Lock()

    async def size(self) -> Dict[str, Any]:
        missing = await _missing(ask=False)
        todo = missing.todo
        size = sum(one.size for one in todo)
        return {"pictures": len(todo), "not_available": missing.not_available, "has_lists": missing.has_lists, "bytes": size, "seconds": round(sum(one.seconds for one in todo)),
                "free_bytes": await io_bound(_free), "needed_bytes": size + SPARE if todo else 0}

    async def start(self) -> JobRun:
        """``NotNow`` if it cannot. If it runs already, that is the answer."""
        async with self._starting:
            if self._run is not None and self._run.state in OPEN:
                return self._run
            if image_sync.sync_job.running:
                raise NotNow("The card pictures are being looked for at the moment. Try again when that has ended")
            missing = await _missing(ask=True)
            todo = missing.todo
            needed, free = sum(one.size for one in todo) + SPARE, await io_bound(_free)
            if todo and free < needed:
                raise NotNow(f"Not enough free space: {_gigabytes(needed)} are needed, {_gigabytes(free)} are free")
            self._stop, loop = asyncio.Event(), asyncio.get_running_loop()
            stop = self._stop
            self._run = run = jobs.begin(KIND, TITLE, cancel=lambda: loop.call_soon_threadsafe(stop.set))
            self._task = asyncio.create_task(self._work(run, missing))
            return run

    async def close(self) -> None:
        """The app ends."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task})

    async def _work(self, run: JobRun, missing: Missing) -> None:
        run.total = len(missing.todo)
        client = image_sync.AiohttpClient(sources.app_user_agent(), allowed=lambda url: _source(url) is not None)
        try:
            await self._load(run, client, missing)
        except asyncio.CancelledError:
            jobs.end(run, "cancelled")
            raise
        except Exception as error:
            logger.warning("The pictures for offline use stopped: %s", error)
            jobs.end(run, "failed", sources.reason(error))
        else:
            jobs.end(run, "cancelled" if self._stop.is_set() else "done")
        finally:
            await client.close()
            if run.counts["loaded"]:
                await io_bound(audit.record, "images", KIND, "sync", after=dict(run.counts),
                               summary=f"Loaded {run.counts['loaded']} pictures for offline use")

    async def _load(self, run: JobRun, client: Any, missing: Missing) -> None:
        todo, again, in_a_row = deque(missing.todo), set(), 0
        known = missing.known
        without: Dict[str, List[Tuple[str, bool]]] = {}  # by sort, since the last one that came: names, and whether to note them

        async def still_has(sort: str) -> bool:
            """Whether one of some pictures that came from there before still comes. It waits after a refusal, as always."""
            nonlocal in_a_row
            # Rather those of the same sort. Without any, those of the same source.
            urls = known.get(sort) or [url for other, some in known.items() if other.split()[0] == sort.split()[0] for url in some]
            for url in random.sample(urls, min(CONTROLS, len(urls))):  # others each time: one of them may be gone for good
                while isinstance(response := await self._ask(client, url), Trouble):
                    in_a_row += 1
                    await self._wait(run, response, in_a_row)
                if response is None:
                    return False
                in_a_row = 0
                if isinstance(response, image_sync.HttpResponse) and response.status == 200 \
                        and await io_bound(image_sync.image_info, response.body) is not None:
                    return True
            return False

        async def really_missing(sort: str) -> None:
            await io_bound(_note_not_there, [name for name, noted in without.pop(sort, []) if noted])

        while todo and not self._stop.is_set():
            run.step = None
            one = todo.popleft()
            result = await self._one(client, one)
            if result is None:
                break
            if isinstance(result, Trouble):
                in_a_row += 1
                if one.name in again:
                    run.counts["failed"] += 1
                    run.done += 1
                else:  # at the end once more
                    again.add(one.name)
                    todo.append(one)
                if todo:
                    await self._wait(run, result, in_a_row)
                continue
            if result != "there":
                in_a_row = 0
            run.counts["without" if result == "unreadable" else result] += 1
            run.done += 1
            if result == "loaded":
                known.setdefault(one.sort, []).append(one.url)
                await really_missing(one.sort)
            elif result != "there":
                row = without.setdefault(one.sort, [])
                row.append((one.name, result == "without"))
                if len(row) >= MOST_MISSING:
                    if not await still_has(one.sort):
                        if self._stop.is_set():
                            break
                        raise RuntimeError(f"{_source(one.url).title} had none of the last {len(row)} pictures. What is loaded stays; try again later")
                    await really_missing(one.sort)
            jobs.tell(run)
        for sort in [sort for sort in without if not self._stop.is_set()]:
            if await still_has(sort):
                await really_missing(sort)

    async def _wait(self, run: JobRun, trouble: Trouble, in_a_row: int) -> None:
        waits = WAITS[trouble.kind]
        if in_a_row > len(waits) or trouble.wait > LONGEST_WAIT:
            raise RuntimeError(f"{trouble.words}. What is loaded stays; go on later")
        seconds = max(waits[in_a_row - 1], trouble.wait)
        run.step = f"{trouble.words}, goes on in {f'{round(seconds / 60)} min' if seconds >= 60 else f'{round(seconds)} s'}"
        run.told = 0.0  # this one is not left out
        jobs.tell(run)
        await self._pause(seconds)
        run.told = 0.0

    async def _pause(self, seconds: float) -> None:
        """Ends at once when somebody presses Stop."""
        try:
            await asyncio.wait_for(self._stop.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _one(self, client: Any, one: Wanted) -> Any:
        """``there``, ``loaded``, ``without`` (the source does not have it), ``unreadable`` (what came is no picture, or it
        is somewhere else: not noted, the next run asks again), or what went wrong. ``None``: stopped."""
        is_here, free = await io_bound(_look, one.path)
        if is_here:  # a page has loaded it meanwhile
            return "there"
        if free < SPARE:
            raise RuntimeError(f"The disk is almost full: {_gigabytes(free)} are free. What is loaded stays")
        response = await self._ask(client, one.url)
        if response is None or isinstance(response, (Trouble, str)):
            return response
        if response.status == 200 and await io_bound(image_sync.image_info, response.body) is None:
            return "unreadable"  # for example the sign-in page of a network
        return "loaded" if response.status == 200 and await io_bound(one.keep, response.body) else "without"

    async def _ask(self, client: Any, url: str) -> Any:
        """The answer, ``unreadable`` if it is at an address that is not asked, or what went wrong. ``None``: stopped."""
        source = _source(url)
        await self._pause(sources.SPACING.wait(source))
        if self._stop.is_set():
            return None
        try:
            response = await client.get(url)
        except image_sync.WrongAddress as error:
            logger.info("%s", error)
            return "unreadable"
        except Exception as error:  # whatever it is, the next picture may work
            logger.info("%s could not be loaded: %s: %s", url, type(error).__name__, error)
            return Trouble("silent", f"No answer from {source.title}")
        finally:
            sources.SPACING.answered(source)
        status = response.status
        if status in (401, 403, 429) or status >= 500:
            return Trouble("refused", f"{source.title} {'is busy' if status >= 500 else 'refuses at the moment'}", _asked_wait(response))
        return response


def _look(path: str) -> Tuple[bool, int]:
    return os.path.isfile(path) and os.path.getsize(path) > 0, _free()


def _asked_wait(response: image_sync.HttpResponse) -> float:
    return sources.SourceClient()._retry_after(response) or 0.0


download = Download()
background.register(KIND, lambda: None, download.close)
