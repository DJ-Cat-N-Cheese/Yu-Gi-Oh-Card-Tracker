"""Append-only audit history for every change OpenYuGi makes to user data.

One JSON object per line under ``data/audit/YYYY-MM.jsonl`` (UTC month of the
entry). Entries are never rewritten or deleted: an undo is recorded as a new,
compensating entry that points at the entry it reverses.

Public API (used by services and later features)::

    from src.core.audit import audit

    audit.record("deck", "main/Blue-Eyes.ydk", "update",
                 before={...}, after={...}, summary="Saved deck", reason=None)

    with audit.batch(operation="Yugipedia set import", source="import") as correlation_id:
        ...  # every entry recorded inside shares ``correlation_id``

    audit.query(entity_type="collection", source="api", limit=50)

The actor (who) and the source (through which channel) come from
:mod:`src.core.actor_context`; :meth:`AuditLog.batch` may override the source
for a block (for example ``"import"`` or ``"scan"``). See ``docs/History.md``.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import gzip
import hashlib
import itertools
import json
import logging
import os
import re
import sys
import threading
import uuid
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Set, Tuple, TypeVar

from src.core import work_done
from src.core.actor_context import get_current_actor
from src.core.process_lock import lock_if_possible

try:  # POSIX advisory lock keeps lines whole across processes too.
    import fcntl  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
AUDIT_DIR = os.path.join("data", "audit")
SOURCES = ("ui", "api", "mcp", "import", "scan", "system", "legacy")
DEFAULT_MAX_DIFF_ITEMS = 200
_REDACTED = "[redacted]"
_SECRET_NAMES = frozenset({
    "password", "passwd", "secret", "token", "api_key", "apikey", "salt", "hash", "digest",
    "private_key", "authorization", "cookie", "credentials", "client_secret", "secret_key",
    "storage_secret", "access_token", "refresh_token",
})
_SECRET_SUFFIXES = ("_password", "_passwd", "_secret", "_token", "_hash", "_digest", "_salt", "_api_key")
# Key-shaped values are hidden wherever they appear, including free text.
_SECRET_VALUE_PATTERNS = (
    re.compile(r"oyk_[A-Za-z0-9]+_[A-Za-z0-9_\-]+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]+"),
)
MAX_INLINE_DIFF_ITEMS = DEFAULT_MAX_DIFF_ITEMS

T = TypeVar("T")


@dataclass(frozen=True)
class _AuditScope:
    correlation_id: str
    operation: Optional[str] = None
    reason: Optional[str] = None
    source: Optional[str] = None


_scope: contextvars.ContextVar[Optional[_AuditScope]] = contextvars.ContextVar("openyugi_audit_scope", default=None)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


_sequence = itertools.count()


def _moment(stamp: str) -> datetime:
    parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _new_id(now: datetime) -> str:
    # Millisecond prefix plus a per-process sequence keeps ids sortable in write
    # order; the random tail keeps them unique across processes.
    return f"{int(now.timestamp() * 1000):013x}-{next(_sequence) % 0xFFFFFFFF:08x}{uuid.uuid4().hex[:6]}"


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def _is_secret_key(key: str) -> bool:
    # Only the last path segment counts, so a deck named "Token.ydk" is not hidden.
    last = key.rsplit("/", 1)[-1].lower()
    return last in _SECRET_NAMES or last.endswith(_SECRET_SUFFIXES)


def redact_text(value: str) -> str:
    """Replace key-shaped secrets (``oyk_...`` keys, ``Bearer ...``) inside a string."""
    for pattern in _SECRET_VALUE_PATTERNS:
        value = pattern.sub(_REDACTED, value)
    return value


def redact_secrets(value: Any) -> Any:
    """Return ``value`` with secret-named fields and key-shaped strings replaced."""
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            if isinstance(key, str) and _is_secret_key(key):
                out[key] = _REDACTED
            else:
                out[redact_text(key) if isinstance(key, str) else key] = redact_secrets(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_secrets(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


FALLBACK_USER_NAME = "local-user"


def _resolve_actor_name(actor: Any) -> str:
    """The owner is recorded under the configured username, wherever the change
    came from (UI event handlers never pass the HTTP middleware). ``local-user``
    is only the fallback when no username is known. Reads the username only."""
    if actor.kind != "user" or actor.name != FALLBACK_USER_NAME:
        return actor.name
    try:
        config_module = sys.modules.get("src.core.config")
        if config_module is not None:
            username = config_module.config_manager.get_auth_username()
        else:
            # Outside the app (CLI): read the username only, without creating
            # or migrating config.json as importing the config manager would.
            username = os.environ.get("OPENYUGI_ADMIN_USERNAME") or _username_from_config_file()
    except Exception:
        return actor.name
    return username.strip() if isinstance(username, str) and username.strip() else actor.name


def _username_from_config_file(path: str = "config.json") -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle).get("auth_username")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


# --------------------------------------------------------------------------- diffs


def diff_mappings(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    max_items: int = DEFAULT_MAX_DIFF_ITEMS,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, int]]:
    """Compare two flat mappings and return only what changed.

    Returns ``(before_changed, after_changed, stats)``. Keys only in ``before``
    appear in ``before_changed`` alone (removed); keys only in ``after`` appear
    in ``after_changed`` alone (added). At most ``max_items`` keys are listed;
    ``stats`` always has the full counts and ``truncated``.
    """
    added = removed = changed = 0
    before_out: Dict[str, Any] = {}
    after_out: Dict[str, Any] = {}
    listed = 0
    for key in sorted(set(before) | set(after), key=str):
        in_before = key in before
        in_after = key in after
        if in_before and in_after:
            if before[key] == after[key]:
                continue
            changed += 1
        elif in_before:
            removed += 1
        else:
            added += 1
        if listed < max_items:
            if in_before:
                before_out[key] = before[key]
            if in_after:
                after_out[key] = after[key]
            listed += 1
    stats = {
        "added": added,
        "removed": removed,
        "changed": changed,
        "truncated": int(added + removed + changed > max_items),
    }
    return before_out, after_out, stats


def flatten_document(value: Any, depth: int = 2, prefix: str = "") -> Dict[str, Any]:
    """Flatten nested dicts into ``a/b/c`` keys down to ``depth`` levels."""
    if not isinstance(value, Mapping) or depth <= 0:
        return {prefix or "$": value}
    out: Dict[str, Any] = {}
    if not value and prefix:
        out[prefix] = {}
    for key, item in value.items():
        path = f"{prefix}/{key}" if prefix else str(key)
        if isinstance(item, Mapping) and depth > 1 and item:
            out.update(flatten_document(item, depth - 1, path))
        else:
            out[path] = item
    return out


# --------------------------------------------------------------------------- log

SPOOL_NAME = "pending.jsonl"
BLOB_DIR_NAME = "blobs"
_FULL_KEY = "_full_diff"  # internal: full before/after waiting to be written as a blob
READ_BLOCK = 1 << 16


class AuditLog:
    """Thread- and process-safe append-only JSONL audit log.

    Writes never raise into the caller. An entry that cannot be written goes to
    a spool (``pending.jsonl`` plus memory) and is retried, in order and with
    its original id and timestamp, before the next write and at startup.
    :meth:`status` reports pending entries and failures until they drain.
    """

    def __init__(self, directory: Optional[str] = None):
        self._directory = directory
        self._lock = threading.RLock()
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self._pending: List[Dict[str, Any]] = []
        self._retry_thread: Optional[threading.Thread] = None
        self._retry_stop: Optional[threading.Event] = None
        self._spool_loaded_for: Optional[str] = None
        self._last_moment: Optional[datetime] = None
        self._tail: Optional[Tuple[str, int, int, int]] = None
        self._failures = 0
        self._last_error: Optional[str] = None
        self._last_failure_at: Optional[str] = None
        self._usage_cache: Optional[Tuple[float, str, Dict[str, Any]]] = None
        self.enabled = True

    # -- configuration -------------------------------------------------------

    @property
    def directory(self) -> str:
        return self._directory or AUDIT_DIR

    def set_directory(self, directory: Optional[str]) -> None:
        with self._lock:
            self._directory = directory
            self._pending = []
            self._spool_loaded_for = None
            self._last_moment = None
            self._tail = None
            self._failures = 0
            self._last_error = None
            self._last_failure_at = None

    @property
    def spool_path(self) -> str:
        return os.path.join(self.directory, SPOOL_NAME)

    def add_listener(self, callback: Callable[[Dict[str, Any]], None]) -> None:
        """Call ``callback(entry)`` after each entry is durably written."""
        self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[Dict[str, Any]], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    # -- context -------------------------------------------------------------

    @contextmanager
    def batch(
        self,
        operation: Optional[str] = None,
        *,
        reason: Optional[str] = None,
        source: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> Iterator[str]:
        """Group every entry recorded in the block under one correlation id.

        Nested batches reuse the outer correlation id; ``operation``, ``reason``
        and ``source`` given on an inner batch override the outer values. A
        batch ``source`` names the subsystem (``import``, ``scan``); the
        request's own channel is kept in the entry's ``via`` field.
        """
        if source is not None and source not in SOURCES:
            raise ValueError(f"Unknown audit source: {source}")
        outer = _scope.get()
        if outer is not None:
            scope = replace(
                outer,
                operation=operation or outer.operation,
                reason=reason or outer.reason,
                source=source or outer.source,
            )
        else:
            scope = _AuditScope(
                correlation_id=correlation_id or new_correlation_id(),
                operation=operation,
                reason=reason,
                source=source,
            )
        token = _scope.set(scope)
        try:
            yield scope.correlation_id
        finally:
            _scope.reset(token)

    @staticmethod
    def current_correlation_id() -> Optional[str]:
        scope = _scope.get()
        return scope.correlation_id if scope else None

    # -- writing -------------------------------------------------------------

    def _next_moment(self, now: datetime) -> datetime:
        """Reserve a millisecond after the previous write or operation, even across a restart.
        Called with the lock held. Read just the tail, including changes by another writer."""
        latest = self._last_moment
        try:
            files = self._month_files()
            if files:
                stat = os.stat(files[0])
                tail = (files[0], stat.st_ino, stat.st_size, stat.st_mtime_ns)
                if self._tail != tail:
                    last = next(self.iter_entries(), None)
                    if last and last.get("timestamp"):
                        at = _moment(last["timestamp"])
                        latest = max(latest, at) if latest else at
                    self._tail = tail
            if self._pending:
                at = _moment(self._pending[-1]["timestamp"])
                latest = max(latest, at) if latest else at
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            logger.warning("Cannot read the last history timestamp: %s", exc)
        now = now.replace(microsecond=now.microsecond // 1000 * 1000)
        if latest and now <= latest:
            now = latest + timedelta(milliseconds=1) if latest.year < 9999 else latest
        self._last_moment = now
        return now

    def after_last_entry(self) -> datetime:
        """A point strictly between the last durable or pending entry and the next possible one.
        Even after restart the next writer will see the former, without needing a separate reservation."""
        with self._lock:
            self._load_spool_locked()
            last = self._pending[-1] if self._pending else next(self.iter_entries(), None)
            return _moment(last["timestamp"]) + timedelta(microseconds=500) if last else _utc_now()

    def operation_time(self, at: str) -> str:
        """Start a collection operation on the same timeline as its history entries."""
        with self._lock:
            self._load_spool_locked()
            now = self._next_moment(_moment(at))
            return now.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def record(
        self,
        entity_type: str,
        entity_id: Any,
        action: str,
        *,
        before: Any = None,
        after: Any = None,
        summary: Optional[str] = None,
        reason: Optional[str] = None,
        correlation_id: Optional[str] = None,
        source: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        full_diff: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Append one entry and return it.

        ``before``/``after`` hold what changed, kept small. ``full_diff``
        (``{"before": ..., "after": ...}``) is the complete change for bulk
        operations and deletes; it is stored compressed under ``blobs/`` with a
        checksum and linked from ``metadata.blob``.

        Never raises. If the entry cannot be written it is spooled and retried
        (see :meth:`status`); the returned entry then has ``"pending": True``.
        """
        work_done.note_saved()
        if not self.enabled:
            return None
        try:
            entry = self._build_entry(
                entity_type, entity_id, action, before, after, summary, reason,
                correlation_id, source, metadata,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Failed to build audit entry for %s %s %s: %s", entity_type, entity_id, action, exc)
            return None
        if full_diff is not None:
            entry[_FULL_KEY] = redact_secrets(full_diff)
        with self._lock:
            self._load_spool_locked()
            written = self._drain_locked()
            now = self._next_moment(_utc_now())
            entry["id"] = _new_id(now)
            entry["timestamp"] = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            if written:
                try:
                    self._write_entry_locked(entry)
                except Exception as exc:
                    self._spool_locked(entry, exc)
                    written = False
            else:
                self._spool_locked(entry, None)
        public = {k: v for k, v in entry.items() if k != _FULL_KEY}
        if not written:
            public["pending"] = True
            return public
        self._notify(public)
        return public

    def import_entries(self, entries: List[Dict[str, Any]]) -> Dict[str, int]:
        """Write complete entries built elsewhere (legacy conversion) into the month file
        of their own timestamp. Entries whose id is already in the log are skipped, so
        importing the same entries again writes nothing. Values are redacted as usual."""
        by_month: Dict[str, List[Dict[str, Any]]] = {}
        for entry in entries:
            clean = dict(entry)
            for key in ("before", "after", "metadata"):
                if key in clean:
                    clean[key] = redact_secrets(clean[key])
            for key in ("entity_id", "summary"):
                if isinstance(clean.get(key), str):
                    clean[key] = redact_text(clean[key])
            by_month.setdefault(clean["timestamp"][:7], []).append(clean)
        written = skipped = 0
        with self._lock:
            for month, items in sorted(by_month.items()):
                path = os.path.join(self.directory, f"{month}.jsonl")
                present = self._ids_in_file(path)
                fresh = []
                for item in sorted(items, key=lambda e: (e["timestamp"], e["id"])):
                    if item["id"] in present:
                        skipped += 1
                        continue
                    present.add(item["id"])
                    fresh.append(item)
                if fresh:
                    self._append_lines(path, fresh)
                    written += len(fresh)
        return {"written": written, "already_present": skipped}

    @staticmethod
    def _ids_in_file(path: str) -> set:
        ids = set()
        if not os.path.exists(path):
            return ids
        for raw in _read_jsonl(path):
            if isinstance(raw, dict) and raw.get("id"):
                ids.add(raw["id"])
        return ids

    def recover(self) -> Dict[str, Any]:
        """Load the spool (e.g. at startup) and write whatever is pending."""
        with self._lock:
            self._spool_loaded_for = None
            self._load_spool_locked()
            self._drain_locked()
        return self.status()

    def start_retry_worker(self, interval: float = 60.0) -> threading.Thread:
        """Retry spooled entries every ``interval`` seconds in a background thread,
        so the log becomes healthy again without waiting for the next change."""
        with self._lock:
            worker = self._retry_thread
            if worker is not None and worker.is_alive():
                return worker
            stop = self._retry_stop = threading.Event()
            worker = self._retry_thread = threading.Thread(
                target=self._retry_loop, args=(stop, interval), name="audit-spool-retry", daemon=True)
        worker.start()
        return worker

    def stop_retry_worker(self, timeout: float = 5.0) -> None:
        with self._lock:
            worker, stop = self._retry_thread, self._retry_stop
            self._retry_thread = None
        if stop is not None:
            stop.set()
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout)

    def _retry_loop(self, stop: threading.Event, interval: float) -> None:
        while not stop.wait(interval):
            try:
                with self._lock:
                    if not self._pending:  # nothing waiting: no disk access
                        continue
                    self._drain_locked()
            except Exception as exc:  # the worker must survive any failure
                logger.error("Audit spool retry failed: %s", exc)

    def status(self) -> Dict[str, Any]:
        """Health of the log: pending (unwritten) entries and recent failures."""
        with self._lock:
            self._load_spool_locked()
            pending = len(self._pending)
            return {
                "healthy": pending == 0,
                "pending": pending,
                "failures": self._failures,
                "last_error": self._last_error,
                "last_failure_at": self._last_failure_at,
                "oldest_pending_at": self._pending[0]["timestamp"] if pending else None,
                "storage": self.storage_usage(),
            }

    USAGE_CACHE_SECONDS = 60.0

    def storage_usage(self, *, refresh: bool = False) -> Dict[str, Any]:
        """Disk used by the history: monthly logs and full before/after blobs.

        Cached for a minute (every page shows the status banner).
        """
        import time

        now = time.monotonic()
        cached = self._usage_cache
        if (not refresh and cached is not None and cached[1] == self.directory
                and now - cached[0] < self.USAGE_CACHE_SECONDS):
            return dict(cached[2])
        usage = {"log_files": 0, "log_bytes": 0, "blob_files": 0, "blob_bytes": 0}
        try:
            with os.scandir(self.directory) as entries:
                for item in entries:
                    if item.is_file() and item.name.endswith(".jsonl"):
                        usage["log_files"] += 1
                        usage["log_bytes"] += item.stat().st_size
        except OSError:
            pass
        try:
            with os.scandir(os.path.join(self.directory, BLOB_DIR_NAME)) as entries:
                for item in entries:
                    if item.is_file() and item.name.endswith(".json.gz"):
                        usage["blob_files"] += 1
                        usage["blob_bytes"] += item.stat().st_size
        except OSError:
            pass
        usage["total_bytes"] = usage["log_bytes"] + usage["blob_bytes"]
        self._usage_cache = (now, self.directory, usage)
        return dict(usage)

    def _notify(self, entry: Dict[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                listener(entry)
            except Exception as exc:  # pragma: no cover
                logger.warning("Audit listener failed: %s", exc)

    def _build_entry(self, entity_type, entity_id, action, before, after, summary, reason,
                     correlation_id, source, metadata) -> Dict[str, Any]:
        actor = get_current_actor()
        actor_name = _resolve_actor_name(actor)
        scope = _scope.get()
        channel = actor.source if actor.source in SOURCES else "system"
        resolved_source = source or (scope.source if scope and scope.source else None) or channel or "ui"
        if resolved_source not in SOURCES:
            resolved_source = "system"
        entry: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "actor": {"kind": actor.kind, "name": actor_name, "key_id": actor.key_id},
            "source": resolved_source,
            "via": channel,
            "entity_type": str(entity_type),
            "entity_id": redact_text(str(entity_id)),
            "action": str(action),
            "summary": redact_text(summary) if isinstance(summary, str) else summary,
            "reason": None,
            "operation": scope.operation if scope else None,
            "correlation_id": correlation_id or (scope.correlation_id if scope else None),
            "before": redact_secrets(before),
            "after": redact_secrets(after),
        }
        resolved_reason = reason or (scope.reason if scope else None)
        entry["reason"] = redact_text(resolved_reason) if isinstance(resolved_reason, str) else resolved_reason
        if metadata:
            entry["metadata"] = redact_secrets(metadata)
        return entry

    def _path_for(self, timestamp: str) -> str:
        return os.path.join(self.directory, f"{timestamp[:7]}.jsonl")

    # The three helpers below run with self._lock held.

    def _write_entry_locked(self, entry: Dict[str, Any]) -> None:
        if _FULL_KEY in entry:
            blob = self._write_blob(entry["id"], entry[_FULL_KEY])
            metadata = dict(entry.get("metadata") or {})
            metadata["blob"] = blob
            entry["metadata"] = metadata
            del entry[_FULL_KEY]
        self._append_line(self._path_for(entry["timestamp"]), entry)

    def _spool_locked(self, entry: Dict[str, Any], exc: Optional[BaseException]) -> None:
        if exc is not None:
            self._failures += 1
            self._last_error = f"{type(exc).__name__}: {exc}"
            self._last_failure_at = _utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")
            logger.error("Audit entry %s could not be written and is pending: %s", entry.get("id"), exc)
        self._pending.append(entry)
        try:
            self._append_line(self.spool_path, entry)
        except Exception as spool_exc:
            logger.error("Audit spool is not writable either; %s entries held in memory: %s",
                         len(self._pending), spool_exc)

    def _drain_locked(self) -> bool:
        """Write pending entries in order. True when nothing is left pending."""
        if not self._pending:
            return True
        while self._pending:
            entry = self._pending[0]
            try:
                if not self._already_written(entry):
                    self._write_entry_locked(entry)
            except Exception as exc:
                self._failures += 1
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._last_failure_at = _utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")
                return False
            self._pending.pop(0)
            self._notify({k: v for k, v in entry.items() if k != _FULL_KEY})
        try:
            if os.path.exists(self.spool_path):
                with open(self.spool_path, "wb") as handle:
                    handle.flush()
                    _durable_sync(handle.fileno())
        except OSError as exc:
            logger.warning("Could not clear the audit spool (entries are deduplicated on retry): %s", exc)
        return True

    def _load_spool_locked(self) -> None:
        if self._spool_loaded_for == self.directory:
            return
        self._spool_loaded_for = self.directory
        known = {e["id"] for e in self._pending}
        for entry in _read_jsonl(self.spool_path):
            if entry.get("id") and entry["id"] not in known:
                self._pending.append(entry)
                known.add(entry["id"])

    def _already_written(self, entry: Dict[str, Any]) -> bool:
        # A crash between writing a spooled entry and clearing the spool must
        # not duplicate it; only checked for spooled entries, so rarely.
        needle = f'"id":"{entry["id"]}"'
        path = self._path_for(entry["timestamp"])
        for raw in _iter_lines_reverse(path):
            if needle in raw:
                return True
        return False

    def _append_line(self, path: str, entry: Dict[str, Any]) -> None:
        self._append_lines(path, [entry])

    def _append_lines(self, path: str, entries: List[Dict[str, Any]]) -> None:
        """Append entries with one write and one flush to disk (same guarantees as one line)."""
        line = "".join(
            json.dumps(entry, ensure_ascii=False, separators=(",", ":"), default=str) + "\n" for entry in entries
        ).encode("utf-8")
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        created = not os.path.exists(path)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            # A drive that has no locks still gets its history. Windows keeps others from a locked file, also this writer.
            with nullcontext() if fcntl is None else lock_if_possible(path):
                size = os.fstat(fd).st_size
                if size:
                    # A crash mid-write can leave a torn last line; start on a
                    # fresh line so the new entry stays parseable.
                    with open(path, "rb") as reader:
                        reader.seek(size - 1)
                        if reader.read(1) != b"\n":
                            line = b"\n" + line
                view = memoryview(line)
                while view:
                    written = os.write(fd, view)
                    view = view[written:]
                _durable_sync(fd)
                if self._last_moment and entries[-1].get("timestamp") == self._last_moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"):
                    stat = os.fstat(fd)
                    self._tail = (path, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        finally:
            os.close(fd)
        if created:
            _fsync_directory(directory)

    def _write_blob(self, entry_id: str, full_diff: Any) -> Dict[str, Any]:
        directory = os.path.join(self.directory, BLOB_DIR_NAME)
        os.makedirs(directory, exist_ok=True)
        payload = gzip.compress(
            json.dumps(full_diff, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"),
            compresslevel=6,
        )
        relative = f"{BLOB_DIR_NAME}/{entry_id}.json.gz"
        path = os.path.join(self.directory, relative)
        tmp = path + ".tmp"
        with open(tmp, "wb") as handle:
            handle.write(payload)
            handle.flush()
            _durable_sync(handle.fileno())
        os.replace(tmp, path)
        _fsync_directory(directory)
        return {"path": relative, "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}

    def load_blob(self, entry: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """Return the full before/after stored for ``entry`` (checksum verified)."""
        blob = (entry.get("metadata") or {}).get("blob")
        if not blob:
            return None
        relative = str(blob.get("path", ""))
        if not re.fullmatch(rf"{BLOB_DIR_NAME}/[0-9a-f]+-[0-9a-f]+\.json\.gz", relative):
            raise ValueError("Invalid blob reference")
        with open(os.path.join(self.directory, relative), "rb") as handle:
            payload = handle.read()
        if hashlib.sha256(payload).hexdigest() != blob.get("sha256"):
            raise ValueError("Blob checksum mismatch")
        return json.loads(gzip.decompress(payload).decode("utf-8"))

    # -- reading -------------------------------------------------------------

    def _month_files(self) -> List[str]:
        if not os.path.isdir(self.directory):
            return []
        names = [n for n in os.listdir(self.directory) if _MONTH_FILE.fullmatch(n)]
        return [os.path.join(self.directory, n) for n in sorted(names, reverse=True)]

    def iter_entries(self, newest_first: bool = True, unreadable: Optional[List[str]] = None) -> Iterator[Dict[str, Any]]:
        """Stream entries without loading whole files into memory. With ``unreadable`` a file that cannot be read is
        named there and the others are read all the same."""
        files = self._month_files()
        for path in files if newest_first else reversed(files):
            try:
                if newest_first:
                    for raw in _iter_lines_reverse(path):
                        entry = _parse_line(raw, path)
                        if entry is not None:
                            yield entry
                else:
                    yield from _read_jsonl(path)
            except OSError as exc:
                if unreadable is None:
                    raise
                logger.warning("The history file %s cannot be read: %s", os.path.basename(path), exc)
                unreadable.append(path)

    def get(self, entry_id: str) -> Optional[Dict[str, Any]]:
        needle = f'"id":"{entry_id}"'
        files = self._month_files()
        month = _month_from_id(entry_id)
        if month:
            files = sorted(files, key=lambda p: os.path.basename(p)[:7] != month)
        for path in files:
            for raw in _iter_lines_reverse(path):
                if needle in raw:
                    entry = _parse_line(raw, path)
                    if entry is not None and entry.get("id") == entry_id:
                        return entry
        return None

    def keys_of(self, correlation_id: str) -> Set[Optional[str]]:
        """The API keys whose entries share ``correlation_id``; ``None`` stands for a person or the app itself.
        Only lines that contain the id are parsed. ``OSError`` if the log cannot be read."""
        with self._lock:
            self._load_spool_locked()
            found = [entry for entry in self._pending if entry.get("correlation_id") == correlation_id]
        needle = correlation_id.encode()
        for path in self._month_files():
            with open(path, "rb") as handle:
                lines = [line.decode("utf-8", "replace") for line in handle if needle in line]
            found += [entry for entry in (_parse_line(line, path) for line in lines)
                      if entry is not None and entry.get("correlation_id") == correlation_id]
        return {(entry.get("actor") or {}).get("key_id") for entry in found}

    def query(
        self,
        *,
        entity_type: Optional[str] = None,
        entity_id: Optional[str] = None,
        actor: Optional[str] = None,
        source: Optional[str] = None,
        via: Optional[str] = None,
        action: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        text: Optional[str] = None,
        correlation_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        with_total: bool = False,
    ) -> Dict[str, Any]:
        """Return newest-first entries matching every given filter.

        Streams the month files from the end and stops once the page (plus one
        entry, for ``has_more``) is found. ``total`` is exact when the whole log
        was scanned, when no filter is set (lines are counted), or when
        ``with_total`` is true; otherwise it is ``None``.

        ``since``/``until`` are inclusive ISO-8601 bounds; a bound without
        seconds or fractions covers the whole minute/second/day. ``text`` is a
        case-insensitive substring match over the entry's values. ``entity_id``
        matches exactly or as a prefix followed by ``/``; ``.json`` and ``.ydk``
        (and ``main/`` of a deck) may be left out.
        """
        for name, value in (("source", source), ("via", via)):
            if value and value not in SOURCES:
                raise ValueError(f"Unknown {name} {value!r}; expected one of {', '.join(SOURCES)}")
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        since_key = _normalize_bound(since, end=False)
        until_key = _normalize_bound(until, end=True)
        needle = text.lower() if text else None
        actor_lower = actor.lower() if actor else None
        entity_id = entity_id.rstrip("/") if entity_id else entity_id
        has_filter = any((entity_type, entity_id, actor, source, via, action, since, until, text, correlation_id))
        # What a matching line must hold as it is written. Parsing takes by far the longest, so only those are parsed.
        exact = [_written(value) for value in (entity_type, source, via, action, correlation_id) if value]
        if entity_id:  # also a part of a longer id
            exact.append(_written(entity_id)[1:-1])
        lowered = [_written(value)[1:-1] for value in (needle, actor_lower) if value]

        items: List[Dict[str, Any]] = []
        matched = 0
        stopped_early = False
        for path in self._month_files():
            month = os.path.basename(path)[:7]
            if since_key and month < since_key[:7]:
                continue
            if until_key and month > until_key[:7]:
                continue
            for raw in _iter_lines_reverse(path):
                if exact and not all(part in raw for part in exact):
                    continue
                if lowered:
                    low = raw.lower()
                    if not all(part in low for part in lowered):
                        continue
                entry = _parse_line(raw, path)
                if entry is None:
                    continue
                if needle and needle not in _values_text(entry):
                    continue
                if not _matches(entry, entity_type, entity_id, actor_lower, source, via, action,
                                since_key, until_key, correlation_id):
                    continue
                if offset <= matched < offset + limit:
                    items.append(entry)
                matched += 1
                if matched > offset + limit and not with_total:
                    stopped_early = True
                    break
            if stopped_early:
                break

        if not stopped_early:
            total: Optional[int] = matched
        elif not has_filter:
            total = sum(_count_lines(p) for p in self._month_files())
        else:
            total = None
        return {"items": items, "total": total, "limit": limit, "offset": offset,
                "has_more": matched > offset + len(items)}


_MONTH_FILE = re.compile(r"\d{4}-\d{2}\.jsonl")


def _month_from_id(entry_id: str) -> Optional[str]:
    try:
        millis = int(entry_id.split("-", 1)[0], 16)
        return datetime.fromtimestamp(millis / 1000, tz=timezone.utc).strftime("%Y-%m")
    except (ValueError, OverflowError, OSError):
        return None


def _written(value: str) -> str:
    """A value as it stands in a line of the log."""
    return json.dumps(value, ensure_ascii=False)


def _values_text(entry: Any) -> str:
    """Lower-cased text of every value in ``entry`` (keys excluded)."""
    parts: List[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif value is not None:
            parts.append(str(value))

    walk(entry)
    return "\n".join(parts).lower()


def _matches(entry, entity_type, entity_id, actor_lower, source, via, action, since_key, until_key,
             correlation_id) -> bool:
    if entity_type and entry.get("entity_type") != entity_type:
        return False
    if entity_id:
        value = str(entry.get("entity_id", ""))
        # "Main" means Main.json, "Tide" the deck main/Tide.ydk: that is what the pages call them.
        if (value not in (entity_id, f"{entity_id}.json", f"{entity_id}.ydk", f"main/{entity_id}.ydk")
                and not value.startswith((f"{entity_id}/", f"{entity_id}.json/"))):
            return False
    if actor_lower:
        actor = entry.get("actor") or {}
        if actor_lower not in {str(actor.get("name", "")).lower(), str(actor.get("key_id") or "").lower(),
                               str(actor.get("kind", "")).lower()}:
            return False
    if source and entry.get("source") != source:
        return False
    if via and entry.get("via", entry.get("source")) != via:
        return False
    if action and entry.get("action") != action:
        return False
    if correlation_id and entry.get("correlation_id") != correlation_id:
        return False
    ts = str(entry.get("timestamp", ""))
    if since_key and ts < since_key:
        return False
    if until_key and ts > until_key:
        return False
    return True


_TIME_PART = re.compile(r"T(\d{2}):(\d{2})(?::(\d{2})(\.\d+)?)?")


def _normalize_bound(value: Optional[str], *, end: bool) -> Optional[str]:
    """Turn a user-supplied ISO date/time into a comparable UTC ``...Z`` string.

    For the end bound, the unspecified part is filled in: a date covers the
    whole day, ``HH:MM`` the whole minute and ``HH:MM:SS`` the whole second.
    """
    if not value:
        return None
    text = value.strip()
    if len(text) == 10:  # YYYY-MM-DD
        datetime.strptime(text, "%Y-%m-%d")
        return text + ("T23:59:59.999Z" if end else "T00:00:00.000Z")
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if end:
        match = _TIME_PART.search(text)
        if match and match.group(3) is None:
            parsed = parsed.replace(second=59, microsecond=999000)
        elif match and match.group(4) is None:
            parsed = parsed.replace(microsecond=999000)
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_line(raw: str, path: str) -> Optional[Dict[str, Any]]:
    try:
        entry = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Skipping unreadable audit line in %s", os.path.basename(path))
        return None
    return entry if isinstance(entry, dict) else None


def _iter_lines_reverse(path: str) -> Iterator[str]:
    """Yield the non-empty lines of ``path`` from last to first, in blocks."""
    try:
        handle = open(path, "rb")
    except FileNotFoundError:
        return
    with handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        remainder = b""
        while position > 0:
            step = min(READ_BLOCK, position)
            position -= step
            handle.seek(position)
            chunk = handle.read(step) + remainder
            lines = chunk.split(b"\n")
            remainder = lines.pop(0)
            for line in reversed(lines):
                stripped = line.strip()
                if stripped:
                    yield stripped.decode("utf-8", errors="replace")
        stripped = remainder.strip()
        if stripped:
            yield stripped.decode("utf-8", errors="replace")


def _count_lines(path: str) -> int:
    count = 0
    last = b"\n"
    try:
        with open(path, "rb") as handle:
            while True:
                block = handle.read(1 << 20)
                if not block:
                    break
                count += block.count(b"\n")
                last = block[-1:]
    except FileNotFoundError:
        return 0
    return count + (0 if last == b"\n" else 1)


def _read_jsonl_with_raw(path: str) -> Iterator[Tuple[str, Dict[str, Any]]]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line_number, line in enumerate(handle, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    entry = json.loads(stripped)
                except json.JSONDecodeError:
                    logger.warning("Skipping unreadable audit line %s:%s", os.path.basename(path), line_number)
                    continue
                if isinstance(entry, dict):
                    yield stripped, entry
    except FileNotFoundError:
        return


def _read_jsonl(path: str) -> Iterator[Dict[str, Any]]:
    for _, entry in _read_jsonl_with_raw(path):
        yield entry


def _durable_sync(fd: int) -> None:
    """fsync; on macOS also flush the drive cache (``F_FULLFSYNC``)."""
    if sys.platform == "darwin" and fcntl is not None and hasattr(fcntl, "F_FULLFSYNC"):
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError:
            pass
    os.fsync(fd)


def _fsync_directory(directory: str) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def audited(operation: str, *, source: Optional[str] = None) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Decorator: run a (sync or async) service method inside ``audit.batch``."""

    def decorate(func: Callable[..., T]) -> Callable[..., T]:
        if asyncio.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any):
                with audit.batch(operation, source=source):
                    return await func(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any):
            with audit.batch(operation, source=source):
                return func(*args, **kwargs)

        return sync_wrapper

    return decorate


def in_current_context(func: Callable[..., T]) -> Callable[..., T]:
    """Bind ``func`` to a copy of the current context (actor, audit batch).

    For code that hands work to ``run.io_bound`` itself:
    ``await run.io_bound(in_current_context(persistence.save_collection), col, name)``.
    """
    ctx = contextvars.copy_context()

    @functools.wraps(func)
    def bound(*args: Any, **kwargs: Any) -> T:
        return ctx.copy().run(func, *args, **kwargs)  # a fresh copy per call: safe across threads

    return bound


async def io_bound(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run blocking ``func`` off the event loop with the caller's context.

    The one shared helper is :func:`src.services.async_utils.io_bound`; this
    name delegates to it so audit callers have a single import.
    """
    from src.services.async_utils import io_bound as shared_io_bound  # lazy: keeps src.core import-light

    return await shared_io_bound(func, *args, **kwargs)


audit = AuditLog()
