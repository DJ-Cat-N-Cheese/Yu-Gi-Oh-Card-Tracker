"""Memory limits from the cgroup, the Low Memory mode and the shared slot for expensive work."""

import asyncio
import gc
import os
import subprocess
import sys
import threading
import time

import pytest

from src.services import memory_budget as mb


def test_limits_come_from_the_cgroup(monkeypatch, tmp_path):
    files = {"/sys/fs/cgroup/memory.max": "4294967296", "/sys/fs/cgroup/cpu.max": "200000 100000"}
    monkeypatch.setattr(mb, "_read", lambda path: files.get(path, ""))
    found = mb.limits()
    assert found.memory == 4 * 1024 ** 3 and found.cpus == 2.0
    files["/sys/fs/cgroup/memory.max"] = "max"
    assert mb.limits().memory is None or mb.limits().memory > 0  # falls back to the machine


def test_low_memory_mode_auto_on_off(monkeypatch):
    monkeypatch.setattr(mb, "limits", lambda: mb.Limits(4 * 1024 ** 3, 2.0))
    for chosen, expected in (("auto", True), ("off", False), ("on", True), ("nonsense", True)):
        monkeypatch.setattr(mb, "_mode_setting", lambda c=chosen: c)
        assert mb.low_memory() is expected, chosen
    monkeypatch.setattr(mb, "limits", lambda: mb.Limits(32 * 1024 ** 3, 8.0))
    monkeypatch.setattr(mb, "_mode_setting", lambda: "auto")
    assert mb.low_memory() is False and mb.heavy_limit() == 3


def test_one_expensive_job_at_a_time_in_low_memory_mode(monkeypatch):
    monkeypatch.setattr(mb, "heavy_limit", lambda: 1)
    order, waits = [], []

    async def job(name, seconds):
        async with mb.heavy(name, on_wait=waits.append):
            order.append(f"{name} start")
            await asyncio.sleep(seconds)
            order.append(f"{name} end")

    async def go():
        await asyncio.gather(job("prices", 1.2), job("index", 0.1))

    asyncio.run(go())
    assert order == ["prices start", "prices end", "index start", "index end"]
    assert waits and "update" not in waits[0] and "prices" in waits[0]


def test_the_slot_is_reentrant_for_the_same_work(monkeypatch):
    monkeypatch.setattr(mb, "heavy_limit", lambda: 1)

    async def outer():
        async with mb.heavy("values"):
            async with mb.heavy("nested"):  # would wait for itself forever otherwise
                return True

    assert asyncio.run(asyncio.wait_for(outer(), 5))
    assert mb.running() == {}


def test_release_and_allocator_do_not_fail():
    mb.release()
    assert isinstance(mb.configure_allocator(), bool)
    assert not sys.platform.startswith("linux") or mb.rss_mb() > 0  # only Linux has /proc
    assert set(mb.summary()) >= {"mode", "low_memory", "memory_limit_mb", "cpus", "heavy_limit"}


def test_expensive_work_waits_while_memory_is_short(monkeypatch):
    files = {"/sys/fs/cgroup/memory.pressure": "some avg10=42.00 avg60=3.00 avg300=1.00 total=1\nfull avg10=0 avg60=0 avg300=0 total=0"}
    monkeypatch.setattr(mb, "_read", lambda path: files.get(path, ""))
    assert mb.under_pressure() is True
    files["/sys/fs/cgroup/memory.pressure"] = "some avg10=0.50 avg60=0 avg300=0 total=1"
    assert mb.under_pressure() is False
    files.clear()
    assert mb.under_pressure() is False  # no pressure information (cgroup v1, other systems): never waits

    states = iter([True, True, False])
    monkeypatch.setattr(mb, "under_pressure", lambda: next(states, False))
    monkeypatch.setattr(mb, "low_memory", lambda: True)
    slept, told = [], []

    async def fast_sleep(seconds):
        slept.append(seconds)

    async def go():
        monkeypatch.setattr(mb.asyncio, "sleep", fast_sleep)
        async with mb.heavy("values", on_wait=told.append):
            return "ran"

    assert asyncio.run(go()) == "ran" and slept == [5.0, 5.0] and told == ["free memory", "free memory"]


