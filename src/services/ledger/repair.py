"""The way out of a damaged ledger. Shows what it would do; saves only what was shown.

Every operation is also in the history (``data/audit``), with the checksum of its journal
line. Damaged or missing lines are rebuilt from there. The history can know several
continuations of the same entry (a backup was tried out, then the newer file put back), so
one is taken only if the file itself confirms it: the next readable line, or the checksum a
damaged line still carries, follows from it. If nothing in the file decides, the owner does.

What cannot be brought back is lost: its place is kept by an empty entry, the entries after
it stay (each holds complete values). A readable entry never disappears without its own row
and the owner's yes. The damaged file is never deleted, only moved aside.

The history also shows entries that are missing from a file without any damage (cut off at
the end, an older copy put back): :func:`missing_entries`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Literal, Mapping, Optional, Set, Tuple

from pydantic import ValidationError

from src.core.audit import AuditLog, audit
from src.services.ledger.book import LedgerError, build_book
from src.services.ledger.journal import (
    Journal, JournalError, Operation, _LineProblem, _write_all, claimed_sum, newer_line, read_line,
)
from src.services.ledger.model import Hold, Pull, Transaction

logger = logging.getLogger(__name__)

Mode = Literal["restore", "cut"]
LOST = "lost entry"
_NUMBER = re.compile(rb'"seq":\d+,')
MAX_GAP = 100  # so many entries may be missing before a last line that nothing else confirms
MAX_LINES_LOST = 100_000  # a larger jump is a damaged number


@dataclass
class Candidate:
    """An entry of the history that could belong in a place of the file; nothing in the file says so."""

    operation_id: str
    summary: str
    at: str


@dataclass
class RepairLine:
    """An entry that is not simply kept."""

    seq: int
    status: Literal["restored", "lost", "unproven", "removed", "missing"]
    summary: str
    at: str = ""
    note: str = ""
    operation_id: str = ""
    candidates: List[Candidate] = field(default_factory=list)


@dataclass
class Proposal:
    state: Literal["ok", "damaged", "newer"]
    mode: Mode
    reason: str = ""
    line: Optional[int] = None
    kept: int = 0
    changed: List[RepairLine] = field(default_factory=list)
    later: List[RepairLine] = field(default_factory=list)  # saved once according to the history, but not in this file
    problems: List[str] = field(default_factory=list)  # why the result would not add up
    balance: Dict[str, int] = field(default_factory=dict)
    data: bytes = b""
    learn: List[str] = field(default_factory=list, repr=False)  # lines the history does not know with this checksum

    @property
    def token(self) -> str:
        seen = json.dumps([[line.seq, line.status, line.operation_id] for line in self.changed + self.later]).encode()
        return hashlib.sha256(self.data + seen).hexdigest()[:20]

    @property
    def lost(self) -> int:
        return sum(1 for line in self.changed if line.status in ("lost", "unproven", "removed"))

    @property
    def can_save(self) -> bool:
        return self.state == "damaged" and not self.problems


def history_details(op: Operation) -> Dict[str, Any]:
    """What the history needs besides before and after to rebuild the journal line exactly."""
    return {"seq": op.seq, "sum": op.sum, "op": op.id, "at": op.at, "name": op.name, "summary": op.summary, "actor": op.actor,
            "request_id": op.request_id, "fingerprint": op.fingerprint, "undoes": op.undoes, "result": op.result,
            "keys": [list(key) for key in op.changes]}


@dataclass
class _Entry:
    seq: int
    sum: str
    operation_id: str
    load: Callable[[], Optional[Operation]]


class _History:
    """Operations found in the history. One operation can be there with several checksums (after a repair)."""

    def __init__(self, log: AuditLog) -> None:
        self.log = log
        self.by_seq: Dict[int, List[_Entry]] = {}
        self.known: Set[Tuple[int, str]] = set()
        self.accepted: Set[str] = set()  # ids of operations the owner agreed to be without
        self._children: Dict[Tuple[int, str], List[Operation]] = {}
        for entry in log.iter_entries():
            metadata = entry.get("metadata") or {}
            details = metadata.get("ledger")
            if metadata.get("ledger_repair"):
                self._learned(entry)
            elif isinstance(details, dict) and isinstance(details.get("seq"), int) and isinstance(details.get("sum"), str):
                self._add(_Entry(details["seq"], details["sum"], str(metadata.get("operation_id") or details.get("op") or ""),
                                 lambda entry=entry: self._load(entry)))

    def _add(self, entry: _Entry) -> None:
        self.known.add((entry.seq, entry.sum))
        self.by_seq.setdefault(entry.seq, []).append(entry)

    def _learned(self, entry: Mapping[str, Any]) -> None:
        """What an earlier repair or answer of the owner left behind."""
        try:
            blob = self.log.load_blob(entry) or {}
            self.accepted.update(blob.get("accepted") or [])
            for text in blob.get("lines") or []:
                op = read_line(text.encode("utf-8"), None)
                self._add(_Entry(op.seq, op.sum, op.id, lambda text=text: _readable(text.encode("utf-8"))))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            logger.warning("Ledger repair: an earlier repair in the history cannot be read: %s", exc)

    def _load(self, entry: Mapping[str, Any]) -> Optional[Operation]:
        details, after = entry["metadata"]["ledger"], entry.get("after") or {}
        try:
            if "keys" not in details:
                blob = self.log.load_blob(entry) or {}
                details, after = blob["operation"], blob["after"]
            return Operation(id=details["op"], seq=details["seq"], at=details["at"], name=details["name"],
                             summary=details["summary"], changes={(k, i): after.get(f"{k}/{i}") for k, i in details["keys"]},
                             result=details["result"], request_id=details["request_id"], fingerprint=details["fingerprint"],
                             undoes=details["undoes"], actor=details["actor"], sum=details["sum"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def children(self, seq: int, previous: str) -> List[Operation]:
        """Every operation with this number that continues the chain after ``previous``, proven by its checksum."""
        key = (seq, previous)
        if key not in self._children:
            found = []
            for entry in self.by_seq.get(seq, []):
                op = entry.load()
                if op is not None:
                    op.seal(previous)
                    if op.sum == entry.sum:
                        found.append(op)
            self._children[key] = found
        return self._children[key]

    def claimed(self, seq: int, sum_: Optional[str]) -> Optional[Operation]:
        """The operation with this number and checksum. Not proven: what came before it is not known."""
        entry = next((e for e in self.by_seq.get(seq, []) if e.sum == sum_), None)
        return entry.load() if entry else None

    def all(self, seq: int) -> List[Operation]:
        return [op for op in (entry.load() for entry in self.by_seq.get(seq, [])) if op is not None]


def _readable(raw: bytes) -> Optional[Operation]:
    """The entry as the line has it, whether or not its checksum fits."""
    try:
        return read_line(raw, None)
    except _LineProblem:
        return None


def _proves(raw: bytes, previous: str) -> bool:
    try:
        read_line(raw, previous)
        return True
    except _LineProblem:
        return False


def _same(one: Operation, other: Operation) -> bool:
    return history_details(one) == history_details(other) and one.changes == other.changes


def _lost(seq: int, at: str) -> Operation:
    """``at``: the time of the entry before. Not the current time: the same proposal must come out again when it is saved."""
    return Operation(id=f"op-lost-{seq}", seq=seq, at=at, name=LOST, summary="This entry could not be restored", changes={})


@dataclass
class _Rebuilt:
    """The file as it will be."""

    ops: List[Operation]
    lines: List[bytes]

    @property
    def sum(self) -> str:
        return self.ops[-1].sum if self.ops else ""

    def add(self, op: Operation, raw: Optional[bytes] = None) -> None:
        """``raw``: the line as it is, usable while nothing before it changed."""
        if raw is not None and _proves(raw, self.sum):
            self.lines.append(raw)
        else:
            op.seq = len(self.ops) + 1
            self.lines.append(op.seal(self.sum))
        self.ops.append(op)


def propose(path: str, mode: Mode = "restore", log: AuditLog = audit, include_later: bool = False,
            choose: Optional[Mapping[int, str]] = None) -> Proposal:
    """What a repair would do. ``cut`` keeps only what comes before the first damaged line. ``choose``:
    the owner's pick (entry number -> operation id) where the history has candidates and the file does not decide."""
    journal = Journal(path)
    journal.refresh()
    fault = journal.fault
    out = Proposal("ok" if fault is None else "damaged" if fault.kind == "damaged" else "newer", mode)
    try:
        with open(path, "rb") as handle:
            raw_lines = [raw for raw in handle.read().split(b"\n") if raw.strip()]
    except FileNotFoundError:
        raw_lines = []
    good = len(journal.operations)
    file = _Rebuilt(list(journal.operations), raw_lines[:good])
    rest = raw_lines[good:] if fault is not None else []
    if fault is not None:
        out.reason, out.line = fault.reason, fault.line
        newer = newer_line(rest, file.sum)
        if newer is not None:
            out.state = "newer"
            if newer:
                out.reason = f"line {good + newer + 1} was written by a newer version"
            return out

    history = _History(log)
    # Checksums an entry of the result had in the file or has in the history: what may follow it.
    origins: Dict[str, Set[str]] = {}
    if mode == "cut":
        for raw in rest:
            op = _readable(raw)
            out.changed.append(RepairLine(0, "removed", "unreadable line") if op is None else _row(op, "removed"))
    else:
        _Repair(out, file, rest, history, choose or {}, origins).run()

    gone = {line.operation_id for line in out.changed if line.status == "removed"}
    missing = [m for m in _missing(file.ops, history, origins) if m.op.id not in gone]
    if mode == "restore" and include_later and missing:
        missing = _append(missing, file, out)
    note = "the history knows it; after the cut it counts as removed" if mode == "cut" and rest else "saved once, but not in this file"
    out.later += [_row(m.op, "missing", m.note or note) for m in missing]
    out.kept = len(file.ops) - sum(1 for line in out.changed if line.status != "removed")
    out.data = b"".join(line + b"\n" for line in file.lines)
    out.learn = [line.decode("utf-8") for op, line in zip(file.ops, file.lines) if (op.seq, op.sum) not in history.known]
    out.problems, out.balance = _check(file.ops)
    return out


