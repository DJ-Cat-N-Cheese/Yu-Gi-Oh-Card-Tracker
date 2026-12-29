"""Browser sessions: who is signed in, on which device, until when.

The browser holds a random 256-bit token in the ``openyugi_session`` cookie
(HttpOnly, SameSite=Strict). ``data/sessions.json`` (mode 0600, never in a
backup) holds only its SHA-256, so reading the file does not let anyone sign in.
A session belongs to one account (its immutable id) and remembers the state of that account it was made with
(``UserStore.revision``: name, password, role, active); it ends when that changes. Sessions of the single-user
version have no account and end at the upgrade: everybody signs in once more.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import stat
import tempfile
import threading
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from src.services.api_key_service import login_limiter
from src.services.users import User, user_store

logger = logging.getLogger(__name__)

SESSIONS_PATH = Path("data/sessions.json")
SCHEMA_VERSION = 2  # 2: a session has its account (user_id); an older version ignores the field
LEGACY_LIFETIME = timedelta(days=90)
LIFETIME = timedelta(days=365)
# Use extends a session. The file is written, and the cookie sent again, at most this often.
RENEW_INTERVAL = timedelta(hours=1)
MAX_SESSIONS = 100


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Session:
    id: str  # public: names the session in lists, cannot be used to sign in
    token_hash: str
    revision: str
    device: str
    created_at: str
    last_used_at: str
    expires_at: str = ""  # earlier versions used 90 days from last use
    user_id: str = ""  # the account; empty for sessions of the single-user version, which no longer count

    def expired(self, now: datetime) -> bool:
        elapsed = now - datetime.fromisoformat(self.last_used_at)
        if not self.expires_at:
            return elapsed >= LEGACY_LIFETIME
        return elapsed >= LIFETIME or now >= datetime.fromisoformat(self.expires_at)


class SessionStore:
    """Sessions in one private JSON file, kept in memory between requests."""

    def __init__(self, path: Path | str = SESSIONS_PATH, revision: Callable[[str], str] = user_store.revision,
                 now: Callable[[], datetime] = _utcnow) -> None:
        self.path = Path(path)
        self._revision = revision
        self._now = now
        self._lock = threading.RLock()
        self._sessions: dict[str, Session] = {}  # by token hash
        self._signature: tuple[int, int] | None = None

    # ----------------------------------------------------------------- storage
    def _file_signature(self) -> tuple[int, int] | None:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size

    def _reload_if_changed(self) -> None:
        signature = self._file_signature()
        if signature == self._signature:
            return
        sessions: dict[str, Session] = {}
        if signature is not None:
            try:
                for raw in json.loads(self.path.read_text(encoding="utf-8"))["sessions"]:
                    session = Session(**{name: str(raw[name]) for name in Session.__dataclass_fields__ if name in raw})
                    for stamp in (session.last_used_at, session.expires_at or session.last_used_at):
                        if datetime.fromisoformat(stamp).tzinfo is None:
                            raise ValueError("Missing time zone in session date")
                    sessions[session.token_hash] = session
            except (OSError, ValueError, TypeError, KeyError) as error:
                # Nobody stays signed in; the next sign-in writes a new file.
                logger.error("Unable to read sessions from %s: %s", self.path, type(error).__name__)
                sessions = {}
        self._sessions, self._signature = sessions, signature

    def _save(self) -> None:
        now = self._now()
        live = [s for s in self._sessions.values() if self._counts(s, now)]
        live = sorted(live, key=lambda s: s.last_used_at)[-MAX_SESSIONS:]
        self._sessions = {s.token_hash: s for s in live}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".openyugi-sessions-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"schema_version": SCHEMA_VERSION, "sessions": [asdict(s) for s in live]}, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)
        self._signature = self._file_signature()

    def _counts(self, session: Session, now: datetime) -> bool:
        return bool(session.user_id) and session.revision == self._revision(session.user_id) and not session.expired(now)

    # ---------------------------------------------------------------- sessions
    def create(self, device: str, user_id: str, replacing: str | None = None) -> str:
        """Start a session and return its token, the only time it exists here.

        ``replacing`` is the token the browser held before; that session ends.
        """
        token = secrets.token_urlsafe(32)
        now = self._now()
        stamp = now.isoformat(timespec="seconds")
        with self._lock:
            self._reload_if_changed()
            if replacing:
                self._sessions.pop(_hash_token(replacing), None)
            digest = _hash_token(token)
            self._sessions[digest] = Session(id=secrets.token_hex(8), token_hash=digest, revision=self._revision(user_id),
                                             device=device, created_at=stamp, last_used_at=stamp,
                                             expires_at=(now + LIFETIME).isoformat(timespec="seconds"), user_id=user_id)
            self._save()
        return token

    def verify(self, token: str, *, renew: bool = True) -> tuple[Session, bool] | None:
        """The live session of ``token`` and whether its cookie should be sent again."""
        with self._lock:
            self._reload_if_changed()
            session = self._sessions.get(_hash_token(token))
            now = self._now()
            if session is None or not self._counts(session, now):
                return None
            if not renew or (session.expires_at and now - datetime.fromisoformat(session.last_used_at) < RENEW_INTERVAL):
                return session, False
            session = replace(session, last_used_at=now.isoformat(timespec="seconds"),
                              expires_at=(now + LIFETIME).isoformat(timespec="seconds"))
            self._sessions[session.token_hash] = session
            try:
                self._save()
            except OSError as error:
                logger.warning("Could not save the last use of a session: %s", type(error).__name__)
            return session, True

    def list(self, user_id: str | None = None) -> list[Session]:
        """Live sessions (of one account, or all), most recently used first."""
        with self._lock:
            self._reload_if_changed()
            now = self._now()
            live = [s for s in self._sessions.values() if self._counts(s, now) and (user_id is None or s.user_id == user_id)]
        return sorted(live, key=lambda s: s.last_used_at, reverse=True)

    def is_live(self, session_id: str) -> bool:
        """Whether the session still counts. Does not extend it. Looks at that one session only: every open live channel
        asks this with each piece of news, and each session's account would otherwise be looked up."""
        with self._lock:
            self._reload_if_changed()
            found = next((session for session in self._sessions.values() if session.id == session_id), None)
            return found is not None and self._counts(found, self._now())

    def end(self, session_id: str, user_id: str | None = None) -> bool:
        """End one session (only of ``user_id`` if given); ``False`` if there is none with this id."""
        return self._end(lambda session: session.id == session_id and (user_id is None or session.user_id == user_id)) > 0

    def end_all(self, keep: str | None = None, user_id: str | None = None) -> int:
        """End every session of ``user_id`` (or of everybody) except the one with the id ``keep``."""
        return self._end(lambda session: session.id != keep and (user_id is None or session.user_id == user_id))

    def _end(self, matches: Callable[[Session], bool]) -> int:
        """End the live sessions that match; returns how many. Sessions that no longer count go as well, uncounted."""
        with self._lock:
            self._reload_if_changed()
            now = self._now()
            gone = [digest for digest, session in self._sessions.items() if matches(session)]
            ended = sum(1 for digest in gone if self._counts(self._sessions[digest], now))
            for digest in gone:
                del self._sessions[digest]
            if gone:
                self._save()
            return ended


