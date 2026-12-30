"""One line per picture of the scanner in ``logs/scan.log``, without the name or code of any card.

With the lines of the page (kinds ``scan-...``), which have the same ``capture``, a double line or a question that was
not needed can be explained afterwards: what was taken when, how long it waited and was read, what became of it.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from src.core import field_log

KEPT = 200
_times: "OrderedDict[str, dict]" = OrderedDict()


def reading_begins(capture_id: str) -> None:
    _times[capture_id] = {"started": time.monotonic(), "since": datetime.now(timezone.utc)}
    while len(_times) > KEPT:
        _times.popitem(last=False)


def was_read(capture_id: str) -> None:
    if times := _times.get(capture_id):
        times["read_ms"] = round((time.monotonic() - times["started"]) * 1000)


def refused(capture_id: str, reason: str, waiting: int) -> None:
    field_log.write("scan", log="scan", capture=capture_id, outcome="refused", reason=reason, waiting=waiting)


def again(capture_id: str) -> None:
    """The page sent a picture that the server has: the answer to the first time did not reach it."""
    field_log.write("scan", log="scan", capture=capture_id, outcome="sent_again")


def line(capture: Any, outcome: str, *, reason: Optional[str] = None, item: Any = None, own_line: Optional[bool] = None,
         **more: Any) -> None:
    """``capture``: a ``Capture``; ``item``: the line in the list that shows its card, if there is one."""
    if not field_log.active():
        return
    try:
        meta: Mapping[str, Any] = capture.meta
        times = _times.pop(capture.id, {})
        received = datetime.fromisoformat(capture.received_at.replace("Z", "+00:00"))
        begun = times.get("since")
        facts = {
            "capture": capture.id, "outcome": outcome, "reason": reason, "trigger": meta.get("trigger"),
            "placement": meta.get("placement"), "began": meta.get("began"), "watched": meta.get("watched"),
            "covered": meta.get("covered"), "sequence": meta.get("sequence"), "taken": meta.get("since") or capture.received_at,
            "received": capture.received_at, "queued_ms": round((begun - received).total_seconds() * 1000) if begun else None,
            "read_ms": times.get("read_ms"), "tries": capture.tries or None,
        }
        if item is not None:
            facts.update(item=item.id, state=item.state, question=item.question, own_line=own_line,
                         open=list(item.open_parts) if item.state == "needs_review" else None)
        field_log.write("scan", log="scan", **facts, **more)
    except Exception:  # logging never makes scanning fail
        pass
