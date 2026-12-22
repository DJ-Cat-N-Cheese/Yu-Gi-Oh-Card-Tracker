"""Stopping the server without losing a change.

:class:`RunningRequests` knows every request that is being answered.
:class:`GracefulServer` uses it when the server stops:

* idle connections and live channels are closed at once;
* a request that changes something is finished, however long it takes. The log
  names it while the server waits;
* everything else (reading, and clients that have stopped sending or
  receiving) gets ``GRACE_SECONDS`` and is then cut off. The log names that too.

Only then do the stop steps of the app run (``src.web.app.lifespan``), so they
see every change. A second Ctrl+C still stops the server at once.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import List, Optional

import uvicorn
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.auth import READ_METHODS

logger = logging.getLogger(__name__)

GRACE_SECONDS = 5.0
REPORT_SECONDS = 10.0
POLL_SECONDS = 0.05


@dataclass(eq=False)
class RunningRequest:
    name: str
    changes: bool
    task: Optional["asyncio.Task[object]"]
    started: float = field(default_factory=time.monotonic)
    # Since when it has been waiting for the client to send its request or to take the answer.
    client_since: Optional[float] = None

    def must_finish(self) -> bool:
        """Whether it does work that must not be lost, instead of waiting for a client that is gone."""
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
        entry = RunningRequest(name=f"{method} {scope['path']}", task=asyncio.current_task(),
                               changes=scope["type"] == "http" and method.upper() not in READ_METHODS)
        body_complete = False

        async def receive_noting() -> Message:
            nonlocal body_complete
            if body_complete:  # only waits for the client to leave, beside the work
                return await receive()
            entry.client_since = time.monotonic()
            try:
                message = await receive()
            finally:
                entry.client_since = None
            body_complete = not message.get("more_body", False)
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


class GracefulServer(uvicorn.Server):
    """A uvicorn server that stops as described above. Its own time limit must stay off."""

    def __init__(self, config: uvicorn.Config) -> None:
        if config.timeout_graceful_shutdown is not None:
            raise ValueError("uvicorn's limit would cancel running changes")
        super().__init__(config)

    async def shutdown(self, sockets=None) -> None:
        cutting = asyncio.create_task(self._cut_off_the_rest())
        try:
            await super().shutdown(sockets=sockets)
        finally:
            cutting.cancel()
            for request in running_requests.must_finish():  # only after a second Ctrl+C
                logger.error("Stopped at once; this change was cut off: %s", request)

    async def _cut_off_the_rest(self) -> None:
        await asyncio.sleep(GRACE_SECONDS)
        reported = None
        while waiting := running_requests.must_finish():
            if reported is None or time.monotonic() - reported >= REPORT_SECONDS:
                reported = time.monotonic()
                logger.info("Stopping as soon as these changes are finished: %s", ", ".join(map(str, waiting)))
            await asyncio.sleep(POLL_SECONDS)
        await asyncio.sleep(POLL_SECONDS * 4)  # the last answer is on its way
        for request in running_requests.all():
            logger.warning("Stopping; cut off: %s", request)
            if request.task is not None:
                request.task.cancel()
        for connection in list(self.server_state.connections):
            if connection.transport is not None:
                connection.transport.abort()
