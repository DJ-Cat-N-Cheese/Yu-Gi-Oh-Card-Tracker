"""The list of what happened to stacks since the scans looked last (``data/scans/moved_copies.jsonl``).

Saving a collection only adds a line here; :class:`src.services.card_scans.CardScans` works through them when scans
are used next. A line says which stacks moved and which cannot be told (``src/core/stack_origin.py``), and from which
revision of the file to which. If a line is missing, the revisions do not join up and the scans notice.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Tuple

from src.core import stack_origin
from src.core.actor_context import get_current_actor
from src.core.audit import audit
from src.core.collection_change import SavedChange
from src.core.file_locks import lock_for

logger = logging.getLogger(__name__)

JOURNAL = "moved_copies.jsonl"
_AT_WORK = "moved_copies.now.jsonl"  # the lines being worked through; new ones go to the other file
_NEEDED = {"id", "file", "from", "to", "change", "actor", "moved", "unclear", "undoes", "back", "renamed_to"}


@dataclass
class Undo:
    change: str  # the history group of what is taken back, or "" if it is not known
    reverts: Optional[str] = None  # the line of an undo that did not hold and is taken back itself
    line: Optional[str] = None  # the line that this undo wrote


_PRINTING = ("variant_id", "set_code", "rarity", "language", "first_edition", "image_id")
Moves = Tuple[Dict[str, Optional[str]], List[str]]
_known: ContextVar[Optional[Tuple[str, Moves]]] = ContextVar("known_moves", default=None)
_undoing: ContextVar[Optional[Undo]] = ContextVar("undoing_scans", default=None)
_unwritten: Dict[str, List[str]] = {}  # lines a journal could not take, for the next try


@contextmanager
def undoing(change: Optional[str], failed: Optional[Undo] = None) -> Iterator[Undo]:
    """Saves in the block take back the change with this history group (``correlation_id``). Links that this change
    moved go back, if they are still where it left them. ``None``: not known, then none goes back. A scan whose copy
    disappears without that is unclear and not sold.

    ``failed``: what an earlier block yielded. The save in this block takes that undo back, because it could not be
    recorded, and each link is again as it was before it."""
    undo = Undo(change or "", failed.line if failed else None)
    token = _undoing.set(undo)
    try:
        yield undo
    finally:
        _undoing.reset(token)


@contextmanager
def known(filename: str, moves: Optional[Moves]) -> Iterator[None]:
    """A save of this file in the block does a recorded change again: ``moves`` is what :func:`stack_origin.moves` said when it was
    recorded. From the save itself it cannot be told any more. ``None``: it was not recorded."""
    token = _known.set((filename, moves) if moves else None)
    try:
        yield
    finally:
        _known.reset(token)


def collection_changed(collections: str, filename: str, collection: Any, base: Optional[dict], saved: SavedChange) -> None:
    if not _has_scans(collections):
        return
    before, after = (saved.before or {}).get("entries", {}), saved.after["entries"]
    said = _known.get()
    moved, unclear = said[1] if said and said[0] == filename else stack_origin.moves(collection, base and base["entries"], before, after)
    undo = _undoing.get()
    if saved.revision == saved.previous_revision and not moved and not unclear and undo is None:
        return
    # Copies that are of another printing now, for example because the wrong one was named.
    shows = {new: {name: after[new].get(name) for name in _PRINTING} for old, new in moved.items()
             if new in after and any(after[new].get(name) != before[old].get(name) for name in _PRINTING)}
    line = _note(collections, filename, saved.previous_revision, saved.revision, saved.correlation_id, moved=moved,
                 shows=shows, unclear=unclear, undoes=undo and undo.change, reverts=undo and undo.reverts,
                 back=list(after) if undo and (undo.change or undo.reverts) else [])  # where a link can go back to
    if undo:
        undo.line = line


def collection_deleted(collections: str, filename: str, change: Optional[str], into: Any = None) -> None:
    """``into``: the merged collection in which its copies live on (``collection_merges.Into``)."""
    if _has_scans(collections):
        _note(collections, filename, None, None, change, **({
            "moved": into.moved, "unclear": into.unclear, "into": {"file": into.file, "revision": into.revision}} if into else {}))


def collection_back(collections: str, filename: str, revision: Optional[str], deleted_by: str, keys: List[str],
                    was: Optional[str] = None) -> None:
    """``was``: the name it had when it was deleted."""
    if _has_scans(collections):
        _note(collections, filename, None, revision, audit.current_correlation_id(), undoes=deleted_by, back=keys, was=was or filename)


def collection_renamed(collections: str, old_name: str, new_name: str, old_revision: Optional[str],
                       revision: Optional[str], line: Optional[str] = None) -> None:
    """``line``: the id for it. Told a second time after a stop, it is not noted twice."""
    if _has_scans(collections) and not (line and _is_noted(collections, line)):
        _note(collections, old_name, old_revision, revision, audit.current_correlation_id(), renamed_to=new_name, **({"id": line} if line else {}))


def _is_noted(collections: str, line: str) -> bool:
    for name in (JOURNAL, _AT_WORK):
        try:
            with open(os.path.join(_folder(collections), name), "rb") as file:
                if line.encode() in file.read():
                    return True
        except FileNotFoundError:
            pass
    return False


def _folder(collections: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(collections)), "scans")


def _has_scans(collections: str) -> bool:
    return os.path.isdir(os.path.join(_folder(collections), "cards"))


def _note(collections: str, filename: str, old: Optional[str], new: Optional[str], change: Optional[str], **more: Any) -> str:
    """Returns the id of the line."""
    actor = get_current_actor()
    event = {"id": uuid.uuid4().hex, "file": filename, "from": old, "to": new, "change": change or uuid.uuid4().hex,
             "actor": {"kind": actor.kind, "name": actor.name, "key_id": actor.key_id, "source": actor.source},
             "moved": {}, "unclear": [], "undoes": None, "back": [], "renamed_to": None, **more}
    journal = os.path.join(_folder(collections), JOURNAL)
    with lock_for(journal):
        _unwritten.setdefault(journal, []).append(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
        _write_waiting(journal)
    return event["id"]


def _write_waiting(journal: str) -> None:
    waiting = _unwritten.get(journal)
    if waiting:
        with open(journal, "ab") as file:
            # The empty line ends one that a crash cut off.
            file.write(("\n" + "\n".join(waiting) + "\n").encode())
        waiting.clear()


def is_waiting(folder: str) -> bool:
    journal = os.path.join(folder, JOURNAL)
    return bool(_unwritten.get(journal)) or os.path.exists(journal) or os.path.exists(os.path.join(folder, _AT_WORK))


def take(folder: str) -> List[Dict[str, Any]]:
    """The next lines to work through; the same ones again until :func:`done` is called. Never waits longer than a
    save needs to add its line, nor lets one wait."""
    journal, at_work = os.path.join(folder, JOURNAL), os.path.join(folder, _AT_WORK)
    with lock_for(journal):
        _write_waiting(journal)
        if not os.path.exists(at_work):
            try:
                os.replace(journal, at_work)
            except FileNotFoundError:
                return []
    with open(at_work, "rb") as file:
        lines = file.read().splitlines()
    events = []
    for line in filter(None, lines):
        try:
            event = json.loads(line)
            if not _NEEDED <= event.keys():
                raise ValueError("incomplete")
            events.append(event)
        except (ValueError, AttributeError) as error:  # half a line after a crash; the gap is noticed by the revisions
            logger.error("Skipped an unreadable line about moved copies: %s", error)
    return events


def done(folder: str) -> None:
    try:
        os.remove(os.path.join(folder, _AT_WORK))
    except FileNotFoundError:
        pass
