"""One shape for every API error: ``{detail, code, field?, fields?, problems?, current?}``.

``code`` is stable and meant for programs; ``detail`` is text for people (a
list of problems for a request that fails validation, as before). ``field``
names the input that caused the error and ``current`` carries the present state
after a conflict. Routes raise :class:`ApiError` for a specific code; a plain
``HTTPException`` gets the general code of its status. Routes that answer with
an object as ``detail`` keep it, for agents that read it; its ``code``,
``field``, ``fields``, ``problems`` and ``current`` are repeated at the top.
"""

from __future__ import annotations

import errno
import logging
import math
from typing import Any, Dict, List, Optional, Union

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.core import field_log
from src.core.stack_cost import EditError
from src.core.persistence import CollectionBusyError
from src.core.seen import ChangedMeanwhile
from src.services.catalog_edits import NotNoted
from src.services.catalog_overlay import OverlayDamaged, OverlayLost
from src.services.sources import SourceError

logger = logging.getLogger(__name__)

STATUS_CODES = {
    400: "bad_request",
    401: "not_authenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    408: "too_slow",
    409: "conflict",
    411: "length_required",
    412: "revision_changed",
    413: "too_large",
    415: "unsupported_media_type",
    422: "validation_failed",
    429: "too_many_requests",
    500: "internal_error",
    502: "upstream_failed",
    503: "unavailable",
    507: "not_saved",
}
# On an error of the server (5xx): this request changed nothing. It says nothing about an earlier try of the same change.
NOTHING_SAVED = {"X-OpenYuGi-Nothing-Saved": "true"}
_DISK = {errno.ENOSPC: "There is no space left on the disk", errno.EDQUOT: "There is no space left on the disk",
         errno.EROFS: "The disk of the data folder can only be read"}
# Requests to these routes contain passwords, so validation errors must not repeat the input.
SECRET_INPUT_PREFIX = "/api/v1/session"


# Copied from an object in ``detail`` to the top of the answer.
LIFTED = ("code", "field", "fields", "problems", "current")


class ValidationIssue(BaseModel):
    """One problem in a request that failed validation."""

    loc: List[Union[str, int]]
    msg: str
    type: str


class ErrorResponse(BaseModel):
    detail: Union[str, List[ValidationIssue], Dict[str, Any]] = Field(..., description="Text for people")
    code: str = Field(..., description="Stable identifier for programs")
    field: Optional[str] = Field(None, description="The input that caused the error")
    fields: Optional[List[str]] = Field(None, description="The inputs that caused the error, if several")
    problems: Optional[List[str]] = Field(None, description="Each reason as a sentence for people")
    current: Optional[Any] = Field(None, description="The present state, after a conflict")


ERROR_RESPONSES: Dict[Union[int, str], Dict[str, Any]] = {
    "4XX": {"model": ErrorResponse, "description": "The request was refused"},
    "5XX": {"model": ErrorResponse, "description": "The server failed"},
}


class ApiError(HTTPException):
    """An ``HTTPException`` with its own ``code`` and optionally ``field`` and ``current``."""

    def __init__(self, status_code: int, detail: str, code: str, *, field: Optional[str] = None,
                 current: Any = None, headers: Optional[Dict[str, str]] = None) -> None:
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code
        self.field = field
        self.current = current


