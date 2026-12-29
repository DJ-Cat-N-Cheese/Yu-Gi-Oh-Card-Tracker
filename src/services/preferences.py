"""The owner's last choices (``data/preferences.json``), the same in every browser."""

from __future__ import annotations

import json
import re
import logging
import os
import shutil
import time
import uuid
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from src.core import live
from src.core import persistence as persistence_module
from src.core.file_locks import lock_for
from src.core.persistence import collection_order, collections_in, persistence

logger = logging.getLogger(__name__)
MOST_CHOICES = 200
MOST_FORMER = 20
MOVED = "moved_storages"  # deletion of a storage that can be undone -> the collection and the storage its cards are in, as they are named now
MOST_MOVED = 200
STORAGE_CHOICES = ("decks", "new_copies")  # each may name a storage of the open collection
OLDER = "older_pages"  # marks that the choices of the pages before the web app were taken over


def preferences_path() -> str:
    return os.path.join(persistence_module.DATA_DIR, "preferences.json")


def _files() -> List[str]:
    return collections_in(os.path.join(persistence_module.DATA_DIR, "collections"))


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


def _to_change() -> Dict[str, Any]:
    """For whoever writes the file. If it is damaged, nobody knows any more whether the older choices were taken over; they
    are not taken again."""
    stored = _stored()
    return {OLDER: True} if stored is None else stored


def open_collection(stored: Dict[str, Any], files: List[str]) -> Optional[str]:
    """Which collection is open: the one chosen last; if it is gone the last one that was open before it, and otherwise the
    first by name. The web app finds the same one (``openFile`` in ``web/src/data/whichOpen.ts``)."""
    return next((name for name in (stored.get("collection"), *_former(stored)) if name in files), files[0] if files else None)


def _former(stored: Dict[str, Any]) -> List[str]:
    former = stored.get("former_collections")
    return [name for name in former if isinstance(name, str)] if isinstance(former, list) else []


_SAMPLE = re.compile(r"Sample Collection( \(\d+\))?\.json")  # not renamed; ``isSample`` in web/src/data/whichOpen.ts


class Target(NamedTuple):
    """Where new cards go. Neither: there is no collection."""

    collection: Optional[str]
    gone: Optional[str] = None  # they were to go there, and it is not there any more: a person has to choose


def where_cards_go(chosen: Optional[str] = None, files: Optional[List[str]] = None) -> Target:
    """The only answer to it, for scans, opened products, questions and imports: ``chosen`` for them, otherwise the open
    collection. The first of several is never taken for it: a person has to choose. ``files``: the collections that there are."""
    files = _files() if files is None else files
    if chosen:
        return Target(chosen) if chosen in files else Target(None, chosen)
    stored = load_preferences()
    was, former = stored.get("collection"), _former(stored)
    gone = was if was and was not in files else stored.get("replaced_collection")
    if gone and files:
        return Target(None, gone)
    if not was and len(files) == 1:
        update_preferences({"collection": files[0]})  # it stays the open one when there are more
        return Target(files[0])
    return Target(was if was in files else next((name for name in former if name in files), None))


def merge_undone(merged: str, _sources: Dict[str, Dict[str, str]], undone: bool) -> None:
    """Going back to the collection before a merge is what its Undo is for: nobody has to be asked."""
    with lock_for(preferences_path()):
        stored = load_preferences()
        if undone and stored.get("replaced_collection") == merged:
            _store({**stored, "replaced_collection": None})


def collection_renamed(old: str, new: str) -> None:
    """A collection stays open, or stays the one that was open before, under its new file name."""
    with lock_for(preferences_path()):
        stored = load_preferences()
        former = [new if name == old else name for name in _former(stored)]
        moved = {key: [new if file == old else file, name] for key, (file, name) in _moved(stored).items()}
        if stored.get("collection") == old or former != _former(stored) or moved != _moved(stored):
            _store({**stored, MOVED: moved, "collection": new if stored.get("collection") == old else stored.get("collection"), "former_collections": former})


def collection_deleted(gone: str, _change: Any = None) -> None:
    """If it was the open one, the one before it is open now, on every device. ``replaced_collection`` stays until somebody
    chooses a collection: whatever new cards went to without anybody naming a collection has to ask."""
    with lock_for(preferences_path()):
        stored, files = _to_change(), _files()
        if open_collection(stored, sorted({*files, gone}, key=collection_order)) == gone:
            now = open_collection({**stored, "collection": None}, files)
            clear = _SAMPLE.fullmatch(gone) and len(files) == 1  # it was only to try things out, and one other is left
            _store({**stored, "collection": now, "former_collections": [name for name in _former(stored) if name != now],
                    "replaced_collection": None if clear else gone})


def collection_back(was: str, filename: str, _change: Any = None) -> None:
    """The open collection was deleted, nobody chose another one since, and now it is there again: it is the open one, as
    if nothing had happened."""
    with lock_for(preferences_path()):
        stored = load_preferences()
        if stored.get("replaced_collection") == was:
            update_preferences({"collection": filename})


