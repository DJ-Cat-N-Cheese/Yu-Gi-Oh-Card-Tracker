"""One writer at a time, across processes: an advisory lock on a file next to the data.

``file_locks.lock_for`` only knows the threads of one server. A second server, or a tool
that writes the same data folder, needs a lock the operating system keeps. It is released
by the system when a process dies, so a crash never leaves the data locked.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from typing import Iterator

try:
    import fcntl  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt  # type: ignore[import-not-found]

WAIT_SECONDS = 15.0


class LockTimeout(RuntimeError):
    """Another process kept the lock for too long."""


def _try_lock(fd: int) -> bool:
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:  # pragma: no cover - Windows
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        return True
    except (BlockingIOError, PermissionError):
        return False


def _unlock(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    else:  # pragma: no cover - Windows
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


@contextmanager
def process_lock(path: str, wait: float = WAIT_SECONDS) -> Iterator[None]:
    """Hold the lock file ``path``. Not re-entrant: the caller guards that.

    ``OSError`` (a file system without locks) is not hidden: writing unprotected could
    lose data.
    """
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline, pause = time.monotonic() + wait, 0.002
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise LockTimeout(f"another process has been writing for more than {wait:g} seconds")
            time.sleep(pause)
            pause = min(pause * 1.5, 0.05)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)
