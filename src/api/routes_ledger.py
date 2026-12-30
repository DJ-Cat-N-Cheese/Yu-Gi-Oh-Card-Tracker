"""Ledger API: ``/api/v1/ledger``. Transactions, lots, the balance check and undo."""

from __future__ import annotations

from datetime import date
from typing import Callable, Dict, List, Literal, Optional

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field

from src.api.common import ADMIN
from src.api.ledger_common import NAMES, IdempotencyKey, _error, answer, call, change_fields, keep_extras, ledger_router
from src.api.ledger_views import (
    BalanceOut, LedgerStatus, LotList, LotOut, OperationList, OperationOut, RemovedOut, RepairLineOut, RepairOut,
    TransactionChange, TransactionList, TransactionOut, UndoOut, eur,
)
from src.api.routes_undo import guarded, undo_entry
from src.services import purchases_service as purchases
from src.services import sales
from src.services.ledger import repair
from src.services.ledger import service as ledger
from src.services.ledger.book import Lot
from src.services.ledger.model import ItemRef
from src.services.ledger.service import Outcome, TransactionInput
from src.services.money_entries import MoneyEntries, arrives_in, only_booked
from src.services.sales import ApplyTo
from src.services.sealed.items import complete, known_item, named_text

router = ledger_router("ledger")
TransactionKind = Literal["buy", "sell", "open", "expense", "adjust"]


def _view(transaction_id: str) -> Callable[[ledger.LedgerService], TransactionOut]:
    return lambda service: TransactionOut.of(service.get(transaction_id), service.book().lots)


@router.get("/ledger/transactions", response_model=TransactionList, dependencies=NAMES)
async def list_transactions(type: Optional[TransactionKind] = None, since: Optional[date] = None,
                            until: Optional[date] = None, q: Optional[str] = None,
                            limit: int = Query(200, ge=1, le=5000), offset: int = Query(0, ge=0)) -> TransactionList:
    """Newest first."""
    def work() -> TransactionList:
        service = ledger.ledger_service
        rows = service.list(type=type, since=since and since.isoformat(), until=until and until.isoformat(), query=q)[offset:offset + limit]
        lots = service.book().lots
        return TransactionList(transactions=[TransactionOut.of(tx, lots) for tx in rows])

    return await call(work)


class RecordInput(TransactionInput):
    apply_to: Optional[ApplyTo] = Field(None, description="Sales and losses: also take the cards out of this collection, as one "
                                                          "operation with one undo")


@router.post("/ledger/transactions", response_model=TransactionChange, status_code=201, dependencies=NAMES)
async def record_transaction(data: RecordInput, allow_duplicate: bool = False,
                             revision: Optional[int] = Query(None, description="The revision of the purchase that `sources` name, as it was shown; 409 if it was changed since"),
                             key: Optional[str] = IdempotencyKey) -> TransactionChange:
    """Record a purchase, sale, expense or adjustment. Openings start at ``POST /openings``.

    An item needs `kind` and `key` only; game, label and details are filled in. 422 if there is no such product or printing.
    409 if the platform's order number is already recorded, or if copies would not add up.
    """
    entry = TransactionInput(**{name: getattr(data, name) for name in TransactionInput.model_fields})
    outcome = await guarded(sales.sale_service.record, entry, data.apply_to, request_id=key, allow_duplicate=allow_duplicate, revision=revision, complete=complete)
    return TransactionChange(**change_fields(outcome), transaction=await answer(outcome, _view(outcome.result["id"])))


@router.get("/ledger/transactions/{transaction_id}", response_model=TransactionOut, dependencies=NAMES)
async def get_transaction(transaction_id: str) -> TransactionOut:
    return await call(_view(transaction_id), ledger.ledger_service)


async def _with_collection_note(outcome: Outcome, transaction_id: str) -> dict:
    fields = change_fields(outcome)
    return {**fields, "warnings": fields["warnings"] + await call(sales.sale_service.left_behind, transaction_id)}


