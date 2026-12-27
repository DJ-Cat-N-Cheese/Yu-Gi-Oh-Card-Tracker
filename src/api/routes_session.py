"""Signing in and out, the list of signed-in devices, and the account (``/api/v1/session``).

``/session`` itself works without a session; the authentication middleware
still refuses changes that do not come from the OpenYuGi page. The device list
and the account are only for a signed-in browser: an API key, whatever its
scope, can neither end sessions nor change the password.
"""

from __future__ import annotations

import asyncio
from typing import List

from fastapi import APIRouter, Depends, Request, Response, status

from src.api.auth import PRINCIPAL_STATE_ATTR, Principal, public_route, require_scope
from src.api.common import _io_bound
from src.api.errors import ApiError
from src.api.models_live import LivePosition
from src.api.models_session import (
    AccountChangeRequest, DeviceSession, SessionsEnded, SessionState, SignInRequest,
)
from src.services.auth_service import auth_service
from src.services.users import AccountError, User, user_store, uses_default_password
from src.web import live, sessions
from src.web.session_cookie import clear_session_cookie, session_token, set_session_cookie

FAILED_SIGN_IN_DELAY_SECONDS = 1.0  # makes guessing slower without blocking other requests

public_router = APIRouter(prefix="/api/v1", tags=["session"], dependencies=[Depends(public_route)])


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def _check_password(request: Request, username: str, password: str, *, field: str, wrong: str) -> User:
    correct, retry_after = await _io_bound(sessions.authenticate_with_rate_limit, _client(request), username, password)
    if retry_after:
        raise ApiError(status.HTTP_429_TOO_MANY_REQUESTS,
                       f"Too many failed sign-in attempts. Try again in {retry_after} seconds.",
                       "too_many_attempts", headers={"Retry-After": str(retry_after)})
    if not correct:
        await asyncio.sleep(FAILED_SIGN_IN_DELAY_SECONDS)
        # 403, not 401: a 401 tells the web app that its session has ended.
        raise ApiError(status.HTTP_403_FORBIDDEN, wrong, "wrong_credentials", field=field)
    return correct


async def _signed_in(user: User) -> SessionState:
    return SessionState(signed_in=True, username=user.username, user_id=user.id, display_name=user.display_name or None,
                        email=user.email or None, role=user.role,
                        live=LivePosition(server_id=live.channel.server_id, seq=live.channel.position),
                        default_password=await _io_bound(uses_default_password, user))


async def _start_session(request: Request, response: Response, user_id: str) -> None:
    token = await _io_bound(sessions.session_store.create,
                            sessions.device_label(request.headers.get("user-agent", "")),
                            user_id, session_token(request))
    set_session_cookie(response, request, token)


@public_router.get("/session", response_model=SessionState)
async def get_session(request: Request) -> SessionState:
    """Whether this browser is signed in. Answers 200 either way."""
    principal = getattr(request.state, PRINCIPAL_STATE_ATTR, None)
    if principal is None or principal.kind != "user":
        from src.services.invitations import invitations

        return SessionState(signed_in=False, registration=await _io_bound(invitations.mode))
    user = await _io_bound(user_store.get, principal.user_id or "")
    return SessionState(signed_in=False) if user is None else await _signed_in(user)


@public_router.post("/session", response_model=SessionState)
async def sign_in(body: SignInRequest, request: Request, response: Response) -> SessionState:
    user = await _check_password(request, body.username, body.password, field="password",
                                 wrong="The user name or password is wrong.")
    # Before the session: starting it ends the one this browser held, and the page has no valid one until the answer is
    # there; nothing slow goes in between (as in the original project).
    await _io_bound(user_store.record_login, user.id)
    state = await _signed_in(user)
    await _start_session(request, response, user.id)
    return state


@public_router.delete("/session", response_model=SessionState)
async def sign_out(request: Request, response: Response) -> SessionState:
    """End this browser's session. Also succeeds if it has already ended."""
    principal = getattr(request.state, PRINCIPAL_STATE_ATTR, None)
    if principal is not None and principal.session_id:
        await _io_bound(sessions.session_store.end, principal.session_id)
        live.channel.wake()  # closes its live channels
    clear_session_cookie(response, request)
    return SessionState(signed_in=False)


def browser_session(principal: Principal = Depends(require_scope("write"))) -> Principal:
    if principal.session_id is None or principal.user_id is None:
        raise ApiError(status.HTTP_403_FORBIDDEN, "Only a signed-in browser can do this", "browser_only")
    return principal


# Every account manages its own devices and account; administrators manage the others in /api/v1/users.
router = APIRouter(prefix="/api/v1/session", tags=["session"], dependencies=[Depends(require_scope("write"))])


@router.get("/devices", response_model=List[DeviceSession])
async def list_devices(principal: Principal = Depends(browser_session)) -> List[DeviceSession]:
    return [DeviceSession(id=session.id, device=session.device, created_at=session.created_at,
                          last_used_at=session.last_used_at, current=session.id == principal.session_id)
            for session in await _io_bound(sessions.session_store.list, principal.user_id)]


@router.delete("/devices", response_model=SessionsEnded)
async def sign_out_other_devices(principal: Principal = Depends(browser_session)) -> SessionsEnded:
    """End every session except this one."""
    ended = await _io_bound(sessions.session_store.end_all, principal.session_id, principal.user_id)
    live.channel.wake()
    return SessionsEnded(ended=ended)


@router.delete("/devices/{session_id}", response_model=SessionsEnded)
async def sign_out_device(session_id: str, principal: Principal = Depends(browser_session)) -> SessionsEnded:
    if not await _io_bound(sessions.session_store.end, session_id, principal.user_id):
        raise ApiError(status.HTTP_404_NOT_FOUND, "This device is not signed in", "not_found")
    live.channel.wake()
    return SessionsEnded(ended=1)


@router.put("/account", response_model=SessionState)
async def change_account(body: AccountChangeRequest, request: Request, response: Response,
                         principal: Principal = Depends(browser_session)) -> SessionState:
    """Change the own user name and optionally the password. Every other device of the account is signed out."""
    user = await _io_bound(user_store.get, principal.user_id)
    if user is None:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "Not signed in", "not_authenticated")
    if user.bootstrap and auth_service.credentials_managed():
        raise ApiError(status.HTTP_409_CONFLICT,
                       "The account is set by environment variables on the server and cannot be changed here.",
                       "account_managed")
    await _check_password(request, user.username, body.current_password, field="current_password",
                          wrong="The current password is wrong.")
    try:
        if body.username.strip() != user.username:
            user = await _io_bound(lambda: user_store.update(user.id, username=body.username))
        if body.new_password:
            user = await _io_bound(user_store.set_password, user.id, body.new_password)
    except AccountError as error:
        field = {"username": "username", "password": "new_password"}.get(error.field or "", None)
        raise ApiError(status.HTTP_409_CONFLICT if error.code == "taken" else status.HTTP_400_BAD_REQUEST, str(error),
                       "invalid_password" if field == "new_password" else "invalid_username", field=field) from error
    await _start_session(request, response, user.id)  # the old one ended with the old credentials
    live.channel.wake()
    return await _signed_in(user)
