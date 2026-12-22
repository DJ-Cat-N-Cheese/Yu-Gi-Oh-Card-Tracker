"""Nobody sees or changes data that a restored backup has replaced (``src.core.waiting_restore``).

* Every answer names the data it is about in ``X-OpenYuGi-Data``. The web app sends that name with each request; if
  the data was replaced since, the request is refused (``data_replaced``) and the page loads itself anew.
* From the moment a backup waits to be restored, the server refuses everything until it has started again.
* If somebody else replaces the data (``python -m src.cli backup restore``), the server notices it with the next
  request and starts again as well. Edits it had not saved are offered afterwards, as after a crash.
"""

from __future__ import annotations

import logging
import os
from typing import Callable, Optional

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.errors import NOTHING_SAVED, error_body
from src.core import waiting_restore
from src.services.auth_middleware import is_public_path

logger = logging.getLogger(__name__)

HEADER = "X-OpenYuGi-Data"
RESTARTING = "X-OpenYuGi-Restarting"  # the page then waits as for a server that is away
DATA_DIR = "data"


class DataGuard:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.name: Optional[str] = None  # of the data this process works with; None: it does not run as a server
        self.closed = False
        self.replaced = False  # what this process has in memory no longer belongs to the data
        self._restart: Optional[Callable[[], None]] = None

    def start(self) -> None:
        self.name, self.closed, self.replaced = waiting_restore.name_of(DATA_DIR), False, False

    def can_restart(self, restart: Callable[[], None]) -> None:
        """``restart`` ends the server in an orderly way and starts it again. Returns at once."""
        self._restart = restart

    def close(self) -> bool:
        """Refuse everything from now on, and start again. False: somebody has to start OpenYuGi again by hand."""
        self.closed = True
        if self._restart is None:
            logger.error("Please start OpenYuGi again; until then it refuses every request")
            return False
        self._restart()
        return True

    @property
    def restarts(self) -> bool:
        return self._restart is not None

    def look(self) -> None:
        if self.name is None or self.closed or not os.path.isdir(DATA_DIR):
            return
        if waiting_restore.name_of(DATA_DIR) != self.name:
            logger.warning("The data was replaced while OpenYuGi was running, so it starts again")
            self.replaced = True
            self.close()


data_guard = DataGuard()


class DataGuardMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"} or is_public_path(scope["path"]):
            await self.app(scope, receive, send)
            return
        data_guard.look()
        if data_guard.closed:
            await self._refuse(scope, receive, send)
            return
        if scope["type"] == "websocket" or data_guard.name is None:
            await self.app(scope, receive, send)
            return
        name = data_guard.name
        if Headers(scope=scope).get(HEADER, name) != name:
            body = error_body(409, "A backup was restored since this page was loaded. Load it again.", "data_replaced")
            await JSONResponse(body, status_code=409, headers={HEADER: name, **NOTHING_SAVED})(scope, receive, send)
            return

        async def send_named(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[HEADER] = name
            await send(message)

        await self.app(scope, receive, send_named)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await receive()  # websocket.connect
            await send({"type": "websocket.close", "code": 1012, "reason": "OpenYuGi starts again"})
            return
        if data_guard.restarts:
            body, more = error_body(503, "A backup is being restored. OpenYuGi is back in a moment.", "restarting"), {RESTARTING: "true"}
        else:
            body, more = error_body(503, "A backup was restored. Please start OpenYuGi again.", "restart_needed"), {}
        await JSONResponse(body, status_code=503, headers={"Retry-After": "5", **more, **NOTHING_SAVED})(scope, receive, send)
