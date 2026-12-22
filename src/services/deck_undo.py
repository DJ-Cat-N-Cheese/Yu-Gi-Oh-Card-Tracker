"""One lasting undo for every change of decks and deck folders.

Each action writes one record into ``decks/.undo``: its parts, each with what was there before and after. Undo goes
through the parts backwards with the functions that made them, so it is a change like any other: it is in the history,
it can be undone itself, which makes the first change again, and later names of decks and folders are followed through the records. Cards that came or went are taken back also if
other cards changed since; everything else only if it is still as the action left it. All parts or none.

Parts (``k`` is the kind; decks are named ``folder/name.ydk``, content is the file, byte by byte as latin-1):

* ``cards``: ``deck``, ``before``, ``after``         * ``details``: ``deck``, ``before``, ``after`` (changed fields only)
* ``place``: ``before``, ``after`` (name or folder)   * ``new``: ``deck``, ``content``, ``details``
* ``gone``: ``deck``, ``restore_id``                  * ``style``: ``folder``, ``before``, ``after``
* ``folder_new``: ``folder``, ``style``               * ``folder_gone``: ``folder``, ``style``
* ``folder_place``: ``before``, ``after``
"""

from __future__ import annotations

import contextlib
import itertools
import json
import logging
import os
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from src.core import ydk
from src.core.actor_context import get_current_actor
from src.core.audit import audit
from src.core.models import Deck
from src.core.persistence import same_name

if TYPE_CHECKING:
    from src.services.deck_library import DeckLibraryService

logger = logging.getLogger(__name__)

UNDO_DIR = ".undo"
PREFIX = "deck-"
MAX_KEPT = 3000
MAX_COPIES = 3
SECTIONS = ("main", "extra", "side")
FIELD_WORDS = {"favorite": "star", "cover_card_id": "cover", "tags": "tags", "notes": "notes", "format_label": "format", "banlist": "ban list"}  # as the user calls them

_UNDONE, _AGAIN = "Undone: ", "Done again: "

Part = Dict[str, Any]


class CannotUndo(ValueError):
    """Nothing was changed; the text says why."""


class AlreadyUndone(CannotUndo):
    pass


@dataclass
class Operation:
    event: str  # correlation id in the history
    summary: str
    id: Optional[str] = None  # once it is written
    at: int = 0  # ns; later ones are greater
    undoes: Optional[str] = None
    parts: List[Part] = field(default_factory=list)
    by: Dict[str, str] = field(default_factory=dict)  # who: kind, name and source; empty in old records

    def add(self, kind: str, **values: Any) -> None:
        self.parts.append({"k": kind, **values})


def split(key: str) -> Tuple[str, str]:
    folder, _, name = key.rpartition("/")
    return folder or "main", name


def deck_words(key: str) -> str:
    return split(key)[1][:-4]


def _sections(content: str) -> Dict[str, List[int]]:
    found = ydk.read_sections(ydk.decode(content.encode("latin-1")))
    return {name: list(found.get(name) or []) for name in SECTIONS}


def _place(cards: Sequence[int], old: Sequence[int], at: int) -> int:
    """Where the card ``old[at]`` belongs in ``cards``: behind its other copies, else behind the nearest card that lay
    before it. ``placeOf`` in ``web/src/areas/decks/deck.ts`` does the same."""
    for near in (old[at], *reversed(old[:at])):
        if near in cards:
            return len(cards) - list(reversed(cards)).index(near)
    return 0 if set(old[at + 1:]) & set(cards) else len(cards)


def cards_back(now: str, before: str, after: str) -> Optional[Dict[str, List[int]]]:
    """The cards of ``now`` without the step from ``before`` to ``after``; ``None`` if it does not fit any more."""
    current, old, new = _sections(now), _sections(before), _sections(after)
    if current == new:
        return old
    had = Counter(card for cards in current.values() for card in cards)
    changed = False
    for name in SECTIONS:
        come, gone = Counter(new[name]) - Counter(old[name]), Counter(old[name]) - Counter(new[name])
        changed = changed or bool(come or gone)
        if come - Counter(current[name]):
            return None
        for card in come.elements():
            del current[name][len(current[name]) - 1 - current[name][::-1].index(card)]
        for at, card in enumerate(old[name]):
            if gone[card] > 0:
                gone[card] -= 1
                current[name].insert(_place(current[name], old[name], at), card)
    copies = Counter(card for cards in current.values() for card in cards)
    if not changed or any(count > max(MAX_COPIES, had[card]) for card, count in copies.items()):
        return None
    return current


