"""Administrators' backups of other accounts, selective restoring, and deleting accounts recoverably (multi-user)."""

import io
import json
import os
import zipfile

import pytest

from src.services import account_deletion
from tests.test_user_isolation import two  # noqa: F401  (fixture)
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

API = "/api/v1"


def _names(body: bytes):
    with zipfile.ZipFile(io.BytesIO(body)) as bundle:
        return set(bundle.namelist())


def _fill(client, *names):
    for name in names:
        assert client.post(f"{API}/collections", json={"name": name}, headers=WEB).status_code == 201
    client.post(f"{API}/decks", json={"name": "Alex Deck", "main": [], "extra": [], "side": []}, headers=WEB)
    client.patch(f"{API}/preferences", json={"collection": f"{names[0]}.json"}, headers=WEB)


# ---------------------------------------------------------------------------------------------- backups
def test_an_administrator_backs_up_another_account_routine_or_full(two):  # noqa: F811
    admin, alex, alex_id = two
    _fill(alex, "Alex Main")
    routine = admin.get(f"{API}/users/{alex_id}/backup?parts=routine", headers=WEB)
    full = admin.get(f"{API}/users/{alex_id}/backup", headers=WEB)
    assert routine.status_code == full.status_code == 200
    assert {n for n in _names(routine.content) if n != "manifest.json"} <= {n for n in _names(full.content)}
    assert all(n.startswith(("collections/", "decks/")) for n in _names(routine.content) if n != "manifest.json")
    assert "collections/Alex Main.json" in _names(routine.content) and "preferences.json" in _names(full.content)
    assert "preferences.json" not in _names(routine.content)
    # Users cannot; the history of the administrator names it.
    assert alex.get(f"{API}/users/{alex_id}/backup", headers=WEB).status_code == 403
    assert "Administrator: export of alex" in json.dumps(admin.get(f"{API}/history", headers=WEB).json())


def test_one_deleted_collection_comes_back_and_nothing_else_changes(two, tmp_path):  # noqa: F811
    admin, alex, alex_id = two
    _fill(alex, "Keep Me", "Lose Me")
    backup = admin.get(f"{API}/users/{alex_id}/backup", headers=WEB).content
    assert alex.delete(f"{API}/collections/Lose Me.json", headers=WEB).status_code == 200
    alex.post(f"{API}/collections", json={"name": "Made Later"}, headers=WEB)
    admin.post(f"{API}/collections", json={"name": "Admin Own"}, headers=WEB)
    url = f"{API}/users/{alex_id}/backup/restore?only=collections/Lose Me.json"
    assert admin.post(url + "&confirm=someone", content=backup, headers={**WEB, "Content-Type": "application/zip"}).status_code == 409
    done = admin.post(url + "&confirm=alex", content=backup, headers={**WEB, "Content-Type": "application/zip"})
    assert done.status_code == 200, done.text
    assert done.json()["replaced"] == ["collections/Lose Me.json"]
    listed = set(alex.get(f"{API}/collections", headers=WEB).json()["collections"])
    assert {"Keep Me.json", "Lose Me.json", "Made Later.json"} <= listed  # the one made later stays
    assert "Admin Own.json" in admin.get(f"{API}/collections", headers=WEB).json()["collections"]
    assert "Lose Me.json" not in admin.get(f"{API}/collections", headers=WEB).json()["collections"]  # never into another account
    missing = admin.post(f"{API}/users/{alex_id}/backup/restore?confirm=alex&only=collections/Nowhere.json", content=backup,
                         headers={**WEB, "Content-Type": "application/zip"})
    assert missing.status_code == 400


def test_a_backup_of_every_account_and_sign_in_data_only_when_asked(two):  # noqa: F811
    admin, alex, alex_id = two
    _fill(alex, "Alex Main")
    plain = admin.get(f"{API}/users/backup", headers=WEB)
    with_sign_in = admin.get(f"{API}/users/backup?with_sign_in=true", headers=WEB)
    assert plain.status_code == with_sign_in.status_code == 200
    assert f"accounts/{alex_id}.zip" in _names(plain.content)
    assert not any(n.startswith("sign-in/") for n in _names(plain.content))
    assert "sign-in/users.json" in _names(with_sign_in.content)
    with zipfile.ZipFile(io.BytesIO(plain.content)) as bundle:
        names = bundle.namelist()
        assert not any(n.startswith(("db/", "images/", "models/")) for n in names)
    assert alex.get(f"{API}/users/backup", headers=WEB).status_code == 403


