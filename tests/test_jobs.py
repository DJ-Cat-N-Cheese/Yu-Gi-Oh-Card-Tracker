"""Long work beside the requests: progress, pause, cancel, and going on after an interruption."""

import asyncio
import json
import threading
import time

import pytest

from src.api import routes_jobs
from src.core import live
from src.core import persistence as persistence_module
from src.core.audit import audit
from src.services import jobs as jobs_module
from src.services import updates
from src.services.jobs import JobKind, JobService
from tests.web_helpers import WEB, server  # noqa: F401


@pytest.fixture
def services(tmp_path, monkeypatch):
    """``services()`` is the app after another start, with the same files."""
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(jobs_module, "LOOK_AGAIN_SECONDS", 0.01)
    monkeypatch.setattr(jobs_module, "TELL_SECONDS", 0)
    made = []

    def start(*kinds):
        for service in made:
            service.stop()
        service = JobService()
        made.append(service)
        for kind in kinds:
            service.register(kind)
        service.start()
        return service

    yield start
    for service in made:
        service.stop()


def until(check):
    end = time.monotonic() + 10
    while not check():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.005)


class Counting:
    """Five steps. ``gate`` holds it in front of a step, ``seen`` says which steps ran."""

    def __init__(self, stop_at=None, fail_at=None):
        self.seen, self.starts, self.groups, self.closed = [], [], [], 0
        self.stop_at, self.fail_at, self.gate, self.reached = stop_at, fail_at, threading.Event(), threading.Event()

    def __call__(self, job):
        self.starts.append(job.position)
        self.groups.append(audit.current_correlation_id())
        job.total = 5
        try:
            for step in range(job.position or 0, 5):
                if step == self.stop_at:
                    self.reached.set()
                    self.gate.wait(10)
                if step == self.fail_at:
                    raise ValueError("The disk is full")
                self.seen.append(step)
                job.done, job.position = step + 1, step + 1
                job.counts["even" if step % 2 == 0 else "odd"] += 1
                yield
        finally:
            self.closed += 1


def test_a_version_runs_once_and_tells_its_progress(services):
    heard = []
    receiver = lambda topic, kind, data: heard.append((topic, kind, data["state"], data["done"]))  # noqa: E731
    live.connect(receiver)
    work = Counting()
    try:
        service = services(JobKind("count", "Counting", work, version=1))
        until(lambda: heard and heard[-1][2] == "done")  # told after it is saved
    finally:
        live.disconnect(receiver)
    [run] = service.list()
    assert (run.done, run.total, dict(run.counts)) == (5, 5, {"even": 3, "odd": 2}) and run.started_at and run.ended_at
    assert heard[0] == ("jobs", "changed", "running", 0) and heard[-1] == ("jobs", "changed", "done", 5)
    assert work.groups == [run.id] and "position" not in run.public()

    again = services(JobKind("count", "Counting", work, version=1))
    assert again.list()[0].id == run.id and work.seen == [0, 1, 2, 3, 4]
    newer = services(JobKind("count", "Counting", work, version=2))
    until(lambda: newer.list()[0].state == "done")
    assert work.starts == [None, None] and newer.list()[0].id != run.id


def test_without_a_version_only_somebody_starts_it(services):
    work = Counting()
    service = services(JobKind("count", "Counting", work))
    assert service.list() == []
    first = service.run_now("count")
    until(lambda: first.state == "done")
    second = service.run_now("count")
    assert second.id != first.id
    until(lambda: second.state == "done")
    assert work.starts == [None, None]


@pytest.mark.parametrize("version", [1, None])
def test_an_interrupted_job_goes_on_where_it_was(services, version):
    work = Counting(stop_at=2)
    kind = JobKind("count", "Counting", work, version=version)
    service = services(kind)
    if version is None:
        service.run_now("count")
    assert work.reached.wait(10)
    stopping = threading.Thread(target=service.stop)
    stopping.start()
    until(lambda: service._stopping)
    work.gate.set()
    stopping.join(10)
    assert work.seen == [0, 1, 2] and work.closed == 1
    group = service.list()[0].id

    after = services(kind)
    until(lambda: after.list()[0].state == "done")
    assert work.seen == [0, 1, 2, 3, 4] and work.groups == [group, group]
    assert dict(after.list()[0].counts) == {"even": 3, "odd": 2}


