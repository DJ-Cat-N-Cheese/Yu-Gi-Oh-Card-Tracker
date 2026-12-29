"""Named API keys with hierarchical scopes for the ``/api/v1`` REST API.

Security model
--------------
* A key looks like ``oyk_<id>_<secret>``. ``id`` is a short public identifier
  (shown in lists, used for revocation); ``secret`` is 256 bits of randomness.
* Only ``HMAC-SHA256(salt, key)`` with a random per-key salt is stored. Because
  keys are long random values (not user-chosen passwords) a fast keyed hash is
  sufficient and keeps per-request verification cheap.
* Verification uses :func:`hmac.compare_digest` (constant time).
* The plaintext key is returned exactly once by :meth:`ApiKeyService.create_key`
  and is never stored, logged or shown again.

Scopes are hierarchical: ``admin`` includes ``write``, which includes ``read``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

try:  # POSIX advisory locks serialise writes between the server and the CLI.
    import fcntl
except ImportError:  # pragma: no cover - Windows: in-process lock only
    fcntl = None  # type: ignore[assignment]

from src.core.audit import audit

logger = logging.getLogger(__name__)

API_KEYS_PATH = Path("data/api_keys.json")
SCHEMA_VERSION = 1
KEY_PREFIX = "oyk"
SCOPES: tuple[str, ...] = ("suggest", "read", "write", "admin")
# Reads decks and cards and sends suggestions, nothing else: ``src/api/auth.py`` has the list of what it may call.
# Every other scope covers it, and it covers none of them.
SUGGEST = "suggest"
MAX_KEY_NAME_LENGTH = 64
MAX_EXPIRY_DAYS = 3650
# Persist ``last_used_at`` at most this often per key to avoid a disk write per request.
LAST_USED_PERSIST_INTERVAL_SECONDS = 60


def scope_allows(granted: str, required: str) -> bool:
    """Return whether ``granted`` scope satisfies ``required`` (admin > write > read > suggest)."""
    if granted not in SCOPES or required not in SCOPES:
        return False
    return SCOPES.index(granted) >= SCOPES.index(required)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds") if value else None


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _hash_key(salt: str, key: str) -> str:
    return hmac.new(bytes.fromhex(salt), key.encode("utf-8"), hashlib.sha256).hexdigest()


@dataclass
class ApiKeyRecord:
    """Stored metadata for one key. Never contains the plaintext key."""

    id: str
    name: str
    scope: str
    salt: str
    hash: str
    created_at: str
    expires_at: str | None = None
    last_used_at: str | None = None
    revoked_at: str | None = None
    # Multi-user: the account the key acts for. None: a key of the single-user version, which belongs to the account
    # taken over from it (the first administrator, ``UserStore`` ``bootstrap``).
    user_id: str | None = None

    @property
    def prefix(self) -> str:
        """Public identifying prefix of the key value (safe to display)."""
        return f"{KEY_PREFIX}_{self.id}"

    def is_expired(self, now: datetime | None = None) -> bool:
        expires = _parse_iso(self.expires_at)
        return expires is not None and (now or _utcnow()) >= expires

    @property
    def status(self) -> str:
        if self.revoked_at:
            return "revoked"
        if self.is_expired():
            return "expired"
        return "active"

    def public_dict(self) -> dict[str, Any]:
        """Metadata safe to return from APIs and render in the UI (no salt/hash)."""
        return {
            "id": self.id,
            "name": self.name,
            "prefix": self.prefix,
            "scope": self.scope,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "last_used_at": self.last_used_at,
            "revoked_at": self.revoked_at,
            "status": self.status,
        }


@dataclass(frozen=True)
class CreatedApiKey:
    """Result of creating a key: the only time the plaintext ``key`` exists."""

    record: ApiKeyRecord
    key: str = field(repr=False)


class ApiKeyStoreUnavailable(RuntimeError):
    """The key file exists but cannot be read; management writes are refused."""


class ApiKeyService:
    """Create, list, revoke and verify API keys stored in a private JSON file."""

    def __init__(self, path: Path | str = API_KEYS_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._records: list[ApiKeyRecord] = []
        self._file_signature: tuple[int, int] | None = None
        self._last_persisted_use: dict[str, float] = {}
        self._load_error = False

    @property
    def store_available(self) -> bool:
        """False while the key file exists but cannot be parsed (all keys fail closed)."""
        with self._lock:
            self._reload_if_changed()
            return not self._load_error

    # ----------------------------------------------------------------- storage
    def _signature(self) -> tuple[int, int] | None:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _reload_if_changed(self) -> None:
        """Reload when the file changed on disk (e.g. a key revoked via the CLI)."""
        signature = self._signature()
        if signature == self._file_signature and (signature is not None or not self._records):
            return
        records: list[ApiKeyRecord] = []
        self._load_error = False
        if signature is not None:
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
                for raw in payload.get("keys", []):
                    records.append(ApiKeyRecord(**{k: raw.get(k) for k in ApiKeyRecord.__dataclass_fields__}))
            except (OSError, ValueError, TypeError, AttributeError) as error:
                # Fail closed: an unreadable key file authenticates nobody.
                logger.error("Unable to read API key store %s: %s", self.path, type(error).__name__)
                records = []
                self._load_error = True
        self._records = records
        self._file_signature = signature

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": SCHEMA_VERSION, "keys": [asdict(record) for record in self._records]}
        descriptor, temporary_path = tempfile.mkstemp(prefix=".openyugi-api-keys-", dir=str(self.path.parent))
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary_path, stat.S_IRUSR | stat.S_IWUSR)
            os.replace(temporary_path, self.path)
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
        self._file_signature = self._signature()

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        """Reload, then let the caller mutate and save, under in-process and file locks.

        Refuses to write while the file is unreadable so a corrupt store is never
        overwritten with an empty key list.
        """
        with self._lock:
            lock_handle = None
            if fcntl is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                lock_path = self.path.with_name(f".{self.path.name}.lock")
                lock_handle = open(lock_path, "a", encoding="utf-8")  # noqa: SIM115
                fcntl.flock(lock_handle, fcntl.LOCK_EX)
            try:
                self._reload_if_changed()
                if self._load_error:
                    raise ApiKeyStoreUnavailable(
                        f"API key store {self.path} is unreadable; fix or remove it before managing keys."
                    )
                yield
            finally:
                if lock_handle is not None:
                    fcntl.flock(lock_handle, fcntl.LOCK_UN)
                    lock_handle.close()

    # ------------------------------------------------------------- management
    @staticmethod
    def validate_name(name: str) -> str:
        normalized = name.strip() if isinstance(name, str) else ""
        if not normalized:
            raise ValueError("Key name is required.")
        if len(normalized) > MAX_KEY_NAME_LENGTH:
            raise ValueError(f"Key name must be {MAX_KEY_NAME_LENGTH} characters or fewer.")
        if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
            raise ValueError("Key name cannot contain control characters.")
        return normalized

    def create_key(self, name: str, scope: str, expires_in_days: int | None = None, user_id: str | None = None) -> CreatedApiKey:
        """Create a key and return it with its plaintext value (shown once)."""
        normalized_name = self.validate_name(name)
        if scope not in SCOPES:
            raise ValueError(f"Scope must be one of: {', '.join(SCOPES)}.")
        if expires_in_days is not None and (
            not isinstance(expires_in_days, int) or not 1 <= expires_in_days <= MAX_EXPIRY_DAYS
        ):
            raise ValueError(f"Expiry must be between 1 and {MAX_EXPIRY_DAYS} days.")

        with self._write_transaction():
            existing_ids = {record.id for record in self._records}
            key_id = secrets.token_hex(4)
            while key_id in existing_ids:
                key_id = secrets.token_hex(4)
            key = f"{KEY_PREFIX}_{key_id}_{secrets.token_urlsafe(32)}"
            salt = secrets.token_hex(16)
            now = _utcnow()
            record = ApiKeyRecord(
                id=key_id,
                name=normalized_name,
                scope=scope,
                salt=salt,
                hash=_hash_key(salt, key),
                created_at=_iso(now),
                expires_at=_iso(now + timedelta(days=expires_in_days)) if expires_in_days else None,
                user_id=user_id,
            )
            self._records.append(record)
            self._save()
            # History gets the public metadata only: never the key, salt or hash.
            audit.record("api_key", record.id, "create", before=None, after=record.public_dict(),
                         summary=f"Created API key {record.name} ({record.scope})")
        logger.info("Created API key id=%s name=%r scope=%s", record.id, record.name, record.scope)
        return CreatedApiKey(record=record, key=key)

    def list_keys(self, user_id: str | None = None, owner_of_old: str | None = None) -> list[ApiKeyRecord]:
        """All keys, or those of one account (``owner_of_old``: the account that owns keys without one)."""
        with self._lock:
            self._reload_if_changed()
            return [r for r in self._records if user_id is None or (r.user_id or owner_of_old) == user_id]

    def get_key(self, key_id: str) -> ApiKeyRecord | None:
        with self._lock:
            self._reload_if_changed()
            return next((record for record in self._records if record.id == key_id), None)

    def revoke_key(self, key_id: str, user_id: str | None = None, owner_of_old: str | None = None) -> ApiKeyRecord:
        """Revoke a key (only one of ``user_id`` if given); the record is kept (status ``revoked``) for audit purposes."""
        with self._write_transaction():
            record = next((item for item in self._records if item.id == key_id
                           and (user_id is None or (item.user_id or owner_of_old) == user_id)), None)
            if record is None:
                raise KeyError(key_id)
            if not record.revoked_at:
                before = record.public_dict()
                record.revoked_at = _iso(_utcnow())
                self._save()
                audit.record("api_key", record.id, "revoke", before=before, after=record.public_dict(),
                             summary=f"Revoked API key {record.name}")
        logger.info("Revoked API key id=%s name=%r", record.id, record.name)
        return record

    # ------------------------------------------------------------ verification
    @staticmethod
    def parse_key_id(key: str) -> str | None:
        """Extract the public id from a presented key, or None if malformed."""
        if not isinstance(key, str):
            return None
        parts = key.split("_", 2)
        if len(parts) != 3 or parts[0] != KEY_PREFIX or not parts[1] or not parts[2]:
            return None
        return parts[1]

    def verify(self, key: str) -> ApiKeyRecord | None:
        """Return the active record matching ``key``; None if unknown, revoked or expired."""
        key_id = self.parse_key_id(key)
        with self._lock:
            self._reload_if_changed()
            record = next((item for item in self._records if item.id == key_id), None) if key_id else None
            if record is None:
                # Spend comparable work on unknown ids so timing does not reveal valid ids.
                hmac.compare_digest(_hash_key("00" * 16, key or ""), "0" * 64)
                return None
            try:
                matches = hmac.compare_digest(_hash_key(record.salt, key), record.hash or "")
            except (ValueError, TypeError):
                matches = False
            if not matches or record.revoked_at or record.is_expired() or record.scope not in SCOPES:
                return None
            self._touch(record)
            return record

    def _touch(self, record: ApiKeyRecord) -> None:
        now = time.monotonic()
        used_at = _iso(_utcnow())
        record.last_used_at = used_at
        last = self._last_persisted_use.get(record.id)
        if last is not None and now - last < LAST_USED_PERSIST_INTERVAL_SECONDS:
            return
        self._last_persisted_use[record.id] = now
        try:
            # Re-read under the file lock so a concurrent CLI revoke is never overwritten.
            with self._write_transaction():
                current = next((item for item in self._records if item.id == record.id), None)
                if current is not None:
                    current.last_used_at = used_at
                    self._save()
        except (OSError, ApiKeyStoreUnavailable) as error:
            logger.warning("Could not persist API key last-used time: %s", type(error).__name__)


class FailedAttemptLimiter:
    """Block a client after too many failed authentication attempts in a window."""

    def __init__(self, max_failures: int = 10, window_seconds: float = 300.0, max_clients: int = 10_000) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.max_clients = max_clients
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.RLock()

    def _prune(self, client: str, now: float) -> list[float]:
        recent = [moment for moment in self._failures.get(client, []) if now - moment < self.window_seconds]
        if recent:
            self._failures[client] = recent
        else:
            self._failures.pop(client, None)
        return recent

    def retry_after(self, client: str) -> int:
        """Seconds until ``client`` may try again; 0 if not blocked."""
        now = time.monotonic()
        with self._lock:
            recent = self._prune(client, now)
            if len(recent) < self.max_failures:
                return 0
            return max(1, int(self.window_seconds - (now - recent[-self.max_failures])) + 1)

    def begin_attempt(self, client: str) -> int:
        """Count an attempt as failed before it is checked; :meth:`reset` clears it on success.

        Returns the seconds to wait if ``client`` is blocked (then nothing is counted), else 0.
        Checking and counting are one step, so parallel attempts cannot exceed the limit.
        """
        with self._lock:
            retry_after = self.retry_after(client)
            if not retry_after:
                self.record_failure(client)
            return retry_after

    def record_failure(self, client: str) -> None:
        now = time.monotonic()
        with self._lock:
            if client not in self._failures and len(self._failures) >= self.max_clients:
                for stale in list(self._failures):
                    self._prune(stale, now)
                if len(self._failures) >= self.max_clients:
                    self._failures.pop(next(iter(self._failures)))
            self._failures.setdefault(client, []).append(now)

    def reset(self, client: str) -> None:
        with self._lock:
            self._failures.pop(client, None)


api_key_service = ApiKeyService()
api_key_auth_limiter = FailedAttemptLimiter()
login_limiter = FailedAttemptLimiter()
