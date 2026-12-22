"""Cross-site protection and security headers.

A browser sends the session cookie by itself, so a request that changes
something must also prove that it comes from the OpenYuGi page:

* it carries ``X-OpenYuGi-Client: web``, which another site can only add after
  a CORS preflight that this server never answers; and
* its ``Origin``, if the browser sends one, is this server's own address or
  listed in ``OPENYUGI_ALLOWED_ORIGINS`` (for a reverse proxy that changes the
  ``Host`` header).

A WebSocket cannot carry the header, so there ``Origin`` is always required
together with a cookie. Requests with an API key do not need any of this: a
browser never sends a key by itself.
"""

from __future__ import annotations

import asyncio
import logging
import os
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.errors import error_body

logger = logging.getLogger(__name__)

CLIENT_HEADER = "x-openyugi-client"
WEB_CLIENT = "web"
ALLOWED_ORIGINS_ENV = "OPENYUGI_ALLOWED_ORIGINS"
ALLOWED_HOSTS_ENV = "OPENYUGI_ALLOWED_HOSTS"
CROSS_SITE_MESSAGE = ("This change did not come from the OpenYuGi page. If OpenYuGi runs behind a reverse proxy, set "
                      f"{ALLOWED_ORIGINS_ENV} to the address you open it with, e.g. https://cards.example.com")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_DEFAULT_PORTS = {"http": 80, "https": 443}

CONTENT_SECURITY_POLICY = "; ".join((
    "default-src 'self'",
    "img-src 'self' data: blob:",
    "media-src 'self' blob:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))
SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def _origin(value: str) -> tuple[str, str, int] | None:
    """``(scheme, host, port)`` of an origin; ``None`` for ``null`` and malformed values."""
    try:
        parts = urlsplit(value.strip())
        port = parts.port or _DEFAULT_PORTS[parts.scheme]
    except (ValueError, KeyError):
        return None
    return (parts.scheme, parts.hostname, port) if parts.hostname else None


def origin_allowed(headers: Headers) -> bool:
    """Whether the request's ``Origin`` is this server's own address or an allowed one."""
    origin = _origin(headers.get("origin", ""))
    if origin is None:
        return False
    allowed = os.environ.get(ALLOWED_ORIGINS_ENV, "").split(",")
    if origin in {_origin(entry) for entry in allowed if entry.strip()}:
        return True
    # Behind a TLS proxy this server sees http, so the scheme is taken from the origin.
    scheme = origin[0]
    return origin == _origin(f"{scheme}://{headers.get('host', '')}")


def log_refused_origin(headers: Headers) -> None:
    """Tell the owner which setting is missing. The values come from outside, so they are shortened and quoted."""
    if is_web_client(headers) and "origin" in headers:
        logger.warning("Refused a change from the page at %.200r, because this server is %.200r. If both are yours, "
                       "set %s to the address of the page.", headers["origin"], headers.get("host", ""),
                       ALLOWED_ORIGINS_ENV)


def host_allowed(headers: Headers) -> bool:
    """Without ``OPENYUGI_ALLOWED_HOSTS`` every name works. This machine's own always does, so nobody is locked out."""
    allowed = {name.strip().lower().strip("[]") for name in os.environ.get(ALLOWED_HOSTS_ENV, "").split(",")} - {""}
    if not allowed:
        return True
    try:
        host = urlsplit(f"//{headers.get('host', '')}").hostname
    except ValueError:
        return False
    return host in allowed | _LOCAL_HOSTS


async def refuse_host(scope: Scope, receive: Receive, send: Send) -> None:
    if scope["type"] == "websocket":
        await receive()  # websocket.connect
        await send({"type": "websocket.close", "code": 1008, "reason": "Host not allowed"})
        return
    body = error_body(400, f"OpenYuGi does not answer under this name. {ALLOWED_HOSTS_ENV} lists the names that work.",
                      "host_not_allowed")
    await JSONResponse(body, status_code=400)(scope, receive, send)


def is_web_client(headers: Headers) -> bool:
    return headers.get(CLIENT_HEADER, "").strip().lower() == WEB_CLIENT


def is_same_site_change(headers: Headers) -> bool:
    """Whether a cookie-authenticated change comes from the OpenYuGi page."""
    return is_web_client(headers) and ("origin" not in headers or origin_allowed(headers))


async def receive_small_body(headers: Headers, receive: Receive, limit: int, seconds: float) -> Receive | None:
    """Read the request's body, at most ``limit`` bytes, and return a ``receive`` that replays it.

    ``None`` if it is larger; the rest is then never read into memory. Raises ``TimeoutError`` if it is
    not there after ``seconds``, however busily the client sends.
    """
    try:
        if int(headers.get("content-length", "0")) > limit:
            return None
    except ValueError:
        return None
    deadline = asyncio.get_running_loop().time() + seconds
    body = b""
    while True:
        message = await asyncio.wait_for(receive(), deadline - asyncio.get_running_loop().time())
        if message["type"] != "http.request":
            break  # the client left; the app gets to know it
        body += message.get("body", b"")
        if len(body) > limit:
            return None
        if not message.get("more_body", False):
            message = {"type": "http.request", "body": body, "more_body": False}
            break
    waiting = [message]

    async def replay() -> Message:
        return waiting.pop() if waiting else await receive()

    return replay


class SecurityHeadersMiddleware:
    """Add :data:`SECURITY_HEADERS` to every HTTP response that does not set them itself."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)
