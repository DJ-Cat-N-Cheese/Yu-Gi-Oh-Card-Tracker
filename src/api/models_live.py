"""Models of the live channel (``/api/v1/live``)."""

from typing import Any, List

from pydantic import BaseModel, Field


class LivePosition(BaseModel):
    """Where the live channel stands. Whoever loads data after this and reads on from here misses nothing."""

    server_id: str = Field(..., description="New with every start of the server; then the numbers begin again")
    seq: int


class LiveEvent(BaseModel):
    seq: int
    topic: str = Field(..., description="`collection:<file>`, `changes`, `jobs`, `scan` or `openings`")
    type: str
    data: Any = Field(..., description="Depends on the topic; see docs/API.md")


class LiveNews(LivePosition):
    resync: bool = Field(..., description="True: events are missing. Load again what you show, then go on from `seq`")
    events: List[LiveEvent]
