"""``Idempotency-Key``: a change that is sent again is not made again.

When a connection breaks, the client does not know whether its change arrived.
If it sends the change again with the same key, it gets the first answer
(marked ``Idempotency-Replayed: true``) and nothing happens twice. This works
for every change under ``/api/v1``, also after a restart of the server.

* The key counts for the same user or API key, for 24 hours.
* The same key with another request is refused (``idempotency_key_reused``).
* A refused change (4xx) changed nothing, so its key can be used again.
* If the first try ended without a known result (the server stopped or failed
  in the middle), the second one is refused with ``outcome_unknown``.
* An answer that is too large to keep is replaced by ``already_done``.

One small private file per key under ``data/idempotency``; never in a backup.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional
from weakref import WeakValueDictionary

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.auth import PRINCIPAL_STATE_ATTR, READ_METHODS
from src.api.errors import error_body
from src.services.async_utils import io_bound

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
REPLAYED_HEADER = "Idempotency-Replayed"
KEEP_SECONDS = 24 * 3600
CLEAN_EVERY_SECONDS = 3600
MAX_HASHED_BODY = 1024 * 1024  # larger ones (uploads) are compared by type and size
MAX_KEPT_ANSWER = 256 * 1024
KEPT_HEADERS = ("content-type", "etag", "location", "x-openyugi-correlation-id")
# Their answers contain a secret that must not be kept, or belong to the browser's session.
SKIPPED = ("/api/v1/keys", "/api/v1/session")
_KEY = re.compile(r"[\x21-\x7e]{8,128}")


class IdempotencyStore:
    def __init__(self, folder: Path | str = Path("data/idempotency")) -> None:
        self.folder = Path(folder)
        self._cleaned: Optional[float] = None

    def _path(self, name: str) -> Path:
        return self.folder / f"{name}.json"

    def read(self, name: str) -> Optional[Dict[str, Any]]:
        try:
            record = json.loads(self._path(name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except ValueError:  # never half written, so somebody changed it; do not make the change again
            return {"started": time.time(), "request": None}
        return record if time.time() - record["started"] < KEEP_SECONDS else None

    def write(self, name: str, record: Dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._clean()
        descriptor, temporary = tempfile.mkstemp(suffix=".tmp", dir=self.folder)  # only for this user
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(record, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._path(name))
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def forget(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)

    def _clean(self) -> None:
        now = time.time()
        if self._cleaned is not None and now - self._cleaned < CLEAN_EVERY_SECONDS:
            return
        self._cleaned = now
        for path in self.folder.iterdir():
            try:
                if now - path.stat().st_mtime > KEEP_SECONDS:
                    path.unlink()
            except OSError:
                pass  # tried again in an hour


idempotency_store = IdempotencyStore()


def _error(status: int, code: str, detail: str) -> Response:
    return JSONResponse(error_body(status, detail, code), status_code=status)


async def _read(receive: Receive) -> tuple[bytes, Receive]:
    """The whole body, and a ``receive`` that gives it again."""
    parts = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        parts.append(message.get("body", b""))
        if not message.get("more_body", False):
            message = {"type": "http.request", "body": b"".join(parts), "more_body": False}
            break
    waiting = [message]

    async def again() -> Message:
        return waiting.pop() if waiting else await receive()

    return b"".join(parts), again


def _replay(record: Dict[str, Any], request: str) -> Response:
    if record["request"] not in {request, None}:
        return _error(422, "idempotency_key_reused", "This Idempotency-Key was already used for another request")
    answer = record.get("answer")
    if answer is None:
        return _error(409, "outcome_unknown", "The first try ended without a result. Check whether the change was made")
    if answer["body"] is None:
        return _error(409, "already_done", "This change was already made; its answer was too large to keep")
    return Response(base64.b64decode(answer["body"]), status_code=answer["status"],
                    headers={**answer["headers"], REPLAYED_HEADER: "true"})


class IdempotencyMiddleware:
    """Inside the authentication: only requests that may reach the routes get here."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._locks: "WeakValueDictionary[str, asyncio.Lock]" = WeakValueDictionary()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in READ_METHODS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        key = headers.get(HEADER)
        path = scope["path"]
        principal = scope.get("state", {}).get(PRINCIPAL_STATE_ATTR)
        if key is None or principal is None or any(path == skip or path.startswith(f"{skip}/") for skip in SKIPPED):
            await self.app(scope, receive, send)
            return
        if not _KEY.fullmatch(key):
            await _error(400, "invalid_idempotency_key", f"{HEADER} must have 8 to 128 visible characters")(
                scope, receive, send)
            return
        if "transfer-encoding" in headers:
            await _error(411, "length_required", f"A request with {HEADER} needs a Content-Length")(scope, receive, send)
            return

        length = int(headers.get("content-length", "0"))
        what = [scope["method"], path, scope["query_string"].decode("latin-1"), headers.get("content-type", ""),
                headers.get("if-match", ""), str(length)]
        if length <= MAX_HASHED_BODY:
            body, receive = await _read(receive)
            if len(body) < length:
                return  # the client left before everything had arrived
            what[3] = what[3].partition(";")[0]
            what.append(hashlib.sha256(body).hexdigest())
        elif what[3].startswith("multipart/"):
            what[3] = "multipart"  # the boundary is new on every try
        request = hashlib.sha256("\n".join(what).encode()).hexdigest()
        owner = f"{principal.kind}:{principal.key_id or principal.name}"
        name = hashlib.sha256(f"{owner}\n{key}".encode()).hexdigest()

        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:  # the same key at the same time: the second one waits for the answer of the first
            record = await io_bound(idempotency_store.read, name)
            if record is not None:
                await _replay(record, request)(scope, receive, send)
                return
            record = {"started": time.time(), "request": request}
            await io_bound(idempotency_store.write, name, record)
            await self.app(scope, receive, _keeping(name, record, send))


def _keeping(name: str, record: Dict[str, Any], send: Send) -> Send:
    """Pass the answer on and keep it, or free the key if the change was refused."""
    status, headers, body = 0, Headers(), b""
    too_large = False

    async def keep(message: Message) -> None:
        nonlocal status, headers, body, too_large
        if message["type"] == "http.response.start":
            status, headers = message["status"], MutableHeaders(raw=list(message.get("headers", [])))
        elif message["type"] == "http.response.body":
            too_large = too_large or len(body) + len(message.get("body", b"")) > MAX_KEPT_ANSWER
            body = b"" if too_large else body + message.get("body", b"")
            if not message.get("more_body", False):
                await _finish()
        await send(message)

    async def _finish() -> None:
        try:
            if 400 <= status < 500:
                await io_bound(idempotency_store.forget, name)
            elif status < 400:
                kept = {key: headers[key] for key in KEPT_HEADERS if key in headers}
                await io_bound(idempotency_store.write, name, {**record, "answer": {
                    "status": status, "headers": kept,
                    "body": None if too_large else base64.b64encode(body).decode()}})
        except OSError:  # the change is made; a second try will say that the result is unknown
            logger.exception("Could not keep the answer for an %s", HEADER)

    return keep
