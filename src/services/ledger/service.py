"""Ledger service: record, correct and undo transactions; read lots and balances.

Every write goes through :meth:`LedgerService.run`: take the lock (threads and processes), build the new
state, derive the whole book from it, refuse it if anything does not add up, append one
journal line, record the audit entry. A ``request_id`` makes a call repeatable: the same
request again returns the first result and changes nothing.
"""

from __future__ import annotations

import contextvars
import copy
import hashlib
import json
import logging
import os
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any, Callable, Container, ContextManager, Dict, FrozenSet, Iterable, List, Literal, Optional, Set, Tuple, Type, TypeVar, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from src.core.actor_context import get_current_actor
from src.core.audit import audit
from src.core.work_done import note_replayed
from src.services import printing_names
from src.services.exchange_rates import Rate, exchange_rates, is_close
from src.services.ledger.book import Book, LedgerError, Lot, build_book, update_book
from src.services.ledger.journal import Fault, Journal, JournalFault, Key, Operation
from src.services.ledger.model import ADJUST_OUT, ESTIMATE, NEVER_ARRIVED, Extra, Hold, ItemRef, Line, Pull, Source, Transaction
from src.services.ledger.money import BASE_CURRENCY, MoneyError, parse_amount, parse_rate, real_currency
from src.services.ledger.repair import RepairLine, RepairRefused, accept_missing, history_details, missing_entries, missing_token

logger = logging.getLogger(__name__)

LEDGER_PATH = os.path.join("data", "ledger", "journal.jsonl")
MAX_INLINE_CHANGES = 20


def _no_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("an amount must be a number such as 12.34")
    return value


Amount = Annotated[Union[str, int, float], BeforeValidator(_no_bool)]
# Set by a caller who wants what comes before a damaged line, and says so to whoever reads it.
allow_incomplete: contextvars.ContextVar[bool] = contextvars.ContextVar("openyugi_ledger_incomplete", default=False)
Raw = Dict[str, Any]
M = TypeVar("M", bound=BaseModel)


class NotFoundError(KeyError):
    def __str__(self) -> str:
        return str(self.args[0]) if self.args else "not found"


class ConflictError(ValueError):
    """The request clashes with something already recorded; ``existing_id`` names it if known."""

    def __init__(self, message: str, existing_id: Optional[str] = None) -> None:
        super().__init__(message)
        self.existing_id = existing_id


class RevisionChanged(ConflictError):
    """It was changed since the caller looked at it; ``existing_id`` names it."""


def check_revision(tx: Transaction, revision: Optional[int]) -> None:
    if revision is not None and tx.revision != revision:
        raise RevisionChanged("This entry was changed since it was shown. Look at it again.", tx.id)


def with_revision(revision: Optional[int]) -> List[int]:
    """For the payload of a request; without a revision it stays what it was, so that older requests are still known."""
    return [] if revision is None else [revision]


class CombinedOperation(ConflictError):
    """This entry belongs to an operation that changed other stores too (``services/operations.py``)."""

    def __init__(self, combined_id: str) -> None:
        super().__init__("this also changed the collection or an import; undo the whole operation", combined_id)
        self.combined_id = combined_id


ORDER_TIMES = "order_times"  # ``src/services/order_times.py``
ORDER_CHANGES = "order_changes"  # ``src/services/changed_orders.py``
COMBINED = "operation:"  # request ids of entries written as part of a combined operation


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LineInput(_Input):
    id: Optional[str] = Field(None, description="On an update: the existing line this replaces")
    item: Optional[ItemRef] = None
    quantity: int = Field(1, ge=0, le=1_000_000)
    amount: Optional[Amount] = Field(None, description="Money for the whole line; leave out if unknown")
    unit_amount: Optional[Amount] = Field(None, description="Money per copy, instead of amount")
    sources: Optional[List[Source]] = Field(None, description="Lots the copies come from; default: oldest first")
    unknown_quantity: Optional[int] = Field(None, ge=0, description="Sold copies without a purchase record")
    reason: Optional[str] = None
    label: str = ""
    link: Dict[str, str] = Field(default_factory=dict)
    expected: Optional[int] = Field(None, ge=0, description="Bought copies that have not arrived yet; default: none")


class ExtraInput(_Input):
    kind: Literal["shipping", "fee", "discount", "other"]
    amount: Amount = Field(description="Positive: it cost you money. Negative: it brought in money, such as shipping the "
                                       "buyer paid. A discount always lowers the price and a fee always costs you, "
                                       "whatever sign you send; the answer shows what was stored")
    note: str = ""
    date: Optional[str] = Field(None, description="YYYY-MM-DD, if it was not paid with the rest. It is only shown: the money counts on the day of the entry")


class TransactionInput(_Input):
    type: Literal["buy", "sell", "expense", "adjust"]
    date: str = Field(description="YYYY-MM-DD")
    currency: str = Field("EUR", pattern=r"^[A-Z]{3}$")
    fx_rate: Optional[Amount] = Field(None, description="EUR for one unit of the currency. null: the rate of that day is filled in (European Central "
                                                       "Bank, or the one entered by hand). Left out of a correction, a rate that was typed stays")
    fx_source: Optional[Literal["typed"]] = Field(None, description="\"typed\": a person entered fx_rate for this entry, so it counts whatever the list says. Without it, a "
                                                                  "rate that is only sent back follows a changed day or currency, and one like that of the list counts as from there")
    lines: List[LineInput] = Field(min_length=1, max_length=5000)
    extras: List[ExtraInput] = Field(default_factory=list, max_length=50)
    platform: str = Field("", max_length=60)
    reference: Optional[str] = Field(None, max_length=120, description="Order number; recorded once per platform")
    counterparty: str = Field("", max_length=200)
    note: str = Field("", max_length=5000)


@dataclass
class Outcome:
    result: Dict[str, Any]
    operation_id: Optional[str]
    replayed: bool = False

    @property
    def warnings(self) -> List[str]:
        return list(self.result.get("warnings") or [])


