"""What all tools of the MCP server share: argument types and the shape of an answer."""

from __future__ import annotations

import json
from typing import Annotated, Any, Dict, List, Optional

from pydantic import Field

from src.mcp.client import Result

COLLECTION = Annotated[str, Field(description="File name, e.g. main.json")]
CARD_ID = Annotated[int, Field(description="Passcode, e.g. 89631139")]
LANGUAGE = Annotated[str, Field(pattern=r"^[a-z]{2}$")]
FOLDER = Annotated[str, Field(description="'main' is the root; nested: 'Tournament/2026'")]
REQUEST_ID = Optional[str]  # explained once, in the instructions of the server
NEW_ID = Annotated[str, Field(min_length=1, max_length=200)]


def compact(node: Any) -> Any:
    """A JSON schema without what an assistant does not need. Every session reads all of them. What a call may contain
    stays the same and is still checked: an optional field that takes null is described without it, because it can be left out."""
    if isinstance(node, list):
        return [compact(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {name: value for name, value in node.items()
           if name not in ("pattern", "minLength", "maxLength") and not (name == "title" and isinstance(value, str)) and (name, value) != ("additionalProperties", True)}
    if "default" in out and out["default"] is None:
        del out["default"]
        kinds = [kind for kind in out.get("anyOf", ()) if kind != {"type": "null"}]
        if len(kinds) == 1:
            del out["anyOf"]
            out = {**kinds[0], **out}
        elif kinds:
            out["anyOf"] = kinds
    return {name: {field: compact(value) for field, value in out[name].items()} if name in ("properties", "$defs") else compact(out[name])
            for name in out}


def named(name: Any) -> str:
    """A name inside a sentence of ours. In quotes and short, so that it cannot pass for a sentence of its own."""
    text = " ".join(str(name).split())
    return json.dumps(text if len(text) <= 60 else f"{text[:60]}...", ensure_ascii=False)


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
        details.setdefault(name, data.get(name) or (name == "replayed" and result.replayed) or None)
    explicit = "undo" in details  # then what the answer names belongs to something else, such as an earlier save of the same import
    if result.replayed and "previous" in details:  # read just now, so after the change: not what was there before it
        del details["previous"]
        details["undo"] = "the history entry of the first call shows what was there before"
    operation = result.undo_id or (None if explicit else data.get("operation_id") or data.get("undo_id"))
    if operation:
        out["operation_id"] = operation
        details["undo"] = f"undo_apply(operation_id='{operation}') takes all of it back"
    elif not explicit:
        details["undo"] = "none; the history entry shows what was there before"
    out.update(given(**details))
    if result.correlation_id:
        out["correlation_id"] = result.correlation_id
        out["history"] = f"history_query(correlation_id='{result.correlation_id}') lists the recorded entries"
    return out
