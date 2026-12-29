"""Runs the automatic updates inside the app: one job at a time, overdue ones first, catching up after a start.

A job is a coroutine function; blocking work inside it goes through ``offload.io_bound``, so the interface
never waits. State is kept in ``data/sources/jobs.json``. A failed job keeps the old data, is tried again
later (15 minutes, doubling, at most 6 hours unless the source asked for more) and never stops the others. A job
that never ended because the app died counts as failed, so a crash in a job cannot cause a download at every start.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from src.core.actor_context import Actor, acting_as
from src.core.audit import audit
from src.core.file_locks import lock_for
from src.services import memory_budget
from src.services.offload import io_bound
from src.services.update_lock import UpdateLock
from src.services.sources import SOURCES, SourceError, SourceStore, UpdateSettings, iso, now, parse_iso, read_json, reason, write_json

logger = logging.getLogger(__name__)

START_DELAY = (60, 300)  # seconds after the app's start, random, so that many installations do not ask at once
TICK = 60.0
RETRY_FIRST = timedelta(minutes=15)
RETRY_MAX = timedelta(hours=6)
RETRY_SANE = timedelta(days=2)  # a later date can only come from a wrong clock
STOP_WAIT = 10.0  # the app's end does not wait longer than this for a job
SCHEDULER_OFF_ENV = "OPENYUGI_AUTO_UPDATES"  # "off" stops the scheduler whatever the settings say

Progress = Callable[[str], None]


class UpdatesOff(Exception):
    """The environment forbids all automatic requests."""


def switched_off() -> bool:
    return os.environ.get(SCHEDULER_OFF_ENV, "").strip().lower() in ("off", "0", "false")


@dataclass(frozen=True)
class Job:
    key: str
    title: str
    source: Optional[str]  # the job rests while this source is off; None: works only with data that is here
    every: timedelta
    run: Callable[[Progress], Awaitable[Optional[Dict[str, Any]]]]
    due: Optional[Callable[[datetime, Optional[datetime]], bool]] = None  # a finer rule than ``every``
    setting: Optional[str] = None  # a switch of its own in the settings
    also: Tuple[str, ...] = ()  # further sources it asks; without them it does the rest


class UpdateScheduler:
    def __init__(self, jobs: Sequence[Job], store: Optional[SourceStore] = None,
                 settings: Optional[UpdateSettings] = None, clock: Callable[[], datetime] = now,
                 start_delay: Sequence[float] = START_DELAY, tick: float = TICK,
                 listener: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.jobs = {job.key: job for job in jobs}
        self.store, self.settings, self.clock = store or SourceStore(), settings or UpdateSettings(), clock
        self.start_delay, self.tick = start_delay, tick
        self.listener = listener  # told about every start, progress and end, for a shared job service
        self.lock = UpdateLock(lambda: os.path.join(self.store.directory, "updates.lock"))
        self.running: Optional[str] = None
        self.progress = ""
        self.queue: List[str] = []
        self.trouble: Optional[str] = None  # what kept the scheduler itself from working at the last try
        self._task: Optional[asyncio.Task] = None
        self._wake: Optional[asyncio.Event] = None
        self._one = asyncio.Lock()

    @property
    def path(self) -> str:
        return os.path.join(self.store.directory, "jobs.json")

    def _state(self) -> Dict[str, Dict[str, Any]]:
        value = read_json(self.path)
        return value if isinstance(value, dict) else {}

    def _record(self, key: str, **values: Any) -> None:
        with lock_for(self.path):
            state = self._state()
            entry = state.setdefault(key, {})
            entry.update(values)
            write_json(self.path, state)

    # status --------------------------------------------------------------

    def _usable(self, job: Job, settings: Dict[str, Any]) -> bool:
        return (job.source is None or settings["sources"][job.source]) and (job.setting is None or settings[job.setting])

    def _is_due(self, job: Job, entry: Dict[str, Any], moment: datetime) -> bool:
        retry = parse_iso(entry.get("retry_at"))
        if retry:
            # A clock that was set back must not hold a job forever.
            return moment >= retry or retry - moment > RETRY_SANE
        last = parse_iso(entry.get("last_success"))
        if last and last > moment:
            last = None
        if job.due:
            return job.due(moment, last)
        return last is None or moment - last >= job.every

    def status(self) -> Dict[str, Any]:
        """Everything the settings page and the API show."""
        settings, state, sources = self.settings.get(), self._state(), self.store.status()
        moment, used = self.clock(), {source for job in self.jobs.values() for source in (job.source, *job.also)}
        jobs = []
        for job in self.jobs.values():
            entry = state.get(job.key) or {}
            jobs.append({
                "key": job.key, "title": job.title, "source": job.source, "every_hours": job.every.total_seconds() / 3600,
                "state": "running" if self.running == job.key else "queued" if job.key in self.queue
                else "off" if switched_off() or not (settings["enabled"] and self._usable(job, settings))
                else "due" if self._is_due(job, entry, moment) else "waiting",
                "progress": self.progress if self.running == job.key else "",
                **{k: entry.get(k) for k in ("last_started", "last_success", "last_error", "retry_at", "result")},
            })
        return {
            "enabled": settings["enabled"] and not switched_off(), "catalog": settings["catalog"],
            "contact": settings["contact"], "active": self._task is not None,
            "problem": self.store.write_problem() or self.trouble,
            "other_process": self.lock.held_by_other, "running": self.running, "jobs": jobs,
            "sources": [{
                "key": s.key, "title": s.title, "note": s.note, "on": settings["sources"][s.key],
                **{k: (sources.get(s.key) or {}).get(k) for k in ("last_success", "last_error", "last_error_at", "not_before")},
                "smaller": [{"name": name, **noted} for name, noted in ((sources.get(s.key) or {}).get("smaller") or {}).items()],
            } for s in SOURCES.values() if s.key in used],
        }

    # running -------------------------------------------------------------

    def run_now(self, keys: Optional[Sequence[str]] = None, again: bool = False) -> List[str]:
        """Queue jobs (default: all whose source is on). Works also while automatic updates are off in the settings,
        but not while the environment forbids them. ``again``: one that runs at the moment runs once more afterwards."""
        if switched_off():
            raise UpdatesOff(f"Updates are switched off by {SCHEDULER_OFF_ENV} in the environment of the app")
        unknown = [k for k in keys or [] if k not in self.jobs]
        if unknown:
            raise LookupError(f"Unknown job: {', '.join(unknown)}")
        settings = self.settings.get()
        chosen = [k for k in dict.fromkeys(keys or self.jobs) if self._usable(self.jobs[k], settings)]
        if keys and set(chosen) != set(keys):
            raise ValueError("This job or its source is switched off")
        for key in chosen:
            if key not in self.queue and (again or key != self.running):
                self.queue.append(key)
        if self._task is None:
            self._launch(delay=False)
        elif self._wake:
            self._wake.set()
        return chosen

    async def run_job(self, key: str) -> Dict[str, Any]:
        """Run one job now and wait for it. Never raises for a job's own failure."""
        job = self.jobs[key]
        async with self._one:
            self.running, self.progress = key, ""
            self._tell(job, "running")
            ended: Dict[str, Any] = {"state": "cancelled"}  # told in every case, or the jobs page shows it as running
            try:
                await io_bound(self._record, key, last_started=iso(self.clock()), unfinished=True)
                values = await self._work(job)
                await io_bound(self._record, key, unfinished=False, **values)
                ended = {"state": "failed" if values["last_error"] else "done", "error": values["last_error"], "result": values.get("result")}
                return values
            except asyncio.CancelledError:  # an orderly stop: go on right after the next start
                try:
                    self._record(key, unfinished=False)
                except OSError as exc:
                    logger.warning("The stop of the update %s could not be noted: %s", key, exc)
                raise
            except Exception as exc:
                ended = {"state": "failed", "error": f"The result could not be saved: {getattr(exc, 'strerror', None) or exc}"}
                raise
            finally:
                self.running, self.progress = None, ""
                self._tell(job, **ended)

    async def _work(self, job: Job) -> Dict[str, Any]:
        """What to note about the run. A failure of the job is a result too."""
        actor = Actor(kind="system", name="automatic updates", source="system")
        try:
            with acting_as(actor), audit.batch(job.title, source="system", correlation_id=str(uuid.uuid4())):
                # One expensive job at a time across the app in Low Memory mode; freed memory goes back after it.
                async with memory_budget.heavy(job.title, on_wait=lambda what: self._report(f"Waiting for {what}")):
                    if self.progress:
                        self._report("")  # the wait is over
                    result = await job.run(self._report) or {}
            return {"last_success": iso(self.clock()), "last_error": None, "retry_at": None, "failures": 0, "result": result}
        except Exception as exc:
            failures, retry = self._next_try((await io_bound(self._state)).get(job.key) or {})
            if isinstance(exc, SourceError) and exc.retry_at:
                retry = exc.retry_at  # the source layer already backs off
            logger.warning("Automatic update %s failed: %s", job.key, exc, exc_info=not isinstance(exc, SourceError))
            return {"last_error": reason(exc), "retry_at": iso(retry), "failures": failures}

    def _next_try(self, entry: Dict[str, Any]) -> Tuple[int, datetime]:
        failures = int(entry.get("failures") or 0) + 1
        return failures, self.clock() + min(RETRY_MAX, RETRY_FIRST * 2 ** min(failures - 1, 10))

    def _count_crashes(self) -> None:
        """Jobs that neither ended nor were stopped took the app down with them: wait as after any failure."""
        for key, entry in self._state().items():
            if key in self.jobs and entry.get("unfinished"):
                failures, retry = self._next_try(entry)
                logger.warning("The app ended in the middle of the update %s; next try after %s", key, iso(retry))
                error = "The app ended in the middle of this update"
                self._record(key, unfinished=False, failures=failures, retry_at=iso(retry), last_error=error)
                self._tell(self.jobs[key], "failed", error=error)

    def _report(self, text: str) -> None:
        self.progress = text
        self._tell(self.jobs[self.running], "running", progress=text)

    def _tell(self, job: Job, state: str, progress: str = "", error: Optional[str] = None,
              result: Optional[Dict[str, Any]] = None) -> None:
        if self.listener:
            try:
                self.listener({"key": job.key, "title": job.title, "state": state, "progress": progress, "error": error,
                               "result": result})
            except Exception:
                logger.exception("The listener for job news failed")

    async def _next(self) -> Optional[str]:
        if self.queue:
            return self.queue[0]
        settings = self.settings.get()
        if not settings["enabled"] or switched_off():
            return None
        state, moment = await io_bound(self._state), self.clock()
        return next((j.key for j in self.jobs.values()
                     if self._usable(j, settings) and self._is_due(j, state.get(j.key) or {}, moment)), None)

    async def step(self) -> Optional[str]:
        """Run the next queued or overdue job, if there is one and no other process is updating this folder."""
        if not await self._next():
            return None
        async with self.lock.hold() as mine:
            if mine:
                await io_bound(self._count_crashes)
            key = await self._next() if mine else None  # another process may have done it in the meantime
            if key:
                if key in self.queue:
                    self.queue.remove(key)
                await self.run_job(key)
            return key

    async def _loop(self, delay: bool) -> None:
        self._wake = asyncio.Event()
        if delay:
            await self._sleep(random.uniform(*self.start_delay))
        while self._task is asyncio.current_task():  # also ends if a stop came out as another error
            try:
                ran = await self.step()
                self.trouble = None
                if ran:
                    continue
            except Exception as exc:
                trouble = f"{type(exc).__name__}: {getattr(exc, 'strerror', None) or exc}"[:300]
                if trouble != self.trouble:  # once, not every minute
                    logger.exception("The update scheduler had a problem and goes on")
                self.trouble = trouble
                if self._task is not asyncio.current_task():
                    return
            await self._sleep(self.tick)

    async def _sleep(self, seconds: float) -> None:
        """Wait, or less if a job is queued."""
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    def _launch(self, delay: bool) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop(delay))

    async def start(self) -> None:
        """At the app's start. The first job begins after a short random delay."""
        if self._task is None and not switched_off():
            self._launch(delay=True)

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            _, waiting = await asyncio.wait({task}, timeout=STOP_WAIT)
            if waiting:
                logger.warning("The update %s did not stop in time; the app ends without it", self.running)
