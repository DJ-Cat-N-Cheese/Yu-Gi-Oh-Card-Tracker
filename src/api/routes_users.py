"""Accounts (multi-user): ``/api/v1/users`` for administrators, ``/api/v1/session/profile`` for everybody's own.

Administrators create accounts, change names, roles and state, reset passwords and end an account's sessions. They
do not see other accounts' data through these routes: only what the account list holds (never a password hash).
The last active administrator can neither lose the role nor be deactivated. Deactivating an account, changing its
role or its password ends its sessions; its keys stop working while it is deactivated.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field

from src.api.auth import Principal, get_principal, public_route, require_scope
from src.api.common import ADMIN, _io_bound, make_router
from src.services import personal_backup
from src.services.api_key_service import FailedAttemptLimiter
from src.services.invitations import InvitationError, invitations
from src.services.users import MAX_DISPLAY_NAME_LENGTH, MAX_PASSWORD_LENGTH, MAX_USERNAME_LENGTH, AccountError, user_store
from src.web import live, sessions

router = make_router("users")
Role = Literal["admin", "user"]


class Account(BaseModel):
    id: str = Field(..., description="Immutable; names the account everywhere")
    username: str
    display_name: str = ""
    email: str = ""
    role: Role
    active: bool
    created_at: str
    last_login_at: str = ""
    password_changed_at: str = ""
    bootstrap: bool = Field(False, description="The account taken over from the single-user installation")
    sessions: int = Field(0, description="Signed-in devices now")


class AccountCreate(BaseModel):
    model_config = {"extra": "forbid"}

    username: str = Field(..., max_length=MAX_USERNAME_LENGTH)
    password: str = Field(..., max_length=MAX_PASSWORD_LENGTH)
    role: Role = "user"
    display_name: str = Field("", max_length=MAX_DISPLAY_NAME_LENGTH)
    email: str = Field("", max_length=320)


class AccountChange(BaseModel):
    model_config = {"extra": "forbid"}

    username: Optional[str] = Field(None, max_length=MAX_USERNAME_LENGTH)
    display_name: Optional[str] = Field(None, max_length=MAX_DISPLAY_NAME_LENGTH)
    email: Optional[str] = Field(None, max_length=320)
    role: Optional[Role] = None
    active: Optional[bool] = None


class PasswordReset(BaseModel):
    model_config = {"extra": "forbid"}

    password: str = Field(..., max_length=MAX_PASSWORD_LENGTH)


class ProfileChange(BaseModel):
    model_config = {"extra": "forbid"}

    display_name: Optional[str] = Field(None, max_length=MAX_DISPLAY_NAME_LENGTH)
    email: Optional[str] = Field(None, max_length=320)


class SessionsEnded(BaseModel):
    ended: int


def _account(user: Any) -> Dict[str, Any]:
    found = user.public()
    found["sessions"] = len(sessions.session_store.list(user.id))
    return found


def _refused(error: AccountError) -> HTTPException:
    code = status.HTTP_404_NOT_FOUND if error.code == "not_found" else status.HTTP_409_CONFLICT if error.code in ("taken", "last_admin", "managed") else status.HTTP_400_BAD_REQUEST
    return HTTPException(code, detail=str(error))


@router.get("/users", response_model=List[Account], dependencies=ADMIN)
async def list_accounts() -> List[Dict[str, Any]]:
    """Every account of the server, the oldest first."""
    return await _io_bound(lambda: [_account(u) for u in user_store.list()])


@router.post("/users", response_model=Account, status_code=201, dependencies=ADMIN)
async def create_account(body: AccountCreate) -> Dict[str, Any]:
    """A new account. It begins with no collections and no decks of its own."""
    try:
        user = await _io_bound(user_store.create, body.username, body.password, body.role, body.display_name, body.email)
    except AccountError as error:
        raise _refused(error) from None
    return await _io_bound(_account, user)


@router.patch("/users/{user_id}", response_model=Account, dependencies=ADMIN)
async def change_account(user_id: str, body: AccountChange, principal: Principal = Depends(get_principal)) -> Dict[str, Any]:
    """Name, display name, email, role, active. The last active administrator stays one."""
    def work() -> Any:
        user = user_store.update(user_id, username=body.username, display_name=body.display_name, email=body.email)
        if body.role is not None:
            user = user_store.set_role(user_id, body.role)
        if body.active is not None:
            user = user_store.set_active(user_id, body.active)
        return user
    try:
        user = await _io_bound(work)
    except AccountError as error:
        raise _refused(error) from None
    live.channel.wake()  # open live channels of an account that changed check again
    return await _io_bound(_account, user)


@router.post("/users/{user_id}/password", response_model=Account, dependencies=ADMIN)
async def reset_password(user_id: str, body: PasswordReset) -> Dict[str, Any]:
    """Set a new password for an account; its devices are signed out."""
    try:
        user = await _io_bound(lambda: user_store.set_password(user_id, body.password, by_admin=True))
    except AccountError as error:
        raise _refused(error) from None
    live.channel.wake()
    return await _io_bound(_account, user)


# ------------------------------------------------------------------ deleting an account (multi-user)
class Deleted(BaseModel):
    user_id: Optional[str] = None
    username: Optional[str] = None
    quarantine: Optional[str] = Field(None, description="Where its data waits, in the data folder, until brought back or removed")
    export: Optional[str] = Field(None, description="Its personal backup, if one was made first")


class DeletedAccount(BaseModel):
    id: str = Field(..., description="The entry in the quarantine")
    user_id: Optional[str] = None
    username: Optional[str] = None
    role: Optional[str] = None
    deleted: str = ""


async def _cancel_work_of(user_id: str) -> None:
    """Work that runs for one account and outlives a request would stop here; there is none yet."""


@router.delete("/users/{user_id}", response_model=Deleted, dependencies=ADMIN)
async def delete_account(user_id: str, confirm: str = Query(..., description="The account's user name, typed out"),
                         export: bool = Query(False, description="Write its personal backup first (data/backups/deleted-accounts/)"),
                         principal: Principal = Depends(get_principal)) -> Dict[str, Any]:
    """Delete an account recoverably: signed out, keys and invitations revoked, its work stopped, its data moved to the
    quarantine. Not the own account, not the last active administrator, not the account taken over from the single-user
    version. Doing it again finishes an interrupted deletion."""
    from src.services import account_deletion

    try:
        user = await _io_bound(account_deletion.check, user_id, principal.user_id)
    except account_deletion.DeletionError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND if error.code == "not_found" else status.HTTP_409_CONFLICT, detail=str(error)) from None
    if user is not None and confirm != user.username:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"Type the account's user name to confirm: this deletes {user.username}")
    await _cancel_work_of(user_id)
    try:
        done = await _io_bound(lambda: account_deletion.delete(user_id, by=principal.user_id, export_first=export))
    except account_deletion.DeletionError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(error)) from None
    live.channel.wake()
    return done


@router.get("/users/deleted", response_model=List[DeletedAccount], dependencies=ADMIN)
async def deleted_accounts() -> List[Dict[str, Any]]:
    """Deleted accounts whose data waits in the quarantine."""
    from src.services import account_deletion

    return await _io_bound(account_deletion.deleted)


@router.post("/users/deleted/{entry}/restore", response_model=Deleted, dependencies=ADMIN)
async def bring_back_account(entry: str) -> Dict[str, Any]:
    """The account and its data back, deactivated: activate it when it may sign in again."""
    from src.services import account_deletion

    try:
        return await _io_bound(account_deletion.bring_back, entry)
    except account_deletion.DeletionError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND if error.code == "not_found" else status.HTTP_409_CONFLICT, detail=str(error)) from None


@router.delete("/users/deleted/{entry}", response_model=Deleted, dependencies=ADMIN)
async def purge_account(entry: str, confirm: str = Query(..., description="The account's user name, typed out")) -> Dict[str, Any]:
    """Remove a deleted account's data for good."""
    from src.services import account_deletion

    try:
        return await _io_bound(account_deletion.purge, entry, confirm)
    except account_deletion.DeletionError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND if error.code == "not_found" else status.HTTP_409_CONFLICT, detail=str(error)) from None