@router.put("/ledger/transactions/{transaction_id}", response_model=TransactionChange, dependencies=NAMES)
async def correct_transaction(transaction_id: str, data: TransactionInput, revision: Optional[int] = None,
                              allow_duplicate: bool = False, key: Optional[str] = IdempotencyKey) -> TransactionChange:
    """Replace a transaction. Send each kept line with its ``id``, and ``revision`` to notice changes made elsewhere.
    422 if it has ``extras`` and they are left out; ``[]`` empties them."""
    if "extras" not in data.model_fields_set and not await call(ledger.ledger_service.has_answered, key):  # a repeat is answered as before
        now = await call(ledger.ledger_service.get, transaction_id)
        if revision in (None, now.revision):  # else it is answered as changed meanwhile
            keep_extras(data, now.extras)
    outcome = await call(ledger.ledger_service.update, transaction_id, data, revision=revision, request_id=key,
                         allow_duplicate=allow_duplicate, complete=complete)
    fields = await _with_collection_note(outcome, transaction_id)
    return TransactionChange(**fields, transaction=await answer(outcome, _view(transaction_id)))


@router.delete("/ledger/transactions/{transaction_id}", response_model=RemovedOut)
async def remove_transaction(transaction_id: str,
                             keep_sealed: bool = Query(False, description="Of a purchase: its sealed products that are on the shelf stay, at an unknown cost"),
                             key: Optional[str] = IdempotencyKey) -> RemovedOut:
    """Remove a transaction; refused while sales or openings use its copies."""
    outcome = await call(ledger.ledger_service.void, transaction_id, request_id=key, keep_sealed=keep_sealed)
    return RemovedOut(**await _with_collection_note(outcome, transaction_id), id=transaction_id, kept_sealed=outcome.result.get("kept_sealed", 0))


class ReceiveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lines: Optional[Dict[str, int]] = Field(None, description="Line id -> copies that arrived; default: everything")


@router.post("/ledger/transactions/{transaction_id}/receive", response_model=TransactionChange, dependencies=NAMES)
async def receive_order(transaction_id: str, data: ReceiveInput,
                        key: Optional[str] = IdempotencyKey) -> TransactionChange:
    """Confirm that ordered copies arrived. Copies that never come are an ``adjust`` (``missing``, ``not_sent``).
    Cards of an import go into the collection it chose, as with ``POST /money/entries/{id}/arrived`` today; for others ``warnings`` says how."""
    tx = await call(ledger.ledger_service.get, transaction_id)
    into = await call(arrives_in, tx, data.lines)
    if into:
        outcome = await guarded(MoneyEntries(purchases.purchases_service).receive, transaction_id, data.lines, None,
                                request_id=key, collection=into)
    else:
        outcome = await call(ledger.ledger_service.receive, transaction_id, data.lines, request_id=key)
    fields = change_fields(outcome)
    fields["warnings"] = fields["warnings"] + ([] if into else only_booked(tx, data.lines, outcome.result["copies"]))
    return TransactionChange(**fields, transaction=await answer(outcome, _view(transaction_id)))


@router.get("/ledger/lots", response_model=LotList, dependencies=NAMES)
async def list_lots(kind: Optional[str] = None, key: Optional[str] = None, only_open: bool = True) -> LotList:
    """Copies from one purchase or opening at one cost, oldest first."""
    def find() -> List[Lot]:
        item = known_item(ItemRef(kind=kind or "card", key=key), ledger.ledger_service) if key else None
        return ledger.ledger_service.lots(kind=kind, key=key, only_open=only_open, item=item)

    lots = await call(find)
    return LotList(lots=[LotOut.of(lot) for lot in lots])


@router.get("/ledger/status", response_model=LedgerStatus)
async def ledger_status() -> LedgerStatus:
    """Whether the ledger can be read completely. ``newer``: the app is older than the data; nothing is wrong with it."""
    fault = await call(ledger.ledger_service.fault)
    readable = len(ledger.ledger_service.journal.operations)
    if fault is None:
        missing = await call(ledger.ledger_service.missing)
        if not missing:
            return LedgerStatus(state="ok", entries=readable)
        return LedgerStatus(state="missing_entries", entries=readable, missing=[RepairLineOut.of(m) for m in missing],
                            reason=f"{len(missing)} saved entries are not in the file", missing_token=repair.missing_token(missing))
    return LedgerStatus(state=fault.kind, line=fault.line, reason=fault.reason, entries=readable)


class AcceptMissingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(description="`missing_token` of the status the owner looked at")


@router.post("/ledger/missing/accept", response_model=LedgerStatus, dependencies=ADMIN)
async def accept_missing(data: AcceptMissingInput) -> LedgerStatus:
    """The owner wants to be without the missing entries, for example after restoring a backup on purpose."""
    await call(ledger.ledger_service.accept_missing, data.token)
    return await ledger_status()


def _repair_out(found: repair.Proposal) -> RepairOut:
    def rows(lines: List[repair.RepairLine]) -> List[RepairLineOut]:
        return [RepairLineOut.of(line) for line in lines]

    return RepairOut(state=found.state, mode=found.mode, line=found.line, reason=found.reason, token=found.token,
                     can_save=found.can_save, needs_acceptance=bool(found.lost), entries_kept=found.kept,
                     changed=rows(found.changed), missing=rows(found.later), problems=found.problems,
                     balance={name: eur(value) for name, value in found.balance.items()})


@router.get("/ledger/repair", response_model=RepairOut, dependencies=ADMIN)
async def propose_repair(mode: repair.Mode = "restore", include_later: bool = False,
                         choose: List[str] = Query([], description="The owner's pick for a row with candidates: "
                                                   "`<seq>:<operation_id>`")) -> RepairOut:
    """What a repair would bring back from the history. Changes nothing.

    ``mode=cut`` keeps only the entries before the damaged line. ``include_later`` adds entries that
    the history knows but the file does not have (after restoring a backup they are meant to be gone).
    """
    path = ledger.ledger_service.path
    return _repair_out(await call(repair.propose, path, mode, include_later=include_later, choose=_picks(choose)))


def _picks(given: List[str]) -> Dict[int, str]:
    picks = {}
    for one in given:
        number, _, operation = one.partition(":")
        if not number.isdigit() or not operation:
            raise _error(422, "invalid", "choose must look like 3:op-0123456789ab")
        picks[int(number)] = operation
    return picks


class RepairInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(description="From the proposal the owner looked at; exactly that is saved")
    mode: repair.Mode = "restore"
    include_later: bool = False
    choose: List[str] = Field(default_factory=list, max_length=1000, description="As in the proposal")
    accept_lost: bool = Field(False, description="Entries that are lost, removed or cannot be proven are accepted")


@router.post("/ledger/repair", response_model=LedgerStatus, dependencies=ADMIN)
async def save_repair(data: RepairInput) -> LedgerStatus:
    """Save the proposal. The damaged file is kept next to the ledger."""
    await call(repair.save, ledger.ledger_service.journal, data.token, data.mode, accept_lost=data.accept_lost,
               include_later=data.include_later, choose=_picks(data.choose))
    return await ledger_status()


@router.get("/ledger/balance", response_model=BalanceOut)
async def balance() -> BalanceOut:
    """Check that every known cent of cost is accounted for."""
    book = await call(ledger.ledger_service.book)
    return BalanceOut(**{name: eur(value) for name, value in book.balance().items()},
                      unknown_cost_copies=sum(lot.on_hand for lot in book.lots.values() if lot.cost is None),
                      not_spread_unknown=sum(1 for value in book.not_spread.values() if value is None))


@router.get("/ledger/operations", response_model=OperationList, dependencies=NAMES)
async def list_operations(limit: int = Query(50, ge=1, le=500)) -> OperationList:
    """What was changed, newest first; each can be undone while nothing later builds on it."""
    rows: List[dict] = await call(ledger.ledger_service.operations, limit)
    return OperationList(operations=[OperationOut(**{**row, "summary": named_text(row["summary"])}) for row in rows])


class UndoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: Optional[str] = None


@router.post("/ledger/undo", response_model=UndoOut, dependencies=NAMES)
async def undo(data: UndoInput, key: Optional[str] = IdempotencyKey) -> UndoOut:
    """Undo one operation, or the latest one. If it also changed the collection, that is undone with it."""
    done = await guarded(undo_entry, data.operation_id, key)
    return UndoOut(**done.model_dump())
