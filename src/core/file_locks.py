"""Per-file in-process locks for read-modify-write of data files.

Holding the lock of a file across "read the before-state, write, record the
history entry" keeps the audit history in step with the file on disk when
several threads (API requests, UI handlers) write the same file.
"""

from __future__ import annotations

import os
import threading
from typing import Dict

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
