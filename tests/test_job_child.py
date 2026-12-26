"""Update jobs in a child process: progress, results, a source's back-off, stopping, and a real child run."""

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

import pytest

from src.services import job_child
from src.services.sources import SourceError


REAL_EXEC = asyncio.create_subprocess_exec


@pytest.fixture(autouse=True)
def jobs_in_children(monkeypatch):
    """The test suite runs jobs in its own process (conftest); here the child process is the subject."""
    monkeypatch.delenv("OPENYUGI_JOBS_IN_PROCESS", raising=False)


def fake_child(monkeypatch, script):
    real = REAL_EXEC

    async def spawn(*args, **kwargs):
        return await real(sys.executable, "-c", script, stdout=kwargs["stdout"], stderr=kwargs["stderr"])

    monkeypatch.setattr(job_child.asyncio, "create_subprocess_exec", spawn)


def run(job, progress=None):
    return asyncio.run(job(progress or (lambda _text: None)))


def test_progress_and_result_come_back(monkeypatch):
    fake_child(monkeypatch, "import json\nprint(json.dumps({'progress': 'half'}))\nprint(json.dumps({'result': {'n': 3}}))")
    seen = []
    assert run(job_child.in_child("values", None), seen.append) == {"n": 3} and seen == ["half"]


def test_a_sources_back_off_is_kept(monkeypatch):
    fake_child(monkeypatch, "import json\nprint(json.dumps({'error': 'x', 'source': 'tcgcsv', 'message': 'busy (HTTP 503)',"
                            " 'retry_at': '2026-12-24T10:00:00Z'}))")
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
    from types import SimpleNamespace

    import src.services.collection_values as collection_values

    monkeypatch.setattr(collection_values, "lock_across_processes", spy)
    book = SimpleNamespace(archive=SimpleNamespace(directory=str(tmp_path)))
    collection_values.CollectionTotals(book, lambda: None).rename("Binder", "Box")
    assert held == ["status.json", "collection_totals.json"]
