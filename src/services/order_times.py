"""When an order was placed, paid, sent and when it arrived, and its tracking code.

A record of the ledger next to the order, under the id of the order. What nobody said is ``None``: unknown, never guessed.
A moment is a day (``2026-11-03``) or a day with its time as the document prints it (``2026-11-03T14:05``), without a time
zone. The day of the purchase and the day it arrived are also kept with the entry itself. If somebody corrects them there,
that day counts and the time of the other day is gone.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Dict, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

STEPS = ("ordered", "paid", "sent", "arrived")
_MOMENT = re.compile(r"\d{4}-\d\d-\d\d(T\d\d:\d\d)?")


def check_moment(value: Optional[str]) -> Optional[str]:
    """``YYYY-MM-DD`` or ``YYYY-MM-DDTHH:MM``; seconds are cut off."""
    if value is None or not str(value).strip():
        return None
    text = str(value).strip().replace(" ", "T")
    text = re.sub(r"(T\d\d:\d\d):\d\d$", r"\1", text)
    try:
        if _MOMENT.fullmatch(text):
            datetime.fromisoformat(text)
            return text
    except ValueError:
        pass
    raise ValueError("a moment must be YYYY-MM-DD or YYYY-MM-DDTHH:MM, in the local time of the document")


class Moments(BaseModel):
    """What a document, an agent or a person says about the way of an order."""

    model_config = ConfigDict(extra="forbid")

    ordered: Optional[str] = Field(None, description="YYYY-MM-DD, or YYYY-MM-DDTHH:MM as printed; null: not known")
    paid: Optional[str] = None
    sent: Optional[str] = None
    arrived: Optional[str] = None
    tracking: Optional[str] = Field(None, max_length=120)

    @field_validator(*STEPS)
    @classmethod
    def _moment(cls, value: Optional[str]) -> Optional[str]:
        return check_moment(value)

    @field_validator("tracking")
    @classmethod
    def _tracking(cls, value: Optional[str]) -> Optional[str]:
        return " ".join((value or "").split()) or None

    def said(self) -> Dict[str, str]:
        return {name: value for name, value in self.model_dump().items() if value is not None}


class OrderTimes(Moments):
    """As stored. The two days are those of the entry when this was written."""

    entry_date: Optional[str] = None
    entry_received: Optional[str] = None

    def now(self, entry_date: Optional[str], received: Optional[str]) -> Moments:
        """With what was corrected at the entry since."""
        values = self.model_dump(include=set(Moments.model_fields))
        if entry_date != self.entry_date:
            step = _step_of(self, self.entry_date)
            values[step] = _same_day(values[step], entry_date)
        if received != self.entry_received:
            values["arrived"] = _same_day(self.arrived, received)
        return Moments(**values)


    @classmethod
    def at(cls, moments: Moments, entry_date: Optional[str], received: Optional[str]) -> "OrderTimes":
        return cls(**moments.model_dump(), entry_date=entry_date, entry_received=received)


def _same_day(moment: Optional[str], day: Optional[str]) -> Optional[str]:
    return moment if moment and day and moment[:10] == day else day


def moments_of(times: Optional[OrderTimes], entry_date: Optional[str], received: Optional[str], *, imported: bool = False) -> Moments:
    """``imported``: the day of such an entry can be the one of the payment, so nobody knows when it was ordered."""
    return times.now(entry_date, received) if times else Moments(ordered=None if imported else entry_date, arrived=received)


def corrected(before: Moments, day: Optional[str], new_day: Optional[str], received: Optional[str]) -> Moments:
    """After somebody corrected the day of the entry or the day it arrived."""
    step = _step_of(before, day)
    return before.model_copy(update={"arrived": _same_day(before.arrived, received),
                                     **({step: _same_day(getattr(before, step), new_day)} if day != new_day else {})})


def _step_of(moments: Moments, day: Optional[str]) -> str:
    """Which step the day of the entry stands for. An import takes the day of the payment, if the document names it."""
    paid, ordered = (moments.paid or "")[:10], (moments.ordered or "")[:10]
    return "paid" if day and paid == day != ordered else "ordered"


def days_between(first: Optional[str], last: Optional[str]) -> Optional[int]:
    """Whole days on the calendar. ``None``: one of them is not known, or they stand the wrong way round."""
    if not first or not last:
        return None
    days = (date.fromisoformat(last[:10]) - date.fromisoformat(first[:10])).days
    return days if days >= 0 else None


def days_until_sent(moments: Moments) -> Optional[int]:
    """From the payment, on which a seller waits; from the order if the payment is not known."""
    return days_between(moments.paid or moments.ordered, moments.sent)


def days_in_transit(moments: Moments) -> Optional[int]:
    return days_between(moments.sent, moments.arrived)


def news(known: Moments, said: Moments) -> Dict[str, str]:
    """What a document adds to what is known. A moment that is known stays, unless the document knows its time as well."""
    out = {}
    for name, value in said.said().items():
        old = getattr(known, name)
        if old is None or (name in STEPS and old == value[:10] and value != old):
            out[name] = value
    return out
