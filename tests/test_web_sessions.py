"""Signing in and out, session lifetime, signed-in devices and account changes."""

import json
import stat
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from src.services.api_key_service import FailedAttemptLimiter
from src.web import sessions
from src.web.server import server_config
from src.web.session_cookie import COOKIE_NAME
from src.web.sessions import LIFETIME, SessionStore, device_label
from src.services import users
from tests.web_helpers import ACCOUNT, WEB, server  # noqa: F401  (fixture)

SESSION = "/api/v1/session"
DATA = "/api/v1/auth/me"


# --------------------------------------------------------------------------- store


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    return SessionStore(tmp_path / "sessions.json", revision=lambda user: "r1", now=clock)


def test_the_token_is_never_stored_and_the_file_is_private(store):
    token = store.create("Test", "u1")
    raw = store.path.read_text()
    assert len(token) >= 43 and token not in raw
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert store.verify(token)[0].device == "Test"
    # What the file does hold does not open a session.
    stored = json.loads(raw)["sessions"][0]
    assert store.verify(stored["token_hash"]) is None and store.verify(stored["id"]) is None


def test_unknown_tokens_are_refused(store):
    token = store.create("Test", "u1")
    for wrong in ("", "x", token[:-1], token + "x"):
        assert store.verify(wrong) is None


def test_a_session_ends_365_days_after_its_last_use(store, clock):
    assert LIFETIME == timedelta(days=365)
    token = store.create("Test", "u1")
    clock.now += LIFETIME - timedelta(minutes=1)
    assert store.verify(token)[1] is True  # used: extended
    clock.now += LIFETIME - timedelta(minutes=1)
    assert store.verify(token) is not None
    clock.now += LIFETIME
    assert store.verify(token) is None and store.list() == []


def test_only_a_live_legacy_session_moves_to_a_year_on_use(store, clock):
    ended = store.create("Expired", "u1")
    clock.now += timedelta(minutes=1)
    used = store.create("In use", "u1")
    idle = store.create("Idle", "u1")
    old = json.loads(store.path.read_text())
    for entry in old["sessions"]:
        entry.pop("expires_at", None)  # as written before the longer lifetime
    store.path.write_text(json.dumps(old))
    clock.now += timedelta(days=90) - timedelta(minutes=1)

    def restart():
        return SessionStore(store.path, revision=lambda user: "r1", now=clock)

    reopened = restart()
    assert reopened.verify(ended) is None
    assert {s.device for s in reopened.list()} == {"In use", "Idle"}
    assert reopened.verify(used)[1] is True
    clock.now += timedelta(days=100)
    assert restart().verify(idle) is None  # saving another session cannot extend this one
    assert restart().verify(used)[1] is True
    clock.now += timedelta(days=365)
    assert restart().verify(used) is None


def test_use_is_saved_at_most_once_an_hour(store, clock):
    token = store.create("Test", "u1")
    before = store.path.stat().st_mtime_ns
    clock.now += timedelta(minutes=59)
    assert store.verify(token)[1] is False
    assert store.path.stat().st_mtime_ns == before
    clock.now += timedelta(minutes=1)
    assert store.verify(token)[1] is True


def test_sessions_survive_a_restart_but_not_new_credentials(store, clock):
    token = store.create("Test", "u1")
    assert SessionStore(store.path, revision=lambda user: "r1", now=clock).verify(token) is not None
    assert SessionStore(store.path, revision=lambda user: "r2", now=clock).verify(token) is None


@pytest.mark.parametrize("content", ["{not json", "[]", '{"sessions": [{}]}', '{"sessions": 3}', "\xff"])
def test_an_unreadable_file_signs_everyone_out_and_does_not_block_signing_in(store, content):
    token = store.create("Test", "u1")
    store.path.write_bytes(content.encode("latin-1"))
    assert store.verify(token) is None
    assert store.verify(store.create("Again", "u1")) is not None


def test_the_number_of_sessions_is_limited(store, clock, monkeypatch):
    monkeypatch.setattr(sessions, "MAX_SESSIONS", 3)
    tokens = []
    for index in range(5):
        clock.now += timedelta(seconds=1)
        tokens.append(store.create(str(index), "u1"))
    assert [store.verify(token) is not None for token in tokens] == [False, False, True, True, True]


@pytest.mark.parametrize(("agent", "label"), [
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605 Version/26.0 Safari/604.1", "Safari on iPhone"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537 Chrome/140 Safari/537 Edg/140", "Edge on Windows"),
    ("Mozilla/5.0 (Linux; Android 16) AppleWebKit/537 Chrome/140 Mobile Safari/537", "Chrome on Android"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:140.0) Gecko/20100101 Firefox/140.0", "Firefox on Mac"),
    ("", "Unknown device"),
])
def test_device_label(agent, label):
    assert device_label(agent) == label