# ---------------------------------------------------------------------------------------------- deleting
def test_deleting_an_account_signs_it_out_revokes_its_keys_and_keeps_its_data_recoverable(two, tmp_path):  # noqa: F811
    admin, alex, alex_id = two
    _fill(alex, "Alex Main")
    key = alex.post(f"{API}/keys", json={"name": "script", "scope": "read"}, headers=WEB)
    assert key.status_code in (200, 201), key.text
    token = key.json().get("key") or key.json().get("api_key")
    assert admin.delete(f"{API}/users/{alex_id}?confirm=wrong", headers=WEB).status_code == 409
    done = admin.delete(f"{API}/users/{alex_id}?confirm=alex&export=true", headers=WEB)
    assert done.status_code == 200, done.text
    assert done.json()["export"] and os.path.isfile(tmp_path / "data" / done.json()["export"])
    assert alex.get(f"{API}/collections", headers=WEB).status_code == 401  # signed out
    assert admin.get(f"{API}/collections", headers={"Authorization": f"Bearer {token}"}).status_code == 401  # key revoked
    assert alex_id not in json.dumps(admin.get(f"{API}/users", headers=WEB).json())
    assert not (tmp_path / "data" / "users" / alex_id).exists()
    (entry,) = admin.get(f"{API}/users/deleted", headers=WEB).json()
    assert entry["username"] == "alex"
    # Deleting again finds nothing to delete.
    assert admin.delete(f"{API}/users/{alex_id}?confirm=alex", headers=WEB).status_code == 404
    # Brought back: deactivated, with its data.
    back = admin.post(f"{API}/users/deleted/{entry['id']}/restore", headers=WEB)
    assert back.status_code == 200, back.text
    account = next(a for a in admin.get(f"{API}/users", headers=WEB).json() if a["id"] == alex_id)
    assert account["active"] is False
    admin.patch(f"{API}/users/{alex_id}", json={"active": True}, headers=WEB)
    again = server_sign_in(admin, "alex", "alex-password")
    assert "Alex Main.json" in again.get(f"{API}/collections", headers=WEB).json()["collections"]


def server_sign_in(admin, username, password):
    from starlette.testclient import TestClient

    client = TestClient(admin.app, follow_redirects=False)
    assert client.post(f"{API}/session", json={"username": username, "password": password}, headers=WEB).status_code == 200
    return client


def test_purging_needs_the_name_and_removes_the_data_for_good(two, tmp_path):  # noqa: F811
    admin, alex, alex_id = two
    _fill(alex, "Alex Main")
    admin.delete(f"{API}/users/{alex_id}?confirm=alex", headers=WEB)
    (entry,) = admin.get(f"{API}/users/deleted", headers=WEB).json()
    assert admin.delete(f"{API}/users/deleted/{entry['id']}?confirm=bob", headers=WEB).status_code == 409
    assert admin.delete(f"{API}/users/deleted/{entry['id']}?confirm=alex", headers=WEB).status_code == 200
    assert admin.get(f"{API}/users/deleted", headers=WEB).json() == []
    assert admin.post(f"{API}/users/deleted/{entry['id']}/restore", headers=WEB).status_code == 404
    assert admin.delete(f"{API}/users/deleted/..%2F..%2Fdata?confirm=x", headers=WEB).status_code in (404, 405)


def test_what_cannot_be_deleted(two):  # noqa: F811
    admin, alex, alex_id = two
    me = admin.get(f"{API}/session", headers=WEB).json()
    refused = admin.delete(f"{API}/users/{me['user_id']}?confirm={me['username']}", headers=WEB)
    assert refused.status_code == 409 and "own account" in refused.json()["detail"]
    # The taken-over account, even by another administrator.
    admin.patch(f"{API}/users/{alex_id}", json={"role": "admin"}, headers=WEB)
    taken_over = alex.delete(f"{API}/users/{me['user_id']}?confirm={me['username']}", headers=WEB)
    assert taken_over.status_code in (401, 409)  # alex's session ended with the role change, or the refusal
    # A user cannot delete anybody.
    admin.patch(f"{API}/users/{alex_id}", json={"role": "user"}, headers=WEB)
    user = server_sign_in(admin, "alex", "alex-password")
    assert user.delete(f"{API}/users/{alex_id}?confirm=alex", headers=WEB).status_code == 403


def test_an_interrupted_deletion_is_finished_at_the_next_start_and_a_repeated_one_changes_nothing(two, tmp_path, monkeypatch):  # noqa: F811
    admin, alex, alex_id = two
    _fill(alex, "Alex Main")
    real = os.replace
    cut = {"done": False}

    def crash_once(a, b, *rest, **more):
        if not cut["done"] and str(a).endswith(os.path.join("users", alex_id)):
            cut["done"] = True
            raise OSError("power cut")
        return real(a, b, *rest, **more)

    monkeypatch.setattr(account_deletion.os, "replace", crash_once)
    with pytest.raises(OSError):
        account_deletion.delete(alex_id, by="someone-else", export_first=False)
    journal = json.loads((tmp_path / "data" / "users" / ".deleting" / f"{alex_id}.json").read_text())
    assert journal["done"] == ["deactivated", "exported", "revoked", "stopped"]
    assert alex.get(f"{API}/collections", headers=WEB).status_code == 401  # signed out already
    assert account_deletion.finish_interrupted() == [alex_id]
    assert not (tmp_path / "data" / "users" / alex_id).exists()
    assert [e["username"] for e in account_deletion.deleted()] == ["alex"]
    assert account_deletion.finish_interrupted() == []
    with pytest.raises(account_deletion.DeletionError):
        account_deletion.delete(alex_id, by="someone-else")
