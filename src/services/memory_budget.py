"""Memory and CPU limits of this installation, and one place that keeps expensive work from piling up.

* :func:`limits` reads the container's cgroup (memory.max, cpu.max), not the host: an LXC or Docker container with
  4 GB and 2 CPUs must not plan for the host's 64 GB and 24 cores.
* :func:`low_memory` says whether the Low Memory mode applies: ``config.json`` → ``low_memory_mode`` is ``"on"``,
  ``"off"`` or ``"auto"`` (default: on when the memory limit is 6 GB or less).
* :func:`heavy` is one slot for work that needs hundreds of MB: price collection, building values, marketplace links,
  catalog and localized updates, index builds, deep deck generation. In Low Memory mode one runs at a time; others
  wait for it. Normal page work never waits for it.
* :func:`release` gives freed memory back to the operating system after such work (glibc keeps it otherwise), and
  :func:`configure_allocator` limits glibc's per-thread arenas, which otherwise grow with the I/O thread pool.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import ctypes
import ctypes.util
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Dict, Iterator, Optional

logger = logging.getLogger(__name__)

AUTO_LIMIT = 6 * 1024 ** 3  # at or below this memory limit the Low Memory mode applies by itself
MODES = ("auto", "on", "off")


@dataclass(frozen=True)
class Limits:
    memory: Optional[int]  # bytes, None: no limit found
    cpus: float


def _read(path: str) -> str:
    try:
        with open(path) as handle:
            return handle.read().strip()
    except OSError:
        return ""


def limits() -> Limits:
    """The memory and CPU limits of the cgroup this process runs in (v2, else v1), else the machine's."""
    memory: Optional[int] = None
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        text = _read(path)
        if text and text != "max" and text.isdigit() and int(text) < 1 << 60:
            memory = int(text)
            break
    if memory is None:
        try:
            memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        except (ValueError, OSError, AttributeError):  # Windows has no os.sysconf
            memory = None
    cpus = float(len(os.sched_getaffinity(0))) if hasattr(os, "sched_getaffinity") else float(os.cpu_count() or 1)
    quota = _read("/sys/fs/cgroup/cpu.max").split()
    if len(quota) == 2 and quota[0] != "max":
        cpus = min(cpus, max(1.0, int(quota[0]) / int(quota[1])))
    return Limits(memory, cpus)


def _mode_setting() -> str:
    from src.core.config import config_manager

    return config_manager.get_low_memory_mode()


def mode() -> str:
    chosen = _mode_setting()
    return chosen if chosen in MODES else "auto"


def low_memory() -> bool:
    chosen = mode()
    if chosen != "auto":
        return chosen == "on"
    memory = limits().memory
    return memory is not None and memory <= AUTO_LIMIT


