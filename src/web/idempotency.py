"""``Idempotency-Key``: a change that is sent again is not made again.

When a connection breaks, the client does not know whether its change arrived.
If it sends the change again with the same key, it gets the first answer
(marked ``Idempotency-Replayed: true``) and nothing happens twice. This works
for every change under ``/api/v1``, also after a restart of the server.

* The key counts for the same user or API key, for 24 hours.
* The same key with another request is refused (``idempotency_key_reused``).
  The whole body counts, however large; only the boundary of a form does not,
  because a browser makes a new one every time.
* A refused change (4xx, and 502, 503 or 507 from a route) changed nothing, so its
  key can be used again. If something was saved before the refusal, the answer
  is ``outcome_unknown`` with the reason.
* If the first try ended without a known result (the server stopped or failed
  in the middle), the second one is refused with ``outcome_unknown``.
* An answer that is too large to keep is replaced by ``already_done``.

An answer with ``Idempotency-Replayed`` (``true`` or ``false``) is the result
for its key. One without it was refused before the key was looked at, so it says
nothing about an earlier try.

The ledger, opened products, import drafts and Undo keep their keys themselves,
together with what they save (``OWN_RECORD``), so nothing here repeats that. What
they answer below 500 is the result; after a 5xx the same key may be sent again,
and they finish the change or repeat its answer. A 5xx with
``X-OpenYuGi-Nothing-Saved`` saved nothing itself.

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
from typing import Any, Dict, List, Optional
from weakref import WeakValueDictionary

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.auth import PRINCIPAL_STATE_ATTR, READ_METHODS
from src.api.errors import NOTHING_SAVED, error_body
from src.core import work_done
from src.services.async_utils import io_bound

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
REPLAYED_HEADER = "Idempotency-Replayed"
KEEP_SECONDS = 24 * 3600
CLEAN_EVERY_SECONDS = 3600
MAX_READ_AHEAD = 1024 * 1024  # larger bodies are hashed while they pass through
MAX_KEPT_ANSWER = 256 * 1024
KEPT_HEADERS = ("content-type", "etag", "location", "x-openyugi-correlation-id", "x-openyugi-undo-id")
# Their answers contain a secret that must not be kept, or belong to the browser's session.
SKIPPED = ("/api/v1/keys", "/api/v1/session")
OWN_RECORD = re.compile(r"/api/v1/(ledger|sealed|openings|imports|purchases|undo|money)(/|$)")
# Below these, but without a record of their own.
NO_OWN_RECORD = re.compile(r"PUT /api/v1/openings/scan-target|POST /api/v1/openings/suggest|DELETE /api/v1/imports/[^/]+"
                           r"|PUT /api/v1/purchases/[^/]+|POST /api/v1/ledger/(repair|missing/accept)")
_KEY = re.compile(r"[\x21-\x7e]{8,128}")
_BOUNDARY = re.compile(r';\s*boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)


def keeps_own_record(method: str, path: str) -> bool:
    return bool(OWN_RECORD.match(path)) and not NO_OWN_RECORD.fullmatch(f"{method} {path}")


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


def _error(status: int, code: str, detail: str, replayed: bool = False) -> Response:
    return JSONResponse(error_body(status, detail, code), status_code=status,
                        headers={REPLAYED_HEADER: "true"} if replayed else None)


class _BodyHash:
    """Hashes a body in pieces. The boundary of a form is left out wherever a piece ends."""

    def __init__(self, content_type: str) -> None:
        self._hash = hashlib.sha256()
        found = _BOUNDARY.search(content_type) if content_type.lower().startswith("multipart/") else None
        self._boundary = (found[1] or found[2]).encode("latin-1") if found else b""
        self._held = b""  # could be the beginning of a boundary

    def add(self, piece: bytes) -> None:
        if self._boundary:
            *whole, last = (self._held + piece).split(self._boundary)
            for part in whole:
                self._hash.update(part + b"\0")
            keep = max(0, len(last) - len(self._boundary) + 1)
            piece, self._held = last[:keep], last[keep:]
        self._hash.update(piece)

    def finish(self) -> str:
        self._hash.update(self._held)
        return self._hash.hexdigest()


async def _read(receive: Receive, body_hash: _BodyHash, keep: bool) -> tuple[Optional[str], bytes]:
    """The hash of the body and, if asked, the body. No hash if the client left before everything had arrived."""
    parts = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return None, b""
        body_hash.add(message.get("body", b""))
        if keep:
            parts.append(message.get("body", b""))
        if not message.get("more_body", False):
            return body_hash.finish(), b"".join(parts)


def _given(body: bytes, receive: Receive) -> Receive:
    """A ``receive`` that starts with a body that was read before."""
    waiting: List[Message] = [{"type": "http.request", "body": body, "more_body": False}]

    async def again() -> Message:
        return waiting.pop() if waiting else await receive()

    return again


def _replay(record: Dict[str, Any], request: str, body: str) -> Response:
    if record["request"] not in {request, None} or record.get("body") not in {body, None}:
        return _error(422, "idempotency_key_reused", "This Idempotency-Key was already used for another request")
    answer = record.get("answer")
    if answer is None:
        return _error(409, "outcome_unknown", "The first try ended without a result. Check whether the change was made",
                      replayed=True)
    if answer["body"] is None:
        return _error(409, "already_done", "This change was already made; its answer was too large to keep",
                      replayed=True)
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
        if keeps_own_record(scope["method"], path):
            async def send_marked(message: Message) -> None:
                if message["type"] == "http.response.start":
                    answered = MutableHeaders(scope=message)
                    if message["status"] < 500:
                        answered[REPLAYED_HEADER] = "true" if work.replayed else "false"
                    elif work.saved:  # a part of it was, so the route cannot say this
                        for name in NOTHING_SAVED:
                            del answered[name]
                await send(message)

            with work_done.watch() as work:
                await self.app(scope, receive, send_marked)
            return
        if not _KEY.fullmatch(key):
            await _error(400, "invalid_idempotency_key", f"{HEADER} must have 8 to 128 visible characters")(
                scope, receive, send)
            return
        if "transfer-encoding" in headers:
            await _error(411, "length_required", f"A request with {HEADER} needs a Content-Length")(scope, receive, send)
            return

        content_type = headers.get("content-type", "")
        # Not ``If-Match``: it says when the change may be made, not what it is. After the first try was saved, the
        # page knows a newer revision, and the same change must still get its first answer.
        what = [scope["method"], path, scope["query_string"].decode("latin-1"), content_type.partition(";")[0]]
        request = hashlib.sha256("\n".join(what).encode()).hexdigest()
        owner = f"{principal.kind}:{principal.key_id or principal.name}"
        name = hashlib.sha256(f"{owner}\n{key}".encode()).hexdigest()
        body_hash = _BodyHash(content_type)
        small = int(headers.get("content-length", "0")) <= MAX_READ_AHEAD
        body: Optional[str] = None
        if small:
            body, content = await _read(receive, body_hash, keep=True)
            if body is None:
                return
            receive = _given(content, receive)

        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:  # the same key at the same time: the second one waits for the answer of the first
            record = await io_bound(idempotency_store.read, name)
            if record is not None:
                if body is None:
                    body, _ = await _read(receive, body_hash, keep=False)
                if body is not None:
                    await _replay(record, request, body)(scope, receive, send)
                return
            change = _Change(name, {"started": time.time(), "request": request, "body": body}, send)
            if small:
                try:
                    await change.begin()
                except OSError:  # without the note a second try could do it twice
                    logger.exception("Could not write down that a change begins")
                    refusal = _error(507, "not_saved", "The data folder cannot be written. Is the disk full?")
                    refusal.headers[REPLAYED_HEADER] = "false"
                    await refusal(scope, receive, send)
                    return
            else:
                receive = change.hashing(receive, body_hash)
            with work_done.watch() as change.work:
                await self.app(scope, receive, change.send)


def _is_refusal(status: int) -> bool:
    """A route answers 502 or 503 on purpose, for a source that is away, and 507 if the disk is full. Any other 5xx may
    have come in the middle."""
    return 400 <= status < 500 or status in (502, 503, 507)


def _reason(body: bytes) -> str:
    try:
        detail = json.loads(body)["detail"]
    except (ValueError, KeyError, TypeError):
        return ""
    return f": {detail.rstrip('.')}" if isinstance(detail, str) else ""


class _Change:
    """One change on its way through the app: writes down that it began, and then how it ended."""

    def __init__(self, name: str, record: Dict[str, Any], send: Send) -> None:
        self._name, self._record, self._send = name, record, send
        self.work = work_done.Work()
        self._start: Message = {}
        self._body = b""
        self._too_large = False

    async def begin(self) -> None:
        await io_bound(idempotency_store.write, self._name, self._record)

    def hashing(self, receive: Receive, body_hash: _BodyHash) -> Receive:
        """Hash the body while the route reads it. With the last piece the change begins; before, nothing is done."""
        async def pass_on() -> Message:
            message = await receive()
            if message["type"] == "http.request" and self._record["body"] is None:
                body_hash.add(message.get("body", b""))
                if not message.get("more_body", False):
                    self._record["body"] = body_hash.finish()
                    await self.begin()
            return message

        return pass_on

    async def send(self, message: Message) -> None:
        """Pass the answer on and keep it, or free the key if the change was refused."""
        if message["type"] == "http.response.start":
            self._start = message
            if self._partly_saved():
                return  # answered once the reason has arrived
            MutableHeaders(scope=message)[REPLAYED_HEADER] = "false"
        elif message["type"] == "http.response.body":
            piece = message.get("body", b"")
            if self._partly_saved():
                self._body += piece
                if not message.get("more_body", False):
                    await self._send_unknown()
                return
            self._too_large = self._too_large or len(self._body) + len(piece) > MAX_KEPT_ANSWER
            self._body = b"" if self._too_large else self._body + piece
            if not message.get("more_body", False):
                await self._finish()
        await self._send(message)

    def _partly_saved(self) -> bool:
        return _is_refusal(self._start.get("status", 0)) and self.work.saved

    async def _send_unknown(self) -> None:
        logger.warning("A change was refused after a part of it was saved")
        await self.begin()  # a large body may not have been read to its end
        answer = _error(409, "outcome_unknown",
                        f"A part of this was saved, then it was refused{_reason(self._body)}. Check what was changed")
        answer.headers[REPLAYED_HEADER] = "false"
        await self._send({"type": "http.response.start", "status": answer.status_code, "headers": answer.raw_headers})
        await self._send({"type": "http.response.body", "body": answer.body})

    async def _finish(self) -> None:
        status, headers = self._start["status"], MutableHeaders(raw=list(self._start.get("headers", [])))
        try:
            if _is_refusal(status):
                await io_bound(idempotency_store.forget, self._name)
            elif status < 400:
                kept = {key: headers[key] for key in KEPT_HEADERS if key in headers}
                await io_bound(idempotency_store.write, self._name, {**self._record, "answer": {
                    "status": status, "headers": kept,
                    "body": None if self._too_large else base64.b64encode(self._body).decode()}})
        except OSError:  # the change is made; a second try will say that the result is unknown
            logger.exception("Could not keep the answer for an %s", HEADER)
