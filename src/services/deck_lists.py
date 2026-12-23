"""The structure and starter decks of Yugipedia, and what is in each that somebody has opened. They hardly ever change, so
they are kept: shown at once, also without a connection, and asked for again in the background after a week."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, TypeVar

from src.services import sources
from src.services.async_utils import io_bound
from src.services.yugipedia_service import DeckCard, StructureDeck, YugipediaService

logger = logging.getLogger(__name__)

KEPT = "decks.json"  # in the folder of the sources: ``decks``, and ``cards`` by title, each with the time ``at`` it is from
OLD = timedelta(days=7)
AGAIN_SECONDS = 3600  # after a question in the background that led to nothing

T = TypeVar("T")
_writing = threading.Lock()
_running: Set["asyncio.Task[None]"] = set()
_asked: Dict[str, float] = {}


def _path() -> str:
    return os.path.join(sources.SOURCES_DIR, KEPT)


def _read() -> Dict[str, Any]:
    kept = sources.read_json(_path())
    kept = kept if isinstance(kept, dict) else {}
    return {"decks": kept.get("decks"), "cards": kept["cards"] if isinstance(kept.get("cards"), dict) else {}}


def _keep(title: Optional[str], found: List[Any]) -> None:
    entry = {"at": sources.now().isoformat(), "list": [asdict(one) for one in found]}
    with _writing:
        kept = _read()
        if title is None:
            kept["decks"] = entry
        else:
            kept["cards"][title] = entry
        try:
            sources.write_json(_path(), kept, compact=True)
        except OSError as error:  # the answer is there all the same
            logger.warning("The lists of decks could not be kept: %s", error)


def _kept(title: Optional[str], kind: Callable[..., T]) -> tuple[List[T], bool]:
    """What is kept, and whether it is old. An entry that cannot be read is none."""
    kept = _read()
    entry = kept["decks"] if title is None else kept["cards"].get(title)
    try:
        return [kind(**one) for one in entry["list"]], sources.now() - datetime.fromisoformat(entry["at"]) >= OLD
    except (KeyError, TypeError, ValueError):
        return [], True


async def _shown(title: Optional[str], kind: Callable[..., T], ask: Callable[[], Awaitable[List[T]]]) -> List[T]:
    kept, old = await io_bound(_kept, title, kind)
    if not kept:
        return await ask()
    key = title or ""
    if old and time.monotonic() - _asked.get(key, -AGAIN_SECONDS) >= AGAIN_SECONDS:
        _asked[key] = time.monotonic()
        task = asyncio.create_task(_refresh(ask))
        _running.add(task)
        task.add_done_callback(_running.discard)
    return kept


async def _refresh(ask: Callable[[], Awaitable[Any]]) -> None:
    try:
        if await io_bound(sources.source_enabled, "yugipedia"):
            await ask()
    except Exception:
        logger.exception("The lists of decks could not be refreshed")


async def decks(service: YugipediaService) -> List[StructureDeck]:
    async def ask() -> List[StructureDeck]:
        missed: List[str] = []
        found = await service.get_all_decks(missed)
        if found and not missed:  # half a list is better than none, but must not take the place of a whole one
            await io_bound(_keep, None, found)
        return found

    return await _shown(None, StructureDeck, ask)


async def cards(service: YugipediaService, title: str) -> List[DeckCard]:
    """Without its promo and bonus cards."""
    async def ask() -> List[DeckCard]:
        found = (await service.get_deck_list(title))["main"]
        if found:
            await io_bound(_keep, title, found)
        return found

    return await _shown(title, DeckCard, ask)