def test_a_crash_goes_on_at_the_last_saved_position(services, tmp_path):
    work = Counting()
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs" / "count.json").write_text(json.dumps({
        "schema_version": 1, "id": "group-1", "kind": "count", "title": "Counting", "version": 1, "state": "running", "total": 5,
        "done": 3, "counts": {"even": 2, "odd": 1}, "position": 3, "error": None, "started_at": "2026-12-22T00:00:00+00:00", "ended_at": None}))
    service = services(JobKind("count", "Counting", work, version=1))
    until(lambda: service.list()[0].state == "done")
    assert work.seen == [3, 4] and service.list()[0].id == "group-1" and service.list()[0].started_at.startswith("2026-12-22T00")


@pytest.mark.parametrize("content", ["", "[]", "{}", '{"id": 1}'])
def test_a_damaged_state_starts_anew(services, tmp_path, content):
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs" / "count.json").write_text(content)
    work = Counting()
    service = services(JobKind("count", "Counting", work, version=1))
    until(lambda: service.list() and service.list()[0].state == "done")
    assert work.starts == [None]


STORED = {"schema_version": 1, "id": "group-1", "version": 1, "state": "running", "total": 5, "done": 3, "counts": {"even": 2}, "position": 3,
          "error": None, "started_at": "2026-12-22T00:00:00+00:00", "ended_at": None}


@pytest.mark.parametrize("wrong", [{"state": "sleeping"}, {"done": "3"}, {"counts": {"even": "x"}}, {"counts": [1]}, {"id": 7}, {"total": "many"}])
def test_a_wrong_value_starts_anew_and_hides_no_other_job(services, tmp_path, wrong):
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs" / "count.json").write_text(json.dumps({**STORED, **wrong}))
    service = services(JobKind("count", "Counting", Counting()), JobKind("other", "Other", Counting(), version=1))
    until(lambda: service.list() and service.list()[0].state == "done")
    assert [routes_jobs.JobOut(**run.public()).kind for run in service.list()] == ["other"]


def test_a_cancelled_job_does_not_come_back_after_a_crash(services, tmp_path):
    work = Counting(stop_at=1)
    kind = JobKind("count", "Counting", work, version=1)
    service = services(kind)
    assert work.reached.wait(10)
    service.cancel(service.list()[0].id)
    crashed = (tmp_path / "jobs" / "count.json").read_text()  # the file as the app would leave it if it were killed now
    work.gate.set()
    until(lambda: service.list()[0].state == "cancelled")
    (tmp_path / "jobs" / "count.json").write_text(crashed)
    work.seen.clear()
    after = services(kind)
    assert after.list()[0].state == "cancelled" and work.seen == []
    assert json.loads((tmp_path / "jobs" / "count.json").read_text())["state"] == "cancelled"


