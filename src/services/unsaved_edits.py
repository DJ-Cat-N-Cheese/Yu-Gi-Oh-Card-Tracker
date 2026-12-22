"""Edits that could not be saved before the app stopped (for example a full disk).

They are kept in a recovery file next to the collection
(``<collection file>.<time>.unsaved``) with the state they were based on, and
offered at the next start. Restoring is an ordinary save on top of that state,
so changes made to the collection since are merged, or raise a conflict. No UI
code here.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, List

from src.core.models import Collection
from src.core.persistence import sanitize_collection_filename
from src.services.undo_service import save_and_log

logger = logging.getLogger(__name__)

SUFFIX = ".unsaved"


def keep(persistence: Any, collection: Collection, filename: str) -> str:
    """Write the recovery file for an unsaved collection; returns its name."""
    filename = sanitize_collection_filename(filename)
    name = f"{filename}.{time.time_ns()}{SUFFIX}"
    document = {"collection": filename, "kept_at": time.time(), "base": collection._base_snapshot,
                "content": collection.model_dump(mode="json")}
    persistence._atomic_write_text(os.path.join(persistence.data_dir, name), lambda f: json.dump(document, f))
    logger.warning("The edits of %s could not be saved; kept in %s", filename, name)
    return name


def _path(persistence: Any, name: str) -> str:
    if os.path.basename(name) != name or not name.endswith(SUFFIX):
        raise ValueError("Not a recovery file")
    return os.path.join(persistence.data_dir, name)


def _read(persistence: Any, name: str) -> Dict[str, Any]:
    with open(_path(persistence, name), encoding="utf-8") as f:
        return json.load(f)


def waiting(persistence: Any) -> List[Dict[str, Any]]:
    """The kept edits, oldest first: ``{"name", "collection", "kept_at"}``."""
    if not os.path.isdir(persistence.data_dir):
        return []
    found = []
    for name in os.listdir(persistence.data_dir):
        if name.endswith(SUFFIX):
            try:
                document = _read(persistence, name)
                found.append({"name": name, "collection": document["collection"], "kept_at": document["kept_at"]})
            except (OSError, ValueError, KeyError, TypeError) as error:
                logger.error("Cannot read the recovery file %s: %s", name, error)
    return sorted(found, key=lambda item: item["kept_at"])


def restore(persistence: Any, manager: Any, name: str, **options: Any) -> str:
    """Save the kept edits into their collection and remove the recovery file.

    Raises ``SaveConflictError`` like any save (``options``: ``force`` and
    ``confirmed``); the recovery file then stays. Returns the collection file.
    """
    document = _read(persistence, name)
    filename = sanitize_collection_filename(document["collection"])
    collection = Collection(**document["content"])
    with persistence.collection_lock(filename):
        if not os.path.exists(_path(persistence, name)):
            raise FileNotFoundError(name)  # restored on another page meanwhile
        if document["base"] is not None:
            persistence.set_base(collection, filename, document["base"])
        elif filename in persistence.list_collections():
            raise ValueError(f"It is not known which state of {filename} these edits belong to.")
        save_and_log(persistence, manager, collection, filename, description="Edits kept from the last run", **options)
        os.remove(_path(persistence, name))
    return filename


def discard(persistence: Any, name: str) -> None:
    os.remove(_path(persistence, name))
