"""The scheduler: catches up, runs one job at a time, survives failures, can be switched off."""

import asyncio
import os
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.actor_context import get_current_actor
from src.services import update_scheduler
from src.services.sources import SourceError, SourceStore
from src.services.update_scheduler import SCHEDULER_OFF_ENV, Job, UpdateScheduler, UpdatesOff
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


def test_the_environment_switch_also_stops_run_now(make, monkeypatch):
    a = counting()
    s = make([job("a", a)])
    monkeypatch.setenv(SCHEDULER_OFF_ENV, "off")
    with pytest.raises(UpdatesOff, match=SCHEDULER_OFF_ENV):
        s.run_now(["a"])
    assert not s.queue and not a.calls


def test_the_same_job_named_twice_runs_once(make):
    a = counting()

    async def ask():
        s = make([job("a", a)], {"updates": {"enabled": False}})
        assert s.run_now(["a", "a"]) == ["a"]
        await asyncio.sleep(0.2)
        await s.stop()

    asyncio.run(ask())
    assert len(a.calls) == 1


def test_a_job_that_kills_the_app_waits_longer_every_time(tmp_path):
    """Real processes, each killed in the middle of the job."""
    code = textwrap.dedent("""
        import asyncio, os, signal, sys
        from datetime import datetime, timedelta, timezone
        from src.services import update_lock
        from src.services.sources import SourceStore
        from src.services.update_scheduler import Job, UpdateScheduler
        update_lock.STALE = 0
        async def fetch(_):
            print("fetch", flush=True)
            os.kill(os.getpid(), signal.SIGKILL)
        moment = datetime(2026, 12, 22, 8, tzinfo=timezone.utc) + timedelta(minutes=int(sys.argv[2]))
        s = UpdateScheduler([Job("a", "A", "ygoprodeck", timedelta(days=1), fetch)], SourceStore(sys.argv[1]), clock=lambda: moment)
        asyncio.run(s.step())
    """)
    env = {k: v for k, v in os.environ.items() if k != SCHEDULER_OFF_ENV} | {"PYTHONPATH": str(Path(__file__).parents[1])}
    fetched = []
    for minute in range(0, 60, 5):  # a supervisor restarts the app every five minutes
        done = subprocess.run([sys.executable, "-c", code, str(tmp_path), str(minute)], cwd=tmp_path, env=env, check=False,
                              capture_output=True, text=True)
        if done.stdout:
            fetched.append(minute)
        else:
            assert done.returncode == 0, done.stderr
    assert fetched == [0, 20, 55]  # counted at the next start (5, 25, 60): 15 minutes, 30 minutes, 60 minutes


def test_an_orderly_stop_is_not_a_failure(make):
    async def slow(_):
        await asyncio.sleep(5)

    s = make([job("a", slow)], start_delay=(0, 0), tick=0.01)

    async def life():
        await s.start()
        while s.running is None:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        await s.stop()

    asyncio.run(life())
    assert state(s, "a")["last_started"] and state(s, "a")["state"] == "due" and state(s, "a")["last_error"] is None
    assert not (Path(s.store.directory) / "updates.lock").exists()


@pytest.fixture
def read_only(tmp_path):
    folder = tmp_path / "locked"
    folder.mkdir()
    yield folder
    folder.chmod(0o755)


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs file permissions")
def test_a_folder_that_cannot_be_written_stops_neither_the_app_nor_the_status(make, read_only):
    from src.services.price_collection import PriceArchive, PriceCollection
    from src.services.sources import SourceClient

    async def slow(_):
        await asyncio.sleep(30)

    s = make([job("a", slow)], start_delay=(0, 0), tick=0.01)
    s.store = SourceStore(str(read_only))

    async def life():
        await s.start()
        while s.running is None:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        read_only.chmod(0o555)
        await asyncio.wait_for(s.stop(), 5)

    asyncio.run(life())
    client = SourceClient(s.store, s.settings)
    due = UpdateScheduler(PriceCollection(client, PriceArchive(str(read_only / "p"))).jobs(), s.store, s.settings)
    assert due.status()["problem"].startswith("The data folder cannot be written")
    assert s.store.spread() == s.store.spread()
    read_only.chmod(0o755)
    assert due.status()["problem"] is None


def test_the_end_of_the_app_does_not_wait_for_a_job_that_hangs(make, monkeypatch, caplog):
    monkeypatch.setattr(update_scheduler, "STOP_WAIT", 0.1)

    async def stubborn(_):
        for _ in range(3):
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                pass

    s = make([job("a", stubborn)], start_delay=(0, 0), tick=0.01)

    async def life():
        await s.start()
        while s.running is None:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        await asyncio.wait_for(s.stop(), 1)

    asyncio.run(life())
    assert "did not stop in time" in caplog.text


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


