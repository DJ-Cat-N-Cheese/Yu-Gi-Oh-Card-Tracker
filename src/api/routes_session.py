"""Signing in and out, the list of signed-in devices, and the account (``/api/v1/session``).

``/session`` itself works without a session; the authentication middleware
still refuses changes that do not come from the OpenYuGi page. The device list
and the account are only for a signed-in browser: an API key, whatever its
scope, can neither end sessions nor change the password.
"""

from __future__ import annotations

import asyncio
from typing import List, Optional

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field

from src.api.auth import PRINCIPAL_STATE_ATTR, Principal, public_route, require_scope
from src.api.common import _io_bound
from src.api.errors import ApiError
from src.services.auth_service import MAX_PASSWORD_LENGTH, MAX_USERNAME_LENGTH, auth_service
from src.web import sessions
from src.web.session_cookie import clear_session_cookie, set_session_cookie

FAILED_SIGN_IN_DELAY_SECONDS = 1.0  # makes guessing slower without blocking other requests

public_router = APIRouter(prefix="/api/v1", tags=["session"], dependencies=[Depends(public_route)])


class SignInRequest(BaseModel):
    username: str = Field(..., max_length=4 * MAX_USERNAME_LENGTH)
    password: str = Field(..., max_length=8 * MAX_PASSWORD_LENGTH)


class SessionState(BaseModel):
    signed_in: bool
    username: Optional[str] = None


class DeviceSession(BaseModel):
    id: str
    device: str = Field(..., description="Browser and system, e.g. `Safari on iPhone`")
    created_at: str
    last_used_at: str
    current: bool = Field(..., description="The session of this request")


class SessionsEnded(BaseModel):
    ended: int


class AccountChangeRequest(BaseModel):
    current_password: str = Field(..., max_length=8 * MAX_PASSWORD_LENGTH)
    username: str = Field(..., max_length=4 * MAX_USERNAME_LENGTH)
    new_password: Optional[str] = Field(None, max_length=8 * MAX_PASSWORD_LENGTH,
                                        description="Leave out to keep the password")


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def _check_password(request: Request, username: str, password: str, *, field: str, wrong: str) -> None:
    correct, retry_after = await _io_bound(sessions.authenticate_with_rate_limit, _client(request), username, password)
    if retry_after:
        raise ApiError(status.HTTP_429_TOO_MANY_REQUESTS,
                       f"Too many failed sign-in attempts. Try again in {retry_after} seconds.",
                       "too_many_attempts", headers={"Retry-After": str(retry_after)})
    if not correct:
        await asyncio.sleep(FAILED_SIGN_IN_DELAY_SECONDS)
        # 403, not 401: a 401 tells the web app that its session has ended.
        raise ApiError(status.HTTP_403_FORBIDDEN, wrong, "wrong_credentials", field=field)


async def _start_session(request: Request, response: Response) -> None:
    token = await _io_bound(sessions.session_store.create,
                            sessions.device_label(request.headers.get("user-agent", "")),
                            request.cookies.get(sessions.COOKIE_NAME))
    set_session_cookie(response, request, token)


@public_router.get("/session", response_model=SessionState)
async def get_session(request: Request) -> SessionState:
    """Whether this browser is signed in. Answers 200 either way."""
    principal = getattr(request.state, PRINCIPAL_STATE_ATTR, None)
    if principal is None or principal.kind != "user":
        return SessionState(signed_in=False)
    return SessionState(signed_in=True, username=principal.name)


@public_router.post("/session", response_model=SessionState)
async def sign_in(body: SignInRequest, request: Request, response: Response) -> SessionState:
    await _check_password(request, body.username, body.password, field="password",
                          wrong="The user name or password is wrong.")
    await _start_session(request, response)
    return SessionState(signed_in=True, username=auth_service.config_manager.get_auth_username())


@public_router.delete("/session", response_model=SessionState)
async def sign_out(request: Request, response: Response) -> SessionState:
    """End this browser's session. Also succeeds if it has already ended."""
    principal = getattr(request.state, PRINCIPAL_STATE_ATTR, None)
    if principal is not None and principal.session_id:
        await _io_bound(sessions.session_store.end, principal.session_id)
    clear_session_cookie(response, request)
    return SessionState(signed_in=False)


def browser_session(principal: Principal = Depends(require_scope("admin"))) -> Principal:
    if principal.session_id is None:
        raise ApiError(status.HTTP_403_FORBIDDEN, "Only a signed-in browser can do this", "browser_only")
    return principal


router = APIRouter(prefix="/api/v1/session", tags=["session"], dependencies=[Depends(require_scope("admin"))])


@router.get("/devices", response_model=List[DeviceSession])
async def list_devices(principal: Principal = Depends(browser_session)) -> List[DeviceSession]:
    return [DeviceSession(id=session.id, device=session.device, created_at=session.created_at,
                          last_used_at=session.last_used_at, current=session.id == principal.session_id)
            for session in await _io_bound(sessions.session_store.list)]


@router.delete("/devices", response_model=SessionsEnded)
async def sign_out_other_devices(principal: Principal = Depends(browser_session)) -> SessionsEnded:
    """End every session except this one."""
    return SessionsEnded(ended=await _io_bound(sessions.session_store.end_all, principal.session_id))


@router.delete("/devices/{session_id}", response_model=SessionsEnded)
async def sign_out_device(session_id: str, _: Principal = Depends(browser_session)) -> SessionsEnded:
    if not await _io_bound(sessions.session_store.end, session_id):
        raise ApiError(status.HTTP_404_NOT_FOUND, "This device is not signed in", "not_found")
    return SessionsEnded(ended=1)


@router.put("/account", response_model=SessionState)
async def change_account(body: AccountChangeRequest, request: Request, response: Response,
                         _: Principal = Depends(browser_session)) -> SessionState:
    """Change the user name and optionally the password. Every other device is signed out."""
    if auth_service.credentials_managed():
        raise ApiError(status.HTTP_409_CONFLICT,
                       "The account is set by environment variables on the server and cannot be changed here.",
                       "account_managed")
    current_name = auth_service.config_manager.get_auth_username()
    await _check_password(request, current_name, body.current_password, field="current_password",
                          wrong="The current password is wrong.")
    try:
        auth_service.validate_username(body.username)
    except ValueError as error:
        raise ApiError(status.HTTP_400_BAD_REQUEST, str(error), "invalid_username", field="username") from error
    try:
        if body.new_password:
            auth_service.validate_password(body.new_password)
    except ValueError as error:
        raise ApiError(status.HTTP_400_BAD_REQUEST, str(error), "invalid_password", field="new_password") from error
    new_password = body.new_password or ""
    await _io_bound(auth_service.update_credentials, body.current_password, body.username, new_password, new_password)
    await _start_session(request, response)  # the old one ended with the old credentials
    return SessionState(signed_in=True, username=auth_service.config_manager.get_auth_username())