def _row(op: Operation, status: Any, note: str = "", seq: Optional[int] = None) -> RepairLine:
    return RepairLine(op.seq if seq is None else seq, status, op.summary or op.name, op.at, note, op.id)


class _Repair:
    """Goes through the lines from the first damaged one on."""

    def __init__(self, out: Proposal, file: _Rebuilt, rest: List[bytes], history: _History, choose: Mapping[int, str],
                 origins: Dict[str, Set[str]]) -> None:
        self.out, self.file, self.rest, self.history, self.choose, self.origins = out, file, rest, history, choose, origins
        self.ops = [_readable(raw) for raw in rest]
        self.claims = [claimed_sum(raw) for raw in rest]
        self.ids = {op.id for op in file.ops}
        self.known: Optional[str] = file.sum  # checksum of the original line before; None: not known
        self.position = 0
        self._nothing_after: Set[str] = set()  # chains that no line of the file confirms

    @property
    def seq(self) -> int:
        return len(self.file.ops) + 1

    def run(self) -> None:
        while self.position < len(self.rest):
            raw, op = self.rest[self.position], self.ops[self.position]
            if op is not None and op.seq == self.seq and self.known is not None and _proves(raw, self.known):
                self._keep(op, raw)
                self.position += 1
            elif not self._confirmed():
                self._undecided()

    # ------------------------------------------------------------------ taking entries over
    def _keep(self, op: Operation, raw: Optional[bytes] = None) -> None:
        self.known = op.sum
        self.ids.add(op.id)
        self.origins.setdefault(op.id, set()).add(op.sum)
        self.file.add(op, raw)

    def _use(self, op: Operation, status: Any, note: str, candidates: Iterable[Operation] = ()) -> None:
        self.out.changed.append(_row(op, status, note, self.seq))
        self.out.changed[-1].candidates = [Candidate(c.id, c.summary or c.name, c.at) for c in candidates if c.id != op.id]
        self._keep(_copy(op))

    def _drop(self, op: Operation) -> None:
        self.out.changed.append(_row(op, "removed", "this entry is there twice" if op.id in self.ids else
                                     "readable, but it does not follow from the entries before it"))

    # ------------------------------------------------------------------ the file confirms a continuation
    def _confirmed(self) -> bool:
        """Find the first line that follows from what the history knows after the last good entry, and
        fill in the entries up to it. That line proves them: its checksum covers everything before."""
        if self.known is None or self.known in self._nothing_after:
            return False
        first = self.seq
        found: Dict[Tuple[int, str], Tuple[Optional[Operation], Optional[str]]] = {(first - 1, self.known): (None, None)}
        by_seq: Dict[int, List[str]] = {first - 1: [self.known]}
        by_sum: Dict[str, int] = {}
        queue = [(first, self.known)]
        for seq, previous in queue:  # grows while it runs
            for op in self.history.children(seq, previous):
                if (seq, op.sum) not in found:
                    found[(seq, op.sum)] = (op, previous)
                    by_seq.setdefault(seq, []).append(op.sum)
                    by_sum[op.sum] = seq
                    queue.append((seq + 1, op.sum))
        for index in range(self.position, len(self.rest)):
            op, claim = self.ops[index], self.claims[index]
            before = None if op is None else next(
                (s for s in by_seq.get(op.seq - 1, []) if _proves(self.rest[index], s)), None)
            if before is not None:
                end, stop = (op.seq - 1, before), index
            elif claim in by_sum:  # the damaged line still carries the checksum of the right entry
                end, stop = (by_sum[claim], claim), index + 1
            else:
                continue
            chain: List[Operation] = []
            step, previous = found[end]
            while step is not None:
                chain.append(step)
                step, previous = found[(end := (end[0] - 1, previous))]
            self._fill(chain[::-1], stop)
            return True
        self._nothing_after.update(sum_ for _, sum_ in found)
        return False

    def _fill(self, chain: List[Operation], stop: int) -> None:
        """Put ``chain`` in the place of the lines up to ``stop``."""
        between = range(self.position, stop)
        there = {op.id: op for op in (self.ops[i] for i in between) if op is not None}
        for op in chain:
            changed = op.id in there and not _same_content(there[op.id], op)
            self._use(op, "restored", "the line was changed; the history has it as it was written" if changed else
                      "rebuilt from the history")
        after = self.ops[stop] if stop < len(self.ops) else None
        used, unreadable = set(), 0
        for index in between:
            op = self.ops[index]
            if op is None:
                unreadable += 1
            elif op.id in {o.id for o in chain} and op.id not in used:
                used.add(op.id)  # this is the line that was brought back
            else:
                if after is not None and op.id == after.id:
                    self.ids.add(op.id)
                self._drop(op)
        for _ in range(unreadable - (len(chain) - len(used))):
            self.out.changed.append(RepairLine(0, "removed", "unreadable line", note="no entry is missing in its place"))
        self.position = stop

    # ------------------------------------------------------------------ the file does not decide
    def _undecided(self) -> None:
        raw, op, seq = self.rest[self.position], self.ops[self.position], self.seq
        claim = self.claims[self.position]
        number_fixed = _NUMBER.sub(b'"seq":%d,' % seq, raw, count=1)
        if op is not None and self.known is not None and _proves(number_fixed, self.known):
            self.position += 1
            self._use(read_line(number_fixed, self.known), "restored", f"only its number was damaged ({op.seq}); the checksum fits again")
            return
        following = next((o for o in self.ops[self.position + 1:] if o is not None), None)
        role = "unreadable" if op is None else self._role(op, following)
        if role == "extra":
            self._drop(op)
            self.position += 1
            return
        candidates = [c for c in (self.history.all(seq) if self.known is None else self.history.children(seq, self.known))
                      if c.id not in self.ids]
        picked = next((c for c in candidates if c.id == self.choose.get(seq)), None)
        if picked is not None:
            if role == "here" and op.id != picked.id:
                self._drop(op)
            if role != "later":
                self.position += 1
            self._use(picked, "unproven", "chosen by you from the history", candidates)
            return
        same = self.history.claimed(seq, claim) if role != "later" else None
        if same is not None and same.id not in self.ids:
            self.position += 1
            if op is not None and _same(op, same):
                self._keep(op)  # file and history agree
            else:
                if op is not None and op.id != same.id:
                    self._drop(op)
                self._use(same, "unproven", "taken from the history, which has it with the checksum of this line; not provable, "
                          "because an entry before it is lost")
            return
        written = next((c for c in candidates if op is not None and c.id == op.id), None)
        if written is not None:
            self.position += 1
            self._use(written, "unproven", "the line and its checksum were changed; this is how the history has the entry")
            return
        if role == "here":
            note = "the entry before it is lost, so it cannot be checked" if self.known is None else \
                "it was changed after it was written; compare its amounts"
            if op.seq != seq:
                note = f"its number says {op.seq}; " + note
            self.position += 1
            self._use(op, "unproven", note, candidates)
            self.known = claim
            return
        if role == "unreadable":
            self.position += 1
        if len(candidates) == 1 and following is None and role == "unreadable":
            self._use(candidates[0], "unproven", "the only entry the history knows here; the unreadable line does not "
                      "say whether it is the right one")
            return
        note = "unreadable, " if role == "unreadable" else "a line is missing here, "
        note += "and it is not in the history" if not candidates else \
            "and the history has entries for this place, but nothing in the file says which one is right"
        self._use(_lost(seq, self.file.ops[-1].at if self.file.ops else ""), "lost", note, candidates)
        self.known = claim if role == "unreadable" else None

    def _role(self, op: Operation, following: Optional[Operation]) -> str:
        """What a readable line is that does not follow from the one before: ``here`` (it belongs in this
        place), ``later`` (entries before it are missing), or ``extra``."""
        if op.id in self.ids:
            return "extra"
        if op.seq == self.seq or (following is not None and following.seq == self.seq + 1):
            return "here"  # or only its number is damaged
        if op.seq < self.seq:
            return "extra"
        missing = following.seq == op.seq + 1 if following is not None else op.seq - self.seq <= MAX_GAP
        return "later" if missing and op.seq - self.seq <= MAX_LINES_LOST else "here"