# --------------------------------------------------------------------------- signing in


def test_sign_in_sets_a_strict_cookie_and_opens_the_api(server):
    client = server.browser(signed_in=False)
    assert client.get(SESSION).json() == {"signed_in": False, "username": None, "default_password": False, "live": None,
                                          "user_id": None, "display_name": None, "email": None, "role": None, "registration": "invite"}
    assert client.get(DATA).status_code == 401

    response = client.post(SESSION, json=ACCOUNT, headers=WEB)
    body = response.json()
    assert {k: body[k] for k in ("signed_in", "username", "default_password", "role")} == {
        "signed_in": True, "username": "admin", "default_password": True, "role": "admin"}
    assert body["live"] and body["user_id"] == users.owner_of_old_keys(users.user_store)
    assert set(response.json()["live"]) == {"server_id", "seq"}
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE_NAME}=") and "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    assert "Path=/" in cookie and f"Max-Age={365 * 24 * 3600}" in cookie
    assert "Secure" not in cookie  # plain http in the home network
    assert client.get(SESSION).json()["signed_in"] is True
    assert client.get(DATA).status_code == 200


def test_the_cookie_is_secure_under_https_or_when_set(server, monkeypatch):
    https = server.browser(signed_in=False, base_url="https://cards.test")
    assert "Secure" in https.post(SESSION, json=ACCOUNT, headers=WEB).headers["set-cookie"]
    monkeypatch.setenv("OPENYUGI_SECURE_COOKIES", "1")
    assert "Secure" in server.browser(signed_in=False).post(SESSION, json=ACCOUNT, headers=WEB).headers["set-cookie"]


def test_wrong_password_gives_no_session_and_does_not_say_which_part_was_wrong(server):
    client = server.browser(signed_in=False)
    answers = [client.post(SESSION, json=body, headers=WEB)
               for body in ({**ACCOUNT, "password": "nope"}, {**ACCOUNT, "username": "nobody"})]
    for response in answers:
        assert response.status_code == 403 and response.json()["code"] == "wrong_credentials"
        assert "set-cookie" not in response.headers
    assert answers[0].json() == answers[1].json()
    assert client.get(DATA).status_code == 401


def test_too_many_wrong_passwords_block_even_the_right_one(server):
    client = server.browser(signed_in=False)
    for _ in range(3):
        assert client.post(SESSION, json={**ACCOUNT, "password": "nope"}, headers=WEB).status_code == 403
    blocked = client.post(SESSION, json=ACCOUNT, headers=WEB)
    assert blocked.status_code == 429 and blocked.json()["code"] == "too_many_attempts"
    assert int(blocked.headers["retry-after"]) > 0


@pytest.fixture(params=["password", "key"])
def behind(request, server, monkeypatch):
    """One wrong attempt through uvicorn as OpenYuGi starts it: ``(peer, X-Forwarded-For)`` -> status."""
    def attempt(peer: str, forwarded: str = "", trusted: str = "") -> int:
        if trusted:
            monkeypatch.setenv("FORWARDED_ALLOW_IPS", trusted)
        else:
            monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
        config = server_config(server.app)
        config.load()
        client = TestClient(config.loaded_app, client=(peer, 50000))
        headers = {**WEB, **({"X-Forwarded-For": forwarded} if forwarded else {})}
        if request.param == "key":
            return client.get(DATA, headers={**headers, "Authorization": "Bearer oyk_wrong"}).status_code
        return client.post(SESSION, json={**ACCOUNT, "password": "nope"}, headers=headers).status_code

    attempt.wrong = 401 if request.param == "key" else 403
    return attempt


PROXY, VISITOR, OTHER = "10.0.0.2", "203.0.113.5", "203.0.113.6"


def test_behind_a_trusted_proxy_each_client_has_its_own_limit(behind):
    """#580: ``FORWARDED_ALLOW_IPS`` names the proxy."""
    # The proxy appends the address it sees, so what the client wrote before it changes nothing.
    assert [behind(PROXY, f"198.51.100.{n}, {VISITOR}", trusted=PROXY) for n in range(4)] == [behind.wrong] * 3 + [429]
    assert behind(PROXY, OTHER, trusted=PROXY) == behind.wrong
    assert behind(VISITOR) == 429  # the same client without the proxy


@pytest.mark.parametrize("trusted", ["", "10.0.0.9"])
def test_an_untrusted_sender_cannot_choose_the_address_of_its_limit(behind, trusted):
    assert [behind(PROXY, f"198.51.100.{n}", trusted=trusted) for n in range(4)] == [behind.wrong] * 3 + [429]
    assert behind("198.51.100.0", trusted=trusted) == behind.wrong  # nor block somebody else


