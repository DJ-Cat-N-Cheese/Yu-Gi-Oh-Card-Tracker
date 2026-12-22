"""At shutdown the waiting edits are saved and the updates are stopped, whatever happens to the other step."""

import asyncio
from types import SimpleNamespace

import pytest

from src.services import app_shutdown
from src.web import app


def stop_the_app(save, stop, wait=app_shutdown.SAVE_WAIT):
    """Run the stop steps of the server; returns the ones that ran, in order."""
    ran = []

    def step(name, action):
        async def run():
            ran.append(name)
            await action(ran)
        return run

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(app, "save_then_stop", lambda *steps: app_shutdown.save_then_stop(*steps, wait=wait))
        patch.setattr(app.collection_autosave, "flush_all", step("save", save))
        patch.setattr(app, "update_scheduler", SimpleNamespace(stop=step("stop", stop)))
        patch.setattr(app, "audit", SimpleNamespace(stop_retry_worker=lambda: ran.append("history")))
        asyncio.run(asyncio.wait_for(app._stop(), 10))
    return ran


async def works(ran):
    await asyncio.sleep(0)
    ran.append("done")


async def fails(ran):
    raise OSError("no space left")


async def is_cancelled(ran):
    raise asyncio.CancelledError


def test_edits_are_saved_before_the_updates_stop():
    assert stop_the_app(works, works) == ["save", "done", "stop", "done", "history"]


@pytest.mark.parametrize("broken", [fails, is_cancelled])
def test_both_steps_run_when_one_raises(broken, caplog):
    assert stop_the_app(broken, works) == ["save", "stop", "done", "history"]
    assert "Saving the waiting edits failed" in caplog.text
    caplog.clear()
    assert stop_the_app(works, broken) == ["save", "done", "stop", "history"]
    assert "Stopping the updates failed" in caplog.text


def test_updates_stop_although_saving_hangs_and_the_save_is_not_cut_off():
    async def slow_save(ran):
        while "stop" not in ran:  # hangs until the updates were stopped
            await asyncio.sleep(0.001)
        ran.append("saved")

    async def stop(ran):
        pass

    assert stop_the_app(slow_save, stop, wait=0.01) == ["save", "stop", "saved", "history"]


def test_edits_are_on_disk_before_stopping_the_updates_can_hang():
    async def hangs(ran):
        assert ran == ["save", "done", "stop"]
        await asyncio.sleep(0.05)

    assert stop_the_app(works, hangs) == ["save", "done", "stop", "history"]