def test_after_a_full_disk_it_starts_without_a_restart(services, monkeypatch):
    work = Counting()
    service = services(JobKind("count", "Counting", work))
    with monkeypatch.context() as full:
        full.setattr(jobs_module.persistence, "_atomic_write_text", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(OSError):
            service.run_now("count")
        assert service.list() == []
    service.run_now("count")
    until(lambda: work.seen == [0, 1, 2, 3, 4])


@pytest.mark.parametrize("text, shown", [
    ("[Errno 13] Permission denied: '/srv/app/data/collections/Main.json'", "[Errno 13] Permission denied: 'Main.json'"),
    ("Cannot read C:\\Users\\someone\\data\\x.json now", "Cannot read x.json now"),
    ("Cannot read /Volumes/My Disk/data/x.json", "Cannot read x.json"),
    ("Cannot read \\\\server\\share\\x.json now", "Cannot read x.json now"),
    ("https://example.org/a/b.json answered 404", "https://example.org/a/b.json answered 404"),
    ("3/4 of the cards in data/collections", "3/4 of the cards in data/collections"),
])
def test_an_error_names_no_folder_of_the_server(text, shown):
    assert jobs_module.plain_reason(RuntimeError(text)) == shown


def test_what_a_person_cancelled_stays_cancelled(services):
    work, other = Counting(stop_at=1), Counting()
    kinds = [JobKind("count", "Counting", work, version=1), JobKind("later", "Later", other, version=1)]
    service = services(*kinds)
    assert work.reached.wait(10)
    running, waiting = [next(run for run in service.list() if run.kind == name) for name in ("count", "later")]
    assert service.cancel(waiting.id).state == "cancelled"
    service.cancel(running.id)
    work.gate.set()
    until(lambda: running.state == "cancelled")
    assert work.seen == [0, 1] and work.closed == 1 and other.seen == []
    assert service.cancel(running.id).state == "cancelled" and service.cancel("unknown") is None
    after = services(*kinds)
    assert {run.state for run in after.list()} == {"cancelled"}
    assert after.run_now("later").state in ("waiting", "running")
    until(lambda: other.seen == [0, 1, 2, 3, 4])


def test_it_waits_while_something_else_goes_first(services):
    busy = threading.Event()
    busy.set()
    work = Counting()
    service = services(JobKind("count", "Counting", work, version=1, pause_while=busy.is_set))
    until(lambda: service.list()[0].state == "paused")
    assert work.seen == [0]
    busy.clear()
    until(lambda: service.list()[0].state == "done")
    busy.set()
    service.cancel(service.run_now("count").id)  # also a paused one can be cancelled
    until(lambda: service.list()[0].state == "cancelled")


def test_a_failure_says_why_and_is_tried_again_after_the_next_start(services):
    work = Counting(fail_at=2)
    kind = JobKind("count", "Counting", work, version=1)
    service = services(kind, JobKind("later", "Later", other := Counting(), version=1))
    until(lambda: len(other.seen) == 5)
    failed = next(run for run in service.list() if run.kind == "count")
    assert (failed.state, failed.error, failed.done) == ("failed", "The disk is full", 2)
    work.fail_at = None
    after = services(kind)
    until(lambda: after.list()[0].state == "done")
    assert work.seen == [0, 1, 2, 3, 4] and after.list()[0].error is None


@pytest.mark.parametrize("position", ["x" * 20_000, object()])
def test_a_position_that_cannot_be_kept_is_a_failure(services, position):
    def careless(job):
        job.position = position
        yield

    kind = JobKind("big", "Big", careless)
    service = services(kind)
    run = service.run_now("big")
    until(lambda: run.state in ("done", "failed"))
    assert run.state == "failed" and run.error and services(kind).list()[0].state == "failed"


def test_work_that_runs_elsewhere_tells_how_far_it_is(services):
    heard = []
    receiver = lambda topic, kind, data: heard.append((data["state"], data["step"], data["done"]))  # noqa: E731
    live.connect(receiver)
    try:
        service, asked = services(), []
        with service.follow("pictures", "Card pictures", cancel=lambda: asked.append(True)) as job:
            job.step, job.done, job.total = "Fetching", 3, 10
            service.tell(job)
            assert service.cancel(job.id).state == "running" and asked == [True]  # it ends when the work says so
            job.state = "cancelled"
        assert service.get(job.id).state == "cancelled"
        with pytest.raises(OSError), service.follow("pictures", "Card pictures") as job:
            raise OSError("The disk is full")
    finally:
        live.disconnect(receiver)
    assert heard == [("running", None, 0), ("running", "Fetching", 3), ("cancelled", None, 3),
                     ("running", None, 0), ("failed", None, 0)]
    assert (job.error, job.can_cancel) == ("The disk is full", False)
    service.cancel(job.id)
    assert job.state == "failed"


def test_a_stop_of_the_app_is_no_failure(services):
    service = services()
    with pytest.raises(asyncio.CancelledError), service.follow("check", "Looking for updates") as job:
        raise asyncio.CancelledError
    assert (job.state, job.error) == ("cancelled", None)


def test_the_automatic_updates_report_to_the_jobs(monkeypatch):
    service = JobService()
    monkeypatch.setattr(updates, "jobs", service)
    news = {"key": "rates", "title": "Exchange rates", "progress": "", "error": None, "result": None}
    updates._tell_jobs({**news, "state": "running"})
    updates._tell_jobs({**news, "state": "running", "progress": "Loading"})
    (run,) = service.list()
    assert (run.kind, run.title, run.state, run.step, run.can_cancel) == ("update_rates", "Exchange rates", "running", "Loading", False)
    updates._tell_jobs({**news, "state": "done", "result": {"new_days": 2, "last_day": "2026-01-02", "full": True}})
    assert (run.state, dict(run.counts)) == ("done", {"new_days": 2})
    updates._tell_jobs({**news, "state": "running"})
    updates._tell_jobs({**news, "state": "failed", "error": "The source is away"})
    assert (service.list()[0].state, service.list()[0].error, len(service.list())) == ("failed", "The source is away", 1)


def test_the_routes_show_and_cancel_jobs(server, monkeypatch):  # noqa: F811
    service = JobService()
    monkeypatch.setattr(routes_jobs, "jobs", service)
    asked = []
    pictures = service.begin("pictures", "Card pictures", cancel=lambda: asked.append(True))
    check = service.begin("check", "Looking for updates")
    client, reader = server.browser(), server.bearer("read")
    shown = client.get("/api/v1/jobs").json()["jobs"]
    assert {job["kind"]: job["can_cancel"] for job in shown} == {"pictures": True, "check": False}
    assert client.get(f"/api/v1/jobs/{check.id}", headers=reader).json()["title"] == "Looking for updates"
    assert client.get("/api/v1/jobs/unknown").status_code == 404

    def cancel(run, **options):
        return client.post(f"/api/v1/jobs/{run.id}/cancel", **options)

    stranger = server.browser(signed_in=False)
    assert stranger.get("/api/v1/jobs").status_code == 401
    assert stranger.post(f"/api/v1/jobs/{pictures.id}/cancel", headers=reader).status_code == 403
    assert cancel(pictures).status_code == 403 and not asked  # another site could send this
    assert cancel(pictures, headers=WEB).status_code == 200 and asked == [True]
    refused = cancel(check, headers=WEB)
    assert (refused.status_code, refused.json()["code"]) == (409, "not_cancellable")


def test_without_the_right_no_job_is_shown_or_cancelled(server, monkeypatch):  # noqa: F811
    service = JobService()
    monkeypatch.setattr(routes_jobs, "jobs", service)
    asked = []
    run = service.begin("pictures", "Card pictures", cancel=lambda: asked.append(True))
    stranger = server.browser(signed_in=False)
    reader, writer, admin = (server.bearer(scope) for scope in ("read", "write", "admin"))
    for headers in ({}, {"Authorization": "Bearer oyk_wrong"}):
        for method, path in (("GET", ""), ("GET", f"/{run.id}"), ("POST", f"/{run.id}/cancel")):
            answer = stranger.request(method, f"/api/v1/jobs{path}", headers=headers)
            assert answer.status_code == 401 and "pictures" not in answer.text.lower()
    # A key that may not start a picture run or an update may not end one either.
    for headers in (reader, writer):
        assert stranger.post(f"/api/v1/jobs/{run.id}/cancel", headers=headers).status_code == 403
        assert stranger.get("/api/v1/jobs", headers=headers).status_code == 200
    assert asked == [] and service.get(run.id).state == "running"
    assert stranger.post(f"/api/v1/jobs/{run.id}/cancel", headers=admin).status_code == 200 and asked == [True]


def test_a_source_that_does_not_answer_is_said_in_words():
    import requests

    error = requests.ConnectionError("HTTPSConnectionPool(host='db.ygoprodeck.com', port=443): Max retries exceeded with url: /api/v7")
    assert jobs_module.plain_reason(error) == "The source did not answer. Try again later"


def test_a_download_without_a_connection_is_no_answer():
    import aiohttp

    error = aiohttp.ClientConnectorDNSError.__new__(aiohttp.ClientConnectorDNSError)
    assert jobs_module.reason(error) == "No answer"
