"""A change sent twice with the same key is made once."""

import errno
import json
import stat
import threading
import time

import pytest
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from src.core import work_done
from src.core.audit import AuditLog
from src.services.backup_service import is_excluded
from src.web import idempotency
from src.web.app import openapi_document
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

    @router.post("/api/v1/test/full")
    @router.post("/api/v1/undo/test-full")
    def full(half: bool = False):
        made.append("full")
        if half:
            work_done.note_saved()
        raise OSError(errno.ENOSPC, "No space left on device")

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
    assert first.headers["Idempotency-Replayed"] == "false" and made == ["A"]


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


def test_a_newer_revision_does_not_make_it_another_change(server, made):
    """The first answer was lost, the page has loaded the collection again, and somebody presses "Try again"."""
    client = server.browser()
    for revision, replayed in (('"1"', "false"), ('"2"', "true")):
        answer = client.post(ADD, json={"name": "A"}, headers={**KEY, "If-Match": revision})
        assert answer.status_code == 201 and answer.headers["Idempotency-Replayed"] == replayed
    assert made == ["A"]


def test_a_source_that_is_away_is_a_refusal(server):
    router, tries = APIRouter(), []

    @router.post("/api/v1/test/source")
    def source():
        tries.append(1)
        raise HTTPException(503, "The source does not answer")

    server.app.router.routes[:0] = router.routes
    client = server.browser()
    for _ in range(2):
        answer = client.post("/api/v1/test/source", headers=KEY)
        assert answer.status_code == 503 and answer.headers["Idempotency-Replayed"] == "false"
    assert len(tries) == 2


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


@pytest.fixture
def uploads(server):
    """The size of every body that really arrived at a route."""
    sizes: list[int] = []
    router = APIRouter()

    @router.post("/api/v1/test/upload")
    async def upload(request: Request):
        sizes.append(len(await request.body()))
        return {"number": len(sizes)}

    @router.post("/api/v1/test/upload/refused")
    async def refused():
        raise HTTPException(413, "Too large")

    server.app.router.routes[:0] = router.routes
    return sizes


LARGE = idempotency.MAX_READ_AHEAD + 1


@pytest.mark.parametrize("size", [10, LARGE])
def test_an_upload_is_passed_on_whole_and_made_once(server, uploads, size):
    client = server.browser()
    for replayed in ("false", "true"):
        answer = client.post("/api/v1/test/upload", content=b"x" * size, headers=KEY)
        assert answer.json() == {"number": 1} and answer.headers["Idempotency-Replayed"] == replayed
    assert uploads == [size]


@pytest.mark.parametrize("size", [10, LARGE])
def test_another_body_of_the_same_size_is_refused(server, uploads, size):
    client = server.browser()
    client.post("/api/v1/test/upload", content=b"x" * size, headers=KEY)
    answer = client.post("/api/v1/test/upload", content=b"x" * (size - 1) + b"y", headers=KEY)
    assert answer.status_code == 422 and answer.json()["code"] == "idempotency_key_reused" and len(uploads) == 1


def _form(content: bytes, boundary: str) -> dict:
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.png"\r\n\r\n').encode()
    return {"content": body + content + f"\r\n--{boundary}--\r\n".encode(),
            "headers": {**KEY, "Content-Type": f"multipart/form-data; boundary={boundary}"}}


@pytest.mark.parametrize("size", [10, LARGE])
def test_the_same_file_in_a_new_form_is_the_same_change(server, uploads, size):
    client = server.browser()
    client.post("/api/v1/test/upload", **_form(b"x" * size, "----one"))
    again = client.post("/api/v1/test/upload", **_form(b"x" * size, "----another-one"))
    assert again.json() == {"number": 1} and again.headers["Idempotency-Replayed"] == "true"
    other = client.post("/api/v1/test/upload", **_form(b"y" * size, "----one"))
    assert other.json()["code"] == "idempotency_key_reused" and len(uploads) == 1


def test_the_hash_does_not_depend_on_the_pieces():
    def hashed(boundary, size):
        body = _form(b"some -- content", boundary)
        body_hash = idempotency._BodyHash(body["headers"]["Content-Type"])
        for start in range(0, len(body["content"]), size):
            body_hash.add(body["content"][start:start + size])
        return body_hash.finish()

    assert len({hashed(boundary, size) for boundary in ("--ab-ab", "xyz") for size in (1, 2, 3, 5, 1000)}) == 1


