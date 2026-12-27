"""Invitations to make an account, and the registration policy (multi-user; docs/MultiUser.md).

Public registration is off unless an administrator switches it on (``registration`` in the policy: ``invite``, the
default, or ``open``); an installation that is upgraded keeps it off. An administrator makes an invitation: a random
token shown once (only its SHA-256 is kept, ``data/invitations.json``, 0600), for one account, until it expires or is
revoked. The role of the account comes from the invitation as the server stored it, never from the request, so an
invitation cannot be turned into an administrator's account; open registration makes standard users only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import stat
import threading
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from src.core.audit import audit
from src.core.file_locks import lock_across_processes
from src.services.users import ROLES, AccountError, User, user_store

INVITATIONS_PATH = os.path.join("data", "invitations.json")
POLICY_PATH = os.path.join("data", "registration.json")
MODES = ("invite", "open")
MAX_HOURS = 30 * 24


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Invitation:
    id: str
    token_hash: str
    role: str
    created_by: str
    created_at: str
    expires_at: str
    note: str = ""
    used_at: str = ""
    used_by: str = ""
    revoked_at: str = ""

    @property
    def state(self) -> str:
        if self.revoked_at:
            return "revoked"
        if self.used_at:
            return "used"
        return "expired" if datetime.fromisoformat(self.expires_at) <= _now() else "open"

    def public(self) -> Dict[str, object]:
        found = asdict(self)
        found.pop("token_hash")
        found["state"] = self.state
        return found


class InvitationError(ValueError):
    """The invitation cannot be used; the message is the same whatever the reason, so it tells nothing."""


class Invitations:
    def __init__(self, path: str = INVITATIONS_PATH, policy_path: str = POLICY_PATH) -> None:
        self.path, self.policy_path = path, policy_path
        self._lock = threading.RLock()

    # ----------------------------------------------------------- storage
    def _read(self) -> List[Invitation]:
        try:
            with open(self.path, encoding="utf-8") as handle:
                raw = json.load(handle)
        except FileNotFoundError:
            return []
        return [Invitation(**{k: v for k, v in one.items() if k in Invitation.__dataclass_fields__}) for one in raw.get("invitations", [])]

    def _write(self, invitations: List[Invitation]) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        temporary = f"{self.path}.{secrets.token_hex(4)}.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"schema_version": 1, "invitations": [asdict(i) for i in invitations]}, handle, indent=2)
        os.replace(temporary, self.path)

    # ------------------------------------------------------------ policy
    def mode(self) -> str:
        try:
            with open(self.policy_path, encoding="utf-8") as handle:
                found = json.load(handle).get("registration")
        except (FileNotFoundError, ValueError):
            return "invite"
        return found if found in MODES else "invite"

    def set_mode(self, mode: str) -> str:
        if mode not in MODES:
            raise AccountError(f"Registration: one of {', '.join(MODES)}", "registration")
        before = self.mode()
        with lock_across_processes(self.policy_path):
            os.makedirs(os.path.dirname(self.policy_path) or ".", exist_ok=True)
            with open(self.policy_path + ".tmp", "w", encoding="utf-8") as handle:
                json.dump({"registration": mode}, handle)
            os.replace(self.policy_path + ".tmp", self.policy_path)
        if before != mode:
            audit.record("settings", "registration", "update", before={"registration": before}, after={"registration": mode},
                         summary=f"Registration is {'open to everybody' if mode == 'open' else 'by invitation only'}")
        return mode

    # ------------------------------------------------------- invitations
    def create(self, created_by: str, role: str = "user", hours: int = 72, note: str = "") -> tuple[Invitation, str]:
        if role not in ROLES:
            raise AccountError(f"Unknown role: {role}", "role")
        if not 1 <= int(hours) <= MAX_HOURS:
            raise AccountError(f"An invitation lasts 1 to {MAX_HOURS} hours", "hours")
        token = secrets.token_urlsafe(32)
        invitation = Invitation(id=secrets.token_hex(8), token_hash=_hash(token), role=role, created_by=created_by,
                                created_at=_now().isoformat(timespec="seconds"),
                                expires_at=(_now() + timedelta(hours=int(hours))).isoformat(timespec="seconds"), note=(note or "")[:200])
        with self._lock, lock_across_processes(self.path):
            self._write([*self._read(), invitation])
        audit.record("account", f"invitation/{invitation.id}", "create", before=None, after=invitation.public(),
                     summary=f"Invitation for a{'n administrator' if role == 'admin' else ' user'} account made")
        return invitation, token

    def list(self) -> List[Invitation]:
        with self._lock, lock_across_processes(self.path):
            return sorted(self._read(), key=lambda i: i.created_at, reverse=True)

    def revoke(self, invitation_id: str) -> Invitation:
        with self._lock, lock_across_processes(self.path):
            found = self._read()
            target = next((i for i in found if i.id == invitation_id), None)
            if target is None:
                raise AccountError("There is no such invitation.", None, "not_found")
            if not target.revoked_at and not target.used_at:
                target = replace(target, revoked_at=_now().isoformat(timespec="seconds"))
                self._write([target if i.id == invitation_id else i for i in found])
                audit.record("account", f"invitation/{target.id}", "revoke", before=None, after=target.public(), summary="Invitation revoked")
            return target

    def register(self, token: Optional[str], username: str, password: str, display_name: str = "", email: str = "") -> User:
        """Make the account an invitation or open registration allows. The invitation is used up by the same write that
        checks it, so it never makes two accounts."""
        if not token:
            if self.mode() != "open":
                raise InvitationError("This invitation is not valid.")
            return user_store.create(username, password, role="user", display_name=display_name, email=email)
        digest = _hash(token)
        with self._lock, lock_across_processes(self.path):
            found = self._read()
            target = next((i for i in found if hmac.compare_digest(i.token_hash, digest)), None)
            if target is None or target.state != "open":
                raise InvitationError("This invitation is not valid.")
            user = user_store.create(username, password, role=target.role, display_name=display_name, email=email)
            used = replace(target, used_at=_now().isoformat(timespec="seconds"), used_by=user.id)
            self._write([used if i.id == target.id else i for i in found])
        audit.record("account", f"invitation/{used.id}", "use", before=None, after=used.public(), summary=f"Invitation used by {user.username}")
        return user


invitations = Invitations()