def test_only_a_proxy_on_the_same_computer_is_trusted_without_the_setting(behind):
    assert [behind("127.0.0.1", VISITOR) for _ in range(4)] == [behind.wrong] * 3 + [429]
    assert behind("127.0.0.1", OTHER) == behind.wrong


def test_a_successful_sign_in_clears_the_count(server):
    client = server.browser(signed_in=False)
    for _ in range(2):
        for _ in range(2):
            client.post(SESSION, json={**ACCOUNT, "password": "nope"}, headers=WEB)
        assert client.post(SESSION, json=ACCOUNT, headers=WEB).status_code == 200


def test_parallel_guesses_cannot_pass_the_limit(monkeypatch):
    checked = []
    monkeypatch.setattr(sessions, "login_limiter", FailedAttemptLimiter(max_failures=3))
    barrier = threading.Barrier(20)

    def slow_check(_username, password):
        checked.append(password)
        return False

    monkeypatch.setattr(sessions.user_store, "authenticate", slow_check)

    def guess(number):
        barrier.wait()
        sessions.authenticate_with_rate_limit("ip", "admin", str(number))

    threads = [threading.Thread(target=guess, args=(number,)) for number in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(checked) == 3


def test_validation_errors_do_not_repeat_the_password(server):
    client = server.browser(signed_in=False)
    for body in ({"username": 5, "password": "hunter2-secret"}, {"password": "hunter2-secret"},
                 {"username": "admin", "password": "hunter2-secret" * 200}):
        response = client.post(SESSION, json=body, headers=WEB)
        assert response.status_code == 422 and response.json()["code"] == "validation_failed"
        assert "hunter2" not in response.text


def test_signing_in_again_replaces_the_old_session(server):
    client = server.browser()
    old = client.cookies[COOKIE_NAME]
    client.post(SESSION, json=ACCOUNT, headers=WEB)
    assert client.cookies[COOKIE_NAME] != old
    assert server.store.verify(old) is None and len(server.store.list()) == 1


def test_sign_out_ends_the_session_on_the_server(server):
    client = server.browser()
    token = client.cookies[COOKIE_NAME]
    response = client.delete(SESSION, headers=WEB)
    assert response.json()["signed_in"] is False and COOKIE_NAME not in client.cookies
    client.cookies.set(COOKIE_NAME, token)  # a copied cookie is worthless
    assert client.get(DATA).status_code == 401
    assert client.delete(SESSION, headers=WEB).status_code == 200  # already signed out


def test_an_old_session_gets_a_fresh_cookie_when_used(server):
    client = server.browser()
    server.store._now = lambda: datetime.now(timezone.utc) + timedelta(days=2)
    response = client.get(DATA)
    assert f"{COOKIE_NAME}={client.cookies[COOKIE_NAME]}" in response.headers["set-cookie"]
    assert "set-cookie" not in client.get(DATA).headers
    server.store._now = lambda: datetime.now(timezone.utc) + timedelta(days=4)
    signed_out = client.delete(SESSION, headers=WEB)  # signing out must not be undone by the extension
    assert signed_out.headers.get_list("set-cookie") == [signed_out.headers["set-cookie"]]
    assert "Max-Age=0" in signed_out.headers["set-cookie"]


def test_the_live_channel_cannot_use_up_a_cookie_renewal(server, clock):
    server.store._now = clock
    client = server.browser()
    before = server.store.list()[0]
    clock.now += timedelta(hours=2)
    with client.websocket_connect("/api/v1/live", headers={"origin": "http://testserver"}) as socket:
        socket.send_json({"subscribe": ["changes"]})
        assert socket.receive_json()["type"] == "ready"
    assert server.store.list() == [before]
    response = client.get(SESSION)
    assert response.json()["signed_in"] is True
    assert "Max-Age=31536000" in response.headers["set-cookie"]
    assert server.store.list()[0].id == before.id
    assert "set-cookie" not in client.get(SESSION).headers


def test_an_expired_session_is_refused(server):
    client = server.browser()
    server.store._now = lambda: datetime.now(timezone.utc) + LIFETIME + timedelta(minutes=1)
    assert client.get(DATA).status_code == 401
    assert client.get(SESSION).json()["signed_in"] is False


# --------------------------------------------------------------------------- devices


def test_devices_can_be_listed_and_ended(server):
    here, there, third = server.browser(), server.browser(), server.browser()
    devices = here.get(f"{SESSION}/devices").json()
    assert len(devices) == 3 and [d["current"] for d in devices].count(True) == 1
    assert not {"token_hash", "revision"} & set(devices[0])

    other = there.get(f"{SESSION}/devices").json()
    there_id = next(d["id"] for d in other if d["current"])
    assert here.delete(f"{SESSION}/devices/{there_id}", headers=WEB).json() == {"ended": 1}
    assert there.get(DATA).status_code == 401 and third.get(DATA).status_code == 200
    assert here.delete(f"{SESSION}/devices/{there_id}", headers=WEB).status_code == 404

    assert here.delete(f"{SESSION}/devices", headers=WEB).json() == {"ended": 1}
    assert third.get(DATA).status_code == 401 and here.get(DATA).status_code == 200


def test_api_keys_cannot_touch_sessions_or_the_account(server):
    server.browser()
    client, admin = server.browser(signed_in=False), server.bearer("admin")
    account = {"current_password": "admin", "username": "intruder"}
    for response in (client.get(f"{SESSION}/devices", headers=admin), client.delete(f"{SESSION}/devices", headers=admin),
                     client.put(f"{SESSION}/account", json=account, headers=admin)):
        assert response.status_code == 403 and response.json()["code"] == "browser_only"
    assert client.get(f"{SESSION}/devices", headers=server.bearer("read")).status_code == 403
    assert client.get(f"{SESSION}/devices").status_code == 401
    assert len(server.store.list()) == 1


# --------------------------------------------------------------------------- account


def test_changing_the_password_signs_out_every_other_device(server):
    here, there = server.browser(), server.browser()
    old = here.cookies[COOKIE_NAME]
    response = here.put(f"{SESSION}/account", headers=WEB, json={
        "current_password": "admin", "username": "collector", "new_password": "a-new-password"})
    state = response.json()
    assert state.pop("live") and {k: state[k] for k in ("signed_in", "username", "default_password")} == {
        "signed_in": True, "username": "collector", "default_password": False}
    assert here.get(DATA).json()["name"] == "collector" and there.get(DATA).status_code == 401
    assert server.store.verify(old) is None
    client = server.browser(signed_in=False)
    assert client.post(SESSION, json=ACCOUNT, headers=WEB).status_code == 403
    assert client.post(SESSION, json={"username": "collector", "password": "a-new-password"},
                       headers=WEB).status_code == 200


@pytest.mark.parametrize(("change", "status", "code", "field"), [
    ({"current_password": "wrong"}, 403, "wrong_credentials", "current_password"),
    ({"new_password": "short"}, 400, "invalid_password", "new_password"),
    ({"username": " "}, 400, "invalid_username", "username"),
])
def test_a_refused_account_change_changes_nothing(server, change, status, code, field):
    client = server.browser()
    owner = users.owner_of_old_keys(users.user_store)
    before = users.user_store.revision(owner)
    response = client.put(f"{SESSION}/account", headers=WEB,
                          json={"current_password": "admin", "username": "admin", **change})
    assert (response.status_code, response.json()["code"], response.json()["field"]) == (status, code, field)
    assert users.user_store.revision(owner) == before and client.get(DATA).status_code == 200


def test_the_current_password_cannot_be_guessed_from_an_open_session(server):
    client = server.browser()
    body = {"current_password": "wrong", "username": "admin"}
    assert [client.put(f"{SESSION}/account", json=body, headers=WEB).status_code for _ in range(4)] == [403, 403, 403, 429]


def test_an_account_from_the_environment_cannot_be_changed_here(server, monkeypatch):
    client = server.browser()
    monkeypatch.setenv("OPENYUGI_ADMIN_USERNAME", "admin")
    response = client.put(f"{SESSION}/account", headers=WEB, json={"current_password": "admin", "username": "x"})
    assert response.status_code == 409 and response.json()["code"] == "account_managed"


def test_the_default_password_is_reported_until_it_is_changed(server, monkeypatch):  # noqa: F811
    client = server.browser(signed_in=False)
    assert client.get(SESSION).json()["default_password"] is False  # not told to strangers
    client = server.browser()
    assert client.get(SESSION).json()["default_password"] is True
    changed = client.put(f"{SESSION}/account", headers=WEB, json={
        "current_password": "admin", "username": "admin", "new_password": "a-new-password"})
    assert changed.json()["default_password"] is False and client.get(SESSION).json()["default_password"] is False


def test_two_servers_on_one_machine_keep_their_sessions(server):  # noqa: F811
    browser = server.browser(signed_in=False, base_url="http://localhost:8080")
    for port in (8080, 8081):  # browsers send the cookies of all ports of a host
        assert browser.post(f"http://localhost:{port}{SESSION}", json=ACCOUNT, headers=WEB).status_code == 200
    assert len(browser.cookies) == 2 and len(server.store.list()) == 2
    for port in (8080, 8081):
        assert browser.get(f"http://localhost:{port}{SESSION}").json()["signed_in"] is True
    browser.delete(f"http://localhost:8080{SESSION}", headers=WEB)
    assert browser.get(f"http://localhost:8081{SESSION}").json()["signed_in"] is True
