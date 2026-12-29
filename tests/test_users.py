"""Multi-user accounts: independent sign-ins, roles, password changes and resets, deactivation, keys with owners.
Through the whole app with its middleware (tests/web_helpers.py)."""

import json

import pytest

from src.services import users
from tests.web_helpers import ACCOUNT, WEB, server  # noqa: F401  (fixture)

SESSION = "/api/v1/session"


def sign_in(server, username, password):  # noqa: F811
    client = server.browser(signed_in=False)
    answer = client.post(SESSION, json={"username": username, "password": password}, headers=WEB)
    return client, answer


@pytest.fixture
def two(server):  # noqa: F811
    """The administrator taken over from the single-user installation, and one standard user made by it."""
    admin = server.browser()
    made = admin.post("/api/v1/users", json={"username": "Alex", "password": "alex-password", "display_name": "Alex A."}, headers=WEB)
    assert made.status_code == 201, made.text
    alex, answer = sign_in(server, "alex", "alex-password")  # names compare without case
    assert answer.status_code == 200
    return admin, alex, made.json()


def test_the_single_account_becomes_the_first_administrator(server):  # noqa: F811
    admin = server.browser()
    me = admin.get(SESSION).json()
    assert me["role"] == "admin" and me["username"] == "admin" and me["user_id"]
    stored = json.loads(open(users.user_store.path).read())["users"]
    assert len(stored) == 1 and stored[0]["bootstrap"] and stored[0]["password_hash"].startswith("scrypt:")
    assert all(value != "admin" for user in stored for key, value in user.items() if key not in ("username", "role"))  # no plaintext


def test_two_accounts_sign_in_independently_with_their_own_roles(server, two):  # noqa: F811
    admin, alex, made = two
    assert alex.get(SESSION).json()["user_id"] == made["id"] != admin.get(SESSION).json()["user_id"]
    me = alex.get("/api/v1/auth/me", headers=WEB).json()
    assert me["scope"] == "admin" and me["name"] == "Alex"  # complete over the own data
    # A standard user reaches no administration of the server: neither accounts nor server settings.
    for method, path in (("GET", "/api/v1/users"), ("POST", "/api/v1/users"), ("PATCH", "/api/v1/settings/app"),
                         ("PATCH", f"/api/v1/users/{made['id']}"), ("POST", f"/api/v1/users/{made['id']}/password")):
        answer = alex.request(method, path, json={}, headers=WEB)
        assert answer.status_code == 403 and answer.json()["detail"] == "Only an administrator of the server can do this", (method, path)
    assert alex.get("/api/v1/db/sets").status_code not in (401, 403)  # the shared catalog is everybody's to read
    assert alex.patch(f"{SESSION}/profile", json={"display_name": "Alex Again"}, headers=WEB).json()["display_name"] == "Alex Again"
    assert sign_in(server, "alex", "wrong-password")[1].status_code == 403


def test_names_are_unique_and_passwords_checked(server, two):  # noqa: F811
    admin, _alex, _made = two
    assert admin.post("/api/v1/users", json={"username": "ALEX", "password": "another-password"}, headers=WEB).status_code == 409
    assert admin.post("/api/v1/users", json={"username": "short", "password": "short"}, headers=WEB).status_code == 400
    assert admin.post("/api/v1/users", json={"username": "x", "password": "long-enough", "role": "owner"}, headers=WEB).status_code == 422
    assert admin.post("/api/v1/users", json={"username": "e", "password": "long-enough", "email": "no-address"}, headers=WEB).status_code == 400


def test_a_password_change_signs_out_only_the_own_other_devices(server, two):  # noqa: F811
    admin, alex, _made = two
    alex_two, _ = sign_in(server, "alex", "alex-password")
    changed = alex.put(f"{SESSION}/account", json={"current_password": "alex-password", "username": "Alex", "new_password": "alex-new-password"}, headers=WEB)
    assert changed.status_code == 200, changed.text
    assert alex.get(SESSION).json()["signed_in"] and not alex_two.get(SESSION).json()["signed_in"]
    assert admin.get(SESSION).json()["signed_in"]  # another account is not touched
    assert sign_in(server, "alex", "alex-new-password")[1].status_code == 200


