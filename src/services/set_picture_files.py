"""Once: the loaded pictures of sets get the id of their set as a name. Earlier versions named them by the code, which
several sets can share, and which one of them is the main set can change with every new list."""

from __future__ import annotations

import logging
import os
from typing import Any, Iterable, Mapping

from src.services import sources
from src.services.image_manager import image_manager

logger = logging.getLogger(__name__)

KNOWN = "set_pictures.json"  # in the folder of the sources: which address the picture of a set came from
EARLIER = ".earlier"  # the picture of a code whose main set has one of its own already


def name_by_id(sets: Iterable[Mapping[str, Any]], data_dir: str) -> None:
    """Has to run with the main sets the pictures were loaded for, so before a new list changes them. Every file is moved
    in one step and never comes back under its old name, so it can be interrupted and repeated. It deletes nothing."""
    if os.path.abspath(os.path.dirname(image_manager.sets_dir)) != os.path.abspath(data_dir):
        return  # the list is not that of these pictures
    waiting = [(one["id"], one["code"], image_manager.get_set_image_path(one["code"])) for one in sets
               if one.get("primary", True) and one.get("id") not in (None, "", one["code"])]
    waiting = [one for one in waiting if os.path.isfile(one[2])]
    if not waiting:
        return
    try:
        path = os.path.join(sources.SOURCES_DIR, KNOWN)
        known = sources.read_json(path)
        if isinstance(known, dict):
            found = {key: known[code] for key, code, _ in waiting if code in known and key not in known}
            if found:
                sources.write_json(path, {**known, **found})
        for key, _, file in waiting:
            own = image_manager.get_set_image_path(key)
            os.replace(file, file + EARLIER if os.path.exists(own) else own)
    except OSError:
        logger.exception("The pictures of sets could not get their new names; the next start tries it again")
