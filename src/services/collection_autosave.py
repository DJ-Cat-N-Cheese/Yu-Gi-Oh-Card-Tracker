"""Delayed saves that always write the collection they were scheduled for.

Pages change a collection in memory and save it a moment later. The pair
``(collection, file name)`` is fixed when the save is scheduled, so switching
to another collection, a slow load or a second edit can never send one
collection to another file or drop an edit (#583). No UI imports here: the page
passes the coroutine that writes, and is told about failures.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

SAVE_DELAY = 2.0

Pair = Tuple[Any, str]
_with_unsaved_edits: Set["CollectionAutosave"] = set()  # strong: outlives a closed browser tab


class CollectionAutosave:
    """The unsaved collections of one page and the timer that saves them."""

    def __init__(self, write: Callable[[Any, str], Awaitable[None]],
                 on_error: Optional[Callable[[str, Exception], None]] = None):
        self._write = write
        self._on_error = on_error
        self._pending: Dict[int, Pair] = {}  # by object, in the order of the first unsaved edit
        self._failed: Set[int] = set()
        self._timer: Optional[asyncio.Task] = None
        self._lock: Optional[asyncio.Lock] = None

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def mark_unsaved(self, collection: Any, filename: str) -> None:
        self._pending[id(collection)] = (collection, filename)
        self._failed.discard(id(collection))
        _with_unsaved_edits.add(self)

    def schedule(self, collection: Any, filename: str) -> asyncio.Task:
        """Save ``collection`` to ``filename`` after a pause; a new edit restarts the pause."""
        self.mark_unsaved(collection, filename)
        self._stop_timer()
        self._timer = asyncio.create_task(self._save_later())
        return self._timer

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()  # only ever stops the waiting, see _save_later
            self._timer = None

    async def _save_later(self) -> None:
        try:
            await asyncio.sleep(SAVE_DELAY)
        except asyncio.CancelledError:
            return
        self._timer = None  # from here on the save runs to its end
        try:
            await self.flush()
        except Exception:
            pass  # logged and reported by flush; the edits stay pending

    async def flush(self) -> None:
        """Save every unsaved collection now, one after the other.

        A collection that could not be saved stays pending; after trying all of
        them, the first error is raised.
        """
        self._stop_timer()
        if self._lock is None:
            self._lock = asyncio.Lock()
        first_error: Optional[Exception] = None
        async with self._lock:
            for key, pair in list(self._pending.items()):
                if self._pending.pop(key, None) is None:
                    continue
                try:
                    await self._write(*pair)
                except Exception as error:
                    logger.error("Could not save %s: %s", pair[1], error)
                    if key not in self._pending:  # no newer edit is waiting
                        self._pending[key] = pair
                    self._failed.add(key)
                    first_error = first_error or error
                    if self._on_error is not None:
                        self._on_error(pair[1], error)
                except BaseException:
                    self._pending.setdefault(key, pair)
                    raise
        self._update_registry()
        if first_error is not None:
            raise first_error

    def discard(self, filename: str) -> None:
        """Forget unsaved edits of a file (the user threw them away)."""
        for key in [key for key, pair in self._pending.items() if pair[1] == filename]:
            del self._pending[key]
            self._failed.discard(key)
        self._update_registry()

    def _update_registry(self) -> None:
        # A refused save waits for the user's decision, not for the shutdown.
        if all(key in self._failed for key in self._pending):
            _with_unsaved_edits.discard(self)


async def flush_all() -> None:
    """Save the unsaved edits of all pages, also of closed tabs (app shutdown)."""
    waiting: List[CollectionAutosave] = list(_with_unsaved_edits)
    for autosave in waiting:
        try:
            await autosave.flush()
        except Exception:
            pass  # logged by flush
