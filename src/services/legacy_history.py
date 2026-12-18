"""Convert legacy changelogs into audit history entries (#572).

Before the audit log (#569) every collection had ``data/changelogs/<file>.log`` and every
deck ``data/changelogs/decks/<deck>.ydk.log``: one JSON object per line, written by
``ChangelogManager``. Over time the line format grew:

* oldest: ``{"id": <line number>, "timestamp": <epoch seconds>, "action", "quantity", "card_data"}``
* later: ``"type": "single" | "batch"`` (a batch has ``description`` and ``changes``),
  ``id`` from the clock or a process counter
* current: undo appends ``{"type": "undo", "undoes": <id>}`` instead of deleting the line

``convert_legacy_history`` turns every line into an audit entry with source ``legacy``,
the line's own timestamp, a deterministic id (so running it again writes nothing new)
and one correlation id per legacy file. The originals are never modified.

The changelogs are still written next to the audit log (Undo uses them), so a change
made since the audit log exists is in both. Per file, lines at or after the first
native (non-legacy) audit entry of that collection or deck are ``superseded`` and not
imported. The changelog line is written at once but the audit entry only after the
debounced save, so the first change made with the audit version is stamped just before
the cutoff: a line up to ``GRACE_SECONDS`` before the cutoff is also ``superseded`` when
a native entry of the same entity within ``GRACE_SECONDS`` after it names the same
card(s) with a matching action (ADD/REMOVE/SET/MOVE/BATCH ↔ create/update/import,
UNDO ↔ undo); otherwise it is imported. The report accounts for every line:
``lines == converted + already_present + superseded + blank + invalid``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from src.core.actor_context import Actor
from src.core.audit import SCHEMA_VERSION, AuditLog, _resolve_actor_name, audit

REPORT_NAME = "legacy_import_report.json"
REPORT_SCHEMA_VERSION = 1
GRACE_SECONDS = 10
NATIVE_CHANGE_ACTIONS = frozenset({"create", "update", "import"})


def legacy_files(changelogs_dir: str) -> List[Tuple[str, str]]:
    """``(entity_type, path)`` for every legacy log, collections first, then decks."""
    found: List[Tuple[str, str]] = []
    if os.path.isdir(changelogs_dir):
        for name in sorted(os.listdir(changelogs_dir)):
            path = os.path.join(changelogs_dir, name)
            if name.endswith(".log") and os.path.isfile(path):
                found.append(("collection", path))
    decks_dir = os.path.join(changelogs_dir, "decks")
    if os.path.isdir(decks_dir):
        for root, _dirs, files in os.walk(decks_dir):
            for name in sorted(files):
                if name.endswith(".log"):
                    found.append(("deck", os.path.join(root, name)))
    return found


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e14:  # nanoseconds
            seconds /= 1e9
        elif seconds > 1e11:  # milliseconds
            seconds /= 1e3
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                return _parse_timestamp(float(text))
            except ValueError:
                return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _card_label(card: Dict[str, Any]) -> str:
    name = card.get("name") or card.get("card_id") or "card"
    details = ", ".join(str(card[k]) for k in ("set_code", "rarity") if card.get(k))
    zone = card.get("target_zone")
    if zone:
        details = ", ".join(filter(None, [details, f"{card.get('from_zone')} → {zone}" if card.get("from_zone") else zone]))
    return f"{name} ({details})" if details else str(name)


def _delta(action: Any, quantity: Any) -> Optional[int]:
    try:
        qty = int(quantity)
    except (TypeError, ValueError):
        return None
    return {"ADD": qty, "REMOVE": -qty}.get(str(action).upper())


def _change_delta(change: Dict[str, Any]) -> Optional[int]:
    # UPDATE moves the same copies to new properties (condition, storage, ...):
    # the quantity stays, so it counts as 0.
    if str(change.get("action")).upper() == "UPDATE":
        return 0
    return _delta(change.get("action"), change.get("quantity"))


def _update_diff(change: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """For an UPDATE with ``old_data``: which properties changed, old → new."""
    if str(change.get("action")).upper() != "UPDATE":
        return None
    old, new = change.get("old_data"), change.get("card_data")
    if not isinstance(old, dict) or not isinstance(new, dict):
        return None
    changed = {key: [old.get(key), new.get(key)] for key in sorted(set(old) | set(new))
               if key != "quantity" and old.get(key) != new.get(key)}
    return {"card_id": new.get("card_id"), "quantity": change.get("quantity"), "changed": changed} if changed else None


def _describe(line: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any]]:
    """``(audit action, summary, metadata)`` for one legacy line."""
    kind = line.get("type") or ("batch" if line.get("action") == "BATCH" else "single")
    if kind == "undo":
        return "undo", f"Undid change {line.get('undoes')}", {"undoes_changelog_id": line.get("undoes")}
    if kind == "batch":
        # A batch stays one entry (its changes are in ``after``), as in the changelog.
        changes = line.get("changes") if isinstance(line.get("changes"), list) else []
        deltas = [_change_delta(c) for c in changes if isinstance(c, dict)]
        meta: Dict[str, Any] = {"changes": len(changes)}
        if deltas and all(d is not None for d in deltas):
            meta["quantity_delta"] = sum(deltas)
        updates = [u for u in (_update_diff(c) for c in changes if isinstance(c, dict)) if u]
        if updates:
            meta["updates"] = updates
        return "bulk_update", f"{line.get('description') or 'Batch change'} ({len(changes)} changes)", meta
    action = str(line.get("action") or "?").upper()
    card = line.get("card_data") if isinstance(line.get("card_data"), dict) else {}
    meta = {"legacy_action": action}
    delta = _delta(action, line.get("quantity"))
    if delta is not None:
        meta["quantity_delta"] = delta
    sign = {"ADD": "+", "REMOVE": "-"}.get(action, f"{action} ")
    return "update", f"{sign}{line.get('quantity')} {_card_label(card)}", meta


def _entity_id(entity_type: str, path: str, changelogs_dir: str) -> str:
    base = os.path.join(changelogs_dir, "decks") if entity_type == "deck" else changelogs_dir
    relative = os.path.relpath(path, base).replace(os.sep, "/")
    return relative[:-4] if relative.endswith(".log") else relative


def _native_keys(entry: Dict[str, Any]) -> List[Tuple[str, str]]:
    kind, entity_id = entry.get("entity_type"), str(entry.get("entity_id") or "")
    if kind == "collection":
        return [("collection", entity_id)]
    if kind == "deck":
        group, _, filename = entity_id.rpartition("/")
        keys = [("deck", filename)]
        if group:
            keys.append(("deck", f"{group.replace('/', '__')}_{filename}"))
        return keys
    return []


def native_window(log: AuditLog, cutoffs: Dict[Tuple[str, str], str]
                  ) -> Dict[Tuple[str, str], List[Tuple[datetime, str, str]]]:
    """Native entries in ``[cutoff, cutoff + GRACE_SECONDS)`` per key: (time, action, values as text)."""
    ends = {key: _parse_timestamp(value) + timedelta(seconds=GRACE_SECONDS) for key, value in cutoffs.items()}
    found: Dict[Tuple[str, str], List[Tuple[datetime, str, str]]] = {}
    for entry in log.iter_entries(newest_first=False):
        if entry.get("source") == "legacy" or not isinstance(entry.get("timestamp"), str):
            continue
        when = None
        for key in _native_keys(entry):
            if key not in ends:
                continue
            when = when or _parse_timestamp(entry["timestamp"])
            if when is not None and when < ends[key]:
                text = json.dumps([entry.get("before"), entry.get("after")], default=str)
                found.setdefault(key, []).append((when, str(entry.get("action")), text))
    return found


def _line_card_ids(line: Dict[str, Any]) -> List[str]:
    cards = [line.get("card_data")] + [c.get("card_data") for c in line.get("changes") or [] if isinstance(c, dict)]
    return sorted({str(c["card_id"]) for c in cards if isinstance(c, dict) and c.get("card_id") is not None})


def _matches_native(line: Dict[str, Any], when: datetime,
                    natives: List[Tuple[datetime, str, str]]) -> bool:
    is_undo = line.get("type") == "undo"
    ids = _line_card_ids(line)
    for native_time, action, text in natives:
        if not (when <= native_time < when + timedelta(seconds=GRACE_SECONDS)):
            continue
        if is_undo:
            if action == "undo":
                return True
            continue
        if action in NATIVE_CHANGE_ACTIONS and ids and all(
                re.search(rf"(?<![0-9]){re.escape(card_id)}(?![0-9])", text) for card_id in ids):
            return True
    return False


def native_cutoffs(log: AuditLog) -> Dict[Tuple[str, str], str]:
    """Earliest native audit timestamp per legacy changelog key.

    Collections log as ``<file>.log``; decks as ``<group with / as __>_<file>.log``
    (older versions: ``<file>.log``), while the audit log names a deck ``<group>/<file>``.
    """
    cutoffs: Dict[Tuple[str, str], str] = {}

    def keep(key: Tuple[str, str], timestamp: str) -> None:
        if key not in cutoffs or timestamp < cutoffs[key]:
            cutoffs[key] = timestamp

    for entry in log.iter_entries(newest_first=False):
        if entry.get("source") == "legacy" or not isinstance(entry.get("timestamp"), str):
            continue
        for key in _native_keys(entry):
            keep(key, entry["timestamp"])
    return cutoffs


def _iter_lines(path: str) -> Iterator[Tuple[int, str]]:
    with open(path, "rb") as handle:
        for number, raw in enumerate(handle, start=1):
            yield number, raw.decode("utf-8", errors="replace")


def build_entries(entity_type: str, path: str, changelogs_dir: str, actor_name: str,
                  cutoff: Optional[str] = None,
                  natives: Optional[List[Tuple[datetime, str, str]]] = None
                  ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Audit entries for one legacy file plus that file's line accounting.

    Lines timestamped at or after ``cutoff`` (ISO, from :func:`native_cutoffs`) are
    already native history and only counted as ``superseded``."""
    rel = os.path.relpath(path, os.path.dirname(changelogs_dir)).replace(os.sep, "/")
    entity_id = _entity_id(entity_type, path, changelogs_dir)
    correlation_id = "legacy-" + hashlib.sha256(rel.encode("utf-8")).hexdigest()[:24]
    stats: Dict[str, Any] = {"file": rel, "entity_type": entity_type, "entity_id": entity_id,
                             "correlation_id": correlation_id, "lines": 0, "blank": 0, "invalid": [],
                             "superseded": 0, "native_since": cutoff, "entries": 0}
    entries: List[Dict[str, Any]] = []
    by_legacy_id: Dict[Any, Dict[str, Any]] = {}
    last_time: Optional[datetime] = None
    for number, text in _iter_lines(path):
        stats["lines"] += 1
        stripped = text.strip()
        if not stripped:
            stats["blank"] += 1
            continue
        try:
            line = json.loads(stripped)
        except json.JSONDecodeError as exc:
            stats["invalid"].append({"line": number, "reason": f"not JSON: {exc.msg}"})
            continue
        if not isinstance(line, dict):
            stats["invalid"].append({"line": number, "reason": "not a JSON object"})
            continue
        when = _parse_timestamp(line.get("timestamp"))
        inferred = False
        if when is None:
            if last_time is None:
                stats["invalid"].append({"line": number, "reason": "no usable timestamp"})
                continue
            when, inferred = last_time, True  # keep file order: borrow the previous line's time
        last_time = when
        millis = int(when.timestamp() * 1000)
        iso = when.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        if cutoff is not None and iso >= cutoff:
            stats["superseded"] += 1
            continue
        if natives and _matches_native(line, when, natives):
            stats["superseded"] += 1
            stats.setdefault("superseded_in_grace", []).append(number)
            continue
        action, summary, meta = _describe(line)
        digest = hashlib.sha256(f"{rel}\0{number}\0{stripped}".encode("utf-8")).hexdigest()
        metadata = {"legacy": {"file": rel, "line": number, "id": line.get("id"),
                               **({"timestamp_inferred": True} if inferred else {})}, **meta}
        before: Any = None
        after: Any = {k: v for k, v in line.items() if k not in ("id", "timestamp")}
        if action == "undo":
            undone = by_legacy_id.get(line.get("undoes"))
            before = {k: v for k, v in undone.items() if k not in ("id", "timestamp")} if undone else None
            after = None
        if line.get("id") is not None:
            by_legacy_id[line.get("id")] = line
        entries.append({
            "schema_version": SCHEMA_VERSION,
            "id": f"{millis:013x}-{digest[:14]}",
            "timestamp": iso,
            "actor": {"kind": "user", "name": actor_name, "key_id": None},
            "source": "legacy",
            "via": "legacy",
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "summary": summary,
            "reason": None,
            "operation": "Legacy changelog import",
            "correlation_id": correlation_id,
            "before": before,
            "after": after,
            "metadata": metadata,
        })
    stats["entries"] = len(entries)
    return entries, stats