session_store = SessionStore()


def authenticate_with_rate_limit(client: str, username: str, password: str) -> tuple[User | None, int]:
    """Check credentials unless ``client`` has failed too often.

    Returns ``(account or None, retry_after_seconds)``. ``retry_after_seconds`` is
    non-zero only when the attempt was refused without checking the credentials.
    An attempt counts before the slow password check starts, so many attempts
    sent at once cannot slip past the limit; success clears the count.
    """
    retry_after = login_limiter.begin_attempt(client)
    if retry_after:
        return None, retry_after
    user = user_store.authenticate(username, password)
    if not user:  # anything but an account is a failure, and never clears the count
        return None, 0
    login_limiter.reset(client)
    return user, 0


_BROWSERS = (("Edg", "Edge"), ("OPR/", "Opera"), ("SamsungBrowser", "Samsung Internet"), ("Firefox", "Firefox"),
             ("FxiOS", "Firefox"), ("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari"))
_SYSTEMS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
            ("CrOS", "ChromeOS"), ("Mac OS X", "Mac"), ("Linux", "Linux"))


def device_label(user_agent: str) -> str:
    """A short name for the list of signed-in devices, e.g. ``Safari on iPhone``."""
    def first(names: tuple[tuple[str, str], ...]) -> str | None:
        return next((label for part, label in names if part in user_agent), None)

    browser, system = first(_BROWSERS), first(_SYSTEMS)
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or "Unknown device"
