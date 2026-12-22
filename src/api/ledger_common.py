"""Shared by the ledger, sealed product and opening routes: errors, idempotency, threads."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, TypeVar

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response

from src.api.common import make_router
from src.api.errors import NOTHING_SAVED
from src.services.ledger import service as ledger
from src.services.ledger.book import LedgerError
from src.services.ledger.journal import JournalError, JournalFault
from src.services.ledger.repair import RepairRefused
from src.services.ledger.service import ConflictError, LedgerService, NotFoundError, Outcome, RevisionChanged
from src.services.sealed.openings import IncompleteOpening, MissingValues, StateChanged
from src.services.sealed.products import ProductChanged, SealedProduct, revision_of

T = TypeVar("T")

IdempotencyKey = Header(None, alias="Idempotency-Key", max_length=200,
                        description="Send the same key again to repeat a request safely")


def _sentence(text: str) -> str:
    first = text.split(" ", 1)[0]
    return text if "." in first.rstrip(".") or "_" in first else text[:1].upper() + text[1:]  # not a file or field name


def _error(status: int, code: str, message: str, **more: Any) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": _sentence(message), **more})


def nothing_saved(status: int, code: str, message: str, **more: Any) -> HTTPException:
    """An error of the server before anything was changed. A page then says "not saved" instead of "not known yet"."""
    return HTTPException(status_code=status, detail={"code": code, "message": _sentence(message), **more}, headers=NOTHING_SAVED)


REFUSALS = (NotFoundError, ConflictError, LedgerError, IncompleteOpening, MissingValues, JournalError, RepairRefused, ValueError, ArithmeticError)


def _state(product: SealedProduct) -> dict:
    return {"product": product.model_dump(mode="json"), "revision": revision_of(product)}


def refusal(exc: Exception) -> HTTPException:
    """The answer for people and programs: a sentence, and a code that says what kind of refusal it is."""
    if isinstance(exc, NotFoundError):
        return _error(404, "not_found", str(exc))
    if isinstance(exc, ProductChanged):
        return _error(409, "revision_changed", str(exc), existing_id=exc.existing_id, current={**_state(exc.now), "seen": exc.seen and _state(exc.seen)})
    if isinstance(exc, StateChanged):
        return _error(409, "state_changed", str(exc), existing_id=exc.existing_id)
    if isinstance(exc, RevisionChanged):
        return _error(409, "revision_changed", str(exc), existing_id=exc.existing_id)
    if isinstance(exc, ConflictError):
        return _error(409, "conflict", str(exc), existing_id=exc.existing_id)
    if isinstance(exc, LedgerError):
        return _error(409, "does_not_add_up", str(exc), problems=exc.problems)
    if isinstance(exc, IncompleteOpening):
        return _error(409, "not_all_recorded", str(exc), packs=exc.packs, cards=exc.cards, undecided=exc.undecided)
    if isinstance(exc, MissingValues):
        return _error(422, "missing_values", str(exc), fields=exc.fields)
    if isinstance(exc, JournalFault):
        return nothing_saved(503, f"ledger_{exc.fault.kind}", str(exc), line=exc.fault.line)
    if isinstance(exc, JournalError):
        return (nothing_saved if exc.untouched else _error)(503, "ledger_unavailable", str(exc))
    if isinstance(exc, RepairRefused):
        return _error(409, "repair_refused", str(exc))
    return _error(422, "invalid", str(exc))


async def call(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run a blocking service call in a thread (keeps the request's actor) and map its errors."""
    try:
        return await asyncio.to_thread(func, *args, **kwargs)
    except REFUSALS as exc:
        raise refusal(exc) from None


async def incomplete_reads(request: Request, response: Response, allow_incomplete: bool = Query(
        False, description="If the ledger is damaged: answer with what comes before the damaged line. "
                           "The header X-Ledger-Incomplete then names that line; figures are incomplete.")) -> None:
    """Router dependency: without it a damaged ledger answers 503 ``ledger_damaged``."""
    if not allow_incomplete or request.method != "GET":
        return
    ledger.allow_incomplete.set(True)
    fault = await call(ledger.ledger_service.fault)
    if fault is not None:
        response.headers["X-Ledger-Incomplete"] = f"line {fault.line}"


async def answer(outcome: Outcome, look: Callable[[LedgerService], T]) -> T:
    """Show what was written. A repeated request whose entry is gone by now gets its first answer again."""
    try:
        return await call(look, ledger.ledger_service)
    except HTTPException as exc:
        if exc.status_code != 404 or not outcome.replayed:
            raise
    return await call(lambda: look(ledger.ledger_service.at(outcome.operation_id)))


def ledger_router(tag: str) -> APIRouter:
    router = make_router(tag)
    router.dependencies.append(Depends(incomplete_reads))
    return router


def change_fields(outcome: Any) -> dict:
    return {"operation_id": outcome.operation_id, "replayed": outcome.replayed, "warnings": outcome.warnings}

