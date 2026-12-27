"""One change of several stores: collection, ledger, import draft, review. Completely, or not at all.

No file system changes two files at once, so one single write decides. Before it nothing has
changed, after it the rest is always finished, by this process or by the next one that starts:

1. Everything is worked out and checked in memory, and the new collection file is written next
   to the old one. An error or a full disk up to here changes nothing.
2. A note with the whole change goes to ``data/operations/<id>.json``.
3. **The ledger entry is written: this decides.** (Without a ledger part, step 4 does.)
4. The new collection file takes the place of the old one. Further collections follow (``more``).
5. Changelog and import draft follow, a line goes to ``log.jsonl``, the note is removed.

Whoever finds a note (:meth:`Operations.recover`: at every start and before every operation)
looks whether the ledger has the entry. If not, the note is thrown away: nothing happened. If
it has, the missing steps are done. Each step first looks whether it was done already. If the
collection was changed by something else in between so that it fits neither the state before
nor the one after, nothing is overwritten: the operation waits for the owner (:meth:`resolve`).

Undo is an operation of its own through the same steps. Locks are taken in the
order that ``src/core/file_locks.py`` describes.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, ContextManager, Dict, Iterator, List, Optional, Sequence, Tuple

import yaml

from src.core import stack_origin
from src.core import user_scope
from src.core.actor_context import get_current_actor
from src.core.audit import _fsync_directory, audit
from src.core.collection_change import SavedChange
from src.core.audit_snapshots import collection_snapshot, record_collection_change
from src.core.changelog_manager import ChangelogManager, changelog_manager
from src.core.file_locks import lock_for
from src.core.models import Collection, StorageDefinition
from src.core.persistence import PersistenceManager, persistence
from src.core.process_lock import LockTimeout, process_lock
from src.core.work_done import note_replayed
from src.services import scan_journal
from src.services.ledger.journal import JournalFault
from src.services.ledger.service import COMBINED, ConflictError, LedgerService, NotFoundError, Outcome, fingerprint, ledger_service
from src.services.printing_moves import Moves, kept_steps_follow, ledger_entry, printings, scans_by
from src.services.stack_history import moment_of
from src.services.undo_service import (
    UndoError, UndoService, _stack_key, _values, change_records, stack_rows, touched_stacks,
)

logger = logging.getLogger(__name__)

OPERATIONS_DIR = os.path.join("data", "operations")
RETRY_SECONDS = 5.0
ORPHAN_SECONDS = 3600.0
_ID = re.compile(r"^co-[0-9a-f]{12}$")
# What a note must hold to be understood.
_NOTE = {"id": str, "at": str, "name": str, "summary": str, "state": str, "subject": str, "stacks": list, "new_storages": list,
         "gone_storages": list, "result": dict, "follow": list, "undo_follow": list, "group": str, "ledger": bool,
         "collection": (str, type(None)), "undoes": (str, type(None)), "request_id": (str, type(None))}
DAMAGED = ("OpenYuGi's own note about it is damaged, so it cannot be finished. Compare the collection and the purchases: "
           "keep both as they are, or take the purchase back")
SKIPPED = {"import_draft": "The import itself could not be marked, because its file is damaged; everything else is done. "
                           "Throw it away in the list of imports.",
           "chosen_storage": "The storage chosen for new cards could not follow, so choose it again; everything else is done.",
           "purchase_prices": "The purchase prices in the price history could not be updated; everything else is done.",
           "purchase_order": "The purchase prices of this order could not be updated; everything else is done."}
Record = Dict[str, Any]


class OperationPending(RuntimeError):
    """An operation is decided but could not be finished yet; it is finished as soon as possible.
    ``of_another``: the one that was asked for has not begun, because it has to wait for that."""

    def __init__(self, message: str, *, of_another: bool = False) -> None:
        super().__init__(message)
        self.of_another = of_another


class NeedsOwner(RuntimeError):
    """The collection fits neither the state before nor after the operation."""


@dataclass
class Parts:
    """What one operation does besides changing the collection it was given."""

    result: Dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    ledger: Optional[Callable[[str], Outcome]] = None  # called with the request id its entry must have
    follow: List[Dict[str, Any]] = field(default_factory=list)  # [{"store": name, "data": ...}], see ``add_store``
    undo_follow: List[Dict[str, Any]] = field(default_factory=list)  # the same when it is undone
    undoes: Optional[str] = None
    history: Tuple[str, str] = ("ledger", "create")  # entity and action of the ledger entry in the history


@dataclass
class Done:
    result: Dict[str, Any]
    operation_id: str
    replayed: bool = False
    saved: Optional[SavedChange] = None  # of the collection that was handed in, if it changed

    @property
    def warnings(self) -> List[str]:
        return list(self.result.get("warnings") or [])


class Operations:
    def __init__(self, directory: str = OPERATIONS_DIR, *, ledger: LedgerService = ledger_service,
                 store: PersistenceManager = persistence, changelog: ChangelogManager = changelog_manager) -> None:
        self.directory = directory
        self.ledger, self.store, self.changelog = ledger, store, changelog
        self._stores: Dict[str, Callable[[Any], None]] = {}
        self._store_locks: Dict[str, Callable[[], ContextManager[Any]]] = {}
        self._may_undo: Dict[str, Callable[[Record], None]] = {}
        self._applied: set = set()  # their collection is saved; a later step failed in this process
        self._retry: Optional[threading.Timer] = None
        self._stopped = False
        self._holds = threading.local()
        self._reset_log()
        ledger.hold_corrections, ledger.corrections = self._exclusive, self.corrections_since

    def add_store(self, name: str, apply: Callable[[Any], None], lock: Optional[Callable[[], ContextManager[Any]]] = None,
                  may_undo: Optional[Callable[[Record], None]] = None) -> None:
        """``apply(data)`` brings another store in step and may return warnings; ``data`` also names the ``operation_id``, and
        for an undo what it ``undoes``. It can be called again for the same data.
        An undo takes ``lock`` before the collection and the ledger (see ``src/core/file_locks.py``); for the operation itself
        hand it to :meth:`run`. ``may_undo(operation)`` can refuse an undo by raising ``ConflictError``, before anything changes."""
        self._stores[name] = apply
        if lock is not None:
            self._store_locks[name] = lock
        if may_undo is not None:
            self._may_undo[name] = may_undo

    # ------------------------------------------------------------------ files
    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        path = os.path.join(self.directory, ".lock")
        if getattr(self._holds, "lock", False):
            yield
            return
        with lock_for(path), process_lock(path):
            self._holds.lock = True
            try:
                yield
            finally:
                self._holds.lock = False

    def _note(self, operation_id: str) -> str:
        return os.path.join(self.directory, f"{operation_id}.json")

    def _write_note(self, record: Record) -> None:
        path = self._note(record["id"])
        try:
            with open(path + ".tmp", "w", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(path + ".tmp", path)
        except BaseException:
            _remove(path + ".tmp")
            raise
        _fsync_directory(self.directory)

    @property
    def _log_path(self) -> str:
        return os.path.join(self.directory, "log.jsonl")

    def _reset_log(self) -> None:
        self._log_read: Tuple[Any, int] = (None, 0)  # (file id, bytes read)
        self._index: Dict[str, Record] = {}  # without the stacks: they stay on disk until an undo asks
        self._places: Dict[str, Tuple[int, int]] = {}
        self._undone: set = set()

    def _refresh_log(self) -> None:
        try:
            info = os.stat(self._log_path)
        except FileNotFoundError:
            self._reset_log()
            return
        if self._log_read[0] != info.st_ino or info.st_size < self._log_read[1]:
            self._reset_log()
        if info.st_size == self._log_read[1]:
            return
        offset = self._log_read[1]
        with open(self._log_path, "rb") as handle:
            handle.seek(offset)
            for raw in handle:
                if not raw.endswith(b"\n"):  # still being written, or cut off: its note is still there
                    break
                try:
                    record = json.loads(raw)
                    record.pop("stacks")
                    record["more"] = [part["collection"] for part in record.get("more") or ()]
                    self._index[record["id"]] = record
                    self._places[record["id"]] = (offset, len(raw))
                    if record["undoes"] and record["state"] == "done":
                        self._undone.add(record["undoes"])
                except (ValueError, KeyError, TypeError):
                    logger.error("Operations: a line of %s cannot be read", self._log_path)
                offset += len(raw)
        self._log_read = (info.st_ino, offset)

    def _log(self, record: Record) -> None:
        line = json.dumps({k: v for k, v in record.items() if k != "staged"}, ensure_ascii=False).encode("utf-8") + b"\n"
        with open(self._log_path, "ab") as handle:
            start = handle.tell()
            try:
                if start > self._log_read[1]:  # the rest of a line that was cut off
                    line = b"\n" + line
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                _truncate(self._log_path, start)
                raise

    def _full(self, operation_id: str) -> Record:
        """The record with its stacks."""
        self._refresh_log()
        if operation_id not in self._places:
            raise NotFoundError(f"operation {operation_id} not found")
        offset, size = self._places[operation_id]
        with open(self._log_path, "rb") as handle:
            handle.seek(offset)
            return json.loads(handle.read(size))

    # ------------------------------------------------------------------ looking
    def reading(self) -> ContextManager[Any]:
        """For whoever looks at the operations while holding a lock that comes after theirs: taken before it."""
        return lock_for(os.path.join(self.directory, ".lock"))

    def list(self, collection: Optional[str] = None, limit: int = 50) -> List[Record]:
        """Newest first, without stacks; with ``undone``."""
        with lock_for(os.path.join(self.directory, ".lock")):
            self._refresh_log()
            rows = [r for r in reversed(list(self._index.values())) if collection in (None, r["collection"], *r["more"])]
            return [{**r, "undone": r["id"] in self._undone} for r in rows[:limit]]

    def imported_without_purchase(self, digest: str) -> bool:
        """A previous import added copies from this exact order document, without a purchase to look up."""
        with self.reading():
            self._refresh_log()
            return any(row["name"] == "import" and row["state"] == "done" and not row["undoes"] and row["id"] not in self._undone
                       and any(part["store"] == "import_draft" and part["data"].get("source_sha256") == digest for part in row["follow"])
                       for row in reversed(self._index.values()))

    def pending(self) -> List[Record]:
        """Operations that are not finished; those with a ``problem`` wait for the owner."""
        out: List[Record] = []
        for name in sorted(os.listdir(self.directory)) if os.path.isdir(self.directory) else ():
            operation_id = name[:-5]
            if not name.endswith(".json") or not _ID.match(operation_id):
                continue
            try:
                with open(os.path.join(self.directory, name), encoding="utf-8") as handle:
                    record = json.load(handle)
                if not isinstance(record, dict) or record.get("id") != operation_id \
                        or not all(key in record and isinstance(record[key], kind) for key, kind in _NOTE.items()):
                    raise ValueError("not a complete note")
            except FileNotFoundError:
                continue
            except ValueError as exc:
                # Notes are put in place complete, so this is damage from outside. Never guessed: the owner decides.
                logger.error("Operations: the note %s cannot be read: %s", name, exc)
                record = self._damaged(operation_id)
            out.append(record)
        return sorted(out, key=lambda r: (r["at"], r["id"]))

    def _damaged(self, operation_id: str) -> Record:
        try:
            at = datetime.fromtimestamp(os.path.getmtime(self._note(operation_id)), timezone.utc)
        except OSError:
            at = datetime.now(timezone.utc)
        return {"id": operation_id, "at": at.isoformat(timespec="milliseconds").replace("+00:00", "Z"), "collection": None,
                "subject": "", "summary": "An interrupted action", "problem": DAMAGED, "damaged": True}

    # ------------------------------------------------------------------ doing
    def run(self, name: str, prepare: Callable[[Optional[Collection]], Parts], *, collection: Optional[str] = None,
            subject: str = "", request_id: Optional[str] = None, payload: Any = None, uses_ledger: bool = True,
            locks: Sequence[Callable[[], ContextManager[Any]]] = (), more: Sequence[str] = (), of_card: bool = False) -> Done:
        """Do one operation. ``prepare(collection)`` runs under every lock, checks everything, changes the
        loaded collection in memory and returns the :class:`Parts`; if it raises, nothing happens.
        The same ``request_id`` of the same sender returns the first answer again. ``subject`` can be done once until undone;
        what comes before a ``#`` in it waits while another of its operations is not finished.
        ``more``: further collection files; ``prepare`` then gets ``{file: collection}`` as second argument.
        They need a ledger part, because its entry decides for all of them.
        ``of_card``: ``request_id`` names a scanned card. Whoever sends it, it is saved once until undone."""
        mark = fingerprint([name, payload])
        with self._exclusive():
            waiting = self._recover()
            self._refresh_log()
            again = self._earlier(request_id, mark, of_card)
            if again is not None:
                return again
            for other in waiting:
                if (subject and other["subject"].partition("#")[0] == subject.partition("#")[0]) or ("problem" not in other and _files(other) & {collection, *more} - {None}):
                    raise OperationPending(f"\"{other['summary']}\" is not finished yet; {other.get('problem') or other.get('hint') or 'try again in a moment'}",
                                           of_another=True)
            if subject:
                done = next((r["id"] for r in self._index.values() if r["subject"] == subject and r["state"] == "done"
                             and r["id"] not in self._undone), None)
                if done:
                    raise ConflictError("this was already saved", done)
            with ExitStack() as held:
                for lock in locks:
                    held.enter_context(lock())
                for file in sorted({collection, *more} - {None}):
                    held.enter_context(self.store.collection_lock(file))
                if uses_ledger:
                    held.enter_context(self.ledger.journal.exclusive())
                return self._do(name, prepare, collection, subject, request_id, mark, more)

    def _earlier(self, request_id: Optional[str], mark: str, of_card: bool = False) -> Optional[Done]:
        earlier = self._sent(request_id, of_card)
        if earlier is None:
            return None
        if earlier["fingerprint"] != mark:
            raise ConflictError(f"request id {request_id!r} was already used for something else", earlier["id"])
        if earlier["id"] in self._undone:  # a repeat must not bring back what somebody took back
            raise ConflictError("this was saved, and undone since then; do it anew if you want it again", earlier["id"])
        note_replayed()
        return Done(dict(earlier["result"]), earlier["id"], replayed=True)

    def _sent(self, request_id: Optional[str], of_card: bool = False) -> Optional[Record]:
        """The operation that this sender asked for under this id, or with ``of_card`` anybody, if it still counts."""
        return next((r for r in reversed(list(self._index.values())) if r["request_id"] == request_id and r["state"] == "done"
                     and (r["id"] not in self._undone if of_card else r.get("sender") in (None, get_current_actor().sender))), None) if request_id else None

    def knows(self, request_id: Optional[str]) -> bool:
        with lock_for(os.path.join(self.directory, ".lock")):
            self._refresh_log()
            return self._sent(request_id) is not None

    def answered(self, name: str, payload: Any, request_id: Optional[str]) -> Optional[Done]:
        """The first answer to a request, for callers that look at the present state before they ``run``."""
        with lock_for(os.path.join(self.directory, ".lock")):
            self._refresh_log()
            return self._earlier(request_id, fingerprint([name, payload]))

    def _do(self, name: str, prepare: Callable[..., Parts], filename: Optional[str], subject: str,
            request_id: Optional[str], mark: str, more: Sequence[str] = ()) -> Done:
        seen: Dict[str, Any] = {}
        files: Dict[str, Tuple[Collection, Record]] = {}
        for file in dict.fromkeys([*([filename] if filename else []), *more]):
            try:
                seen[file] = _signature(os.path.join(self.store.data_dir, file))
                collection = self.store.load_collection(file)
            except FileNotFoundError:
                raise ConflictError(f"the collection '{os.path.splitext(file)[0]}' does not exist any more. Nothing was saved") from None
            except (ValueError, yaml.YAMLError):
                raise ConflictError(f"{file} cannot be read, so nothing was changed. Repair the file or put a backup of it back, then try again") from None
            files[file] = collection, _state(collection)
        loaded = files[filename][0] if filename else None
        parts = prepare(loaded, {file: files[file][0] for file in more}) if more else prepare(loaded)
        changed = {file: _difference(file, *files[file]) for file in files}
        others = [changed[file] for file in more if file != filename and _touches_collection(changed[file])]
        if others and parts.ledger is None:
            raise ValueError("several collections can only be changed together with the ledger")
        record: Record = {
            "id": f"co-{uuid.uuid4().hex[:12]}", "at": audit.operation_time(_now()), "name": name, "summary": parts.summary or name, "state": "done",
            "actor": get_current_actor().name, "sender": get_current_actor().sender, "request_id": request_id, "fingerprint": mark, "subject": subject,
            **(changed[filename] if filename else _difference(None, None, {})), "more": others, "ledger": parts.ledger is not None, "undoes": parts.undoes, "result": parts.result, "follow": parts.follow,
            "undo_follow": parts.undo_follow, "history": list(parts.history), "staged": None}
        noted, saved = False, None

        def decide(staged: Optional[str] = None) -> None:
            nonlocal noted
            for file, was in seen.items():
                if _signature(os.path.join(self.store.data_dir, file)) != was:  # another process; the locks only hold back this one
                    raise ConflictError(f"{file} was changed by another program meanwhile; nothing was saved, try again")
            os.makedirs(self.directory, exist_ok=True)
            record["staged"] = staged and os.path.basename(staged)
            record["revisions"] = staged and [self.store.collection_revision(filename), self.store._file_revision(staged)]
            self._write_note(record)
            noted = True
            if parts.ledger is not None:
                outcome = parts.ledger(COMBINED + record["id"])
                record["result"] = {**outcome.result, **parts.result}
                if outcome.warnings and parts.result.get("warnings"):
                    record["result"]["warnings"] = [*parts.result["warnings"], *outcome.warnings]
                if outcome.operation_id is None:  # the ledger has nothing to change after all
                    record["ledger"] = False
                    self._write_note(record)

        with audit.batch(name, correlation_id=record["id"]) as group:
            record["group"] = group
            try:
                if _touches_collection(record):
                    with self._undoing(record):
                        saved = self.store.save_collection(loaded, filename, before_replace=decide)
                    self._applied.add(record["id"])
                else:
                    decide()
            except BaseException as exc:
                if not noted:
                    raise
                self._settle(record, exc)
            else:
                self._finish_or_retry(record)
        return Done(dict(record["result"]), record["id"], saved=saved)

    def _settle(self, record: Record, exc: BaseException) -> None:
        """Something failed after the note was begun. Returns if the operation counts, raises if it does not."""
        try:
            decided = self._decided(record)
        except Exception as problem:
            self._retry_later()
            raise OperationPending(f"it is not certain whether \"{record['summary']}\" was saved; it is checked again") from problem
        if not decided:
            self._discard(record)
            raise exc
        try:
            self._apply(record)
        except Exception as problem:
            logger.exception("Operation %s: the collection could not be saved; taking the ledger entry back", record["id"])
            try:
                if record["ledger"]:
                    self.ledger.undo(self._entry(record).id, request_id=f"{COMBINED}{record['id']}:back")
                    self._discard(record)
            except Exception:
                logger.exception("Operation %s: that failed too", record["id"])
            else:
                raise exc
            self._retry_later()
            raise OperationPending(f"\"{record['summary']}\" is saved in the ledger; the collection follows as soon as it can be "
                                   "written") from problem
        self._finish_or_retry(record)
        if not isinstance(exc, Exception):  # asked to stop: stop, but only now
            raise exc

    def _finish_or_retry(self, record: Record) -> None:
        """The stores are in step; what is left can wait without any harm."""
        try:
            self._finish(record)
        except Exception:
            logger.exception("Operation %s is saved, but not finished; trying again", record["id"])
            late = [part["collection"] for part in record.get("more") or () if (record["id"], part["collection"]) not in self._applied]
            if late:
                record["result"]["warnings"] = [*(record["result"].get("warnings") or []), f"{', '.join(late)}: could not be written yet; "
                                                "it follows as soon as possible."]
            self._remember_applied(record)
            self._retry_later()

    def _remember_applied(self, record: Record) -> None:
        try:
            self._write_note({**record, "applied": True, "applied_more": [
                part["collection"] for part in record.get("more") or () if (record["id"], part["collection"]) in self._applied]})
        except OSError:
            pass  # this process still knows (``_applied``)

    # ------------------------------------------------------------------ the steps
    def _entry(self, record: Record) -> Any:
        """The ledger entry of this operation, if it is there and was not taken back."""
        self.ledger.operations(1)  # catches up with the file, raises if it cannot be read
        entry = self.ledger.journal.by_request.get(COMBINED + record["id"])
        return entry if entry is not None and entry.id not in self.ledger.journal.undone else None

    def _decided(self, record: Record) -> bool:
        if record["ledger"]:
            return self._entry(record) is not None
        if record["id"] in self._applied or record.get("applied"):
            return True
        if not record["collection"] or not _touches_collection(record):
            return True  # only other stores: the note itself decides
        try:
            state = self._compare(record, self.store.load_collection(record["collection"]))
        except FileNotFoundError:
            return False
        if state == "other":  # saved or not, nobody can tell any more
            raise NeedsOwner(f"cards of this operation were changed in {record['collection']} by something else before it was finished")
        return state == "after"

    @staticmethod
    def _compare(record: Record, collection: Collection) -> str:
        """Whether the collection is as ``before`` or ``after`` the operation, or neither (``other``)."""
        now = {_stack_key(row): _values(row) for row in stack_rows(collection).values()}
        names = {s.name: s.model_dump(mode="json") for s in collection.storage_definitions}
        for side in ("after", "before"):
            if all(now.get(_stack_key(stack["card_data"])) == stack[side] for stack in record["stacks"]):
                if record["stacks"]:
                    return side
                changed = [s for s in record.get("changed_storages") or () if s["after"] is not None]
                if any(names.get(s["name"]) not in (s["before"], s["after"]) for s in changed):
                    return "other"
                there = all(s["name"] in names for s in record["new_storages"]) and not set(names) & set(record["gone_storages"]) \
                    and all(names[s["name"]] == s["after"] for s in changed)
                return "after" if there else "before"
        return "other"

    def _apply(self, record: Record, part: Optional[Record] = None) -> None:
        """Bring the collection to the state after the operation, if it is not there yet. ``part``: one of ``more``."""
        filename, mark = (part or record)["collection"], (record["id"], part["collection"]) if part else record["id"]
        done = record.get("applied") if part is None else filename in record.get("applied_more", ())
        note, own = record, part or record
        record = {**record, **own}
        if not filename or mark in self._applied or done or not _touches_collection(record):
            return
        with self.store.collection_lock(filename), audit.batch(record["name"], correlation_id=record["group"]):
            try:
                collection = self.store.load_collection(filename)
            except FileNotFoundError:
                raise NeedsOwner(f"the collection {filename} is gone") from None
            state = self._compare(record, collection)
            if state == "other":
                raise NeedsOwner(f"cards of this operation were changed in {filename} by something else before it was finished")
            if state == "before":
                _change(collection, record)

                def expect(staged: str) -> None:
                    """So that the next start can tell the scans, if this one ends before it does."""
                    own["revisions"] = [self.store.collection_revision(filename), self.store._file_revision(staged)]
                    self._write_note(note)

                with self._undoing(record), scan_journal.known(filename, record.get("moves")):
                    self.store.save_collection(collection, filename, before_replace=expect)
                self._applied.add(mark)
                return
            # It ended after the file was written, perhaps before the history and the scans were told.
            in_history = audit.query(correlation_id=record["group"], entity_type="collection", entity_id=filename, limit=1)["items"]
            revisions, moves = record.get("revisions"), record.get("moves")
            tells = moves and revisions and self.store.collection_revision(filename) == revisions[1]
            if tells or not in_history:
                earlier = collection.working_copy()
                _change(earlier, _inverse(record))
                before, after = collection_snapshot(earlier), collection_snapshot(collection)
            if not in_history:
                record_collection_change(filename, before, after)
            if tells:  # scans that know it already skip it
                with self._undoing(record), scan_journal.known(filename, moves):
                    self.store._tell_scans("collection_changed", filename, collection, None, SavedChange(before, after, *revisions, record["group"]))
        self._applied.add(mark)

    def _undoing(self, record: Record) -> ContextManager[None]:
        """Tells the scans which change a save takes back, so that they return to their copies."""
        return scan_journal.undoing(self._full(record["undoes"]).get("group")) if record["undoes"] else nullcontext()

    def _finish(self, record: Record, recovering: bool = False) -> None:
        more = record.get("more") or []
        for part in more:
            self._apply(record, part)
        if record["collection"] or more:
            _fsync_directory(self.store.data_dir)
        if _listed(record):
            self._to_changelog(record, recovering)
        for part in more:
            if _listed(part):
                self._to_changelog({**record, **part}, recovering)
        for step in record["follow"]:
            said: List[str] = []
            try:
                said = self._stores[step["store"]]({**step["data"], "operation_id": record["id"], "undoes": record["undoes"]}) or []
            except (OSError, LockTimeout):
                raise  # may work later
            except Exception:  # never will: what is saved must not wait for it
                logger.exception("Operation %s: %s could not follow and was left out", record["id"], step["store"])
                text = SKIPPED.get(step["store"], f"\"{step['store']}\" could not be brought up to date; everything else is done.")
                said = [text]
            if said:
                record["result"]["warnings"] = [w for w in record["result"].get("warnings") or [] if w not in said] + said
        self._refresh_log()
        if record["id"] not in self._index:
            self._log({**_logged_part(record), "more": [_logged_part(part) for part in more]})
        self._refresh_log()
        self._discard(record)

    def _to_changelog(self, record: Record, recovering: bool) -> None:
        filename = record["collection"]
        if record["undoes"]:
            entry = self._logged(filename, record["undoes"])
            if entry is not None and self.changelog.undo_change(filename, entry["id"]) is None:
                raise OSError("the undo could not be written to the changelog")
        elif not recovering or self._logged(filename, record["id"], self.changelog.load_raw_history(filename)) is None:
            self.changelog.log_batch_change(filename, record["summary"], _changes(record), operation_id=record["id"])

    def _logged(self, filename: str, operation_id: str, history: Optional[List[Record]] = None) -> Optional[Record]:
        history = self.changelog.load_history(filename) if history is None else history
        return next((e for e in history if e.get("operation_id") == operation_id), None)

    def _discard(self, record: Record) -> None:
        """Remove the note, and the collection file that never got into place."""
        if record.get("staged"):
            _remove(os.path.join(self.store.data_dir, record["staged"]))
        _remove(self._note(record["id"]))
        self._applied -= {record["id"], *((record["id"], part["collection"]) for part in record.get("more") or ())}

    # ------------------------------------------------------------------ after a crash
    def recover(self) -> int:
        """Finish or throw away what a crash left behind. Returns how many are still open."""
        self._remove_orphans()
        if not os.path.isdir(self.directory):
            return 0
        try:
            with self._exclusive():
                return len(self._recover())
        except LockTimeout:  # another process is busy, perhaps with the same
            self._retry_later()
            return len(self.pending())

    def _remove_orphans(self) -> None:
        """Collection files that a crash left half written. Not young ones: another process may be writing them."""
        for name in os.listdir(self.store.data_dir) if os.path.isdir(self.store.data_dir) else ():
            path = os.path.join(self.store.data_dir, name)
            try:
                if name.startswith(".openyugi-") and name.endswith(".tmp") and time.time() - os.path.getmtime(path) >= ORPHAN_SECONDS:
                    _remove(path)
            except OSError:
                continue

    def _recover(self) -> List[Record]:
        for name in os.listdir(self.directory):
            if name.endswith(".json.tmp"):
                _remove(os.path.join(self.directory, name))
        open_ones, waiting = [], self.pending()
        if waiting:
            audit.recover()  # entries that wait for the disk count as written below
        for record in waiting:
            if record.get("damaged"):
                open_ones.append(record)
                continue
            try:
                if not self._decided(record):
                    if record.get("taking_back"):
                        self._take_back(record)
                    self._discard(record)
                    logger.warning("Operation %s was interrupted before it was saved: %s", record["id"], record["summary"])
                    continue
                entry = self._entry(record) if record["ledger"] else None
                if entry is not None:
                    record["result"] = {**entry.result, **record["result"]}
                    self._ledger_history(entry, record)
                self._apply(record)
                self._finish(record, recovering=True)
                logger.warning("Operation %s was interrupted and is finished now: %s", record["id"], record["summary"])
            except NeedsOwner as exc:
                if record.get("problem") != str(exc):
                    logger.error("Operation %s (%s) needs a decision: %s", record["id"], record["summary"], exc)
                    record["problem"] = str(exc)
                    try:
                        self._write_note(record)
                    except OSError:
                        logger.exception("Operation %s: its note could not be updated", record["id"])
                open_ones.append(record)
            except JournalFault as exc:
                open_ones.append({**record, "hint": str(exc)})
            except (KeyError, TypeError, AttributeError):  # valid JSON, but not what this app writes
                logger.exception("Operation %s: its note is damaged", record["id"])
                open_ones.append(self._damaged(record["id"]))
            except Exception:
                logger.exception("Operation %s could not be finished", record["id"])
                open_ones.append(record)
        if any("problem" not in record for record in open_ones):
            self._retry_later()
        return open_ones

    def _ledger_history(self, entry: Any, record: Record) -> None:
        """The history of the ledger entry, if the crash came right between the two."""
        if not any((e.get("metadata") or {}).get("operation_id") == entry.id
                   for e in audit.query(correlation_id=record["group"], limit=500)["items"]):
            with audit.batch(record["name"], correlation_id=record["group"]):
                self.ledger._audit(entry, *record.get("history") or ("ledger", "create"))

    def _retry_later(self) -> None:
        if self._stopped or (self._retry is not None and self._retry.is_alive()):
            return

        def again() -> None:
            self._retry = None
            if self._stopped:
                return
            try:
                self.recover()
            except Exception:
                logger.exception("Operations could not be finished; trying again")
                self._retry_later()

        self._retry = threading.Timer(RETRY_SECONDS, again)
        self._retry.daemon = True
        self._retry.start()

    def start(self) -> int:
        """At the start of the app: ``recover``, and again later as long as something is open."""
        self._stopped = False
        return self.recover()

    def stop(self) -> None:
        """No further tries; one that is running ends first. What is open is finished at the next start."""
        self._stopped = True
        retry = self._retry
        if retry is not None:
            retry.cancel()
        with lock_for(os.path.join(self.directory, ".lock")):
            pass

    def resolve(self, operation_id: str, choice: str) -> None:
        """The owner decides about an operation with a ``problem``: ``keep`` the collection as it is now, or
        ``take_back`` the ledger entry too, together with the stacks that still are as the operation left them."""
        if choice not in ("keep", "take_back"):
            raise ValueError("choose keep or take_back")
        with self._exclusive():
            record = next((r for r in self._recover() if r["id"] == operation_id), None)
            if record is None or "problem" not in record:
                raise NotFoundError(f"operation {operation_id} does not wait for a decision")
            if record.get("damaged"):
                entry = self._entry(record) if choice == "take_back" else None
                if entry is not None:
                    self.ledger.undo(entry.id, request_id=f"{COMBINED}{record['id']}:back")
                os.replace(self._note(record["id"]), self._note(record["id"]) + ".damaged")  # kept, but out of the way
                return
            if choice == "take_back":
                if record["ledger"]:
                    self._write_note({**record, "taking_back": True})  # if the app stops after the next line
                    self.ledger.undo(self._entry(record).id, request_id=f"{COMBINED}{record['id']}:back")
                self._take_back(record)
                self._discard(record)
                return
            self._applied.add(record["id"])
            self._finish({**record, "stacks": [], "gone_storages": [], "changed_storages": [], "more": []}, recovering=True)

    def _take_back(self, record: Record) -> None:
        """Put back what still is as the operation left it. Safe to repeat."""
        for part in record.get("more") or ():
            self._take_back({**record, **part, "more": []})

        def back(collection: Collection) -> bool:
            now = {_stack_key(row): _values(row) for row in stack_rows(collection).values()}
            mine = [s for s in record["stacks"] if now.get(_stack_key(s["card_data"])) == s["after"]]
            there = {s.name: s.model_dump(mode="json") for s in collection.storage_definitions}
            changed = [s for s in record.get("changed_storages") or () if there.get(s["name"]) == s["after"]]
            _change(collection, _inverse({**record, "stacks": mine, "changed_storages": changed}))
            return bool(mine or changed)

        if record["collection"] in self.store.list_collections():
            with scan_journal.undoing(record["group"]):
                self.store.update_collection(record["collection"], back)

    # ------------------------------------------------------------------ undo
    def changed_since(self, operation_id: str) -> Optional[str]:
        """Why an operation cannot be taken back exactly any more: what it wrote, also prices and dates, was changed since."""
        with lock_for(os.path.join(self.directory, ".lock")):
            old = self._full(operation_id)
        if old["collection"]:
            try:
                collection = self.store.load_collection(self.where_now(old))
            except (ConflictError, FileNotFoundError):
                return f"the collection {old['collection']} does not exist any more"
            now = {_stack_key(row): _values(row) for row in stack_rows(collection).values()}
            names = {f"{s['card_data'].get('name') or s['card_data']['card_id']} ({s['card_data'].get('set_code') or '?'})": None
                     for s in old["stacks"] if now.get(_stack_key(s["card_data"])) != s["after"]}
            if names:
                more = f" and {len(names) - 3} more" if len(names) > 3 else ""
                return f"changed since: {', '.join(list(names)[:3])}{more}"
        entry = self._entry(old) if old["ledger"] else None
        try:
            back = self.ledger.names_back(operation_id) if _moves(old) else {}
        except ConflictError as exc:
            return str(exc)
        return (self.ledger.blocks_undo(entry.id, back) if entry else None) or self._entered_since(old)

    def _entered_since(self, repair: Record) -> Optional[str]:
        """A purchase that was entered under a corrected name would keep it when the cards get their old one back."""
        moves = _moves(repair)
        if moves is None:
            return None
        with lock_for(os.path.join(self.directory, ".lock")):
            self._refresh_log()
            repairs = {row["id"] for row in self._index.values() if _moves(row) is not None}
        op = self.ledger.entered_since(repair["at"], {(str(m.home), m.new_id) for m in moves.all}, repairs, printings)
        return op and f"a purchase or sale of a corrected card was entered since ({op.summary or op.name}); undo that first"

    def undo(self, operation_id: str, *, filename: Optional[str] = None, request_id: Optional[str] = None) -> Done:
        """Take back every part of an operation, or none if one of them refuses."""
        with lock_for(os.path.join(self.directory, ".lock")):
            old = self._full(operation_id)
            corrections = self.corrections_since(old["at"], operation_id)
        parts = [{**old, **part} for part in old.get("more") or ()]
        # A printing whose cards come back keeps the name they have; the next repair corrects both.
        stay = {(s["card_data"]["card_id"], s["card_data"]["variant_id"]) for part in (old, *parts) for s in part["stacks"]
                if (s["before"] or {"quantity": 0})["quantity"] > (s["after"] or {"quantity": 0})["quantity"]}
        repair, undo_follow = _moves(old) is not None, copy.deepcopy(old["undo_follow"])
        for correction, moves in corrections:
            kept_steps_follow(undo_follow, moves, scans_by(self._index[correction]["undoes"] or correction), stay)
        target, *files = self._files_now([old, *parts]) if parts else [self.where_now(old, filename)]
        others = list(zip(parts, files))
        stores = dict.fromkeys(step["store"] for step in old["undo_follow"])

        def prepare(collection: Optional[Collection], more: Optional[Dict[str, Collection]] = None) -> Parts:
            if operation_id in self._undone:
                raise ConflictError("this operation was already undone", operation_id)
            if old["undoes"] or old["state"] != "done":
                raise ConflictError("this cannot be undone; repeat the change instead", operation_id)
            for name in stores:
                if name in self._may_undo:
                    self._may_undo[name](old)
            for part, file, now in [(old, target, collection), *((part, file, (more or {})[file]) for part, file in others)]:
                if now is None:
                    continue
                first = self.blockers(file).get(operation_id)
                if first is not None:
                    raise ConflictError(f"later changes touched the same cards; undo \"{first[1]}\" first. Until then everything stays "
                                        f"as it is now{_purchase_alone(old)}", first[0])
                try:
                    _change(now, _inverse(part))
                except UndoError as exc:
                    raise ConflictError(f"{str(exc).rstrip('.')}{_purchase_alone(old)}", operation_id) from None
            entry, newer = self._entry(old) if old["ledger"] else None, self._entered_since(old)
            if newer:
                raise ConflictError(newer, operation_id)
            if old["ledger"] and entry is None:
                raise ConflictError("its ledger entry was taken back already", operation_id)
            back, summary = self.ledger.names_back(operation_id) if repair else {}, f"Undo: {old['summary']}"
            change = ledger_entry(self.ledger, back, summary) if back else None
            if entry:
                def change(key: str) -> Outcome:
                    return self.ledger.undo(entry.id, request_id=key, stay=stay, also=back)
            return Parts({"id": operation_id, "undone": old["summary"]}, summary, change, undo_follow, undoes=operation_id)

        return self.run("undo", prepare, collection=target, request_id=request_id, payload=operation_id, uses_ledger=old["ledger"] or repair,
                        locks=[self._store_locks[name] for name in stores if name in self._store_locks], more=[file for _, file in others])

    def where_now(self, record: Record, filename: Optional[str] = None) -> Optional[str]:
        """The file of the operation's collection; it can have another name since, and its old name another file.
        So the changelogs say which it is. The name counts only if none of them knows the operation."""
        own = record["collection"]
        if filename or not own:
            return filename
        files = self.store.list_collections()
        for name in sorted(files, key=lambda name: name != own):
            if self._logged(name, record["id"], self.changelog.load_raw_history(name)) is not None:
                return name
        if own in files and not self.changelog.was_deleted_with(record["id"]):
            return own
        raise ConflictError(f"the collection {record['collection']} does not exist any more{_purchase_alone(record)}", record["id"])

    def corrections_since(self, at: str, own: Optional[str] = None) -> List[Tuple[str, Moves]]:
        """``[(operation, printings it renamed)]``: what the catalog repair corrected since then and still holds, and
        what an undo of an earlier repair took back since. None for a repair itself (``own``): its undo brings the old names."""
        with lock_for(os.path.join(self.directory, ".lock")):
            self._refresh_log()
            moved = {row["id"]: moves for row in self._index.values() if row["state"] == "done" and (moves := _moves(row)) is not None}
            if own in moved:
                return []
            since = {row["id"] for row in self._index.values() if moment_of(row["at"]) >= moment_of(at)} if moved else set()
            out = []
            for row in self._index.values():
                if row["id"] not in since:
                    continue
                if row["id"] in moved and row["id"] not in self._undone:
                    out.append((row["id"], moved[row["id"]]))
                elif row["undoes"] in moved and row["undoes"] not in since and row["state"] == "done":
                    out.append((row["id"], moved[row["undoes"]].backwards(self._index[row["undoes"]]["at"])))
            return out

    def _files_now(self, parts: List[Record]) -> List[Optional[str]]:
        """The present file of every part of an operation over several collections: each its own, or none of them."""
        there, found = sorted(self.store.list_collections()), {}  # type: List[str], Dict[int, str]
        logged = {name: self._logged(name, parts[0]["id"]) for name in there}
        same = {name: json.dumps(entry.get("changes"), sort_keys=True) for name, entry in logged.items() if entry is not None}
        for own_name in (True, False):
            for number, part in enumerate(parts):
                changes = json.dumps(_changes(part), sort_keys=True)
                name = next((name for name in there if name not in found.values() and same.get(name) == changes
                             and (name == part["collection"]) >= own_name), None)
                if number not in found and name:
                    found[number] = name
        for number, part in enumerate(parts):
            if part["collection"] and number not in found:
                if part["collection"] not in there or part["collection"] in found.values() or part["collection"] in logged and logged[part["collection"]] \
                        or self.changelog.was_deleted_with(part["id"]):
                    raise ConflictError(f"the collection {part['collection']} does not exist any more{_purchase_alone(part)}", part["id"])
                found[number] = part["collection"]  # its changelog was cleared; the cards decide
        return [found.get(number) for number in range(len(parts))]

    def blockers(self, filename: str) -> Dict[str, Tuple[str, str]]:
        """``{operation id: (id, text) of the latest change that has to be undone first}``. Taking back an older
        change of a stack before a later one would leave the later one impossible to undo, and that of a scan
        would count it twice."""
        with lock_for(os.path.join(self.directory, ".lock")):
            self._refresh_log()
            scans: Dict[str, List[Record]] = {}
            for record in self._index.values():
                if record["state"] == "done" and record["id"] not in self._undone:
                    for scan in record["result"].get("copies") or filter(None, [record["result"].get("source_ref")]):
                        scans.setdefault(scan, []).append(record)
        out: Dict[str, Tuple[str, str]] = {}
        latest: Dict[Any, Tuple[int, str, str]] = {}  # stack: its last change
        for age, entry in enumerate(reversed(self.changelog.load_history(filename))):
            changes = entry.get("changes") or [] if entry.get("type") == "batch" else [entry]
            stacks = {_stack_key(stack["card_data"]) for change in changes for stack in change.get("stacks") or ()}
            later = [latest[key] for key in stacks if key in latest]
            name = entry.get("operation_id") or f"{filename}#{entry.get('id')}"
            if later:
                out[name] = min(later)[1:]
            for key in stacks:
                latest.setdefault(key, (age, name, describe(entry)))
        for same in scans.values():
            out.update({r["id"]: (same[-1]["id"], same[-1]["summary"]) for r in same[:-1]})
        return out


def describe(entry: Record) -> str:
    """A changelog entry in words."""
    card = entry.get("card_data") or {}
    return entry.get("description") or f"{(entry.get('action') or '').capitalize()} {entry.get('quantity')} {card.get('name') or ''}".strip()


def _purchase_alone(record: Record) -> str:
    return ". The purchase alone can still be deleted, its corrections first" if record["result"].get("transaction_id") else ""


def _inverse(record: Record) -> Record:
    return {**record, "stacks": [{**s, "before": s["after"], "after": s["before"]} for s in reversed(record["stacks"])],
            "new_storages": [], "gone_storages": [s for s in record["new_storages"]],
            "changed_storages": [{**s, "before": s["after"], "after": s["before"]} for s in record.get("changed_storages") or ()]}


def _moves(record: Record) -> Optional[Moves]:
    """The printings that this operation renamed, if it is one of the catalog repair."""
    return next((Moves.load(step["data"]["moves"]) for step in record["follow"] if step["data"].get("moves")), None)


def _logged_part(record: Record) -> Record:
    """Without what only matters until the operation is finished."""
    return {k: v for k, v in record.items() if k not in ("applied", "problem", "moves", "revisions")}


def _files(record: Record) -> set:
    return {record["collection"], *(part["collection"] for part in record.get("more") or ())}


def _state(collection: Collection) -> Record:
    return {"rows": stack_rows(collection), "storages": {s.name: s.model_dump(mode="json") for s in collection.storage_definitions}}


def _difference(file: Optional[str], now: Optional[Collection], before: Record) -> Record:
    """What an operation changed in one collection."""
    if now is None:
        return {"collection": file, "stacks": [], "new_storages": [], "gone_storages": [], "changed_storages": []}
    storages, base = before["storages"], now._base_snapshot and now._base_snapshot["entries"]
    stacks = touched_stacks(before["rows"], stack_rows(now))
    # Which stack became which: the scans need it if this has to be done again after a crash.
    moves = stack_origin.moves(now, base, base, {}) if stacks and base and now._stack_keys is not None else None
    return {"collection": file, "stacks": stacks, "moves": moves,
            "new_storages": [s.model_dump(mode="json") for s in now.storage_definitions if s.name not in storages],
            "gone_storages": sorted(set(storages) - {s.name for s in now.storage_definitions}),
            "changed_storages": _changed_storages(storages, now.storage_definitions)}


def _listed(record: Record) -> bool:
    """Whether the undo list of the collection names it: also a deleted storage that was empty."""
    return any(record.get(name) for name in ("stacks", "gone_storages", "changed_storages"))


def _touches_collection(record: Record) -> bool:
    return any(record.get(name) for name in ("stacks", "new_storages", "gone_storages", "changed_storages"))


def _changed_storages(before: Dict[str, Any], now: List[StorageDefinition]) -> List[Record]:
    """Storages that are different or gone, with what undo needs to bring them back."""
    after = {s.name: s.model_dump(mode="json") for s in now}
    return [{"name": name, "place": place, "before": old, "after": after.get(name)}
            for place, (name, old) in enumerate(before.items()) if after.get(name) != old]


def _change_storages(collection: Collection, changed: List[Record]) -> None:
    places = {s.name: n for n, s in enumerate(collection.storage_definitions)}
    for one in changed:
        if one["after"] is None:
            continue  # removed below, if nothing is in it
        name, now = one["name"], places.get(one["name"])
        found = None if now is None else collection.storage_definitions[now].model_dump(mode="json")
        if found == one["after"]:
            continue
        if found != one["before"]:
            raise UndoError(f"the storage {name} was changed since")
        if now is not None:
            collection.storage_definitions[now] = StorageDefinition(**one["after"])
    for one in changed:  # brought back at its old place
        if one["after"] is not None and one["before"] is None and one["name"] not in places:
            collection.storage_definitions.insert(one["place"], StorageDefinition(**one["after"]))


def _change(collection: Collection, record: Record) -> None:
    """Take a collection from the state before ``record`` to the one after. Raises ``UndoError`` if it does not fit."""
    _change_storages(collection, record.get("changed_storages") or [])
    names = {s.name for s in collection.storage_definitions}
    collection.storage_definitions += [StorageDefinition(**s) for s in record["new_storages"] if s["name"] not in names]
    turned = [{**s, "before": s["after"], "after": s["before"]} for s in record["stacks"]]
    if turned:
        UndoService.apply_inverse(collection, {"type": "batch", "changes": [{"stacks": turned[::-1]}]})
    # A storage goes only if nothing is in it and nobody changed it.
    used = {e.storage_location for c in collection.cards for v in c.variants for e in v.entries}
    gone = {(s if isinstance(s, str) else s["name"]): s for s in record["gone_storages"]}
    collection.storage_definitions = [
        s for s in collection.storage_definitions
        if s.name not in gone or s.name in used or (isinstance(gone[s.name], dict) and gone[s.name] != s.model_dump(mode="json"))]


def _changes(record: Record) -> List[Record]:
    """The stacks as changelog entries, removals first (as ``undo_service.change_records``)."""
    before, after = {}, {}
    for number, stack in enumerate(record["stacks"]):
        for side, rows in (("before", before), ("after", after)):
            if stack[side] is not None:
                rows[str(number)] = {**stack["card_data"], **stack[side]}
    return change_records(before, after)


def _signature(path: str) -> Tuple[int, int, int]:
    info = os.stat(path)
    return info.st_ino, info.st_size, info.st_mtime_ns


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:  # tried again with the next recovery
        logger.warning("Operations: %s could not be removed: %s", path, exc)


def _truncate(path: str, size: int) -> None:
    try:
        os.truncate(path, size)
    except OSError:
        logger.error("Operations: an unfinished line in %s could not be removed", path)


_setup_hooks: List[Callable[["Operations"], None]] = []


def for_every_account(hook: Callable[["Operations"], None]) -> None:
    """Run ``hook`` on the operations of every account, those made already and those made later: for stores registered
    by a module (their functions reach each account's services themselves). A service made per account registers its
    own stores on its own account's operations instead."""
    _setup_hooks.append(hook)
    for instance in user_scope.instances_of(operations).values():
        hook(instance)


def _operations_for(root: str) -> "Operations":
    if root == user_scope.DATA_ROOT:
        made = Operations()
    else:
        from src.core.changelog_manager import changelog_manager as changelogs
        from src.core.persistence import persistence as stores

        made = Operations(os.path.join(root, "operations"), ledger=ledger_service.for_root(root), store=stores.for_root(root),
                          changelog=changelogs.for_root(root))
    for hook in list(_setup_hooks):
        hook(made)
    return made


# Multi-user: one operations log per account.
operations = user_scope.UserScoped(_operations_for)

__all__ = ["Done", "NeedsOwner", "OperationPending", "Operations", "Parts", "operations"]