def test_a_large_upload_that_breaks_off_was_not_made(server, uploads):
    store = idempotency.idempotency_store
    client = server.browser()
    assert client.post("/api/v1/test/upload/refused", content=b"x" * LARGE, headers=KEY).status_code == 413
    assert not store.folder.exists() or list(store.folder.iterdir()) == []
    assert client.post("/api/v1/test/upload", content=b"x" * LARGE, headers=KEY).json() == {"number": 1}


def test_an_answer_says_whether_it_is_the_result_for_its_key(server, made):
    client = server.browser()
    marked = lambda answer: "Idempotency-Replayed" in answer.headers  # noqa: E731
    assert marked(client.post(ADD, json={}, headers=KEY))
    assert marked(client.post("/api/v1/test/refused", headers={**KEY, "Idempotency-Key": "key-00002"}))
    assert not marked(server.browser(signed_in=False).post(ADD, json={}, headers=KEY))
    assert not marked(client.post(ADD, json={"name": "other"}, headers=KEY))


def test_a_refusal_after_a_part_was_saved_is_no_refusal(server, tmp_path):
    log = AuditLog(str(tmp_path / "audit"))
    tries = []
    router = APIRouter()

    @router.post("/api/v1/test/steps")
    def steps(fail: int = 400):
        tries.append(fail)
        log.record("deck", "Test.ydk", "update", after={"favorite": True})
        raise HTTPException(fail, "The second step was refused")

    server.app.router.routes[:0] = router.routes
    client = server.browser()
    reasons = []
    for _ in range(2):
        answer = client.post("/api/v1/test/steps", headers=KEY)
        assert answer.status_code == 409 and answer.json()["code"] == "outcome_unknown"
        reasons.append(answer.json()["detail"])
    assert "The second step was refused" in reasons[0]
    assert tries == [400]  # not done again
    assert client.post("/api/v1/test/steps", headers=WEB).status_code == 400  # without a key as before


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


# --------------------------------------------------------------------------- routes with a record of their own


def test_exactly_the_routes_that_take_the_key_themselves_are_left_alone():
    paths = openapi_document()["paths"]
    own = {(method.upper(), path) for path, methods in paths.items() for method, route in methods.items()
           if any(one["name"] == idempotency.HEADER for one in route.get("parameters", []))}
    skipped = {(method.upper(), path) for path, methods in paths.items() for method in methods
               if method != "get" and idempotency.keeps_own_record(method.upper(), path)}
    own.add(("POST", "/api/v1/openings/cards/scan"))  # its ``source_ref`` names the card, for every sender
    # Deciding about an interrupted operation is not repeatable by itself, so it is not among them.
    assert own and own == skipped


def test_their_answers_say_that_they_are_the_result_for_the_key(server):
    client = server.browser()
    refused = client.post("/api/v1/undo", json={"operation_id": "unknown"}, headers=KEY)
    assert refused.status_code == 404 and refused.headers[idempotency.REPLAYED_HEADER] == "false"
    assert not idempotency.idempotency_store.folder.exists()


def test_a_full_disk_says_that_nothing_was_saved(server, made, monkeypatch):
    client = server.browser()
    for _ in range(2):  # the key is free again
        answer = client.post("/api/v1/test/full", headers=KEY)
        assert (answer.status_code, answer.json()["code"], answer.json()["detail"]) == (507, "not_saved", "There is no space left on the disk")
        assert answer.headers["Idempotency-Replayed"] == "false"
    assert made == ["full", "full"]
    assert client.post("/api/v1/test/full?half=true", headers=KEY).json()["code"] == "outcome_unknown"

    # A route with a record of its own: only about this request, and only if it is true.
    own = client.post("/api/v1/undo/test-full", headers=KEY)
    assert own.status_code == 507 and own.headers["X-OpenYuGi-Nothing-Saved"] == "true" and "Idempotency-Replayed" not in own.headers
    assert "X-OpenYuGi-Nothing-Saved" not in client.post("/api/v1/undo/test-full?half=true", headers=KEY).headers

    # Not even the note that a change begins can be written: then it does not begin.
    def no_space(*_args):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(idempotency.idempotency_store, "write", no_space)
    made.clear()
    answer = client.post(ADD, json={"name": "A"}, headers={**KEY, "Idempotency-Key": "key-00002"})
    assert (answer.status_code, answer.json()["code"], answer.headers["Idempotency-Replayed"], made) == (507, "not_saved", "false", [])
