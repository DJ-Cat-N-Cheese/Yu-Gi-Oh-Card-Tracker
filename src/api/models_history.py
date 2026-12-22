"""Request and response models of the history routes."""

from typing import Any, Dict, Optional

from pydantic import BaseModel, Field


class HistoryStatus(BaseModel):
    healthy: bool
    pending: int = Field(..., description="Entries waiting to be written")
    failures: int
    last_error: Optional[str] = None
    last_failure_at: Optional[str] = None
    oldest_pending_at: Optional[str] = None
    storage: Dict[str, Any] = Field(..., description="Disk space used by the history")
