"""Pictures for the web app under ``/media``: cards, sets, storage and flags.

The browser only ever talks to this server. A picture that is not stored yet is
fetched here, from the address in the card catalog, and kept. ``?v=`` with the
picture's version lets the browser keep it for a year; with an old one the
browser asks again, and gets ``304`` if nothing changed. So it does without one,
except for cards and flags: those it keeps for an hour, and shows for a week more
while it asks. A person never replaces such a picture, only the app does when it
repairs one; an own artwork gets a new number and so a new address. The pictures of sets and storage can be replaced.

A browser has six connections to this server. A site that does not answer must not hold them, or no other page opens:
after a moment the answer is "no picture", and the page asks again later. Two pictures in a row without an answer make a
site silent; one can just be large.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Awaitable, Callable, Dict, Optional, Set
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles

from src.api.auth import require_scope
from src.api.common import not_found
from src.services import image_sync, set_pictures, storage
from src.services.async_utils import io_bound
from src.services.image_manager import CARD_BACK, FLAG, image_manager
from src.services.ygo_api import ygo_service

router = APIRouter(prefix="/media", include_in_schema=False, dependencies=[Depends(require_scope("read"))])

IMMUTABLE = "private, max-age=31536000, immutable"
REVALIDATE = "private, no-cache"
KEEP = "private, max-age=3600, stale-while-revalidate=604800"
RETRY_AFTER_SECONDS = 600  # a picture that could not be fetched is not asked for again for this long
PATIENCE_SECONDS = 2.5  # a page waits this long for a picture that is not here yet; the download goes on without it
SILENCE_SECONDS = 60  # so long nobody waits for a site that did not answer, and it is asked for nothing new
MAX_REMEMBERED_FAILURES = 10_000
MOST_LATER = 50  # pictures by site that are loaded once it answers again
STORAGE_SUFFIXES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
                    ".webp": "image/webp"}


class MissingPictures:
    """Fetches missing pictures once, however many tiles ask for the same one."""

    def __init__(self) -> None:
        self._running: Dict[str, asyncio.Task] = {}
        self._failed: Dict[str, float] = {}  # until when
        self._silent: Dict[str, float] = {}  # by site: until when
        self._waiting: Dict[str, Set[str]] = {}  # by site: the pictures it gave no answer to since its last one
        self._answered: Dict[str, float] = {}  # by site: when the last picture arrived
        self._later: Dict[str, Dict[str, Callable[[], Awaitable[Optional[str]]]]] = {}  # by site: wanted while it was silent

    def failed(self, key: str) -> bool:
        return time.monotonic() < self._failed.get(key, 0.0)

    def note_failure(self, key: str, seconds: float = RETRY_AFTER_SECONDS) -> None:
        if len(self._failed) >= MAX_REMEMBERED_FAILURES:
            self._failed.clear()
        self._failed[key] = time.monotonic() + seconds

    async def fetch(self, key: str, download: Callable[[], Awaitable[Optional[str]]], url: str = "",
                    patient: bool = False) -> Optional[str]:
        """``url``: where the picture is; its site counts. ``patient``: for work in the background, that holds no page."""
        site, began = urlsplit(url).hostname or "", time.monotonic()
        if self.failed(key):
            return None
        task = self._running.get(key)
        if not patient and began < self._silent.get(site, 0.0):
            later = self._later.setdefault(site, {})
            if task is None and len(later) < MOST_LATER:
                later[key] = download
            return None
        if task is None:
            task = self._start(key, site, download)
        # A browser that scrolls on and drops its request must not stop the download for others.
        if patient:
            return await asyncio.shield(task)
        done, _ = await asyncio.wait({task}, timeout=PATIENCE_SECONDS)
        if done:
            return task.result()
        self._note_silence(key, site, began)
        return None

    def _note_silence(self, key: str, site: str, began: float) -> None:
        if self._answered.get(site, 0.0) >= began:
            return
        waiting = self._waiting.setdefault(site, set())
        waiting.add(key)
        if len(waiting) > 1:  # one large picture does not make a site silent
            self._silent[site] = time.monotonic() + SILENCE_SECONDS

    def _start(self, key: str, site: str, download: Callable[[], Awaitable[Optional[str]]]) -> "asyncio.Task[Optional[str]]":
        self._later.get(site, {}).pop(key, None)
        task = self._running[key] = asyncio.create_task(self._run(key, site, download))
        return task

    def _go_on(self, site: str) -> None:
        """One download that has ended starts one that was wanted meanwhile, so there are never more at once than pages asked for."""
        later = self._later.get(site, {})
        while later and time.monotonic() >= self._silent.get(site, 0.0):
            key, download = next(iter(later.items()))
            del later[key]
            if key not in self._running and not self.failed(key):
                self._start(key, site, download)
                return

    async def _run(self, key: str, site: str, download: Callable[[], Awaitable[Optional[str]]]) -> Optional[str]:
        began, no_answer = time.monotonic(), []  # filled by ``image_sync.note_error``
        image_sync.unanswered.set(no_answer)  # this task has a context of its own
        try:
            path = await download()
        finally:
            self._running.pop(key, None)
        if path is not None:
            self._answered[site] = time.monotonic()
            self._failed.pop(key, None)
            self._silent.pop(site, None)
            self._waiting.pop(site, None)
        elif no_answer:  # it may only be the connection
            self.note_failure(key, SILENCE_SECONDS)
            self._note_silence(key, site, began)
        else:
            self.note_failure(key)
            self._waiting.pop(site, None)
        self._go_on(site)
        return path

    def forget_failures(self) -> None:
        self._failed.clear()


missing_pictures = MissingPictures()


def picture_version(path: str) -> Optional[str]:
    """The ``v`` of a stored picture; ``None`` if it is not stored."""
    try:
        return format(os.stat(path).st_mtime_ns // 1_000_000, "x")
    except FileNotFoundError:
        return None


async def _send(request: Request, path: Optional[str], version: Optional[str], media_type: str,
                unversioned: str = REVALIDATE) -> Response:
    current = await io_bound(picture_version, path) if path else None
    if path is None or current is None:
        missing = not_found("No picture")
        missing.headers = {"Cache-Control": "no-store"}
        raise missing
    etag = f'"{current}"'
    headers = {"Cache-Control": IMMUTABLE if version == current else unversioned if version is None else REVALIDATE,
               "ETag": etag}
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return FileResponse(path, media_type=media_type, headers=headers)


def _card_image_url(image_id: int, high: bool) -> Optional[str]:
    card = ygo_service.get_card(image_id)
    cards = [card] if card else ygo_service.get_card_index().values()
    for candidate in cards:
        for image in candidate.card_images:
            if image.id == image_id:
                return image.image_url if high else image.image_url_small
    return None


async def _fetch_card_picture(image_id: int, high: bool, patient: bool = False) -> Optional[str]:
    key = f"card/{image_id}/{'large' if high else 'normal'}"
    if missing_pictures.failed(key):
        return None
    await ygo_service.load_card_database()
    url = await io_bound(_card_image_url, image_id, high)
    if not url:
        missing_pictures.note_failure(key)
        return None
    return await missing_pictures.fetch(key, lambda: image_manager.ensure_image(image_id, url, high_res=high), url, patient)


async def small_picture(image_id: int) -> Optional[str]:
    """For work in the background: fetched together with a page that asks for the same one."""
    return await _fetch_card_picture(image_id, False, patient=True)


@router.get("/cards/{image_id}")
async def card_picture(request: Request, image_id: int = Path(..., ge=1, lt=10 ** 12), v: Optional[str] = None,
                       size: str = Query("normal", pattern="^(normal|large)$")) -> Response:
    high = size == "large"
    path: Optional[str] = image_manager.get_local_path(image_id, high)
    if not await io_bound(os.path.isfile, path):
        path = await _fetch_card_picture(image_id, high)
    return await _send(request, path, v, "image/jpeg", KEEP)


@router.get("/card-back")
async def card_back(request: Request, v: Optional[str] = None) -> Response:
    """The back of every card. ``404`` as long as it could not be fetched; pages then draw a plain one."""
    path = await io_bound(image_manager.stored_card_back)
    if path is None:
        path = await missing_pictures.fetch("card-back", image_manager.ensure_card_back, CARD_BACK)
    return await _send(request, path, v, "image/jpeg", KEEP)


@router.get("/sets/{code}")
async def set_picture(request: Request, code: str = Path(..., pattern=r"^[A-Za-z0-9_-]{1,24}(~[a-z0-9-]{1,200})?$"),
                      v: Optional[str] = None) -> Response:
    """``code``: also the id of a set. The code alone stands for its main set."""
    return await _send(request, await set_pictures.shown_path(code, missing_pictures.fetch), v, "image/jpeg")


@router.get("/own-sets/{name}")
async def own_set_picture(request: Request, name: str = Path(..., pattern=r"^[0-9a-f]{24}\.jpg$"), v: Optional[str] = None) -> Response:
    """A picture somebody chose for one set, also if its code belongs to several."""
    return await _send(request, set_pictures.own_path(name), v, "image/jpeg")


@router.get("/flags/{country}")
async def flag_picture(request: Request, country: str = Path(..., pattern=r"^[A-Za-z]{2}$"),
                       v: Optional[str] = None) -> Response:
    path = image_manager.get_flag_image_path(country)
    if not await io_bound(os.path.isfile, path):
        path = await missing_pictures.fetch(f"flag/{country.lower()}",
                                            lambda: image_manager.ensure_flag_image(country), FLAG)
    return await _send(request, path, v, "image/png", KEEP)


@router.get("/storage/{filename}")
async def storage_picture(request: Request, filename: str = Path(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,199}$"),
                          v: Optional[str] = None) -> Response:
    media_type = STORAGE_SUFFIXES.get(os.path.splitext(filename)[1].lower())
    path = os.path.join(storage.image_dir(), filename)  # the account's own pictures only
    if media_type is None or os.path.islink(path) or not await io_bound(os.path.isfile, path):
        return await _send(request, None, v, "")
    return await _send(request, path, v, media_type)


debug_router = APIRouter(prefix="/media/debug", include_in_schema=False,
                         dependencies=[Depends(require_scope("admin"))])
_debug_files = StaticFiles(directory="debug", check_dir=False)


@debug_router.get("/{path:path}")
async def debug_file(request: Request, path: str) -> Response:
    """Scanner debug pictures; only registered with ``OPENYUGI_ENABLE_DEBUG_STATIC``."""
    return await _debug_files.get_response(os.path.normpath(path), request.scope)
