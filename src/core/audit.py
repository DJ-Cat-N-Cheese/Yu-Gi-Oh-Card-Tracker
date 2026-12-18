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
import itertools
import json
import logging
import os
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple, TypeVar

from src.core.actor_context import get_current_actor

try:  # POSIX advisory lock keeps lines whole across processes too.
    import fcntl  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
AUDIT_DIR = os.path.join("data", "audit")
SOURCES = ("ui", "api", "mcp", "import", "scan", "system")
DEFAULT_MAX_DIFF_ITEMS = 200
_REDACTED = "[redacted]"
_SECRET_SUFFIXES = ("password", "password_hash", "secret", "token", "api_key", "apikey", "key_hash", "secret_key", "salt", "_hash")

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


def _new_id(now: datetime) -> str:
    # Millisecond prefix plus a per-process sequence keeps ids sortable in write
    # order; the random tail keeps them unique across processes.
    return f"{int(now.timestamp() * 1000):013x}-{next(_sequence) % 0xFFFFFFFF:08x}{uuid.uuid4().hex[:6]}"


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def _is_secret_key(key: str) -> bool:
    # Only the last path segment counts, so a deck named "Token.ydk" is not hidden.
    last = key.rsplit("/", 1)[-1].lower()
    return any(last == suffix or last.endswith(suffix if suffix.startswith("_") else "_" + suffix)
               for suffix in _SECRET_SUFFIXES)


def redact_secrets(value: Any) -> Any:
    """Return ``value`` with every secret-looking mapping key's value replaced."""
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            if isinstance(key, str) and _is_secret_key(key):
                out[key] = _REDACTED
            else:
                out[key] = redact_secrets(item)
        return out
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    return value


FALLBACK_USER_NAME = "local-user"


def _resolve_actor_name(actor: Any) -> str:
    """The owner is recorded under the configured username, wherever the change
    came from (UI event handlers never pass the HTTP middleware). ``local-user``
    is only the fallback when no username is known. Reads the username only."""
    if actor.kind != "user" or actor.name != FALLBACK_USER_NAME:
        return actor.name
    try:
        from src.core.config import config_manager  # lazy: config imports this module

        username = config_manager.get_auth_username()
    except Exception:
        return actor.name
    return username.strip() if isinstance(username, str) and username.strip() else actor.name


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


