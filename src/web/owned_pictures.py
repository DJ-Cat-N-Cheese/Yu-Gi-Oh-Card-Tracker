"""Fetches the small pictures of the owned cards once after the start, so that no page has to wait for them.

One after the other and slowly, as YGOPRODeck asks for. Large pictures are only fetched when somebody opens a card.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import List, Optional

from src.core.persistence import persistence
from src.services import background
from src.services.async_utils import io_bound
from src.services.image_manager import image_manager
from src.services.update_scheduler import switched_off
from src.services.sources import UpdateSettings
from src.services.ygo_api import ygo_service
from src.web import media

logger = logging.getLogger(__name__)

WAIT_SECONDS = 60.0  # the first pages after a start go first
PAUSE_SECONDS = 0.5  # as for every other request to YGOPRODeck, see ``sources.SOURCES``
MOST_FAILURES = 5  # in a row: the source is away, and the next start tries again

_task: Optional[asyncio.Task] = None


def _missing() -> List[int]:
    """The main picture of each owned card and that of each owned printing, if it is not here and the catalog has an address for it."""
    index, wanted = ygo_service.get_card_index(), {}
    to_be_had = {image.id for card in index.values() for image in card.card_images if image.image_url_small}
    for name in persistence.list_collections():
        try:
            cards = persistence.load_collection(name).cards
        except Exception:
            logger.warning("Pictures of owned cards: %s could not be read", name)
            continue
        for card in cards:
            known = index.get(card.card_id)
            main = known.card_images[0].id if known and known.card_images else card.card_id
            for image_id in (main, *(variant.image_id for variant in card.variants)):
                if image_id:
                    wanted[image_id] = None
    return [image_id for image_id in wanted if image_id in to_be_had and not os.path.isfile(image_manager.get_local_path(image_id))]


async def fetch_missing() -> int:
    await ygo_service.load_card_database()
    fetched = failed = 0
    for image_id in await io_bound(_missing):
        job = asyncio.ensure_future(media.small_picture(image_id))
        try:
            path = await asyncio.shield(job)
        except asyncio.CancelledError:
            await asyncio.wait({job})  # what writes its file is not left behind
            raise
        fetched, failed = (fetched + 1, 0) if path else (fetched, failed + 1)
        if failed >= MOST_FAILURES:
            logger.info("Pictures of owned cards: stopped, %s in a row could not be fetched", failed)
            break
        await asyncio.sleep(PAUSE_SECONDS)
    if fetched:
        logger.info("Pictures of owned cards: fetched %s", fetched)
    return fetched


async def _run() -> None:
    try:
        await asyncio.sleep(WAIT_SECONDS)
        if (await io_bound(UpdateSettings().get))["sources"]["ygoprodeck"]:
            await fetch_missing()
    except Exception:
        logger.exception("The pictures of the owned cards could not be fetched")


async def start() -> None:
    global _task
    if _task is None and not switched_off():
        _task = asyncio.get_running_loop().create_task(_run())


async def stop() -> None:
    global _task
    task, _task = _task, None
    if task is not None:
        task.cancel()
        await asyncio.wait({task})


background.register("pictures of owned cards", start, stop)
