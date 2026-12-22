"""What the app does when it stops, so that no step can keep another one from running."""

import asyncio
import logging
from typing import Awaitable, Callable

logger = logging.getLogger(__name__)

SAVE_WAIT = 5.0  # seconds after which the updates are stopped although saving still runs


async def save_then_stop(save: Callable[[], Awaitable[None]], stop: Callable[[], Awaitable[None]],
                         wait: float = SAVE_WAIT) -> None:
    """Save the waiting edits, then stop the updates.

    NiceGUI runs its shutdown handlers one after another, and the first error ends the row. Here the
    edits are on disk before the updates are touched, whatever happens there; the updates are stopped
    also if saving fails or hangs. A slow save is never cut off: its edits would be lost.
    """
    saving = asyncio.ensure_future(save())
    await asyncio.wait({saving}, timeout=wait)
    stopping = asyncio.ensure_future(stop())
    await asyncio.wait({saving, stopping})
    for name, task in (("Saving the waiting edits", saving), ("Stopping the updates", stopping)):
        error = asyncio.CancelledError() if task.cancelled() else task.exception()
        if error:
            logger.error("%s failed while the app stops", name, exc_info=error)
