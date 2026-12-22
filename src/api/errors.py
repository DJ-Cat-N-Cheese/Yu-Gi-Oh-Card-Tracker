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

import logging
from typing import Any, Dict, List, Optional, Union

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

STATUS_CODES = {
    400: "bad_request",
    401: "not_authenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    412: "revision_changed",
    413: "too_large",
    415: "unsupported_media_type",
    422: "validation_failed",
    429: "too_many_requests",
    500: "internal_error",
    502: "upstream_failed",
    503: "unavailable",
}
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


def error_body(status_code: int, detail: Any, code: Optional[str] = None, *, field: Optional[str] = None,
               current: Any = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {"detail": detail, "code": STATUS_CODES.get(status_code, f"http_{status_code}")}
    if isinstance(detail, dict):
        body.update({key: detail[key] for key in LIFTED if detail.get(key) is not None})
    if code is not None:
        body["code"] = code
    if field is not None:
        body["field"] = field
    if current is not None:
        body["current"] = current
    return jsonable_encoder(body)


async def _http_error(_request: Request, exc: StarletteHTTPException) -> Response:
    body = error_body(exc.status_code, exc.detail, getattr(exc, "code", None),
                      field=getattr(exc, "field", None), current=getattr(exc, "current", None))
    return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))


async def _validation_error(request: Request, exc: RequestValidationError) -> Response:
    issues = [dict(issue) for issue in exc.errors()]
    if request.url.path.startswith(SECRET_INPUT_PREFIX):
        for issue in issues:
            issue.pop("input", None)
            issue.pop("ctx", None)
    # loc starts with where the value was sent: ("body", "cards", 0, "quantity") -> "cards.0.quantity"
    path = [str(part) for part in issues[0]["loc"][1:]] if issues else []
    return JSONResponse(error_body(422, issues, field=".".join(path) or None), status_code=422)


async def _unexpected_error(request: Request, exc: Exception) -> Response:
    logger.error("%s %s failed", request.method, request.url.path, exc_info=exc)
    return JSONResponse(error_body(500, "Internal server error"), status_code=500)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unexpected_error)
