"""The ``openyugi_session`` cookie as sent to the browser."""

from __future__ import annotations

import os

from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.types import Message

from src.web.sessions import COOKIE_NAME, LIFETIME


def _secure(connection: HTTPConnection) -> bool:
    """HTTPS, seen directly or reported by a trusted proxy, or set by hand for other proxies."""
    forced = os.environ.get("OPENYUGI_SECURE_COOKIES", "").lower() in {"1", "true", "yes"}
    return forced or connection.url.scheme == "https"


def set_session_cookie(response: Response, connection: HTTPConnection, token: str) -> None:
    response.set_cookie(COOKIE_NAME, token, max_age=int(LIFETIME.total_seconds()), path="/",
                        secure=_secure(connection), httponly=True, samesite="strict")


def clear_session_cookie(response: Response, connection: HTTPConnection) -> None:
    response.delete_cookie(COOKIE_NAME, path="/", secure=_secure(connection), httponly=True, samesite="strict")


def cookie_header(connection: HTTPConnection, token: str) -> str:
    """The ``Set-Cookie`` value that extends the browser's cookie."""
    response = Response()
    set_session_cookie(response, connection, token)
    return response.headers["set-cookie"]


def sets_session_cookie(message: Message) -> bool:
    prefix = f"{COOKIE_NAME}=".encode()
    return any(name.lower() == b"set-cookie" and value.startswith(prefix) for name, value in message["headers"])
