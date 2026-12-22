"""One change of several stores: collection, ledger, import draft, review. Completely, or not at all.

No file system changes two files at once, so one single write decides. Before it nothing has
changed, after it the rest is always finished, by this process or by the next one that starts:

1. Everything is worked out and checked in memory, and the new collection file is written next
   to the old one. An error or a full disk up to here changes nothing.
2. A note with the whole change goes to ``data/operations/<id>.json``.
3. **The ledger entry is written: this decides.** (Without a ledger part, step 4 does.)
4. The new collection file takes the place of the old one.
5. Changelog and import draft follow, a line goes to ``log.jsonl``, the note is removed.

Whoever finds a note (:meth:`Operations.recover`: at every start and before every operation)
looks whether the ledger has the entry. If not, the note is thrown away: nothing happened. If
it has, the missing steps are done. Each step first looks whether it was done already. If the
collection was changed by something else in between so that it fits neither the state before
nor the one after, nothing is overwritten: the operation waits for the owner (:meth:`resolve`).

Undo is an operation of its own through the same steps. Locks are always taken in the order
operations, import drafts, collection, ledger.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, ContextManager, Dict, Iterator, List, Optional, Sequence, Tuple

from src.core.actor_context import get_current_actor
from src.core.audit import _fsync_directory, audit
from src.core.audit_snapshots import collection_snapshot, record_collection_change
from src.core.changelog_manager import ChangelogManager, changelog_manager
from src.core.file_locks import lock_for
from src.core.models import Collection, StorageDefinition
from src.core.persistence import PersistenceManager, persistence
from src.core.process_lock import LockTimeout, process_lock
from src.services.ledger.journal import JournalFault
from src.services.ledger.service import COMBINED, ConflictError, LedgerService, NotFoundError, Outcome, fingerprint, ledger_service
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
                           "Throw it away in the list of imports."}
Record = Dict[str, Any]


class OperationPending(RuntimeError):
    """An operation is decided but could not be finished yet; it is finished as soon as possible."""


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


@dataclass
class Done:
    result: Dict[str, Any]
    operation_id: str
    replayed: bool = False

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
        self._reset_log()

    def add_store(self, name: str, apply: Callable[[Any], None], lock: Optional[Callable[[], ContextManager[Any]]] = None,
                  may_undo: Optional[Callable[[Record], None]] = None) -> None:
        """``apply(data)`` brings another store in step; ``data`` also names the ``operation_id``, and
        for an undo what it ``undoes``. It can be called again for the same data.
        An undo takes ``lock`` before the collection and the ledger; for the operation itself hand it to :meth:`run`.
        ``may_undo(operation)`` can refuse an undo by raising ``ConflictError``, before anything changes."""
        self._stores[name] = apply
        if lock is not None:
            self._store_locks[name] = lock
        if may_undo is not None:
            self._may_undo[name] = may_undo

    # ------------------------------------------------------------------ files
    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        path = os.path.join(self.directory, ".lock")
        with lock_for(path), process_lock(path):
            yield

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
    def list(self, collection: Optional[str] = None, limit: int = 50) -> List[Record]:
        """Newest first, without stacks; with ``undone``."""
        with lock_for(os.path.join(self.directory, ".lock")):
            self._refresh_log()
            rows = [r for r in reversed(list(self._index.values())) if collection in (None, r["collection"])]
            return [{**r, "undone": r["id"] in self._undone} for r in rows[:limit]]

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
            locks: Sequence[Callable[[], ContextManager[Any]]] = ()) -> Done:
        """Do one operation. ``prepare(collection)`` runs under every lock, checks everything, changes the
        loaded collection in memory and returns the :class:`Parts`; if it raises, nothing happens.
        The same ``request_id`` returns the first answer again. ``subject`` can be done once until undone;
        what comes before a ``#`` in it waits while another of its operations is not finished."""
        mark = fingerprint([name, payload])
        with self._exclusive():
            waiting = self._recover()
            self._refresh_log()
            if request_id:
                earlier = next((r for r in reversed(list(self._index.values())) if r["request_id"] == request_id
                                and r["state"] == "done" and r["id"] not in self._undone), None)
                if earlier is not None:
                    if earlier["fingerprint"] != mark:
                        raise ConflictError(f"request id {request_id!r} was already used for something else", earlier["id"])
                    return Done(dict(earlier["result"]), earlier["id"], replayed=True)
            for other in waiting:
                if (subject and other["subject"].partition("#")[0] == subject.partition("#")[0]) or ("problem" not in other and other["collection"] == collection):
                    raise OperationPending(f"\"{other['summary']}\" is not finished yet; {other.get('problem') or other.get('hint') or 'try again in a moment'}")
            if subject:
                done = next((r["id"] for r in self._index.values() if r["subject"] == subject and r["state"] == "done"
                             and r["id"] not in self._undone), None)
                if done:
                    raise ConflictError("this was already saved", done)
            with ExitStack() as held:
                for lock in locks:
                    held.enter_context(lock())
                if collection:
                    held.enter_context(self.store.collection_lock(collection))
                if uses_ledger:
                    held.enter_context(self.ledger.journal.exclusive())
                return self._do(name, prepare, collection, subject, request_id, mark)

    def _do(self, name: str, prepare: Callable[[Optional[Collection]], Parts], filename: Optional[str], subject: str,
            request_id: Optional[str], mark: str) -> Done:
        path = os.path.join(self.store.data_dir, filename or "")
        try:
            seen = _signature(path) if filename else None
            loaded = self.store.load_collection(filename) if filename else None
        except FileNotFoundError:
            raise ConflictError(f"the collection {filename} does not exist any more") from None
        before = stack_rows(loaded) if loaded else {}
        storages = {s.name for s in loaded.storage_definitions} if loaded else set()
        parts = prepare(loaded)
        stacks = touched_stacks(before, stack_rows(loaded)) if loaded else []
        new_storages = [s.model_dump(mode="json") for s in loaded.storage_definitions if s.name not in storages] if loaded else []
        gone_storages = sorted(storages - {s.name for s in loaded.storage_definitions}) if loaded else []
        record: Record = {
            "id": f"co-{uuid.uuid4().hex[:12]}", "at": _now(), "name": name, "summary": parts.summary or name, "state": "done",
            "actor": get_current_actor().name, "request_id": request_id, "fingerprint": mark, "subject": subject,
            "collection": filename, "stacks": stacks, "new_storages": new_storages, "gone_storages": gone_storages,
            "ledger": parts.ledger is not None, "undoes": parts.undoes, "result": parts.result, "follow": parts.follow,
            "undo_follow": parts.undo_follow, "staged": None}
        noted = False

        def decide(staged: Optional[str] = None) -> None:
            nonlocal noted
            if filename and _signature(path) != seen:  # another process; the locks only hold back this one
                raise ConflictError(f"{filename} was changed by another program meanwhile; nothing was saved, try again")
            os.makedirs(self.directory, exist_ok=True)
            record["staged"] = staged and os.path.basename(staged)
            self._write_note(record)
            noted = True
            if parts.ledger is not None:
                outcome = parts.ledger(COMBINED + record["id"])
                record["result"] = {**outcome.result, **parts.result}
                if outcome.operation_id is None:  # the ledger has nothing to change after all
                    record["ledger"] = False
                    self._write_note(record)

        with audit.batch(name, correlation_id=record["id"]) as group:
            record["group"] = group
            try:
                if stacks or new_storages or gone_storages:
                    self.store.save_collection(loaded, filename, before_replace=decide)
                    self._applied.add(record["id"])
                else:
                    decide()
            except BaseException as exc:
                if not noted:
                    raise
                self._settle(record, exc)
            else:
                self._finish_or_retry(record)
        return Done(dict(record["result"]), record["id"])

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
            self._remember_applied(record)
            self._retry_later()

    def _remember_applied(self, record: Record) -> None:
        try:
            self._write_note({**record, "applied": True})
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
        if not record["collection"] or not (record["stacks"] or record["new_storages"] or record["gone_storages"]):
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
        names = {s.name for s in collection.storage_definitions}
        for side in ("after", "before"):
            if all(now.get(_stack_key(stack["card_data"])) == stack[side] for stack in record["stacks"]):
                if record["stacks"]:
                    return side
                there = all(s["name"] in names for s in record["new_storages"]) and not names & set(record["gone_storages"])
                return "after" if there else "before"
        return "other"

    def _apply(self, record: Record) -> None:
        """Bring the collection to the state after the operation, if it is not there yet."""
        filename = record["collection"]
        if not filename or record["id"] in self._applied or record.get("applied") \
                or not (record["stacks"] or record["new_storages"] or record["gone_storages"]):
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
                self.store.save_collection(collection, filename)
            elif not audit.query(correlation_id=record["group"], entity_type="collection", limit=1)["items"]:
                earlier = collection.working_copy()  # the crash came between the file and its history
                _change(earlier, _inverse(record))
                record_collection_change(filename, collection_snapshot(earlier), collection_snapshot(collection))
        self._applied.add(record["id"])

    def _finish(self, record: Record, recovering: bool = False) -> None:
        if record["collection"]:
            _fsync_directory(self.store.data_dir)
        if record["stacks"]:
            self._to_changelog(record, recovering)
        for step in record["follow"]:
            try:
                self._stores[step["store"]]({**step["data"], "operation_id": record["id"], "undoes": record["undoes"]})
            except (OSError, LockTimeout):
                raise  # may work later
            except Exception:  # never will: what is saved must not wait for it
                logger.exception("Operation %s: %s could not follow and was left out", record["id"], step["store"])
                text = SKIPPED.get(step["store"], f"\"{step['store']}\" could not be brought up to date; everything else is done.")
                record["result"]["warnings"] = [w for w in record["result"].get("warnings") or [] if w != text] + [text]
        self._refresh_log()
        if record["id"] not in self._index:
            self._log({k: v for k, v in record.items() if k not in ("applied", "problem")})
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
        self._applied.discard(record["id"])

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
                self.ledger._audit(entry, "ledger", "create")

    def _retry_later(self) -> None:
        if self._retry is not None and self._retry.is_alive():
            return

        def again() -> None:
            self._retry = None
            try:
                self.recover()
            except Exception:
                logger.exception("Operations could not be finished; trying again")
                self._retry_later()

        self._retry = threading.Timer(RETRY_SECONDS, again)
        self._retry.daemon = True
        self._retry.start()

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
            self._finish({**record, "stacks": []}, recovering=True)

    def _take_back(self, record: Record) -> None:
        """Put back what still is as the operation left it. Safe to repeat."""
        def back(collection: Collection) -> bool:
            now = {_stack_key(row): _values(row) for row in stack_rows(collection).values()}
            mine = [s for s in record["stacks"] if now.get(_stack_key(s["card_data"])) == s["after"]]
            _change(collection, _inverse({**record, "stacks": mine}))
            return bool(mine)

        if record["collection"] in self.store.list_collections():
            self.store.update_collection(record["collection"], back)

    # ------------------------------------------------------------------ undo
    def changed_since(self, operation_id: str) -> Optional[str]:
        """Why an operation cannot be taken back exactly any more: what it wrote, also prices and dates, was changed since."""
        with lock_for(os.path.join(self.directory, ".lock")):
            old = self._full(operation_id)
        if old["collection"]:
            try:
                collection = self.store.load_collection(self._where_now(old, None))
            except (ConflictError, FileNotFoundError):
                return f"the collection {old['collection']} does not exist any more"
            now = {_stack_key(row): _values(row) for row in stack_rows(collection).values()}
            names = {f"{s['card_data'].get('name') or s['card_data']['card_id']} ({s['card_data'].get('set_code') or '?'})": None
                     for s in old["stacks"] if now.get(_stack_key(s["card_data"])) != s["after"]}
            if names:
                more = f" and {len(names) - 3} more" if len(names) > 3 else ""
                return f"changed since: {', '.join(list(names)[:3])}{more}"
        entry = self._entry(old) if old["ledger"] else None
        return self.ledger.blocks_undo(entry.id) if entry else None

    def undo(self, operation_id: str, *, filename: Optional[str] = None, request_id: Optional[str] = None) -> Done:
        """Take back every part of an operation, or none if one of them refuses."""
        with lock_for(os.path.join(self.directory, ".lock")):
            old = self._full(operation_id)
        target = self._where_now(old, filename)
        locks = [self._store_locks[name] for name in {step["store"] for step in old["undo_follow"]} if name in self._store_locks]

        def prepare(collection: Optional[Collection]) -> Parts:
            if operation_id in self._undone:
                raise ConflictError("this operation was already undone", operation_id)
            if old["undoes"] or old["state"] != "done":
                raise ConflictError("this cannot be undone; repeat the change instead", operation_id)
            for step in old["undo_follow"]:
                if step["store"] in self._may_undo:
                    self._may_undo[step["store"]](old)
            if collection is not None:
                first = self.blockers(target).get(operation_id)
                if first is not None:
                    raise ConflictError(f"later changes touched the same cards; undo \"{first[1]}\" first{_purchase_alone(old)}", first[0])
                try:
                    _change(collection, _inverse(old))
                except UndoError as exc:
                    raise ConflictError(f"{str(exc).rstrip('.')}{_purchase_alone(old)}", operation_id) from None
            entry = self._entry(old) if old["ledger"] else None
            if old["ledger"] and entry is None:
                raise ConflictError("its ledger entry was taken back already", operation_id)
            return Parts({"id": operation_id, "undone": old["summary"]}, f"Undo: {old['summary']}",
                         (lambda key: self.ledger.undo(entry.id, request_id=key)) if entry else None,
                         old["undo_follow"], undoes=operation_id)

        return self.run("undo", prepare, collection=target, request_id=request_id, payload=operation_id, uses_ledger=old["ledger"],
                        locks=locks)

    def _where_now(self, record: Record, filename: Optional[str]) -> Optional[str]:
        """The file of the operation's collection; it can have another name since."""
        if filename or not record["collection"]:
            return filename
        files = self.store.list_collections()
        if record["collection"] in files:
            return record["collection"]
        for name in files:
            if self._logged(name, record["id"]) is not None:
                return name
        raise ConflictError(f"the collection {record['collection']} does not exist any more{_purchase_alone(record)}", record["id"])

    def blockers(self, filename: str) -> Dict[str, Tuple[str, str]]:
        """``{operation id: (id, text) of the latest change that has to be undone first}``. Taking back an older
        change of a stack before a later one would leave the later one impossible to undo."""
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
        return out


def describe(entry: Record) -> str:
    """A changelog entry in words."""
    card = entry.get("card_data") or {}
    return entry.get("description") or f"{(entry.get('action') or '').capitalize()} {entry.get('quantity')} {card.get('name') or ''}".strip()


def _purchase_alone(record: Record) -> str:
    return ". The purchase alone can still be deleted, its corrections first" if record["result"].get("transaction_id") else ""


def _inverse(record: Record) -> Record:
    return {**record, "stacks": [{**s, "before": s["after"], "after": s["before"]} for s in reversed(record["stacks"])],
            "new_storages": [], "gone_storages": [s for s in record["new_storages"]]}


def _change(collection: Collection, record: Record) -> None:
    """Take a collection from the state before ``record`` to the one after. Raises ``UndoError`` if it does not fit."""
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


operations = Operations()

__all__ = ["Done", "NeedsOwner", "OperationPending", "Operations", "Parts", "operations"]