def heavy_limit() -> int:
    """How many expensive jobs may run at once: 1 in Low Memory mode, else up to half the CPUs (at least 1, at most 3)."""
    if low_memory():
        return 1
    return max(1, min(3, int(limits().cpus // 2)))


# ---------------------------------------------------------------- the heavy slot (threads and asyncio alike)

_lock = threading.Condition()
_running: Dict[int, str] = {}
_next_id = 0
# Work that already holds the slot (and threads it starts, which copy the context) never waits for itself.
_holding: contextvars.ContextVar[bool] = contextvars.ContextVar("openyugi_heavy_slot", default=False)


def _acquire(what: str, wait: bool = True) -> Optional[int]:
    global _next_id
    with _lock:
        while len(_running) >= heavy_limit():
            if not wait:
                return None
            _lock.wait(1.0)
        _next_id += 1
        _running[_next_id] = what
        return _next_id


def _release_slot(token: int) -> None:
    with _lock:
        _running.pop(token, None)
        _lock.notify_all()


def running() -> Dict[int, str]:
    with _lock:
        return dict(_running)


@contextlib.contextmanager
def heavy_sync(what: str) -> Iterator[None]:
    """For work in a thread or a child process started from a thread."""
    if _holding.get():  # this work holds the slot already
        yield
        return
    token = _acquire(what)
    mark = _holding.set(True)
    started, before = time.monotonic(), rss_mb()
    try:
        yield
    finally:
        _holding.reset(mark)
        _release_slot(token)
        release()
        logger.info("Heavy work %s: %.1f s, server %s → %s MB", what, time.monotonic() - started, before, rss_mb())


@contextlib.asynccontextmanager
async def heavy(what: str, on_wait: Optional[Callable[[str], None]] = None) -> AsyncIterator[None]:
    """For work on the event loop: waiting for the slot never blocks the loop. ``on_wait`` is told what it waits
    for (to show it to the user)."""
    if _holding.get():  # this work holds the slot already
        yield
        return
    token = _acquire(what, wait=False)
    while token is None:
        if on_wait is not None:
            on_wait(", ".join(running().values()) or "another job")
        await asyncio.sleep(1.0)
        token = _acquire(what, wait=False)
    if low_memory():  # the system is short of memory right now: wait a little, it may pass
        until = time.monotonic() + PRESSURE_WAIT
        while under_pressure() and time.monotonic() < until:
            if on_wait is not None:
                on_wait("free memory")
            await asyncio.sleep(5.0)
    mark = _holding.set(True)
    started, before = time.monotonic(), rss_mb()
    try:
        yield
    finally:
        _holding.reset(mark)
        _release_slot(token)
        # Not awaited: the work is finished and has told its result; waiting here would only delay it, and a
        # cancellation during the wait (a shutdown) would turn a finished job into a cancelled one.
        asyncio.get_running_loop().run_in_executor(None, _released, what, time.monotonic() - started, before)


def _released(what: str, seconds: float, before: int) -> None:
    try:
        release()
        logger.info("Heavy work %s: %.1f s, server %s → %s MB", what, seconds, before, rss_mb())
    except Exception:  # never let the clean-up of finished work fail anything
        logger.debug("Releasing memory after %s failed", what, exc_info=True)


# ---------------------------------------------------------------- pressure

PRESSURE_WAIT = 120.0  # seconds expensive work waits at most for memory pressure to pass
PRESSURE_LIMIT = 10.0  # percent of the last 10 s in which some work waited for memory


def under_pressure() -> bool:
    """Whether work in this container waited for memory recently (Linux pressure stall information of the cgroup)."""
    for line in _read("/sys/fs/cgroup/memory.pressure").splitlines():
        if line.startswith("some "):
            fields = dict(part.split("=", 1) for part in line.split()[1:] if "=" in part)
            try:
                return float(fields.get("avg10", 0)) >= PRESSURE_LIMIT
            except ValueError:
                return False
    return False


# ---------------------------------------------------------------- process memory


def rss_mb() -> Optional[int]:
    """The server process's resident memory; ``None`` where the system does not say (no ``/proc``: macOS, Windows)."""
    for line in _read("/proc/self/status").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) // 1024
    return None


def _libc() -> Optional[Any]:
    name = ctypes.util.find_library("c")
    if not name:
        return None
    try:
        return ctypes.CDLL(name)
    except OSError:
        return None


def release() -> None:
    """Free what finished work left (also circles set aside earlier) and give memory that Python freed back to the
    operating system (glibc keeps it in its heaps otherwise)."""
    import gc

    from src.services.offload import settle

    if not settle():  # expensive work runs right now: a plain collection, nothing is set aside
        gc.collect()
    libc = _libc()
    trim: Optional[Callable[..., int]] = getattr(libc, "malloc_trim", None) if libc else None
    if trim is not None:
        try:
            trim(0)
        except Exception:  # not glibc
            pass


M_ARENA_MAX = -8


def configure_allocator(arenas: int = 2) -> bool:
    """Fewer glibc arenas: each thread of the I/O pool may otherwise keep its own heap. Respects MALLOC_ARENA_MAX."""
    if os.environ.get("MALLOC_ARENA_MAX"):
        return False
    libc = _libc()
    mallopt = getattr(libc, "mallopt", None) if libc else None
    if mallopt is None:
        return False
    try:
        return bool(mallopt(M_ARENA_MAX, int(arenas)))
    except Exception:
        return False


def summary() -> Dict[str, Any]:
    found = limits()
    return {"mode": mode(), "low_memory": low_memory(), "memory_limit_mb": (found.memory or 0) // 2 ** 20 or None,
            "cpus": found.cpus, "heavy_limit": heavy_limit(), "running": list(running().values()), "server_mb": rss_mb()}
