"""Update jobs in a child process: progress, results, a source's back-off, stopping, and a real child run."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.services import job_child
from src.services.sources import SourceError


REAL_EXEC = asyncio.create_subprocess_exec


@pytest.fixture(autouse=True)
def jobs_in_children(monkeypatch):
    """The test suite runs jobs in its own process (conftest); here the child process is the subject."""
    monkeypatch.delenv("OPENYUGI_JOBS_IN_PROCESS", raising=False)


def fake_child(monkeypatch, script):
    # Exercise the parent protocol independently of the platform selection.
    monkeypatch.setattr(job_child, "enabled", lambda: True)
    children = []

    async def spawn(*args, **kwargs):
        child = await REAL_EXEC(sys.executable, "-c", script, env=kwargs["env"],
                                stdout=kwargs["stdout"], stderr=kwargs["stderr"])
        children.append(child)
        return child

    monkeypatch.setattr(job_child.asyncio, "create_subprocess_exec", spawn)
    return children


def run(job, progress=None):
    return asyncio.run(job(progress or (lambda _text: None)))


def test_progress_and_result_come_back(monkeypatch):
    fake_child(monkeypatch, "import json\nprint(json.dumps({'progress': 'half'}))\nprint(json.dumps({'result': {'n': 3}}))")
    seen = []
    assert run(job_child.in_child("values", None), seen.append) == {"n": 3} and seen == ["half"]


def test_a_sources_back_off_is_kept(monkeypatch):
    fake_child(monkeypatch, "import json, sys\nprint(json.dumps({'error': 'x', 'source': 'tcgcsv', 'message': 'busy (HTTP 503)',"
                            " 'retry_at': '2026-12-24T10:00:00Z'})); sys.exit(2)")
    with pytest.raises(SourceError) as caught:
        run(job_child.in_child("prices_tcgplayer", None))
    assert caught.value.source == "tcgcsv" and caught.value.retry_at == datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
    assert str(caught.value) == "TCGCSV: busy (HTTP 503)"  # the title is not doubled


def test_a_failure_becomes_the_jobs_failure(monkeypatch):
    fake_child(monkeypatch, "import json\nprint(json.dumps({'error': 'ValueError: broken'}))")
    with pytest.raises(RuntimeError, match="broken"):
        run(job_child.in_child("values", None))
    fake_child(monkeypatch, "import sys\nsys.exit(9)")
    with pytest.raises(RuntimeError, match="code 9"):
        run(job_child.in_child("values", None))

    fake_child(monkeypatch, "import json, sys; print(json.dumps({'result': {}})); sys.exit(9)")
    with pytest.raises(RuntimeError, match="code 9"):
        run(job_child.in_child("values", None))


@pytest.mark.parametrize("platform, frozen", [("darwin", True), ("win32", False), ("win32", True)])
def test_unsupported_launchers_keep_jobs_and_cancellation_local(monkeypatch, platform, frozen):
    from src.services import updates

    monkeypatch.setattr(job_child, "sys", SimpleNamespace(platform=platform, frozen=frozen, executable=sys.executable))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *a, **kw: pytest.fail("launched a child"))
    monkeypatch.setattr(updates.price_thinning, "before", lambda: None)
    assert run(updates.update_scheduler.jobs["thin_prices"].run) == {"removed": 0}
    seen = []

    async def local(progress):
        try:
            progress("working")
            await asyncio.Event().wait()
        finally:
            progress("stopped")

    async def stop():
        task = asyncio.create_task(job_child.in_child("values", local)(seen.append))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(stop())
    assert seen == ["working", "stopped"]


@pytest.mark.parametrize("failure", [False, True])
def test_a_child_price_write_reaches_open_pages_even_if_the_job_then_fails(tmp_path, monkeypatch, failure):
    from src.services import updates
    from src.services.price_collection import PriceArchive
    from src.services.update_scheduler import UpdateScheduler
    from src.web.live import Channel

    monkeypatch.chdir(tmp_path)
    fake_child(monkeypatch, """
import json, sys
from src.services.price_collection import PriceArchive
PriceArchive().store({"source": "cardmarket", "date": "2026-12-01", "published_at": "2026-12-01T04:30:00Z",
                      "currency": "EUR", "columns": {"product": [101], "trend": [2.50]}})
