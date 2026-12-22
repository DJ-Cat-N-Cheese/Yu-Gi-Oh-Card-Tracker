"""Taking back one change: ``POST /api/v1/undo``.

For now only changes of a collection. The operations service adds the ledger and imports with the same request
and answer; its route then replaces this one.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from src.api import common
from src.api.common import make_router
from src.api.errors import ApiError
from src.core.changelog_manager import changelog_manager
from src.core.persistence import SaveConflictError
from src.services.async_utils import io_bound
from src.services.undo_service import UndoError, UndoService

router = make_router("undo")


class UndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str = Field(..., max_length=300, description="`undo_id` from the answer to the change")


class UndoDone(BaseModel):
    undone_operation_id: str
    operation_id: Optional[str]
    summary: str


@router.post("/undo", response_model=UndoDone)
async def undo(request: UndoRequest) -> UndoDone:
    """Take back one change completely, also if others came after it, or nothing (409 with the reason)."""
    name, _, change = request.operation_id.rpartition("#")
    if not change.isdigit():
        raise ApiError(404, "This change is not known here.", "not_found", field="operation_id")
    filename = common.safe_collection_filename(name)
    try:
        done = await io_bound(UndoService.undo_change, common.persistence_manager(), changelog_manager, filename, int(change))
    except (UndoError, SaveConflictError) as exc:
        raise ApiError(409, str(exc), "undo_refused") from exc
    except FileNotFoundError:
        raise ApiError(404, "The collection of this change is gone.", "not_found") from None
    if done is None:
        raise ApiError(404, "This change was undone before, or it is not known here.", "not_found")
    return UndoDone(undone_operation_id=request.operation_id, operation_id=None, summary=done[0].get("description") or "Change undone")
