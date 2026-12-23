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
EARLIER = ".earlier"  # what a picture is called that another one has taken the place of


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
    path = os.path.join(sources.SOURCES_DIR, KNOWN)
    try:
        for key, code, file in waiting:
            known = sources.read_json(path)
            known = known if isinstance(known, dict) else {}
            own = image_manager.get_set_image_path(key)
            if os.path.exists(own):
                if key in known or code not in known:
                    put_aside(file)
                    continue
                put_aside(own)  # only of the other one is known where it came from
            here = {name: address for name, address in known.items() if name != key}  # that was of a file that is gone
            if code in known:
                here[key] = known[code]
            if here != known:
                sources.write_json(path, here)
            os.replace(file, own)
    except OSError:
        logger.exception("The pictures of sets could not get their new names; the next start tries it again")


def put_aside(file: str) -> None:
    if not os.path.exists(file):
        return
    kept, number = file + EARLIER, 1
    while os.path.exists(kept):
        number += 1
        kept = f"{file}{EARLIER}{number}"
    os.replace(file, kept)
