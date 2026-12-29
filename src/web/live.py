"""What has just changed, for every open page and for agents (``/api/v1/live``).

``src.core.live`` tells this module from any thread what was saved. It numbers
the events and keeps the last ones, so that whoever was away for a moment reads
on where he stopped. Readers never hold up a save: each one follows the list at
its own speed, and one that is too slow is told to load everything again.

* ``collection:<file>``: what one save changed (``CollectionChange``).
* ``changes``: ``{"areas": [...]}``, which parts of the app have new data.
* ``jobs``, ``scan``, ``openings``: published by their services.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections import deque
from typing import Any, Deque, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from src.core import live as core_live
from src.core.audit import audit
from src.services.app_data import SERVER_ID
from src.services.printing_names import shown_data

KEPT_EVENTS = 500
CHANGES_WAIT_SECONDS = 0.25  # an import writes thousands of entries; pages hear of them together

# The areas of the web app (``web/src/data/keys.ts``) whose data an entry of the history changes. A collection's own
# topic says it more exactly.
_AREAS: Dict[str, str] = {
    "storage_image": "collections", "deck": "decks", "deck_folder": "decks", "purchase": "purchases", "exchange_rate": "purchases", "price": "app",
    "card": "app", "catalog": "app", "catalog_overlay": "app", "banlist": "app", "images": "images",
    "settings": "settings", "api_key": "keys", "backup": "settings", "import_draft": "imports",
}
# A code or rarity corrected in the card catalog is shown on what is owned, bought and scanned (``printing_names``).
_NAMING = ("app", "collections", "purchases", "sealed", "scan", "review")
# One entry of the ledger can be a purchase, products and what came out of them.
_LEDGER = ("ledger", "sealed_product", "opening")


class Event(NamedTuple):
    seq: int
    topic: str
    type: str
    text: str  # the whole message, written once for everybody


def message(seq: int, topic: str, type: str, data: Any) -> str:
    return json.dumps({"seq": seq, "topic": topic, "type": type, "data": data}, ensure_ascii=False, default=str)


def wanted(topic: str, topics: Sequence[str]) -> bool:
    """``collection`` means every topic that starts with ``collection:``."""
    return any(topic == name or topic.startswith(f"{name}:") for name in topics)


class Channel:
    def __init__(self, server_id: str = SERVER_ID, keep: int = KEPT_EVENTS) -> None:
        self.server_id = server_id
        self._lock = threading.Lock()
        self._events: Deque[Event] = deque(maxlen=keep)
        self._seq = 0
        self._waiting: Set[Tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
        self._areas: Set[str] = set()
        self._stopped = False

    @property
    def position(self) -> int:
        return self._seq

    # ------------------------------------------------------------- telling
    def start(self) -> None:
        self._stopped = False
        core_live.connect(self.publish)
        audit.remove_listener(self._history_entry)
        audit.add_listener(self._history_entry)

    def stop(self) -> None:
        """Whoever waits gets an answer at once, so that the server can end."""
        core_live.disconnect(self.publish)
        audit.remove_listener(self._history_entry)
        self._stopped = True
        self.wake()

    def publish(self, topic: str, type: str, data: Any) -> None:
        data = shown_data(data)  # as the answers of the API say it
        with self._lock:
            self._seq += 1
            self._events.append(Event(self._seq, topic, type, message(self._seq, topic, type, data)))
        self.wake()

    def wake(self) -> None:
        with self._lock:
            waiting, self._waiting = self._waiting, set()
        for loop, event in waiting:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:  # its loop has ended
                pass

    def _history_entry(self, entry: Dict[str, Any]) -> None:
        entity = entry.get("entity_type", "")
        if entity == "catalog_overlay":
            areas = set(_NAMING)
        else:
            areas = {"purchases", "sealed"} if entity in _LEDGER else {_AREAS.get(entity, "history")}
        with self._lock:
            first = not self._areas
            self._areas.update(areas)
        if first:
            timer = threading.Timer(CHANGES_WAIT_SECONDS, self._tell_areas)
            timer.daemon = True
            timer.start()

    def _tell_areas(self) -> None:
        with self._lock:
            areas, self._areas = sorted(self._areas), set()
        self.publish("changes", "changed", {"areas": areas})

    # ------------------------------------------------------------- reading
    def read(self, after: int, topics: Sequence[str]) -> Tuple[Optional[List[Event]], int]:
        """The wanted events after ``after``, and the position now. ``None``: some of them are no longer kept."""
        with self._lock:
            kept, now = list(self._events), self._seq
        oldest = kept[0].seq if kept else now + 1
        if not oldest - 1 <= after <= now:
            return None, now
        return [event for event in kept if event.seq > after and wanted(event.topic, topics)], now

    async def wait(self, after: int, seconds: float) -> None:
        """Until there is something after ``after``, somebody calls :meth:`wake`, or the time is over."""
        waiter = (asyncio.get_running_loop(), asyncio.Event())
        with self._lock:
            if self._seq > after or self._stopped:
                return
            self._waiting.add(waiter)
        try:
            await asyncio.wait_for(waiter[1].wait(), seconds)
        except asyncio.TimeoutError:
            pass
        finally:
            with self._lock:
                self._waiting.discard(waiter)

    @property
    def stopped(self) -> bool:
        return self._stopped


channel = Channel()