@router.delete("/users/{user_id}/sessions", response_model=SessionsEnded, dependencies=ADMIN)
async def end_sessions(user_id: str) -> Dict[str, Any]:
    """Sign out every device of an account."""
    if await _io_bound(user_store.get, user_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="There is no such account.")
    ended = await _io_bound(lambda: sessions.session_store.end_all(None, user_id))
    live.channel.wake()
    return {"ended": ended}


@router.patch("/session/profile", response_model=Account, dependencies=[Depends(require_scope("write"))])
async def change_profile(body: ProfileChange, principal: Principal = Depends(get_principal)) -> Dict[str, Any]:
    """The own display name and email address."""
    if not principal.user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an account has a profile")
    try:
        user = await _io_bound(lambda: user_store.update(principal.user_id, display_name=body.display_name, email=body.email))
    except AccountError as error:
        raise _refused(error) from None
    return await _io_bound(_account, user)



# ------------------------------------------------------------------ the own account's backup (multi-user)
MAX_UPLOAD = 4 * 1024 ** 3


class BackupPlan(BaseModel):
    account_id: Optional[str] = None
    username: Optional[str] = None
    created_at: Optional[str] = None
    files: int
    bytes: int
    parts: List[str]
    collections: List[str]
    decks: int
    kind: str = Field("full", description="routine (collections and decks) or full")
    replaced: List[str] = Field([], description="After a restore: the personal parts that were replaced")
    saved_before: Optional[str] = Field(None, description="After a restore: the backup of the state before it, in the account's folder")