def convert_legacy_history(data_dir: str = "data", audit_log: Optional[AuditLog] = None,
                           dry_run: bool = False) -> Dict[str, Any]:
    """Convert every legacy changelog under ``data_dir/changelogs`` (idempotent).

    Returns (and, unless ``dry_run``, writes to ``data/audit/legacy_import_report.json``)
    a report with per-file counts; ``ok`` is true when every line is accounted for.
    """
    log = audit_log or audit
    changelogs_dir = os.path.join(data_dir, "changelogs")
    actor_name = _resolve_actor_name(Actor(kind="user", name="local-user", source="system"))
    files: List[Dict[str, Any]] = []
    totals = {"files": 0, "lines": 0, "converted": 0, "already_present": 0, "superseded": 0, "blank": 0,
              "invalid": 0}
    cutoffs = native_cutoffs(log)
    window = native_window(log, cutoffs) if cutoffs else {}
    for entity_type, path in legacy_files(changelogs_dir):
        key = (entity_type, _entity_id(entity_type, path, changelogs_dir))
        entries, stats = build_entries(entity_type, path, changelogs_dir, actor_name, cutoffs.get(key),
                                       window.get(key))
        if dry_run:
            existing = set()
            for month in {e["timestamp"][:7] for e in entries}:
                existing |= log._ids_in_file(os.path.join(log.directory, f"{month}.jsonl"))
            already = sum(1 for e in entries if e["id"] in existing)
            result = {"written": len(entries) - already, "already_present": already}
        else:
            result = log.import_entries(entries)
        stats["converted"] = result["written"]
        stats["already_present"] = result["already_present"]
        stats["accounted"] = (stats["converted"] + stats["already_present"] + stats["superseded"]
                              + stats["blank"] + len(stats["invalid"])) == stats["lines"]
        totals["files"] += 1
        for name in ("lines", "converted", "already_present", "superseded", "blank"):
            totals[name] += stats[name]
        totals["invalid"] += len(stats["invalid"])
        files.append(stats)
    report = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "dry_run": dry_run,
        "ok": all(f["accounted"] for f in files),
        "totals": totals,
        "files": files,
        "note": "Original changelog files are unchanged.",
    }
    if not dry_run:
        os.makedirs(log.directory, exist_ok=True)
        path = os.path.join(log.directory, REPORT_NAME)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
        os.replace(tmp, path)
    return report
