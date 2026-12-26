"""An answer about the card database can be taken back: its question is open again, and nothing else changed."""

import asyncio
import copy

import httpx
import pytest

from src.api.routes_updates import Answer
from src.core.models import CollectionVariant
from src.services import catalog_answers
from src.services.catalog_repair import RepairRefused
from src.services.sources import Unreadable
from tests.test_catalog_auto import _add, _asked, _changed, _codes, _marks, _restore_rows, _rows, _view, env  # noqa: F401 (fixtures)
from tests.test_catalog_auto import UPSTREAM, _card
from tests.test_catalog_base import _base, _normal, run
from tests.test_catalog_job import api  # noqa: F401 (fixtures)
from tests.test_catalog_repair import _faulty, _lists, _regions, _stack, world  # noqa: F401 (fixtures)


def _answer(api, decision, *questions, **more):  # noqa: F811
    return api.post("/api/v1/updates/catalog/questions", json={"answers": [{"id": q["id"], "decision": decision, **more} for q in questions]}).json()


def _back(api, done):  # noqa: F811
    return api.post(f"/api/v1/updates/catalog/answers/{done['undo_id']}/undo")


def test_an_accepted_and_a_dismissed_question_come_back(api):  # noqa: F811
    env = api.env  # noqa: F811
    _asked(env, (2, "UND-EN001"), (3, "UND-EN003"))
    questions, before = env.updates.questions(), _codes(env.service, 2)
    for decision in ("accept", "dismiss"):
        done = _answer(api, decision, *questions)
        assert (done["answered"], done["open"]) == (2, 0)
        assert _back(api, done).json() == {"id": done["undo_id"], "kept": 0}
        assert env.updates.questions() == questions and _codes(env.service, 2) == before
        assert _back(api, done).status_code == 409
    assert api.post("/api/v1/updates/catalog/answers/ca-0/undo").status_code == 404


def test_open_pages_hear_of_an_answer_and_of_its_undo(api, monkeypatch):  # noqa: F811
    _asked(api.env, (2, "UND-EN001"))
    told = []
    monkeypatch.setattr("src.services.updates.live.publish", lambda *news: told.append(news))
    done = _answer(api, "dismiss", *api.env.updates.questions())
    _back(api, done)
    assert told == [("changes", "changed", {"areas": ["updates"]})] * 2


def test_somebody_else_was_faster(api):  # noqa: F811
    _asked(api.env, (2, "UND-EN001"))
    question = api.env.updates.questions()[0]
    assert _answer(api, "accept", question)["answered"] == 1
    late = _answer(api, "dismiss", question)
    assert (late["answered"], late["undo_id"]) == (0, None)


def test_a_card_changed_since_stays_and_is_counted(api):  # noqa: F811
    env = api.env  # noqa: F811
    _asked(env, (2, "UND-EN001"))
    done = _answer(api, "accept", *env.updates.questions())
    run(env.service.update_card_fields(2, {"desc": "Mine"}))
    assert _back(api, done).json()["kept"] == 1
    assert ("UND-EN001", "Common") in _codes(env.service, 2) and _view(env.service)[2]["desc"] == "Mine"


def test_a_printing_that_was_removed_comes_back(api):  # noqa: F811
    env, name = api.env, UPSTREAM[0]["name"]  # noqa: F811
    _rows(env, ("GAM-EN043", name, ["Rare"], "2003-01-01"))
    env.go()
    before = _view(env.service)[1]
    printing = next(s for s in before["card_sets"] if s["set_code"] == "GAM-EN043")
    env.store.save_review("en", [{"id": "a", "group": "b", "kind": "unlisted", "language": "en", "card_id": 1, "name": name, "reason": "gone", "seen": "2026-12-01",
                                  "set_code": "GAM-EN043", "set_name": "Gamma", "rarity": "Rare", "variant_id": printing["variant_id"]}])
    questions = env.updates.questions()
    done = _answer(api, "accept", *questions)
    assert done["applied"] == 1 and "GAM-EN043" not in _marks(env)
    _back(api, done)
    assert _view(env.service)[1] == before and env.updates.questions() == questions


def test_an_answer_the_next_update_used_goes_back_with_that_update(api, monkeypatch):  # noqa: F811
    env = api.env  # noqa: F811
    monkeypatch.setattr("src.api.routes_updates.updates.update_scheduler.run_now", lambda _, again: [])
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
    done = run(world.updates.answers.about_repair([{"topic": "rarity", "decision": decision}]))
    assert done["answered"] == 1 and "rarity" not in world.topics()
    assert (world.owned() == before) is (decision == "keep")
    assert run(world.updates.answers.undo(done["undo_id"])) == {"id": done["undo_id"], "kept": 0}
    assert world.owned() == before and world.topics() == topics
    world.go()  # and it is still a question, not corrected and not forgotten
    assert world.owned() == before and world.topics() == topics
    again = run(world.updates.answers.about_repair([{"topic": "rarity", "decision": "fix"}]))
    assert again["corrected"] == 1


