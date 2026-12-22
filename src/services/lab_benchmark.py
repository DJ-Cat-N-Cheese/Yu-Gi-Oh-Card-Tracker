"""The benchmark of the scanner lab as work with progress and a stop. One at a time; the last result stays in memory."""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, Optional

from src.services.jobs import JobRun, jobs

logger = logging.getLogger(__name__)

KIND = "scan_lab"
last: Optional[Dict[str, Any]] = None
_lock = threading.Lock()
_running: Optional[JobRun] = None


class _Stopped(Exception):
    pass


def start(rotation: int) -> JobRun:
    """If it runs already, that is the answer."""
    global _running
    stop = threading.Event()
    with _lock:
        if _running is None:
            _running = jobs.begin(KIND, "Scanner benchmark", cancel=stop.set)
            threading.Thread(target=_work, args=(_running, rotation, stop), name="scan-lab", daemon=True).start()
        return _running


def _work(run: JobRun, rotation: int, stop: threading.Event) -> None:
    global last, _running
    state, error = "done", None

    def progress(done: int, total: int) -> None:
        run.done, run.total = done, total
        jobs.tell(run)
        if stop.is_set():
            raise _Stopped

    try:
        from src.services.scanner import lab

        last = lab.run_benchmark(rotation, progress)
    except _Stopped:
        state = "cancelled"
    except Exception as problem:
        logger.exception("The scanner benchmark failed")
        state, error = "failed", str(problem) or type(problem).__name__
    finally:
        with _lock:
            _running = None
        jobs.end(run, state, error)
