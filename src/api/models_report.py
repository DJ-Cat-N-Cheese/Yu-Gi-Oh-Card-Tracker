"""What the page reports about itself for the logs. Only these kinds and fields; no free text."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

Kind = Literal[
    "change-refused", "change-lost", "change-not-sent", "page-error", "move", "card-open", "card-copies",
    "scan-card", "scan-gate", "scan-full", "scan-missed",
]
TOKEN = r"^[A-Za-z0-9._~-]{1,48}$"  # ids that mean nothing elsewhere; no spaces, no line breaks
MOST = 50
LATEST = 10 ** 14  # milliseconds; a larger time would make the line too long for the log
# A thrown object can call itself anything, so only the names that browsers and this app use are written.
ERRORS = frozenset(("Error TypeError RangeError ReferenceError SyntaxError URIError EvalError AggregateError AbortError "
                    "NotAllowedError NotFoundError NotReadableError OverconstrainedError SecurityError QuotaExceededError "
                    "InvalidStateError DataError NetworkError TimeoutError NotSupportedError InternalError ApiError "
                    "ConnectionError ChunkLoadError other").split())


class ReportEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Kind
    at: int = Field(ge=0, description="`Date.now()` of the device when it happened")
    page: Optional[str] = Field(None, pattern=r"^/[a-z*/-]{0,60}$", description="Pattern of the page's address")
    request: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9]{8,24}$", description="`X-OpenYuGi-Request` it is about")
    route: Optional[str] = Field(None, pattern=r"^/api/v1/[A-Za-z0-9_{}/.-]{0,100}$")
    method: Optional[Literal["GET", "POST", "PUT", "PATCH", "DELETE"]] = None
    status: Optional[int] = Field(None, ge=0, le=999)
    code: Optional[str] = Field(None, pattern=r"^[a-z0-9_]{1,48}$")
    ms: Optional[int] = Field(None, ge=0, le=10 ** 9)
    skipped: Optional[bool] = None
    error: Optional[str] = Field(None, pattern=r"^[A-Za-z]{1,40}$", description="The kind of a browser's error")
    file: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9_-]{1,60}\.js$", description="A file of the web app")
    line: Optional[int] = Field(None, ge=0, le=10 ** 7)
    column: Optional[int] = Field(None, ge=0, le=10 ** 7)
    tab: Optional[Literal["copies", "printings", "text"]] = None
    copies: Optional[Literal["none", "some"]] = None
    age: Optional[int] = Field(None, ge=0, le=10 ** 9, description="Seconds since the collection data was loaded")
    all: Optional[bool] = None
    capture: Optional[str] = Field(None, pattern=TOKEN)
    placement: Optional[str] = Field(None, pattern=TOKEN)
    began: Optional[Literal["moved", "laid", "unsure"]] = None
    shift: Optional[float] = Field(None, ge=0, le=1000)
    match: Optional[float] = Field(None, ge=-1, le=1)
    covered: Optional[float] = Field(None, ge=0, le=1)
    gap: Optional[bool] = None
    reason: Optional[str] = Field(None, pattern=r"^[a-z_]{1,40}$")
    waiting: Optional[int] = Field(None, ge=0, le=1000)

    @field_validator("at")
    @classmethod
    def _whole_line(cls, value: int) -> int:
        return min(value, LATEST)

    @field_validator("error")
    @classmethod
    def _known_name(cls, value: Optional[str]) -> Optional[str]:
        return value if value is None or value in ERRORS else "other"


class ReportBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_id: str = Field(pattern=r"^[A-Za-z0-9]{8,24}$", description="Made anew with every load of the page")
    build: str = Field(pattern=TOKEN, description="The build of the web app that runs in this page")
    browser: Literal["chromium", "webkit", "firefox", "other"]
    system: Literal["ios", "android", "mac", "windows", "linux", "other"]
    sent: Optional[int] = Field(None, ge=0, description="`Date.now()` of the device when this was sent, to set its clock beside the server's")
    dropped: int = Field(0, ge=0, le=10 ** 6, description="Events this page had to leave out")
    events: List[ReportEvent] = Field(min_length=1, max_length=MOST)

    @field_validator("sent")
    @classmethod
    def _whole_line(cls, value: Optional[int]) -> Optional[int]:
        return None if value is None else min(value, LATEST)
