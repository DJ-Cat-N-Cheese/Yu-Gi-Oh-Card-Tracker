"""Work that takes longer than a request, one at a time, in a thread beside the requests.

A job is a generator. It does one step, says how far it is, and yields::

    def match_old_scans(job: JobRun) -> Iterator[None]:
        todo = scans_after(job.position)     # None at the first run
        job.total = job.done + len(todo)
        for scan in todo:
            ...
            job.done += 1
            job.counts["certain"] += 1
            job.position = scan.name         # any JSON, at most 16 kB
            yield

    jobs.register(JobKind("scan_match", "Matching old scans", match_old_scans, version=3))

At a ``yield`` the progress is told to the open pages (topic ``jobs``), a cancelled job ends, and it waits while
``pause_while()`` is true. What must be tidied up belongs into ``finally``.

Numbers and position are saved together, at most every two seconds and at every stop. A job that was interrupted goes
on there with the next start of the app; the last steps may run a second time, so a step has to give the same result
twice. A kind with a ``version`` starts by itself until this version has finished once: again after a failure at the
next start of the app, but not after a person cancelled it.

Everything one run changes is one group in the history, also after an interruption.

Work that has its own place to run (a request, the update scheduler) only tells how far it is::

    with jobs.follow("image_sync", "Card pictures", cancel=self.cancel) as job:
        job.done, job.total = 12, 40
        jobs.tell(job)

It is not saved: after the next start of the app nobody hears of it here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Union

from src.core import live
from src.core import persistence as persistence_module
from src.core.actor_context import Actor, acting_as
from src.core.audit import audit
from src.core.persistence import persistence
from src.services import background
from src.services.sources import reason

logger = logging.getLogger(__name__)

TELL_SECONDS = 0.25
SAVE_SECONDS = 2.0
LOOK_AGAIN_SECONDS = 0.5  # while a job is paused
STOP_WAIT_SECONDS = 10.0  # the end of the app does not wait longer for a step
POSITION_LIMIT = 16 * 1024
OPEN = ("waiting", "running", "paused")
STATES = (*OPEN, "done", "failed", "cancelled")

Version = Union[int, str]


@dataclass(frozen=True)
class JobKind:
    kind: str  # also the name of its file
    title: str
    handler: Callable[["JobRun"], Iterator[None]]
    version: Optional[Version] = None  # with one, the job starts by itself
    pause_while: Optional[Callable[[], bool]] = None


@dataclass
class JobRun:
    """The last run of a kind. A handler changes ``total``, ``done``, ``counts`` and ``position``."""

    kind: str
    title: str
    id: str = field(default_factory=lambda: str(uuid.uuid4()))  # also its group in the history
    version: Optional[Version] = None
    state: str = "waiting"  # waiting, running, paused, done, failed, cancelled
    total: Optional[int] = None
    done: int = 0
    counts: Counter = field(default_factory=Counter)
    step: Optional[str] = None  # what it does right now, for people
    position: Any = None
    error: Optional[str] = None
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    can_cancel: bool = True
    cancel_asked: bool = False  # saved, so that a job that was cancelled does not come back after a crash
    by_itself: bool = False  # started or goes on with the app, not because a person has just asked for it
    told: float = 0.0  # when the pages last heard of it

    def public(self) -> Dict[str, Any]:
        names = ("id", "kind", "title", "state", "step", "total", "done", "can_cancel", "error", "started_at", "ended_at")
        return {**{name: getattr(self, name) for name in names}, "counts": dict(self.counts)}

    def saved(self) -> Dict[str, Any]:
        return {"schema_version": 1, **self.public(), "version": self.version, "position": self.position,
                "cancel_asked": self.cancel_asked}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# A folder may have a space in its name, so rather too much goes than too little.
_FOLDERS = re.compile(r"(?<![\w:/\\.])(?:[A-Za-z]:|\\)?(?:[\\/][^\\/\n'\":]+)+[\\/]")


def plain_reason(error: Union[BaseException, str]) -> str:
    """An error for the pages and for every key that may read: without the folders of the server."""
    if isinstance(error, BaseException) and reason(error) == "No answer":
        return "The source did not answer. Try again later"  # not the address and the insides of the request
    text = str(getattr(error, "strerror", None) or error)
    for folder in (os.path.abspath(persistence_module.DATA_DIR), os.getcwd(), os.path.expanduser("~")):
        if len(folder) > 1:
            text = text.replace(folder + os.sep, "")
    return _FOLDERS.sub("", text)[:500] or type(error).__name__


class JobService:
    def __init__(self) -> None:
        self._kinds: Dict[str, JobKind] = {}
        self._runs: Dict[str, JobRun] = {}
        self._cancels: Dict[str, Callable[[], Any]] = {}  # by id, for work that runs elsewhere
        self._wake = threading.Condition(threading.RLock())
        self._file = threading.RLock()  # what is written last is the newest
        self._thread: Optional[threading.Thread] = None
        self._stopping = False

    # ------------------------------------------------------------------ for services and routes
    def register(self, kind: JobKind) -> None:
        with self._wake:
            self._kinds[kind.kind] = kind
            if self._thread is not None:
                self._plan(kind)

    def list(self) -> List[JobRun]:
        """What runs or waits first, then the others, the newest first."""
        with self._wake:
            runs = sorted(self._runs.values(), key=lambda run: run.ended_at or run.started_at or "", reverse=True)
            return sorted(runs, key=lambda run: run.state not in OPEN)

    def get(self, job_id: str) -> Optional[JobRun]:
        return next((run for run in self.list() if run.id == job_id), None)

    def run_now(self, kind: str) -> JobRun:
        """Start a kind from the beginning. If it runs or waits already, that is the answer."""
        with self._wake:
            chosen = self._kinds[kind]
            run = self._runs.get(kind)
            if run is None or run.state not in OPEN:
                run = JobRun(kind, chosen.title, version=chosen.version)
                self._save(run)  # if that fails, nothing waits
                self._runs[kind] = run
                self._tell(run)
            self._wake.notify_all()
            return run

    def cancel(self, job_id: str) -> Optional[JobRun]:
        """The job ends after its present step. One that has ended already stays as it is."""
        with self._wake:
            run, elsewhere = self.get(job_id), self._cancels.get(job_id)
            if run is not None and run.state in OPEN and run.can_cancel and elsewhere is None:
                if run.state == "waiting":
                    self._end(run, "cancelled")
                else:
                    run.cancel_asked = True
                    self._wake.notify_all()
                    try:
                        self._save(run)
                    except (OSError, ValueError, TypeError):  # it ends all the same, unless the app crashes first
                        logger.exception("It could not be saved that the job %s was cancelled", run.kind)
        if elsewhere is not None:
            elsewhere()
        return run

    # ------------------------------------------------------------------ for work that runs elsewhere
    def begin(self, kind: str, title: str, cancel: Optional[Callable[[], Any]] = None) -> JobRun:
        """``cancel`` asks the work to stop; whoever does it says with :meth:`end` that it has."""
        run = JobRun(kind, title, state="running", started_at=_now(), can_cancel=cancel is not None)
        with self._wake:
            self._runs[kind] = run
            if cancel is not None:
                self._cancels[run.id] = cancel
        self._tell(run)
        return run

    def tell(self, run: JobRun) -> None:
        """After any change of ``run``, as often as you like: the pages hear of it a few times a second."""
        if time.monotonic() - run.told >= TELL_SECONDS:
            self._tell(run)

    def tell_now(self, run: JobRun) -> None:
        """For news that may be the last for a long time."""
        self._tell(run)

    def end(self, run: JobRun, state: str = "done", error: Optional[str] = None) -> None:
        with self._wake:
            self._cancels.pop(run.id, None)
            run.state, run.step, run.error, run.ended_at = state, None, error and plain_reason(error), _now()
        self._tell(run)

    @contextmanager
    def follow(self, kind: str, title: str, cancel: Optional[Callable[[], Any]] = None) -> Iterator[JobRun]:
        """An exception means that the work failed. If it was cancelled, the body says so with ``run.state = "cancelled"``."""
        run = self.begin(kind, title, cancel)
        try:
            yield run
        except BaseException as error:
            stopped = isinstance(error, (asyncio.CancelledError, KeyboardInterrupt))
            self.end(run, "cancelled" if stopped else "failed", None if stopped else plain_reason(error))
            raise
        self.end(run, "cancelled" if run.state == "cancelled" else "done")

    # ------------------------------------------------------------------ start and stop of the app
    def start(self) -> None:
        with self._wake:
            if self._thread is not None:
                return
            self._stopping = False
            for kind in self._kinds.values():
                self._plan(kind)
            self._thread = threading.Thread(target=self._work, name="jobs", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._wake:
            thread, self._thread = self._thread, None
            self._stopping = True
            self._wake.notify_all()
        if thread is not None:
            thread.join(STOP_WAIT_SECONDS)
            if thread.is_alive():
                logger.warning("A job did not stop in time; the next start goes on at its last saved position")

    # ------------------------------------------------------------------ the file of a run
    def _path(self, kind: str) -> str:
        return os.path.join(persistence_module.DATA_DIR, "jobs", f"{kind}.json")

    def _load(self, kind: JobKind) -> Optional[JobRun]:
        try:
            with open(self._path(kind.kind), encoding="utf-8") as file:
                stored = json.load(file)
            names = ("id", "version", "state", "total", "done", "position", "error", "started_at", "ended_at")
            run = JobRun(kind.kind, kind.title, counts=Counter(stored["counts"]), cancel_asked=stored.get("cancel_asked") is True,
                         **{name: stored[name] for name in names})
            if not isinstance(stored["counts"], dict):
                raise ValueError("its counts have the wrong form")
            texts, numbers = (run.error, run.started_at, run.ended_at), (run.done, *run.counts.values())
            if not (run.state in STATES and isinstance(run.id, str) and all(isinstance(text, (str, type(None))) for text in texts)
                    and all(type(number) is int for number in numbers) and type(run.total) in (int, type(None))):
                raise ValueError("a value in it has the wrong form")
            return run
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.warning("The state of the job %s could not be read, so it starts anew: %s", kind.kind, error)
            return None

    def _save(self, run: JobRun) -> None:
        with self._file:
            self._write(run.kind, run.saved())

    def _write(self, kind: str, content: Dict[str, Any]) -> None:
        if len(json.dumps(content["position"]).encode()) > POSITION_LIMIT:
            raise ValueError(f"The position of the job {kind} is larger than {POSITION_LIMIT} bytes")
        path = self._path(kind)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        persistence._atomic_write_text(path, lambda file: json.dump(content, file, ensure_ascii=False, indent=2))

    # ------------------------------------------------------------------ running
    def _plan(self, kind: JobKind) -> None:
        """Go on with what was interrupted, and start what has not finished in this version."""
        run = self._load(kind)
        if run is not None and run.version == kind.version:
            if run.state in OPEN and run.cancel_asked:  # the app ended before the job did
                self._runs[kind.kind] = run
                self._end(run, "cancelled")
                return
            if run.state in OPEN or (run.state == "failed" and kind.version is not None):
                run.state, run.error, run.ended_at = "waiting", None, None
        elif kind.version is not None:
            run = JobRun(kind.kind, kind.title, version=kind.version)
        if run is not None:
            run.by_itself = True
            self._runs[kind.kind] = run
            self._wake.notify_all()

    def _tell(self, run: JobRun) -> None:
        run.told = time.monotonic()
        live.publish("jobs", "changed", run.public())

    def _end(self, run: JobRun, state: str, error: Optional[str] = None) -> None:
        with self._wake:
            run.state, run.step, run.error, run.ended_at = state, None, error, _now()
        try:
            try:
                self._save(run)
            except (ValueError, TypeError):  # the position; without it, another try starts at the beginning
                run.position = None
                self._save(run)
        except OSError:
            logger.exception("The end of the job %s could not be saved", run.kind)
        self._tell(run)

    def _next(self) -> Optional[JobRun]:
        """Waits for work. ``None`` when the app ends."""
        with self._wake:
            while not self._stopping and self._thread is threading.current_thread():
                run = next((one for one in self._runs.values() if one.state == "waiting"), None)
                if run is not None:
                    run.state, run.started_at = "running", run.started_at or _now()
                    return run
                self._wake.wait()
        return None

    def _work(self) -> None:
        while (run := self._next()) is not None:
            kind = self._kinds[run.kind]
            self._tell(run)
            try:
                with acting_as(Actor(kind="system", name=kind.title, source="system")), \
                        audit.batch(kind.title, source="system", correlation_id=run.id):
                    state = self._steps(kind, run)
                if state is None:
                    self._save(run)  # as it is, so that the next start goes on
                else:
                    self._end(run, state)
            except Exception as error:
                logger.exception("The job %s failed", run.kind)
                self._end(run, "failed", plain_reason(error))

    def _steps(self, kind: JobKind, run: JobRun) -> Optional[str]:
        """All steps. The state the run ends with, or ``None`` if the app ends first."""
        self._save(run)
        saved = time.monotonic()
        steps = kind.handler(run)
        try:
            for _ in steps:
                moment = time.monotonic()
                if moment - saved >= SAVE_SECONDS:
                    self._save(run)
                    saved = moment
                self.tell(run)
                left = self._left(kind, run)
                if left != "":
                    return left
            self._save(run)  # a position that cannot be kept is a mistake in the handler, also in its last step
            return "done"
        finally:
            steps.close()

    def _left(self, kind: JobKind, run: JobRun) -> Optional[str]:
        """Between two steps: "" to go on, otherwise how the run ends. Waits here while the kind is paused."""
        with self._wake:
            while True:
                if run.cancel_asked:
                    return "cancelled"
                if self._stopping:
                    return None
                paused = kind.pause_while is not None and kind.pause_while()
                if paused != (run.state == "paused"):
                    run.state = "paused" if paused else "running"
                    if paused:
                        self._save(run)
                    self._tell(run)
                if not paused:
                    return ""
                self._wake.wait(LOOK_AGAIN_SECONDS)


jobs = JobService()
background.register("jobs", jobs.start, jobs.stop)
