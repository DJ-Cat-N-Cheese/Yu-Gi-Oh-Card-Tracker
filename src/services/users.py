"""The accounts of this server (``data/users.json``, mode 0600, never in a personal backup).

Every account has an immutable random id: folders, sessions, API keys and history name an account by it, never by its
user name, which can change. Passwords are stored as Werkzeug scrypt hashes, as the single account of the original
project was. The account that the original project kept in ``config.json`` becomes the first administrator
(``bootstrap``); if ``OPENYUGI_ADMIN_USERNAME`` / ``OPENYUGI_ADMIN_PASSWORD_HASH`` are set, they still set its name
and password, as before.

Roles: ``admin`` (server settings, accounts, shared data) and ``user`` (own data only). The last active administrator
can neither be deactivated nor lose the role.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import stat
import threading
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from werkzeug.security import check_password_hash, generate_password_hash

from src.core.audit import audit
from src.core import user_scope
from src.core.file_locks import lock_across_processes

logger = logging.getLogger(__name__)

USERS_PATH = os.path.join("data", "users.json")
SCHEMA_VERSION = 1
ROLES = ("admin", "user")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
MAX_USERNAME_LENGTH = 64
MAX_DISPLAY_NAME_LENGTH = 80
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,63}$")
# Checked when a user name is unknown, so that the answer takes as long as for a known one.
_DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(16), method="scrypt")


class AccountError(ValueError):
    """A change that cannot be made; ``field`` names the input it is about."""

    def __init__(self, message: str, field: str | None = None, code: str = "invalid") -> None:
        super().__init__(message)
        self.field, self.code = field, code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _moment() -> str:
    """Unique even twice in one second, so that every move of ``sessions_after`` changes the revision."""
    return f"{datetime.now(timezone.utc).isoformat(timespec='microseconds')}-{secrets.token_hex(4)}"


@dataclass(frozen=True)
class User:
    id: str
    username: str
    role: str
    password_hash: str
    created_at: str
    active: bool = True
    display_name: str = ""
    email: str = ""
    last_login_at: str = ""
    password_changed_at: str = ""
    bootstrap: bool = False  # the original project's single account
    # Sessions made before this time no longer count: moved on by a deactivation, a role change and a new password, so
    # that undoing such a change (reactivating) never brings old sessions back.
    sessions_after: str = ""

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def public(self) -> Dict[str, object]:
        """What the API may show: everything but the hash."""
        found = asdict(self)
        found.pop("password_hash")
        return found


def validate_username(username: object) -> str:
    name = username.strip() if isinstance(username, str) else ""
    if not name:
        raise AccountError("A user name is needed.", "username")
    if len(name) > MAX_USERNAME_LENGTH:
        raise AccountError(f"The user name may have at most {MAX_USERNAME_LENGTH} characters.", "username")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise AccountError("The user name cannot contain control characters.", "username")
    return name


def validate_password(password: object) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise AccountError(f"The password needs at least {MIN_PASSWORD_LENGTH} characters.", "password")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise AccountError(f"The password may have at most {MAX_PASSWORD_LENGTH} characters.", "password")
    return password


def _clean_display_name(value: object) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if len(name) > MAX_DISPLAY_NAME_LENGTH or any(ord(c) < 32 for c in name):
        raise AccountError(f"The display name may have at most {MAX_DISPLAY_NAME_LENGTH} characters.", "display_name")
    return name


def _clean_email(value: object) -> str:
    email = value.strip() if isinstance(value, str) else ""
    if email and not EMAIL.match(email):
        raise AccountError("This is not an email address.", "email")
    return email


class UserStore:
    """The accounts, kept in memory between requests and read again when the file changes."""

    def __init__(self, path: str = USERS_PATH, bootstrap: Optional[Callable[[], tuple[str, str]]] = None) -> None:
        self.path = path
        self._bootstrap = bootstrap  # () -> (user name, password hash) of the original project's account
        self._lock = threading.RLock()
        self._users: Dict[str, User] = {}
        self._signature: Optional[tuple[int, int]] = None

    # --------------------------------------------------------------- storage
    def _file_signature(self) -> Optional[tuple[int, int]]:
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size

    def _load(self) -> None:
        signature = self._file_signature()
        if signature is not None and signature == self._signature:
            return
        if signature is None:
            self._users, self._signature = {}, None
            self._create_bootstrap()
            return
        with open(self.path, encoding="utf-8") as handle:
            raw = json.load(handle)
        fields = User.__dataclass_fields__
        self._users = {u["id"]: User(**{k: v for k, v in u.items() if k in fields}) for u in raw.get("users", [])}
        self._signature = signature

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        temporary = f"{self.path}.{secrets.token_hex(4)}.tmp"
        body = {"schema_version": SCHEMA_VERSION, "users": [asdict(u) for u in sorted(self._users.values(), key=lambda u: u.created_at)]}
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(body, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)
        self._signature = self._file_signature()

    def _create_bootstrap(self) -> None:
        """The first start: the original project's account becomes the first administrator."""
        if self._bootstrap is None:
            return
        username, password_hash = self._bootstrap()
        user = User(id=secrets.token_hex(16), username=username, role="admin", password_hash=password_hash,
                    created_at=_now(), bootstrap=True)
        self._users = {user.id: user}
        self._save()
        audit.record("account", f"user/{user.id}", "create", before=None, after=_audited(user),
                     summary=f"Account {username} (administrator) taken over from the single-user installation")

    def _write(self, before: Optional[User], after: Optional[User], action: str, summary: str) -> None:
        if after is None and before is not None:
            self._users.pop(before.id, None)
        elif after is not None:
            self._users[after.id] = after
        self._save()
        audit.record("account", f"user/{(after or before).id}", action, before=_audited(before), after=_audited(after),
                     summary=summary)

    # ---------------------------------------------------------------- reading
    def list(self) -> List[User]:
        with self._lock, lock_across_processes(self.path):
            self._load()
            return sorted(self._users.values(), key=lambda u: u.created_at)

    def get(self, user_id: str) -> Optional[User]:
        # Asked with every request and every piece of live news: while the file is unchanged, no lock across processes
        # (it is written whole, by rename: a reader sees the old file or the new one).
        with self._lock:
            if self._signature is not None and self._file_signature() == self._signature:
                return self._effective(self._users.get(user_id))
        with self._lock, lock_across_processes(self.path):
            self._load()
            return self._effective(self._users.get(user_id))

    def by_username(self, username: str) -> Optional[User]:
        wanted = (username or "").strip().casefold()
        with self._lock, lock_across_processes(self.path):
            self._load()
            for user in self._users.values():
                effective = self._effective(user)
                if effective and effective.username.casefold() == wanted:
                    return effective
        return None

    def _effective(self, user: Optional[User]) -> Optional[User]:
        """The bootstrap account with name and password from the environment, where they are set."""
        if user is None or not user.bootstrap:
            return user
        name, password_hash = os.environ.get("OPENYUGI_ADMIN_USERNAME"), os.environ.get("OPENYUGI_ADMIN_PASSWORD_HASH")
        if name or password_hash:
            return replace(user, username=name or user.username, password_hash=password_hash or user.password_hash)
        return user

    def authenticate(self, username: str, password: str) -> Optional[User]:
        """The active account with this name and password; ``None`` otherwise (as slow either way)."""
        user = self.by_username(username) if isinstance(username, str) else None
        try:
            matches = check_password_hash(user.password_hash if user else _DUMMY_HASH, password if isinstance(password, str) else "")
        except (TypeError, ValueError):
            matches = False
        return user if user is not None and matches and user.active else None

    def revision(self, user_id: str) -> str:
        """Changes with the account's name, password and state: sessions made before end."""
        user = self.get(user_id)
        if user is None:
            return "gone"
        payload = f"{user.id}\0{user.username}\0{user.password_hash}\0{user.active}\0{user.role}\0{user.sessions_after}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def active_admins(self) -> List[User]:
        return [u for u in self.list() if u.role == "admin" and u.active]

    # ---------------------------------------------------------------- changes
    def create(self, username: str, password: str, role: str = "user", display_name: str = "", email: str = "") -> User:
        name = validate_username(username)
        validate_password(password)
        if role not in ROLES:
            raise AccountError(f"Unknown role: {role}", "role")
        user = User(id=secrets.token_hex(16), username=name, role=role, password_hash=generate_password_hash(password, method="scrypt"),
                    created_at=_now(), display_name=_clean_display_name(display_name), email=_clean_email(email), password_changed_at=_now())
        with self._lock, lock_across_processes(self.path):
            self._load()
            if any(self._effective(u).username.casefold() == name.casefold() for u in self._users.values()):
                raise AccountError("This user name is taken.", "username", "taken")
            self._write(None, user, "create", f"Account {name} created ({role})")
        return user

    def update(self, user_id: str, *, username: Optional[str] = None, display_name: Optional[str] = None,
               email: Optional[str] = None) -> User:
        with self._lock, lock_across_processes(self.path):
            self._load()
            before = self._require(user_id)
            changes: Dict[str, object] = {}
            if username is not None:
                name = validate_username(username)
                if before.bootstrap and os.environ.get("OPENYUGI_ADMIN_USERNAME"):
                    raise AccountError("The server's environment sets this user name.", "username", "managed")
                if any(u.id != user_id and self._effective(u).username.casefold() == name.casefold() for u in self._users.values()):
                    raise AccountError("This user name is taken.", "username", "taken")
                changes["username"] = name
            if display_name is not None:
                changes["display_name"] = _clean_display_name(display_name)
            if email is not None:
                changes["email"] = _clean_email(email)
            after = replace(before, **changes)
            if after != before:
                self._write(before, after, "update", f"Account {after.username} changed")
            return after

    def set_password(self, user_id: str, password: str, *, by_admin: bool = False) -> User:
        validate_password(password)
        with self._lock, lock_across_processes(self.path):
            self._load()
            before = self._require(user_id)
            if before.bootstrap and os.environ.get("OPENYUGI_ADMIN_PASSWORD_HASH"):
                raise AccountError("The server's environment sets this password.", "password", "managed")
            after = replace(before, password_hash=generate_password_hash(password, method="scrypt"), password_changed_at=_now(),
                            sessions_after=_moment())
            self._write(before, after, "password_reset" if by_admin else "password", f"Password of {after.username} "
                        + ("reset by an administrator" if by_admin else "changed"))
            return after

    def set_role(self, user_id: str, role: str) -> User:
        if role not in ROLES:
            raise AccountError(f"Unknown role: {role}", "role")
        with self._lock, lock_across_processes(self.path):
            self._load()
            before = self._require(user_id)
            if before.role == "admin" and role != "admin":
                self._keep_an_admin(user_id)
            after = replace(before, role=role, sessions_after=_moment()) if role != before.role else before
            if after != before:
                self._write(before, after, "role", f"{after.username} is now {'an administrator' if role == 'admin' else 'a user'}")
            return after

    def set_active(self, user_id: str, active: bool) -> User:
        with self._lock, lock_across_processes(self.path):
            self._load()
            before = self._require(user_id)
            if before.active and not active and before.role == "admin":
                self._keep_an_admin(user_id)
            after = replace(before, active=bool(active), sessions_after=_moment() if not active else before.sessions_after)
            if after != before:
                self._write(before, after, "activate" if active else "deactivate",
                            f"Account {after.username} {'activated' if active else 'deactivated'}")
            return after

    def remove(self, user_id: str) -> Optional[User]:
        """Take the account out of the list (deletion, src/services/account_deletion.py); its record is returned to be
        kept in the quarantine. ``None``: it was not there (a deletion that is finished again)."""
        with self._lock, lock_across_processes(self.path):
            self._load()
            before = self._users.get(user_id)
            if before is None:
                return None
            if before.bootstrap:
                raise AccountError("The taken-over account keeps data/, which holds the server's data as well: deactivate it instead.",
                                   None, "taken_over")
            if before.role == "admin" and before.active:
                self._keep_an_admin(user_id)
            self._write(before, None, "delete", f"Account {before.username} deleted")
            return before

    def bring_back(self, record: Dict[str, Any]) -> User:
        """An account taken out by a deletion, back in the list: deactivated, so that an administrator decides when it
        may sign in again. Its old sessions never count again."""
        fields = User.__dataclass_fields__
        user = replace(User(**{k: v for k, v in record.items() if k in fields}), active=False, sessions_after=_moment())
        with self._lock, lock_across_processes(self.path):
            self._load()
            if user.id in self._users:
                raise AccountError("This account is there already.", None, "exists")
            if any(u.username.casefold() == user.username.casefold() for u in self._users.values()):
                raise AccountError(f"Another account is called {user.username} now; rename it first.", "username", "taken")
            self._write(None, user, "restore", f"Account {user.username} brought back")
            return user

    def record_login(self, user_id: str) -> None:
        """When the account signed in last. Not in the history: it is no change of data."""
        with self._lock, lock_across_processes(self.path):
            self._load()
            user = self._users.get(user_id)
            if user is not None:
                self._users[user_id] = replace(user, last_login_at=_now())
                self._save()

    def _require(self, user_id: str) -> User:
        user = self._users.get(user_id)
        if user is None:
            raise AccountError("There is no such account.", None, "not_found")
        return user

    def _keep_an_admin(self, user_id: str) -> None:
        others = [u for u in self._users.values() if u.id != user_id and u.role == "admin" and u.active]
        if not others:
            raise AccountError("This is the last active administrator; make another account an administrator first.",
                               "role", "last_admin")


