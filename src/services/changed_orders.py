"""What was changed about an order after it was placed: the seller sent a German card, something else instead, or a tip was added.

A record of the ledger next to the order, under the id of the order. The order itself says what is true now; this says what it
was before, so that nobody has to guess later. Copies that were not sent need no record here: they are entries of the ledger of
their own, with their day and the money that came back.
"""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.services.ledger.model import ItemRef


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
