"""Exchange rates of entries that are already in the ledger: filled in where none is, and changed on request.

A saved rate never changes by itself. One that was typed for an entry is not touched here at all.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Dict, List, NamedTuple, Optional, Set

from src.services.exchange_rates import STALE, Rate
from src.services.ledger.model import Transaction
from src.services.ledger.money import BASE_CURRENCY
from src.services.ledger.service import Draft, LedgerService, Outcome

FILL, APPLY = "fill in exchange rates", "apply exchange rate"
LISTED = ("ecb", "hand")


class Affected(NamedTuple):
    """Entries whose day has this rate. ``own``: they have a typed rate, or one from before OpenYuGi noted where it is from."""

    change: List[str]
    own: int


def _missing(ledger: LedgerService) -> Dict[str, Rate]:
    found: Dict[str, Rate] = {}
    for tx in ledger.records("tx", Transaction).values():
        if tx.currency != BASE_CURRENCY and not tx.fx_rate and (rate := ledger.rates(tx.currency, tx.date)):
            found[tx.id] = rate
    return found


def without_rate(ledger: LedgerService) -> int:
    return sum(tx.currency != BASE_CURRENCY and not tx.fx_rate for tx in ledger.records("tx", Transaction).values())


def _taken_back(ledger: LedgerService) -> Set[str]:
    """Somebody undid the filling in for these: they stay without a rate until a person enters one."""
    with ledger.journal.lock:
        return {key for op in ledger.journal.operations if op.name == FILL and op.id in ledger.journal.undone for _, key in op.changes}


def _set(ledger: LedgerService, name: str, find: Callable[[], Dict[str, Rate]], summary: str) -> Outcome:
    def change(draft: Draft) -> Dict[str, int]:
        rates, known = find(), draft.transactions()
        for number, rate in rates.items():
            draft.put_transaction(known[number].model_copy(deep=True, update={"fx_rate": rate.eur, "fx_source": rate.source, "fx_day": rate.day}))
        return {"entries": len(rates)}

    return ledger.run(name, change, summary=lambda done: f"{summary} {done['entries']} {'entry' if done['entries'] == 1 else 'entries'}")


def fill_missing(ledger: LedgerService) -> int:
    """Gives every entry without an exchange rate that of its day: one operation, with one undo. Returns how many."""
    skip = _taken_back(ledger)

    def find() -> Dict[str, Rate]:
        return {number: rate for number, rate in _missing(ledger).items() if number not in skip}

    if not find():
        return 0
    return _set(ledger, FILL, find, "Exchange rate of the day filled in for").result["entries"]


def _affected(ledger: LedgerService, currency: str, day: str) -> Dict[str, Optional[Rate]]:
    """The entries for whose date the rate of ``day`` counts or counted, with the rate of now; ``None``: they keep their own."""
    until = (date.fromisoformat(day) + timedelta(days=STALE)).isoformat()
    found: Dict[str, Optional[Rate]] = {}
    for tx in ledger.records("tx", Transaction).values():
        if tx.currency != currency or not day <= tx.date <= until:
            continue
        rate = ledger.rates(currency, tx.date)
        if rate is None or day not in (rate.day, tx.fx_day):
            continue
        if tx.fx_rate and tx.fx_source not in LISTED:
            if tx.fx_rate != rate.eur:
                found[tx.id] = None
        elif (tx.fx_rate, tx.fx_source, tx.fx_day) != (rate.eur, rate.source, rate.day):
            found[tx.id] = rate
    return found


def affected(ledger: LedgerService, currency: str, day: str) -> Affected:
    found = _affected(ledger, currency, day)
    return Affected([number for number, rate in found.items() if rate], sum(rate is None for rate in found.values()))


def apply(ledger: LedgerService, currency: str, day: str) -> Outcome:
    """Gives the entries of that day the rate that the list has now."""
    return _set(ledger, APPLY, lambda: {number: rate for number, rate in _affected(ledger, currency, day).items() if rate},
                f"Exchange rate {currency} of {day} applied to")
