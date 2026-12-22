"""Live events about opened products, for scan screens on any device.

Every saved change that touches an opening becomes an ``opening.changed`` event, whoever
made it (this tab, another device, the scanner, an assistant, an undo). Its number is the
ledger's own operation number, so a client that was away asks for "everything after n" and
misses nothing. Cards that could not be assigned change nothing in the ledger; they are
sent as ``cards.unassigned`` without a number and are not repeated later.

No web framework here: the API layer turns events into a stream.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from src.services.ledger.journal import Operation
from src.services.ledger.service import LedgerService, ledger_service

QUEUE_SIZE = 500


@dataclass
class OpeningEvent:
    type: str  # "opening.changed", "cards.unassigned", "resync"
    seq: Optional[int] = None
    operation: Optional[Dict[str, Any]] = None
    opening_ids: List[str] = field(default_factory=list)
    assigned: List[Dict[str, Any]] = field(default_factory=list)  # pull records, new
    changed: List[Dict[str, Any]] = field(default_factory=list)  # pull records, corrected or moved
    released: List[Dict[str, Any]] = field(default_factory=list)  # pull records as they were
    data: Any = None


def event_of(op: Operation) -> Optional[OpeningEvent]:
    event = OpeningEvent("opening.changed", op.seq, {"id": op.id, "name": op.name, "summary": op.summary,
                                                     "undoes": op.undoes, "actor": op.actor, "at": op.at})
    touched: Dict[str, None] = {}
    for (kind, record_id), after in op.changes.items():
        before = op.before.get((kind, record_id))
        if kind == "tx" and "open" in ((before or {}).get("type"), (after or {}).get("type")):
            touched[record_id] = None
        elif kind == "hold":
            touched.update({value["opening_id"]: None for value in (before, after) if value is not None})
        elif kind == "pull":
            for value in (before, after):
                if value is not None:
                    touched[value["opening_id"]] = None
            if before is None:
                event.assigned.append(after)
            elif after is None:
                event.released.append(before)
            else:
                event.changed.append(after)
    event.opening_ids = list(touched)
    return event if touched else None


class Subscription:
    """One listener; read :attr:`queue` on the event loop it was created on."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.queue: "asyncio.Queue[OpeningEvent]" = asyncio.Queue()

    def _put(self, event: OpeningEvent) -> None:
        if self.queue.qsize() >= QUEUE_SIZE:  # too slow: tell it to load everything again
            while not self.queue.empty():
                self.queue.get_nowait()
            event = OpeningEvent("resync")
        self.queue.put_nowait(event)

    def push(self, event: OpeningEvent) -> None:
        try:
            self.loop.call_soon_threadsafe(self._put, event)
        except RuntimeError:  # the loop is closing
            pass


class OpeningEvents:
    def __init__(self, ledger: LedgerService) -> None:
        self.ledger = ledger
        self._lock = threading.Lock()
        self._subscriptions: List[Subscription] = []
        ledger.add_listener(self._on_operation)

    def _on_operation(self, op: Operation) -> None:
        event = event_of(op)
        if event is not None:
            self.publish(event)

    def publish(self, event: OpeningEvent) -> None:
        with self._lock:
            targets = list(self._subscriptions)
        for subscription in targets:
            subscription.push(event)

    def subscribe(self) -> Subscription:
        subscription = Subscription()
        with self._lock:
            self._subscriptions.append(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        with self._lock:
            if subscription in self._subscriptions:
                self._subscriptions.remove(subscription)

    def since(self, seq: Optional[int]) -> Tuple[int, List[OpeningEvent]]:
        """(newest operation number, saved events after ``seq``). ``None``: only the number."""
        with self.ledger.journal.lock:
            self.ledger.book()  # reads the journal if needed
            newest = self.ledger.journal.next_seq - 1
            if seq is None:
                return newest, []
            if seq > newest:  # another journal than the client knew, e.g. after a restore
                return newest, [OpeningEvent("resync")]
            events = [event_of(op) for op in self.ledger.journal.operations if op.seq > seq]
        return newest, [event for event in events if event is not None]


opening_events = OpeningEvents(ledger_service)
