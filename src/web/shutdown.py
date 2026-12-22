"""Stopping the server without losing a change.

:class:`RunningRequests` knows every request that is being answered.
:class:`src.web.server.GracefulServer` uses it when the server stops:

* idle connections and live channels are closed at once;
* a request that changes something is finished, however long it takes. The log
  names it while the server waits;
* everything else gets ``GRACE_SECONDS`` and is then cut off: reading, clients
  that have stopped sending or receiving, and whoever is still sending without
  being signed in. The log names that too.

Only then do the stop steps of the app run (``src.web.app.lifespan``), so they
see every change. A second Ctrl+C or stop signal ends the server at once; the
log says what is lost.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import List, Optional

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.auth import PRINCIPAL_STATE_ATTR, READ_METHODS

GRACE_SECONDS = 5.0
REPORT_SECONDS = 10.0
POLL_SECONDS = 0.05
SECOND_SIGNAL_AFTER_SECONDS = 0.5


@dataclass(eq=False)
class RunningRequest:
    name: str
    changes: bool
    task: Optional["asyncio.Task[object]"]
    scope: Scope
    started: float = field(default_factory=time.monotonic)
    # Since when it has been waiting for the client to send its request or to take the answer.
    client_since: Optional[float] = None
    body_complete: bool = False

    def must_finish(self) -> bool:
        """Whether it does work that must not be lost, instead of waiting for a client that is gone."""
        if not self.body_complete and PRINCIPAL_STATE_ATTR not in self.scope.get("state", {}):
            return False  # nothing has begun, and a visitor could send for hours
        waiting = self.client_since is not None and time.monotonic() - self.client_since >= GRACE_SECONDS
        return self.changes and not waiting

    def __str__(self) -> str:
        return f"{self.name} ({time.monotonic() - self.started:.0f} s)"


class RunningRequests:
    def __init__(self) -> None:
        self._running: set[RunningRequest] = set()

    def all(self) -> List[RunningRequest]:
        return sorted(self._running, key=lambda request: request.started)

    def must_finish(self) -> List[RunningRequest]:
        return [request for request in self.all() if request.must_finish()]

    async def follow(self, app: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
        method = scope.get("method", "live channel")
        entry = RunningRequest(name=f"{method} {scope['path']}", task=asyncio.current_task(), scope=scope,
                               changes=scope["type"] == "http" and method.upper() not in READ_METHODS)

        async def receive_noting() -> Message:
            if entry.body_complete:  # only waits for the client to leave, beside the work
                return await receive()
            entry.client_since = time.monotonic()
            try:
                message = await receive()
            finally:
                entry.client_since = None
            entry.body_complete = not message.get("more_body", False)
            return message

        async def send_noting(message: Message) -> None:
            entry.client_since = time.monotonic()
            try:
                await send(message)
            finally:
                entry.client_since = None

        self._running.add(entry)
        try:
            await app(scope, receive_noting, send_noting)
        finally:
            self._running.discard(entry)


running_requests = RunningRequests()


class RunningRequestsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            await running_requests.follow(self.app, scope, receive, send)
        else:
            await self.app(scope, receive, send)
