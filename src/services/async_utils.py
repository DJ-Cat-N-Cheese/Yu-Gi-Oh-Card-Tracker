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
    current context. If NiceGUI cannot schedule the call (for example outside a
    running app), it falls back to ``asyncio.to_thread``, which also copies the
    context. A ``RuntimeError`` raised by ``func`` itself is never retried.
    """
    context = contextvars.copy_context()
    started = False

    def call() -> T:
        nonlocal started
        started = True
        return func(*args, **kwargs)

    try:
        return await run.io_bound(context.run, call)
    except RuntimeError:
        if started:
            raise
    return await asyncio.to_thread(func, *args, **kwargs)
