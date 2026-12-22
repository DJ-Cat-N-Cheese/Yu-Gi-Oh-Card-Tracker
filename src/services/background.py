"""Work that runs beside the requests: it starts and stops with the server.

A service registers itself where it is defined, once, when its module is imported::

    background.register("scan worker", worker.start, worker.stop)

``src.web.app`` starts them in this order once the data is ready, and stops them in the opposite order when every
request has ended, before the history is written. ``start`` and ``stop`` may be ``async``;
others run in a thread. ``start`` returns soon: the work itself belongs into a thread or task of the service.
``stop`` returns when nothing of it is saved any more. If one fails, that is logged and the others still run.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Callable, Dict, NamedTuple, Optional

from src.services.async_utils import io_bound

logger = logging.getLogger(__name__)

Step = Callable[[], Any]


class Service(NamedTuple):
    name: str
    start: Step
    stop: Optional[Step]


_services: Dict[str, Service] = {}


def register(name: str, start: Step, stop: Optional[Step] = None) -> None:
    """A second one with the same name replaces the first."""
    _services[name] = Service(name, start, stop)


async def run(name: str, step: Step) -> None:
    """One step of the start or the stop. If it fails, that is logged and the next one still runs."""
    try:
        if inspect.iscoroutinefunction(step):
            await step()
        else:
            await io_bound(step)
    except Exception:
        logger.exception("Step failed: %s", name)
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise
        logger.exception("Step was cancelled: %s", name)  # something it waited for, not the server


async def start_all() -> None:
    for service in list(_services.values()):
        await run(f"start of {service.name}", service.start)


async def stop_all() -> None:
    for service in reversed(list(_services.values())):
        if service.stop is not None:
            await run(f"stop of {service.name}", service.stop)