@pytest.mark.parametrize("step", ["undo_reviewed_update", "take_back", "write_json"])
def test_an_undo_that_was_interrupted_does_the_rest_later(api, monkeypatch, step):  # noqa: F811
    env = api.env  # noqa: F811
    _asked(env, (2, "UND-EN001"))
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

    monkeypatch.setattr(world.repair, "_run", broken)
    with pytest.raises(Unreadable, match="Your answer is saved.*a record is damaged"):
        run(world.updates.answers.about_repair([{"topic": "rarity", "decision": "fix"}]))
    assert saved  # the server then does not say "nothing saved"


def test_a_correction_undone_on_its_own_page_first(world):  # noqa: F811
    _faulty(world)
    world.go()
    done = run(world.updates.answers.about_repair([{"topic": "rarity", "decision": "fix"}]))
    run(world.repair.undo(world.repair.repairs()[0]["id"]))
    assert run(world.updates.answers.undo(done["undo_id"]))["kept"] == 0 and "rarity" in world.topics()
    with pytest.raises(RepairRefused):
        run(world.updates.answers.undo(done["undo_id"]))


def _two_faults(world):  # noqa: F811
    """Two kinds of fault that only the owner can decide."""
    _lists(world, *_regions((50, 51), ("Gold Rare",)), *_regions((52,), ("Rare", "Ultra Rare")))
    world.own(*[_stack(f"GAM-DE05{n}", "Common", 1) for n in (0, 1)], _stack("GAM-DE052", "New", 1))
    world.go()


FIRST, SECOND = [{"topic": "rarity", "decision": "fix"}], [{"topic": "no_rarity", "decision": "fix", "choice": 1}]


def test_undo_takes_back_only_its_own_answer_not_one_that_was_waiting(world):  # noqa: F811
    _two_faults(world)
    answers = world.updates.answers
    with world.repair._busy:  # the catalog is being checked
        first = run(answers.about_repair(FIRST))
    assert (first["answered"], first["corrected"], first["waiting"]) == (2, 0, True)
    assert list(world.topics()) == ["no_rarity"]  # gone at once, and it stays gone
    second = run(answers.about_repair(SECOND))
    assert (second["corrected"], second["waiting"], world.topics()) == (1, False, {})
    run(answers.undo(second["undo_id"]))
    assert world.owned() == {("GAM-DE050", "Gold Rare", 1), ("GAM-DE051", "Gold Rare", 1), ("GAM-DE052", "New", 1)}
    assert list(world.topics()) == ["no_rarity"]
    run(answers.undo(first["undo_id"]))  # and this one on its own as well
    assert {rarity for _, rarity, _ in world.owned()} == {"Common", "New"} and set(world.topics()) == {"rarity", "no_rarity"}


def test_undo_leaves_what_the_same_check_found_by_itself(world):  # noqa: F811
    _two_faults(world)
    collection = world.persistence.load_collection("Main.json")
    collection.cards[0].variants.append(CollectionVariant(**_stack("GAM-G050", "Gold Rare")[1]))  # a new fault that is certain
    world.persistence.save_collection(collection, "Main.json")
    done = run(world.updates.answers.about_repair(SECOND))
    assert ("GAM-DE050", "Gold Rare", 1) in world.owned() and done["corrected"] == 1
    run(world.updates.answers.undo(done["undo_id"]))
    assert ("GAM-DE050", "Gold Rare", 1) in world.owned() and ("GAM-DE052", "New", 1) in world.owned()


def test_answers_during_a_check_are_carried_out_after_it_each_with_its_own_undo(world, api):  # noqa: F811
    """Over HTTP and with the real scheduler: nobody presses anything after the answers."""
    _two_faults(world)
    before, scheduler, bodies = world.owned(), api.scheduler, []
    checking, answered, real = asyncio.Event(), asyncio.Event(), world.repair._run

    async def slow(*args, **more):
        if not checking.is_set():
            checking.set()
            await answered.wait()
        return await real(*args, **more)

    world.repair._run = slow

    async def all_of_it():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(api.app), base_url="http://test") as client:
            scheduler.run_now(["catalog"])
            await checking.wait()
            for answer in (FIRST, SECOND):
                bodies.append((await client.post("/api/v1/updates/catalog/repair/answers", json={"answers": answer})).json())
            assert world.owned() == before and scheduler.status()["jobs"][0]["state"] == "running"
            answered.set()
            while scheduler.running or scheduler.queue:
                await asyncio.sleep(0.01)
        await scheduler.stop()

    run(all_of_it())
    assert [(b["waiting"], b["soon"], b["corrected"]) for b in bodies] == [(True, True, 0)] * 2
    assert scheduler.status()["jobs"][0]["last_error"] is None and world.topics() == {}
    assert world.owned() == {("GAM-DE050", "Gold Rare", 1), ("GAM-DE051", "Gold Rare", 1), ("GAM-DE052", "Rare", 1)}
    assert [r["corrected"] for r in world.repair.repairs()] == [1, 2]
    run(world.updates.answers.undo(bodies[0]["undo_id"]))  # the older one first; the other stays
    assert world.owned() == {("GAM-DE050", "Common", 1), ("GAM-DE051", "Common", 1), ("GAM-DE052", "Rare", 1)}
    assert list(world.topics()) == ["rarity"]
    run(world.updates.answers.undo(bodies[1]["undo_id"]))
    assert world.owned() == before and set(world.topics()) == {"rarity", "no_rarity"}


