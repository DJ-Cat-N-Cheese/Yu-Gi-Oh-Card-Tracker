"""Edits kept from the last run: seen, saved, downloaded or discarded, and nothing of it unasked."""

import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from src.api import common
from src.core.changelog_manager import changelog_manager
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core.persistence import PersistenceManager
from src.services import auth_middleware, unsaved_edits
from src.services.api_key_service import FailedAttemptLimiter
from src.services.operations import operations
from tests.web_helpers import WEB, server  # noqa: F401


@pytest.fixture
def app(server, tmp_path, monkeypatch):  # noqa: F811
    server.pm = PersistenceManager(str(tmp_path / "collections"), str(tmp_path / "decks"))
    monkeypatch.setattr(common, "persistence", server.pm)
    monkeypatch.setattr(operations, "store", server.pm)
    monkeypatch.setattr(changelog_manager, "data_dir", str(tmp_path / "changelogs"))
    server.pm.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name="Test Dragon", variants=[
        CollectionVariant(variant_id="v", set_code="AAA-EN001", rarity="Common", entries=[CollectionEntry(quantity=2)])])]), "Main.json")
    server.client = server.browser()
    return server


def _stack(collection):
    return collection.cards[0].variants[0].entries[0]


def _keep(app, **changes):
    edited = app.pm.load_collection("Main.json")
    for name, value in changes.items():
        setattr(_stack(edited), name, value)
    return unsaved_edits.keep(app.pm, edited, "Main.json")


def _elsewhere(app, **changes):
    collection = app.pm.load_collection("Main.json")
    for name, value in changes.items():
        setattr(_stack(collection), name, value)
    app.pm.save_collection(collection, "Main.json")


def _list(app):
    return app.client.get("/api/v1/recovery").json()["files"]


def _restore(app, name, code=None, **body):
    answer = app.client.post(f"/api/v1/recovery/{name}/restore", json=body, headers=WEB)
    assert (answer.status_code == 200) if code is None else (answer.json()["code"] == code), answer.text
    return answer.json()


def test_the_list_says_when_and_what(app):
    assert _list(app) == []
    name = _keep(app, quantity=5)
    _elsewhere(app, quantity=3)
    (kept,) = _list(app)
    assert (kept["name"], kept["collection"], kept["state"]) == (name, "Main.json", "not_saved")
    assert kept["kept_at"].endswith("+00:00") and kept["stack_count"] == 1 and kept["other_changes"] is False
    (stack,) = kept["stacks"]
    assert (stack["name"], stack["set_code"], stack["before"], stack["edited"], stack["now"]) == ("Test Dragon", "AAA-EN001", 2, 5, 3)


def test_saving_them_adds_to_what_was_changed_since(app):
    name = _keep(app, quantity=5)
    _elsewhere(app, quantity=3)
    assert _list(app)[0]["stacks"][0]["after"] == 6
    saved = _restore(app, name)
    assert (saved["collection"], saved["left_over"]) == ("Main.json", False)
    assert _stack(app.pm.load_collection("Main.json")).quantity == 6 and _list(app) == []
    assert _restore(app, name, "kept_edits_gone")
    assert _stack(app.pm.load_collection("Main.json")).quantity == 6
    undone = app.client.post("/api/v1/undo", json={"operation_id": saved["undo_id"]}, headers=WEB)
    assert undone.status_code == 200, undone.text
    assert _stack(app.pm.load_collection("Main.json")).quantity == 3


def test_there_is_no_undo_for_what_it_would_only_undo_in_part(app):
    edited = app.pm.load_collection("Main.json")
    _stack(edited).quantity, edited.description = 5, "Another one"
    assert _restore(app, unsaved_edits.keep(app.pm, edited, "Main.json"))["undo_id"] is None


def test_an_interrupted_save_asks_first(app):
    name = _keep(app, quantity=5)
    broken = name.replace(".unsaved", ".saving.unsaved")
    os.rename(os.path.join(app.pm.data_dir, name), os.path.join(app.pm.data_dir, broken))
    assert _list(app)[0]["state"] == "maybe_saved"
    _restore(app, broken, "maybe_saved")
    assert _stack(app.pm.load_collection("Main.json")).quantity == 2
    _restore(app, broken, maybe_saved=True)
    assert _stack(app.pm.load_collection("Main.json")).quantity == 5


def test_an_answer_to_a_conflict_counts_only_for_that_state(app):
    name = _keep(app, condition="Played")
    _elsewhere(app, condition="Damaged")
    assert _list(app)[0]["stacks"][0]["after"] is None  # it will be asked
    first = _restore(app, name, "save_conflict")["current"]
    assert first["conflicts"]
    _elsewhere(app, condition="Poor")
    second = _restore(app, name, "save_conflict", overwrite=first["answer"])["current"]
    assert second["answer"] != first["answer"]
    _restore(app, name, "save_conflict", overwrite="anything")
    assert _stack(app.pm.load_collection("Main.json")).condition == "Poor"
    _restore(app, name, overwrite=second["answer"])
    assert _stack(app.pm.load_collection("Main.json")).condition == "Played" and _list(app) == []


