"""Run one job of the update scheduler in a child process, so that its memory goes back to the system when it ends.

Collecting prices, building the values or reading marketplace lists needs several hundred MB while it runs. In the
server process that memory stays reserved afterwards: Python and glibc keep freed heap pages for later. A child
process that exits returns all of it.

    python -m src.services.job_child <job key> <correlation id>

The child builds the same services as the app (``src.services.updates``), runs the job's own ``run`` and writes JSON
lines to stdout: ``{"progress": ...}``, finally ``{"result": ...}``, ``{"stopped": true}`` or ``{"error": ...}``. Its
log goes to stderr; the server writes every line into its own log.

* Only jobs that work with files run here (:data:`CHILD_JOBS`). Their results reach the server through files, which it
  reads again when they change (``PriceBook.current`` compares the file's stamp). The catalog jobs change the
  server's loaded card database and stay in the server.
* Files that the server writes too are held across processes (``lock_across_processes``): ``sources/status.json``
  and ``prices/collection_totals.json``.
* Stopping keeps the scheduler's rule: SIGTERM cancels the job like the app's stop does, so it ends at its next
  ``check`` and never between a write and its history entry.
* A source's back-off is passed on (``SourceError`` with ``retry_at``), so the scheduler waits as before.
* Windows, packaged builds and ``OPENYUGI_JOBS_IN_PROCESS=1`` keep these jobs in the server.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import uuid
from contextlib import suppress
from dataclasses import replace
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.core import live
from src.services.update_scheduler import STOP_WAIT

logger = logging.getLogger(__name__)

CHILD_ENV = "OPENYUGI_JOB_CHILD"
IN_PROCESS_ENV = "OPENYUGI_JOBS_IN_PROCESS"
CHILD_JOBS = ("prices_cardmarket", "prices_tcgplayer", "products_tcgplayer", "values", "thin_prices")
STOP_GRACE = STOP_WAIT - 3.0  # leave time to reap the process and finish relaying its log
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def enabled() -> bool:
    """Packaged executables cannot run -m. Windows cannot cancel this child via SIGTERM."""
    if getattr(sys, "frozen", False) or sys.platform == "win32":
        return False
    return os.environ.get(IN_PROCESS_ENV, "").lower() not in ("1", "true", "yes") and not os.environ.get(CHILD_ENV)


def _say(**message: Any) -> None:
    sys.stdout.write(json.dumps(message, default=str) + "\n")
    sys.stdout.flush()


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    key = argv[0]
    correlation = argv[1] if len(argv) > 1 else None
    os.environ[CHILD_ENV] = "1"
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(name)s - %(levelname)s - %(message)s")
    from src.core.actor_context import Actor, acting_as
    from src.core.audit import audit
    from src.services import memory_budget, updates
    from src.services.sources import SOURCES, SourceError, iso
    memory_budget.configure_allocator()  # the child's own heaps: as few as the server's

    job = updates.update_scheduler.jobs[key]

    async def go() -> Dict[str, Any]:
        task = asyncio.current_task()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        # Like UpdateScheduler._work: the same actor and the same batch of history entries.
        with acting_as(Actor(kind="system", name="automatic updates", source="system")), \
                audit.batch(job.title, source="system", correlation_id=correlation):
            return await job.run(lambda text: _say(progress=text)) or {}

    try:
        _say(result=asyncio.run(go()))
        return 0
    except asyncio.CancelledError:
        _say(stopped=True)
        return 3
    except SourceError as exc:
        text = str(exc)
        title = SOURCES[exc.source].title + ": " if exc.source in SOURCES else f"{exc.source}: "
        _say(error=text, source=exc.source, message=text[len(title):] if text.startswith(title) else text,
             retry_at=iso(exc.retry_at) if exc.retry_at else None)
        return 2
    except Exception as exc:  # the server turns it into the job's failure
        logger.exception("Update %s failed", key)
        _say(error=f"{type(exc).__name__}: {exc}"[:500])
        return 1
    finally:
        try:
            audit.stop_retry_worker()
        except Exception:
            pass


def _child_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (REPO_ROOT, env.get("PYTHONPATH")) if p)
    return env


async def _stop(proc: asyncio.subprocess.Process) -> None:
    # Once the reader is cancelled, a final progress message can fill the pipe.
    # Keep draining it while the child finishes its write and history entry.
    async def drain() -> None:
        while await proc.stdout.read(65536):
            pass

    reader = asyncio.create_task(drain())
    try:
        with suppress(ProcessLookupError):  # it may have exited between the check and the signal
            proc.send_signal(signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), STOP_GRACE)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


def in_child(key: str, local_run: Callable[..., Awaitable[Optional[Dict[str, Any]]]]) -> Callable[..., Awaitable[Any]]:
    """The job's ``run`` for the scheduler: the same work, in a child process (unless switched off)."""

    async def run(progress: Callable[[str], None]) -> Optional[Dict[str, Any]]:
        if not enabled():
            return await local_run(progress)
        from src.services.sources import SourceError, parse_iso

        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "src.services.job_child", key, str(uuid.uuid4()),
            cwd=os.getcwd(),  # the data folder is relative to the server's working directory
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=_child_env(), limit=16 * 1024 * 1024)
        tail: List[str] = []

        async def relay_log() -> None:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    return
                text = line.decode("utf-8", "replace").rstrip()
                tail[:] = (tail + [text])[-20:]
                logger.info("[update %s] %s", key, text)

        log_task = asyncio.ensure_future(relay_log())
        last: Dict[str, Any] = {}
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if "progress" in message:
                    progress(str(message["progress"]))
                else:
                    last = message
            await proc.wait()
        finally:
            if proc.returncode is None:
                await _stop(proc)
            # The server cannot hear the child's price audit entries. Even a failed
            # or cancelled job can have saved a day before stopping.
            if key in ("prices_cardmarket", "prices_tcgplayer", "thin_prices"):
                live.publish("changes", "changed", {"areas": ["app"]})
            _, pending = await asyncio.wait([log_task], timeout=1)
            if pending:
                log_task.cancel()
            await asyncio.gather(log_task, return_exceptions=True)
        if "result" in last and proc.returncode == 0:
            return last["result"]
        if last.get("source"):
            retry = parse_iso(last["retry_at"]) if last.get("retry_at") else None
            raise SourceError(last["source"], last.get("message") or last.get("error") or "failed", retry)
        if last.get("stopped"):
            raise asyncio.CancelledError()
        raise RuntimeError(last.get("error") or f"the job's process ended with code {proc.returncode}: "
                           + " | ".join(tail[-3:])[-300:])

    return run


def isolate(jobs: List[Any]) -> List[Any]:
    """The scheduler's jobs, those in :data:`CHILD_JOBS` running in a child process."""
    return [replace(job, run=in_child(job.key, job.run)) if job.key in CHILD_JOBS else job for job in jobs]


if __name__ == "__main__":
    sys.exit(main())
