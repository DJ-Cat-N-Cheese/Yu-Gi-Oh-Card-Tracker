"""A change sent twice with the same key is made once."""

import json
import stat
import threading
import time

import pytest
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from src.services.backup_service import is_excluded
from src.web import idempotency
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

KEY = {"Idempotency-Key": "key-00001", **WEB}
ADD = "/api/v1/test/add"


class Item(BaseModel):
    name: str = "Card"


@pytest.fixture
def made(server):
    """What really happened, with routes that behave in every way a change can."""
    made: list[str] = []
    router = APIRouter()

    @router.post(ADD, status_code=201)
    def add(item: Item, response: Response, slow: bool = False):
        if slow:
            time.sleep(0.3)
        made.append(item.name)
        response.headers["ETag"] = f'"{len(made)}"'
        return {"count": len(made)}

    @router.post("/api/v1/test/refused")
    def refused():
        made.append("tried")
        raise HTTPException(409, "No")

    @router.post("/api/v1/test/broken")
    def broken():
        made.append("half")
        raise RuntimeError("in the middle")

    @router.post("/api/v1/test/large")
    def large():
        made.append("large")
        return "x" * (idempotency.MAX_KEPT_ANSWER + 1)

    @router.post("/api/v1/keys/test")
    def secret():
        made.append("secret")
        return {"key": "do-not-keep"}

    server.app.router.routes[:0] = router.routes
    return made


def test_the_second_try_gets_the_first_answer(server, made):
    client = server.browser()
    first, second = (client.post(ADD, json={"name": "A"}, headers=KEY) for _ in range(2))
    assert first.status_code == second.status_code == 201 and first.json() == second.json() == {"count": 1}
    assert second.headers["ETag"] == '"1"' and second.headers["Idempotency-Replayed"] == "true"
    assert "Idempotency-Replayed" not in first.headers and made == ["A"]


def test_without_a_key_or_with_another_one_it_is_a_new_change(server, made):
    client = server.browser()
    for headers in (WEB, WEB, KEY, {**KEY, "Idempotency-Key": "key-00002"}):
        assert client.post(ADD, json={}, headers=headers).status_code == 201
    assert len(made) == 4


def test_it_works_after_a_restart(server, made, monkeypatch):
    server.browser().post(ADD, json={}, headers=KEY)
    again = idempotency.IdempotencyStore(idempotency.idempotency_store.folder)
    monkeypatch.setattr(idempotency, "idempotency_store", again)
    assert server.browser().post(ADD, json={}, headers=KEY).json() == {"count": 1}
    assert len(made) == 1


