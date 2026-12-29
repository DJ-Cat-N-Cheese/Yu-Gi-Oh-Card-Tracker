"""Memory and CPU limits of this installation, and one place that keeps expensive work from piling up.

* :func:`limits` reads the cgroup this process runs in, not the host: an LXC or Docker container with 4 GB and 2 CPUs,
  or a systemd service with ``MemoryMax``, must not plan for the host's 64 GB and 24 cores.
* :func:`low_memory` says whether the Low Memory mode applies: ``config.json`` → ``low_memory_mode`` is ``"on"``,
  ``"off"`` or ``"auto"`` (default: on when the memory limit is 6 GB or less).
* :func:`heavy` is one slot for work that needs hundreds of MB. The automatic updates use it. In Low Memory mode one
  runs at a time, and it waits a little while memory is short. Page work never waits for it.
* :func:`release` gives freed memory back to the operating system after such work (glibc keeps it otherwise), and
  :func:`configure_allocator` limits glibc's per-thread arenas, which otherwise grow with the I/O thread pool.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import ctypes
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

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


CGROUP = "/sys/fs/cgroup"


def _cgroup_folders(controller: str = "") -> List[str]:
    """The folders of this process's cgroup and of those above it, its own first. ``controller``: of cgroup v1; without
    one, v2. In a container with a namespace of its own all of this is the root folder."""
    base, path = f"{CGROUP}/{controller}" if controller else CGROUP, ""
    for line in _read("/proc/self/cgroup").splitlines():
        _, names, found = (line.split(":", 2) + ["", ""])[:3]
        if (controller in names.split(",")) if controller else not names:
            path = found
    parts = [part for part in path.split("/") if part]
    return ["/".join([base, *parts[:end]]) for end in range(len(parts), -1, -1)]


def limits() -> Limits:
    """The smallest memory and CPU limits on this process's cgroup and above (v2 and v1), at most the machine's."""
    found = [_read(f"{folder}/memory.max") for folder in _cgroup_folders()]
    found += [_read(f"{folder}/memory.limit_in_bytes") for folder in _cgroup_folders("memory")]
    memories = [int(text) for text in found if text.isdigit() and int(text) < 1 << 60]  # "max" or huge: no limit
    # In an LXC container the limit may be set where the container cannot see it, and sysconf answers with the host's
    # memory; /proc/meminfo shows the container's.
    memories += [int(line.split()[1]) * 1024 for line in _read("/proc/meminfo").splitlines() if line.startswith("MemTotal:")]
    try:
        memories.append(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):  # Windows has no os.sysconf
        pass
    cpus = float(len(os.sched_getaffinity(0))) if hasattr(os, "sched_getaffinity") else float(os.cpu_count() or 1)
    quotas = [_read(f"{folder}/cpu.max").split() for folder in _cgroup_folders()]
    quotas += [[_read(f"{folder}/cpu.cfs_quota_us"), _read(f"{folder}/cpu.cfs_period_us")]
               for folder in _cgroup_folders("cpu")]
    for quota in quotas:  # "max" or -1: no quota
        if len(quota) == 2 and quota[0].isdigit() and quota[1].isdigit() and int(quota[1]):
            cpus = min(cpus, max(1.0, int(quota[0]) / int(quota[1])))
    return Limits(min(memories) if memories else None, cpus)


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


# ---------------------------------------------------------------- the heavy slot

_lock = threading.Lock()  # the slot is taken on the event loop; the status reads it from a worker
_running: Dict[int, str] = {}
_next_id = 0
# Work that already holds the slot (and tasks it starts, which copy the context) never waits for itself.
_holding: contextvars.ContextVar[bool] = contextvars.ContextVar("openyugi_heavy_slot", default=False)


def _acquire(what: str) -> Optional[int]:
    """The slot's ticket, or ``None`` while it is taken."""
    global _next_id
    with _lock:
        if len(_running) >= heavy_limit():
            return None
        _next_id += 1
        _running[_next_id] = what
        return _next_id


def _release_slot(token: int) -> None:
    with _lock:
        _running.pop(token, None)


def running() -> Dict[int, str]:
    with _lock:
        return dict(_running)


@contextlib.asynccontextmanager
async def heavy(what: str, on_wait: Optional[Callable[[str], None]] = None) -> AsyncIterator[None]:
    """Waiting for the slot never blocks the event loop. ``on_wait`` is told what the work waits for (to show it to
    the user)."""
    if _holding.get():  # this work holds the slot already
        yield
        return
    token = _acquire(what)
    while token is None:
        if on_wait is not None:
            on_wait(", ".join(running().values()) or "another job")
        await asyncio.sleep(1.0)
        token = _acquire(what)
    try:  # from here on a cancellation or an error gives the slot back
        if low_memory():  # the system is short of memory right now: wait a little, it may pass
            until = time.monotonic() + PRESSURE_WAIT
            while low_memory() and under_pressure() and time.monotonic() < until:  # Off ends the wait
                if on_wait is not None:
                    on_wait("free memory")
                await asyncio.sleep(5.0)
        started, before = time.monotonic(), rss_mb()
        mark = _holding.set(True)
        try:
            yield
        finally:
            _holding.reset(mark)
            # Not awaited: the work is finished and has told its result; waiting here would only delay it, and a
            # cancellation during the wait (a shutdown) would turn a finished job into a cancelled one.
            asyncio.get_running_loop().run_in_executor(None, _released, what, time.monotonic() - started, before)
    finally:
        _release_slot(token)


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
    """Whether work in this cgroup waited for memory recently (Linux pressure stall information, cgroup v2)."""
    texts = (_read(f"{folder}/memory.pressure") for folder in _cgroup_folders())
    for line in next(filter(None, texts), "").splitlines():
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
    """The C library this process has loaded. Not looked up by name: that runs ``ldconfig``."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        return ctypes.CDLL(None)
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