def _printable(value: Any) -> Any:
    """An answer may repeat what was sent. Half a surrogate pair in it cannot be written as UTF-8, so it becomes "?"; a number that is none becomes null."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, float) and not math.isfinite(value):  # NaN and Infinity cannot be written as JSON
        return None
    if isinstance(value, dict):
        return {_printable(key): _printable(item) for key, item in value.items()}
    return [_printable(item) for item in value] if isinstance(value, list) else value


def error_body(status_code: int, detail: Any, code: Optional[str] = None, *, field: Optional[str] = None,
               current: Any = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {"detail": detail, "code": STATUS_CODES.get(status_code, f"http_{status_code}")}
    if isinstance(detail, dict):
        body.update({key: detail[key] for key in LIFTED if detail.get(key) is not None})
    if code is not None:
        body["code"] = code
    field_log.note(code=body["code"])
    if field is not None:
        body["field"] = field
    if current is not None:
        body["current"] = current
    # An upload sent where JSON is expected is repeated as the bytes it is, and those need not be text.
    return _printable(jsonable_encoder(body, custom_encoder={bytes: lambda value: value.decode("utf-8", "replace")}))


async def _http_error(_request: Request, exc: StarletteHTTPException) -> Response:
    body = error_body(exc.status_code, exc.detail, getattr(exc, "code", None),
                      field=getattr(exc, "field", None), current=getattr(exc, "current", None))
    return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))


async def _disk_error(request: Request, exc: OSError) -> Response:
    """Files are written beside the old ones and take their place at the end, so a full disk changes nothing."""
    if exc.errno not in _DISK or request.method in ("GET", "HEAD", "OPTIONS"):
        raise exc
    logger.error("%s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(error_body(507, _DISK[exc.errno]), status_code=507, headers=NOTHING_SAVED)


async def _no_answer(request: Request, exc: Exception) -> Response:
    """Something has to come from the internet first, for example the card database of a new installation."""
    logger.warning("%s %s: %s", request.method, request.url.path, exc)
    detail = str(exc) if isinstance(exc, SourceError) else "This needs data from the internet, and no usable answer came. Connect the server to the internet and try again."
    return JSONResponse(error_body(503, detail), status_code=503)


async def _validation_error(request: Request, exc: RequestValidationError) -> Response:
    issues = [dict(issue) for issue in exc.errors()]
    if request.url.path.startswith(SECRET_INPUT_PREFIX):
        for issue in issues:
            issue.pop("input", None)
            issue.pop("ctx", None)
    # loc starts with where the value was sent: ("body", "cards", 0, "quantity") -> "cards.0.quantity"
    path = [str(part) for part in issues[0]["loc"][1:]] if issues else []
    return JSONResponse(error_body(422, issues, field=".".join(path) or None), status_code=422)


class UnexpectedErrorMiddleware:
    """Answer an unexpected error with 500 and keep the connection usable.

    A handler for ``Exception`` would run in Starlette's outermost layer, which
    raises the error again after answering. The server then drops the connection
    without a word, and the client's next request on it is lost.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def noting_send(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, noting_send)
        except ClientDisconnect:
            logger.info("%s %s: the client left", scope["method"], scope["path"])
        except Exception:
            if started:  # half an answer cannot be repaired; dropping the connection tells the client
                raise
            logger.exception("%s %s failed", scope["method"], scope["path"])
            await JSONResponse(error_body(500, "Internal server error"), status_code=500)(scope, receive, send)


async def _collection_busy(_request: Request, exc: CollectionBusyError) -> Response:
    return JSONResponse(error_body(503, str(exc)), status_code=503, headers={"Retry-After": "2", **NOTHING_SAVED})


async def _changed_meanwhile(_request: Request, exc: ChangedMeanwhile) -> Response:
    return JSONResponse(error_body(409, str(exc), "revision_changed", current=exc.current), status_code=409)


async def _own_changes_damaged(_request: Request, exc: OverlayDamaged) -> Response:
    return JSONResponse(error_body(409, own_changes_damaged(exc), "own_changes_damaged"), status_code=409)


def own_changes_damaged(exc: Exception) -> str:
    """As the note on the pages Updates and Card catalog says it, which also has the way out."""
    if isinstance(exc, OverlayLost):
        return f"{exc} in data/db/overlay.json. Go to Updates to decide."
    return f"The file with your own catalog changes is damaged. Go to Updates to repair it. (data/db/overlay.json: {exc})"


async def _not_noted(_request: Request, exc: NotNoted) -> Response:
    return JSONResponse(error_body(409, str(exc)), status_code=409)


async def _edit_refused(_request: Request, exc: EditError) -> Response:
    return JSONResponse(error_body(422, str(exc), "validation_failed"), status_code=422)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(EditError, _edit_refused)
    app.add_exception_handler(NotNoted, _not_noted)
    app.add_exception_handler(ChangedMeanwhile, _changed_meanwhile)
    app.add_exception_handler(OverlayDamaged, _own_changes_damaged)
    app.add_exception_handler(CollectionBusyError, _collection_busy)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(OSError, _disk_error)
    app.add_exception_handler(requests.RequestException, _no_answer)
    app.add_exception_handler(SourceError, _no_answer)
