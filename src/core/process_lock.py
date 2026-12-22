"""One writer at a time, across processes: an advisory lock on a file next to the data.

``file_locks.lock_for`` only knows the threads of one server. A second server, or a tool
that writes the same data folder, needs a lock the operating system keeps. It is released
by the system when a process dies, so a crash never leaves the data locked.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Dict, Iterator, Set

try:
    import fcntl  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt  # type: ignore[import-not-found]

logger = logging.getLogger(__name__)
WAIT_SECONDS = 15.0
_turns: Dict[str, threading.Lock] = {}
_no_locks: Set[str] = set()  # folders where locking is not possible, reported once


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
    except BlockingIOError:
        return False
    except PermissionError:
        if fcntl is None:  # pragma: no cover - Windows says this when another process holds it
            return False
        raise  # here it means that this drive refuses locks, not that somebody holds one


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


@contextmanager
def lock_if_possible(path: str, wait: float = WAIT_SECONDS) -> Iterator[None]:
    """``process_lock``, but where the drive or its rights allow no lock (network drive, read-only folder), go on
    without one: as before there were locks, only the threads of this process are kept apart.
    ``LockTimeout`` still means that another process really holds it."""
    held = process_lock(path, wait)
    try:
        held.__enter__()
    except OSError as exc:
        folder = os.path.dirname(os.path.abspath(path))
        if folder not in _no_locks:
            _no_locks.add(folder)
            logger.warning("%s cannot be locked against other OpenYuGi processes: %s", folder, exc)
        yield
        return
    try:
        yield
    finally:
        held.__exit__(None, None, None)


def catalog_lock_file(db_dir: str) -> str:
    return os.path.join(db_dir, ".catalog.lock")


@contextmanager
def one_turn(path: str, wait: float) -> Iterator[None]:
    """One holder at a time, among threads and processes, for work of many steps. May be entered in one thread and left
    in another. Not re-entrant. Taken before every other lock.

    With ``catalog_lock_file``: an automatic catalog update, the repair or their undo on one side, a backup that copies
    the files on the other."""
    turn = _turns.setdefault(os.path.normcase(os.path.abspath(path)), threading.Lock())
    deadline = time.monotonic() + wait
    if not turn.acquire(timeout=wait):
        raise LockTimeout(f"the card database has been changing or copied for more than {wait:g} seconds")
    try:
        with lock_if_possible(path, max(0.05, deadline - time.monotonic())):
            yield
    finally:
        turn.release()
