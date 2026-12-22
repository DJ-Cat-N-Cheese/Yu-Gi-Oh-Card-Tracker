"""Whether anything was saved while a request was answered, and whether the answer is that of an earlier one.

A request that is refused normally changed nothing. Some do several steps, and
a later one can fail after an earlier one was saved. The history sees every
save, so it notes it here; the web layer (``src/web/idempotency.py``) asks.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator, Optional


@dataclass
class Work:
    saved: bool = False
    replayed: bool = False


# Worker threads get a copy of the context, but the same ``Work``.
_work: ContextVar[Optional[Work]] = ContextVar("work_done", default=None)


@contextmanager
def watch() -> Iterator[Work]:
    work = Work()
    token = _work.set(work)
    try:
        yield work
    finally:
        _work.reset(token)


def note_saved() -> None:
    work = _work.get()
    if work:
        work.saved = True


def note_replayed() -> None:
    """A store with a record of its own found the request there and repeats its answer."""
    work = _work.get()
    if work:
        work.replayed = True
