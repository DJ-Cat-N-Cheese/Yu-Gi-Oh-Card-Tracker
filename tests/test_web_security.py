"""Everything a stranger, another website or a weaker key must not be able to do."""

import asyncio
import time

import pytest
from starlette.datastructures import Headers
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from src.api.auth import SCOPE_MARKER, declared_scopes, iter_routes, unscoped_api_routes
from src.core.actor_context import get_current_actor
from src.services import auth_middleware
from src.services.auth_middleware import is_public_path
from src.web.security import origin_allowed
from src.web.session_cookie import COOKIE_NAME
from tests.web_helpers import ACCOUNT, WEB, server  # noqa: F401  (fixture)

OWN = "http://testserver"
EVIL = "https://evil.example"


# --------------------------------------------------------------------------- what is public


def test_only_the_session_route_is_public(server):
    public = {(method, route.path) for route in iter_routes(server.app.router.routes)
              if hasattr(route, "dependant") and "public" in declared_scopes(route.dependant)
              for method in route.methods}
    assert public == {(method, "/api/v1/session") for method in ("GET", "POST", "DELETE")} | {
        ("POST", "/api/v1/session/register")}  # multi-user: an account with an invitation (tests/test_invitations.py)
    assert unscoped_api_routes(server.app) == []


@pytest.mark.parametrize(("path", "public"), [
    ("/", True), ("/login", True), ("/cards", True), ("/assets/index.js", True), ("/apiary", True),
    ("/api", False), ("/api/", False), ("/api/v1/session", False), ("/api/v1/collections", False),
    ("/media", False), ("/media/cards/1", False),
])
def test_public_paths(path, public):
    assert is_public_path(path) is public


@pytest.mark.parametrize("path", [
    "/api/v1/collections", "/api/v1/unknown", "/api/docs", "/api/openapi.json", "/api",
    "/media/cards/1", "/media/sets/LOB", "/media/flags/de", "/media/storage/a.jpg", "/media/debug/a.jpg", "/media",
])
def test_nothing_with_data_opens_without_signing_in(server, path):
    client = server.browser(signed_in=False)
    for cookies in ({}, {COOKIE_NAME: "guess"}):
        client.cookies.clear()
        client.cookies.update(cookies)
        response = client.get(path)
        assert response.status_code == 401
        assert response.json() == {"detail": "Not authenticated", "code": "not_authenticated"}


@pytest.mark.parametrize("path", [
    "//api/v1/collections", "/./api/v1/collections", "/API/v1/collections", "/api%2Fv1%2Fcollections",
    "/x/../api/v1/collections", "/%2e/api/v1/collections", "/media/../api/v1/collections", "/;/api/v1/collections",
])
def test_unusual_spellings_do_not_reach_data(server, path):
    response = server.browser(signed_in=False).get(path)
    assert response.status_code in {401, 404, 503} or "text/html" in response.headers["content-type"]
    assert "collections" not in response.text


# --------------------------------------------------------------------------- cross-site requests


@pytest.mark.parametrize(("origin", "host", "allowed"), [
    ("http://cards.home:8080", "cards.home:8080", True),
    ("https://cards.home", "cards.home", True),
    ("https://cards.home", "cards.home:443", True),
    ("https://CARDS.home", "cards.home", True),
    ("http://[::1]:8080", "[::1]:8080", True),
    ("http://cards.home:8081", "cards.home:8080", False),
    ("http://cards.home.evil.example", "cards.home", False),
    ("http://evil.example/cards.home", "cards.home", False),
    ("null", "cards.home", False),
    ("", "cards.home", False),
    ("file://", "", False),
    ("http://", "", False),
    ("http://cards.home:99999", "cards.home:99999", False),
])
def test_origin_must_match_the_host(origin, host, allowed, monkeypatch):
    monkeypatch.delenv("OPENYUGI_ALLOWED_ORIGINS", raising=False)
    assert origin_allowed(Headers({"origin": origin, "host": host})) is allowed


def test_origins_can_be_allowed_for_a_proxy(monkeypatch):
    monkeypatch.setenv("OPENYUGI_ALLOWED_ORIGINS", "https://cards.example.org, http://other:81")
    assert origin_allowed(Headers({"origin": "https://cards.example.org", "host": "10.0.0.2:8080"}))
    assert not origin_allowed(Headers({"origin": "http://cards.example.org", "host": "10.0.0.2:8080"}))
    monkeypatch.setenv("OPENYUGI_ALLOWED_ORIGINS", " , ")
    assert not origin_allowed(Headers({"origin": "", "host": ""}))


