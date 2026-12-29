"""The ways back of the card database: in the backup, of any age, and never overwritten because a file is damaged."""

import json
import os
import zipfile

import pytest

import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.core.models import CollectionVariant
from src.core.process_lock import catalog_lock_file, one_turn
from src.services import backup_service, catalog_answers, catalog_edits, catalog_repair, catalog_update as cu
from tests.test_catalog_answers import FIRST, SECOND, _answer, _back, _two_faults
from tests.test_catalog_auto import _asked, _codes, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _view, run
from tests.test_catalog_edits import hand  # noqa: F401 (fixtures)
from tests.test_catalog_job import api  # noqa: F401 (fixtures)
from tests.test_catalog_overlay import audit_dir  # noqa: F401 (fixtures)
from tests.test_catalog_repair import _stack, world  # noqa: F401 (fixtures)
from tests.test_catalog_set_undo import _device
from tests.test_catalog_update import FRESH, YP, _dump, _seed_cache, svc  # noqa: F401 (fixtures)


def _damage(path):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write('[{"id": "half')


def _put_aside(path):
    """What is kept of a damaged file."""
    folder, name = os.path.split(path)
    kept = [os.path.join(folder, one) for one in os.listdir(folder) if one.startswith(f"{name}.damaged-")]
    assert len(kept) == 1
    with open(kept[0], encoding="utf-8") as handle:
        return handle.read()


# the backup ------------------------------------------------------------------------


@pytest.mark.parametrize("rel", ["catalog_update/applied.json", "catalog_update/applied/1_a.json.gz", "catalog/set_edits.json",
                                 "catalog/answers/1_a.json.gz", "catalog/answers.json", "catalog/edits.json"])
def test_the_ways_back_are_copied_at_one_moment_with_the_own_changes(rel):
    assert backup_service._belongs_together(rel)


def test_the_downloads_of_the_reviewed_update_are_not_copied_while_nothing_saves(tmp_path):
    assert not backup_service._belongs_together("catalog_update/ygoprodeck_en.json")


def test_an_apply_can_be_undone_after_a_restore(svc, tmp_path, monkeypatch):
    monkeypatch.setattr(cu, "KEEP_APPLIED", 1)
    data = tmp_path
    job = cu.UpdateJob(cache_dir=str(data / "catalog_update"), service=svc)
    _seed_cache(job.cache_dir, FRESH, YP)
    run(job.check(languages=["en"], max_requests=0))
    run(job.apply(categories=["rename"]))
    run(job.apply(categories=["new_card"]))
    bundle, target = tmp_path.parent / f"{tmp_path.name}.zip", tmp_path.parent / f"{tmp_path.name}-restored"
    backup_service.export_bundle(str(bundle), str(data), check_overlay=False)
    backup_service.restore_bundle(str(bundle), str(target))
    ygo_api.DB_DIR, ygo_api.SETS_FILE = str(target / "db"), str(target / "db" / "sets.json")
    audit.set_directory(str(target / "audit"))
    service = ygo_api.YugiohService()
    restored = cu.UpdateJob(cache_dir=str(target / "catalog_update"), service=service)
    assert run(restored.undo())["kept"] == [] and run(restored.undo())["kept"] == []
    assert 4 not in {card.id for card in run(service.load_card_database("en"))}


def test_a_restore_of_a_backup_without_applies_leaves_none(svc, tmp_path):
    data, target = tmp_path, tmp_path.parent / f"{tmp_path.name}-restored"
    run(svc.load_card_database("en"))
    bundle = tmp_path.parent / f"{tmp_path.name}.zip"
    backup_service.export_bundle(str(bundle), str(data), check_overlay=False)
    target.mkdir()
    (target / "catalog_update").mkdir()
    (target / "catalog_update" / "applied.json").write_text("[]", encoding="utf-8")
    backup_service.restore_bundle(str(bundle), str(target))
    assert not (target / "catalog_update" / "applied.json").exists()


def test_no_apply_is_saved_while_a_backup_copies(svc, tmp_path, monkeypatch):
    monkeypatch.setattr(cu, "WAIT_FOR_BACKUP", 0.1, raising=False)
    job = cu.UpdateJob(cache_dir=str(tmp_path / "catalog_update"), service=svc)
    _seed_cache(job.cache_dir, FRESH, YP)
    run(job.check(languages=["en"], max_requests=0))
    before = _dump(svc)
    with one_turn(catalog_lock_file(str(tmp_path / "db")), 1):
        with pytest.raises(RuntimeError, match="backup"):
            run(job.apply())
    assert _dump(svc) == before and job.applied() == []


# answers of any age ----------------------------------------------------------------


