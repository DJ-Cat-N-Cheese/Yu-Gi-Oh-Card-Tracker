"""The real server in its own process, with extra routes: ``python server_process.py PORT``.

Used by tests/test_web_server_process.py. The current folder holds the data.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.environ["OPENYUGI_REPO"])

import main  # noqa: E402
from fastapi import APIRouter, WebSocket  # noqa: E402
from src.services.async_utils import io_bound  # noqa: E402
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
