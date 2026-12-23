"""Per-file in-process locks for read-modify-write of data files.

Holding the lock of a file across "read the before-state, write, record the
history entry" keeps the audit history in step with the file on disk when
several threads (API requests, UI handlers) write the same file.

**The order of all locks.** Whoever needs several takes them from top to bottom, so nobody waits in a circle.
"Processes" means that other OpenYuGi processes are kept out too (``process_lock``).

1. ``db/.catalog.lock`` (processes): a catalog update, its repair or their undo as a whole; a backup while it copies
2. ``operations/.lock`` (processes): one change of several stores (``services/operations.py``)
3. ``imports/.lock`` (processes): import drafts
4. the scan session (``ScanSession.lock``, threads only)
5. collection files (processes), several of them sorted by path (``persistence.exclusive_files``); before them the record in
   ``deleted_collections/`` of one that comes back
6. ``db/overlay.json``, then the card databases
7. ``ledger/journal.jsonl`` (processes)
8. the decks folder, then its details file and single decks
9. every other file (prices, choices, decisions about the catalog, history): nothing of 1 to 8 is taken while one of them is held.
   Files that an update job in its own process writes too (``sources/status.json``, ``prices/collection_totals.json``)
   are held across processes with :func:`lock_across_processes`.

A single change takes only what it needs. A backup takes 1 to 3, 5, 7, 8 and the price history. A collection that is
renamed or merged takes the scan session along, so it needs 4 before 5: ``persistence.moving_files``. So does the repair
of the catalog, whose corrections the scans follow.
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


_depth: Dict[str, int] = {}


@contextmanager
def lock_across_processes(path: str) -> Iterator[None]:
    """:func:`lock_for` plus a lock file (``<path>.lock``) that other OpenYuGi processes respect, such as an update job
    running in a child process (``services/job_child.py``). Re-entrant like ``lock_for``: only the outermost use in
    this process holds the lock file."""
    from src.core.process_lock import process_lock

    key = os.path.normcase(os.path.abspath(path))
    with lock_for(key):
        outermost = not _depth.get(key)
        _depth[key] = _depth.get(key, 0) + 1
        try:
            if outermost:
                with process_lock(key + ".lock"):
                    yield
            else:
                yield
        finally:
            _depth[key] -= 1
            if not _depth[key]:
                del _depth[key]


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
