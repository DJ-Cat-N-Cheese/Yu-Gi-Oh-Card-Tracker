"""Blocking work off the event loop, without the interface framework: works in any asyncio process."""

import asyncio
import gc
import threading
from contextlib import asynccontextmanager, contextmanager
from typing import Any, AsyncIterator, Callable, Iterator

from src.core.process_lock import one_turn
from src.services.async_utils import io_bound

__all__ = ["Check", "Stopped", "heavy", "io_bound", "never", "stoppable", "to_the_end", "turn", "without_collector"]

Check = Callable[[], None]  # raises Stopped when the work should end


class Stopped(Exception):
    """The app ends: the work was left at a point where nothing is half done."""


def never() -> None:
    """The check of work that nobody stops."""


_collector = threading.Lock()
_without, _was_on = 0, True


@contextmanager
def without_collector() -> Iterator[None]:
    """For work that makes very many objects. Python's garbage collector then looks at every object of the process again
    and again, with a loaded catalog up to a second each time, and nothing else runs meanwhile. Objects are freed as always
    when nobody refers to them; only circles wait, until the collector runs again.

    It does not set aside (``gc.freeze``) what is there at the end: the work's own result and whatever its caller still
    holds would be set aside with it, and a set-aside circle is never freed, so every run kept a whole catalog view or a
    download in memory for good. :func:`settle` sets aside what lasts, when no such work runs."""
    global _without, _was_on
    with _collector:
        _without += 1
        if _without == 1:
            _was_on = gc.isenabled()
            gc.disable()
    try:
        yield
    finally:
        with _collector:
            _without -= 1
            if not _without and _was_on:
                gc.enable()


def settle() -> bool:
    """Free the circles left by finished work, then set aside what is still there (the loaded catalogs, the price book),
    so that the collector's next looks are short. Call it when expensive work has finished, not while it runs: what it
    sets aside too early is looked at again the next time. Returns whether it ran (not while such work runs)."""
    with _collector:
        if _without:
            return False
        gc.unfreeze()
        gc.collect()
        gc.freeze()
        return True


async def heavy(work: Callable[..., Any], *args: Any) -> Any:
    """``io_bound`` for work with a whole catalog or a whole day of prices."""
    with without_collector():
        return await io_bound(work, *args)


async def to_the_end(work: Callable[..., Any], *args: Any) -> Any:
    """:func:`heavy` for writing: if the caller is cancelled, the work is finished first."""
    running = asyncio.ensure_future(heavy(work, *args))
    try:
        return await asyncio.shield(running)
    finally:
        await asyncio.wait({running})


@asynccontextmanager
async def turn(path: str, wait: float) -> AsyncIterator[None]:
    """``process_lock.one_turn`` without holding up the event loop."""
    held = one_turn(path, wait)
    entering = asyncio.ensure_future(io_bound(held.__enter__))
    try:
        await asyncio.shield(entering)
    except asyncio.CancelledError:
        await asyncio.wait({entering})
        if not entering.cancelled() and entering.exception() is None:
            held.__exit__(None, None, None)
        raise
    try:
        yield
    finally:
        held.__exit__(None, None, None)


async def stoppable(work: Callable[..., Any], *args: Any) -> Any:
    """``io_bound`` for long work. It gets one more argument, a check to call between its steps. If the caller is
    cancelled, the next check raises ``Stopped``, and the cancellation goes on only when the thread has ended: a thread
    left alone would keep writing while the app shuts down."""
    stop = threading.Event()

    def check() -> None:
        if stop.is_set():
            raise Stopped

    running = asyncio.ensure_future(io_bound(work, *args, check))
    try:
        with without_collector():
            return await asyncio.shield(running)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.wait({running})
        if not running.cancelled():
            running.exception()  # Stopped, or no longer of interest
        raise
