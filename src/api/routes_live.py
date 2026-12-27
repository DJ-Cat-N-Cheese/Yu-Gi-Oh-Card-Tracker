"""The live channel: a WebSocket, and the same as a request that waits for whoever cannot use one."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import suppress
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, Query, WebSocket
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocketDisconnect

from src.api.auth import PRINCIPAL_STATE_ATTR, SCOPE_MARKER, Principal, get_principal
from src.api.common import _io_bound, make_router
from src.api.errors import ApiError
from src.api.models_live import LiveNews, LivePosition
from src.services import auth_middleware
from src.web import live

BEAT_SECONDS = 20.0
POLL_SECONDS = 25.0
HELLO_SECONDS = 10.0
SEND_SECONDS = 20.0
MAX_CHANNELS = 200
MAX_TOPICS = 20
MAX_TOPIC_LENGTH = 300
MAX_MESSAGE_CHARS = 16 * 1024
NOT_SIGNED_IN, BAD_MESSAGE, TOO_MANY = 1008, 1003, 1013

router = make_router("live")
socket_router = APIRouter(prefix="/api/v1")
_open_channels = 0


class Subscription(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subscribe: List[str] = Field(..., min_length=1, max_length=MAX_TOPICS)
    resume: Optional[LivePosition] = None


def live_reader(connection: HTTPConnection) -> Principal:
    """The middleware lets nobody in without a session of this page or a key; every key may read."""
    return getattr(connection.state, PRINCIPAL_STATE_ATTR)


setattr(live_reader, SCOPE_MARKER, "read")


class _Closed(Exception):
    def __init__(self, code: int, reason: str) -> None:
        self.code, self.reason = code, reason


class _Reader:
    """One open channel. ``_listen`` takes what the page sends, ``_tell`` sends what is new."""

    def __init__(self, socket: WebSocket, principal: Principal) -> None:
        self._socket = socket
        self._principal = principal
        self._topics: List[str] = []
        self._seq = 0

    async def run(self) -> None:
        await self._hello()
        tasks = [asyncio.create_task(self._listen()), asyncio.create_task(self._tell())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _subscription(self) -> Subscription:
        text = await self._socket.receive_text()
        try:
            if len(text) > MAX_MESSAGE_CHARS:
                raise ValueError("too long")
            wanted = Subscription.model_validate_json(text)
        except (ValidationError, ValueError):
            raise _Closed(BAD_MESSAGE, 'Send {"subscribe": [topics], "resume": {"server_id", "seq"}}') from None
        if any(not 0 < len(topic) <= MAX_TOPIC_LENGTH for topic in wanted.subscribe):
            raise _Closed(BAD_MESSAGE, "Topic too long")
        return wanted

    async def _hello(self) -> None:
        try:
            wanted = await asyncio.wait_for(self._subscription(), HELLO_SECONDS)
        except asyncio.TimeoutError:
            raise _Closed(BAD_MESSAGE, "Nothing was subscribed") from None
        self._topics = wanted.subscribe
        self._seq = live.channel.position
        resume = wanted.resume
        known = resume is None
        if resume and resume.server_id == live.channel.server_id:
            missed, _ = live.channel.read(resume.seq, ())
            if missed is not None:
                known, self._seq = True, resume.seq
        await self._send_own("ready" if known else "resync")

    async def _send_own(self, type: str) -> None:
        await self._send(live.message(self._seq, "live", type, {"server_id": live.channel.server_id}))

    async def _send(self, text: str) -> None:
        # A client that takes nothing keeps its place in the list, but not this connection.
        await asyncio.wait_for(self._socket.send_text(text), SEND_SECONDS)

    async def _listen(self) -> None:
        while True:
            self._topics = (await self._subscription()).subscribe

    async def _tell(self) -> None:
        while True:
            await live.channel.wait(self._seq, BEAT_SECONDS)
            if live.channel.stopped:
                raise _Closed(1012, "The server stops")
            if not await _io_bound(auth_middleware.still_signed_in, self._principal):
                raise _Closed(NOT_SIGNED_IN, "Not authenticated")
            before = self._seq
            events, self._seq = live.channel.read(before, self._topics, self._principal.user_id)
            if events is None:
                await self._send_own("resync")
            elif self._seq == before:
                await self._send_own("beat")
            for event in events or ():
                await self._send(event.text)


@socket_router.websocket("/live")
async def live_channel(socket: WebSocket, principal: Principal = Depends(live_reader)) -> None:
    """What changes, as it happens. The page says what it wants to hear about, and where it stopped."""
    global _open_channels
    if _open_channels >= MAX_CHANNELS:
        await socket.close(TOO_MANY, "Too many live channels")
        return
    _open_channels += 1
    try:
        await socket.accept()
        await _Reader(socket, principal).run()
    except _Closed as closed:
        with suppress(RuntimeError, WebSocketDisconnect):  # it may have left by itself
            await socket.close(closed.code, closed.reason)
    except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError, KeyError):
        pass  # the page has gone, or takes nothing any more, or sent bytes instead of text
    finally:
        _open_channels -= 1


@router.get("/live/poll", response_model=LiveNews)
async def poll_live(
    after: int = Query(..., ge=0, description="The `seq` of the last answer, or of `GET /session`"),
    server_id: str = Query(..., max_length=64),
    topics: List[str] = Query(..., min_length=1, max_length=MAX_TOPICS),
    principal: Principal = Depends(get_principal),
) -> Any:
    """The same events as the WebSocket. Answers as soon as there is one, or empty after 25 seconds."""
    until = time.monotonic() + POLL_SECONDS
    events: Optional[List[live.Event]] = None
    now = live.channel.position
    while server_id == live.channel.server_id:
        events, now = live.channel.read(after, topics, principal.user_id)
        left = until - time.monotonic()
        if events is None or events or left <= 0 or live.channel.stopped:
            break
        after = now
        await live.channel.wait(after, left)
        if not await _io_bound(auth_middleware.still_signed_in, principal):
            raise ApiError(401, "Not authenticated", "not_authenticated")
    return {"server_id": live.channel.server_id, "seq": now, "resync": events is None,
            "events": [json.loads(event.text) for event in events or ()]}