def _undone(records: Sequence[Operation]) -> Set[str]:
    """What is taken back by now. An undo that was undone itself does not count any more. ``records``: oldest first."""
    undone: Set[str] = set()
    for one in reversed(records):
        if one.undoes and one.id not in undone:
            undone.add(one.undoes)
    return undone


class DeckUndo:
    def __init__(self, library: "DeckLibraryService"):
        self.library = library
        self._running = threading.local()
        self._records: Dict[str, Operation] = {}
        self._lock = threading.Lock()

    @property
    def folder(self) -> str:
        return os.path.join(self.library.persistence.decks_dir, UNDO_DIR)

    # ------------------------------------------------------------------ writing

    @contextlib.contextmanager
    def operation(self, summary: str = "") -> Iterator[Operation]:
        """Everything done inside is one action, with one undo and one event in the history. What was done before an
        error can be undone as well."""
        outer: Optional[Operation] = getattr(self._running, "operation", None)
        if outer is not None:
            outer.summary = outer.summary or summary
            yield outer
            return
        with audit.batch() as event:
            actor = get_current_actor()
            operation = Operation(event, summary, by={"kind": actor.kind, "name": actor.name, "source": actor.source})
            self._running.operation = operation
            try:
                yield operation
            finally:
                self._running.operation = None
                if operation.parts:
                    self._write(operation)

    def _write(self, operation: Operation) -> None:
        records = self._all()
        operation.at = max([time.time_ns(), *(one.at + 1 for one in records)])
        number = 1 + sum(one.event == operation.event for one in records)
        operation.id = f"{PREFIX}{operation.event}-{number}"
        data = {"id": operation.id, "at": operation.at, "event": operation.event, "summary": operation.summary,
                "undoes": operation.undoes, "by": operation.by, "parts": operation.parts}
        try:
            os.makedirs(self.folder, exist_ok=True)
            name = f"{operation.id}.json"
            self.library.persistence._atomic_write_text(os.path.join(self.folder, name), lambda f: json.dump(data, f, ensure_ascii=False))
        except OSError as exc:  # the change itself is saved
            logger.error("This change of decks cannot be undone later, its record was not written: %s", exc)
            operation.id = None
            return
        with self._lock:
            self._records[name] = operation
        for old in records[:max(0, len(records) + 1 - MAX_KEPT)]:
            with contextlib.suppress(OSError):
                os.remove(os.path.join(self.folder, f"{old.id}.json"))

    # ------------------------------------------------------------------ reading

    def _all(self) -> List[Operation]:
        """Every record, oldest first. A record never changes, so each is read once."""
        try:
            names = {name for name in os.listdir(self.folder) if name.startswith(PREFIX) and name.endswith(".json")}
        except OSError:
            names = set()
        with self._lock:
            for name in self._records.keys() - names:
                del self._records[name]
            for name in names - self._records.keys():
                try:
                    with open(os.path.join(self.folder, name), encoding="utf-8") as f:
                        raw = json.load(f)
                    if raw["id"] != name[:-5]:
                        raise ValueError("another id")
                    self._records[name] = Operation(str(raw["event"]), str(raw["summary"]), raw["id"], int(raw["at"]), raw.get("undoes"),
                                                    [dict(part) for part in raw["parts"]], dict(raw.get("by") or {}))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    logger.warning("The undo record %s cannot be read: %s", name, exc)
            return sorted(self._records.values(), key=lambda one: one.at)

    def of_event(self, event: str) -> List[Operation]:
        return [one for one in self._all() if one.event == event]

    def find(self, operation_id: str) -> Operation:
        found = next((one for one in self._all() if one.id == operation_id), None)
        if found is None:
            raise FileNotFoundError("This change is not known here any more")
        return found

    def has(self, operation_id: str) -> bool:
        return any(one.id == operation_id for one in self._all())

    def stands(self, operation_id: str) -> bool:
        """It is known, and not taken back."""
        return self.has(operation_id) and operation_id not in self.undone()

    def undone(self) -> Set[str]:
        """The ids of everything that is taken back by now."""
        return _undone(self._all())

    def name_now(self, operation: Operation, key: str) -> str:
        """What a deck of an earlier action is called by now."""
        return self._now(key, operation, self._all())

    def is_undone(self, operation: Operation) -> bool:
        return operation.id in self.undone()

    def _back_from(self, key: str) -> Iterator[Operation]:
        """What was done to a deck and still stands, newest first, also under its earlier names."""
        records, name = self._all(), key
        undone = _undone(records)
        for one in reversed(records):
            touched, first = False, False
            for part in reversed(one.parts):
                kind = part["k"]
                if name in (part.get("deck"), part.get("after") if kind == "place" else None):
                    touched, first = True, kind == "new" and one.undoes is None
                if kind == "place" and name == part["after"]:
                    name = part["before"]
                elif kind == "folder_place" and name.startswith(part["after"] + "/"):
                    name = part["before"] + name[len(part["after"]):]
            if touched and one.undoes is None and one.id not in undone:
                yield one
            if first:
                return  # what is older was another deck of this name

    def last_of_cards(self, key: str) -> Optional[Operation]:
        """The latest change of the cards of one deck, and of nothing else, that is not undone."""
        return next((one for one in self._back_from(key) if len(one.parts) == 1 and one.parts[0]["k"] == "cards"), None)

    @staticmethod
    def cards_before(operation: Operation) -> Dict[str, List[int]]:
        """For a change of cards, see ``last_of_cards``."""
        return _sections(operation.parts[0]["before"])

    def of_deck(self, key: str, limit: int) -> List[Operation]:
        return list(itertools.islice(self._back_from(key), limit))

    def taken_back(self, operation: Operation, restore_ids: Sequence[str]) -> None:
        """Decks were brought back another way: if that is all of a deletion, it is undone."""
        for one in reversed(self._all()):
            if one.parts and all(part["k"] == "gone" for part in one.parts) and {part["restore_id"] for part in one.parts} == set(restore_ids):
                operation.undoes = one.id
                kind, name = _named(one)
                audit.record(kind, name, "undo", before=self._undone(one), summary=f"Undone: {one.summary}")
                return
        kept = self.library.persistence.deleted_deck(restore_ids[0])  # deleted before there were records
        audit.record("deck", f"{kept['folder']}/{kept['filename']}", "undo", before={"restore_ids": list(restore_ids)}, summary=operation.summary)

    def _undone(self, operation: Operation) -> Dict[str, Any]:
        """For the history: the event is undone only if nothing else of it is left."""
        undone = self.undone()
        whole = all(one.id == operation.id or one.id in undone or (one.undoes and not operation.undoes) for one in self.of_event(operation.event))
        said: Dict[str, Any] = {"operation_id": operation.id or "", **({"correlation_id": operation.event} if whole else {})}
        known, earlier = {one.id: one for one in self._all()}, []  # what this was the undo of, and so on: they stand and are undone by turns
        while operation.undoes in known:
            operation = known[operation.undoes]
            earlier.append(operation.event)
        return {**said, **({"stand_again": earlier[::2], "undone_again": earlier[1::2]} if earlier else {})}

    @staticmethod
    def _now(name: str, since: Operation, records: Sequence[Operation], *, folder: bool = False) -> str:
        """What a deck or folder is called by now, after the changes that came later than ``since``."""
        for one in records:
            if one.at <= since.at:
                continue
            for part in one.parts:
                if part["k"] == "place" and not folder and name == part["before"]:
                    name = part["after"]
                elif part["k"] == "folder_place" and (name == part["before"] or name.startswith(part["before"] + "/")):
                    name = part["after"] + name[len(part["before"]):]
        return name

    # ------------------------------------------------------------------ undoing

    def problem(self, operation: Operation) -> Optional[str]:
        """Why it cannot be undone, as a sentence without a full stop; ``None``: it can."""
        if self.is_undone(operation):
            return "It was undone already"
        try:
            self._plan(operation)
        except (CannotUndo, OSError) as exc:
            return str(exc)
        return None

    def undo(self, operation_id: str) -> Operation:
        """Take one action back completely, or raise :class:`CannotUndo` and change nothing."""
        with self.library._names_locked():
            wanted = self.find(operation_id)
            if self.is_undone(wanted):
                raise AlreadyUndone("It was undone already")
            why = self.problem(wanted)
            if why:
                raise CannotUndo(why)
            plan = self._plan(wanted)
            words = _UNDONE + wanted.summary if not wanted.undoes else _AGAIN + wanted.summary.removeprefix(_UNDONE)
            with self.operation(words) as done:
                done.undoes, done.at = wanted.id, sys.maxsize  # nothing is later than this one
                try:
                    self._carry_out(plan)
                except Exception as exc:
                    self._put_back(done)
                    if isinstance(exc, OSError) and not isinstance(exc, (FileNotFoundError, FileExistsError)):
                        raise  # the disk
                    raise CannotUndo(str(exc)) from exc
                kind, name = _named(wanted)
                audit.record(kind, name, "undo", before=self._undone(wanted), summary=words)
            return done

    def _put_back(self, done: Operation) -> None:
        """An undo that stopped halfway leaves nothing behind."""
        steps, done.parts = list(done.parts), []
        try:
            records = self._all()
            for part in reversed(steps):
                self._carry_out([self._inverse(part, done, records)])
        except Exception:
            logger.exception("A change of decks was undone only in part")
            done.parts, done.undoes = steps + done.parts, None
        else:
            done.parts = []

    def _plan(self, operation: Operation) -> List[Part]:
        """The steps back, in order, with the names of today. Raises :class:`CannotUndo` if one does not fit."""
        records = self._all()
        return [self._inverse(part, operation, records) for part in reversed(operation.parts)]

    def _inverse(self, part: Part, since: Operation, records: Sequence[Operation]) -> Part:
        persistence, kind = self.library.persistence, part["k"]
        remade = {one["folder"] for one in since.parts if one["k"] == "folder_gone"}

        def content_of(key: str) -> Tuple[str, str]:
            key = self._now(key, since, records)
            content = self.library.content(key)
            if content is None:
                raise CannotUndo(f"The deck {deck_words(key)} is not there any more")
            return key, content

        def folder_now(folder: str) -> str:
            return folder if folder == "main" else self._now(folder, since, records, folder=True)

        if kind == "cards":
            key, now = content_of(part["deck"])
            if now == part["after"]:
                return {"k": "content", "deck": key, "content": part["before"]}
            cards = cards_back(now, part["before"], part["after"])
            if cards is None:
                raise CannotUndo(f"The cards of {deck_words(key)} were changed since")
            return {"k": "sections", "deck": key, "cards": cards}
        if kind == "details":
            key, _ = content_of(part["deck"])
            now = self.library.details(key)
            other = [name for name, value in part["after"].items() if now.get(name) != value]
            if other:
                raise CannotUndo(f"{deck_words(key)}: {', '.join(FIELD_WORDS.get(name, name) for name in other)} changed since")
            return {"k": "details", "deck": key, "to": part["before"]}
        if kind == "place":
            key, _ = content_of(part["after"])
            (old_folder, old_name), (new_folder, new_name), (folder, name) = split(part["before"]), split(part["after"]), split(key)
            if (old_name != new_name and name != new_name) or (old_folder != new_folder and folder != folder_now(new_folder)):
                raise CannotUndo(f"{deck_words(part['after'])} was renamed or moved again since")
            to_folder, to_name = folder_now(old_folder) if old_folder != new_folder else folder, old_name if old_name != new_name else name
            if to_folder not in remade and to_folder != folder and not self.library.folder_exists(to_folder):
                raise CannotUndo(f"The folder {to_folder} is not there any more")
            only_case = to_folder == folder and same_name(to_name) == same_name(name)
            if to_folder not in remade and not only_case and persistence.deck_name_is_taken(to_folder, to_name):
                raise CannotUndo(f"A deck called {to_name[:-4]} is there by now")
            return {"k": "place", "from": key, "folder": to_folder, "name": to_name}
        if kind == "new":
            key, now = content_of(part["deck"])
            if _sections(now) != _sections(part["content"]) or self.library.details(key) != part["details"]:
                raise CannotUndo(f"{deck_words(key)} was changed since")
            return {"k": "delete", "deck": key}
        if kind == "gone":
            folder, name = split(part["deck"])
            try:
                persistence.deleted_deck(part["restore_id"])
            except (OSError, ValueError):
                raise CannotUndo(f"The copy of {name[:-4]} is not there any more") from None
            if self.library.folder_exists(folder) and persistence.deck_name_is_taken(folder, name):
                raise CannotUndo(f"A deck called {name[:-4]} is there by now")
            return {"k": "restore", "restore_id": part["restore_id"]}
        if kind == "folder_place":
            folder = folder_now(part["after"])
            if folder != part["after"]:
                raise CannotUndo(f"The folder {part['after']} was renamed or moved again since")
            if not self.library.folder_exists(folder):
                raise CannotUndo(f"The folder {folder} is not there any more")
            if same_name(folder) != same_name(part["before"]) and self.library.folder_exists(part["before"]):
                raise CannotUndo(f"A folder called {part['before']} is there by now")
            return {"k": "folder_place", "from": folder, "to": part["before"]}
        folder = folder_now(part["folder"])
        if kind == "folder_gone":
            return {"k": "folder", "folder": folder, "style": part["style"]}
        there = folder  # until the first steps back are done it may have the name that the same action gave it afterwards
        if kind == "style":
            for one in itertools.dropwhile(lambda one: one is not part, since.parts):
                if one["k"] == "folder_place" and (there == one["before"] or there.startswith(one["before"] + "/")):
                    there = one["after"] + there[len(one["before"]):]
        if not self.library.folder_exists(there):
            raise CannotUndo(f"The folder {folder} is not there any more")
        if kind == "folder_new":
            return self._folder_away(part, since, folder, records)
        if self.library.folder_style(there) != part["after"]:
            raise CannotUndo(f"The folder {folder} was changed since")
        return {"k": "style", "folder": folder, "to": part["before"]}

    def _folder_away(self, part: Part, since: Operation, folder: str, records: Sequence[Operation]) -> Part:
        """What came with the folder goes with it; anything else keeps it."""
        own = {self._now(one.get("deck") or one.get("after") or "", since, records) for one in since.parts if one["k"] in ("new", "place")}
        inside = tuple(self._now(one.get("folder") or one["after"], since, records, folder=True) for one in since.parts
                       if one["k"] in ("folder_new", "folder_place"))
        moved = tuple(one["after"] + "/" for one in since.parts if one["k"] == "folder_place")
        files = self.library.persistence.files_in_deck_group(folder) or []
        others = [name for name in files if f"{folder}/{name}" not in own and not f"{folder}/{name}".startswith(moved)]
        if others or any(path.startswith(folder + "/") and path not in inside and not path.startswith(moved) for path in self.library.folders()):
            raise CannotUndo(f"There is something in the folder {folder} by now")
        if self.library.folder_style(folder) != part["style"]:
            raise CannotUndo(f"The folder {folder} was changed since")
        return {"k": "folder_away", "folder": folder}

    def _carry_out(self, plan: Sequence[Part]) -> None:
        library = self.library
        for (kind, folder), group in itertools.groupby(plan, key=lambda step: (step["k"], step.get("folder") if step["k"] == "place" else None)):
            steps = list(group)
            if kind == "restore":
                _complete(library.restore_decks([step["restore_id"] for step in steps]))
            elif kind == "delete":
                _complete(library.bulk_delete_decks([split(step["deck"]) for step in steps]))
            elif kind == "place":
                away = [split(step["from"]) for step in steps if split(step["from"])[0] != folder]
                if away:
                    _complete(library.bulk_move_decks(away, folder))
                for step in steps:
                    if split(step["from"])[1] != step["name"]:
                        library.rename_deck(split(step["from"])[1], step["name"], folder)
            else:
                for step in steps:
                    self._one(kind, step)

    def _one(self, kind: str, step: Part) -> None:
        library = self.library
        if kind in ("content", "sections"):
            folder, name = split(step["deck"])
            if kind == "content":
                library.save_content(step["content"].encode("latin-1"), name, folder)
            else:
                library.save_cards(Deck(name=name[:-4], **step["cards"]), name, folder)
        elif kind == "details":
            folder, name = split(step["deck"])
            library.update_details(name, folder, step["to"])
        elif kind == "folder_place":
            library.rename_folder(step["from"], step["to"])
        elif kind == "folder":
            library.create_folder(step["folder"], **(step["style"] or {}))
        elif kind == "folder_away":
            library.delete_folder(step["folder"])
        elif kind == "style":
            library.set_folder_style(step["folder"], **{**{"color": "", "icon": "folder", "description": ""}, **(step["to"] or {})})


def _complete(result: Mapping[str, Any]) -> None:
    if result["errors"]:
        first = result["errors"][0]
        raise CannotUndo(f"{str(first['filename']).removesuffix('.ydk')}: {first['error']}")


def _named(operation: Operation) -> Tuple[str, str]:
    """What the undo is written down for in the history."""
    part = operation.parts[0]
    if part["k"] in ("folder_place", "folder_new", "folder_gone", "style"):
        return "deck_folder", str(part.get("folder") or part["before"])
    return "deck", str(part.get("deck") or part["before"])
