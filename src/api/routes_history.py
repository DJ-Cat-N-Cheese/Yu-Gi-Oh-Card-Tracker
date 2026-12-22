"""Audit history routes (``/api/v1/history``); see docs/History.md."""

from typing import Any, Dict, Optional

from fastapi import HTTPException, Query, status

from src.api.common import _io_bound, make_router
from src.api.models_history import HistoryStatus
from src.core.audit import audit

router = make_router("history")


@router.get("/history", response_model=Dict[str, Any])
async def list_history(
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    actor: Optional[str] = None,
    source: Optional[str] = Query(None, description="Channel or subsystem: ui, api, mcp, import, scan, system"),
    via: Optional[str] = Query(None, description="Request channel when a batch set the source (e.g. mcp)"),
    action: Optional[str] = None,
    since: Optional[str] = Query(None, description="Inclusive ISO date or date-time (UTC if no offset)"),
    until: Optional[str] = Query(None, description="Inclusive ISO date or date-time (UTC if no offset)"),
    q: Optional[str] = Query(None, description="Case-insensitive text search over the whole entry"),
    correlation_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    with_total: bool = Query(False, description="Count every match (slower on large logs)"),
) -> Dict[str, Any]:
    """Newest-first audit history with filters and offset pagination.

    ``total`` is ``null`` when the scan stopped after the page; use
    ``has_more`` for paging or ``with_total=true`` for an exact count.
    """
    try:
        return await _io_bound(
            audit.query,
            entity_type=entity_type,
            entity_id=entity_id,
            actor=actor,
            source=source,
            via=via,
            action=action,
            since=since,
            until=until,
            text=q,
            correlation_id=correlation_id,
            limit=limit,
            offset=offset,
            with_total=with_total,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid filter: {exc}") from exc


@router.get("/history/status", response_model=HistoryStatus)
async def history_status() -> Any:
    """Health of the audit log: entries waiting to be written and recent failures."""
    return await _io_bound(audit.status)


@router.get("/history/{entry_id}/full", response_model=Dict[str, Any])
async def get_history_entry_full(entry_id: str) -> Dict[str, Any]:
    """The complete before/after of a bulk or delete entry (stored compressed)."""
    entry = await _io_bound(audit.get, entry_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="History entry not found")
    try:
        full = await _io_bound(audit.load_blob, entry)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Full change could not be read: {exc}") from exc
    if full is None:
        return {"before": entry.get("before"), "after": entry.get("after")}
    return full


@router.get("/history/{entry_id}", response_model=Dict[str, Any])
async def get_history_entry(entry_id: str) -> Dict[str, Any]:
    entry = await _io_bound(audit.get, entry_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="History entry not found")
    return entry
