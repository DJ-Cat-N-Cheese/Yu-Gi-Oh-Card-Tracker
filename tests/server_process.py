"""The real server in its own process, with extra routes: ``python server_process.py PORT``.

Used by tests/test_web_server_process.py. The current folder holds the data.
"""

import asyncio
import os
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, os.environ["OPENYUGI_REPO"])

_look_up = socket.getaddrinfo


def _only_here(host, *args, **kwargs):  # as in conftest.py: no test reaches the internet
    if host and str(host) != "localhost" and not str(host).replace(".", "").isdigit():
        raise socket.gaierror(f"A test asked for {host}")
    return _look_up(host, *args, **kwargs)


socket.getaddrinfo = _only_here

import main  # noqa: E402
from fastapi import APIRouter, WebSocket  # noqa: E402
from src.services.async_utils import io_bound  # noqa: E402
from src.core import waiting_restore  # noqa: E402
from src.services import jobs as job_service  # noqa: E402
from src.services.collection_autosave import CollectionAutosave  # noqa: E402
from src.web import shutdown  # noqa: E402

shutdown.GRACE_SECONDS = 1.0

router = APIRouter()  # like the real routes: only for signed-in browsers and keys


@router.post("/api/v1/test/save")
async def slow_save(seconds: float):
    Path("saving.txt").write_text("")
    await io_bound(time.sleep, seconds / 2)
    await io_bound(time.sleep, seconds / 2)  # a second step, lost if only the first thread is waited for
    await io_bound(Path("saved.txt").write_text, "saved")
    return {"saved": True}


async def _write_edit(collection, _filename):
    await io_bound(Path("edit.txt").write_text, collection)


autosave = CollectionAutosave(_write_edit)


@router.post("/api/v1/test/edit")
async def edit_that_waits(seconds: float):
    await io_bound(time.sleep, seconds)
    autosave.schedule("edited", "x.json")  # saved a moment after the answer


@router.post("/api/v1/test/body")
async def with_body(body: dict):
    return body


@router.get("/api/v1/test/read")
async def slow_read():
    Path("reading.txt").write_text("")
    await asyncio.sleep(60)


def _long_job(job):
    """Remembers at its start which data there is, and writes in every step. A step is longer than the server waits."""
    remembered = waiting_restore.name_of("data")
    for step in range(100):
        Path("job.txt").write_text(remembered)
        time.sleep(3)
        Path("data", f"job-{remembered}.txt").write_text(str(step))
        job.position = step
        yield


job_service.STOP_WAIT_SECONDS = 0.5
job_service.jobs.register(job_service.JobKind("test_long", "Long work", _long_job))


@router.post("/api/v1/test/job")
async def start_job():
    job_service.jobs.run_now("test_long")


@router.websocket("/api/v1/test/live")
async def live(socket: WebSocket):
    await socket.accept()
    await socket.send_text("hello")
    while True:
        await socket.receive_text()


@router.get("/api/v1/test/fail")
async def fail():
    raise RuntimeError("on purpose")


main.app.router.routes[:0] = router.routes  # before the page that answers every other address
main.main(["--host", "127.0.0.1", "--port", sys.argv[1], "--no-browser"])