def test_a_finished_job_is_not_held_up_or_cancelled_by_the_clean_up(monkeypatch):
    """The clean-up after expensive work runs on its own: a cancellation right after the work (a shutdown, the end of
    a test) must not reach the work's own code, which would report a finished job as cancelled."""
    gate = threading.Event()
    monkeypatch.setattr(mb, "release", lambda: gate.wait(5))
    seen = []

    async def job():
        try:
            async with mb.heavy("deck generation"):
                pass
            seen.append("finished")
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise

    async def go():
        task = asyncio.ensure_future(job())
        await asyncio.sleep(0.05)
        task.cancel()  # the clean-up still waits for the gate
        await asyncio.gather(task, return_exceptions=True)

    try:
        asyncio.run(go())
    finally:
        gate.set()
    assert seen == ["finished"] and mb.running() == {}


def test_without_proc_the_server_memory_is_unknown_and_nothing_breaks(monkeypatch, caplog):
    """Windows has no /proc, no cgroups and no os.sysconf: no limit is found, the server's memory is not known, Low Memory
    mode stays off in auto, and heavy work still runs and is logged."""
    monkeypatch.setattr(mb, "_read", lambda path: "")
    monkeypatch.delattr(mb.os, "sysconf", raising=False)
    monkeypatch.setattr(mb, "_mode_setting", lambda: "auto")
    assert mb.rss_mb() is None and mb.limits().memory is None
    assert mb.summary()["server_mb"] is None and mb.low_memory() is False

    async def run():
        async with mb.heavy("test"):
            pass

    with caplog.at_level("INFO", logger=mb.logger.name):
        asyncio.run(run())
    assert "server None → None MB" in caplog.text and "Logging error" not in caplog.text


def _short_of_memory(monkeypatch):
    monkeypatch.setattr(mb, "heavy_limit", lambda: 1)
    monkeypatch.setattr(mb, "low_memory", lambda: True)
    monkeypatch.setattr(mb, "under_pressure", lambda: True)
    monkeypatch.setattr(mb, "_running", {})


def test_a_job_cancelled_while_it_waits_for_memory_gives_the_slot_back(monkeypatch):
    _short_of_memory(monkeypatch)

    async def job():
        async with mb.heavy("values"):
            raise AssertionError("it was cancelled before its turn")

    async def go():
        task = asyncio.ensure_future(job())
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    assert mb.running() == {}


@pytest.mark.parametrize("broken", ["on_wait", "under_pressure", "low_memory"])
def test_an_error_before_the_work_gives_the_slot_back(monkeypatch, broken):
    _short_of_memory(monkeypatch)

    def boom(*_):
        if broken == "low_memory" and not mb.running():  # asked for the limit of the slot first
            return True
        raise RuntimeError("boom")

    if broken != "on_wait":
        monkeypatch.setattr(mb, broken, boom)

    async def job():
        async with mb.heavy("values", on_wait=boom if broken == "on_wait" else None):
            pass

    with pytest.raises(RuntimeError):
        asyncio.run(job())
    assert mb.running() == {}


GB = 1024 ** 3


