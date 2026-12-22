"""The owner's last choices (``data/preferences.json``), the same in every browser."""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Optional

from src.core import persistence as persistence_module
from src.core.file_locks import lock_for
from src.core.persistence import persistence

logger = logging.getLogger(__name__)
MOST_CHOICES = 200
OLDER = "older_pages"  # marks that the choices of the pages before the web app were taken over


def preferences_path() -> str:
    return os.path.join(persistence_module.DATA_DIR, "preferences.json")


def _stored() -> Optional[Dict[str, Any]]:
    """None: there is a file, but it cannot be read."""
    try:
        with open(preferences_path(), encoding="utf-8") as file:
            stored = json.load(file)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning("The last choices could not be read: %s", error)
        return None
    return stored if isinstance(stored, dict) else None


def load_preferences() -> Dict[str, Any]:
    """What is stored; empty if nothing is, or if the file cannot be read. Losing a last choice is no failure."""
    return _stored() or {}


def collection_renamed(old: str, new: str) -> None:
    """The collection last opened stays open under its new file name."""
    with lock_for(preferences_path()):
        if load_preferences().get("collection") == old:
            update_preferences({"collection": new})


def add_older(found: Dict[str, Any]) -> bool:
    """Take over the choices of the older pages, once. What was chosen here stays, also a choice that was forgotten.

    A file that cannot be read stays too: it held choices, and the older ones must not come back in their place.
    """
    path = preferences_path()
    with lock_for(path):
        stored = _stored()
        if stored is None or stored.get(OLDER):
            return False
        for name, value in found.items():
            if isinstance(value, dict):
                chosen = stored.get(name)
                stored[name] = {**value, **(chosen if isinstance(chosen, dict) else {})}
            else:
                stored.setdefault(name, value)
        stored[OLDER] = True
        persistence._atomic_write_text(path, lambda file: json.dump(stored, file, indent=2, ensure_ascii=False))
    return True


def update_preferences(changes: Dict[str, Any]) -> Dict[str, Any]:
    """Merge ``changes`` one level deep and store the result. ``None`` forgets a choice."""
    path = preferences_path()
    with lock_for(path):
        stored = _stored()
        if stored is None:
            stored = {OLDER: True}  # nobody knows any more whether they were taken over; they are not taken again
        for name, value in changes.items():
            if isinstance(value, dict) and isinstance(stored.get(name), dict):
                stored[name] = {**stored[name], **value}
            else:
                stored[name] = value
        if isinstance(stored.get("choices"), dict):  # these names come and go with the pages
            stored["choices"] = dict([(name, value) for name, value in stored["choices"].items() if value is not None][-MOST_CHOICES:])
        persistence._atomic_write_text(path, lambda file: json.dump(stored, file, indent=2, ensure_ascii=False))
    return stored
