"""When the app stops, the updates end first and the history worker last, whatever happens to a step."""

import asyncio
from types import SimpleNamespace

import pytest

from src.web import app


def stop_the_app(monkeypatch, stop):
    """Run the stop steps of the server; returns the ones that ran, in order."""
    ran = []

    async def stop_updates():
        ran.append("stop")
        await stop()
        ran.append("done")

    monkeypatch.setattr(app, "update_scheduler", SimpleNamespace(stop=stop_updates))
    monkeypatch.setattr(app, "audit", SimpleNamespace(stop_retry_worker=lambda: ran.append("history")))
    asyncio.run(asyncio.wait_for(app._stop(), 10))
    return ran


async def works():
    await asyncio.sleep(0)


async def fails():
    raise OSError("no space left")


async def is_cancelled():
    raise asyncio.CancelledError


def test_the_history_is_written_last(monkeypatch):
    assert stop_the_app(monkeypatch, works) == ["stop", "done", "history"]


@pytest.mark.parametrize("broken", [fails, is_cancelled])
def test_the_history_is_written_also_if_the_updates_cannot_stop(monkeypatch, caplog, broken):
    assert stop_the_app(monkeypatch, broken) == ["stop", "history"]
    assert "stop of the automatic updates" in caplog.text


def test_a_stop_that_is_itself_cancelled_is_not_held_up(monkeypatch):
    async def hangs():
        await asyncio.sleep(60)

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(app.background.run("a step", hangs), 0.05)

    asyncio.run(go())
