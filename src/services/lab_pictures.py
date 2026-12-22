"""Reads every card picture as the scanner does and says which of them it cannot use.

The scanner keeps no list of card pictures: it opens those of a card when it needs them, and a changed file is read anew by
itself. What nobody would notice is a damaged picture. It rules nothing out, so more cards end in Review. The work is done
in a process of its own, at low priority and on one core. One at a time; the last result stays in memory.
"""

from __future__ import annotations

import contextlib
import logging
import multiprocessing
import os
import threading
from typing import List, NamedTuple, Optional, Sequence

from src.services.jobs import JobRun, jobs

logger = logging.getLogger(__name__)

KIND = "scan_pictures"
SILENCE = 120.0  # seconds without a sign of life, then it has failed
_lock = threading.Lock()
_running: Optional[JobRun] = None


class Checked(NamedTuple):
    read: int
    unusable: List[int]


last: Optional[Checked] = None


def running() -> bool:
    return _running is not None


def start(folder: str, image_ids: Sequence[int]) -> JobRun:
    """If it runs already, that is the answer."""
    global _running
    stop = threading.Event()
    with _lock:
        if _running is None:
            _running = jobs.begin(KIND, "Reading card pictures", cancel=stop.set)
            threading.Thread(target=_work, args=(_running, folder, list(image_ids), stop), name="scan-pictures", daemon=True).start()
        return _running


def _read(pipe, folder: str, image_ids: List[int]) -> None:
    """In the other process. Sends after every few pictures how many are read and which of them are unusable."""
    if hasattr(os, "nice"):
        with contextlib.suppress(OSError):  # macOS refuses it if the app has the lowest priority already
            os.nice(15)
    import cv2

    from src.services.scanner.core.align import comparable

    cv2.setNumThreads(1)
    unusable: List[int] = []
    for number, image_id in enumerate(image_ids, 1):
        if not comparable(os.path.join(folder, f"{image_id}.jpg")):
            unusable.append(image_id)
        if number % 20 == 0 or number == len(image_ids):
            pipe.send((number, unusable))
            unusable = []


def _work(run: JobRun, folder: str, image_ids: List[int], stop: threading.Event) -> None:
    global last, _running
    state, error, unusable = "failed", None, []
    run.total = len(image_ids)
    context = multiprocessing.get_context("spawn")
    pipe, child = context.Pipe(duplex=False)
    process = context.Process(target=_read, args=(child, folder, image_ids), name="scan-pictures", daemon=True)
    try:
        process.start()
        child.close()
        while run.done < run.total and not stop.is_set():
            for _ in range(int(SILENCE / 0.5)):
                if stop.is_set() or pipe.poll(0.5):
                    break
            else:
                raise TimeoutError("It did not go on.")
            if stop.is_set():
                break
            run.done, found = pipe.recv()
            unusable += found
            jobs.tell(run)
        state = "cancelled" if run.done < run.total else "done"
        if state == "done":
            last = Checked(run.total, unusable)
    except Exception as problem:
        logger.exception("Reading the card pictures failed")
        error = "It ended before the last picture." if isinstance(problem, EOFError) else str(problem) or type(problem).__name__
    finally:
        if process.pid:
            process.kill()
            process.join(5.0)
        pipe.close()
        with _lock:
            _running = None
        jobs.end(run, state, error)
