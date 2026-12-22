"""Live events about opened products, for scan screens on any device.

Every saved change that touches an opening becomes an ``opening.changed`` event, whoever
made it (this tab, another device, the scanner, an assistant, an undo). Its number is the
ledger's own operation number, so a client that was away asks for "everything after n" and
misses nothing. Cards that could not be assigned change nothing in the ledger; they are
sent as ``cards.unassigned`` without a number and are not repeated later.

No web framework here: ``src.web.opening_news`` sends the events to the open pages (topic ``openings``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.services.ledger.journal import Operation
from src.services.ledger.service import LedgerService, ledger_service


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


class OpeningEvents:
    def __init__(self, ledger: LedgerService) -> None:
        self.ledger = ledger
        self._listeners: List[Callable[[OpeningEvent], None]] = []
        ledger.add_listener(self._on_operation)

    def _on_operation(self, op: Operation) -> None:
        event = event_of(op)
        if event is not None:
            self.publish(event)

    def publish(self, event: OpeningEvent) -> None:
        for listener in list(self._listeners):
            listener(event)

    def listen(self, listener: Callable[[OpeningEvent], None]) -> None:
        """Call ``listener`` with every event, in the thread that made the change. It must return at once."""
        if listener not in self._listeners:
            self._listeners.append(listener)

    def forget(self, listener: Callable[[OpeningEvent], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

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
