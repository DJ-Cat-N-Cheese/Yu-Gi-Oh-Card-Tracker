"""The ``openyugi_session`` cookie as sent to the browser."""

from __future__ import annotations

import os
from typing import Optional
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.types import Message

from src.web.sessions import LIFETIME

COOKIE_NAME = "openyugi_session"


def cookie_name(connection: HTTPConnection) -> str:
    """Browsers share cookies between the ports of a host. With the port in the name, two OpenYuGi servers
    on one machine do not sign each other out."""
    try:
        port = urlsplit(f"//{connection.headers.get('host', '')}").port
    except ValueError:
        port = None
    return f"{COOKIE_NAME}_{port}" if port else COOKIE_NAME


def session_token(connection: HTTPConnection) -> Optional[str]:
    return connection.cookies.get(cookie_name(connection)) or None


def _secure(connection: HTTPConnection) -> bool:
    """HTTPS, seen directly or reported by a trusted proxy, or set by hand for other proxies."""
    forced = os.environ.get("OPENYUGI_SECURE_COOKIES", "").lower() in {"1", "true", "yes"}
    return forced or connection.url.scheme == "https"


def set_session_cookie(response: Response, connection: HTTPConnection, token: str) -> None:
    response.set_cookie(cookie_name(connection), token, max_age=int(LIFETIME.total_seconds()), path="/",
                        secure=_secure(connection), httponly=True, samesite="strict")


def clear_session_cookie(response: Response, connection: HTTPConnection) -> None:
    response.delete_cookie(cookie_name(connection), path="/", secure=_secure(connection), httponly=True, samesite="strict")


def cookie_header(connection: HTTPConnection, token: str) -> str:
    """The ``Set-Cookie`` value that extends the browser's cookie."""
    response = Response()
    set_session_cookie(response, connection, token)
    return response.headers["set-cookie"]


def sets_session_cookie(message: Message, connection: HTTPConnection) -> bool:
    prefix = f"{cookie_name(connection)}=".encode()
    return any(name.lower() == b"set-cookie" and value.startswith(prefix) for name, value in message["headers"])
