"""Two processes on one data folder: only one updates."""

import asyncio
import json
import os
import subprocess
import sys
import textwrap
from datetime import timedelta
from pathlib import Path

import pytest

from src.services import update_lock
from src.services.sources import SourceStore
from src.services.update_lock import STALE, UpdateLock
from src.services.update_scheduler import SCHEDULER_OFF_ENV, Job, UpdateScheduler
from tests.test_sources import settings

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def lock(tmp_path):
    time = [0.0]

    def build(**kwargs):
        made = UpdateLock(lambda: str(tmp_path / "updates.lock"), clock=lambda: time[0], **kwargs)
        made.time = time
        return made

    return build


def test_only_one_owner_and_a_release_frees_it(lock):
    a, b = lock(), lock()
    assert a.acquire() and not b.acquire() and b.held_by_other and not a.held_by_other
    b.release()  # not b's to release
    assert not b.acquire()
    a.release()
    assert b.acquire()


def test_a_dead_owner_is_replaced_only_after_a_while(lock):
    a, b, c = lock(), lock(), lock()
    a.acquire()
    assert not b.acquire()
    b.time[0] = STALE - 1
    assert not b.acquire()
    a._count(1)  # alive after all
    b.time[0] = STALE + 1
    assert not b.acquire()
    b.time[0] = 3 * STALE
    assert b.acquire() and not c.acquire() and a._count(2) is False


def test_a_new_owner_is_not_thrown_out_by_a_late_decision(lock, monkeypatch):
    a, b, c = lock(), lock(), lock()
    a.acquire()
    b.acquire(), c.acquire()
    b.time[0] = STALE + 1
    real = os.rename

    def rename(src, dst):  # c takes over exactly between b's look and b's move
        monkeypatch.setattr(os, "rename", real)
        assert c.acquire()
        real(src, dst)

    monkeypatch.setattr(os, "rename", rename)
    assert not b.acquire()
    assert c._count(1) and b.held_by_other


def test_work_stops_when_the_lock_is_lost(lock):
    a = lock(beat=0.01)

    async def work():
        async with a.hold() as mine:
            assert mine
            Path(a.path).write_text(json.dumps({"owner": "somebody else"}))
            await asyncio.sleep(5)

    with pytest.raises(RuntimeError, match="taken over"):
        asyncio.run(work())
    assert Path(a.path).exists()


def broken_writes(monkeypatch, fails):
    real = update_lock.write_atomic
    tries = []

    def write(path, data):
        tries.append(1)
        if fails(len(tries)):
            raise PermissionError("in use")
        real(path, data)

    monkeypatch.setattr(update_lock, "write_atomic", write)


def test_one_failed_heartbeat_does_not_end_the_heartbeat(lock, monkeypatch):
    broken_writes(monkeypatch, lambda n: n == 1)
    a = lock(beat=0.01)

    async def work():
        async with a.hold():
            while json.loads(Path(a.path).read_text())["count"] < 3:
                await asyncio.sleep(0.01)

    asyncio.run(asyncio.wait_for(work(), 20))


def test_work_stops_before_somebody_else_may_take_over(lock, monkeypatch):
    broken_writes(monkeypatch, lambda n: True)
    a, b = lock(beat=0.01), lock()
    reached = []

    async def work():
        async with a.hold():
            assert not b.acquire()
            await asyncio.sleep(0.03)
            a.time[0] = STALE / 2 - 1
            await asyncio.sleep(0.1)
            reached.append("still working")
            a.time[0] = STALE / 2 + 1
            await asyncio.sleep(5)
            reached.append("too long")

    with pytest.raises(RuntimeError, match="taken over"):
        asyncio.run(work())
    assert reached == ["still working"]


def test_a_waiting_process_finds_the_work_done(tmp_path, monkeypatch):
    monkeypatch.delenv(SCHEDULER_OFF_ENV, raising=False)
    runs = []

    async def fetch(_):
        runs.append(1)
        await asyncio.sleep(0.05)

    def scheduler():
        return UpdateScheduler([Job("a", "A", "ygoprodeck", timedelta(days=1), fetch)], SourceStore(str(tmp_path)), settings())

    async def both():
        one, two = scheduler(), scheduler()
        first = await asyncio.gather(one.step(), two.step())
        return first, await two.step()

    first, after = asyncio.run(both())
    assert sorted(first, key=str) == ["None", "a"] or set(first) == {None, "a"}
    assert after is None and runs == [1]


def test_two_real_processes_fetch_once(tmp_path):
    code = textwrap.dedent("""
        import asyncio, sys
        from datetime import timedelta
        from pathlib import Path
        from src.services.sources import SourceStore
        from src.services.update_scheduler import Job, UpdateScheduler
        folder = Path(sys.argv[1])
        async def fetch(_):
            with open(folder / "fetches", "a") as out:
                out.write("x")
            await asyncio.sleep(0.5)
        async def main():
            job = Job("a", "A", "ygoprodeck", timedelta(days=1), fetch)
            s = UpdateScheduler([job], SourceStore(str(folder)), start_delay=(0, 0), tick=0.05)
            await s.start()
            await asyncio.sleep(2)
            await s.stop()
        asyncio.run(main())
    """)
    env = {k: v for k, v in os.environ.items() if k != SCHEDULER_OFF_ENV} | {"PYTHONPATH": str(REPO)}
    running = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], cwd=tmp_path, env=env) for _ in range(3)]
    assert [p.wait(30) for p in running] == [0, 0, 0]
    assert (tmp_path / "fetches").read_text() == "x" and not (tmp_path / "updates.lock").exists()