def test_an_answer_older_than_those_listed_can_still_be_taken_back(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(catalog_answers, "KEEP", 1)
    _asked(api.env, (2, "UND-EN001"), (3, "UND-EN003"))
    first, second = api.env.updates.questions()
    before = _codes(api.env.service, 2)
    one = _answer(api, "accept", first)
    two = _answer(api, "dismiss", second)
    assert _back(api, one).status_code == 200
    assert _codes(api.env.service, 2) == before and [q["id"] for q in api.env.updates.questions()] == [first["id"]]
    assert _back(api, one).status_code == 409
    assert _back(api, two).status_code == 200 and len(api.env.updates.questions()) == 2


def _after_an_earlier_correction(world):  # noqa: F811
    """The very first correction keeps its copies for good, so the answers here are not the first."""
    _two_faults(world)
    collection = world.persistence.load_collection("Main.json")
    collection.cards[0].variants.append(CollectionVariant(**_stack("GAM-G050", "Gold Rare")[1]))
    world.persistence.save_collection(collection, "Main.json")
    world.go()
    assert len(world.repair.repairs()) == 1


def test_the_copies_of_a_correction_that_an_answer_made_are_kept(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(catalog_answers, "KEEP", 1)
    _after_an_earlier_correction(world)
    answers, before = world.updates.answers, world.owned()
    first = run(answers.about_repair(FIRST))
    monkeypatch.setattr(catalog_repair, "KEEP_REPAIRS", 0)
    second = run(answers.about_repair(SECOND))
    run(answers.undo(second["undo_id"]))
    assert run(answers.undo(first["undo_id"]))["kept"] == 0
    assert world.owned() == before


def test_an_answer_whose_copies_are_gone_says_so(world, monkeypatch):  # noqa: F811
    """As an older version left it: it removed the copies also of corrections that an answer had made."""
    _after_an_earlier_correction(world)
    answers = world.updates.answers
    first = run(answers.about_repair(FIRST))
    monkeypatch.setattr(catalog_repair, "KEEP_REPAIRS", 0)
    with monkeypatch.context() as old:
        old.setattr(catalog_answers.CatalogAnswers, "held", lambda _: set(), raising=False)
        run(answers.about_repair(SECOND))
    corrected, topics = world.owned(), world.topics()
    with pytest.raises(catalog_repair.RepairRefused, match="Too long ago to be taken back"):
        run(answers.undo(first["undo_id"]))
    assert world.owned() == corrected and world.topics() == topics


# damaged files ---------------------------------------------------------------------


@pytest.mark.parametrize("name", ["edits", "set_edits"])
def test_a_damaged_file_of_changes_is_put_aside(hand, name, caplog):  # noqa: F811
    hand.do("rename set")
    path = hand.env.store.path(name)
    _damage(path)
    hand.changes["other set"] = lambda: hand.service.bulk_delete_set("BET")
    edit = hand.do("other set")
    assert edit and _put_aside(path) == '[{"id": "half' and "damaged" in caplog.text
    run(hand.edits.undo(edit))
    assert [line["undo_id"] is not None for line in run(hand.edits.own("en"))["sets"]] == [True]


def test_a_damaged_file_of_answers_is_put_aside(api):  # noqa: F811
    _asked(api.env, (2, "UND-EN001"), (3, "UND-EN003"))
    first, second = api.env.updates.questions()
    _answer(api, "dismiss", first)
    path = api.env.store.path("answers")
    _damage(path)
    done = _answer(api, "dismiss", second)
    assert done["answered"] == 1 and _put_aside(path) == '[{"id": "half'
    assert _back(api, done).status_code == 200


def test_a_damaged_file_of_applies_is_put_aside(svc, tmp_path):
    job = cu.UpdateJob(cache_dir=str(tmp_path / "catalog_update"), service=svc)
    _seed_cache(job.cache_dir, FRESH, YP)
    run(job.check(languages=["en"], max_requests=0))
    run(job.apply(categories=["rename"]))
    path = os.path.join(job.cache_dir, "applied.json")
    _damage(path)
    assert job.applied() == [] and _put_aside(path) == '[{"id": "half'
    done = run(job.apply(categories=["new_card"]))
    assert [one["id"] for one in job.applied()] == [done["undo_id"]]


# a deleted own card ----------------------------------------------------------------


def _own_card(hand):  # noqa: F811
    card = run(hand.service.create_custom_card({"name": "Invented Keeper", "type": "Trap Card"}))
    run(hand.service.add_card_variant(card.id, "Invented", "INV-EN001", "Common"))
    return card.id


def _delete(hand, card_id):  # noqa: F811
    hand.changes["gone"] = lambda: hand.service.delete_card(card_id)
    hand.do("gone")


def _line(edits, card_id):
    return next((one for one in run(edits.own("en"))["cards"] if one["card_id"] == card_id), None)


def test_a_deleted_own_card_is_listed_and_comes_back_however_old_that_is(hand, monkeypatch):  # noqa: F811
    monkeypatch.setattr(catalog_edits, "KEEP", 1)
    card_id = _own_card(hand)
    _delete(hand, card_id)
    hand.do("fields")
    service, edits = _device(hand)
    line = _line(edits, card_id)
    assert line["deleted"] and line["is_own"] and line["name"] == "Invented Keeper" and line["undo_id"]
    run(edits.undo(line["undo_id"]))
    assert [one["set_code"] for one in _view(service)[card_id]["card_sets"]] == ["INV-EN001"]
    assert not _line(edits, card_id)["deleted"] and not _line(edits, card_id).get("undo_id")


def test_an_own_card_that_an_older_version_deleted_is_found_in_the_history(hand, monkeypatch):  # noqa: F811
    monkeypatch.setattr(catalog_edits, "KEEP", 1)
    card_id, taken_back = _own_card(hand), None
    hand.changes["made"] = lambda: hand.service.create_custom_card({"name": "Never Wanted", "type": "Trap Card"})
    made = hand.do("made")
    taken_back = next(one["card_id"] for one in run(hand.edits.own("en"))["cards"] if one["name"] == "Never Wanted")
    run(hand.edits.undo(made))
    _delete(hand, card_id)
    hand.do("fields")
    os.remove(hand.env.store.path("set_edits"))
    service, edits = _device(hand)
    assert _line(edits, taken_back) is None  # it was never deleted, its making was taken back
    run(edits.undo(_line(edits, card_id)["undo_id"]))
    assert card_id in _view(service)


def _deleted_long_ago(hand, monkeypatch):  # noqa: F811
    monkeypatch.setattr(catalog_edits, "KEEP", 1)
    card_id = _own_card(hand)
    _delete(hand, card_id)
    hand.do("fields")
    return card_id


@pytest.mark.parametrize("blob", [{"path": "blobs/00-00.json.gz", "sha256": ""}, None])
def test_one_broken_history_entry_does_not_hide_the_deleted_own_cards(hand, monkeypatch, blob):  # noqa: F811
    card_id = _deleted_long_ago(hand, monkeypatch)
    later = _own_card(hand)
    run(hand.service.delete_card(later))  # as an older version: only the history has it
    audit.record("catalog_overlay", "en", "update", metadata={"stats": {"truncated": True}, **({"blob": blob} if blob else {})},
                 summary="Deleted card Broken")
    _, edits = _device(hand)
    assert _line(edits, card_id)["undo_id"] and _line(edits, later)["undo_id"]


def test_a_deletion_by_an_older_version_is_found_also_after_the_first_look(hand, monkeypatch):  # noqa: F811
    first = _deleted_long_ago(hand, monkeypatch)
    _, edits = _device(hand)
    assert _line(edits, first)
    service, _ = _device(hand)
    later = run(service.create_custom_card({"name": "Gone Later", "type": "Trap Card"})).id
    run(service.delete_card(later))  # downgraded: no note of the way back
    _, edits = _device(hand)
    assert _line(edits, later)["undo_id"] and _line(edits, first)["undo_id"]
    assert len([r for r in edits._set_records() if str(first) in r["before"]]) == 1  # not noted twice
    run(edits.undo(_line(edits, later)["undo_id"]))
    _, edits = _device(hand)
    assert not _line(edits, later)["deleted"]


@pytest.mark.parametrize("broken", ["list", "older"])
def test_no_copies_are_removed_while_answers_cannot_be_read(world, monkeypatch, broken):  # noqa: F811
    monkeypatch.setattr(catalog_answers, "KEEP", 1)
    _after_an_earlier_correction(world)
    answers, path = world.updates.answers, world.updates.store.path("answers")
    run(answers.about_repair(FIRST))
    held = world.repair.repairs()[0]["id"]
    if broken == "list":
        _damage(path)
    else:
        run(answers.about_repair(SECOND))  # the first answer moves to a file of its own
        folder = os.path.join(os.path.dirname(path), "answers")
        [name] = os.listdir(folder)
        _damage(os.path.join(folder, name))
    monkeypatch.setattr(catalog_repair, "KEEP_REPAIRS", 0)
    if broken == "list":
        run(answers.about_repair(SECOND))  # the damaged list is put aside and a new one begun
    world.repair._drop_old()
    assert os.path.isdir(os.path.dirname(world.repair._record_path(held)))


def test_the_undo_of_an_apply_says_that_it_has_to_wait(svc, tmp_path, monkeypatch):  # noqa: F811
    from fastapi import HTTPException

    from src.api import routes_catalog

    job = cu.UpdateJob(cache_dir=str(tmp_path / "catalog_update"), service=svc)
    _seed_cache(job.cache_dir, FRESH, YP)
    run(job.check(languages=["en"], max_requests=0))
    run(job.apply(categories=["rename"]))
    monkeypatch.setattr(cu, "update_job", job)
    monkeypatch.setattr(cu, "WAIT_FOR_BACKUP", 0.1)
    with one_turn(catalog_lock_file(os.path.dirname(svc._get_db_file("en"))), 1):
        with pytest.raises(HTTPException) as refused:
            run(routes_catalog.update_undo(routes_catalog.UpdateUndoRequest()))
    assert refused.value.status_code == 409 and "catalog update" in refused.value.detail
