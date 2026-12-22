"""An answer about the card database can be taken back: its question is open again, and nothing else changed."""

import pytest

from src.services import catalog_answers
from src.services.catalog_repair import RepairRefused
from src.services.sources import Unreadable
from tests.test_catalog_auto import _add, _changed, _codes, _marks, _restore_rows, _rows, _view, env  # noqa: F401 (fixtures)
from tests.test_catalog_auto import UPSTREAM, _card
from tests.test_catalog_base import _base, run
from tests.test_catalog_job import api  # noqa: F401 (fixtures)
from tests.test_catalog_repair import _faulty, world  # noqa: F401 (fixtures)


def _answer(api, decision, *questions, **more):  # noqa: F811
    return api.post("/api/v1/updates/catalog/questions", json={"answers": [{"id": q["id"], "decision": decision, **more} for q in questions]}).json()


def _back(api, done):  # noqa: F811
    return api.post(f"/api/v1/updates/catalog/answers/{done['undo_id']}/undo")


def test_an_accepted_and_a_dismissed_question_come_back(api):  # noqa: F811
    env = api.env  # noqa: F811
    env.go(_changed(c2=_add("Undated", "UND-EN001", "Common"), c3=_add("Undated", "UND-EN003", "Common")))
    questions, before = env.updates.questions(), _codes(env.service, 2)
    for decision in ("accept", "dismiss"):
        done = _answer(api, decision, *questions)
        assert (done["answered"], done["open"]) == (2, 0)
        assert _back(api, done).json() == {"id": done["undo_id"], "kept": 0}
        assert env.updates.questions() == questions and _codes(env.service, 2) == before
        assert _back(api, done).status_code == 409
    assert api.post("/api/v1/updates/catalog/answers/ca-0/undo").status_code == 404


def test_open_pages_hear_of_an_answer_and_of_its_undo(api, monkeypatch):  # noqa: F811
    api.env.go(_changed(c2=_add("Undated", "UND-EN001", "Common")))
    told = []
    monkeypatch.setattr("src.services.updates.live.publish", lambda *news: told.append(news))
    done = _answer(api, "dismiss", *api.env.updates.questions())
    _back(api, done)
    assert told == [("changes", "changed", {"areas": ["updates"]})] * 2


def test_somebody_else_was_faster(api):  # noqa: F811
    api.env.go(_changed(c2=_add("Undated", "UND-EN001", "Common")))
    question = api.env.updates.questions()[0]
    assert _answer(api, "accept", question)["answered"] == 1
    late = _answer(api, "dismiss", question)
    assert (late["answered"], late["undo_id"]) == (0, None)


def test_a_card_changed_since_stays_and_is_counted(api):  # noqa: F811
    env = api.env  # noqa: F811
    env.go(_changed(c2=_add("Undated", "UND-EN001", "Common")))
    done = _answer(api, "accept", *env.updates.questions())
    run(env.service.update_card_fields(2, {"desc": "Mine"}))
    assert _back(api, done).json()["kept"] == 1
    assert ("UND-EN001", "Common") in _codes(env.service, 2) and _view(env.service)[2]["desc"] == "Mine"


def test_a_printing_that_was_removed_comes_back(api):  # noqa: F811
    env, name = api.env, UPSTREAM[0]["name"]  # noqa: F811
    _rows(env, ("GAM-EN043", name, ["Rare"], "2003-01-01"))
    env.go()
    _rows(env, ("GAM-EN044", name, ["Rare"], "2003-01-01"))
    env.go(_changed(c1=_add("Gamma", "GAM-EN041", "Rare")))
    questions = [q for q in env.updates.questions() if q["kind"] == "unlisted"]
    before = _view(env.service)[1]
    done = _answer(api, "accept", *questions)
    assert done["applied"] == 1 and "GAM-EN043" not in _marks(env)
    _back(api, done)
    assert _view(env.service)[1] == before and env.updates.questions() == questions