SCOPE_ORDER = ("suggest", "read", "write", "admin")  # as api_key_service.SCOPES


def highest_scope(role: Optional[str]) -> str:
    """How strong a session of this role is over the account's own data: complete for every role. What only
    administrators of the server may do is decided by the role (``src/api/auth.py``, ``SERVER_ADMIN_PREFIXES``)."""
    return "admin"


def capped_scope(scope: str, role: Optional[str]) -> str:
    """A key's scope, never more than its owner's role allows (an administrator who became a user keeps no admin key)."""
    top = SCOPE_ORDER.index(highest_scope(role))
    return SCOPE_ORDER[min(SCOPE_ORDER.index(scope), top)] if scope in SCOPE_ORDER else "suggest"


_DEFAULT_CHECKED: Dict[str, bool] = {}  # by password hash: scrypt is slow, and the answer only changes with the hash


def uses_default_password(user: User) -> bool:
    """Whether anybody who knows OpenYuGi knows this password (the taken-over account of a new installation)."""
    if not user.bootstrap or os.environ.get("OPENYUGI_ADMIN_PASSWORD_HASH"):
        return False
    known = _DEFAULT_CHECKED.get(user.password_hash)
    if known is None:
        try:
            known = check_password_hash(user.password_hash, "admin")
        except (TypeError, ValueError):
            known = False
        _DEFAULT_CHECKED.clear()  # one hash at a time is enough
        _DEFAULT_CHECKED[user.password_hash] = known
    return known