async def _upload(request: Request) -> str:
    """The request's body in a temporary file (removed by the caller); at most MAX_UPLOAD bytes."""
    import tempfile

    fd, path = tempfile.mkstemp(prefix=".openyugi-personal-", suffix=".zip")
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="The backup is too large")
                out.write(chunk)
    except BaseException:
        os.remove(path)
        raise
    return path


def _who(principal: Principal) -> Any:
    if not principal.user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an account has its own data")
    user = user_store.get(principal.user_id)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Not signed in")
    return user


@router.get("/session/backup", response_class=FileResponse, dependencies=[Depends(require_scope("admin"))],
            responses={200: {"content": {"application/zip": {}}, "description": "The account's own data"}})
async def export_own_data(principal: Principal = Depends(get_principal)) -> Any:
    """The own collections, storages and their pictures, decks, ledger, imports, preferences, values and card scans as one
    file. No shared data, no credentials, no history."""
    import tempfile

    user = await _io_bound(_who, principal)
    fd, path = tempfile.mkstemp(prefix=".openyugi-personal-", suffix=".zip")
    os.close(fd)
    await _io_bound(personal_backup.export, user.id, user.username, path)
    name = f"openyugi-{''.join(c for c in user.username if c.isalnum()) or 'account'}-{datetime.now(timezone.utc):%Y%m%d}.zip"
    return FileResponse(path, media_type="application/zip", filename=name, background=BackgroundTask(os.remove, path))