def test_the_new_modules_do_not_need_nicegui(tmp_path):
    code = ("import sys; import src.services.update_scheduler, src.services.sources, src.services.updates, "
            "src.services.price_collection, src.services.update_lock, src.services.yugipedia_sets, src.services.catalog_updates; sys.exit('nicegui' in sys.modules)")
    done = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True, cwd=tmp_path,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent)})  # they create data/ where they start
    assert done.returncode == 0, done.stderr


def test_the_collector_waits_during_heavy_work_and_is_back_afterwards():
    import gc

    from src.services.offload import heavy, without_collector

    async def work():
        with pytest.raises(ZeroDivisionError):
            await heavy(lambda: 1 / 0)
        return await asyncio.gather(heavy(gc.isenabled), heavy(gc.isenabled))

    assert asyncio.run(work()) == [False, False] and gc.isenabled()
    gc.disable()
    try:
        with without_collector():
            pass
        assert not gc.isenabled()  # as it was
    finally:
        gc.enable()
        gc.unfreeze()


@pytest.mark.parametrize("trouble", ["stopped", "start", "end"])
def test_both_pages_hear_how_a_run_ended_whatever_went_wrong(make, monkeypatch, trouble):
    told = []
    working = asyncio.Event()

    async def work(_progress):
        if trouble == "stopped":
            working.set()
            await asyncio.sleep(60)

    s = make([job("a", work)], listener=told.append)
    record = s._record

    def full(key, **values):
        if ("last_started" in values) if trouble == "start" else ("last_success" in values):
            raise OSError(28, "No space left on device")
        record(key, **values)

    if trouble != "stopped":
        monkeypatch.setattr(s, "_record", full)

    async def go():
        task = asyncio.create_task(s.run_job("a"))
        if trouble == "stopped":
            await working.wait()
            task.cancel()
        with pytest.raises((asyncio.CancelledError, OSError)):
            await task

    asyncio.run(go())
    assert s.running is None and [t["state"] for t in told] == ["running", "cancelled" if trouble == "stopped" else "failed"]
    assert trouble == "stopped" or "No space left" in told[-1]["error"]


def test_the_jobs_page_also_hears_of_a_run_that_took_the_app_down(make):
    told = []
    s = make([job("a", counting())], listener=told.append)
    s._record("a", unfinished=True)
    s._count_crashes()
    assert [(t["state"], t["error"]) for t in told] == [("failed", state(s, "a")["last_error"])]


def test_a_running_job_is_queued_once_more_only_if_asked_and_its_other_sources_are_listed(make):
    ran = []

    async def run(_):
        ran.append(1)
        if len(ran) == 1:
            s.run_now(["a"])
            assert s.queue == []
            s.run_now(["a"], again=True)
            s.run_now(["a"], again=True)
            assert s.queue == ["a"]

    s = make([Job("a", "A", "ygoprodeck", timedelta(days=1), run, also=("konami",))])
    asyncio.run(s.step())
    asyncio.run(s.step())
    assert len(ran) == 2 and s.queue == []
    assert [source["key"] for source in s.status()["sources"]] == ["ygoprodeck", "konami"]


def test_what_heavy_work_leaves_in_circles_is_freed_afterwards():
    """gc.freeze at the end of heavy work set aside the work's result while its caller still held it: a circle in
    it was never freed (a whole catalog view after every catalog update)."""
    import gc
    import weakref

    from src.services.offload import heavy, settle, without_collector

    class Node:
        pass

    def make():
        node = Node()
        node.self = node  # a circle: only the collector frees it
        return node

    async def work():
        node = await heavy(make)
        return weakref.ref(node)

    gone = asyncio.run(work())
    gc.collect()
    assert gone() is None
    try:
        with without_collector():
            assert settle() is False  # never while heavy work runs
        kept = make()
        assert settle() is True and gc.get_freeze_count() > 0  # what lasts is set aside ...
        ref = weakref.ref(kept)
        del kept
        assert settle() is True and ref() is None  # ... and looked at again the next time
    finally:
        gc.unfreeze()


def test_a_job_that_waits_for_memory_says_so_and_does_not_hold_up_the_end(make, monkeypatch):
    from src.services import memory_budget

    monkeypatch.setattr(memory_budget, "low_memory", lambda: True)
    monkeypatch.setattr(memory_budget, "under_pressure", lambda: True)
    monkeypatch.setattr(memory_budget, "_running", {})
    ran, told = [], []
    scheduler = make([job("a", counting())], listener=told.append)

    async def go():
        scheduler.run_now(["a"])
        for _ in range(200):
            if scheduler.progress:
                break
            await asyncio.sleep(0.02)
        seen = scheduler.status()["jobs"][0], list(memory_budget.running().values())
        await asyncio.wait_for(scheduler.stop(), 2)
        return seen

    shown, running = asyncio.run(go())
    assert (shown["state"], shown["progress"]) == ("running", "Waiting for free memory")
    assert running == ["A"]  # its title, not the internal key
    assert memory_budget.running() == {} and scheduler.running is None and told[-1]["state"] == "cancelled"