class AuditLog:
    """Thread- and process-safe append-only JSONL audit log."""

    def __init__(self, directory: Optional[str] = None):
        self._directory = directory
        self._lock = threading.Lock()
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self.enabled = True

    # -- configuration -------------------------------------------------------

    @property
    def directory(self) -> str:
        return self._directory or AUDIT_DIR

    def set_directory(self, directory: Optional[str]) -> None:
        self._directory = directory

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
        and ``source`` given on an inner batch override the outer values.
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
    ) -> Optional[Dict[str, Any]]:
        """Append one entry and return it (``None`` if writing failed).

        Never raises: a failing audit write is logged as an error so the user's
        change (already persisted) is not reported as failed.
        """
        if not self.enabled:
            return None
        try:
            entry = self._build_entry(
                entity_type, entity_id, action, before, after, summary, reason,
                correlation_id, source, metadata,
            )
            self._append(entry)
        except Exception as exc:  # pragma: no cover - exercised via fault injection
            logger.error("Failed to write audit entry for %s %s %s: %s", entity_type, entity_id, action, exc)
            return None
        for listener in list(self._listeners):
            try:
                listener(entry)
            except Exception as exc:  # pragma: no cover
                logger.warning("Audit listener failed: %s", exc)
        return entry

    def _build_entry(self, entity_type, entity_id, action, before, after, summary, reason,
                     correlation_id, source, metadata) -> Dict[str, Any]:
        now = _utc_now()
        actor = get_current_actor()
        actor_name = _resolve_actor_name(actor)
        scope = _scope.get()
        resolved_source = source or (scope.source if scope and scope.source else None) or actor.source or "ui"
        if resolved_source not in SOURCES:
            resolved_source = "system"
        entry: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "id": _new_id(now),
            "timestamp": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "actor": {"kind": actor.kind, "name": actor_name, "key_id": actor.key_id},
            "source": resolved_source,
            "entity_type": str(entity_type),
            "entity_id": str(entity_id),
            "action": str(action),
            "summary": summary,
            "reason": reason or (scope.reason if scope else None),
            "operation": scope.operation if scope else None,
            "correlation_id": correlation_id or (scope.correlation_id if scope else None),
            "before": redact_secrets(before),
            "after": redact_secrets(after),
        }
        if metadata:
            entry["metadata"] = redact_secrets(metadata)
        return entry

    def _path_for(self, timestamp: str) -> str:
        return os.path.join(self.directory, f"{timestamp[:7]}.jsonl")

    def _append(self, entry: Dict[str, Any]) -> None:
        line = (json.dumps(entry, ensure_ascii=False, separators=(",", ":"), default=str) + "\n").encode("utf-8")
        path = self._path_for(entry["timestamp"])
        with self._lock:
            os.makedirs(self.directory, exist_ok=True)
            created = not os.path.exists(path)
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                try:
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
                    os.fsync(fd)
                finally:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
            if created:
                _fsync_directory(self.directory)

    # -- reading -------------------------------------------------------------

    def _month_files(self) -> List[str]:
        if not os.path.isdir(self.directory):
            return []
        names = [n for n in os.listdir(self.directory) if n.endswith(".jsonl") and len(n) == 13]
        return [os.path.join(self.directory, n) for n in sorted(names, reverse=True)]

    def iter_entries(self, newest_first: bool = True) -> Iterator[Dict[str, Any]]:
        files = self._month_files()
        if not newest_first:
            files = list(reversed(files))
        for path in files:
            entries = list(_read_jsonl(path))
            if newest_first:
                entries.reverse()
            yield from entries

    def get(self, entry_id: str) -> Optional[Dict[str, Any]]:
        for entry in self.iter_entries():
            if entry.get("id") == entry_id:
                return entry
        return None

    def query(
        self,
        *,
        entity_type: Optional[str] = None,
        entity_id: Optional[str] = None,
        actor: Optional[str] = None,
        source: Optional[str] = None,
        action: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        text: Optional[str] = None,
        correlation_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Return newest-first entries matching every given filter.

        ``since``/``until`` are inclusive ISO-8601 bounds (a bare date covers the
        whole day for ``until``). ``text`` is a case-insensitive substring match
        over the whole entry. ``entity_id`` matches exactly or as a prefix
        followed by ``/`` (``collection.json`` also finds its storage entries).
        """
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        since_key = _normalize_bound(since, end=False)
        until_key = _normalize_bound(until, end=True)
        needle = text.lower() if text else None
        actor_lower = actor.lower() if actor else None

        items: List[Dict[str, Any]] = []
        total = 0
        for path in self._month_files():
            month = os.path.basename(path)[:7]
            if since_key and month < since_key[:7]:
                continue
            if until_key and month > until_key[:7]:
                continue
            for raw, entry in reversed(list(_read_jsonl_with_raw(path))):
                if needle and needle not in raw.lower():
                    continue
                if not _matches(entry, entity_type, entity_id, actor_lower, source, action,
                                since_key, until_key, correlation_id):
                    continue
                if offset <= total < offset + limit:
                    items.append(entry)
                total += 1
        return {"items": items, "total": total, "limit": limit, "offset": offset,
                "has_more": offset + len(items) < total}


def _matches(entry, entity_type, entity_id, actor_lower, source, action, since_key, until_key, correlation_id) -> bool:
    if entity_type and entry.get("entity_type") != entity_type:
        return False
    if entity_id:
        value = str(entry.get("entity_id", ""))
        if value != entity_id and not value.startswith(entity_id.rstrip("/") + "/"):
            return False
    if actor_lower:
        actor = entry.get("actor") or {}
        if actor_lower not in {str(actor.get("name", "")).lower(), str(actor.get("key_id") or "").lower(),
                               str(actor.get("kind", "")).lower()}:
            return False
    if source and entry.get("source") != source:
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


def _normalize_bound(value: Optional[str], *, end: bool) -> Optional[str]:
    """Turn a user-supplied ISO date/time into a comparable UTC ``...Z`` string."""
    if not value:
        return None
    text = value.strip()
    if len(text) == 10:  # YYYY-MM-DD
        datetime.strptime(text, "%Y-%m-%d")
        return text + ("T23:59:59.999Z" if end else "T00:00:00.000Z")
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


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


async def io_bound(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run blocking ``func`` off the event loop *with* the caller's context.

    NiceGUI's ``run.io_bound`` does not copy context variables into the worker
    thread, so the actor and audit batch would be lost. Use this helper when a
    blocking call writes audited data on behalf of a request.
    """
    ctx = contextvars.copy_context()
    try:
        from nicegui import run  # local import keeps src.core free of UI imports at load time

        return await run.io_bound(ctx.run, func, *args, **kwargs)
    except RuntimeError:
        return await asyncio.to_thread(ctx.run, func, *args, **kwargs)


audit = AuditLog()