def test_two_tries_at_the_same_time_make_one_change(server, made):
    client = server.browser()
    answers = []
    with client:  # one event loop for both, as on a real server
        threads = [threading.Thread(target=lambda: answers.append(
            client.post(f"{ADD}?slow=true", json={}, headers=KEY).json())) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert answers == [{"count": 1}] * 3 and len(made) == 1


@pytest.mark.parametrize("other", [{"json": {"name": "B"}}, {"json": {"name": "A"}, "params": {"slow": "false"}}])
def test_the_same_key_for_something_else_is_refused(server, made, other):
    client = server.browser()
    client.post(ADD, json={"name": "A"}, headers=KEY)
    answer = client.post(ADD, headers=KEY, **other)
    assert answer.status_code == 422 and answer.json()["code"] == "idempotency_key_reused"
    assert client.post("/api/v1/test/refused", headers=KEY).json()["code"] == "idempotency_key_reused"
    assert made == ["A"]


def test_keys_of_others_do_not_matter(server, made):
    server.browser().post(ADD, json={}, headers=KEY)
    key = {"Idempotency-Key": KEY["Idempotency-Key"]}
    first, second = server.bearer("write"), server.bearer("write")
    for person in (first, second, first):
        server.browser(signed_in=False).post(ADD, json={}, headers={**key, **person})
    assert len(made) == 3


def test_a_refused_change_frees_its_key(server, made):
    client = server.browser()
    for _ in range(2):
        assert client.post("/api/v1/test/refused", headers=KEY).json()["code"] == "conflict"
    assert made == ["tried", "tried"]
    assert client.post(ADD, json={}, headers=KEY).status_code == 201


def test_a_failure_in_the_middle_is_not_repeated_blindly(server, made):
    client = server.browser()
    assert client.post("/api/v1/test/broken", headers=KEY).status_code == 500
    answer = client.post("/api/v1/test/broken", headers=KEY)
    assert answer.status_code == 409 and answer.json()["code"] == "outcome_unknown" and made == ["half"]


def test_a_large_answer_is_not_kept_but_the_change_is_not_repeated(server, made):
    client = server.browser()
    assert client.post("/api/v1/test/large", headers=KEY).status_code == 200
    assert client.post("/api/v1/test/large", headers=KEY).json()["code"] == "already_done" and made == ["large"]


def test_a_large_upload_is_passed_on_whole(server):
    size = idempotency.MAX_HASHED_BODY + 1
    router = APIRouter()

    @router.post("/api/v1/test/upload")
    def upload(body: dict):
        return {"size": len(body["text"])}

    server.app.router.routes[:0] = router.routes
    client = server.browser()
    for replayed in (None, "true"):
        answer = client.post("/api/v1/test/upload", json={"text": "x" * size}, headers=KEY)
        assert answer.json() == {"size": size} and answer.headers.get("Idempotency-Replayed") == replayed


def test_secrets_are_not_kept_and_the_files_are_private(server, made):
    client = server.browser()
    client.post("/api/v1/keys/test", headers=KEY)
    client.post("/api/v1/keys/test", headers=KEY)
    client.post(ADD, json={}, headers={**KEY, "Idempotency-Key": "key-00002"})
    folder = idempotency.idempotency_store.folder
    (file,) = folder.iterdir()
    assert made == ["secret", "secret", "Card"] and "do-not-keep" not in file.read_text()
    assert stat.S_IMODE(file.stat().st_mode) == 0o600 and "key-0000" not in file.name + file.read_text()
    assert is_excluded(f"idempotency/{file.name}")


@pytest.mark.parametrize("key", ["short", "x" * 129, "with space in it"])
def test_unusable_keys_are_refused(server, made, key):
    answer = server.browser().post(ADD, json={}, headers={**WEB, "Idempotency-Key": key})
    assert answer.status_code == 400 and answer.json()["code"] == "invalid_idempotency_key" and made == []


def test_a_key_does_not_help_without_permission(server, made):
    server.browser().post(ADD, json={}, headers=KEY)
    stranger = server.browser(signed_in=False)
    assert stranger.post(ADD, json={}, headers=KEY).status_code == 401
    assert stranger.post(ADD, json={}, headers={**KEY, **server.bearer("read")}).status_code == 403
    assert server.browser().post(ADD, json={}, headers={"Idempotency-Key": KEY["Idempotency-Key"]}).status_code == 403


def test_after_a_day_everything_is_forgotten(tmp_path, monkeypatch):
    store = idempotency.IdempotencyStore(tmp_path / "keys")
    store.write("old", {"started": time.time() - idempotency.KEEP_SECONDS - 1, "request": "r"})
    assert store.read("old") is None
    monkeypatch.setattr(idempotency.time, "time", lambda now=time.time: now() + idempotency.KEEP_SECONDS + 60)
    store.write("new", {"started": 0, "request": "r"})
    assert [path.stem for path in store.folder.iterdir()] == ["new"]


def test_a_damaged_file_never_leads_to_a_second_change(server, made):
    client = server.browser()
    client.post(ADD, json={}, headers=KEY)
    (file,) = idempotency.idempotency_store.folder.iterdir()
    file.write_text(json.dumps({"started": time.time()})[:-3])
    assert client.post(ADD, json={}, headers=KEY).json()["code"] == "outcome_unknown" and len(made) == 1
