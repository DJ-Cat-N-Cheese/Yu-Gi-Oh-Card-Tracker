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
from src.services.ledger.service import ConflictError, LedgerService, NotFoundError, Outcome
from src.services.sealed.openings import IncompleteOpening, MissingValues

T = TypeVar("T")

IdempotencyKey = Header(None, alias="Idempotency-Key", max_length=200,
                        description="Send the same key again to repeat a request safely")


def _error(status: int, code: str, message: str, **more: Any) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **more})


def nothing_saved(status: int, code: str, message: str, **more: Any) -> HTTPException:
    """An error of the server before anything was changed. A page then says "not saved" instead of "not known yet"."""
    return HTTPException(status_code=status, detail={"code": code, "message": message, **more}, headers=NOTHING_SAVED)


async def call(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run a blocking service call in a thread (keeps the request's actor) and map its errors."""
    try:
        return await asyncio.to_thread(func, *args, **kwargs)
    except NotFoundError as exc:
        raise _error(404, "not_found", str(exc)) from None
    except ConflictError as exc:
        raise _error(409, "conflict", str(exc), existing_id=exc.existing_id) from None
    except LedgerError as exc:
        raise _error(409, "does_not_add_up", str(exc), problems=exc.problems) from None
    except IncompleteOpening as exc:
        raise _error(409, "not_all_recorded", str(exc), packs=exc.packs, cards=exc.cards) from None
    except MissingValues as exc:
        raise _error(422, "missing_values", str(exc), fields=exc.fields) from None
    except JournalFault as exc:
        raise nothing_saved(503, f"ledger_{exc.fault.kind}", str(exc), line=exc.fault.line) from None
    except JournalError as exc:
        make = nothing_saved if exc.untouched else _error
        raise make(503, "ledger_unavailable", str(exc)) from None
    except RepairRefused as exc:
        raise _error(409, "repair_refused", str(exc)) from None
    except (ValueError, ArithmeticError) as exc:
        raise _error(422, "invalid", str(exc)) from None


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

