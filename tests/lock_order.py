"""Watches the order of locks that ``src/core/file_locks.py`` describes. A lock-up needs two threads at the worst moment; the wrong
order shows in one thread, every time. Every test watches the locks of files (``conftest.py``), and every ``Scanner`` that of its
session. Two locks of the same rank are not compared."""

import os
import re
import threading

from src.core import file_locks

SESSION = 4
_RANKS = ((1, r"/db/\.catalog\.lock$"), (2, r"/operations/\.lock$"), (3, r"/imports/\.lock$"), (4.5, r"/deleted_collections(/|$)"),
          (5, r"/collections/[^/]+$|/(main|other|all)[^/]*\.json$"),
          (6, r"/db/[^/]+\.json$"), (7, r"/journal\.jsonl$"), (8, r"/decks(/|$)"))
_mine = threading.local()
wrong = []  # all of them, also of threads whose errors nobody sees


class WrongOrder(BaseException):
    """No ``Exception``: what follows an operation may fail without anybody hearing of it, but not this."""


def _rank(path):
    path = path.replace(os.sep, "/")
    return next((rank for rank, pattern in _RANKS if re.search(pattern, path)), 9)


class Watched:
    """A re-entrant lock that notes when it is taken too late."""

    def __init__(self, rank, name, lock=None):
        self.rank, self.name, self.lock = rank, name, lock or threading.RLock()

    def acquire(self, *args, **kwargs):
        held = _mine.__dict__.setdefault("held", [])
        if self not in held:
            for other in held:
                if other.rank > self.rank:
                    wrong.append(f"{self.name} is taken while {other.name} is held, see src/core/file_locks.py")
                    raise WrongOrder(wrong[-1])
        got = self.lock.acquire(*args, **kwargs)
        if got:
            held.append(self)
        return got

    def release(self):
        self.lock.release()
        held = _mine.held
        del held[len(held) - 1 - held[::-1].index(self)]

    __enter__ = acquire

    def __exit__(self, *_error):
        self.release()

    def _is_owned(self):  # for threading.Condition
        return self.lock._is_owned()


class _Files(dict):
    def get(self, key, default=None):
        if key not in self:
            self[key] = Watched(_rank(key), os.path.basename(os.path.dirname(key)) + "/" + os.path.basename(key))
        return self[key]


def watch_files():
    """From now on, in this process. Locks that are held already are not watched."""
    if not isinstance(file_locks._locks, _Files):
        file_locks._locks = _Files({key: Watched(_rank(key), os.path.basename(key), lock) for key, lock in file_locks._locks.items()})


def watch(session):
    watch_files()
    session.lock = Watched(SESSION, "the scan session")
    session._wake = threading.Condition(session.lock)
    return session
