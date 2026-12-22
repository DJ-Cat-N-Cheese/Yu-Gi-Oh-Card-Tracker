"""The app stops while a job calculates in a thread: the thread ends first, and nothing is left half written."""

import asyncio
import gzip
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.services import value_job
from src.services.app_shutdown import save_then_stop
from src.services.offload import Stopped, stoppable
from src.services.sources import SourceStore
from src.services.update_scheduler import SCHEDULER_OFF_ENV, Job, UpdateScheduler
from tests.test_market_values import catalog, collection, world  # noqa: F401 (fixture)
from tests.test_sources import settings


def test_shutdown_waits_for_the_thread_and_the_job_is_due_again(tmp_path, monkeypatch):
    monkeypatch.delenv(SCHEDULER_OFF_ENV, raising=False)
    log, working = [], threading.Event()

    def work(check):
        working.set()
        try:
            for _ in range(1000):
                time.sleep(0.01)
                check()
            log.append("finished")
        finally:
            time.sleep(0.05)
            log.append("thread ended")

    async def job(progress):
        await stoppable(work)

    scheduler = UpdateScheduler([Job("values", "Values", None, timedelta(days=1), job)], SourceStore(str(tmp_path)),
                                settings(), start_delay=(0, 0))

    async def save():
        log.append("edits saved")

    async def app():
        await scheduler.start()
        await asyncio.to_thread(working.wait, 5)
        await save_then_stop(save, scheduler.stop)
        log.append("stopped")

    asyncio.run(app())
    assert log == ["edits saved", "thread ended", "stopped"]
    entry = scheduler.status()["jobs"][0]
    assert entry["state"] == "due" and not entry["last_error"] and not entry["retry_at"]


def test_results_and_errors_of_the_work_come_through():
    def fails(check):
        raise OSError("no space left")

    assert asyncio.run(stoppable(lambda a, check: a + 1, 1)) == 2
    with pytest.raises(OSError):
        asyncio.run(stoppable(fails))


def results(folder):
    """What the job wrote, without the times. Fails on anything half written."""
    found = {}
    for path in Path(folder).rglob("*"):
        assert not path.name.endswith(".part"), path
        if path.name in ("links.json.gz", "current.json.gz", "collection_totals.json", "values_state.json"):
            document = json.loads(gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes())
            document.pop("made_at", None)
            found[path.name] = document
    return found


@pytest.mark.parametrize("earlier", [False, True])
def test_a_stop_at_any_point_leaves_whole_files_and_the_next_run_completes(world, monkeypatch, earlier):  # noqa: F811
    world.files.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 2)), "mine.json")
    moment = datetime.now(timezone.utc)
    asyncio.run(world.job.run())
    complete = results(world.archive.directory)
    assert set(complete) == {"links.json.gz", "current.json.gz", "collection_totals.json", "values_state.json"}
    stops = 0
    while True:
        for name in complete:
            if not earlier or name == "values_state.json":  # earlier: old files are there, but have to be made again
                Path(world.archive.directory, name).unlink(missing_ok=True)
        left = [stops]

        async def interrupted(work, *args):
            def check():
                if left[0] == 0:
                    raise Stopped
                left[0] -= 1
            return await asyncio.to_thread(work, *args, check)

        monkeypatch.setattr(value_job, "stoppable", interrupted)
        try:
            asyncio.run(world.job.run())
            break
        except Stopped:
            pass
        stops += 1
        found = results(world.archive.directory)
        assert "values_state.json" not in found and all(found[name] == complete[name] for name in found)
        assert world.job.due(moment, None)
        monkeypatch.undo()
        asyncio.run(world.job.run())
        assert results(world.archive.directory) == complete
    assert stops > 10