def test_answers_that_wait_are_done_one_by_one_before_a_new_one(world):  # noqa: F811
    _two_faults(world)
    before = world.owned()
    with world.repair._busy:
        first = run(world.updates.answers.about_repair(FIRST))
    second = run(world.updates.answers.about_repair(SECOND))
    assert not second["waiting"] and [r["corrected"] for r in world.repair.repairs()] == [1, 2]
    for done in (first, second):
        run(world.updates.answers.undo(done["undo_id"]))
    assert world.owned() == before


def test_a_stop_between_two_waiting_answers_does_the_rest_with_the_next_check(world, monkeypatch):  # noqa: F811
    _two_faults(world)
    before = world.owned()
    with world.repair._busy:
        done = [run(world.updates.answers.about_repair(answer)) for answer in (FIRST, SECOND)]
    _killed(monkeypatch, world.repair, "decide", world.go, 1)  # the second one was about to begin
    assert ("GAM-DE050", "Gold Rare", 1) in world.owned() and ("GAM-DE052", "New", 1) in world.owned()
    world.go()
    assert ("GAM-DE052", "Rare", 1) in world.owned()
    for one in done:
        run(world.updates.answers.undo(one["undo_id"]))
    assert world.owned() == before


def _state(env):  # noqa: F811
    cards = [_normal({c.id: c.model_dump(mode="json", by_alias=True) for c in run(env.service.load_card_database(lang))}) for lang in ("en", "de")]
    return [env.service.overlay.load()["languages"], cards, sorted(env.updates.store.review()["items"], key=str)]


def _killed(monkeypatch, where, step, call, after=0):
    """The app dies at the ``after``th call of a step, before it does anything."""
    real, calls = getattr(where, step), []

    def stop(*args, **more):
        calls.append(1)
        if len(calls) > after:
            raise KeyboardInterrupt
        return real(*args, **more)

    with monkeypatch.context() as broken:
        broken.setattr(where, step, stop)
        with pytest.raises(KeyboardInterrupt):
            call()


@pytest.mark.parametrize("step", ["repair.decide", "repair._run", "repair._write", "repair._finish", "answers._finish"])
def test_a_killed_correction_that_is_done_again_goes_back_completely(world, monkeypatch, step):  # noqa: F811
    _two_faults(world)
    before, topics, answers = world.owned(), world.topics(), world.updates.answers
    part, name = step.split(".")
    after = {"_run": 1}.get(name, 0)
    _killed(monkeypatch, getattr(world.updates, part), name, lambda: run(answers.about_repair(FIRST)), after)
    done = run(answers.about_repair(FIRST))
    assert done["answered"] == 2 and "rarity" not in world.topics() and ("GAM-DE050", "Gold Rare", 1) in world.owned()
    run(answers.undo(done["undo_id"]))
    assert world.owned() == before and world.topics() == topics


@pytest.fixture
def both(api):  # noqa: F811
    """The same two questions in the English and the German database."""
    env, cards = api.env, _changed(c2=_add("Epsilon", "EPS-EN002", "Common"))  # noqa: F811
    env.web.cards["de"] = copy.deepcopy(UPSTREAM)
    run(env.service.fetch_card_database("de"))
    env.web.cards["de"] = copy.deepcopy(cards)
    env.go(cards)
    _asked(env, (2, "UND-EN001"), (3, "UND-EN003"), languages=("en", "de"))
    assert [q["languages"] for q in env.updates.questions()] == [["en", "de"]] * 2
    return api


@pytest.mark.parametrize("step,after", [("service.apply_reviewed_update", 0), ("service.apply_reviewed_update", 1), ("service.save_card_database", 0),
                                        ("service.save_card_database", 1), ("store.decide", 0), ("store.decide", 1), ("answers._finish", 0)])
@pytest.mark.parametrize("decision", ["accept", "dismiss"])
def test_an_answer_killed_between_the_languages_leaves_nothing_and_can_be_done_again(both, monkeypatch, step, after, decision):
    env, api = both.env, both  # noqa: F811
    part, name = step.split(".")
    if decision == "dismiss" and (part == "service" or after):
        pytest.skip("one write")
    questions = env.updates.questions()
    before = _state(env)
    answers = [Answer(id=q["id"], decision=decision) for q in questions]
    _killed(monkeypatch, getattr(env.updates, part), name, lambda: run(env.updates.answers.about_updates(answers)), after)
    assert api.get("/api/v1/updates/catalog/questions").json()["total"] == len(questions)

    assert _state(env) == before  # not half of it
    done = _answer(api, decision, *questions)
    assert done["answered"] == len(questions) and _state(env) != before
    assert _back(api, done).json()["kept"] == 0 and _state(env) == before