FindRate = Callable[[str, str], Optional[Rate]]
Complete = Callable[[TransactionInput, "Draft"], TransactionInput]


def kind_name(key: Key) -> str:
    return f"{key[0]} {key[1]}"


def new_id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:12]}"


def fingerprint(payload: Any) -> str:
    def plain(value: Any) -> Any:
        return value.model_dump(mode="json") if isinstance(value, BaseModel) else str(value)

    raw = json.dumps(payload, sort_keys=True, default=plain, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class Draft:
    """The state a write is preparing: the saved records plus this operation's changes."""

    def __init__(self, service: "LedgerService") -> None:
        self._service = service
        self.changes: Dict[Key, Union[BaseModel, Raw, None]] = {}
        self.warnings: List[str] = []
        self.undoes: Optional[str] = None
        self.before: Optional[int] = None  # an undo: the state it goes back to is the one after so many operations
        self.seq = service.journal.next_seq
        self.now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def all(self, kind: str, model: Type[M]) -> Dict[str, M]:
        """Every record of a kind, this draft included. Read only: use :meth:`get` to change one."""
        out = dict(self._service._parsed(kind, model))
        for (changed_kind, record_id), value in self.changes.items():
            if changed_kind == kind:
                if value is None:
                    out.pop(record_id, None)
                else:
                    out[record_id] = model(**value) if isinstance(value, dict) else value  # type: ignore[assignment]
        return out

    def get(self, kind: str, record_id: str, model: Type[M]) -> M:
        """A copy of one record, to be changed and :meth:`put` back."""
        value = self.all(kind, model).get(record_id)
        if value is None:
            raise NotFoundError(f"{kind} {record_id} not found")
        return value.model_copy(deep=True)

    def put(self, kind: str, record_id: str, value: Union[BaseModel, Raw]) -> None:
        self.changes[(kind, record_id)] = value

    def remove(self, kind: str, record_id: str) -> None:
        self.changes[(kind, record_id)] = None

    def put_transaction(self, tx: Transaction) -> Transaction:
        """Store a new or changed transaction with its bookkeeping fields."""
        if not tx.seq:
            tx.seq, tx.created_at = self.seq, self.now
        elif ("tx", tx.id) not in self.changes:
            tx.revision += 1
        tx.updated_at = self.now
        self.put("tx", tx.id, tx)
        return tx

    def transactions(self) -> Dict[str, Transaction]:
        return self.all("tx", Transaction)

    def pulls(self) -> Dict[str, Pull]:
        return self.all("pull", Pull)

    def holds(self) -> Dict[str, Hold]:
        return self.all("hold", Hold)

    def book(self) -> Book:
        """The book with this draft's changes (computed anew, so ask once per write)."""
        kinds = {kind for kind, _ in self.changes}
        if not kinds & {"tx", "pull", "hold"}:
            return self._service.book()
        if "tx" not in kinds:  # only cards of opened products: what else is in the book stays as it is
            touched = set()
            for kind, model in (("pull", Pull), ("hold", Hold)):
                before, after = self._service._parsed(kind, model), self.all(kind, model)
                touched |= {rows[i].opening_id for k, i in self.changes if k == kind for rows in (before, after) if i in rows}
            quick = update_book(self._service.book(), self.transactions(), self.pulls(), self.holds(), touched)
            if quick is not None:
                return quick
        records, stored = (self.transactions(), self.pulls(), self.holds()), _links(self._service)
        try:
            return build_book(*records, stored)
        except LedgerError:
            if self.before is None:
                raise
        return build_book(*records, stored | _links(_Past(self._service, self.before)))


def _links(ledger: "LedgerService") -> Set[Tuple[str, str, str]]:
    """Which copies are taken from which lot, see :func:`build_book`."""
    try:
        lots = ledger.book().lots
    except LedgerError:  # the next change may be the one that puts it right
        return set()
    return {(line.item.key, source.lot, lots[source.lot].item.key) for tx in ledger._parsed("tx", Transaction).values()
            for line in tx.lines if line.item for source in line.sources if source.lot in lots}


class LedgerService:
    def __init__(self, path: str = LEDGER_PATH, rates: Optional[FindRate] = None) -> None:
        """``rates``: finds the exchange rate of a currency and day, for entries that name none."""
        self.journal = Journal(path)
        self.rates = rates or (lambda currency, day: None)
        self._listeners: List[Callable[[Operation], None]] = []
        self._guards: List[Callable[[Draft], None]] = []
        self._clear_cache()

    # ``services/operations.py`` sets these: nothing is corrected meanwhile, and what the catalog repair renamed since a moment.
    hold_corrections: Callable[[], ContextManager[Any]] = staticmethod(nullcontext)
    corrections: Optional[Callable[[str, Optional[str]], List[Tuple[str, Any]]]] = None

    def _clear_cache(self) -> None:
        self._models: Dict[Key, Tuple[Raw, BaseModel]] = {}
        self._kinds: Dict[str, Tuple[int, Dict[str, Any]]] = {}
        self._book: Optional[Tuple[int, Book]] = None
        self._missing: Optional[List[RepairLine]] = None  # None: this file was not compared with the history yet

    # ------------------------------------------------------------------ state
    @property
    def path(self) -> str:
        return self.journal.path

    def add_listener(self, callback: Callable[[Operation], None]) -> None:
        """Call ``callback(operation)`` after each saved operation. One saved by another process
        is passed on as soon as this process reads the ledger again."""
        self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[Operation], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def add_guard(self, guard: Callable[[Draft], None]) -> None:
        """Let ``guard(draft)`` refuse a write (undo included) by raising."""
        self._guards.append(guard)

    def _refresh(self, writing: bool = False) -> None:
        known = len(self.journal.operations)
        if self.journal.refresh():
            self._clear_cache()
        else:  # tell this process's screens what another process saved
            for op in self.journal.operations[known:]:
                self._tell(op)
        if self.journal.fault is not None and (writing or not allow_incomplete.get()):
            raise JournalFault(self.journal.fault)

    def fault(self) -> Optional[Fault]:
        """Whether the journal can be read completely, and if not, where it stops."""
        with self.journal.lock:
            token = allow_incomplete.set(True)
            try:
                self.book()
            except JournalFault as exc:  # details of a record this version does not know
                return exc.fault
            finally:
                allow_incomplete.reset(token)
            return self.journal.fault

    def missing(self) -> List[RepairLine]:
        """Entries that were saved once (the history proves it) but are not in the file: it was cut off,
        or an older copy was put back. They stay listed until they are brought back (``repair.py``) or
        the owner agrees to be without them. Compared once per file: at the first question or write."""
        with self.journal.lock:
            if self.fault() is not None:
                return []  # the repair names them together with the damage
            if self._missing is None:
                self._missing = missing_entries(self.journal.operations)
                if self._missing:
                    logger.error("Ledger: %d saved entries are missing from the file, first: %s (%s)",
                                 len(self._missing), self._missing[0].summary, self._missing[0].at)
            return list(self._missing)

    def accept_missing(self, token: str) -> None:
        """The owner wants to be without the entries of :meth:`missing`; ``token`` says which they saw."""
        with self.journal.exclusive():
            self._missing = None
            rows = self.missing()
            if not rows or missing_token(rows) != token:
                raise RepairRefused("the list of missing entries changed; look at it again")
            accept_missing(rows)
            self._missing = None

    def _tell(self, op: Operation) -> None:
        for listener in list(self._listeners):
            try:
                listener(op)
            except Exception:  # a listener must not fail a saved change
                logger.exception("Ledger listener failed")

    def _parsed(self, kind: str, model: Type[M]) -> Dict[str, M]:
        version = len(self.journal.operations)
        cached = self._kinds.get(kind)
        if cached is not None and cached[0] == version:
            return cached[1]
        out: Dict[str, M] = {}
        for key, raw in self.journal.records.items():
            if key[0] == kind:
                known = self._models.get(key)
                if known is None or known[0] is not raw:
                    try:
                        known = self._models[key] = (raw, model(**raw))
                    except ValidationError as exc:
                        first = exc.errors()[0]
                        line = max((o.seq for o in self.journal.operations if key in o.changes), default=0)
                        kind = "newer" if first["type"] == "extra_forbidden" else "damaged"
                        raise JournalFault(Fault(line, kind, f"{kind_name(key)}: {'.'.join(map(str, first['loc']))}: "
                                                             f"{first['msg']}")) from None
                out[key[1]] = known[1]  # type: ignore[assignment]
        self._kinds[kind] = (version, out)
        return out

    def records(self, kind: str, model: Type[M]) -> Dict[str, M]:
        """Every saved record of a kind. The models are shared: do not change them."""
        with self.journal.lock:
            self._refresh()
            return dict(self._parsed(kind, model))

    def book(self) -> Book:
        with self.journal.lock:
            self._refresh()
            version = len(self.journal.operations)
            if self._book is None or self._book[0] != version:
                self._book = (version, build_book(self._parsed("tx", Transaction), self._parsed("pull", Pull), self._parsed("hold", Hold)))
            return self._book[1]

    def at(self, operation_id: str) -> "LedgerService":
        """The ledger as it was right after an operation, to read only: what a repeated request answered."""
        with self.journal.lock:
            self._refresh()
            op = self.journal.by_id.get(operation_id)
            if op is None:
                raise NotFoundError(f"operation {operation_id} not found")
            return _Past(self, op.seq)

    # ------------------------------------------------------------------ writing
    def run(self, name: str, change: Callable[[Draft], Dict[str, Any]], *,
            summary: Union[str, Callable[[Dict[str, Any]], str]] = "", request_id: Optional[str] = None,
            payload: Any = None, entity: str = "ledger", action: str = "update") -> Outcome:
        """Apply one operation completely or not at all."""
        with self.journal.exclusive():
            self._refresh(writing=True)
            if self._missing is None:
                self.missing()
            mark = fingerprint([name, payload]) if request_id else None
            again = self._earlier(request_id, mark)
            if again is not None:
                return again
            draft = Draft(self)
            result = change(draft)
            if draft.warnings:
                result["warnings"] = list(draft.warnings)
            changes: Dict[Key, Optional[Raw]] = {}
            for key, value in draft.changes.items():
                raw = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
                if raw != self.journal.records.get(key):
                    changes[key] = raw
            if not changes:
                return Outcome(result, None)
            for guard in self._guards:
                guard(draft)
            book = draft.book()
            op = Operation(
                id=new_id("op-"), seq=draft.seq, at=draft.now, name=name,
                summary=summary(result) if callable(summary) else summary, changes=changes, result=result,
                request_id=request_id, fingerprint=mark, undoes=draft.undoes, actor=get_current_actor().name)
            self.journal.append(op)
            self._book = (len(self.journal.operations), book)
            self._audit(op, entity, action)
            self._tell(op)
            return Outcome(result, op.id)

    def answered(self, name: str, payload: Any, request_id: Optional[str]) -> Optional[Outcome]:
        """The first answer to a request, for callers that look at the present state before they ``run``."""
        with self.journal.lock:
            self._refresh()
            return self._earlier(request_id, fingerprint([name, payload]))

    def has_answered(self, request_id: Optional[str]) -> bool:
        """Whether :meth:`run` will answer this request id as before instead of doing something."""
        with self.journal.lock:
            self._refresh()
            earlier = self.journal.by_request.get(request_id) if request_id else None
            return earlier is not None and earlier.id not in self.journal.undone

    def _earlier(self, request_id: Optional[str], mark: Optional[str]) -> Optional[Outcome]:
        earlier = self.journal.by_request.get(request_id) if request_id else None
        if earlier is None or earlier.id in self.journal.undone:
            return None
        if earlier.fingerprint != mark:
            raise ConflictError(f"request id {request_id!r} was already used for something else", earlier.id)
        if not request_id.startswith(COMBINED):  # a part of a larger operation, finished now
            note_replayed()
        return Outcome(dict(earlier.result), earlier.id, replayed=True)

    @staticmethod
    def _audit(op: Operation, entity: str, action: str) -> None:
        before = {f"{k}/{i}": op.before[(k, i)] for k, i in op.changes if op.before[(k, i)] is not None}
        after = {f"{k}/{i}": v for (k, i), v in op.changes.items() if v is not None}
        full, details = None, history_details(op)  # enough to rebuild the journal line, see repair.py
        if len(op.changes) > MAX_INLINE_CHANGES:
            full = {"before": before, "after": after, "operation": details}
            details = {"seq": op.seq, "sum": op.sum}
            before = dict(list(before.items())[:MAX_INLINE_CHANGES])
            after = dict(list(after.items())[:MAX_INLINE_CHANGES])
        audit.record(entity, op.result.get("id") or op.id, action, before=before or None, after=after or None,
                     summary=op.summary or op.name, full_diff=full,
                     metadata={"operation_id": op.id, "records_changed": len(op.changes), "ledger": details,
                               **({"undoes": op.undoes} if op.undoes else {})})

    def _before(self, op: Operation, stay: Container[Any] = (), leave: Optional[str] = None) -> Tuple[Dict[Key, Optional[Raw]], List[str]]:
        """The records before ``op``, with their cards named as the catalog repair corrected them since, and the
        repairs that did it. ``leave``: as if this one had not been."""
        records, by = copy.deepcopy(op.before), []
        found = [(repair, moves.without(stay)) for repair, moves in (self.corrections(op.at, _combined(op)) if self.corrections else ())
                 if repair != leave]
        undone = [moves for _, moves in found if moves.undoes]
        for key, record in records.items() if undone else ():
            if record is not None:
                self._names_before(undone, key, record)
        for repair, moves in found:
            if not moves.undoes and any([moves.apply(record) for record in records.values()]):
                by.append(repair)
        return records, by

    def _names_before(self, undone: List[Any], key: Key, record: Raw) -> None:
        """The names from before the catalog repairs that were undone since."""
        from src.services.printing_moves import names_before

        def value_at(time: str) -> Optional[Raw]:
            ran = datetime.fromisoformat(time)
            return next((value for op in reversed(self.journal.operations) if key in op.changes and datetime.fromisoformat(op.at) < ran
                         and (value := op.changes[key] or op.before[key]) is not None), None)

        moves = names_before(record, undone, value_at)
        if moves is None:
            raise ConflictError("it was entered or changed after a catalog repair that was undone since, or that repair had joined several "
                                "of its printings, so nobody can say which printing it means. Enter it again with the right printing")
        moves.apply(record)

    def entered_since(self, at: str, renamed: Container[Tuple[str, str]], repairs: Container[Optional[str]],
                      count: Callable[[Any], Dict[Tuple[str, str], int]]) -> Optional[Operation]:
        """The latest entry made after ``at`` that names one of these printings and still counts. A catalog repair (``repairs``)
        or an undo only renames or brings back. ``count``: the copies per printing in a record."""
        ran = datetime.fromisoformat(at)
        with self.journal.lock:
            self._refresh()
            for op in reversed(self.journal.operations):
                if datetime.fromisoformat(op.at) < ran:
                    break
                if op.undoes or _combined(op) in repairs:
                    continue
                for key, value in op.changes.items():
                    was, now = count(op.before[key]), count(self.journal.records.get(key))
                    if any(one in renamed and copies > was.get(one, 0) and one in now for one, copies in count(value).items()):
                        return op
        return None

    def names_back(self, repair: str) -> Dict[Key, Raw]:
        """The records that came back since this repair and got its names (see :meth:`undo`), as they are without it."""
        out: Dict[Key, Raw] = {}
        for op in list(self.journal.operations):
            if repair not in op.result.get("names_from", ()):
                continue
            source, stay = self.journal.by_id[op.undoes or ""], {tuple(one) for one in op.result["names_kept"]}
            with_it, without_it = self._before(source, stay)[0], self._before(source, stay, repair)[0]
            for key in op.changes:
                now, mine, without = self.journal.records.get(key), with_it.get(key), without_it.get(key)
                if now is None or without is None or without == mine:
                    continue
                if _content(now) != _content(mine):
                    later = next(o for o in reversed(self.journal.operations) if key in o.changes)
                    raise ConflictError(f"{key[0]} {key[1]} was changed again later ({later.summary or later.name}); undo that first", later.id)
                out[key] = {**without, **({"revision": now["revision"] + 1} if "revision" in now else {})}
        return out

    def undo(self, operation_id: Optional[str] = None, *, request_id: Optional[str] = None, stay: Iterable[Tuple[Any, Any]] = (),
             also: Optional[Dict[Key, Raw]] = None) -> Outcome:
        """Take back one operation (default: the latest). Refused if later changes build on it. What comes back names its
        cards as the catalog repair corrected them since, but for the printings in ``stay``. ``also``: further records."""
        with self.hold_corrections():
            return self._undo(operation_id, request_id, frozenset(stay), also or {})

    def _undo(self, operation_id: Optional[str], request_id: Optional[str], stay: FrozenSet[Tuple[Any, Any]], also: Dict[Key, Raw]) -> Outcome:
        whole = (request_id or "").startswith(COMBINED)

        def change(draft: Draft) -> Dict[str, Any]:
            journal = self.journal
            if operation_id is None:
                op = next((o for o in reversed(journal.operations)
                           if o.id not in journal.undone and not o.undoes), None)
                if op is None:
                    raise NotFoundError("there is nothing to undo")
            else:
                op = journal.by_id.get(operation_id)
                if op is None:
                    raise NotFoundError(f"operation {operation_id} not found")
                if op.id in journal.undone:
                    raise ConflictError("this operation was already undone", op.id)
            if (op.request_id or "").startswith(COMBINED) and not whole:
                raise CombinedOperation(op.request_id[len(COMBINED):])
            for key, value in op.changes.items():
                if _content(journal.records.get(key)) != _content(value):
                    later = next(o for o in reversed(journal.operations) if key in o.changes)
                    raise ConflictError(f"{key[0]} {key[1]} was changed again later "
                                        f"({later.summary or later.name}); undo that first", later.id)
            draft.undoes, draft.before = op.id, op.seq - 1
            before, repairs = self._before(op, stay)
            for key, value in before.items():
                now = journal.records.get(key)
                if value is not None and now is not None and "revision" in value:
                    # A number seen once never stands for other content, so an old page is always noticed.
                    value = {**value, "revision": now["revision"] + 1}
                draft.changes[key] = value
            draft.changes.update(also)
            return {"id": op.id, "undone": op.summary or op.name,
                    **({"names_from": repairs, "names_kept": sorted(map(list, stay))} if repairs else {})}

        return self.run("undo", change, summary=lambda r: f"Undo: {r['undone']}", request_id=request_id,
                        payload=operation_id, action="undo")

    def blocks_undo(self, operation_id: str, also: Optional[Dict[Key, Raw]] = None) -> Optional[str]:
        """Why this operation cannot be undone now, or None. Changes nothing. ``also``: as for :meth:`undo`."""
        with self.journal.lock:
            self._refresh()
            op = self.journal.by_id[operation_id]
        before = self._before(op)[0]  # not under this lock: it comes after that of the operations
        with self.journal.lock:
            self._refresh()
            for key, value in op.changes.items():
                if _content(self.journal.records.get(key)) != _content(value):
                    later = next(o for o in reversed(self.journal.operations) if key in o.changes)
                    return f"a purchase or sale was changed since ({later.summary or later.name})"
            draft = Draft(self)
            draft.before = op.seq - 1
            draft.changes.update({**before, **(also or {})})
            try:
                draft.book()
            except LedgerError as exc:
                return f"later purchases or sales build on it: {exc}"
            return None

    def combined_id(self, operation_id: str) -> Optional[str]:
        """The operation of ``services/operations.py`` that this entry is a part of."""
        with self.journal.lock:
            op = self.journal.by_id.get(operation_id)
            return _combined(op) if op else None

    def operations(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.journal.lock:
            self._refresh()
            return [{"id": o.id, "at": o.at, "name": o.name, "summary": o.summary, "actor": o.actor,
                     "undone": o.id in self.journal.undone, "undoes": o.undoes, "records_changed": len(o.changes)}
                    for o in reversed(self.journal.operations[-limit:])]

    # ------------------------------------------------------------------ transactions
    def record(self, data: TransactionInput, *, request_id: Optional[str] = None, allow_duplicate: bool = False,
               complete: Optional[Complete] = None, revision: Optional[int] = None) -> Outcome:
        """``complete`` checks and fills in items that come from outside (``sealed/items.py``). ``revision``: how the caller
        saw the purchase that the sources name."""
        entry = data

        def change(draft: Draft) -> Dict[str, Any]:
            nonlocal entry
            if revision is not None:
                self._still_as_seen(draft, data, revision)
            entry = complete(data, draft) if complete else data
            real_currency(data.currency)
            tx = draft.put_transaction(self.prepare(draft, entry, allow_duplicate=allow_duplicate))
            return {"id": tx.id}

        return self.run(f"record {data.type}", change, summary=lambda _: _describe(entry), request_id=request_id,
                        payload=[data, allow_duplicate, *with_revision(revision)], action="create")

    @staticmethod
    def _still_as_seen(draft: Draft, data: TransactionInput, revision: int) -> None:
        purchases = {source.lot.rpartition(":")[0] for line in data.lines for source in line.sources or []}
        if len(purchases) != 1:
            raise ValueError("a revision needs sources from exactly one purchase")
        check_revision(draft.get("tx", purchases.pop(), Transaction), revision)

    def update(self, transaction_id: str, data: TransactionInput, *, revision: Optional[int] = None,
               request_id: Optional[str] = None, allow_duplicate: bool = False, complete: Optional[Complete] = None) -> Outcome:
        """Replace a transaction. Lines sent with their ``id`` keep their lot and its history."""
        entry = data

        def change(draft: Draft) -> Dict[str, Any]:
            nonlocal entry
            entry = self.correct(draft, transaction_id, data, revision=revision, allow_duplicate=allow_duplicate, complete=complete)
            return {"id": transaction_id}

        return self.run(f"correct {data.type}", change, summary=lambda _: f"Corrected: {_describe(entry)}",
                        request_id=request_id, payload=[transaction_id, data, revision, allow_duplicate])

    def correct(self, draft: Draft, transaction_id: str, data: TransactionInput, *, revision: Optional[int] = None,
                allow_duplicate: bool = False, complete: Optional[Complete] = None) -> TransactionInput:
        """The part of :meth:`update` inside an operation. Returns the completed input."""
        old = draft.get("tx", transaction_id, Transaction)
        if data.currency != old.currency:  # one that is stored already stays, however it came in
            real_currency(data.currency)
        if old.type != data.type:
            raise ConflictError(f"this is a {old.type!r} transaction; remove it and record a {data.type!r} instead")
        if revision is not None and revision != old.revision:
            raise RevisionChanged(f"changed meanwhile (now revision {old.revision}); load it again", old.id)
        entry = complete(data, draft) if complete else data
        draft.put_transaction(self.prepare(draft, entry, old=old, allow_duplicate=allow_duplicate))
        return entry

    def keep_stock(self, draft: Draft, tx: Transaction, gone: Callable[[], None], note: str) -> int:
        """Call ``gone`` to remove the purchase, and keep the sealed copies of it that the owner has: not sold, opened or lost,
        and not still on their way. Cards stay in their collection by themselves, sealed products exist in the ledger alone.
        From then on nobody knows what they cost. How many were kept."""
        lots = draft.book().lots
        have = ((line, lots.get(f"{tx.id}:{line.id}")) for line in tx.lines if line.item is not None and line.item.kind == "sealed")
        lines = [LineInput(item=line.item, label=line.label, quantity=lot.on_hand, reason="opening_balance")
                 for line, lot in have if lot is not None and lot.on_hand > 0]
        gone()
        if lines:
            draft.put_transaction(self.prepare(draft, TransactionInput(type="adjust", date=tx.date, note=note, lines=lines)))
        return sum(line.quantity for line in lines)

    def void(self, transaction_id: str, *, request_id: Optional[str] = None, keep_sealed: bool = False) -> Outcome:
        """Remove a transaction. Refused while sales or openings use its copies. ``keep_sealed``: of a purchase, the sealed
        copies on the shelf stay, see :meth:`keep_stock`."""
        def change(draft: Draft) -> Dict[str, Any]:
            transaction = draft.get("tx", transaction_id, Transaction)
            if transaction.type == "open":
                raise ConflictError("cancel the opening instead, so that its cards are released")
            def gone() -> None:
                draft.remove("tx", transaction_id)
                draft.remove(ORDER_TIMES, transaction_id)
                draft.remove(ORDER_CHANGES, transaction_id)

            kept: Dict[str, Any] = {}
            if keep_sealed and transaction.type == "buy":
                count = self.keep_stock(draft, transaction, gone, "Kept when a purchase was removed")
                kept = {"kept_sealed": count} if count else {}
            else:
                gone()
            if transaction.type == "buy" and any("import" in line.link and line.item and line.item.kind == "card" for line in transaction.lines):
                return {"id": transaction_id, **kept, "warnings": ["Any prices this purchase gave to cards already in the collection stay there."]}
            return {"id": transaction_id, **kept}

        return self.run("void", change, summary=f"Removed transaction {transaction_id}", request_id=request_id,
                        payload=transaction_id, action="delete")

    def receive(self, transaction_id: str, lines: Optional[Dict[str, int]] = None, *,
                request_id: Optional[str] = None) -> Outcome:
        """Confirm that ordered copies arrived (``line id -> copies``; default: everything)."""
        return self.run("receive", lambda draft: self.arrived(draft, transaction_id, lines),
                        summary=lambda r: f"{r['copies']} ordered copies arrived", request_id=request_id, payload=[transaction_id, lines])

    @staticmethod
    def arrived(draft: Draft, transaction_id: str, lines: Optional[Dict[str, int]]) -> Dict[str, Any]:
        """The part of :meth:`receive` inside an operation."""
        tx = draft.get("tx", transaction_id, Transaction)
        known, lots = {line.id: line for line in tx.lines}, draft.book().lots
        # Without the copies that are known never to come.
        waiting = {line_id: lots[f"{tx.id}:{line_id}"].expected if f"{tx.id}:{line_id}" in lots else 0 for line_id in known}
        wanted = waiting if lines is None else lines
        for line_id, count in wanted.items():
            if line_id not in known:
                raise NotFoundError(f"line {line_id} not found")
            if not 0 <= count <= waiting[line_id]:
                raise ConflictError(f"only {waiting[line_id]} copies of line {line_id} are still expected")
            known[line_id].expected -= count
        if any(wanted.values()):
            draft.put_transaction(tx)
        return {"id": tx.id, "copies": sum(wanted.values())}

    def prepare(self, draft: Draft, data: TransactionInput, *, old: Optional[Transaction] = None,
                allow_duplicate: bool = False) -> Transaction:
        """Turn an input into a transaction: exact amounts, line ids, lots oldest first."""
        reference = (data.reference or "").strip() or None
        platform = data.platform.strip().lower()
        if reference and not allow_duplicate:
            for other in draft.transactions().values():
                if (other.type, other.platform, other.reference) == (data.type, platform, reference) \
                        and (old is None or other.id != old.id):
                    raise ConflictError(f"{data.type} {reference} is already recorded", other.id)
        previous = {line.id: line for line in old.lines} if old else {}
        next_line = old.next_line if old else 1
        lines = []
        for given in data.lines:
            if given.id is not None and given.id not in previous:
                raise NotFoundError(f"line {given.id} not found")
            line_id = given.id
            if line_id is None:
                line_id, next_line = str(next_line), next_line + 1
            before = previous.get(line_id)
            expected = given.expected
            if expected is None:
                expected = min(before.expected, given.quantity) if before else 0
            amount = self._line_amount(given, data.currency)
            corrected = before is not None and before.amount != amount  # then it is no longer a share of an opening amount
            item, label = printing_names.stored_item(given.item, given.label)  # a corrected code is not written (#687)
            lines.append(Line(id=line_id, expected=expected, arrived=before.arrived if before else [], item=item, quantity=given.quantity,
                              amount=amount, sources=given.sources or [], unknown_quantity=given.unknown_quantity or 0,
                              reason=given.reason, label=label,
                              link={k: v for k, v in (given.link if before is None or "link" in given.model_fields_set else before.link).items() if k != ESTIMATE or not corrected}))
        tx = Transaction(
            id=old.id if old else new_id("tx-"), seq=old.seq if old else 0, revision=old.revision if old else 1,
            type=data.type, date=data.date, currency=data.currency,
            **self._rate(data, old, draft),
            lines=lines, platform=platform, reference=reference, counterparty=data.counterparty.strip(),
            note=data.note, next_line=next_line, created_at=old.created_at if old else "",
            extras=[Extra(kind=e.kind, note=e.note, date=e.date or None, amount=self._extra_amount(e, data)) for e in data.extras])
        missing = sum(1 for line in lines if line.amount is None)
        if data.type == "buy" and missing and any(e.amount for e in tx.extras):
            draft.warnings.append(f"The price of {missing} {'line is' if missing == 1 else 'lines are'} missing, so shipping, "
                                  "fees and discounts are not spread yet; they stay with the order.")
        self._allocate(draft, tx, data.lines, previous)
        for line in tx.lines:
            if line.reason != "refund" or len(line.sources) != 1:
                continue
            order = line.sources[0].lot.rpartition(":")[0]
            before = previous.get(line.id)
            if before and before.reason == "refund":
                # A correction cannot establish the scope of an unmarked historical refund.
                scope = before.link.get("refund_scope")
                if not scope or not before.link.get("refund_order"):
                    line.link.pop("refund_scope", None)
                    line.link.pop("refund_order", None)
                    continue
                if scope == "order" and before.link["refund_order"] != order:
                    raise ValueError("A shared refund cannot be moved to another order. Record a separate refund there.")
            else:
                scope = line.link.get("refund_scope", "line")
                if scope not in ("line", "order") or line.link.get("refund_order", order) != order:
                    raise ValueError("A refund must name its purchase and apply to the line or the order")
            line.link.update(refund_order=order, refund_scope=scope)
        self._warn_about_dates(draft, tx)
        return tx

    def _rate(self, data: TransactionInput, old: Optional[Transaction], draft: Draft) -> Dict[str, Optional[str]]:
        """The exchange rate and where it is from: the one somebody typed for this entry, else that of its day.

        A program that knows nothing of this sends back the rate it was given. So a rate equal to the stored one is not
        taken for a typed one: if it was from the list it follows a new day, and it never moves to another currency."""
        if data.currency == BASE_CURRENCY:
            return {}
        given = None if data.fx_rate is None else parse_rate(data.fx_rate)
        if given and data.fx_source == "typed":
            return {"fx_rate": given, "fx_source": "typed"}
        if old and old.fx_rate and old.currency != BASE_CURRENCY:
            is_listed, is_same = old.fx_source in ("ecb", "hand"), given is not None and is_close(given, old.fx_rate)
            stays = old.currency == data.currency and (old.date == data.date or not is_listed)
            if stays and (is_same or (given is None and (is_listed or "fx_rate" not in data.model_fields_set))):
                return {"fx_rate": old.fx_rate, "fx_source": old.fx_source, "fx_day": old.fx_day}
            given = None if is_same else given
        listed = self.rates(data.currency, data.date)
        if listed and (given is None or is_close(given, listed.eur)):
            return {"fx_rate": listed.eur, "fx_source": listed.source, "fx_day": listed.day}
        if given is None and old and old.fx_rate:
            draft.warnings.append(f"No exchange rate for {data.currency} on {data.date} is known, so what this entry is worth in euro is unknown.")
        return {"fx_rate": given, "fx_source": "typed"} if given else {}

    def _warn_about_dates(self, draft: Draft, tx: Transaction) -> None:
        """Copies can only leave after they came. Said, not refused: either date may be the wrong one."""
        named = {source.lot for line in tx.lines for source in line.sources}
        for lot in (self.book().lots.get(lot_id) for lot_id in named) if named else ():
            if lot is not None and lot.date > tx.date:
                draft.warnings.append(f"{lot.item.label or lot.item.key} was acquired on {lot.date}, after this entry ({tx.date}); "
                                      "check the two dates.")

    @staticmethod
    def _extra_amount(extra: ExtraInput, data: TransactionInput) -> int:
        amount = parse_amount(extra.amount, data.currency, allow_negative=True)
        if extra.kind == "fee":
            return abs(amount)
        if extra.kind == "discount":  # you paid less, or a buyer paid you less
            return abs(amount) if data.type == "sell" else -abs(amount)
        return amount

    @staticmethod
    def _line_amount(line: LineInput, currency: str) -> Optional[int]:
        if line.amount is not None and line.unit_amount is not None:
            raise MoneyError("give either the line amount or the amount per copy, not both")
        if line.unit_amount is not None:
            return parse_amount(line.unit_amount, currency) * line.quantity
        return None if line.amount is None else parse_amount(line.amount, currency)

    @staticmethod
    def _allocate(draft: Draft, tx: Transaction, inputs: List[LineInput], previous: Dict[str, Line]) -> None:
        """Pick lots for lines that did not name any: oldest first, the rest "unknown cost" (sales only).
        Copies on their way can turn out missing or cancelled, but not be sold, lost or given away."""
        open_lines: List[Tuple[Line, LineInput]] = []
        for line, given in zip(tx.lines, inputs):
            sells = tx.type == "sell"
            if line.item is None or not (sells or (tx.type == "adjust" and line.reason in ADJUST_OUT)):
                continue
            before = previous.get(line.id)
            if given.sources is not None:
                if sells and given.unknown_quantity is None:
                    line.unknown_quantity = max(0, line.quantity - sum(s.quantity for s in line.sources))
            elif before and before.item and given.unknown_quantity is None and before.quantity == line.quantity \
                    and before.item.same_item(line.item) and before.item.facets == line.item.facets:
                line.sources, line.unknown_quantity = before.sources, before.unknown_quantity
            else:
                open_lines.append((line, given))
        if not open_lines:
            return
        lots = draft.book().lots
        used = {lot.id: [lot.used - lot.never_came, lot.never_came] for lot in lots.values()}
        for sign, group in ((-1, previous.values()), (1, tx.lines)):  # an edited sale gives its copies back first
            for line in group:
                for source in line.sources:
                    if source.lot in used:
                        used[source.lot][line.reason in NEVER_ARRIVED] += sign * source.quantity
        oldest_first = sorted(lots.values(), key=lambda l: (l.date, l.seq, l.order))
        for line, given in open_lines:
            wanted, waiting = line.quantity - (given.unknown_quantity or 0), []
            lost = line.reason in NEVER_ARRIVED
            lots_of_line = [lot for lot in oldest_first if lot.date <= tx.date and line.item.accepts(lot.item)]
            on_way = [lot for lot in lots_of_line if lot.announced > used[lot.id][1]] if lost else []
            if on_way:  # what did not come was in an order that is on its way, not in one that is here
                orders = list(dict.fromkeys(lot.transaction_id for lot in on_way))
                if len(orders) > 1:
                    raise ConflictError(f"{line.item.label or line.item.key}: several purchases are on their way; name the one these "
                                        f"copies belong to: {', '.join(_purchase_name(draft, one) for one in orders)}", orders[0])
                lots_of_line = on_way + [lot for lot in lots_of_line if lot.transaction_id == orders[0]]
                draft.warnings.append(f"{line.item.label or line.item.key}: taken from {_purchase_name(draft, orders[0])}, "
                                      "which is still on its way")
            for place, lot in enumerate(lots_of_line):
                taken, never = used[lot.id]
                left = lot.quantity - taken - never
                on_hand = lot.quantity - taken - max(never, lot.announced)
                take = min(wanted, left if lost else on_hand)
                if place < len(on_way):  # what has arrived of this order comes after all that has not
                    take = min(take, lot.announced - never)
                if take > 0:
                    same = next((source for source in line.sources if source.lot == lot.id), None)
                    if same is None:
                        line.sources.append(Source(lot=lot.id, quantity=0))
                    (same or line.sources[-1]).quantity += take
                    used[lot.id][lost] += take
                    wanted -= take
                if not lost and left > on_hand:
                    waiting.append((lot, left - max(on_hand, 0)))
            if wanted <= 0:
                continue
            name = line.item.label or line.item.key
            if waiting:
                raise ConflictError(f"{name}: only {line.quantity - wanted} of {line.quantity} copies have arrived, "
                                    f"{sum(count for _, count in waiting)} are still on their way; confirm first that they arrived",
                                    waiting[0][0].transaction_id)
            if on_way:
                raise ConflictError(f"{name}: {_purchase_name(draft, orders[0])} has only {line.quantity - wanted} of {line.quantity} "
                                    "copies; name the purchase of the others", orders[0])
            if tx.type != "sell":
                raise LedgerError([f"{name}: only {line.quantity - wanted} of {line.quantity} copies have a purchase "
                                   "record on that date"])
            if given.unknown_quantity is not None:
                raise LedgerError([f"{name}: {wanted} more of the sold copies have no purchase record on that date"])
            line.unknown_quantity = wanted
            draft.warnings.append(f"{name}: {wanted} of {line.quantity} sold copies have no matching purchase record; "
                                  "their cost is unknown and they stay out of profit")

    # ------------------------------------------------------------------ reading
    def get(self, transaction_id: str) -> Transaction:
        tx = self.records("tx", Transaction).get(transaction_id)
        if tx is None:
            raise NotFoundError(f"transaction {transaction_id} not found")
        return tx

    def list(self, *, type: Optional[str] = None, since: Optional[str] = None, until: Optional[str] = None,
             query: Optional[str] = None) -> List[Transaction]:
        needle = (query or "").strip().lower()
        out = []
        for tx in self.records("tx", Transaction).values():
            if (type and tx.type != type) or (since and tx.date < since) or (until and tx.date > until):
                continue
            if needle:
                text = [tx.counterparty, tx.reference or "", tx.note, tx.platform]
                text += [part for line in tx.lines for part in (line.label, line.item.label if line.item else "")]
                if not any(needle in part.lower() for part in text):
                    continue
            out.append(tx)
        return sorted(out, key=lambda t: (t.date, t.seq), reverse=True)

    def described(self, kind: str, key: str) -> Optional[ItemRef]:
        """An item of this key as an entry has it: that says more than the key alone."""
        lines = (line.item for tx in self.records("tx", Transaction).values() for line in tx.lines if line.item)
        pulled = (pull.item for pull in self.records("pull", Pull).values())
        return next((item for items in (lines, pulled) for item in items if (item.kind, item.key) == (kind, key) and item.info), None)

    def lots(self, *, kind: Optional[str] = None, key: Optional[str] = None, only_open: bool = False,
             item: Optional[ItemRef] = None) -> List[Lot]:
        """Lots, oldest first. ``key`` or ``item``: of this one, also under another key; see :meth:`ItemRef.same_item`."""
        wanted = item or (None if key is None else self.described(kind or "card", key) or ItemRef(kind=kind or "card", key=key))
        return sorted((lot for lot in self.book().lots.values()
                       if (kind is None or lot.item.kind == kind) and (wanted is None or lot.item.key == key or lot.item.same_item(wanted))
                       and (not only_open or lot.remaining > 0)), key=lambda l: (l.date, l.seq, l.order))


class _Past(LedgerService):
    """Read-only state after one operation; built in memory, so for single answers only."""

    def __init__(self, ledger: LedgerService, seq: int) -> None:
        super().__init__(ledger.path)
        for op in ledger.journal.operations[:seq]:
            for key, value in op.changes.items():
                if value is None:
                    self.journal.records.pop(key, None)
                else:
                    self.journal.records[key] = value

    def _refresh(self, writing: bool = False) -> None:
        if writing:
            raise ConflictError("the past cannot be changed")


def _purchase_name(draft: Draft, transaction_id: str) -> str:
    tx = draft.get("tx", transaction_id, Transaction)
    return f"the purchase of {tx.date}" + "".join(f", {part}" for part in (tx.counterparty, tx.reference) if part) + f" ({tx.id})"


def _combined(op: Operation) -> Optional[str]:
    return op.request_id[len(COMBINED):] if op.request_id and op.request_id.startswith(COMBINED) else None


def _content(record: Optional[Raw]) -> Optional[Raw]:
    return None if record is None else {k: v for k, v in record.items() if k != "revision"}


def _describe(data: TransactionInput) -> str:
    if not data.lines:
        return data.counterparty or data.reference or "an order without items"
    first = data.lines[0]
    name = (first.item.label or first.item.key) if first.item else first.label or "costs"
    more = f" and {len(data.lines) - 1} more" if len(data.lines) > 1 else ""
    verb = {"buy": "Bought", "sell": "Sold", "expense": "Expense"}.get(data.type) \
        or (first.reason or "adjusted").replace("_", " ").capitalize()
    return f"{verb} {f'{first.quantity}x ' if first.item and first.quantity else ''}{name}{more}"


ledger_service = LedgerService(rates=exchange_rates.find)
