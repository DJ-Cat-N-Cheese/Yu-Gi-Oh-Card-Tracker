"""Multi-user: an account's own data as one file and back; nothing of another account, nothing shared, nothing
written outside the own folder."""

import io
import json
import os
import zipfile

import pytest

from src.services import personal_backup
from tests.test_user_isolation import SENTINEL_A, SENTINEL_B, two  # noqa: F401  (fixture)
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)


def _names(blob: bytes):
    with zipfile.ZipFile(io.BytesIO(blob)) as bundle:
        return set(bundle.namelist()), json.loads(bundle.read("manifest.json"))


def test_a_personal_backup_holds_the_own_data_only(two, tmp_path):  # noqa: F811
    admin, alex, alex_id = two
    admin.post("/api/v1/collections", json={"name": SENTINEL_A}, headers=WEB)
    alex.post("/api/v1/collections", json={"name": SENTINEL_B}, headers=WEB)
    (tmp_path / "data" / "db").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "db" / "card_db.json").write_text("[]")  # shared: never in a personal backup
    mine = alex.get("/api/v1/session/backup")
    assert mine.status_code == 200 and mine.headers["content-type"] == "application/zip"
    names, manifest = _names(mine.content)
    assert f"collections/{SENTINEL_B}.json" in names and not any(SENTINEL_A in n for n in names)
    assert manifest["account_id"] == alex_id and manifest["username"] == "alex"
    ours, _ = _names(admin.get("/api/v1/session/backup").content)
    assert f"collections/{SENTINEL_A}.json" in ours and not any(SENTINEL_B in n for n in ours)
    for blob in (names, ours):
        assert not any(n.startswith(("audit/", "db/", "images/", "sources/", "operations/")) or n in ("users.json", "api_keys.json", "sessions.json")
                       for n in blob), blob


def _zip(files, manifest=None, symlink=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            bundle.writestr(info, "/etc/passwd")
        bundle.writestr("manifest.json", json.dumps(manifest or {
            "format": personal_backup.FORMAT, "version": 1,
            "files": {n: __import__("hashlib").sha256(d.encode() if isinstance(d, str) else d).hexdigest() for n, d in files.items()}}))
    return out.getvalue()


@pytest.mark.parametrize("files, why", [
    ({"../outside.json": "x"}, "not allowed"),
    ({"/etc/cron.d/x": "x"}, "not allowed"),
    ({"collections/../../escape.json": "x"}, "not allowed"),
    ({"db/card_db.json": "[]"}, "not personal"),
    ({"users.json": "{}"}, "not personal"),
    ({"audit/2026-12.jsonl": "{}"}, "not personal"),
])
def test_a_crafted_backup_is_refused_before_anything_is_written(two, tmp_path, files, why):  # noqa: F811
    admin, _alex, _ = two
    answer = admin.post("/api/v1/session/backup/check", content=_zip(files), headers={**WEB, "Content-Type": "application/zip"})
    assert answer.status_code == 400 and why in answer.json()["detail"], answer.text
    assert not (tmp_path / "outside.json").exists() and not (tmp_path / "escape.json").exists()


def test_links_and_a_wrong_manifest_are_refused(two):  # noqa: F811
    admin, _alex, _ = two
    linked = _zip({"collections/A.json": "{}"}, symlink="collections/link.json")
    assert admin.post("/api/v1/session/backup/check", content=linked, headers={**WEB, "Content-Type": "application/zip"}).status_code == 400
    wrong = _zip({"collections/A.json": "{}"}, manifest={"format": personal_backup.FORMAT, "version": 1, "files": {"collections/B.json": "0"}})
    assert admin.post("/api/v1/session/backup/check", content=wrong, headers={**WEB, "Content-Type": "application/zip"}).status_code == 400
    assert admin.post("/api/v1/session/backup/check", content=b"not a zip", headers={**WEB, "Content-Type": "application/zip"}).status_code == 400


def test_a_restore_writes_into_the_own_account_only_and_saves_the_state_before(two, tmp_path):  # noqa: F811
    admin, alex, alex_id = two
    admin.post("/api/v1/collections", json={"name": SENTINEL_A}, headers=WEB)
    alex.post("/api/v1/collections", json={"name": SENTINEL_B}, headers=WEB)
    backup = alex.get("/api/v1/session/backup").content
    assert alex.delete(f"/api/v1/collections/{SENTINEL_B}.json", headers=WEB).status_code == 200
    alex.post("/api/v1/collections", json={"name": "Made Later"}, headers=WEB)
    plan = alex.post("/api/v1/session/backup/check", content=backup, headers={**WEB, "Content-Type": "application/zip"}).json()
    assert plan["collections"] == [f"{SENTINEL_B}.json"] and plan["account_id"] == alex_id
    done = alex.post("/api/v1/session/backup/restore", content=backup, headers={**WEB, "Content-Type": "application/zip"})
    assert done.status_code == 200, done.text
    listed = alex.get("/api/v1/collections").json()["collections"]
    assert f"{SENTINEL_B}.json" in listed and "Made Later.json" not in listed  # the state of the backup
    assert os.path.exists(tmp_path / "data" / "users" / alex_id / done.json()["saved_before"])
    # The other account is untouched, and another account's backup restored into one's own lands in one's own.
    assert SENTINEL_A in json.dumps(admin.get("/api/v1/collections").json())
    assert admin.post("/api/v1/session/backup/restore", content=backup, headers={**WEB, "Content-Type": "application/zip"}).status_code == 200
    assert SENTINEL_B in json.dumps(admin.get("/api/v1/collections").json())
    assert os.path.exists(tmp_path / "data" / "users" / alex_id / "collections" / f"{SENTINEL_B}.json")
