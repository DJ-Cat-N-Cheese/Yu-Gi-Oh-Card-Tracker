"""What all tools of the MCP server share: argument types and the shape of an answer."""

from __future__ import annotations

from typing import Annotated, Any, Dict, List, Optional

from pydantic import Field

from src.mcp.client import Result

COLLECTION = Annotated[str, Field(description="Collection file name, e.g. main.json (see collection_list)")]
CARD_ID = Annotated[int, Field(description="Card (passcode) id from the catalog, e.g. 89631139")]
LANGUAGE = Annotated[str, Field(description="Card database language code", pattern=r"^[a-z]{2}$")]
FOLDER = Annotated[str, Field(description="Deck folder path; 'main' is the root, nested as 'Tournament/2026'")]
REQUEST_ID = Annotated[Optional[str], Field(description="Your own id for this change. Repeating the call with it after a lost "
                                                        "answer never records twice")]
NEW_ID = Annotated[str, Field(min_length=1, max_length=200, description="Your own new id for this one change. Send the same id if you repeat the call "
                              "after a lost answer: then it is not recorded twice. Another change needs another id")]


def given(**values: Any) -> Dict[str, Any]:
    return {k: v for k, v in values.items() if v is not None}


def page(rows: List[Any], name: str, limit: int, offset: int) -> Dict[str, Any]:
    out = {"total": len(rows), name: rows[offset:offset + limit]}
    if offset + limit < len(rows):
        out["next_offset"] = offset + limit
    return out


def changed(result: Result, what: str, /, **details: Any) -> Dict[str, Any]:
    """What a changing tool answers: what it did, everything the server wants the user to know, and how to take it back."""
    data = result.data if isinstance(result.data, dict) else {}
    out: Dict[str, Any] = {"ok": True, "changed": what}
    for name in ("warnings", "replayed"):
        details.setdefault(name, data.get(name) or None)
    explicit = "undo" in details  # then what the answer names belongs to something else, such as an earlier save of the same import
    operation = result.undo_id or (None if explicit else data.get("operation_id") or data.get("undo_id"))
    if operation:
        out["operation_id"] = operation
        details["undo"] = f"undo_apply(operation_id='{operation}') takes all of it back"
    elif not explicit:
        details["undo"] = "no tool for it; the history entry shows what was there before"
    out.update(given(**details))
    if result.correlation_id:
        out["correlation_id"] = result.correlation_id
        out["history"] = f"history_query(correlation_id='{result.correlation_id}') lists the recorded entries"
    return out
