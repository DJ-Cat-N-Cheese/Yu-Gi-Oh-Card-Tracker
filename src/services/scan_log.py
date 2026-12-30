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


MOST_LINES = 50  # of one change; "delete all" of a long list must not push everything else out


def lines(before: Mapping[str, Any], after: Mapping[str, Any], joins: Mapping[str, str], rules: Mapping[str, str],
          by_person: bool) -> None:
    """After a change of the session: which lines of the list were made, joined into another, began to ask or were removed,
    and by which rule. A rule is what the change said (``draft.rule``), else who made the change."""
    if not field_log.active():
        return
    try:
        found = []
        for name in dict.fromkeys((*after, *before, *joins)):
            old, new = before.get(name), after.get(name)
            rule = rules.get(name) or ("person" if by_person else "scanner")
            if new is None:
                if name in joins:
                    found.append({"what": "joined", "item": name, "into": joins[name], "rule": rule})
                elif old is not None:
                    found.append({"what": "removed", "item": name, "rule": rule})
                continue
            if old is None:  # it may ask in the same change
                found.append({"what": "made", "item": name, "rule": rules.get(f"made {name}") or rule, "state": new.state,
                              "question": new.question})
            if new.state == "removed" and old is not None and old.state != "removed":
                found.append({"what": "removed", "item": name, "rule": rule})
            elif new.state == "needs_review" and (old is None or old.state != "needs_review"):
                found.append({"what": "asks", "item": name, "rule": rule, "question": new.question})
        for facts in found[:MOST_LINES]:
            field_log.write("line", log="scan", **facts)
        if len(found) > MOST_LINES:
            field_log.write("line", log="scan", what="more", n=len(found) - MOST_LINES)
    except Exception:
        pass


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
