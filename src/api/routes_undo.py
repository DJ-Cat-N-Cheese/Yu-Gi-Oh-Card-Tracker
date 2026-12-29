"""Undo API: ``/api/v1/undo``. One undo per action, whatever stores it changed. And operations that a
crash or another program left for the owner to decide: ``/api/v1/operations``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Literal, Optional, TypeVar

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field

from src.api import common
from src.api.ledger_common import NAMES, IdempotencyKey, _error, call, card_names, ledger_router, nothing_saved
from src.core.persistence import SaveConflictError, sanitize_collection_filename
from src.core.process_lock import LockTimeout
from src.services import deck_suggestions, deck_undo, operations as combined
from src.services.deck_library import DeckDetailsUnreadable
from src.services.ledger.service import CombinedOperation, ConflictError, NotFoundError
from src.services.sealed.items import named_text
from src.services.undo_service import UndoError, UndoService

SCOPES = "scope must be collection:<file>, deck:<folder/name> or ledger"
T = TypeVar("T")
router = ledger_router("undo")


class UndoEntry(BaseModel):
    id: str = Field(description="For ``operation_id``")
    at: str
    summary: str
    affects: List[Literal["collection", "ledger", "import", "decks"]]
    possible: bool = Field(description="Whether it can be tried. Later changes that build on it can still refuse it")
    reason: str = Field("", description="Why not")
    undo_first: Optional[str] = Field(None, description="The later change of the same cards that has to be undone before")


class UndoList(BaseModel):
    operations: List[UndoEntry]


class UndoRequest(BaseModel):
    """One of the two: a certain action, or the latest one of a scope."""

    model_config = ConfigDict(extra="forbid")

    operation_id: Optional[str] = Field(None, max_length=300)
    scope: Optional[str] = Field(None, max_length=300, description="collection:<file>, deck:<folder/name> or ledger")


class UndoDone(BaseModel):
    undone_operation_id: str
    operation_id: Optional[str]
    summary: str
    replayed: bool = False
    warnings: List[str] = Field(default_factory=list)


class PendingOperation(BaseModel):
    id: str
    at: str
    summary: str
    collection: Optional[str]
    problem: Optional[str] = Field(description="Why it waits for you; null: it is finished as soon as possible")


class PendingList(BaseModel):
    operations: List[PendingOperation]


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    choice: Literal["keep", "take_back"] = Field(
        description="keep: the collection stays as it is now, the ledger entry too. take_back: the ledger entry is undone, and "
                    "every stack that still is as the operation left it goes back")


async def guarded(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """``call`` plus the errors of combined operations."""
    def work() -> T:
        try:
            return func(*args, **kwargs)
        except UndoError as exc:  # trying again changes nothing
            raise _error(409, "conflict", str(exc), field="undo_id") from None
        except SaveConflictError as exc:
            raise ConflictError(str(exc)) from None
        except combined.OperationPending as exc:
            raise (nothing_saved if exc.of_another else _error)(503, "operation_pending", str(exc)) from None
        except LockTimeout as exc:
            raise nothing_saved(503, "busy", str(exc)) from None
        except OSError as exc:
            raise nothing_saved(507, "not_saved", f"nothing was saved: {exc.strerror or exc}") from None

    return await call(work)


def _time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _affects(record: Dict[str, Any]) -> List[str]:
    return [name for name, there in (("collection", record["collection"]), ("ledger", record["ledger"]),
                                     ("import", record["subject"].startswith("import:"))) if there]


def _of_collection(filename: str, limit: int) -> List[UndoEntry]:
    known = {r["id"]: r for r in combined.operations.list(limit=1_000_000)}
    out, blockers = [], combined.operations.blockers(filename)
    for entry in reversed(combined.operations.changelog.load_history(filename)[-limit:]):
        operation = known.get(entry.get("operation_id") or "")
        name = operation["id"] if operation else f"{filename}#{entry.get('id')}"
        first = blockers.get(name) if operation else None  # a change of cards only can be undone in any order
        out.append(UndoEntry(id=name, at=_time(entry.get("timestamp") or 0), undo_first=first[0] if first else None,
                             summary=named_text(combined.describe(entry)), affects=_affects(operation) if operation else ["collection"], possible=first is None,
                             reason=f"undo \"{first[1]}\" first" if first else ""))
    return out


def _of_ledger(limit: int) -> List[UndoEntry]:
    known = {r["id"]: r for r in combined.operations.list(limit=1_000_000)}
    out: List[UndoEntry] = []
    blockers: Dict[str, Any] = {}  # by collection
    for row in combined.operations.ledger.operations(limit):
        if row["undone"] or row["undoes"]:
            continue
        operation = known.get(combined.operations.ledger.combined_id(row["id"]) or "")
        file = operation["collection"] if operation else None
        if file and file not in blockers:
            blockers[file] = combined.operations.blockers(file)
        first = blockers[file].get(operation["id"]) if file else None
        out.append(UndoEntry(id=operation["id"] if operation else row["id"], at=row["at"], summary=named_text(row["summary"] or row["name"]),
                             affects=_affects(operation) if operation else ["ledger"], possible=first is None,
                             reason=f"undo \"{first[1]}\" first" if first else "", undo_first=first[0] if first else None))
    return out


@router.get("/undo", response_model=UndoList, dependencies=NAMES)
async def list_undo(scope: str = Query(description="collection:<file>, deck:<folder/name> or ledger"), limit: int = Query(20, ge=1, le=200)) -> UndoList:
    """What can be undone, newest first."""
    kind, _, name = scope.partition(":")
    if kind == "collection" and name:
        return UndoList(operations=await guarded(lambda: _of_collection(sanitize_collection_filename(name), limit)))
    if kind == "deck" and name:
        return UndoList(operations=await guarded(lambda: _of_deck(_deck_key(name), limit)))
    if scope == "ledger":
        return UndoList(operations=await guarded(_of_ledger, limit))
    raise _error(422, "invalid", SCOPES)


def _deck_key(name: str) -> str:
    folder, _, filename = name.rpartition("/")
    clean_folder, clean_name, _ = common.persistence_manager().resolve_deck(filename, folder or "main")
    return f"{clean_folder}/{clean_name}"


def _of_deck(key: str, limit: int) -> List[UndoEntry]:
    undo = common.deck_library().undo
    rows = [(one, undo.problem(one)) for one in undo.of_deck(key, limit)]
    return [UndoEntry(id=one.id or "", at=_time(one.at / 1e9), summary=one.summary, affects=["decks"], possible=why is None, reason=why or "")
            for one, why in rows]


def _undo_decks(target: str) -> UndoDone:
    undo = common.deck_library().undo
    try:
        done = undo.undo(target)
        deck_suggestions.follow_undo(common.deck_library())
        return UndoDone(undone_operation_id=target, operation_id=done.id, summary=undo.find(target).summary)
    except deck_undo.AlreadyUndone as exc:
        raise _error(409, "already_undone", str(exc)) from None
    except deck_undo.CannotUndo as exc:
        raise ConflictError(str(exc)) from None
    except DeckDetailsUnreadable as exc:
        raise nothing_saved(503, "busy", str(exc)) from None
    except FileNotFoundError as exc:
        raise NotFoundError(str(exc)) from None


def _undo(data: UndoRequest, key: Optional[str]) -> UndoDone:
    if (data.operation_id is None) == (data.scope is None):
        raise ValueError("send either operation_id or scope")
    service, target = combined.operations, data.operation_id
    if data.scope is not None:
        kind, _, name = data.scope.partition(":")
        if kind == "collection" and name:
            name = sanitize_collection_filename(name)
            last = service.changelog.get_last_change(name)
            if last is None:
                raise NotFoundError("there is nothing to undo")
            target = last.get("operation_id") or f"{name}#{last['id']}"
        elif kind == "deck" and name:
            rows = common.deck_library().undo.of_deck(_deck_key(name), 1)
            if not rows:
                raise NotFoundError("there is nothing to undo")
            target = rows[0].id
        elif data.scope != "ledger":
            raise ValueError(SCOPES)
    if target and target.startswith(deck_undo.PREFIX) and "#" not in target:
        return _undo_decks(target)
    if target and "#" in target:
        name, _, change = target.rpartition("#")
        if not change.isdigit():
            raise NotFoundError(f"operation {target} not found")
        done = UndoService.undo_change(service.store, service.changelog, sanitize_collection_filename(name), int(change))
        if done is None:
            name = sanitize_collection_filename(name)
            if any(entry.get("undoes") == int(change) for entry in service.changelog.load_raw_history(name)):
                raise _error(409, "already_undone", "this change is undone already")
            raise NotFoundError("this change is not known here")
        return UndoDone(undone_operation_id=target, operation_id=None, summary=done[0].get("description") or "Last change")
    return undo_entry(target, key)


def undo_entry(target: Optional[str], key: Optional[str]) -> UndoDone:
    """Undo a ledger entry, or the whole operation it is a part of. ``None``: the latest of the ledger."""
    service = combined.operations
    if target is None or not target.startswith("co-"):
        try:
            done = service.ledger.undo(target, request_id=key)
            return UndoDone(undone_operation_id=done.result["id"], operation_id=done.operation_id, summary=named_text(done.result["undone"]),
                            replayed=done.replayed, warnings=done.warnings)
        except CombinedOperation as exc:
            target = exc.combined_id
    whole = service.undo(target, request_id=key)
    return UndoDone(undone_operation_id=whole.result["id"], operation_id=whole.operation_id, summary=named_text(whole.result["undone"]),
                    replayed=whole.replayed, warnings=whole.warnings)


@router.post("/undo", response_model=UndoDone, dependencies=NAMES)
async def undo(data: UndoRequest, key: Optional[str] = IdempotencyKey) -> UndoDone:
    """Take back one action completely: collection, ledger and import together, or nothing (409 with the reason)."""
    return await guarded(_undo, data, key)


@router.get("/operations/pending", response_model=PendingList)
async def pending_operations() -> PendingList:
    """Actions that were interrupted and are not finished. Normally there are none."""
    rows = await guarded(combined.operations.pending)
    if rows:
        await card_names()
    return PendingList(operations=[PendingOperation(problem=r.get("problem"), summary=named_text(r["summary"]), **{k: r[k] for k in ("id", "at", "collection")})
                                   for r in rows])


@router.post("/operations/{operation_id}/resolve", status_code=204)
async def resolve_operation(operation_id: str, data: Decision) -> None:
    """Decide about an interrupted action whose cards were changed by something else in the meantime."""
    await guarded(combined.operations.resolve, operation_id, data.choice)