def owner_of_old_keys(store: "UserStore") -> Optional[str]:
    """The account that keys and sessions of the single-user version belong to: the one taken over from it."""
    return next((u.id for u in store.list() if u.bootstrap), None)


def _audited(user: Optional[User]) -> Optional[Dict[str, object]]:
    """An account as the history keeps it: never the password hash."""
    if user is None:
        return None
    found = user.public()
    found["password_changed_at"] = user.password_changed_at
    found.pop("last_login_at", None)
    return found


def _from_config() -> tuple[str, str]:
    """Name and password hash of the single-user version's account (``config.json``; tests replace the manager)."""
    from src.services.auth_service import auth_service

    config = auth_service.config_manager.config
    return config.get("auth_username") or "admin", config.get("auth_password_hash") or ""


user_store = UserStore(bootstrap=_from_config)

_owner_cache: Dict[str, str] = {}  # users file -> id of its taken-over account (never changes once made)


def _owner() -> Optional[str]:
    """Reads only, never makes the first account: without an account list the installation is still a single-user one,
    whose data is in data/ (``user_scope.DATA_ROOT``) all the same."""
    path = os.path.abspath(user_store.path)
    if not os.path.exists(path):
        return None
    found = _owner_cache.get(path)
    if found is None:
        found = owner_of_old_keys(user_store)
        if found:
            _owner_cache[path] = found
    return found


user_scope.set_owner_lookup(_owner)


def account_ids() -> List[str]:
    """The active accounts, the taken-over one first: what a job for every account goes through."""
    found = [u for u in user_store.list() if u.active]
    return [u.id for u in sorted(found, key=lambda u: (not u.bootstrap, u.created_at))]


def each_account():
    """``for user_id in each_account():`` runs the loop body in the context of every active account in turn (their own
    data, ``src/core/user_scope.py``). Without an account list: once, for the single-user installation."""
    from src.core.actor_context import Actor, acting_as

    ids = account_ids() if os.path.exists(user_store.path) else [None]
    for user_id in ids or [None]:
        with acting_as(Actor(kind="system", name="system", source="system", user_id=user_id)):
            yield user_id