print(json.dumps({"result": {"new": True}}))
""" + ("sys.exit(9)" if failure else ""))
    key = "prices_cardmarket"
    scheduler = UpdateScheduler([updates.update_scheduler.jobs[key]], listener=updates._tell_jobs)
    channel = Channel()
    channel.start()
    try:
        answer = asyncio.run(scheduler.run_job(key))
        events, _ = channel.read(0, ["changes"])
    finally:
        channel.stop()
    assert PriceArchive().read("cardmarket", "2026-12-01")["columns"]["trend"] == [2.50]
    assert bool(answer["last_error"]) is failure
    assert {area for event in events for area in json.loads(event.text)["data"]["areas"]} >= {"app", "updates"}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows jobs run locally, without SIGTERM")
def test_stopping_the_app_stops_the_child_at_its_next_safe_point(monkeypatch):
    fake_child(monkeypatch, "import json, signal, sys, time\n"
                            "signal.signal(signal.SIGTERM, lambda *a: (print(json.dumps({'stopped': True}), flush=True), sys.exit(3)))\n"
                            "print(json.dumps({'progress': 'working'}), flush=True)\ntime.sleep(60)")
    seen = []

    async def go():
        task = asyncio.ensure_future(job_child.in_child("values", None)(seen.append))
        while not seen:
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    started = asyncio.get_event_loop_policy().new_event_loop()
    started.run_until_complete(go())
    started.close()
    assert seen == ["working"]


def test_switched_off_runs_in_the_process(monkeypatch):
    monkeypatch.setenv("OPENYUGI_JOBS_IN_PROCESS", "1")

    async def local(progress):
        progress("here")
        return {"local": True}

    seen = []
    assert run(job_child.in_child("values", local), seen.append) == {"local": True} and seen == ["here"]


def test_only_file_jobs_are_isolated():
    from src.services import updates

    isolated = {key for key, job in updates.update_scheduler.jobs.items() if job.run.__qualname__.startswith("in_child")}
    assert isolated == set(job_child.CHILD_JOBS) & set(updates.update_scheduler.jobs)
    assert "catalog" not in isolated and "set_lists" not in isolated  # they change the loaded card database


def test_the_childs_log_reaches_the_servers_log(monkeypatch, caplog):
    fake_child(monkeypatch, "import json, sys\nprint('prices - INFO - Fetched 3 files', file=sys.stderr, flush=True)\n"
                            "print(json.dumps({'result': {}}))")
    with caplog.at_level("INFO", logger="src.services.job_child"):
        run(job_child.in_child("prices_tcgplayer", None))
    assert "[update prices_tcgplayer] prices - INFO - Fetched 3 files" in caplog.text


@pytest.mark.skipif(sys.platform == "win32", reason="Windows jobs run locally")
def test_a_real_child_runs_a_job_in_the_servers_data_folder(tmp_path, monkeypatch):
    """The child works where the server works (its data folder is relative to the working directory)."""
    monkeypatch.chdir(tmp_path)
    result = run(job_child.in_child("thin_prices", None))
    assert isinstance(result, dict) and json.dumps(result)
    assert os.path.isdir(tmp_path / "data")  # it worked in the server's folder, not in the program's


HOLD = """
import sys, time
sys.path.insert(0, sys.argv[2])
from src.core.file_locks import lock_across_processes
with lock_across_processes(sys.argv[1]):
    print("holding", flush=True)
    time.sleep(1.5)
"""


def test_a_file_shared_with_a_child_is_locked_across_processes(tmp_path):
    """sources/status.json and prices/collection_totals.json: the server waits while a child writes them."""
    from src.core.file_locks import lock_across_processes

    path = str(tmp_path / "status.json")
    other = subprocess.Popen([sys.executable, "-c", HOLD, path, job_child.REPO_ROOT], stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "holding"
        started = time.monotonic()
        with lock_across_processes(path):
            waited = time.monotonic() - started
        assert waited > 0.8
    finally:
        other.wait(10)


def test_the_lock_across_processes_is_re_entrant(tmp_path):
    from src.core.file_locks import lock_across_processes

    path = str(tmp_path / "collection_totals.json")
    with lock_across_processes(path):
        with lock_across_processes(path):  # an inner use must not wait for the outer one
            pass
    with lock_across_processes(path):  # and it was let go
        pass


def test_the_source_status_and_the_totals_use_it(tmp_path, monkeypatch):
    from src.core import file_locks
    from src.services.sources import SourceStore

    held = []
    real = file_locks.lock_across_processes

    def spy(path):
        held.append(os.path.basename(path))
        return real(path)

    monkeypatch.setattr("src.services.sources.lock_across_processes", spy)
    with SourceStore(str(tmp_path)).edit_status("tcgcsv") as entry:
        entry["last_success"] = "2026-12-24T00:00:00Z"
    assert held == ["status.json"]
    import src.services.collection_values as collection_values

    monkeypatch.setattr(collection_values, "lock_across_processes", spy)
    book = SimpleNamespace(archive=SimpleNamespace(directory=str(tmp_path)))
    collection_values.CollectionTotals(book, lambda: None).rename("Binder", "Box")
    assert held == ["status.json", "collection_totals.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows jobs run locally, without SIGTERM")
@pytest.mark.parametrize("cooperative", [True, False])
def test_shutdown_drains_a_last_message_or_reaps_a_stuck_child(tmp_path, monkeypatch, cooperative):
    from src.services.update_scheduler import STOP_WAIT

    monkeypatch.chdir(tmp_path)
    assert job_child.STOP_GRACE < STOP_WAIT
    monkeypatch.setattr(job_child, "STOP_GRACE", 1)
    children = fake_child(monkeypatch, """
import json, signal, sys, time
from pathlib import Path
def stop(*args):
    print("x" * 1024 * 1024, flush=True)
    Path("finished").touch()
    sys.exit(3)
signal.signal(signal.SIGTERM, """ + ("stop" if cooperative else "signal.SIG_IGN") + """)
print(json.dumps({"progress": "working"}), flush=True)
time.sleep(60)
""")

    async def go():
        working = asyncio.Event()
        task = asyncio.create_task(job_child.in_child("values", None)(lambda _: working.set()))
        await asyncio.wait_for(working.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 4)
        assert children[0].returncode == (3 if cooperative else -signal.SIGKILL)

    asyncio.run(go())
    assert (tmp_path / "finished").exists() is cooperative