@pytest.mark.parametrize("headers", [{}, {"X-OpenYuGi-Client": "other"}, {**WEB, "Origin": EVIL}, {**WEB, "Origin": "null"}])
def test_changes_from_another_site_are_refused(server, headers):
    client = server.browser()
    for method, path, body in (("POST", "/api/v1/collections", {"name": "X"}), ("DELETE", "/api/v1/session", None),
                               ("PUT", "/api/v1/session/account", {"current_password": "admin", "username": "x"})):
        response = client.request(method, path, json=body, headers=headers)
        assert response.status_code == 403 and response.json()["code"] == "cross_site", (method, path)
    assert client.get("/api/v1/auth/me").status_code == 200  # still signed in


def test_another_site_cannot_sign_the_browser_in(server):
    client = server.browser(signed_in=False)
    for headers in ({}, {**WEB, "Origin": EVIL}):
        response = client.post("/api/v1/session", json=ACCOUNT, headers=headers)
        assert response.status_code == 403 and "set-cookie" not in response.headers


def test_changes_from_the_own_page_pass(server):
    client = server.browser()
    for headers in (WEB, {**WEB, "Origin": OWN}):
        assert client.delete("/api/v1/session/devices", headers=headers).status_code == 200


def test_preflight_requests_are_never_granted(server):
    response = server.browser().options("/api/v1/collections", headers={
        "Origin": EVIL, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "x-openyugi-client"})
    assert not [name for name in response.headers if name.startswith("access-control-")]


def test_keys_need_no_client_header_and_a_bad_key_is_not_rescued_by_the_cookie(server):
    client = server.browser()
    assert client.post("/api/v1/keys", json={"name": "x", "scope": "read"},
                       headers=server.bearer("admin")).status_code == 201
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer oyk_x_bad"}).status_code == 401
    assert client.post("/api/v1/keys", json={"name": "x", "scope": "read"},
                       headers={**server.bearer("read"), **WEB}).status_code == 403


# --------------------------------------------------------------------------- response headers


def test_every_answer_carries_the_security_headers(server):
    client = server.browser()
    for path in ("/", "/assets/none.js", "/api/v1/auth/me", "/api/v1/none", "/media/cards/x", "/api/docs"):
        headers = client.get(path).headers
        assert "default-src 'self'" in headers["content-security-policy"]
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert "unsafe" not in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" in server.browser(signed_in=False).get("/api/v1/auth/me").headers


# --------------------------------------------------------------------------- live channel


@pytest.fixture
def live(server):
    async def endpoint(websocket):
        await websocket.accept()
        await websocket.send_json({"scope": websocket.state.openyugi_principal.scope,
                                   "source": get_current_actor().source})
        await websocket.close()

    setattr(endpoint, SCOPE_MARKER, "read")
    server.app.router.routes.insert(0, WebSocketRoute("/api/v1/live", endpoint))
    server.app.router.routes.insert(0, WebSocketRoute("/anything", endpoint))
    return server


def _connect(client, path="/api/v1/live", **headers):
    with client.websocket_connect(path, headers=headers) as socket:
        return socket.receive_json()


def test_the_own_page_and_keys_can_open_a_live_channel(live):
    assert _connect(live.browser(), origin=OWN) == {"scope": "admin", "source": "ui"}
    stranger = live.browser(signed_in=False)
    assert _connect(stranger, **live.bearer("read")) == {"scope": "read", "source": "api"}


@pytest.mark.parametrize("path", ["/api/v1/live", "/anything"])
@pytest.mark.parametrize(("signed_in", "headers"), [
    (False, {"origin": OWN}),
    (False, {}),
    (True, {}),  # a cookie without Origin
    (True, {"origin": EVIL}),
    (True, {"origin": "null"}),
    (False, {"Authorization": "Bearer oyk_x_bad"}),
    (True, {"origin": OWN, "Authorization": "Bearer oyk_x_bad"}),
])
def test_nobody_else_can_open_a_live_channel(live, path, signed_in, headers):
    with pytest.raises(WebSocketDisconnect):
        _connect(live.browser(signed_in=signed_in), path, **headers)


def test_a_key_does_not_open_a_live_channel_for_another_site(live):
    with pytest.raises(WebSocketDisconnect):
        _connect(live.browser(signed_in=False), origin=EVIL, **live.bearer("admin"))


# --------------------------------------------------------------------------- large requests


