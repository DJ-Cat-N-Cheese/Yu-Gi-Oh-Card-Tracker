"""Append-only journal behind the ledger: ``data/ledger/journal.jsonl``.

One JSON object per line is one operation. It lists the records it changed with their
complete new value (``null``: removed), so the current state is the journal read from top
to bottom, nothing is ever rewritten, and undoing an operation is a new operation that
puts the previous values back. A line is written unbuffered and flushed to disk; an
operation is either in the journal completely or not at all.

Lines are numbered without gaps (``seq``) and chained: the last field, ``sum``, is a
checksum over the line and the ``sum`` of the line before. A changed, removed, added or
moved line is therefore noticed. Reading stops there: figures after it could not be
trusted. :attr:`Journal.fault` says where and why, nothing can be written, and
``repair.py`` offers the way out. Only an unfinished last line (a crash while writing,
never reported as saved) is dropped, and kept next to the journal. Lines removed from the
very end leave no trace in the file itself; the history knows them (see ``repair.py``).

Several processes may use the same journal: a writer holds :meth:`Journal.exclusive` from
reading the latest state until its line is on disk, and every process reads what others
added before it answers.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from src.core.file_locks import lock_for
from src.services.ledger.process_lock import LockTimeout, process_lock

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
Key = Tuple[str, str]  # (kind of record, id)
_SUM = re.compile(rb',"sum":"([0-9a-f]{32})"\}$')
_FIELDS = frozenset({"v", "op", "seq", "at", "name", "summary", "actor", "request_id", "fingerprint", "undoes", "result",
                     "changes", "sum"})
_VERSION = re.compile(rb'^\{"v":\d+')


class JournalError(RuntimeError):
    """The journal cannot be read or written."""

    untouched = False


class JournalUntouched(JournalError):
    """It failed before anything was written, so nothing is saved."""

    untouched = True


@dataclass
class Fault:
    """Why reading stopped. ``kind``: ``damaged``, or ``newer`` (written by a later version of the app)."""

    line: int
    kind: str
    reason: str


class JournalFault(JournalError):
    """The journal has a :class:`Fault`; everything before it can still be read."""

    def __init__(self, fault: Fault) -> None:
        self.fault = fault
        super().__init__(
            f"line {fault.line} of the ledger was written by a newer version of OpenYuGi ({fault.reason}); "
            "the data is fine, update the app to use it" if fault.kind == "newer" else
            f"line {fault.line} of the ledger is damaged ({fault.reason}); nothing was changed. "
            "Start the repair of the ledger: it shows what it can bring back before it saves anything")


class _LineProblem(ValueError):
    def __init__(self, reason: str, kind: str = "damaged") -> None:
        self.kind = kind
        super().__init__(reason)


@dataclass
class Operation:
    id: str
    seq: int
    at: str
    name: str
    summary: str
    changes: Dict[Key, Optional[Dict[str, Any]]]
    before: Dict[Key, Optional[Dict[str, Any]]] = field(default_factory=dict)  # derived, not stored
    result: Dict[str, Any] = field(default_factory=dict)
    request_id: Optional[str] = None
    fingerprint: Optional[str] = None
    undoes: Optional[str] = None
    actor: str = ""
    sum: str = ""

    def seal(self, previous: str) -> bytes:
        """The journal line of this operation (without line break), chained to the line before."""
        body = json.dumps({
            "v": SCHEMA_VERSION, "op": self.id, "seq": self.seq, "at": self.at, "name": self.name,
            "summary": self.summary, "actor": self.actor, "request_id": self.request_id,
            "fingerprint": self.fingerprint, "undoes": self.undoes, "result": self.result,
            "changes": [{"kind": k, "id": i, "value": v} for (k, i), v in self.changes.items()],
        }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.sum = chain(previous, body)
        return body[:-1] + b',"sum":"' + self.sum.encode() + b'"}'


def chain(previous: str, body: bytes) -> str:
    return hashlib.sha256(previous.encode() + body).hexdigest()[:32]


def claimed_sum(raw: bytes) -> Optional[str]:
    """The checksum a line carries, right or wrong."""
    match = _SUM.search(raw)
    return match.group(1).decode() if match else None


def read_line(raw: bytes, previous: Optional[str]) -> Operation:
    """One line as an operation. ``previous`` None: do not check the checksum (repair only)."""
    try:
        data = json.loads(raw)
    except ValueError:
        raise _LineProblem("it is not complete or not readable") from None
    if not isinstance(data, dict):
        raise _LineProblem("it is not an entry")
    claimed = claimed_sum(raw)
    if previous is not None:
        body = _SUM.sub(b"}", raw)
        if claimed is None or claimed != chain(previous, body):
            raise _LineProblem("its checksum does not fit: this line was changed, or a line before it is missing")
    if data.get("v") != SCHEMA_VERSION:
        raise _LineProblem(f"format {data.get('v')}", "newer")
    if set(data) - _FIELDS:
        raise _LineProblem("unknown details " + ", ".join(sorted(set(data) - _FIELDS)), "newer")
    try:
        if type(data["seq"]) is not int or not all(isinstance(data[k], str) for k in ("op", "at", "name")):
            raise _LineProblem("its number, id, time or name is not readable")
        return Operation(
            id=data["op"], seq=data["seq"], at=data["at"], name=data["name"], summary=str(data.get("summary") or ""),
            changes={(c["kind"], c["id"]): c["value"] for c in data["changes"]}, result=data.get("result") or {},
            request_id=data.get("request_id"), fingerprint=data.get("fingerprint"), undoes=data.get("undoes"),
            actor=data.get("actor", ""), sum=claimed or "")
    except (KeyError, TypeError, AttributeError) as exc:
        raise _LineProblem(f"{exc} is missing") from None


def newer_line(lines: Sequence[bytes], previous: Optional[str]) -> Optional[int]:
    """Index of the first line that a newer version of the app really wrote; ``None``: there is none.

    A single changed byte can look the same (``"v":3``, ``"bctor"``). So the checksum has to fit.
    A line whose checksum does not fit is damaged, unless it and every later line name a newer
    format (which may count its checksums in another way).
    """
    formats = [_format(raw) for raw in lines]
    newer_to_the_end = [False] * len(lines)
    so_far = True
    for index in range(len(lines) - 1, -1, -1):
        if formats[index] is not None:  # an unreadable line says nothing about its version
            so_far = so_far and formats[index] > SCHEMA_VERSION
            newer_to_the_end[index] = so_far
    for index, raw in enumerate(lines):
        if formats[index] is not None:
            before = previous if index == 0 else claimed_sum(lines[index - 1])
            try:
                read_line(raw, None)
            except _LineProblem as exc:
                if exc.kind == "newer":
                    if _fits(raw, before):
                        return index
                    if newer_to_the_end[index] and not _fits(_VERSION.sub(b'{"v":%d' % SCHEMA_VERSION, raw), before):
                        return index
    return None


def _fits(raw: bytes, previous: Optional[str]) -> bool:
    claimed = claimed_sum(raw)
    return claimed is not None and previous is not None and claimed == chain(previous, _SUM.sub(b"}", raw))


def _format(raw: bytes) -> Optional[int]:
    try:
        version = json.loads(raw)["v"]
    except (ValueError, KeyError, TypeError):
        return None
    return version if type(version) is int else None


class Journal:
    def __init__(self, path: str) -> None:
        self.path = path
        self._depth = 0
        self._reset()

    def _reset(self) -> None:
        self.records: Dict[Key, Dict[str, Any]] = {}
        self.operations: List[Operation] = []
        self.by_id: Dict[str, Operation] = {}
        self.undone: set = set()  # operations not in force
        self.by_request: Dict[str, Operation] = {}
        self.fault: Optional[Fault] = None
        self._signature: Optional[Tuple[int, int, int]] = None
        self._good_size = 0
        self._last_line = b""  # to recognise that a longer file is this one plus new lines

    @property
    def lock(self):
        """Keeps the threads of this process apart. Enough for reading, not for writing."""
        return lock_for(self.path)

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Keep every other thread and process from writing; read the file again inside."""
        with self.lock:
            if self._depth:
                yield
                return
            held = process_lock(self.path + ".lock")
            try:
                held.__enter__()
            except (LockTimeout, OSError) as exc:
                raise JournalUntouched(f"the ledger could not be locked for writing: {exc}") from exc
            self._depth = 1
            try:
                yield
            finally:
                self._depth = 0
                held.__exit__(None, None, None)

    def _file_signature(self) -> Optional[Tuple[int, int, int]]:
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_size, info.st_mtime_ns

    def refresh(self) -> bool:
        """Catch up with the file. ``True``: it is another file (first use, restored backup), so
        nothing derived from the old state holds. Lines another process added are just applied.
        The caller looks at :attr:`fault` afterwards.
        """
        try:
            signature = self._file_signature()
            if signature == self._signature and (signature is not None or not self.operations):
                return False
            data, start = b"", 0
            if signature is not None:
                with open(self.path, "rb") as handle:
                    if self._last_line and self._signature and signature[0] == self._signature[0]:
                        handle.seek(self._good_size - len(self._last_line))
                        if handle.read(len(self._last_line)) == self._last_line:
                            start = self._good_size
                    handle.seek(start)
                    data = handle.read()
        except OSError as exc:
            raise JournalUntouched(f"the ledger could not be read: {exc}") from exc
        if start:
            self.fault = None
        else:
            self._reset()
        self._read_lines(data, start)
        self._signature = signature
        return not start

    def _read_lines(self, data: bytes, start: int) -> None:
        offset = 0
        for raw in data.split(b"\n"):
            end = offset + len(raw) + 1
            complete = end <= len(data)
            if raw.strip():
                try:
                    op = read_line(raw, self.operations[-1].sum if self.operations else "")
                    if op.seq != self.next_seq:
                        raise _LineProblem(f"entry {op.seq} where {self.next_seq} is expected")
                except _LineProblem as exc:
                    if not complete and not _is_json(raw):
                        logger.warning("Ledger journal: ignoring an unfinished last line (%d bytes)", len(raw))
                    else:
                        self.fault = self._fault_at([r for r in data[offset:].split(b"\n") if r.strip()], exc)
                        logger.error("Ledger journal: %s", JournalFault(self.fault))
                    break
                self._apply(op)
                self._last_line = raw + (b"\n" if complete else b"")
            offset = min(end, len(data))
        self._good_size = start + offset

    def _fault_at(self, lines: List[bytes], problem: _LineProblem) -> Fault:
        line = len(self.operations) + 1
        if newer_line(lines, self.operations[-1].sum if self.operations else "") != 0:
            return Fault(line, "damaged", str(problem))
        try:
            read_line(lines[0], None)
        except _LineProblem as exc:  # names the format, not the checksum
            problem = exc
        return Fault(line, "newer", str(problem))

    def _apply(self, op: Operation) -> None:
        for key, value in op.changes.items():
            op.before[key] = self.records.get(key)
            if value is None:
                self.records.pop(key, None)
            else:
                self.records[key] = value
        self.operations.append(op)
        self.by_id[op.id] = op
        if op.request_id:
            self.by_request[op.request_id] = op
        # An operation is in force unless an undo that is itself in force points to it.
        in_force, target = True, self.by_id.get(op.undoes or "")
        while target is not None:
            in_force = not in_force
            (self.undone.discard if in_force else self.undone.add)(target.id)
            target = self.by_id.get(target.undoes or "")

    @property
    def next_seq(self) -> int:
        return self.operations[-1].seq + 1 if self.operations else 1

    def append(self, op: Operation) -> None:
        """Write ``op`` durably, then apply it. The caller holds :meth:`exclusive` and has refreshed."""
        if self.fault is not None:
            raise JournalFault(self.fault)
        data = op.seal(self.operations[-1].sum if self.operations else "") + b"\n"
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
        except OSError as exc:
            raise JournalUntouched(f"the ledger could not be saved: {exc}") from exc
        restore_to = None  # nothing to take back yet
        try:
            size = os.fstat(fd).st_size
            if size > self._good_size:
                self._set_aside(fd, size)
            restore_to = self._good_size
            if self._good_size:
                os.lseek(fd, self._good_size - 1, os.SEEK_SET)
                if os.read(fd, 1) != b"\n":
                    data = b"\n" + data
            os.lseek(fd, self._good_size, os.SEEK_SET)
            _write_all(fd, data)
            os.fsync(fd)
        except OSError as exc:
            self._signature = (-1, -1, -1)  # read the file again before trusting memory
            try:
                if restore_to is not None:
                    os.ftruncate(fd, restore_to)
                    os.fsync(fd)
            except OSError:  # an unfinished line is dropped on the next read
                logger.error("Ledger journal: could not remove an unfinished line")
            raise JournalError(f"the ledger could not be saved: {exc}") from exc
        finally:
            try:
                os.close(fd)
            except OSError as exc:  # everything is on disk already (fsync), or was cut off again
                logger.warning("Ledger journal: closing the file failed: %s", exc)
        self._apply(op)
        self._good_size += len(data)
        self._last_line = data.lstrip(b"\n")
        self._signature = self._file_signature()

    def _set_aside(self, fd: int, size: int) -> None:
        """Keep an unfinished last line in ``journal.jsonl.unfinished`` and cut it off."""
        os.lseek(fd, self._good_size, os.SEEK_SET)
        unfinished = b""
        while len(unfinished) < size - self._good_size:
            part = os.read(fd, size - self._good_size - len(unfinished))
            if not part:
                break
            unfinished += part
        keep = os.open(self.path + ".unfinished", os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o644)
        try:
            _write_all(keep, unfinished.rstrip(b"\n") + b"\n")
        finally:
            os.close(keep)
        os.ftruncate(fd, self._good_size)


def _write_all(fd: int, data: bytes) -> None:
    """Straight to the operating system: nothing stays in a buffer that could be written later."""
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _is_json(raw: bytes) -> bool:
    try:
        json.loads(raw)
        return True
    except ValueError:
        return False
