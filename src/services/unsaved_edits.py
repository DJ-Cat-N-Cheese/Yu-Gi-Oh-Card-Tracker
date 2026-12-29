"""Edits that were not saved when the app stopped (a full disk, an open conflict).

They are kept in a recovery file next to the collection
(``<collection file>.<time>.unsaved``) with the state they were based on, and
offered at the next start. Restoring is an ordinary save on top of that state,
so changes made to the collection since are merged, or raise a conflict.

A file is renamed to ``....saving.unsaved`` before its edits are saved and removed
afterwards. If that name is still there, the save may have happened: such a file
is only saved with ``despite_interruption`` (the user was asked), because added
copies would count twice. No UI code here.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from contextlib import nullcontext
from typing import Any, ContextManager, Dict, List, Optional, Set, Tuple

from src.core.audit_snapshots import collection_snapshot
from src.core.models import Collection
from src.core.persistence import sanitize_collection_filename
from src.core.process_lock import LockTimeout
from src.core.save_merge import SaveConflictError, merge_collection_snapshots
from src.services.undo_service import save_and_log

logger = logging.getLogger(__name__)

STACK_NAMES = ("card_id", "name", "set_code", "rarity", "condition", "language", "first_edition", "storage_location")
SUFFIX = ".unsaved"
SAVING = ".saving" + SUFFIX
_NAME = re.compile(r"(.+)\.\d+(\.saving)?\.unsaved")


class InterruptedSaveError(RuntimeError):
    """An earlier save of these edits did not finish cleanly; they may be saved already."""


class SavedButNotRemovedError(RuntimeError):
    """The edits are saved; only their recovery file could not be removed."""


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


def _is_state(base: Dict[str, Any]) -> bool:
    """Whether it has the form of ``collection_snapshot``."""
    if not all(isinstance(base.get(part), dict) for part in ("meta", "entries", "storage")):
        return False
    return all(isinstance(row, dict) and set(STACK_NAMES) <= set(row) and type(row.get("quantity")) is int
               for row in base["entries"].values()) and all(isinstance(one, dict) for one in base["storage"].values())


def _read(persistence: Any, name: str) -> Tuple[str, Any, Collection]:
    """``(collection file, state the edits are based on, edited collection)``; ``ValueError`` if damaged."""
    with open(_path(persistence, name), encoding="utf-8") as f:
        document = json.load(f)
    if not isinstance(document, dict) or not all(isinstance(document.get(k), t) for k, t in (
            ("collection", str), ("content", dict), ("base", (dict, type(None))))):
        raise ValueError("The recovery file is damaged")
    if document["base"] is not None and not _is_state(document["base"]):
        raise ValueError("The recovery file is damaged")
    return sanitize_collection_filename(document["collection"]), document["base"], Collection(**document["content"])


def waiting(persistence: Any) -> List[Dict[str, Any]]:
    """The recovery files: ``{"name", "collection", "interrupted", "problem", "why"}``, oldest first per collection.
    ``interrupted``: see the module text. ``problem``: ``None``, or why nobody can say what is in it. ``"busy"`` (the
    collection is in use elsewhere) and ``"not_opened"`` (the disk refuses the file) pass, so such edits must not be
    thrown away; ``why`` is the reason the disk gives. ``"damaged"``: its content makes no sense; only then ``collection`` is ``None``."""
    if not os.path.isdir(persistence.data_dir):
        return []
    found: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    in_use: Set[Optional[str]] = set()

    def settled(name: str) -> str:
        if _collection_of(name) in in_use:  # waiting once is enough
            raise LockTimeout("still in use")
        return _settled(persistence, name)

    for name in sorted(n for n in os.listdir(persistence.data_dir) if n.endswith(SUFFIX)):
        filename = problem = why = None
        try:
            if name.endswith(SAVING):
                name = settled(name)
            try:
                filename = _read(persistence, name)[0]
            except FileNotFoundError:
                name = settled(name)
                filename = _read(persistence, name)[0]
        except FileNotFoundError:
            continue  # just saved or discarded on another page
        except LockTimeout:
            filename, problem = _collection_of(name), "busy"
            in_use.add(filename)
        except OSError as error:
            logger.warning("Cannot open the recovery file %s now: %s", name, error)
            filename, problem, why = _collection_of(name), "not_opened", error.strerror or type(error).__name__
        except Exception as error:  # whatever is wrong with one file must not hide the others
            logger.error("Cannot read the recovery file %s: %s", name, error)
            problem = "damaged"
        if name not in seen:
            seen.add(name)
            found.append({"name": name, "collection": filename, "interrupted": name.endswith(SAVING), "problem": problem, "why": why})
    return found


def _collection_of(name: str) -> Optional[str]:
    """The collection that a recovery file is about, by its name alone. ``None``: none that there can be."""
    match = _NAME.fullmatch(name)
    try:
        return sanitize_collection_filename(match[1]) if match else None
    except ValueError:
        return None


def _lock_of(persistence: Any, name: str) -> ContextManager[Any]:
    filename = _collection_of(name)
    return persistence.collection_lock(filename) if filename else nullcontext()


def _settled(persistence: Any, name: str) -> str:
    """The name of a recovery file when nobody is saving it: while ``restore`` runs it has another one for a moment."""
    stem = name[:-len(SAVING if name.endswith(SAVING) else SUFFIX)]
    with _lock_of(persistence, name):
        for one in (stem + SUFFIX, stem + SAVING):
            if os.path.exists(_path(persistence, one)):
                return one
    raise FileNotFoundError(name)


def changes(persistence: Any, name: str) -> Dict[str, Any]:
    """What the kept edits do: ``{"kept_at", "stacks", "other"}``. A stack says how many copies there were ``before`` the
    edits, ``edited`` to how many, how many there are ``now``, and how many ``after`` saving (``None``: it will be asked). ``other``: also something that is no stack, such as a
    storage or the name. :class:`ValueError` if the file is damaged."""
    filename, base, collection = _read(persistence, name)
    with open(_path(persistence, name), encoding="utf-8") as f:
        kept_at = json.load(f).get("kept_at")
    mine = collection_snapshot(collection)
    theirs = result = None
    try:
        theirs = collection_snapshot(persistence.load_collection(filename))
        if base is not None:
            result = merge_collection_snapshots(base, mine, theirs, filename)["entries"]
    except (FileNotFoundError, SaveConflictError):
        pass
    now = theirs["entries"] if theirs else {}
    base = base or {"meta": {}, "entries": {}, "storage": {}}
    stacks = []
    for key in dict.fromkeys([*mine["entries"], *base["entries"]]):
        before, edited = base["entries"].get(key), mine["entries"].get(key)
        if before != edited:
            stacks.append({**{field: (edited or before)[field] for field in STACK_NAMES}, "before": (before or {}).get("quantity", 0),
                           "edited": (edited or {}).get("quantity", 0), "now": (now.get(key) or {}).get("quantity", 0),
                           "after": None if result is None else (result.get(key) or {}).get("quantity", 0)})
    return {"kept_at": kept_at if isinstance(kept_at, (int, float)) and not isinstance(kept_at, bool) else None, "stacks": stacks,
            "other": (base["meta"], base["storage"]) != (mine["meta"], mine["storage"])}


def restore(persistence: Any, manager: Any, name: str, *, despite_interruption: bool = False,
            logged: Optional[List[int]] = None, **options: Any) -> str:
    """Save the kept edits into their collection and remove the recovery file.

    Raises ``SaveConflictError`` like any save (``options``: ``force`` and
    ``confirmed``); the recovery file then stays. ``logged`` receives the ids of the changelog entries. Returns the collection file.
    :class:`SavedButNotRemovedError` means that the edits are saved.
    """
    if name.endswith(SAVING) and not despite_interruption:
        raise InterruptedSaveError("These edits may already be saved.")
    filename, base, collection = _read(persistence, name)
    path = _path(persistence, name)
    with persistence.collection_lock(filename):
        if not os.path.exists(path):
            raise FileNotFoundError(name)  # restored on another page meanwhile
        if base is not None:
            persistence.set_base(collection, filename, base)
        elif filename in persistence.list_collections():
            raise ValueError(f"It is not known which state of {filename} these edits belong to.")
        saving = path if name.endswith(SAVING) else path[:-len(SUFFIX)] + SAVING
        before = persistence.collection_revision(filename)
        if saving != path:
            os.rename(path, saving)
        try:
            written = save_and_log(persistence, manager, collection, filename, description="Edits kept from the last run",
                                   **options)
            if logged is not None:
                logged.extend(written)
        except BaseException:
            if saving != path and persistence.collection_revision(filename) == before:  # surely not saved
                os.rename(saving, path)
            raise
        try:
            os.remove(saving)
        except OSError as error:
            raise SavedButNotRemovedError(
                f"The edits of {filename} are saved, but {os.path.basename(saving)} could not be removed.") from error
    return filename


def discard(persistence: Any, name: str) -> None:
    """Remove them for good. While they are being saved this waits, and then finds nothing left to discard."""
    path = _path(persistence, name)
    with _lock_of(persistence, name):
        os.remove(path)