async def _post_in_pieces(app, path, headers, pieces=1024, size=1024):
    """Ask the app directly, to count how much of the body it takes. Returns the status and that count."""
    taken, status = 0, None

    async def receive():
        nonlocal taken
        taken += 1
        return {"type": "http.request", "body": b"x" * size, "more_body": taken < pieces}

    async def send(message):
        nonlocal status
        status = message.get("status", status)

    raw = [(name.lower().encode(), value.encode()) for name, value in headers.items()]
    await app({"type": "http", "method": "POST", "path": path, "raw_path": path.encode(), "query_string": b"",
               "headers": raw, "scheme": "http", "server": ("testserver", 80), "client": ("10.0.0.9", 1),
               "http_version": "1.1", "root_path": ""}, receive, send)
    return status, taken


@pytest.mark.parametrize(("length", "most"), [({"Content-Length": "1048576"}, 0), ({}, 17), ({"Content-Length": "5"}, 17)])
@pytest.mark.parametrize("signed_in", [True, False])
def test_a_large_sign_in_is_refused_without_reading_it(server, length, most, signed_in):
    client = server.browser(signed_in)
    cookie = {"Cookie": f"{COOKIE_NAME}={client.cookies[COOKIE_NAME]}"} if signed_in else {}
    status, taken = asyncio.run(_post_in_pieces(server.app, "/api/v1/session", {
        "Host": "testserver", "Content-Type": "application/json", **WEB, **cookie, **length}))
    assert status == 413 and taken <= most


def test_a_sign_in_sent_in_pieces_works(server):
    pieces = iter([b'{"username": "admin",', b' "password": "admin"}'])
    response = server.browser(signed_in=False).post("/api/v1/session", content=pieces,
                                                    headers={**WEB, "Content-Type": "application/json"})
    assert response.status_code == 200 and response.json()["signed_in"]


@pytest.mark.parametrize("path", ["/api/v1/collections", "/api/v1/session/account", "/media/cards/1", "/", "/login"])
def test_nothing_else_reads_a_body_without_signing_in(server, path):
    status, taken = asyncio.run(_post_in_pieces(server.app, path, {"Host": "testserver", **WEB}))
    assert status in {401, 404, 405} and taken == 0


def test_a_sign_in_that_trickles_in_is_ended(server, monkeypatch):
    monkeypatch.setattr(auth_middleware, "PUBLIC_BODY_SECONDS", 0.2)

    def slowly():
        for _ in range(100):
            time.sleep(0.05)
            yield b" "

    async def ask():
        pieces = slowly()

        async def receive():
            return {"type": "http.request", "body": await asyncio.to_thread(next, pieces), "more_body": True}

        sent = []

        async def send(message):
            sent.append(message)

        await server.app({"type": "http", "method": "POST", "path": "/api/v1/session", "query_string": b"",
                          "headers": [(b"x-openyugi-client", b"web")], "client": ("10.0.0.9", 1)}, receive, send)
        return sent[0]["status"]

    started = time.monotonic()
    assert asyncio.run(ask()) == 408 and time.monotonic() - started < 3


def test_a_refused_page_leads_to_the_setting(server, caplog):  # noqa: F811
    refused = server.browser(signed_in=False).post("/api/v1/session", json={"username": "admin", "password": "admin"},
                                                   headers={**WEB, "Origin": "https://cards.example.com\x7f"})
    assert refused.status_code == 403 and "OPENYUGI_ALLOWED_ORIGINS" in refused.json()["detail"]
    assert "https://cards.example.com" in caplog.text and "OPENYUGI_ALLOWED_ORIGINS" in caplog.text
    assert "\x7f" not in caplog.text


def test_only_the_allowed_names_work_if_they_are_set(server, monkeypatch):  # noqa: F811
    def ask(host):
        return server.browser(signed_in=False).get("/api/v1/session", headers={"Host": host}).status_code

    assert ask("evil.example:8080") == 200  # off by default
    monkeypatch.setenv("OPENYUGI_ALLOWED_HOSTS", "Cards.example.com, 192.168.1.5,[fd00::5]")
    for host in ("cards.example.com", "192.168.1.5:8080", "[fd00::5]:8080", "localhost:8080", "127.0.0.1"):
        assert ask(host) == 200, host
    for host in ("evil.example:8080", "cards.example.com.evil.example", "", "[", "x:y"):
        assert ask(host) == 400, host
    page = server.browser(signed_in=False).get("/", headers={"Host": "evil.example"})
    assert page.status_code == 400 and page.json()["code"] == "host_not_allowed"
    with pytest.raises(WebSocketDisconnect) as closed:
        with server.browser(signed_in=False).websocket_connect(
                "/api/v1/live", headers={"Host": "evil.example", **server.bearer("admin")}):
            pass
    assert closed.value.reason == "Host not allowed"
