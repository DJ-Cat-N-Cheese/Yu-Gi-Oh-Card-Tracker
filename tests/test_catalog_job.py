"""The automatic catalog update inside the app: on by default, its switch, its API, a stop in the middle."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import routes_updates
from src.api.auth import get_principal
from src.services import updates as app_updates
from src.services.update_scheduler import SCHEDULER_OFF_ENV, UpdateScheduler
from tests.test_catalog_auto import _add, _asked, _changed, _codes, _restore_rows, _rows, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _base, run
from tests.test_sources import settings


@pytest.fixture
def api(env, monkeypatch):  # noqa: F811
    monkeypatch.delenv(SCHEDULER_OFF_ENV, raising=False)
    chosen = settings()
    scheduler = UpdateScheduler([j for j in env.updates.jobs() if j.key == "catalog"], env.updates.client.store, chosen)
    monkeypatch.setattr(routes_updates.updates, "update_scheduler", scheduler)
    monkeypatch.setattr(routes_updates.updates, "catalog_updates", env.updates)
    app = FastAPI()  # a plain FastAPI process, without the interface
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(scope="admin")
    app.include_router(routes_updates.router)
    client = TestClient(app)
    client.env, client.scheduler = env, scheduler
    return client


def test_the_app_updates_its_catalog_by_itself():
    """Part of the app's scheduler, on without any setting, after the lists it reads and before the values."""
    keys = list(app_updates.update_scheduler.jobs)
    assert keys.index("set_lists") < keys.index("catalog") < keys.index("values")
    assert settings().get()["catalog"] is True


def test_the_switch_stops_only_the_catalog(api):
    assert api.get("/api/v1/updates").json()["jobs"][0]["state"] == "due"
    body = api.patch("/api/v1/updates", json={"catalog": False}).json()
    assert body["enabled"] and not body["catalog"] and body["jobs"][0]["state"] == "off"
    assert run(api.scheduler.step()) is None and not api.get("/api/v1/updates/catalog").json()["on"]
    assert api.post("/api/v1/updates/run", json={"jobs": ["catalog"]}).status_code == 409


def test_an_update_its_questions_and_the_way_back(api):
    env = api.env
    env.web.cards["en"] = _changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare"), c2=_add("Undated", "UND-EN001", "Common"))
    env.web.version += 1
    before = _base(env.service)
    assert run(api.scheduler.step()) == "catalog"
    job = api.get("/api/v1/updates").json()["jobs"][0]
    assert job["last_error"] is None and job["result"]["languages"]["en"]["printings"] == 1

    assert api.get("/api/v1/updates/catalog").json()["questions"] == 0
    _asked(env, (2, "UND-EN001"), (3, "UND-EN003"))
    status = api.get("/api/v1/updates/catalog").json()
    assert (status["questions"], status["last_update"]["counts"]["printings"], status["languages"]) == (2, 1, ["en"])
    env.store.save_left_out("en", [{"why": "own_change", "card_id": 1, "name": "A", "language": "en", "field": "atk", "current": 1, "proposed": 2},
                                   {"card_id": 3, "name": "B", "set_code": "EPS-EN003", "set_name": "E", "rarity": "2"}])
    left = api.get("/api/v1/updates/catalog/left-out?why=own_change").json()
    assert left["counts"] == {"own_change": 1, "no_rarity": 1} and left["total"] == 1 and left["items"][0]["proposed"] == 2
    assert api.get("/api/v1/updates/catalog").json()["left_out"] == 2
    found = api.get("/api/v1/updates/catalog/questions").json()
    assert found["kinds"] == {"printing": 2} and api.get("/api/v1/updates/catalog/questions?kind=field").json()["total"] == 0
    ids = {q["set_code"]: q["id"] for q in found["items"]}
    done = api.post("/api/v1/updates/catalog/questions", json={"answers": [
        {"id": ids["UND-EN001"], "decision": "accept"}, {"id": ids["UND-EN003"], "decision": "dismiss"}]}).json()
    assert (done["applied"], done["dismissed"], done["open"]) == (1, 1, 0)
    assert ("UND-EN001", "Common") in _codes(env.service, 2)

    listed = api.get("/api/v1/updates/catalog/runs").json()[0]
    detail = api.get(f"/api/v1/updates/catalog/runs/{listed['id']}").json()
    assert [(c["set_code"], c["rarity"]) for c in detail["changes"]] == [("EPS-EN001", "Secret Rare")]
    assert api.post(f"/api/v1/updates/catalog/runs/{listed['id']}/undo").json()["reverted"] == 1
    assert _base(env.service) == before and ("UND-EN001", "Common") in _codes(env.service, 2)  # the answer is a local edit
    assert api.post(f"/api/v1/updates/catalog/runs/{listed['id']}/undo").status_code == 409
    assert api.get("/api/v1/updates/catalog/runs/nothing").status_code == 404


def test_announced_printings_are_listed_with_their_day(api):
    _rows(api.env, ("FUT-EN007", "First Dragon", ["Common"], "2027-02-01"), (None, "Third Imp", [], None))
    api.env.go()
    listed = api.get("/api/v1/updates/catalog/announced").json()
    assert {(a["name"], a["released"]) for a in listed} == {("First Dragon", "2027-02-01"), ("Third Imp", None)}


def test_damaged_decisions_are_an_error_not_an_empty_list(api):
    with open(api.env.store.path("review"), "w", encoding="utf-8") as handle:
        handle.write('{"broken')
    assert api.get("/api/v1/updates/catalog/questions").status_code == 503


@pytest.mark.parametrize("step", ["facts", "_plan", "_write"])
def test_a_stop_at_any_step_leaves_the_old_or_the_new_catalog(env, monkeypatch, step):  # noqa: F811
    """The app ends in the middle; the next start brings the same result as an undisturbed run."""
    before = _base(env.service)
    env.web.cards["en"] = _changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare"))
    env.web.version += 1
    original = getattr(env.updates, step)

    async def go():
        loop, reached = asyncio.get_running_loop(), asyncio.Event()

        def work(*args):
            loop.call_soon_threadsafe(reached.set)
            asyncio.run_coroutine_threadsafe(asyncio.sleep(0.05), loop).result(5)
            return original(*args)

        monkeypatch.setattr(env.updates, step, work)
        task = asyncio.ensure_future(env.updates.run())
        await reached.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(go())
    assert (_base(env.service) == before) == (step != "_write")
    monkeypatch.setattr(env.updates, step, original)
    run(env.updates.run())
    assert ("EPS-EN001", "Secret Rare") in _codes(env.service, 1)
    assert len(env.updates.updates()) == 1  # not twice