@router.post("/session/backup/check", response_model=BackupPlan, dependencies=[Depends(require_scope("admin"))],
             openapi_extra={"requestBody": {"required": True, "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
async def check_own_backup(request: Request, principal: Principal = Depends(get_principal)) -> Dict[str, Any]:
    """What restoring this backup would write into the own account. Writes nothing."""
    user = await _io_bound(_who, principal)
    path = await _upload(request)
    try:
        return await _io_bound(personal_backup.check, path, user.id)
    except personal_backup.PersonalBackupError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(error)) from None
    finally:
        os.remove(path)


@router.post("/session/backup/restore", response_model=BackupPlan, dependencies=[Depends(require_scope("admin"))],
             openapi_extra={"requestBody": {"required": True, "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
async def restore_own_backup(request: Request, principal: Principal = Depends(get_principal)) -> Dict[str, Any]:
    """Replace the own personal data with the backup's; the state before is saved in the account's folder first. Never writes
    into another account."""
    user = await _io_bound(_who, principal)
    path = await _upload(request)
    try:
        return await _io_bound(personal_backup.restore, path, user.id, user.username)
    except personal_backup.PersonalBackupError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(error)) from None
    finally:
        os.remove(path)


# ------------------------------------------------------------------ administrators: other accounts' backups (multi-user)
# Named functions of the server's administrators, audited; the normal routes of collections never reach another account.
Parts = Literal["routine", "full"]
PARTS_HELP = "routine: collections with their storages and decks; full: all of the account's own data"


def _target(user_id: str) -> Any:
    user = user_store.get(user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="There is no such account.")
    return user


def _recorded(action: str, user: Any, **details: Any) -> None:
    from src.core.audit import audit

    audit.record("account_backup", f"user/{user.id}", action, before=None, after={"username": user.username, **details},
                 summary=f"Administrator: {action.replace('_', ' ')} of {user.username}")


def _zip_response(path: str, label: str) -> FileResponse:
    name = f"openyugi-{''.join(c for c in label if c.isalnum() or c == '-') or 'account'}-{datetime.now(timezone.utc):%Y%m%d}.zip"
    return FileResponse(path, media_type="application/zip", filename=name, background=BackgroundTask(os.remove, path))


@router.get("/users/backup", response_class=FileResponse, dependencies=ADMIN,
            responses={200: {"content": {"application/zip": {}}, "description": "Every account's personal backup"}})
async def export_every_account(parts: Parts = Query("full", description=PARTS_HELP),
                               with_sign_in: bool = Query(False, description="Also accounts, keys and invitations (hashes only), under sign-in/")) -> Any:
    """Every account's own data, one personal backup each, in one file. Shared data, scanner models and
    caches are never in it."""
    import tempfile

    def work(path: str) -> None:
        accounts = [(user.id, user.username) for user in user_store.list()]
        personal_backup.export_all(accounts, path, parts, with_sign_in)
        from src.core.audit import audit

        audit.record("account_backup", "users", "export_all", before=None, after={"accounts": len(accounts), "parts": parts, "with_sign_in": with_sign_in},
                     summary=f"Administrator: backup of every account ({parts}{', with sign-in' if with_sign_in else ''})")

    fd, path = tempfile.mkstemp(prefix=".openyugi-accounts-", suffix=".zip")
    os.close(fd)
    await _io_bound(work, path)
    return _zip_response(path, "every-account")


@router.get("/users/{user_id}/backup", response_class=FileResponse, dependencies=ADMIN,
            responses={200: {"content": {"application/zip": {}}, "description": "The account's own data"}})
async def export_account(user_id: str, parts: Parts = Query("full", description=PARTS_HELP)) -> Any:
    """One account's personal backup, made by an administrator (audited)."""
    import tempfile

    user = await _io_bound(_target, user_id)
    fd, path = tempfile.mkstemp(prefix=".openyugi-personal-", suffix=".zip")
    os.close(fd)
    await _io_bound(personal_backup.export, user.id, user.username, path, parts)
    await _io_bound(_recorded, "export", user, parts=parts)
    return _zip_response(path, user.username)


@router.post("/users/{user_id}/backup/check", response_model=BackupPlan, dependencies=ADMIN,
             openapi_extra={"requestBody": {"required": True, "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
async def check_account_backup(user_id: str, request: Request) -> Dict[str, Any]:
    """What restoring this backup into the account would write. Writes nothing."""
    user = await _io_bound(_target, user_id)
    path = await _upload(request)
    try:
        return await _io_bound(personal_backup.check, path, user.id)
    except personal_backup.PersonalBackupError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(error)) from None
    finally:
        os.remove(path)


@router.post("/users/{user_id}/backup/restore", response_model=BackupPlan, dependencies=ADMIN,
             openapi_extra={"requestBody": {"required": True, "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
async def restore_account_backup(user_id: str, request: Request,
                                 confirm: str = Query(..., description="The account's user name, typed out: this replaces its data"),
                                 only: Optional[List[str]] = Query(None, description="Just these files or folders of the backup, such as collections/Main.json")) -> Dict[str, Any]:
    """Restore an account's data from its backup (an administrator's recovery, audited). Writes only into that account's
    folder; its state before is saved there first. ``only`` brings back one deleted or damaged collection and leaves the
    rest as it is."""
    user = await _io_bound(_target, user_id)
    if confirm != user.username:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"Type the account's user name to confirm: this replaces data of {user.username}")
    path = await _upload(request)
    try:
        done = await _io_bound(personal_backup.restore, path, user.id, user.username, only)
    except personal_backup.PersonalBackupError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(error)) from None
    finally:
        os.remove(path)
    await _io_bound(_recorded, "restore", user, replaced=done["replaced"], only=only, saved_before=done["saved_before"])
    return done


# ------------------------------------------------------------------ invitations and registration (multi-user)
class InvitationOut(BaseModel):
    id: str
    role: Role
    created_by: str
    created_at: str
    expires_at: str
    note: str = ""
    used_at: str = ""
    used_by: str = ""
    revoked_at: str = ""
    state: Literal["open", "used", "expired", "revoked"]


class InvitationMade(InvitationOut):
    token: str = Field(..., description="Shown once: goes into the link /register?invitation=…")


class InvitationAsk(BaseModel):
    model_config = {"extra": "forbid"}

    role: Role = "user"
    hours: int = Field(72, ge=1, le=30 * 24)
    note: str = Field("", max_length=200)


class RegistrationPolicy(BaseModel):
    model_config = {"extra": "forbid"}

    registration: Literal["invite", "open"] = Field(..., description="invite: accounts by administrators and invitations only")


class RegisterAsk(BaseModel):
    model_config = {"extra": "forbid"}

    invitation: Optional[str] = Field(None, max_length=200, description="The token of the invitation; without one only if registration is open")
    username: str = Field(..., max_length=MAX_USERNAME_LENGTH)
    password: str = Field(..., max_length=MAX_PASSWORD_LENGTH)
    display_name: str = Field("", max_length=MAX_DISPLAY_NAME_LENGTH)
    email: str = Field("", max_length=320)


@router.get("/invitations", response_model=List[InvitationOut], dependencies=ADMIN)
async def list_invitations() -> List[Dict[str, Any]]:
    return await _io_bound(lambda: [i.public() for i in invitations.list()])


@router.post("/invitations", response_model=InvitationMade, status_code=201, dependencies=ADMIN)
async def make_invitation(body: InvitationAsk, principal: Principal = Depends(get_principal)) -> Dict[str, Any]:
    """An invitation for one account; its token is shown once. The role is the invitation's, never the newcomer's choice."""
    try:
        made, token = await _io_bound(invitations.create, principal.user_id or "", body.role, body.hours, body.note)
    except AccountError as error:
        raise _refused(error) from None
    return {**made.public(), "token": token}


@router.delete("/invitations/{invitation_id}", response_model=InvitationOut, dependencies=ADMIN)
async def revoke_invitation(invitation_id: str) -> Dict[str, Any]:
    try:
        return (await _io_bound(invitations.revoke, invitation_id)).public()
    except AccountError as error:
        raise _refused(error) from None


@router.get("/registration", response_model=RegistrationPolicy, dependencies=ADMIN)
async def registration_policy() -> Dict[str, Any]:
    return {"registration": await _io_bound(invitations.mode)}


@router.patch("/registration", response_model=RegistrationPolicy, dependencies=ADMIN)
async def change_registration(body: RegistrationPolicy) -> Dict[str, Any]:
    """Open registration makes standard users only; it is off unless switched on here."""
    return {"registration": await _io_bound(invitations.set_mode, body.registration)}


public_router = APIRouter(prefix="/api/v1", tags=["users"], dependencies=[Depends(public_route)])
registration_limiter = FailedAttemptLimiter(max_failures=10, window_seconds=3600)  # every attempt counts


@public_router.post("/session/register", response_model=Account, status_code=201)
async def register(body: RegisterAsk, request: Request) -> Dict[str, Any]:
    """Make an account with an invitation, or without one if an administrator opened registration. Sign in afterwards."""
    client = request.client.host if request.client else "unknown"
    retry_after = registration_limiter.begin_attempt(client)
    if retry_after:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail=f"Too many attempts. Try again in {retry_after} seconds.",
                            headers={"Retry-After": str(retry_after)})
    # begin_attempt counted it; it is never cleared, so successful registrations count as well
    try:
        user = await _io_bound(invitations.register, body.invitation, body.username, body.password, body.display_name, body.email)
    except InvitationError as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(error)) from None
    except AccountError as error:
        raise _refused(error) from None
    return await _io_bound(_account, user)