def in_storage(file: str, name: str) -> List[str]:
    """The last choices that name this storage; for ``only`` of :func:`storages_renamed`."""
    stored = load_preferences()
    if open_collection(stored, _files()) != file:
        return []
    return [part for part in STORAGE_CHOICES if isinstance(stored.get(part), dict) and stored[part].get("storage") == name]


def _moved(stored: Dict[str, Any]) -> Dict[str, List[str]]:
    moved = stored.get(MOVED)
    return dict(moved) if isinstance(moved, dict) else {}


def note_moved(operation_id: str, file: str, storage: str) -> None:
    """This deletion moved the cards of its storage to ``storage``; its Undo asks for it with :func:`moved_storage`."""
    with lock_for(preferences_path()):
        stored = _to_change()
        moved = {**_moved(stored), operation_id: [file, storage]}
        _store({**stored, MOVED: dict(list(moved.items())[-MOST_MOVED:])})


def moved_storage(operation_id: Optional[str]) -> Optional[Tuple[str, str]]:
    """Collection and storage under their names of now."""
    found = _moved(load_preferences()).get(operation_id or "")
    return (found[0], found[1]) if found else None


def moved_into(file: str, name: str) -> List[str]:
    return [key for key, place in _moved(load_preferences()).items() if place == [file, name]]


def storages_renamed(file: str, renamed: Mapping[Optional[str], Optional[str]], only: Optional[Sequence[str]] = None,
                     only_moved: Optional[Sequence[str]] = None) -> None:
    """The last choices keep a storage under its new name. Decks do not go on counting only a deleted one, which would be
    none; the page for new copies says itself that the one chosen for them is gone."""
    with lock_for(preferences_path()):
        stored = load_preferences()
        now = dict(stored)
        for key, (of, name) in _moved(stored).items():
            if of == file and renamed.get(name) and (only_moved is None or key in only_moved):
                now[MOVED] = {**_moved(now), key: [file, renamed[name]]}
        is_open = open_collection(stored, _files()) == file
        for part in (STORAGE_CHOICES if only is None else only) if is_open else ():
            chosen = stored.get(part)
            name = chosen.get("storage") if isinstance(chosen, dict) else None
            if name in renamed and (renamed[name] or part == "decks"):
                now[part] = {**chosen, "storage": renamed[name]}
        recent = stored.get("recent_storages")
        if isinstance(recent, list) and only is None and is_open:
            now["recent_storages"] = list(dict.fromkeys(name for one in recent if (name := renamed.get(one, one))))
        if now != stored:
            _store(now)
            live.publish("changes", "changed", {"areas": ["preferences"]})


def add_older(found: Dict[str, Any]) -> bool:
    """Take over the choices of the older pages, once. What was chosen here stays, also a choice that was forgotten.

    A file that cannot be read stays too: it held choices, and the older ones must not come back in their place.
    """
    with lock_for(preferences_path()):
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
        _store(stored)
    return True


def update_preferences(changes: Dict[str, Any]) -> Dict[str, Any]:
    """Merge ``changes`` one level deep and store the result. ``None`` forgets a choice."""
    with lock_for(preferences_path()):
        stored = _to_change()
        if changes.get("collection"):
            was = open_collection(stored, _files())
            former = [name for name in dict.fromkeys([was, *_former(stored)]) if name and name != changes["collection"]]
            changes = {**changes, "former_collections": former[:MOST_FORMER], "replaced_collection": None}
        for name, value in changes.items():
            if isinstance(value, dict) and isinstance(stored.get(name), dict):
                stored[name] = {**stored[name], **value}
            else:
                stored[name] = value
        if isinstance(stored.get("choices"), dict):  # these names come and go with the pages
            stored["choices"] = dict([(name, value) for name, value in stored["choices"].items() if value is not None][-MOST_CHOICES:])
        _store(stored)
    return stored


def _keep_damaged() -> None:
    """A file that cannot be read is written over next: a copy of it stays beside it."""
    aside = f"preferences.damaged-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.json"
    shutil.copyfile(preferences_path(), os.path.join(persistence_module.DATA_DIR, aside))  # if that fails, nothing is written
    logger.error("The last choices are damaged; kept as %s", aside)


def _store(stored: Dict[str, Any]) -> None:
    if _stored() is None:
        _keep_damaged()
    before = load_preferences()
    persistence._atomic_write_text(preferences_path(), lambda file: json.dump(stored, file, indent=2, ensure_ascii=False))
    if any(before.get(name) != stored.get(name) for name in ("collection", "replaced_collection")):
        live.publish("changes", "changed", {"areas": ["scan"]})  # new cards may go somewhere else now, see where_cards_go()


persistence.rename_listeners.append(collection_renamed)
persistence.delete_listeners.append(collection_deleted)
persistence.back_listeners.append(collection_back)
persistence.merge_listeners.append(merge_undone)
persistence.storage_listeners.append(storages_renamed)
