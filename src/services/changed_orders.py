"""What was changed about an order after it was placed: the seller sent a German card, something else instead, or a tip was added.

A record of the ledger next to the order, under the id of the order. The order itself says what is true now; this says what it
was before, so that nobody has to guess later. Copies that were not sent need no record here: they are entries of the ledger of
their own, with their day and the money that came back.
"""

from __future__ import annotations

from datetime import date as date_type, timedelta
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.services.ledger.model import ItemRef, Line, Source, Transaction
from src.services.ledger.money import BASE_CURRENCY, format_amount, split
from src.services.ledger.service import Draft, LedgerService, LineInput


class Changed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["changed", "replaced", "added", "amount"]
    line: str  # of the order, as it is now
    date: str
    quantity: int
    was: Optional[ItemRef] = None  # changed and replaced: what had been ordered
    was_amount: Optional[int] = None  # of these copies, minor units of the order's currency; None: not known
    amount: Optional[int] = None  # ``amount``: by how much the line became dearer or cheaper
    note: str = ""


class OrderChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_total: Optional[int] = None  # before the first change; None: a price was missing
    changes: List[Changed] = Field(default_factory=list)
    taken: Dict[str, int] = Field(default_factory=dict)  # line -> copies that left the collection because they were not sent

    @property
    def replaced(self) -> int:
        """Copies the seller did not have and sent something else for."""
        return sum(one.quantity for one in self.changes if one.kind == "replaced")


def money_back(tx: Transaction, line: Line, amount: int, *, shared: bool = False) -> LineInput:
    """Money that came back for copies that were kept: they cost less."""
    return LineInput(item=line.item, quantity=0, reason="refund", amount=format_amount(amount, tx.currency),
                     link={"refund_order": tx.id, "refund_scope": "order" if shared else "line"},
                     sources=[Source(lot=f"{tx.id}:{line.id}", quantity=0)])


def money_back_for_all(draft: Draft, tx: Transaction, amount: int) -> List[LineInput]:
    """Like postage: by what each line cost. A line that got everything back already takes nothing."""
    lots = {lot.id: lot for lot in draft.book().lots.values() if lot.transaction_id == tx.id and lot.cost}
    lines = [line for line in tx.lines if f"{tx.id}:{line.id}" in lots]
    if not lines:
        raise ValueError("No price of this order is known, so nobody can say whose money came back. Enter the prices first")
    parts = split(amount, [lots[f"{tx.id}:{line.id}"].cost for line in lines])
    return [money_back(tx, line, part, shared=True) for line, part in zip(lines, parts) if part]


def later_entry(ledger: LedgerService, tx: Transaction, day: str, note: str) -> Dict[str, Any]:
    """Day, currency and seller of an entry that belongs to the order ``tx`` but has its own day."""
    head: Dict[str, Any] = dict(date=day, currency=tx.currency, platform=tx.platform, counterparty=tx.counterparty, note=note)
    if tx.currency != BASE_CURRENCY and tx.fx_rate and ledger.rates(tx.currency, day) is None:
        head.update(fx_rate=tx.fx_rate, fx_source="typed")  # no list knows the rate of that day
    return head


def tip_note(kind: str, note: str) -> str:
    """How another cost of the whole order is called."""
    return " - ".join(part for part in ("Tip" if kind == "tip" else "", note) if part)[:500]


def is_to_come(day: str) -> bool:
    """A day that is over nowhere: the server may still have yesterday where the person has today."""
    return day > (date_type.today() + timedelta(days=1)).isoformat()
