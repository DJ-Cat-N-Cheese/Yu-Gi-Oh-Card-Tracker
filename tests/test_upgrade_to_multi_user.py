"""Multi-user: a single-user installation upgraded. Nothing of its data moves; its account becomes
the first administrator with the same name and password; its keys stay its own; its sessions end once; starting again
changes nothing; the older version can read what is left."""

import json

import pytest
from fastapi.testclient import TestClient
from werkzeug.security import generate_password_hash

from src.core.config import ConfigManager
from src.services import auth_middleware, users
from src.services.api_key_service import ApiKeyService
from src.services.auth_service import auth_service
from src.web import sessions
from src.web.sessions import SessionStore
from tests.web_helpers import WEB

PASSWORD = "the-owners-own-password"
_OPEN: list = []  # apps started by a test, stopped at its end


@pytest.fixture
def old_installation(tmp_path, monkeypatch):
    """data/ and config.json as the single-user version left them."""
    monkeypatch.chdir(tmp_path)
    for name in ("OPENYUGI_ADMIN_USERNAME", "OPENYUGI_ADMIN_PASSWORD_HASH"):
        monkeypatch.delenv(name, raising=False)
    config = ConfigManager(str(tmp_path / "config.json"))
    config.set_auth_credentials("collector", generate_password_hash(PASSWORD, method="scrypt"))
    monkeypatch.setattr(auth_service, "config_manager", config)
    (tmp_path / "data" / "collections").mkdir(parents=True)
    (tmp_path / "data" / "decks").mkdir()
    (tmp_path / "data" / "collections" / "Binder.json").write_text(json.dumps({"name": "Binder", "cards": []}))
    (tmp_path / "data" / "decks" / "Old Deck.ydk").write_text("#main\n1001\n#extra\n!side\n")
    keys = ApiKeyService(tmp_path / "data" / "api_keys.json")
    old_key = keys.create_key("old script", "write").key  # no owner: made before accounts existed
    monkeypatch.setattr(auth_middleware, "api_key_service", keys)
    (tmp_path / "data" / "sessions.json").write_text(json.dumps({"schema_version": 1, "sessions": [{
        "id": "abc", "token_hash": "0" * 64, "revision": "x", "device": "Old browser", "created_at": "2026-12-01T00:00:00+00:00",
        "last_used_at": "2026-12-23T00:00:00+00:00"}]}))
    monkeypatch.setattr(sessions, "session_store", SessionStore(tmp_path / "data" / "sessions.json"))
    monkeypatch.setattr(users.user_store, "path", str(tmp_path / "data" / "users.json"))
    monkeypatch.setattr(users.user_store, "_users", {})
    monkeypatch.setattr(users.user_store, "_signature", None)
    from src.core import user_scope

    user_scope.forget_instances()
    yield tmp_path, old_key
    while _OPEN:
        _OPEN.pop().__exit__(None, None, None)
    user_scope.forget_instances()


def _app():
    """The app as it starts in operation: with its start (lifespan), where the account is taken over."""
    from src.web.app import create_app

    client = TestClient(create_app(), follow_redirects=False)
    client.__enter__()
    _OPEN.append(client)
    return client


def test_the_first_start_takes_the_account_over_and_moves_nothing(old_installation):
    root, old_key = old_installation
    before = sorted(str(p.relative_to(root)) for p in (root / "data").rglob("*") if p.is_file())
    client = _app()
    stored = json.loads((root / "data" / "users.json").read_text())["users"]
    assert len(stored) == 1 and stored[0]["username"] == "collector" and stored[0]["role"] == "admin" and stored[0]["bootstrap"]
    after = sorted(str(p.relative_to(root)) for p in (root / "data").rglob("*") if p.is_file())
    assert set(before) <= set(after) and not (root / "data" / "users" / stored[0]["id"]).exists()  # nothing moved
    # Same name and password; the collections and decks are there.
    assert client.post("/api/v1/session", json={"username": "collector", "password": PASSWORD}, headers=WEB).status_code == 200
    assert "Binder.json" in client.get("/api/v1/collections").json()["collections"]
    assert "Old Deck" in json.dumps(client.get("/api/v1/decks").json())
    # The old key acts for the taken-over account; the old session ended (signing in once more is all it takes).
    keyed = TestClient(client.app)
    assert keyed.get("/api/v1/collections", headers={"Authorization": f"Bearer {old_key}"}).status_code == 200
    assert keyed.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_key}"}).json()["name"] == "old script"
    assert all(s.user_id for s in sessions.session_store.list())
    # Before the account was taken over, the original project's backup of the older state was made (data version 3).
    import zipfile

    made = [p for p in (root / "data" / "backups").glob("openyugi-before-update-v3-*.zip")]
    assert len(made) == 1, list((root / "data" / "backups").glob("*"))
    with zipfile.ZipFile(made[0]) as archive:
        names = archive.namelist()
    assert any(n.endswith("Binder.json") for n in names) and not any(n.endswith("users.json") for n in names), names


def test_starting_again_changes_nothing(old_installation):
    root, _ = old_installation
    _app()
    first = (root / "data" / "users.json").read_text()
    users.user_store._signature = None
    _app()
    assert (root / "data" / "users.json").read_text() == first  # the same account, the same id


def test_the_older_version_can_still_read_what_is_left(old_installation):
    """After a rollback the single-user version reads config.json (unchanged), its data (unchanged) and the sessions
    file (one more field per session, which it ignores)."""
    root, _ = old_installation
    config_before = (root / "config.json").read_text()
    client = _app()
    client.post("/api/v1/session", json={"username": "collector", "password": PASSWORD}, headers=WEB)
    assert (root / "config.json").read_text() == config_before
    raw = json.loads((root / "data" / "sessions.json").read_text())
    old_fields = {"id", "token_hash", "revision", "device", "created_at", "last_used_at"}
    assert all(old_fields <= set(s) for s in raw["sessions"])
