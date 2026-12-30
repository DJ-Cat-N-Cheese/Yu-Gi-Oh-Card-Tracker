"""One line per changing request, and per reading one that was slow or failed (``src.core.field_log``).

The page sends ``X-OpenYuGi-Request`` with each request, so that what it says about a press can be followed to here.
"""

from __future__ import annotations

import re
import secrets
import time
from typing import Any, Optional

from starlette.datastructures import Headers
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.auth import READ_METHODS, iter_routes
from src.core import field_log

HEADER = "x-openyugi-request"
ID = re.compile(r"^[A-Za-z0-9]{8,24}$")
SLOW_MS = 1000
REPORTS = "/api/v1/app/reports"  # its lines are its content
SIGN_IN = "/api/v1/session"  # open to anybody, so whatever it refuses is counted
METHODS = READ_METHODS | {"POST", "PUT", "PATCH", "DELETE"}  # any other word is the sender's own


def route_pattern(scope: Scope) -> str:
    """``/api/v1/collections/{name}``, never the address itself."""
    try:
        for route in iter_routes(scope["app"].routes):
            if route.matches(scope)[0] == Match.FULL:
                return getattr(route, "path", "?")
    except Exception:
        pass
    return "?"


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/") or not field_log.active():
            return await self.app(scope, receive, send)
        given = Headers(scope=scope).get(HEADER, "")
        request = {"id": given if ID.match(given) else secrets.token_hex(5)}
        token = field_log.current.set(request)
        started, status, gone = time.monotonic(), None, False

        async def send_noting(message: Message) -> None:
            nonlocal status, gone
            if message["type"] == "http.response.start":
                status = message["status"]
            try:
                await send(message)
            except BaseException:
                gone = True
                raise

        try:
            await self.app(scope, receive, send_noting)
        finally:
            self._line(scope, request, status, (time.monotonic() - started) * 1000, gone)
            field_log.current.reset(token)

    @staticmethod
    def _line(scope: Scope, request: dict, status: Optional[int], ms: float, gone: bool) -> None:
        method = scope["method"].upper()
        if method in READ_METHODS and status is not None and status < 400 and ms < SLOW_MS and not gone:
            return
        pattern: Any = route_pattern(scope)
        method = method if method in METHODS else "?"
        if pattern == REPORTS and status is not None and status < 400:
            return
        if status in (401, 403, 429) or pattern == "?" or pattern == SIGN_IN and status is not None and 400 <= status < 500:  # anybody who reaches the port can send these without end
            field_log.count("refused", method=method, route=pattern, status=status or 500)
            return
        field_log.write("request", capture=request.get("capture"), method=method, route=pattern, status=status or 500, ms=round(ms),
                        code=request.get("code"), gone=gone or None)
