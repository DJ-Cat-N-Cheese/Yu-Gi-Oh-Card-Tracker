"""Shared helpers for running blocking work off the NiceGUI event loop."""

from __future__ import annotations

import asyncio
import contextvars
from typing import Any, Callable, TypeVar

from nicegui import run

T = TypeVar("T")


async def io_bound(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run blocking ``func`` in a worker thread, keeping the caller's context.

    ``nicegui.run.io_bound`` uses ``loop.run_in_executor``, which does not carry
    context variables into the thread, so services would lose the request's
    actor (``src.core.actor_context``). This runs ``func`` inside a copy of the
    current context. If NiceGUI does not run the call (outside a running app; and
    while the app is stopping, when it returns ``None`` as if it had), it falls
    back to ``asyncio.to_thread``, which also copies the context. So a return
    always means that ``func`` ran to its end. A ``RuntimeError`` raised by
    ``func`` itself is never retried.
    """
    context = contextvars.copy_context()
    started = finished = False

    def call() -> T:
        nonlocal started, finished
        started = True
        result = func(*args, **kwargs)
        finished = True
        return result

    try:
        result = await run.io_bound(context.run, call)
        if finished:
            return result
        if started:  # cancelled while running; NiceGUI swallows that
            raise asyncio.CancelledError()
    except RuntimeError:
        if started:
            raise
    return await asyncio.to_thread(func, *args, **kwargs)
