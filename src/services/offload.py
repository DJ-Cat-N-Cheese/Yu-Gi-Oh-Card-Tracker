"""Blocking work off the event loop, without the interface framework: works in any asyncio process."""

from asyncio import to_thread as io_bound  # runs in a worker thread and keeps context variables (actor, audit batch)

__all__ = ["io_bound"]
