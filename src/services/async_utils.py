"""Shared helper for running blocking work off the event loop."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, TypeVar

T = TypeVar("T")


async def io_bound(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run blocking ``func`` in a worker thread, keeping the caller's context.

    ``asyncio.to_thread`` copies the context variables, so services see the
    request's actor (``src.core.actor_context``). A return always means that
    ``func`` ran to its end; what it raises is raised here, once.
    """
    return await asyncio.to_thread(func, *args, **kwargs)
