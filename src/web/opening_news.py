"""Sends what happens to opened products to the open pages: topic ``openings`` of the live channel.

An event becomes an ``OpeningEventOut`` (the same as ``GET /openings/events/latest``) in one thread of its own, so the
order stays and nobody who saves waits for it.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from src.api.ledger_views import event_out
from src.core import live
from src.services import background
from src.services.sealed import events, openings

logger = logging.getLogger(__name__)
_sender: Optional[ThreadPoolExecutor] = None


def _send(event: events.OpeningEvent) -> None:
    """With the opening as it is now: if somebody has changed it again since, the next event says so."""
    try:
        views = openings.opening_service.views(event.opening_ids) if event.opening_ids else []
        live.publish("openings", event.type, event_out(event, views).model_dump(mode="json"))
    except Exception:
        logger.exception("An event of an opened product could not be sent")
        live.publish("openings", "resync", {"type": "resync"})


def _heard(event: events.OpeningEvent) -> None:
    if _sender is not None:
        _sender.submit(_send, event)


def start() -> None:
    global _sender
    _sender = ThreadPoolExecutor(max_workers=1, thread_name_prefix="opening-news")
    events.opening_events.listen(_heard)


def stop() -> None:
    global _sender
    events.opening_events.forget(_heard)
    sender, _sender = _sender, None
    if sender is not None:
        sender.shutdown()


background.register("news of opened products", start, stop)