def _copy(op: Operation) -> Operation:
    """The operation keeps its number and checksum in the history; the copy may get new ones."""
    return Operation(**{**vars(op), "before": {}})


def _same_content(one: Operation, other: Operation) -> bool:
    return one.changes == other.changes and (one.name, one.at, one.result) == (other.name, other.at, other.result)


# --------------------------------------------------------------------------- entries missing without damage


@dataclass
class _Missing:
    op: Operation
    parent: str  # id of the operation before it; "": it was the first
    note: str = ""


def _missing(ops: List[Operation], history: _History, origins: Mapping[str, Set[str]]) -> List[_Missing]:
    """Entries the history proves to be saved after an entry of this file, but which are not in it."""
    ids = {op.id for op in ops}
    ends: Dict[int, Dict[str, str]] = {0: {"": ""}}  # number -> checksum -> operation id
    for op in ops:
        for sum_ in {op.sum, *origins.get(op.id, ())}:
            ends.setdefault(op.seq, {})[sum_] = op.id
    wanted: Dict[int, bool] = {}
    for seq, entries in history.by_seq.items():
        for entry in entries:
            if entry.operation_id in ids:
                ends.setdefault(seq, {})[entry.sum] = entry.operation_id
            else:
                wanted[seq] = True
    out: Dict[str, _Missing] = {}
    for seq in sorted(wanted):
        for previous, parent in list(ends.get(seq - 1, {}).items()):
            for op in history.children(seq, previous):
                if op.id not in ids:
                    ends.setdefault(seq, {})[op.sum] = op.id
                    if op.id not in history.accepted and op.name != LOST:
                        out.setdefault(op.id, _Missing(op, parent))
    return list(out.values())