def _system(monkeypatch, files, machine=16 * GB, cpus=8):
    monkeypatch.setattr(mb, "_read", lambda path: files.get(path, ""))
    monkeypatch.setattr(mb.os, "sysconf", lambda name: {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": machine // 4096}[name],
                        raising=False)
    monkeypatch.setattr(mb.os, "sched_getaffinity", lambda pid: set(range(cpus)), raising=False)


def test_the_limits_of_a_service_lie_in_its_own_cgroup_or_above(monkeypatch):
    """A systemd service with MemoryMax and CPUQuota: the root folder names no limit."""
    root = "/sys/fs/cgroup"
    _system(monkeypatch, {
        "/proc/self/cgroup": "0::/system.slice/openyugi.service",
        f"{root}/system.slice/openyugi.service/memory.max": str(6 * GB),
        f"{root}/system.slice/openyugi.service/cpu.max": "max 100000",
        f"{root}/system.slice/memory.max": str(4 * GB),  # the smallest one on the way up counts
        f"{root}/system.slice/cpu.max": "200000 100000",
    })
    assert mb.limits() == mb.Limits(4 * GB, 2.0)


def test_the_limits_of_cgroup_v1(monkeypatch):
    root = "/sys/fs/cgroup"
    _system(monkeypatch, {
        "/proc/self/cgroup": "5:memory:/docker/abc\n3:cpu,cpuacct:/docker/abc\n1:name=systemd:/docker/abc",
        f"{root}/memory/memory.limit_in_bytes": str(2 * GB),  # inside the container its own folder is the root
        f"{root}/cpu/cpu.cfs_quota_us": "150000",
        f"{root}/cpu/cpu.cfs_period_us": "100000",
    })
    assert mb.limits() == mb.Limits(2 * GB, 1.5)


def test_a_limit_above_the_machine_and_no_quota_do_not_count(monkeypatch):
    root = "/sys/fs/cgroup"
    _system(monkeypatch, {
        f"{root}/memory/memory.limit_in_bytes": str(64 * GB),
        f"{root}/cpu/cpu.cfs_quota_us": "-1",
        f"{root}/cpu/cpu.cfs_period_us": "100000",
    })
    assert mb.limits() == mb.Limits(16 * GB, 8.0)


def test_the_pressure_is_that_of_the_own_cgroup(monkeypatch):
    calm, short = "some avg10=0.00 avg60=0 avg300=0 total=0", "some avg10=42.00 avg60=0 avg300=0 total=0"
    _system(monkeypatch, {"/proc/self/cgroup": "0::/system.slice/openyugi.service",
                          "/sys/fs/cgroup/system.slice/openyugi.service/memory.pressure": short,
                          "/sys/fs/cgroup/memory.pressure": calm})
    assert mb.under_pressure() is True


def test_the_allocator_is_reached_without_starting_a_program(monkeypatch):
    """``find_library`` runs ldconfig on Linux, at every start of the app and of each of its helper processes."""
    import ctypes.util

    def looked(name):
        raise AssertionError("searched for the C library")

    monkeypatch.setattr(ctypes.util, "find_library", looked)
    mb.configure_allocator()
    mb.release()


@pytest.mark.parametrize("name, configured", [("__mp_main__", False), ("main", True)])
def test_main_leaves_helper_processes_as_they_were(tmp_path, name, configured):
    """The scanner's own process loads main.py again (as ``__mp_main__``)."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import runpy, sys\nsys.path.insert(0, sys.argv[1])\n"
            "from src.services import memory_budget\nfrom src.core import waiting_restore\n"
            "waiting_restore.before_start = lambda *a, **k: None\n"
            "memory_budget.configure_allocator = lambda: print('configured')\n"
            "runpy.run_path(sys.argv[1] + '/main.py', run_name=sys.argv[2])\n"
            "print('app built' if 'src.web.app' in sys.modules else 'no app')")
    done = subprocess.run([sys.executable, "-c", code, root, name], cwd=tmp_path, capture_output=True, text=True,
                          env={**os.environ, "OPENYUGI_AUTO_UPDATES": "off"}, timeout=60)
    assert done.returncode == 0, done.stderr
    assert ("configured" in done.stdout) is configured
    assert ("app built" in done.stdout) is configured  # a helper process needs none of the app


def test_a_container_whose_limit_is_set_above_it_counts_what_meminfo_says(monkeypatch):
    """Proxmox LXC: the cgroup inside says "max" and sysconf answers with the host's memory; lxcfs shows the
    container's in /proc/meminfo."""
    _system(monkeypatch, {"/sys/fs/cgroup/memory.max": "max",
                          "/proc/meminfo": f"MemTotal:       {4 * GB // 1024} kB\nMemFree:        1024 kB"}, machine=64 * GB)
    monkeypatch.setattr(mb, "_mode_setting", lambda: "auto")
    assert mb.limits().memory == 4 * GB and mb.low_memory() is True


def test_choosing_off_ends_the_wait_for_memory(monkeypatch):
    _short_of_memory(monkeypatch)
    chosen = {"low": True}
    monkeypatch.setattr(mb, "low_memory", lambda: chosen["low"])
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        chosen["low"] = False  # somebody chooses Off meanwhile
        if len(slept) > 3:
            raise AssertionError("still waiting")

    async def job():
        monkeypatch.setattr(mb.asyncio, "sleep", sleep)
        async with mb.heavy("values"):
            pass

    asyncio.run(job())
    assert slept == [5.0]


def test_the_clean_up_does_not_collect_while_page_work_runs_without_the_collector():
    from src.services.offload import without_collector

    full = []
    count = lambda phase, info: full.append(info) if phase == "start" and info["generation"] == 2 else None
    with without_collector():
        gc.callbacks.append(count)
        try:
            mb.release()
        finally:
            gc.callbacks.remove(count)
    assert full == []
