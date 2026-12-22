"""What one save changed in a collection, small enough to send to every open page.

A page that has the collection at ``previous_revision`` applies the change and
is then at ``revision``. Any other page loads the collection again.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, NamedTuple, Optional

MAX_STACKS = 200  # a larger change is loaded as a whole; that is faster for the page, too


class SavedChange(NamedTuple):
    """The file before (``None``: it was new) and after a save, as ``collection_snapshot``."""

    before: Optional[dict]
    after: dict
    previous_revision: Optional[str] = None
    revision: Optional[str] = None
    correlation_id: Optional[str] = None


def summary(filename: str, saved: SavedChange) -> Dict[str, Any]:
    """The change in the form of ``CollectionChange`` (``src/api/models_app.py``)."""
    before: Mapping[str, Any] = saved.before or {"meta": {}, "entries": {}, "storage": {}}
    after = saved.after
    old, new = before["entries"], after["entries"]
    changed = [{"key": key, **row} for key, row in new.items() if old.get(key) != row]
    removed: List[str] = [key for key in old if key not in new]
    complete = saved.before is not None and len(changed) + len(removed) <= MAX_STACKS
    return {
        "file": filename, "previous_revision": saved.previous_revision, "revision": saved.revision,
        "complete": complete, "changed": changed if complete else [], "removed": removed if complete else [],
        "name": after["meta"].get("name") if before["meta"] != after["meta"] else None,
        "storages": list(after["storage"].values()) if before["storage"] != after["storage"] else None,
        "correlation_id": saved.correlation_id,
    }
