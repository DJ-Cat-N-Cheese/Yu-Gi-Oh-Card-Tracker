"""Delayed saves that always write the collection they were scheduled for.

Pages change a collection in memory and save it a moment later. The pair
``(collection, file name)`` is fixed when the save is scheduled, so switching
to another collection, a slow load or a second edit can never send one
collection to another file or drop an edit (#583). No UI imports here: the page
passes the coroutine that writes, and is told about failures.

A save that is *refused* (conflict, wrong file) waits for the user; a conflict
still open when the app stops goes to a recovery file as well. Every other
failure, such as a full disk, is retried with a growing pause while the app
runs and once more when it stops; what still cannot be written then is kept in
a recovery file (``src.services.unsaved_edits``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from src.core.persistence import WrongCollectionFileError, persistence
from src.core.save_merge import SaveConflictError
from src.services import unsaved_edits

logger = logging.getLogger(__name__)

SAVE_DELAY = 2.0
RETRY_FIRST = 5.0  # seconds; doubles with every failure in a row
RETRY_LONGEST = 60.0
REFUSED = (SaveConflictError, WrongCollectionFileError)  # trying again would not help

Pair = Tuple[Any, str]
_with_unsaved_edits: Set["CollectionAutosave"] = set()  # strong: outlives a closed browser tab


class CollectionAutosave:
    """The unsaved collections of one page and the timer that saves them."""

    def __init__(self, write: Callable[[Any, str], Awaitable[None]],
                 on_error: Optional[Callable[[str, Exception], None]] = None,
                 on_recovered: Optional[Callable[[str], None]] = None):
        self._write = write
        self._on_error = on_error  # called for a refused save and for the first of several failures
        self._on_recovered = on_recovered  # a save that failed before went through
        self._pending: Dict[int, Pair] = {}  # by object, in the order of the first unsaved edit
        self._refused: Dict[int, Exception] = {}
        self._failing: Set[int] = set()  # reported as not saved yet
        self._failures = 0  # in a row
        self._timer: Optional[asyncio.Task] = None
        self._lock: Optional[asyncio.Lock] = None

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def mark_unsaved(self, collection: Any, filename: str) -> None:
        self._pending[id(collection)] = (collection, filename)
        self._refused.pop(id(collection), None)
        _with_unsaved_edits.add(self)

    def schedule(self, collection: Any, filename: str) -> asyncio.Task:
        """Save ``collection`` to ``filename`` after a pause; a new edit restarts the pause."""
        self.mark_unsaved(collection, filename)
        self._stop_timer()
        self._timer = asyncio.create_task(self._save_later(SAVE_DELAY))
        return self._timer

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()  # only ever stops the waiting, see _save_later
            self._timer = None

    async def _save_later(self, pause: float) -> None:
        try:
            await asyncio.sleep(pause)
        except asyncio.CancelledError:
            return
        self._timer = None  # from here on the save runs to its end
        try:
            await self.flush(refused_too=False)
        except Exception:
            pass  # logged and reported by flush; the edits stay pending

    async def flush(self, refused_too: bool = True) -> None:
        """Save every unsaved collection now, one after the other.

        A collection that could not be saved stays pending; after trying all of
        them, the first error is raised. ``refused_too=False`` leaves out saves
        that were refused and wait for the user.
        """
        self._stop_timer()
        if self._lock is None:
            self._lock = asyncio.Lock()
        first_error: Optional[Exception] = None
        async with self._lock:
            for key, pair in list(self._pending.items()):
                if key in self._refused and not refused_too:
                    continue
                if self._pending.pop(key, None) is None:
                    continue
                try:
                    await self._write(*pair)
                except Exception as error:
                    logger.error("Could not save %s: %s", pair[1], error)
                    if key not in self._pending:  # no newer edit is waiting
                        self._pending[key] = pair
                    first_error = first_error or error
                    report = key not in self._failing
                    if isinstance(error, REFUSED):
                        self._refused[key] = error
                        self._failing.discard(key)
                        report = True
                    else:
                        self._failing.add(key)
                    if report and self._on_error is not None:
                        self._on_error(pair[1], error)
                except BaseException:
                    self._pending.setdefault(key, pair)
                    raise
                else:
                    self._refused.pop(key, None)
                    if key in self._failing:
                        self._failing.discard(key)
                        if self._on_recovered is not None:
                            self._on_recovered(pair[1])
        self._update_registry()
        self._retry_later()
        if first_error is not None:
            raise first_error

    def discard(self, filename: str) -> None:
        """Forget unsaved edits of a file (the user threw them away)."""
        for key in [key for key, pair in self._pending.items() if pair[1] == filename]:
            del self._pending[key]
            self._refused.pop(key, None)
            self._failing.discard(key)
        self._update_registry()

    def forget_refused(self, collection: Any) -> None:
        """The user decided about a refused save of ``collection``."""
        if self._refused.pop(id(collection), None) is not None:
            self._pending.pop(id(collection), None)
            self._update_registry()

    def _update_registry(self) -> None:
        if not self._pending:
            _with_unsaved_edits.discard(self)

    def _retry_later(self) -> None:
        if not self._failing:
            self._failures = 0
        elif self._timer is None:  # else a newer edit is about to be saved anyway
            pause = min(RETRY_LONGEST, RETRY_FIRST * 2 ** min(self._failures, 10))
            self._failures += 1
            self._timer = asyncio.create_task(self._save_later(pause))

    def give_up(self) -> List[Pair]:
        """Stop trying and return what is still unsaved (app shutdown).

        Without what belongs to another file: that must not get near this one."""
        self._stop_timer()
        left = [pair for key, pair in self._pending.items()
                if not isinstance(self._refused.get(key), WrongCollectionFileError)]
        self._pending.clear()
        self._refused.clear()
        self._failing.clear()
        self._update_registry()
        return left


def decided(collection: Any) -> None:
    """The user answered the conflict of ``collection`` (saved over it, or dropped the edits)."""
    for autosave in list(_with_unsaved_edits):
        autosave.forget_refused(collection)


def unsaved_files() -> List[str]:
    """The files whose edits are not on disk yet, of all pages."""
    return sorted({filename for autosave in list(_with_unsaved_edits) for _, filename in autosave._pending.values()})


def _keep(autosave: CollectionAutosave) -> None:
    for collection, filename in autosave.give_up():
        try:
            unsaved_edits.keep(persistence, collection, filename)
        except Exception:
            logger.critical("Edits of %s could neither be saved nor kept for the next start and are lost",
                            filename, exc_info=True)


async def keep_all() -> None:
    """Keep the unsaved edits for the next start without saving them: the data was replaced meanwhile."""
    for autosave in list(_with_unsaved_edits):
        _keep(autosave)


async def flush_all() -> None:
    """Save the unsaved edits of all pages, also of closed tabs (app shutdown).

    What cannot be saved goes to a recovery file, offered at the next start. No
    parameters: NiceGUI would pass its app as the first one.
    """
    waiting: List[CollectionAutosave] = list(_with_unsaved_edits)
    for autosave in waiting:
        try:
            await autosave.flush(refused_too=False)
        except Exception:
            pass  # logged by flush
        _keep(autosave)
