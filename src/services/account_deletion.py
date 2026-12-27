"""Deleting an account, recoverably (multi-user; docs/MultiUser.md).

An administrator deletes another account; the last active administrator, the own account and the account taken over
from the single-user version (whose ``data/`` holds the server's data too) cannot be deleted. The steps, each of which
can be done again, are written to a journal first, so that an interrupted deletion is finished at the next start
(``finish_interrupted``) and a repeated one changes nothing:

1. the account is deactivated: every session of it ends at once;
2. optionally, its personal backup is written to ``data/backups/deleted-accounts/``;
3. its API keys and the invitations it made are revoked;
4. its scanner turn is given back and its services stop (its playtest duels end with them);
5. its folder ``data/users/<id>/`` moves, in one rename, to ``data/users/.deleted/<id>-<time>/`` (the quarantine), with
   its account record (``account.json``), so that an administrator can bring it back (``bring_back``) or remove it
   for good (``purge``);
6. the account leaves the list of accounts.

Shared data (card database, pictures, prices) is never touched.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.core import user_scope
from src.core.audit import audit
from src.core.file_locks import lock_across_processes

QUARANTINE = os.path.join(user_scope.USERS_DIR, ".deleted")
JOURNALS = os.path.join(user_scope.USERS_DIR, ".deleting")
EXPORTS = os.path.join(user_scope.DATA_ROOT, "backups", "deleted-accounts")
STEPS = ("deactivated", "exported", "revoked", "stopped", "quarantined", "removed")


class DeletionError(ValueError):
    def __init__(self, message: str, code: str = "refused") -> None:
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _journal_path(user_id: str) -> str:
    return os.path.join(JOURNALS, f"{user_id}.json")


def _read_journal(user_id: str) -> Optional[Dict[str, Any]]:
    try:
        with open(_journal_path(user_id), encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None


def _write_journal(journal: Dict[str, Any]) -> None:
    os.makedirs(JOURNALS, exist_ok=True)
    path = _journal_path(journal["user_id"])
    with open(f"{path}.tmp", "w", encoding="utf-8") as handle:
        json.dump(journal, handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(f"{path}.tmp", path)


def check(user_id: str, by: Optional[str]) -> Any:
    """The account, if it may be deleted by ``by``; raises ``DeletionError`` why not."""
    from src.services.users import user_store

    user = user_store.get(user_id)
    if user is None:
        if _read_journal(user_id):
            return None  # a deletion under way: finishing it is allowed
        raise DeletionError("There is no such account.", "not_found")
    if user.id == by or (by is None and user.id == user_scope.owner_id()):
        raise DeletionError("You cannot delete your own account; another administrator can.", "own_account")
    if user.bootstrap:
        raise DeletionError("The account taken over from the single-user version keeps data/, which holds the server's data as well; "
                            "deactivate it instead.", "taken_over")
    if user.role == "admin" and user.active and len([u for u in user_store.active_admins() if u.id != user.id]) == 0:
        raise DeletionError("This is the last active administrator.", "last_admin")
    return user


def delete(user_id: str, *, by: Optional[str], export_first: bool = False) -> Dict[str, Any]:
    """Delete the account recoverably (see the module). Doing it again finishes it, or changes nothing."""
    with lock_across_processes(_journal_path(user_id)):
        user = check(user_id, by)
        journal = _read_journal(user_id) or {
            "user_id": user_id, "username": user.username, "record": asdict(user), "started": _now(), "by": by,
            "export": export_first, "done": []}
        if user is not None and "record" not in journal:
            journal["record"] = asdict(user)
        _write_journal(journal)
        finished = _finish(journal)
    audit.record("account", f"user/{user_id}", "delete_account", before={"username": journal["username"]},
                 after={"quarantine": finished["quarantine"], "export": finished.get("export")},
                 summary=f"Account {journal['username']} deleted (recoverable)")
    return finished


def _finish(journal: Dict[str, Any]) -> Dict[str, Any]:
    from src.services.api_key_service import api_key_service
    from src.services.invitations import invitations
    from src.services.users import AccountError, user_store
    from src.web import sessions

    user_id, done = journal["user_id"], journal["done"]

    def step(name: str) -> bool:
        return name not in done

    def mark(name: str) -> None:
        done.append(name)
        _write_journal(journal)

    root = user_scope.user_root(user_id)
    if step("deactivated"):
        try:
            user_store.set_active(user_id, False)
        except AccountError as error:
            if error.code != "not_found":
                raise
        sessions.session_store.end_all(None, user_id)
        mark("deactivated")
    if step("exported"):
        if journal.get("export") and os.path.isdir(root):
            from src.services import personal_backup

            os.makedirs(EXPORTS, exist_ok=True)
            target = os.path.join(EXPORTS, f"{user_id}-{journal['started']}.zip")
            personal_backup.export(user_id, journal["username"], target)
            journal["export_path"] = target
        mark("exported")
    if step("revoked"):
        for record in api_key_service.list_keys(user_id):
            if record.status == "active":
                api_key_service.revoke_key(record.key_id, user_id)
        for invitation in invitations.list():
            if invitation.created_by == user_id and invitation.state == "open":
                try:
                    invitations.revoke(invitation.id)
                except Exception:  # used or expired meanwhile
                    pass
        mark("revoked")
    if step("stopped"):
        stop_services(user_id)
        mark("stopped")
    target = journal.get("quarantine") or os.path.join(QUARANTINE, f"{user_id}-{journal['started']}")
    if step("quarantined"):
        os.makedirs(target, exist_ok=True)
        if os.path.isdir(root):
            os.replace(root, os.path.join(target, "data"))
        with open(os.path.join(target, "account.json"), "w", encoding="utf-8") as handle:
            json.dump({k: v for k, v in journal["record"].items()}, handle, indent=1)
        journal["quarantine"] = target
        mark("quarantined")
    if step("removed"):
        try:
            user_store.remove(user_id)
        except AccountError as error:
            if error.code != "not_found":
                raise
        mark("removed")
    os.remove(_journal_path(user_id))
    return {"user_id": user_id, "username": journal["username"], "quarantine": os.path.relpath(target, user_scope.DATA_ROOT),
            "export": os.path.relpath(journal["export_path"], user_scope.DATA_ROOT) if journal.get("export_path") else None}


def stop_services(user_id: str) -> None:
    """Its scanner turn goes back, its services stop and are forgotten."""
    from src.services.personal_backup import _stop_workers

    root = user_scope.user_root(user_id)
    try:
        from src.services import scanning

        scanning.scanner_pool.give_back(user_id)
    except Exception:  # without the scanner (a test, an installation without it)
        pass
    user_scope.forget_root(root, before=_stop_workers)


def finish_interrupted() -> List[str]:
    """At the start: deletions that were cut off are finished."""
    finished = []
    if not os.path.isdir(JOURNALS):
        return finished
    for name in sorted(os.listdir(JOURNALS)):
        if name.endswith(".json"):
            user_id = name[:-5]
            with lock_across_processes(_journal_path(user_id)):
                journal = _read_journal(user_id)
                if journal:
                    _finish(journal)
                    finished.append(user_id)
    return finished


def deleted() -> List[Dict[str, Any]]:
    """The accounts in the quarantine, newest first."""
    found = []
    if os.path.isdir(QUARANTINE):
        for name in sorted(os.listdir(QUARANTINE), reverse=True):
            try:
                with open(os.path.join(QUARANTINE, name, "account.json"), encoding="utf-8") as handle:
                    record = json.load(handle)
            except (OSError, ValueError):
                continue
            found.append({"id": name, "user_id": record.get("id"), "username": record.get("username"), "role": record.get("role"),
                          "deleted": name.rsplit("-", 2)[-2] + "-" + name.rsplit("-", 1)[-1] if name.count("-") >= 2 else ""})
    return found


def _quarantined(entry: str) -> str:
    if not entry or "/" in entry or "\\" in entry or entry.startswith("."):
        raise DeletionError("There is no such deleted account.", "not_found")
    path = os.path.join(QUARANTINE, entry)
    if not os.path.isfile(os.path.join(path, "account.json")):
        raise DeletionError("There is no such deleted account.", "not_found")
    return path


def bring_back(entry: str) -> Dict[str, Any]:
    """The account and its data back from the quarantine, deactivated."""
    from src.services.users import AccountError, user_store

    path = _quarantined(entry)
    with open(os.path.join(path, "account.json"), encoding="utf-8") as handle:
        record = json.load(handle)
    root = user_scope.user_root(record["id"])
    if os.path.exists(root):
        raise DeletionError("The account's folder is in use; it cannot come back over it.", "exists")
    try:
        user = user_store.bring_back(record)
    except AccountError as error:
        raise DeletionError(str(error), error.code) from None
    if os.path.isdir(os.path.join(path, "data")):
        os.replace(os.path.join(path, "data"), root)
    shutil.rmtree(path)
    audit.record("account", f"user/{user.id}", "bring_back_account", before=None, after={"username": user.username},
                 summary=f"Account {user.username} brought back (deactivated)")
    return {"user_id": user.id, "username": user.username}


def purge(entry: str, confirm: str) -> Dict[str, Any]:
    """Remove a deleted account's data for good. ``confirm``: its user name, typed out."""
    path = _quarantined(entry)
    with open(os.path.join(path, "account.json"), encoding="utf-8") as handle:
        record = json.load(handle)
    if confirm != record.get("username"):
        raise DeletionError(f"Type the account's user name to confirm: this removes the data of {record.get('username')} for good.", "confirm")
    shutil.rmtree(path)
    audit.record("account", f"user/{record.get('id')}", "purge_account", before={"username": record.get("username")}, after=None,
                 summary=f"Data of deleted account {record.get('username')} removed for good")
    return {"user_id": record.get("id"), "username": record.get("username")}


__all__ = ["DeletionError", "bring_back", "check", "delete", "deleted", "finish_interrupted", "purge", "stop_services"]