def test_an_answer_the_next_update_used_goes_back_with_that_update(api, monkeypatch):  # noqa: F811
    env = api.env  # noqa: F811
    monkeypatch.setattr("src.api.routes_updates.updates.update_scheduler.run_now", lambda _: [])
    env.go(copied := [*_changed(), _card(500, "Early Knight", [("Gamma", "GAM-EN050", "Common")])])
    env.go([*copied[:-1], _card(12345678, "Early Knight", [("Gamma", "GAM-EN050", "Common"), ("Delta", "DEL-EN050", "Rare")])])
    question = env.updates.questions()[0]
    done = _answer(api, "accept", question)
    assert _back(api, done).status_code == 200 and env.updates.questions() == [question]
    done = _answer(api, "accept", question)
    env.go()
    refused = _back(api, done)
    assert refused.status_code == 409 and "undo that update" in refused.json()["detail"]


@pytest.mark.parametrize("decision", ["keep", "fix"])
def test_an_answer_about_a_correction_comes_back_with_its_copies(world, decision):  # noqa: F811
    _faulty(world)
    world.go()
    before, topics = world.owned(), world.topics()
    done = run(world.updates.answers.about_repair([{"topic": "stock", "decision": decision}]))
    assert done["answered"] == 1 and "stock" not in world.topics()
    assert (world.owned() == before) is (decision == "keep")
    assert run(world.updates.answers.undo(done["undo_id"])) == {"id": done["undo_id"], "kept": 0}
    assert world.owned() == before and world.topics() == topics
    world.go()  # and it is still a question, not corrected and not forgotten
    assert world.owned() == before and world.topics() == topics
    again = run(world.updates.answers.about_repair([{"topic": "stock", "decision": "fix"}]))
    assert again["corrected"] == 1


@pytest.mark.parametrize("step", ["undo_reviewed_update", "take_back", "write_json"])
def test_an_undo_that_was_interrupted_does_the_rest_later(api, monkeypatch, step):  # noqa: F811
    env = api.env  # noqa: F811
    env.go(_changed(c2=_add("Undated", "UND-EN001", "Common")))
    questions, before = env.updates.questions(), _base(env.service)
    done = _answer(api, "accept", *questions)

    def stop(*_, **__):
        raise KeyboardInterrupt

    where = {"undo_reviewed_update": env.service, "take_back": env.store, "write_json": catalog_answers}[step]
    with monkeypatch.context() as broken:
        broken.setattr(where, step, stop)
        with pytest.raises(KeyboardInterrupt):
            run(env.updates.answers.undo(done["undo_id"]))
    api.get("/api/v1/updates/catalog/questions")  # whoever looks next ends it, if it had begun
    assert _back(api, done).status_code == (200 if step == "write_json" else 409)
    assert env.updates.questions() == questions and _base(env.service) == before


def test_an_answer_that_was_saved_before_a_failure_is_not_called_unsaved(world, monkeypatch):  # noqa: F811
    saved = []
    monkeypatch.setattr("src.services.catalog_printings.note_saved", lambda: saved.append(1))
    _faulty(world)
    world.go()
    saved.clear()

    async def broken(*_, **__):
        raise Unreadable("a record is damaged")

    monkeypatch.setattr(world.repair, "run", broken)
    with pytest.raises(Unreadable, match="Your answer is saved.*a record is damaged"):
        run(world.updates.answers.about_repair([{"topic": "stock", "decision": "fix"}]))
    assert saved  # the server then does not say "nothing saved"


def test_a_correction_undone_on_its_own_page_first(world):  # noqa: F811
    _faulty(world)
    world.go()
    done = run(world.updates.answers.about_repair([{"topic": "stock", "decision": "fix"}]))
    run(world.repair.undo(world.repair.repairs()[0]["id"]))
    assert run(world.updates.answers.undo(done["undo_id"]))["kept"] == 0 and "stock" in world.topics()
    with pytest.raises(RepairRefused):
        run(world.updates.answers.undo(done["undo_id"]))