def test_an_admin_reset_and_a_deactivation_end_sessions_and_keys(server, two):  # noqa: F811
    admin, alex, made = two
    key = alex.post("/api/v1/keys", json={"name": "script", "scope": "write"}, headers=WEB).json()["key"]
    keyed = server.browser(signed_in=False)
    assert keyed.get("/api/v1/collections", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    reset = admin.post(f"/api/v1/users/{made['id']}/password", json={"password": "set-by-admin"}, headers=WEB)
    assert reset.status_code == 200 and not alex.get(SESSION).json()["signed_in"]
    alex, answer = sign_in(server, "alex", "set-by-admin")
    assert answer.status_code == 200
    assert admin.patch(f"/api/v1/users/{made['id']}", json={"active": False}, headers=WEB).json()["active"] is False
    assert not alex.get(SESSION).json()["signed_in"]
    assert sign_in(server, "alex", "set-by-admin")[1].status_code == 403
    assert keyed.get("/api/v1/collections", headers={"Authorization": f"Bearer {key}"}).status_code == 401
    admin.patch(f"/api/v1/users/{made['id']}", json={"active": True}, headers=WEB)
    assert not alex.get(SESSION).json()["signed_in"]  # reactivating brings no old session back
    assert keyed.get("/api/v1/collections", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    assert admin.delete(f"/api/v1/users/{made['id']}/sessions", headers=WEB).json() == {"ended": 0}


def test_the_last_active_administrator_stays_one(server, two):  # noqa: F811
    admin, _alex, made = two
    me = admin.get(SESSION).json()["user_id"]
    assert admin.patch(f"/api/v1/users/{me}", json={"role": "user"}, headers=WEB).status_code == 409
    assert admin.patch(f"/api/v1/users/{me}", json={"active": False}, headers=WEB).status_code == 409
    assert admin.patch(f"/api/v1/users/{made['id']}", json={"role": "admin"}, headers=WEB).json()["role"] == "admin"
    assert admin.patch(f"/api/v1/users/{me}", json={"role": "user"}, headers=WEB).json()["role"] == "user"


def test_a_key_never_gets_more_than_its_owners_role(server, two):  # noqa: F811
    admin, alex, made = two
    alex_key = alex.post("/api/v1/keys", json={"name": "own-admin", "scope": "admin"}, headers=WEB).json()["key"]
    assert server.browser(signed_in=False).get("/api/v1/users", headers={"Authorization": f"Bearer {alex_key}"}).status_code == 403
    admin_key = admin.post("/api/v1/keys", json={"name": "ops", "scope": "admin"}, headers=WEB).json()["key"]
    keyed = server.browser(signed_in=False)
    assert keyed.get("/api/v1/users", headers={"Authorization": f"Bearer {admin_key}"}).status_code == 200
    me = admin.get(SESSION).json()["user_id"]
    admin.patch(f"/api/v1/users/{made['id']}", json={"role": "admin"}, headers=WEB)
    admin.patch(f"/api/v1/users/{me}", json={"role": "user"}, headers=WEB)  # its admin key no longer administers the server
    assert keyed.get("/api/v1/users", headers={"Authorization": f"Bearer {admin_key}"}).status_code == 403
    assert not alex.get(SESSION).json()["signed_in"]  # a role change signs the account out
    alex, _ = sign_in(server, "alex", "alex-password")
    listed = {k["name"] for k in alex.get("/api/v1/keys", headers=WEB).json()}
    assert "ops" not in listed  # every account sees only its own keys


def test_the_environment_still_sets_the_first_account(server, monkeypatch):  # noqa: F811
    from werkzeug.security import generate_password_hash

    monkeypatch.setenv("OPENYUGI_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("OPENYUGI_ADMIN_PASSWORD_HASH", generate_password_hash("from-the-environment", method="scrypt"))
    assert sign_in(server, "owner", "from-the-environment")[1].status_code == 200
    assert sign_in(server, *ACCOUNT.values())[1].status_code == 403


def test_every_route_needing_admin_is_classified_as_server_or_personal(server):  # noqa: F811
    from src.api.auth import PERSONAL_ADMIN_ROUTES, declared_scopes, iter_routes, server_admin_only

    unclassified = sorted(
        f"{method} {route.path}" for route in iter_routes(server.app.router.routes)
        if hasattr(route, "dependant") and "admin" in declared_scopes(route.dependant)
        for method in route.methods
        if not server_admin_only(route.path) and not any(route.path.startswith(p) for p in PERSONAL_ADMIN_ROUTES))
    assert unclassified == []


def test_what_changes_every_accounts_values_is_for_administrators(server, two):  # noqa: F811
    admin, alex, _made = two
    for method, path, body in (
        ("PUT", "/api/v1/prices/links", {"item": "card:1/v", "cardmarket_product": 5, "source": "manual"}),
        ("DELETE", "/api/v1/prices/links?item=card:1/v", None),
        ("POST", "/api/v1/prices/points", {}),
        ("PUT", "/api/v1/exchange-rates/USD/2026-12-01", {"per_eur": "1.1"}),
    ):
        answer = alex.request(method, path, json=body, headers=WEB)
        assert answer.status_code == 403 and answer.json()["detail"] == "Only an administrator of the server can do this", (method, path)
        assert admin.request(method, path, json=body, headers=WEB).status_code != 403, (method, path)
    assert alex.get("/api/v1/prices/links", params={"item": "card:1/v"}).status_code != 403  # reading stays open


def test_every_account_scans_in_its_own_session_and_only_administrators_use_the_scan_lab(server, two):  # noqa: F811
    """The scanner is every account's (a session per account, src/services/scan_lending.py); the lab is the server's."""
    admin, alex, _made = two
    for path in ("/api/v1/scan/session", "/api/v1/review/items", "/api/v1/scan/status"):
        assert alex.get(path, headers=WEB).status_code == 200, path
    for method, path in (("GET", "/api/v1/scan/lab"), ("GET", "/api/v1/scan/lab/scanner"), ("POST", "/api/v1/scan/lab/analyse")):
        assert alex.request(method, path, json={}, headers=WEB).status_code == 403, (method, path)
    assert admin.get("/api/v1/scan/lab").status_code != 403


def test_a_locked_out_administrator_gets_back_in_from_the_command_line(server, monkeypatch, capsys):  # noqa: F811
    import io

    from src import cli

    admin = server.browser()
    admin.post("/api/v1/users", json={"username": "deputy", "password": "deputy-password"}, headers=WEB)
    monkeypatch.setattr("sys.stdin", io.StringIO("recovered-password\n"))
    assert cli.main(["users", "reset-password", "admin"]) == 0
    assert cli.main(["users", "make-admin", "deputy"]) == 0
    assert sign_in(server, "admin", "recovered-password")[1].status_code == 200
    assert sign_in(server, "admin", "admin")[1].status_code == 403
    assert cli.main(["users", "list"]) == 0
    assert "deputy\tadmin\tactive" in capsys.readouterr().out
    assert cli.main(["users", "activate", "nobody"]) == 1


def test_a_live_channel_asks_about_its_own_session_only(server, monkeypatch):  # noqa: F811
    """Every open live channel asks with each piece of news whether its session still counts; that must not look up the
    account of every session there is (it slowed the news down with many sessions, and pages loaded again)."""
    from src.services.users import user_store

    admin = server.browser()
    for _ in range(30):
        server.browser()
    session = server.store.list()[0]
    asked = []
    real = server.store._revision
    monkeypatch.setattr(server.store, "_revision", lambda user_id: asked.append(user_id) or real(user_id))
    assert server.store.is_live(session.id) and len(asked) == 1
    assert user_store.get(session.user_id) is not None and admin.get("/api/v1/collections").status_code == 200
