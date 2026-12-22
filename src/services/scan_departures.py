"""What became of the copies of a scan that are not in the collection any more: sold, lost, given away or only removed.

Nothing of it is stored with the scan. Its trail names the change that took the copies out, the log of operations knows
whether that was an entry of the ledger, and the ledger what it says today. Without such proof they were removed."""

from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional

from src.services import operations as combined
from src.services.ledger.model import Transaction
from src.services.ledger.service import NotFoundError

_LEFT = ("lost", "damaged", "given_away")


def departures(scans: Iterable[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """By scan id, only for scans whose copies are gone: ``how`` and the day (``date``)."""
    gone = [scan for scan in scans if scan["link"] and scan["link"]["gone_at"]]
    if not gone:
        return {}
    done = {name: row for row in combined.operations.list(limit=1_000_000) if not row["undone"] for name in (row["id"], row.get("group")) if name}
    return {scan["scan_id"]: _departure(scan, done) for scan in gone}


def _departure(scan: Mapping[str, Any], done: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    entry = _entry(done.get(_change(scan) or ""))
    how = None
    if entry and entry.type == "sell":
        how = "sold"
    elif entry and entry.type == "adjust":
        mine = {line.reason for line in entry.lines if line.item and line.item.key.startswith(f"{scan['card_id']}/")}
        how = mine.pop() if len(mine) == 1 and mine <= set(_LEFT) else None
    return {"how": how, "date": entry.date} if entry and how else {"how": "removed", "date": scan["link"]["gone_at"]}


def _change(scan: Mapping[str, Any]) -> Optional[str]:
    """The change after which the copies were gone."""
    return next((step["change"] for step in reversed(scan["trail"]) if step.get("stock") and step.get("to") == scan["link"]), None)


def _entry(row: Optional[Mapping[str, Any]]) -> Optional[Transaction]:
    number = row and row["result"].get("id")
    if not number:
        return None
    try:
        return combined.operations.ledger.get(number)
    except NotFoundError:  # the entry was deleted since, and the copies did not come back by that
        return None