def missing_entries(ops: List[Operation], log: AuditLog = audit) -> List[RepairLine]:
    return [_row(m.op, "missing", "saved once, but not in this file") for m in _missing(ops, _History(log), {})]


def missing_token(rows: Iterable[RepairLine]) -> str:
    return hashlib.sha256("\n".join(sorted(row.operation_id for row in rows)).encode()).hexdigest()[:20]


def _append(missing: List[_Missing], file: _Rebuilt, out: Proposal) -> List[_Missing]:
    """Add missing entries at the end. Not one whose records were changed again since. Returns those left out."""
    place = {op.id: index for index, op in enumerate(file.ops)}
    last_change = {key: op.id for op in file.ops for key in op.changes}
    parents = {m.op.id: m.parent for m in missing}
    left: Dict[str, _Missing] = {}
    for m in missing:
        line_of_descent, fork = {m.op.id}, m.parent
        while fork in parents:
            line_of_descent.add(fork)
            fork = parents[fork]
        until = place.get(fork, -1)
        changed = [key for key in m.op.changes if key in last_change and last_change[key] not in line_of_descent
                   and place[last_change[key]] > until]
        if m.parent in left or changed:
            m.note = "cannot be added: " + (", ".join(f"{k} {i}" for k, i in changed[:5]) + " was changed again since"
                                            if changed else "it builds on another entry that cannot be added")
            left[m.op.id] = m
            continue
        op = _copy(m.op)
        out.changed.append(_row(op, "restored", "known to the history, missing in the file", len(file.ops) + 1))
        file.add(op)
        place[op.id] = len(file.ops) - 1
        last_change.update({key: op.id for key in op.changes})
        if out.state == "ok":
            out.state, out.reason = "damaged", "saved entries are missing"
    return list(left.values())


