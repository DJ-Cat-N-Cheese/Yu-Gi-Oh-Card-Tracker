"""An OpenYuGi server for tests: real routes and middleware, own sessions, account and folders."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.api import auth_routes, routes_session
from src.core.config import ConfigManager
from src.services import auth_middleware
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter
from src.services.auth_service import auth_service
from src.web import idempotency, sessions
from src.web.app import create_app
from src.web.sessions import SessionStore

WEB = {"X-OpenYuGi-Client": "web"}
ACCOUNT = {"username": "admin", "password": "admin"}


@pytest.fixture
def server(tmp_path, monkeypatch):
    for name in ("OPENYUGI_ADMIN_USERNAME", "OPENYUGI_ADMIN_PASSWORD_HASH", "OPENYUGI_ALLOWED_ORIGINS", "OPENYUGI_ALLOWED_HOSTS",
                 "OPENYUGI_SECURE_COOKIES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(auth_service, "config_manager", ConfigManager(str(tmp_path / "config.json")))
    monkeypatch.setattr(routes_session, "FAILED_SIGN_IN_DELAY_SECONDS", 0)
    monkeypatch.setattr(sessions, "login_limiter", FailedAttemptLimiter(max_failures=3))
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=3))
    store = SessionStore(tmp_path / "sessions.json")
    monkeypatch.setattr(sessions, "session_store", store)
    keys = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", keys)
    monkeypatch.setattr(auth_routes, "api_key_service", keys)
    monkeypatch.setattr(idempotency, "idempotency_store", idempotency.IdempotencyStore(tmp_path / "idempotency"))
    app = create_app()

    def browser(signed_in: bool = True, **options) -> TestClient:
        client = TestClient(app, follow_redirects=False, **options)
        if signed_in:
            assert client.post("/api/v1/session", json=ACCOUNT, headers=WEB).status_code == 200
        return client

    def bearer(scope: str) -> dict:
        return {"Authorization": f"Bearer {keys.create_key(scope, scope).key}"}

    return SimpleNamespace(app=app, store=store, keys=keys, browser=browser, bearer=bearer, tmp=tmp_path)
