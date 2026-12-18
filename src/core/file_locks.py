"""Per-file in-process locks for read-modify-write of data files.

Holding the lock of a file across "read the before-state, write, record the
history entry" keeps the audit history in step with the file on disk when
several threads (API requests, UI handlers) write the same file.
"""

from __future__ import annotations

import os
import threading
from contextlib import ExitStack, contextmanager
from typing import Dict, Iterable, Iterator, List

_registry_lock = threading.Lock()
_locks: Dict[str, threading.RLock] = {}


def lock_for(path: str) -> threading.RLock:
    """Return the re-entrant lock for ``path`` (same lock for the same file)."""
    key = os.path.normcase(os.path.abspath(path))
    with _registry_lock:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.RLock()
        return lock


@contextmanager
def locks_for(paths: Iterable[str]) -> Iterator[None]:
    """Hold the locks of several files (a rename's source and destination, a
    folder's decks). Locks are taken in one global order, so two operations on
    overlapping files cannot deadlock."""
    keys = sorted({os.path.normcase(os.path.abspath(p)) for p in paths})
    with ExitStack() as stack:
        for key in keys:
            stack.enter_context(lock_for(key))
        yield


def deck_files_under(directory: str) -> List[str]:
    """Every ``.ydk`` path below ``directory`` (for folder-wide locks)."""
    found: List[str] = []
    for dirpath, _dirnames, filenames in os.walk(directory):
        found.extend(os.path.join(dirpath, f) for f in filenames if f.lower().endswith(".ydk"))
    return found
