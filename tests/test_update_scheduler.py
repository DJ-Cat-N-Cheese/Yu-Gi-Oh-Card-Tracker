"""The scheduler: catches up, runs one job at a time, survives failures, can be switched off."""

import asyncio
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.actor_context import get_current_actor
from src.services.sources import SourceError, SourceStore
from src.services.update_scheduler import SCHEDULER_OFF_ENV, Job, UpdateScheduler
from tests.test_sources import settings

START = datetime(2026, 12, 22, 8, tzinfo=timezone.utc)


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.delenv(SCHEDULER_OFF_ENV, raising=False)  # conftest.py switches the app's own scheduler off

    def build(jobs, config=None, **kwargs):
        clock = SimpleNamespace(now=START)
        scheduler = UpdateScheduler(jobs, SourceStore(str(tmp_path)), settings(config), lambda: clock.now, **kwargs)
        scheduler.time = clock
        return scheduler

    return build


def job(key, run, source="ygoprodeck", hours=24, due=None):
    return Job(key, key.title(), source, timedelta(hours=hours), run, due)


def counting(result=None, error=None):
    calls = []

    async def run(progress):
        calls.append(get_current_actor())
        progress("half way")
        if error:
            raise error
        return result

    run.calls = calls
    return run


def state(scheduler, key):
    return next(j for j in scheduler.status()["jobs"] if j["key"] == key)


def test_overdue_jobs_run_once_and_again_when_their_time_comes(make):
    a, b = counting({"n": 1}), counting()
    s = make([job("a", a), job("b", b, hours=168)])
    assert [asyncio.run(s.step()) for _ in range(3)] == ["a", "b", None]
    assert state(s, "a")["result"] == {"n": 1} and state(s, "a")["state"] == "waiting"
    assert a.calls[0].kind == "system"
    s.time.now += timedelta(hours=25)
    assert [asyncio.run(s.step()) for _ in range(2)] == ["a", None]
    assert len(b.calls) == 1


def test_a_failed_job_waits_and_does_not_stop_the_others(make):
    bad, good = counting(error=ValueError("broken")), counting()
    s = make([job("bad", bad), job("good", good)])
    assert [asyncio.run(s.step()) for _ in range(3)] == ["bad", "good", None]
    assert state(s, "bad")["last_error"] == "broken" and state(s, "bad")["last_success"] is None
    s.time.now += timedelta(minutes=16)
    assert asyncio.run(s.step()) == "bad"
    s.time.now += timedelta(minutes=16)
    assert asyncio.run(s.step()) is None  # the second wait is longer


def test_a_source_that_asked_for_a_pause_gets_it(make):
    s = make([job("a", counting(error=SourceError("ygoprodeck", "no", START + timedelta(hours=20))))])
    asyncio.run(s.step())
    s.time.now += timedelta(hours=19)
    assert asyncio.run(s.step()) is None
    s.time.now += timedelta(hours=2)
    assert asyncio.run(s.step()) == "a"


def test_switched_off_updates_and_sources_do_nothing_but_run_now_works(make):
    a = counting()
    s = make([job("a", a)], {"updates": {"enabled": False}})
    assert asyncio.run(s.step()) is None and state(s, "a")["state"] == "off"

    async def ask():
        assert s.run_now(["a"]) == ["a"]
        while not a.calls:
            await asyncio.sleep(0.01)
        await s.stop()

    asyncio.run(ask())
    s = make([job("a", a)], {"updates": {"sources": {"ygoprodeck": False}}})
    with pytest.raises(ValueError):
        s.run_now(["a"])
    with pytest.raises(LookupError):
        s.run_now(["x"])


def test_only_one_job_runs_at_a_time(make):
    active, most = [], []

    async def run(_):
        active.append(1)
        most.append(len(active))
        await asyncio.sleep(0.01)
        active.pop()

    s = make([job("a", run), job("b", run)])

    async def both():
        await asyncio.gather(s.run_job("a"), s.run_job("b"))

    asyncio.run(both())
    assert most == [1, 1]


def test_start_catches_up_and_stop_ends_it(make):
    a = counting()
    s = make([job("a", a)], start_delay=(0, 0), tick=0.01)

    async def life():
        await s.start()
        while not a.calls:
            await asyncio.sleep(0.01)
        await s.stop()
        assert not s.status()["active"]

    asyncio.run(life())


def test_a_wrong_clock_or_a_damaged_state_file_does_not_block(make, tmp_path):
    a = counting()
    s = make([job("a", a)])
    s._record("a", last_success="2099-01-01T00:00:00Z", retry_at="2099-01-01T00:00:00Z")
    assert asyncio.run(s.step()) == "a"
    (tmp_path / "jobs.json").write_text("[")
    assert asyncio.run(s.step()) == "a"


def test_the_new_modules_do_not_need_nicegui():
    code = ("import sys; import src.services.update_scheduler, src.services.sources, src.services.updates, "
            "src.services.price_collection, src.services.update_lock; sys.exit('nicegui' in sys.modules)")
    done = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True,
                          cwd=Path(__file__).parent.parent)
    assert done.returncode == 0, done.stderr