def _check(ops: Iterable[Operation]) -> Any:
    records: Dict[Any, Any] = {}
    for op in ops:
        for key, value in op.changes.items():
            if value is None:
                records.pop(key, None)
            else:
                records[key] = value
    try:
        book = build_book({i: Transaction(**v) for (k, i), v in records.items() if k == "tx"},
                          {i: Pull(**v) for (k, i), v in records.items() if k == "pull"},
                          {i: Hold(**v) for (k, i), v in records.items() if k == "hold"})
        return [], book.balance()
    except LedgerError as exc:
        return exc.problems, {}
    except ValidationError as exc:
        return [f"a record has unexpected details: {exc.error_count()} problems"], {}


def save(journal: Journal, token: str, mode: Mode = "restore", *, accept_lost: bool = False, include_later: bool = False,
         log: AuditLog = audit, choose: Optional[Mapping[int, str]] = None) -> str:
    """Write exactly the proposal with this ``token``. Returns where the damaged file was kept."""
    with journal.exclusive():
        proposal = propose(journal.path, mode, log, include_later, choose)
        if proposal.state != "damaged":
            raise RepairRefused("the ledger needs no repair" if proposal.state == "ok" else
                                "the ledger was written by a newer version; update the app instead")
        if proposal.token != token:
            raise RepairRefused("the ledger changed since this proposal; look at it again")
        if proposal.problems:
            raise RepairRefused("the result would not add up: " + "; ".join(proposal.problems))
        if proposal.lost and not accept_lost:
            raise RepairRefused(f"{proposal.lost} entries cannot be proven or are lost; this has to be accepted")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        kept = f"{journal.path}.damaged-{stamp}"
        fresh = f"{journal.path}.repaired"
        try:
            with open(journal.path, "rb") as handle:
                _write_file(kept, handle.read())
            _write_file(fresh, proposal.data)
            os.replace(fresh, journal.path)
        except OSError as exc:
            raise JournalError(f"the repair could not be saved: {exc}") from exc
        log.record("ledger", "journal", "repair", summary=f"Repaired the ledger from line {proposal.line or 'the end'}",
                   full_diff={"lines": proposal.learn, "accepted": _agreed(proposal)},
                   metadata={"ledger_repair": True, "mode": mode, "kept_as": os.path.basename(kept), "entries": proposal.kept,
                             "changed": [f"{c.seq}: {c.status}" for c in proposal.changed][:200]})
    return kept


def _agreed(proposal: Proposal) -> List[str]:
    """What the owner said yes to being without."""
    rows = [line for line in proposal.changed if line.status == "removed"] + (proposal.later if proposal.mode == "cut" else [])
    return [line.operation_id for line in rows if line.operation_id]


def accept_missing(rows: List[RepairLine], log: AuditLog = audit) -> None:
    """The owner knows about these missing entries and wants to be without them."""
    log.record("ledger", "journal", "accept_missing", summary=f"Agreed to be without {len(rows)} missing ledger entries",
               full_diff={"accepted": [row.operation_id for row in rows]}, metadata={"ledger_repair": True})


class RepairRefused(ValueError):
    pass


def _write_file(path: str, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o644)
    try:
        _write_all(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
