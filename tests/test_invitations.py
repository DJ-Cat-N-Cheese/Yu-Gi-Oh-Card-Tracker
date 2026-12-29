"""Multi-user: invitations and the registration policy; no way to an administrator's account, no second use."""

import json

import pytest

from src.api import routes_users
from src.services import invitations as invitation_module
from src.services.api_key_service import FailedAttemptLimiter
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def _limit(monkeypatch):
    monkeypatch.setattr(routes_users, "registration_limiter", FailedAttemptLimiter(max_failures=10, window_seconds=3600))


def register(client, **body):
    return client.post("/api/v1/session/register", json={"username": "newcomer", "password": "newcomer-password", **body}, headers=WEB)


def test_registration_is_by_invitation_unless_opened(server):  # noqa: F811
    stranger = server.browser(signed_in=False)
    assert stranger.get("/api/v1/session").json()["registration"] == "invite"
    assert register(stranger).status_code == 403
    admin = server.browser()
    assert admin.patch("/api/v1/registration", json={"registration": "open"}, headers=WEB).json() == {"registration": "open"}
    made = register(stranger)
    assert made.status_code == 201 and made.json()["role"] == "user"  # open registration: standard users only
    assert stranger.post("/api/v1/session", json={"username": "newcomer", "password": "newcomer-password"}, headers=WEB).status_code == 200


def test_an_invitation_makes_one_account_with_its_own_role(server):  # noqa: F811
    admin, stranger = server.browser(), server.browser(signed_in=False)
    made = admin.post("/api/v1/invitations", json={"role": "user", "hours": 24, "note": "for Sam"}, headers=WEB).json()
    token = made["token"]
    assert token not in open(invitation_module.invitations.path).read()  # only its hash is kept
    assert "token" not in json.dumps(admin.get("/api/v1/invitations").json())
    assert register(stranger, invitation=token, role="admin").status_code == 422  # a newcomer never chooses the role
    first = register(stranger, invitation=token)
    assert first.status_code == 201 and first.json()["role"] == "user"
    assert register(stranger, invitation=token, username="second").status_code == 403  # used up
    assert admin.get("/api/v1/invitations").json()[0]["state"] == "used"


def test_revoked_expired_and_unknown_invitations_tell_nothing(server, monkeypatch):  # noqa: F811
    admin, stranger = server.browser(), server.browser(signed_in=False)
    revoked = admin.post("/api/v1/invitations", json={}, headers=WEB).json()
    assert admin.delete(f"/api/v1/invitations/{revoked['id']}", headers=WEB).json()["state"] == "revoked"
    expiring = admin.post("/api/v1/invitations", json={"hours": 1}, headers=WEB).json()
    later = invitation_module._now()
    monkeypatch.setattr(invitation_module, "_now", lambda: later.replace(year=later.year + 1))
    answers = [register(stranger, invitation=t).json()["detail"] for t in (revoked["token"], expiring["token"], "made-up-token")]
    assert answers == ["This invitation is not valid."] * 3  # the same whatever the reason


def test_only_administrators_manage_invitations_and_registration(server):  # noqa: F811
    admin = server.browser()
    made = admin.post("/api/v1/users", json={"username": "alex", "password": "alex-password"}, headers=WEB)
    assert made.status_code == 201
    alex = server.browser(signed_in=False)
    alex.post("/api/v1/session", json={"username": "alex", "password": "alex-password"}, headers=WEB)
    for method, path in (("GET", "/api/v1/invitations"), ("POST", "/api/v1/invitations"), ("PATCH", "/api/v1/registration")):
        assert alex.request(method, path, json={"registration": "open"}, headers=WEB).status_code == 403, (method, path)


def test_registration_attempts_are_limited(server):  # noqa: F811
    stranger = server.browser(signed_in=False)
    answers = [register(stranger, username=f"user{n}").status_code for n in range(11)]
    assert answers[:10] == [403] * 10 and answers[10] == 429
