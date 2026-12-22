"""What was saved, told to whoever is interested.

Persistence and background jobs report here, from any thread. The web layer
(``src/web/live.py``) receives it and passes it on to open pages, so this
module and its callers know nothing about the web.

    publish("jobs", "changed", {...})
"""

from __future__ import annotations

import logging
from typing import Any, Callable, List

logger = logging.getLogger(__name__)

Receiver = Callable[[str, str, Any], None]
_receivers: List[Receiver] = []


def connect(receiver: Receiver) -> None:
    if receiver not in _receivers:
        _receivers.append(receiver)


def disconnect(receiver: Receiver) -> None:
    if receiver in _receivers:
        _receivers.remove(receiver)


def publish(topic: str, type: str, data: Any) -> None:
    """Never fails: whoever publishes has already saved."""
    for receiver in list(_receivers):
        try:
            receiver(topic, type, data)
        except Exception:
            logger.exception("The news %s/%s could not be passed on", topic, type)