def test_edits_of_a_deleted_collection_can_be_downloaded(app):
    name = _keep(app, quantity=5)
    app.pm.delete_collection("Main.json")
    _restore(app, name, "collection_gone")
    (kept,) = _list(app)
    assert kept["stacks"][0]["now"] == 0
    file = app.client.get(f"/api/v1/recovery/{name}/file")
    assert file.json()["collection"] == "Main.json" and "attachment" in file.headers["content-disposition"]


@contextmanager
def _another_process_has(path):
    code = "import sys; from src.core.persistence import exclusive_files\nwith exclusive_files(sys.argv[1]): print('has it', flush=True); sys.stdin.read()"
    with subprocess.Popen([sys.executable, "-c", code, path], cwd=Path(__file__).parent.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as other:
        try:
            assert other.stdout.readline().strip() == "has it"
            yield
        finally:
            other.stdin.close()
            other.wait(10)


def test_edits_of_a_collection_in_use_are_not_damaged_and_are_saved_once_later(app, monkeypatch):
    monkeypatch.setattr("src.core.persistence.BUSY_SECONDS", 0.2)
    kept = [_keep(app, quantity=5), _keep(app, quantity=9)]
    broken = [name.replace(".unsaved", ".saving.unsaved") for name in kept]
    for name, now in zip(kept, broken):
        os.rename(os.path.join(app.pm.data_dir, name), os.path.join(app.pm.data_dir, now))
    with _another_process_has(os.path.join(app.pm.data_dir, "Main.json")):
        assert [(one["name"], one["collection"], one["state"]) for one in _list(app)] == [(name, "Main.json", "busy") for name in broken]
        for answer in (app.client.delete(f"/api/v1/recovery/{broken[0]}", headers=WEB),
                       app.client.post(f"/api/v1/recovery/{broken[0]}/restore", json={"maybe_saved": True}, headers=WEB)):
            assert answer.status_code == 503 and "Try again" in answer.json()["detail"], answer.text
        assert app.client.get(f"/api/v1/recovery/{broken[0]}/file").json()["collection"] == "Main.json"
    assert [one["state"] for one in _list(app)] == ["maybe_saved"] * 2 and _stack(app.pm.load_collection("Main.json")).quantity == 2
    _restore(app, broken[0], maybe_saved=True)
    _restore(app, broken[0], "kept_edits_gone", maybe_saved=True)
    assert _stack(app.pm.load_collection("Main.json")).quantity == 5 and [one["name"] for one in _list(app)] == broken[1:]


def test_a_file_that_cannot_be_opened_for_a_moment_is_not_damaged(app, monkeypatch):
    name, real = _keep(app, quantity=5), unsaved_edits._read

    def refuse(persistence, asked):
        raise PermissionError(13, "in use by a virus scanner")

    monkeypatch.setattr(unsaved_edits, "_read", refuse)
    (kept,) = _list(app)
    assert (kept["collection"], kept["state"]) == ("Main.json", "not_opened")
    assert app.client.delete(f"/api/v1/recovery/{name}", headers=WEB).json()["code"] == "kept_edits_not_opened"
    _restore(app, name, "kept_edits_not_opened")
    monkeypatch.setattr(unsaved_edits, "_read", real)
    _restore(app, name)
    assert _stack(app.pm.load_collection("Main.json")).quantity == 5


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a file that this user may not read")
def test_a_file_that_the_disk_refuses_says_what_is_wrong_and_where_it_lies(app):
    name = _keep(app, quantity=5)
    path = os.path.join(app.pm.data_dir, name)
    os.chmod(path, 0)
    try:
        (kept,) = _list(app)
        assert (kept["state"], kept["why"], kept["file"]) == ("not_opened", "Permission denied", os.path.abspath(path))
        for answer in (app.client.get(f"/api/v1/recovery/{name}/file"), app.client.delete(f"/api/v1/recovery/{name}", headers=WEB),
                       app.client.post(f"/api/v1/recovery/{name}/restore", json={}, headers=WEB)):
            assert answer.status_code == 409 and answer.json()["code"] == "kept_edits_not_opened", answer.text
            assert "Permission denied" in answer.text and os.path.basename(path) in answer.text
    finally:
        os.chmod(path, 0o600)
    (kept,) = _list(app)
    assert (kept["state"], kept["why"], kept["file"]) == ("not_saved", None, None)


def test_a_damaged_file_is_named_and_can_be_discarded(app):
    name = "Main.json.1.unsaved"
    with open(os.path.join(app.pm.data_dir, name), "w", encoding="utf-8") as file:
        file.write("{")
    _keep(app, quantity=5)
    assert [kept["state"] for kept in _list(app)] == ["damaged", "not_saved"]
    _restore(app, name, "damaged")
    assert app.client.delete(f"/api/v1/recovery/{name}", headers=WEB).status_code == 200
    assert [kept["state"] for kept in _list(app)] == ["not_saved"]


@pytest.mark.parametrize("base", [{"meta": {}, "entries": [], "storage": {}}, {"meta": {}, "entries": {"a": 1}, "storage": {}},
                                  {"meta": {}, "entries": {"a": {"quantity": 2}}, "storage": {}}, {"meta": 1, "entries": {}, "storage": {}}])
def test_a_wrong_state_in_a_file_makes_it_damaged_and_hides_no_other(app, base):
    _keep(app, quantity=5)
    path = os.path.join(app.pm.data_dir, "Main.json.1.unsaved")
    with open(path, "w", encoding="utf-8") as file:
        json.dump({"collection": "Main.json", "kept_at": 1, "base": base, "content": {"name": "Main", "cards": []}}, file)
    assert [kept["state"] for kept in _list(app)] == ["damaged", "not_saved"]
    _restore(app, "Main.json.1.unsaved", "damaged")
    assert app.client.get("/api/v1/recovery/Main.json.1.unsaved/file").status_code == 200


def test_discarding_waits_while_they_are_being_saved(app, monkeypatch):
    name, during, answers = _keep(app, quantity=5), threading.Event(), []
    real = unsaved_edits.save_and_log

    def slow(*args, **options):
        during.set()
        other.join(0.3)  # it cannot end before this does
        return real(*args, **options)

    def discard():
        assert during.wait(10)
        kept = name.replace(unsaved_edits.SUFFIX, unsaved_edits.SAVING)  # its name for this moment
        answers.append(app.client.delete(f"/api/v1/recovery/{kept}", headers=WEB).json().get("code"))

    monkeypatch.setattr(unsaved_edits, "save_and_log", slow)
    other = threading.Thread(target=discard)
    other.start()
    assert _restore(app, name)["left_over"] is False
    other.join(10)
    assert answers == ["kept_edits_gone"] and _stack(app.pm.load_collection("Main.json")).quantity == 5


def test_saved_but_the_file_stays(app, monkeypatch):
    name = _keep(app, quantity=5)

    def refuse(_path):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(unsaved_edits.os, "remove", refuse)
    assert _restore(app, name)["left_over"] is True
    assert _list(app)[0]["state"] == "maybe_saved"  # so it is never saved a second time without a question


def test_only_recovery_files_have_an_address(app):
    name = _keep(app, quantity=5)
    for wrong in ("Main.json", "..%2Fsecret.unsaved", "%2e%2e%2f" + name, "x.unsaved", "x%00.unsaved"):
        assert app.client.get(f"/api/v1/recovery/{wrong}/file").status_code == 404
        assert app.client.delete(f"/api/v1/recovery/{wrong}", headers=WEB).status_code == 404
        assert app.client.post(f"/api/v1/recovery/{wrong}/restore", json={}, headers=WEB).status_code == 404
    assert len(_list(app)) == 1 and app.pm.list_collections() == ["Main.json"]


def test_without_the_right_nothing_is_shown_or_changed(app, monkeypatch):
    """Rights belong to a key or session, not to single collections: who may not read collections sees no kept edits."""
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=1000))
    name = _keep(app, quantity=5)
    requests = [("GET", "", "read"), ("GET", f"/{name}/file", "read"), ("POST", f"/{name}/restore", "write"), ("DELETE", f"/{name}", "admin")]
    order = ["none", "wrong", "read", "write", "admin"]
    stranger = app.browser(signed_in=False)
    keys = {"none": {}, "wrong": {"Authorization": "Bearer oyk_wrong"}, **{scope: app.bearer(scope) for scope in order[2:]}}
    for method, path, needed in requests:
        for scope in order[:order.index(needed)]:
            answer = stranger.request(method, f"/api/v1/recovery{path}", headers=keys[scope])
            assert answer.status_code == (401 if scope in ("none", "wrong") else 403), (method, path, scope)
            assert "Main" not in answer.text and "Test Dragon" not in answer.text and name not in answer.text
    for method, path, _ in requests[2:]:
        assert app.client.request(method, f"/api/v1/recovery{path}").status_code == 403  # another site could send this
    assert len(_list(app)) == 1 and _stack(app.pm.load_collection("Main.json")).quantity == 2

    signed_out = app.browser()
    assert signed_out.delete("/api/v1/session", headers=WEB).status_code < 300
    assert signed_out.get("/api/v1/recovery").status_code == 401

    assert stranger.get("/api/v1/recovery", headers=keys["read"]).json()["files"][0]["collection"] == "Main.json"
    assert stranger.post(f"/api/v1/recovery/{name}/restore", json={}, headers=keys["write"]).status_code == 200
    assert stranger.delete(f"/api/v1/recovery/{_keep(app, quantity=9)}", headers=keys["admin"]).status_code == 200
    assert _list(app) == []
