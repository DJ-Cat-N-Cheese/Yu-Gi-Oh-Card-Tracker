"""Backup bundles and legacy history conversion (#572)."""
import hashlib
import json
import os
import time
import zipfile
from pathlib import Path

import pytest

from src.core import data_swap, waiting_restore, work_done
from src.services import backup_service as bs
from src.services.exchange_rates import ExchangeRates


def _write(path, content, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as handle:
        handle.write(json.dumps(content) if isinstance(content, dict) else content)


def _collection(cards):
    return json.dumps({"name": "Main", "cards": [
        {"card_id": cid, "name": f"Card {cid}", "variants": [{"variant_id": f"v{cid}", "set_code": "LOB-001",
                                                           "rarity": "Common", "entries": [{"quantity": qty}]}]}
        for cid, qty in cards]})


LEGACY_MAIN = [
    # oldest format: line-number id, float seconds, no type
    {"id": 1, "timestamp": 1700000000.5, "action": "ADD", "quantity": 3,
     "card_data": {"card_id": 1, "name": "Blue-Eyes", "set_code": "LOB-001", "rarity": "Ultra Rare"}},
    # typed single with a clock id
    {"id": 1700000100000000000, "timestamp": 1700000100.0, "action": "REMOVE", "quantity": 1,
     "card_data": {"card_id": 1, "name": "Blue-Eyes"}, "type": "single"},
    # batch
    {"id": 42, "timestamp": 1702000000.0, "action": "BATCH", "description": "Moved Blue-Eyes", "type": "batch",
     "changes": [{"action": "REMOVE", "quantity": 1, "card_data": {"card_id": 1}},
                 {"action": "ADD", "quantity": 1, "card_data": {"card_id": 1, "storage_location": "Box A"}}]},
    # current undo marker
    {"id": 43, "timestamp": 1702000001.0, "action": "UNDO", "type": "undo", "undoes": 42},
]


@pytest.fixture
def instance(tmp_path, monkeypatch):
    from src.services import ygo_api

    data = tmp_path / "data"
    # The catalog service reads this instance's overlay (its migration is done).
    monkeypatch.setattr(ygo_api, "DB_DIR", str(data / "db"))
    _write(str(data / "collections" / "Main.json"), _collection([(1, 2), (2, 5)]))
    _write(str(data / "collections" / "storage" / "box.jpg"), b"\xff\xd8photo", "wb")
    _write(str(data / "decks" / "Folder" / "Blue.ydk"), "#main\n1\n1\n")
    _write(str(data / "decks" / ".deck_library.json"), json.dumps({"decks": {"Folder/Blue.ydk": {"favorite": True}}}))
    _write(str(data / "db" / "card_db.json"), json.dumps([{"id": 1, "name": "Blue-Eyes"}]))
    _write(str(data / "db" / "overlay.json"), _overlay("2026-12-01T00:00:00Z"))
    _write(str(data / "db" / "overlay.last-good.json"), "{}")
    _write(str(data / "db" / "pre_overlay" / "card_db.json"), "[]")
    _write(str(data / "prices" / "daily_card_pricing.json"), json.dumps({"1": {"v1": {"cardmarket": {"2026-12-01": 1.5}}}}))
    _write(str(data / "banlists" / "TCG.json"), "{}")
    _write(str(data / "images" / "1.jpg"), b"\xff\xd8image", "wb")
    _write(str(data / "audit" / "2026-12.jsonl"), json.dumps({"id": "x", "timestamp": "2026-12-01T00:00:00.000Z"}) + "\n")
    _write(str(data / "changelogs" / "Main.json.log"),
           "\n".join(json.dumps(line) for line in LEGACY_MAIN) + "\n\nnot json\n")
    _write(str(data / "changelogs" / "decks" / "Blue.ydk.log"),
           json.dumps({"id": 7, "timestamp": 1701000000, "action": "MOVE", "quantity": 1,
                       "card_data": {"card_id": 1, "target_zone": "side", "from_zone": "main"}, "type": "single"}) + "\n")
    # secrets and local-only state
    _write(str(data / ".storage_secret"), "S" * 64)
    _write(str(data / "api_keys.json"), json.dumps([{"id": "k", "hash": "h", "salt": "s"}]))
    _write(str(data / ".api_keys.json.lock"), "")
    _write(str(data / ".nicegui" / "storage-user-x.json"), "{}")
    _write(str(data / "config.json"), json.dumps({"auth_password_hash": "secret-hash"}))
    _write(str(data / "backups" / "old.zip"), "old")
    return data


def _tree(data_dir):
    return {rel: hashlib.sha256(open(path, "rb").read()).hexdigest()
            for rel, path in bs.iter_data_files(str(data_dir))}


def test_export_then_restore_into_a_fresh_instance_reproduces_every_file(instance, tmp_path):
    bundle = tmp_path / "b.zip"
    manifest = bs.export_bundle(str(bundle), str(instance))
    assert manifest["format_version"] == bs.FORMAT_VERSION
    counts = manifest["counts"]
    assert counts["collections"] == 1 and counts["collection_cards"] == 2 and counts["collection_quantity"] == 7
    assert counts["decks"] == 1 and counts["card_images"] == 1 and counts["storage_images"] == 1
    assert counts["legacy_changelog_lines"] == 6 and counts["price_files"] == 1

    fresh = tmp_path / "mac" / "data"
    report = bs.restore_bundle(str(bundle), str(fresh))
    assert report["verified"]
    restored = _tree(fresh)
    original = _tree(instance)
    # Every bundled file is identical; the restore adds only history (legacy import, restore entry).
    for rel, digest in original.items():
        if not rel.startswith("audit/"):
            assert restored[rel] == digest, rel
    assert restored["audit/2026-12.jsonl"] != original["audit/2026-12.jsonl"]  # + restore entry
    assert report["legacy_history"]["converted"] == 5 and report["legacy_history"]["invalid"] == 1


def test_secrets_and_local_only_files_are_never_in_a_bundle(instance, tmp_path):
    _write(str(instance / "db" / "overlay.last-good-20261224-120000-000000-external.json"), "{}")
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    names = zipfile.ZipFile(bundle).namelist()
    raw = open(bundle, "rb").read()
    for forbidden in (".storage_secret", "api_keys.json", ".api_keys.json.lock", ".nicegui", "config.json",
                      "backups/", "overlay.last-good.json", "overlay.last-good-", "pre_overlay/"):
        assert not any(forbidden in name for name in names), forbidden
    assert b"secret-hash" not in raw and b"S" * 64 not in raw
    assert "data/db/overlay.json" in names


def test_replace_keeps_local_secrets_and_the_old_data_as_pre_restore_backup(instance, tmp_path):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    target = tmp_path / "target" / "data"
    _write(str(target / ".storage_secret"), "T" * 64)
    _write(str(target / "api_keys.json"), "[]")
    _write(str(target / "collections" / "Other.json"), _collection([(9, 1)]))
    _write(str(target / "db" / "overlay.last-good.json"), "stale")

    report = bs.restore_bundle(str(bundle), str(target))
    assert open(target / ".storage_secret").read() == "T" * 64
    assert open(target / "api_keys.json").read() == "[]"
    assert not (target / "collections" / "Other.json").exists()
    assert not (target / "db" / "overlay.last-good.json").exists()  # rebuilt from the restored overlay
    backup = report["pre_restore_backup"]
    assert os.path.exists(os.path.join(backup, "collections", "Other.json"))
    assert report["plan"]["removed"] == {"collections": 1}


def test_dry_run_changes_nothing(instance, tmp_path):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    _write(str(instance / "collections" / "Main.json"), _collection([(1, 99)]))
    _write(str(instance / "collections" / "New.json"), _collection([]))
    before = _tree(instance)
    plan = bs.plan_restore(str(bundle), str(instance))
    assert plan["changed"] == {"collections": 1} and plan["removed"] == {"collections": 1}
    assert plan["bundle_counts"]["collection_quantity"] == 7
    assert _tree(instance) == before


def test_merge_adds_missing_files_and_reports_conflicts(instance, tmp_path):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    target = tmp_path / "t" / "data"
    _write(str(target / "collections" / "Main.json"), _collection([(5, 5)]))
    report = bs.restore_bundle(str(bundle), str(target), mode="merge", convert_legacy=False)
    assert report["plan"]["conflicts"] == ["collections/Main.json"]
    assert json.load(open(target / "collections" / "Main.json"))["cards"][0]["card_id"] == 5
    assert (target / "decks" / "Folder" / "Blue.ydk").exists()


def test_a_merge_that_fails_in_the_middle_is_known_as_partly_saved(instance, tmp_path, monkeypatch):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    extract, done = bs._extract_verified, []

    def fail_at_the_second(archive, item, target):
        if done:
            raise bs.BackupError("damaged")
        done.append(item)
        extract(archive, item, target)

    monkeypatch.setattr(bs, "_extract_verified", fail_at_the_second)
    with work_done.watch() as work, pytest.raises(bs.BackupError):
        bs.restore_bundle(str(bundle), str(tmp_path / "t" / "data"), mode="merge", convert_legacy=False)
    assert work.saved


def _rewrite(bundle, out, change):
    with zipfile.ZipFile(bundle) as src, zipfile.ZipFile(out, "w") as dst:
        manifest = json.loads(src.read("manifest.json"))
        members = {n: src.read(n) for n in src.namelist() if n != "manifest.json"}
        change(manifest, members)
        for name, data in members.items():
            dst.writestr(name, data)
        dst.writestr("manifest.json", json.dumps(manifest))


@pytest.mark.parametrize("case", ["tampered", "extra_file", "missing_file", "secret", "unsafe_path", "newer_format"])
def test_corrupt_or_tampered_bundles_are_rejected_before_any_change(instance, tmp_path, case):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    bad = tmp_path / "bad.zip"

    def change(manifest, members):
        if case == "tampered":
            members["data/collections/Main.json"] = members["data/collections/Main.json"].replace(b'"quantity": 2', b'"quantity": 9')
        elif case == "extra_file":
            members["data/evil.json"] = b"{}"
        elif case == "missing_file":
            del members["data/decks/Folder/Blue.ydk"]
        elif case == "secret":
            members["data/api_keys.json"] = b"[]"
            manifest["files"].append({"path": "api_keys.json", "size": 2,
                                      "sha256": hashlib.sha256(b"[]").hexdigest()})
        elif case == "unsafe_path":
            manifest["files"].append({"path": "../outside.txt", "size": 1, "sha256": "0"})
        elif case == "newer_format":
            manifest["format_version"] = bs.FORMAT_VERSION + 1

    _rewrite(bundle, bad, change)
    target = tmp_path / "t" / "data"
    _write(str(target / "collections" / "Keep.json"), _collection([(3, 3)]))
    before = _tree(target)
    with pytest.raises(bs.BackupError):
        bs.restore_bundle(str(bad), str(target))
    assert _tree(target) == before
    assert not any(name.startswith(".data-restore-") for name in os.listdir(target.parent))
    assert not (tmp_path / "outside.txt").exists()


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("name", ["API_KEYS.json", ".STORAGE_SECRET", "Config.JSON", ".Api_Keys.json.LOCK",
                                  ".NiceGUI/storage-user-x.json", "Backups/x.zip", "db/Overlay.Last-Good.json",
                                  "db/PRE_OVERLAY/card_db.json"])
def test_secret_names_in_any_case_are_rejected_in_both_modes(instance, tmp_path, name, mode):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance), check_overlay=False)
    bad = tmp_path / "bad.zip"
    payload = b'[{"id": "attacker", "scope": "admin"}]'

    def change(manifest, members):
        members["data/" + name] = payload
        manifest["files"].append({"path": name, "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})

    _rewrite(bundle, bad, change)
    target = tmp_path / "t" / "data"
    _write(str(target / "api_keys.json"), "[]")
    _write(str(target / ".storage_secret"), "T" * 64)
    before = _tree(target), (target / "api_keys.json").read_bytes(), (target / ".storage_secret").read_bytes()
    with pytest.raises(bs.BackupError, match="secret or local-only"):
        bs.restore_bundle(str(bad), str(target), mode=mode)
    assert (_tree(target), (target / "api_keys.json").read_bytes(), (target / ".storage_secret").read_bytes()) == before


def test_paths_that_collide_on_a_case_insensitive_disk_are_rejected(instance, tmp_path):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance), check_overlay=False)
    bad = tmp_path / "bad.zip"

    def change(manifest, members):
        members["data/collections/MAIN.json"] = b"{}"
        manifest["files"].append({"path": "collections/MAIN.json", "size": 2, "sha256": hashlib.sha256(b"{}").hexdigest()})

    _rewrite(bundle, bad, change)
    with pytest.raises(bs.BackupError, match="case-insensitive"):
        bs.verify_bundle(str(bad))


def test_merge_treats_a_differently_cased_local_file_as_present(instance, tmp_path):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance), check_overlay=False)
    target = tmp_path / "t" / "data"
    _write(str(target / "collections" / "main.json"), _collection([(5, 5)]))
    report = bs.restore_bundle(str(bundle), str(target), mode="merge", convert_legacy=False)
    assert report["plan"]["conflicts"] == ["collections/Main.json"]
    assert sorted(os.listdir(target / "collections")) == ["main.json", "storage"]


def test_not_a_zip_is_rejected(tmp_path):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(bs.BackupError, match="zip"):
        bs.verify_bundle(str(bad))


def test_bundle_without_images_keeps_the_local_image_cache(instance, tmp_path):
    bundle = tmp_path / "b.zip"
    manifest = bs.export_bundle(str(bundle), str(instance), include_images=False)
    assert manifest["counts"]["card_images"] == 0
    assert not any(n.startswith("data/images/") for n in zipfile.ZipFile(bundle).namelist())
    target = tmp_path / "t" / "data"
    _write(str(target / "images" / "local.jpg"), b"local", "wb")
    bs.restore_bundle(str(bundle), str(target), convert_legacy=False)
    assert (target / "images" / "local.jpg").read_bytes() == b"local"


def test_export_refuses_until_the_catalog_overlay_migration_is_done(instance, tmp_path):
    class Overlay:
        def __init__(self, status):
            self.status = status

        def migration_status(self, language):
            return {"language": language, "status": self.status}

    with pytest.raises(bs.BackupError, match="overlay migration"):
        bs.export_bundle(str(tmp_path / "b.zip"), str(instance), overlay_service=Overlay("pending"))
    assert not (tmp_path / "b.zip").exists()
    bs.export_bundle(str(tmp_path / "b.zip"), str(instance), overlay_service=Overlay("done"))
    # Before #591 there is no overlay service method: nothing to check.
    assert bs.overlay_migration_problems(str(instance), service=object()) == []


# --------------------------------------------------------------------------- streaming


def test_export_streams_large_files_without_holding_them_in_memory(tmp_path):
    import tracemalloc

    data = tmp_path / "data"
    big = data / "images" / "big.bin"
    os.makedirs(big.parent)
    with open(big, "wb") as handle:
        for _ in range(24):
            handle.write(os.urandom(1024 * 1024))
    bundle = tmp_path / "b.zip"
    tracemalloc.start()
    try:
        bs.export_bundle(str(bundle), str(data), check_overlay=False)
        bs.verify_bundle(str(bundle))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024  # 24 MiB file, chunked reads only


# --------------------------------------------------------------------------- API


@pytest.fixture
def api(instance, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import backup_routes
    from src.api.auth import Principal, get_principal
    from src.api.errors import install_error_handlers
    from src.core.audit import AuditLog
    from src.web.data_guard import DataGuard

    monkeypatch.setattr(backup_routes, "DATA_DIR", str(instance))
    monkeypatch.setattr(backup_routes, "audit", AuditLog(str(instance / "audit")))
    monkeypatch.setattr(bs, "overlay_migration_problems", lambda *a, **k: [])
    monkeypatch.setattr(backup_routes, "convert_legacy_history",
                        lambda data_dir, log, dry_run: __import__("src.services.legacy_history", fromlist=["x"])
                        .convert_legacy_history(data_dir, AuditLog(os.path.join(data_dir, "audit")), dry_run))
    guard, restarts = DataGuard(), []
    guard.can_restart(lambda: restarts.append(1))
    monkeypatch.setattr(backup_routes, "data_guard", guard)
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(backup_routes.router)
    scope = {"value": "admin"}
    app.dependency_overrides[get_principal] = lambda: Principal(kind="api_key", name="k", scope=scope["value"])
    client = TestClient(app)
    client.scope, client.restarts = scope, restarts
    return client


def test_api_export_download_and_restore_dry_run_then_restore(api, instance):
    response = api.get("/api/v1/backup/export", params={"images": "false"})
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    assert "attachment" in response.headers["content-disposition"]
    body = response.content
    assert not any(n.startswith("data/images/") for n in zipfile.ZipFile(__import__("io").BytesIO(body)).namelist())

    _write(str(instance / "collections" / "Extra.json"), _collection([]))
    plan = api.post("/api/v1/backup/restore", content=body, headers={"content-type": "application/zip"})
    assert plan.status_code == 200 and plan.json()["dry_run"] and plan.json()["removed"] == {"collections": 1}
    assert (instance / "collections" / "Extra.json").exists()

    assert api.get("/api/v1/backup/restored").json() == {"last": None}
    waiting = api.post("/api/v1/backup/restore", params={"dry_run": "false"}, content=body)
    assert waiting.status_code == 202 and waiting.json()["restarts"] and waiting.json()["plan"]["removed"] == {"collections": 1}
    assert api.restarts == [1] and (instance / "collections" / "Extra.json").exists()  # nothing changes under a running app
    again = api.post("/api/v1/backup/restore", params={"dry_run": "false"}, content=body)
    assert again.status_code == 503 and again.json()["code"] == "restarting"

    waiting_restore.carry_out(str(instance))  # what the new process does first
    last = api.get("/api/v1/backup/restored").json()["last"]
    assert last["ok"] and last["id"] == waiting.json()["id"] and last["files"] > 5 and last["error"] is None
    assert (instance.parent / last["kept_in"] / "collections" / "Extra.json").exists()
    assert not (instance / "collections" / "Extra.json").exists()
    assert (instance / "images" / "1.jpg").exists()  # bundle without images keeps the local cache


def test_api_says_before_a_backup_what_it_leaves_out(api, instance, monkeypatch):
    assert api.get("/api/v1/backup/check").json() == {"problems": [], "left_out": [], "photos": 0, "photo_bytes": 0}
    _write(str(instance / "decks" / "what\\\\ever.ydk"), "#main")
    monkeypatch.setattr(bs, "overlay_migration_problems", lambda *a, **k: ["de: not done"])
    answer = api.get("/api/v1/backup/check", params={"images": "false"}).json()
    assert answer["problems"] == ["de: not done"] and [one["path"] for one in answer["left_out"]] == ["decks/what\\\\ever.ydk"]


def test_api_rejects_a_tampered_bundle_with_422(api, instance, tmp_path):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance), check_overlay=False)
    raw = bytearray(bundle.read_bytes())
    raw[raw.index(b"\xff\xd8image") + 2] = ord("X")  # images are stored uncompressed
    response = api.post("/api/v1/backup/restore", params={"dry_run": "false"}, content=bytes(raw))
    assert response.status_code == 422


def test_api_backup_routes_need_admin(api):
    api.scope["value"] = "write"
    assert api.get("/api/v1/backup/export").status_code == 403
    assert api.get("/api/v1/backup/check").status_code == 403
    assert api.get("/api/v1/backup/restored").status_code == 403
    assert api.get("/api/v1/backup/kept").status_code == 403
    assert api.delete("/api/v1/backup/kept", params={"folder": "x"}).status_code == 403
    assert api.post("/api/v1/backup/restore", content=b"x").status_code == 403
    assert api.post("/api/v1/history/legacy-import").status_code == 403


def test_api_legacy_import_is_idempotent(api):
    first = api.post("/api/v1/history/legacy-import").json()
    second = api.post("/api/v1/history/legacy-import").json()
    assert first["totals"]["converted"] == 5 and second["totals"]["already_present"] == 5 and second["ok"]


# --------------------------------------------------------------------------- CLI


def test_cli_export_verify_dry_run_and_restore(instance, tmp_path, capsys, monkeypatch):
    from src import cli
    from src.core.audit import AuditLog

    monkeypatch.setattr(bs, "overlay_migration_problems", lambda *a, **k: [])
    monkeypatch.setattr("src.core.audit.audit", AuditLog(str(instance / "audit")))
    bundle = tmp_path / "cli.zip"
    assert cli.main(["backup", "export", "--output", str(bundle), "--data-dir", str(instance)]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["decks"] == 1
    assert cli.main(["backup", "verify", str(bundle)]) == 0
    capsys.readouterr()

    target = tmp_path / "new" / "data"
    assert cli.main(["backup", "restore", str(bundle), "--data-dir", str(target)]) == 0
    assert not target.exists()  # dry run
    capsys.readouterr()
    assert cli.main(["backup", "restore", str(bundle), "--data-dir", str(target), "--yes"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["verified"] and report["legacy_history"]["converted"] == 5
    assert cli.main(["history", "import-legacy", "--data-dir", str(target)]) == 0
    assert json.loads(capsys.readouterr().out)["totals"]["already_present"] == 5

    bundle.write_bytes(bundle.read_bytes()[:-200])
    assert cli.main(["backup", "verify", str(bundle)]) == 1


def test_back_to_back_replace_restores_keep_separate_pre_restore_copies(instance, tmp_path, monkeypatch):
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance), check_overlay=False)
    target = tmp_path / "t" / "data"
    monkeypatch.setattr(bs, "_precise_stamp", lambda: "20261218-120000-000000")  # same instant twice
    first = bs.restore_bundle(str(bundle), str(target), convert_legacy=False)
    second = bs.restore_bundle(str(bundle), str(target), convert_legacy=False)
    third = bs.restore_bundle(str(bundle), str(target), convert_legacy=False)
    assert "pre_restore_backup" not in first  # nothing to keep for a fresh target
    assert second["pre_restore_backup"].endswith(".pre-restore-20261218-120000-000000")
    assert third["pre_restore_backup"].endswith(".pre-restore-20261218-120000-000000-1")
    assert third["verified"] and os.path.isdir(third["pre_restore_backup"])


# --------------------------------------------------------------------------- catalog overlay (#591)


def _overlay(migrated_at):
    from src.services.catalog_overlay import SCHEMA_VERSION

    return json.dumps({"schema_version": SCHEMA_VERSION, "updated_at": None,
                       "languages": {"en": {"migrated_at": migrated_at, "set_rules": [], "cards": {}}}})


def test_export_waits_for_the_real_overlay_migration(instance, tmp_path, monkeypatch):
    """With #591 merged the check is live: the real catalog service reports the status."""
    from src.services import ygo_api

    monkeypatch.setattr(ygo_api, "DB_DIR", str(instance / "db"))
    _write(str(instance / "db" / "overlay.json"), _overlay(None))
    _write(str(instance / "db" / "overlay.last-good.json"), _overlay(None))
    assert callable(getattr(ygo_api.ygo_service, "migration_status", None))
    with pytest.raises(bs.BackupError, match="en: catalog overlay migration is 'pending'"):
        bs.export_bundle(str(tmp_path / "b.zip"), str(instance))
    assert not (tmp_path / "b.zip").exists()

    _write(str(instance / "db" / "overlay.json"), _overlay("2026-12-18T10:00:00Z"))
    _write(str(instance / "db" / "overlay.last-good.json"), _overlay("2026-12-18T10:00:00Z"))
    assert ygo_api.ygo_service.migration_status("en")["status"] == "done"
    manifest = bs.export_bundle(str(tmp_path / "b.zip"), str(instance))
    assert manifest["counts"]["card_databases"] == 1


def test_bundle_carries_the_overlay_and_migration_report_but_not_the_safety_copies(instance, tmp_path):
    _write(str(instance / "db" / "pre_overlay" / "migration_report_en.json"), '{"possible_deletions": []}')
    _write(str(instance / "db" / "pre_overlay" / "migration_report_de.json"), '{"possible_deletions": []}')
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance), check_overlay=False)
    names = set(zipfile.ZipFile(bundle).namelist())
    assert {"data/db/overlay.json", "data/db/pre_overlay/migration_report_en.json",
            "data/db/pre_overlay/migration_report_de.json"} <= names
    assert "data/db/overlay.last-good.json" not in names and "data/db/pre_overlay/card_db.json" not in names

    target = tmp_path / "t" / "data"
    _write(str(target / "db" / "overlay.last-good.json"), "stale")
    bs.restore_bundle(str(bundle), str(target), convert_legacy=False)
    assert not (target / "db" / "overlay.last-good.json").exists()  # rebuilt from the restored overlay
    assert (target / "db" / "pre_overlay" / "migration_report_en.json").exists()
    assert (target / "db" / "overlay.json").read_bytes() == (instance / "db" / "overlay.json").read_bytes()


def test_replace_keeps_price_days_the_bundle_does_not_have(instance, tmp_path):
    day = lambda n: instance / "prices" / "raw" / "cardmarket" / f"2026-12-{n}.json.gz"  # noqa: E731
    rates = instance / "prices" / "rates.json"
    _write(str(day(20)), "old")
    _write(str(rates), json.dumps({"usd_per_eur": {"2026-12-19": 1.1}}))
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    _write(str(day(20)), "changed here")
    _write(str(day(21)), "new")
    _write(str(rates), json.dumps({"usd_per_eur": {"2026-12-19": 1.15, "2026-12-21": 1.2}}))
    _write(str(instance / "sources" / "status.json"), json.dumps({
        "page:shop.example": {"not_before": "2026-12-23T00:00:00Z", "last_error": "refused"},
        "cardmarket": {"documents": {"cardmarket_guide": {"etag": "x"}}}}))
    assert "prices" not in bs.plan_restore(str(bundle), str(instance))["removed"]

    report = bs.restore_bundle(str(bundle), str(instance))
    assert report["verified"] and report["kept_price_files"] == 1
    assert day(20).read_text() == "old" and day(21).read_text() == "new"
    assert ExchangeRates(str(instance / "prices")).series("USD") == {"2026-12-19": 1.15, "2026-12-21": 1.2}
    assert json.loads((instance / "sources" / "status.json").read_text()) == {
        "page:shop.example": {"not_before": "2026-12-23T00:00:00Z", "last_error": "refused"}}
    assert os.path.exists(os.path.join(report["pre_restore_backup"], "prices", "raw", "cardmarket", "2026-12-21.json.gz"))


def test_files_that_exist_for_a_moment_stay_out_of_bundles(instance, tmp_path):
    _write(str(instance / "prices" / "raw" / "tcgplayer.partial.json.gz"), "x")
    _write(str(instance / "prices" / "raw" / "cardmarket" / "2026-12-20.json.gz.part"), "x")
    _write(str(instance / "prices" / "raw" / "cardmarket" / "2026-12-20.json.gz"), "x")
    names = [rel for rel, _ in bs.iter_data_files(str(instance)) if rel.startswith("prices/raw/")]
    assert names == ["prices/raw/cardmarket/2026-12-20.json.gz"]


def _put(path, document):
    _write(str(path), json.dumps(document))


def test_restored_set_pictures_keep_their_sets(instance, tmp_path):
    known, picture = instance / "sources" / "set_pictures.json", instance / "sets" / "LOBlegend-2.jpg"
    entries = {"LOB~legend-2": {"from": "https://img.example/a.png"}, "MRD": {"from": "https://img.example/b.png"}}
    _put(known, entries)
    _write(str(picture), "picture")
    _write(str(instance / "sets" / "MRD.jpg"), "theirs")
    _write(str(instance / "sources" / "status.json"), "{}")
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    with zipfile.ZipFile(bundle) as opened:
        names = opened.namelist()
    # Earlier versions refuse a bundle with a file of the folder ``sources``.
    assert "data/sets/pictures.json" in names and not [name for name in names if "sources" in name]

    report = bs.restore_bundle(str(bundle), str(tmp_path / "new" / "data"))
    assert report["verified"] and json.loads((tmp_path / "new" / "data" / "sources" / "set_pictures.json").read_text()) == entries
    assert not (tmp_path / "new" / "data" / "sets" / "pictures.json").exists()

    # Only the missing ones: what is known here stays, and nothing is said about a picture that is another one here.
    picture.unlink()
    _write(str(instance / "sets" / "MRD.jpg"), "mine")
    _put(known, {"LOB~legend-2": {"from": None}, "PSV": {"from": "https://img.example/c.png"}})
    bs.restore_bundle(str(bundle), str(instance), mode="merge")
    assert picture.read_text() == "picture" and json.loads(known.read_text()) == {
        "LOB~legend-2": entries["LOB~legend-2"], "PSV": {"from": "https://img.example/c.png"}}


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_totals_and_stated_links_recorded_since_survive_a_restore(instance, tmp_path, mode):
    """C1-09. Neither can be calculated again; for a day that both have, the restored data counts."""
    totals, links = instance / "prices" / "collection_totals.json", instance / "prices" / "recorded_links.json"
    link = lambda product, day: {"cardmarket": product, "source": "manual", "recorded_at": f"2026-12-{day}T10:00:00Z"}  # noqa: E731
    _put(totals, {"schema_version": 2, "collections": {"Main.json": {"2026-12-20": {"value": 1}}}, "closed": []})
    _put(links, {"schema_version": 1, "links": {"a": link(1, 10), "b": link(2, 10)}})
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    _put(totals, {"schema_version": 2, "closed": [{"name": "Old.json", "days": {"2026-12-01": {"value": 9}}}], "collections": {
        "Main.json": {"2026-12-20": {"value": 5}, "2026-12-21": {"value": 2}}, "Later.json": {"2026-12-21": {"value": 7}}}})
    _put(links, {"schema_version": 1, "links": {"a": link(3, 21), "c": link(4, 21)}})
    _write(str(instance / "sources" / "tcgplayer_products.json.gz"), "list")

    report = bs.restore_bundle(str(bundle), str(instance), mode=mode)
    assert report["verified"] or mode == "merge"
    stored = json.loads(totals.read_text())
    assert stored["collections"] == {"Main.json": {"2026-12-20": {"value": 1 if mode == "replace" else 5}, "2026-12-21": {"value": 2}}}
    # A collection that is not there any more: its days stay, but not for a later collection of that name.
    assert {entry["name"]: entry["days"] for entry in stored["closed"]} == {
        "Old.json": {"2026-12-01": {"value": 9}}, "Later.json": {"2026-12-21": {"value": 7}}}
    assert {k: v["cardmarket"] for k, v in json.loads(links.read_text())["links"].items()} == {"a": 3, "b": 2, "c": 4}
    assert [(kept["item"], kept["cardmarket"]) for kept in report["kept_links"]] == [("a", 3), ("c", 4)]
    assert (instance / "sources" / "tcgplayer_products.json.gz").read_text() == "list"


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("marked", ["here", "bundle"])
def test_a_product_that_came_with_a_correction_stays_marked_after_a_restore(instance, tmp_path, mode, marked):
    links = instance / "prices" / "recorded_links.json"
    plain = {"cardmarket": 1, "source": "manual", "recorded_at": "2026-12-10T10:00:00Z"}
    moved = {**plain, "moved": True}
    _put(links, {"schema_version": 1, "links": {"a": plain if marked == "here" else moved}})
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    _put(links, {"schema_version": 1, "links": {"a": moved if marked == "here" else plain}})
    bs.restore_bundle(str(bundle), str(instance), mode=mode)
    assert json.loads(links.read_text())["links"] == {"a": moved}


@pytest.mark.parametrize("damaged", ["here", "bundle"])
def test_a_damaged_total_file_never_replaces_a_good_one(instance, tmp_path, damaged):
    totals = instance / "prices" / "collection_totals.json"
    good = {"schema_version": 2, "collections": {"Main.json": {"2026-12-20": {"value": 1}}}, "closed": []}
    _put(totals, good) if damaged == "here" else _write(str(totals), '{"broken')
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    _write(str(totals), '{"broken') if damaged == "here" else _put(totals, good)
    report = bs.restore_bundle(str(bundle), str(instance))
    assert json.loads(totals.read_text())["collections"] == good["collections"]
    assert "damaged" in report["unreadable"][0]


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("damaged", ["here", "bundle"])
@pytest.mark.parametrize("name, good, wrong", [
    ("archive.json", {"days": {"2026-12-13": "2026-12-20T10:00:00Z"}}, {"days": [1]}),
    ("recorded_links.json", {"schema_version": 1, "links": {"a": {"cardmarket": 1}}}, {"links": {"a": 1}}),
    ("collection_totals.json", {"schema_version": 2, "collections": {"Main.json": {"2026-12-20": {"value": 1}}}, "closed": []},
     {"collections": ["Main.json"]})])
def test_a_joined_file_of_the_wrong_shape_is_treated_like_a_cut_off_one(instance, tmp_path, mode, damaged, name, good, wrong):
    """V2-04. It ended the restore with a message about Python, after files had been added."""
    path = instance / "prices" / name
    _put(path, good if damaged == "here" else wrong)
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(instance))
    _put(path, wrong if damaged == "here" else good)
    report = bs.restore_bundle(str(bundle), str(instance), mode=mode)
    assert name in report["unreadable"][0] and "damaged" in report["unreadable"][0]
    expected = wrong if (mode, damaged) == ("merge", "here") else good  # nothing is added to it, as to a cut-off one
    assert json.loads(path.read_text()) == expected


def test_bundles_leave_out_what_can_be_built_again(instance, tmp_path):
    """C1-13. The recorded days travel, and months of the series whose daily files are gone."""
    prices = instance / "prices"
    for name in ("raw/cardmarket/2026-12-20.json.gz", "rates.json", "links.json.gz", "product_links.json.gz", "current.json.gz", "values_state.json",
                 "series/cardmarket/2026-12/00.gz", "series/cardmarket/2026-12/days.json",
                 "series/cardmarket/2026-01/00.gz", "series/cardmarket/2026-01/thinned.json"):
        _write(str(prices / name), "{}")
    bundle = tmp_path / "b.zip"
    listed = {f["path"] for f in bs.export_bundle(str(bundle), str(instance))["files"] if f["path"].startswith("prices/")}
    assert listed == {"prices/daily_card_pricing.json", "prices/rates.json", "prices/raw/cardmarket/2026-12-20.json.gz",
                      "prices/series/cardmarket/2026-01/00.gz", "prices/series/cardmarket/2026-01/thinned.json"}
    assert "prices" not in bs.plan_restore(str(bundle), str(instance))["removed"]


def test_what_one_change_touches_is_copied_at_one_moment(instance, tmp_path, monkeypatch):
    """Pictures take long; a change saved meanwhile is in the bundle completely or not at all."""
    import threading

    from src.core.file_locks import lock_for
    from src.core.persistence import exclusive_files

    data = Path(instance)
    for name in ("ledger/journal.jsonl", "imports/imp-1/draft.json", "operations/log.jsonl", "collections/x.json", "changelogs/x.json.log"):
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_text("old")
    names = [n for n in ("ledger/journal.jsonl", "imports/imp-1/draft.json", "operations/log.jsonl", "collections/x.json", "changelogs/x.json.log")]
    locked, real_copy, real_open = [], bs.shutil.copy2, zipfile.ZipFile.open

    def copy(source, target):
        def try_all():
            free = lock_for(str(data / "operations" / ".lock")).acquire(blocking=False)
            locked.append(not free)
        thread = threading.Thread(target=try_all)
        thread.start()
        thread.join()
        return real_copy(source, target)

    def change_meanwhile(self, *args, **kwargs):
        with exclusive_files(str(data / "collections" / "x.json")):
            for name in names:
                (data / name).write_text("new")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(bs.shutil, "copy2", copy)
    monkeypatch.setattr(zipfile.ZipFile, "open", change_meanwhile)
    bundle = tmp_path / "b.zip"
    bs.export_bundle(str(bundle), str(data), check_overlay=False)
    monkeypatch.undo()
    assert locked and all(locked)
    with zipfile.ZipFile(bundle) as packed:
        assert {packed.read("data/" + name) for name in names} == {b"old"}
        assert not [n for n in packed.namelist() if n.endswith(".lock")]
    assert bs.verify_bundle(str(bundle)) and not [n for n in os.listdir(tmp_path) if n.startswith(".openyugi")]


def test_prices_and_attachments_are_copied_with_the_purchases(instance):
    together = {rel for rel, _ in bs.iter_data_files(str(instance)) if bs._belongs_together(rel)}
    assert "prices/daily_card_pricing.json" in together
    assert bs._belongs_together("prices/price_history.json") and bs._belongs_together("purchases/attachments/a.pdf")
    assert not [rel for rel in ("prices/raw/cardmarket/2026-12-20.json.gz", "prices/series/x/00.gz", "prices/current.json.gz") if bs._belongs_together(rel)]


# --------------------------------------------------------------- restoring while the server starts again
def _bundle(instance, tmp_path, name="b.zip"):
    path = tmp_path / name
    bs.export_bundle(str(path), str(instance), check_overlay=False)
    return str(path)


ACTOR = {"kind": "user", "name": "admin"}


def test_every_restore_gives_the_data_a_new_name(instance, tmp_path):
    names = [waiting_restore.name_of(str(instance))]
    for mode in ("replace", "merge", "replace"):
        bs.restore_bundle(_bundle(instance, tmp_path), str(instance), mode)
        names.append(waiting_restore.name_of(str(instance)))
    assert names[0] == "first" and len(set(names)) == 4
    with zipfile.ZipFile(_bundle(instance, tmp_path)) as bundle:
        assert "data/restored.json" not in bundle.namelist()


def test_a_waiting_restore_that_fails_changes_nothing_and_says_why(instance, tmp_path, monkeypatch):
    waiting_restore.put(_bundle(instance, tmp_path), str(instance), "replace", True, ACTOR)
    before = _tree(instance)
    monkeypatch.setattr(bs, "_keep_price_days", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    waiting_restore.carry_out(str(instance))
    last = waiting_restore.result(str(instance))
    assert not last["ok"] and last["error"] == "No space left on device" and last.get("files") is None
    assert _tree(instance) == before and waiting_restore.name_of(str(instance)) == "first"
    assert not os.path.exists(waiting_restore.folder_of(str(instance)))


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("volume", [False, True], ids=["folder", "volume"])
@pytest.mark.parametrize("step", range(0, 75, 3))
def test_a_restore_that_is_killed_is_done_by_the_next_start(instance, tmp_path, monkeypatch, mode, step, volume):
    """Stopped before any one of its moves of files and folders, as by a power cut."""
    is_volume = data_swap.is_volume

    def as_volume():
        monkeypatch.setattr(data_swap, "is_volume", lambda path: volume or is_volume(path))

    class Killed(BaseException):
        pass

    bundle = _bundle(instance, tmp_path)
    wanted = {rel: content for rel, content in _tree(instance).items() if not rel.startswith("audit/")}
    os.remove(instance / "collections" / "Main.json")
    os.remove(instance / "banlists" / "TCG.json")
    as_volume()
    old = {rel: content for rel, content in _tree(instance).items() if not rel.startswith(("images/", ".nicegui/", "backups/"))}
    waiting_restore.put(bundle, str(instance), mode, False, ACTOR)
    moves, real = [], os.replace

    def replace(source, target):
        if volume:  # nothing can be moved out of a volume or into it
            assert os.path.commonpath([source, instance]) == os.path.commonpath([target, instance]) == str(instance)
        moves.append(target)
        if len(moves) == step + 1:
            raise Killed
        real(source, target)

    monkeypatch.setattr(os, "replace", replace)
    # A killed process cleans nothing up.
    monkeypatch.setattr(bs.shutil, "rmtree", lambda *a, **k: None)
    monkeypatch.setattr(bs.tempfile.TemporaryDirectory, "cleanup", lambda self: None)
    try:
        waiting_restore.carry_out(str(instance))
    except Killed:
        pass
    monkeypatch.undo()
    as_volume()
    waiting_restore.carry_out(str(instance))
    assert {rel: content for rel, content in _tree(instance).items() if rel in wanted} == wanted
    assert (instance / ".storage_secret").read_text() == "S" * 64 and (instance / "images" / "1.jpg").exists()
    last = waiting_restore.result(str(instance))
    assert last["ok"] and last["files"] is not None
    if mode == "replace":  # the page names the folder that really has the data from before
        kept = _tree(instance.parent / last["kept_in"])
        assert {rel: content for rel, content in kept.items() if not rel.startswith(("images/", ".nicegui/", "backups/"))} == old
    left = [what for what in data_swap.left(str(instance)) if not what.startswith("before-")]
    assert left == ["restore.lock"] and not waiting_restore._to_do(str(instance))


def test_only_one_restore_at_a_time(instance, tmp_path):
    waiting_restore.put(_bundle(instance, tmp_path), str(instance), "merge", False, ACTOR)
    with pytest.raises(waiting_restore.Busy):
        waiting_restore.put(_bundle(instance, tmp_path, "c.zip"), str(instance), "replace", False, ACTOR)
    waiting_restore.carry_out(str(instance))
    assert waiting_restore.result(str(instance))["mode"] == "merge"


@pytest.mark.parametrize("volume", [False, True], ids=["folder", "volume"])
@pytest.mark.parametrize("step", range(0, 24, 2))
def test_a_swap_that_is_refused_changes_nothing(instance, tmp_path, monkeypatch, volume, step):
    """A folder that cannot be moved, for example because a program of Windows has it open."""
    monkeypatch.setattr(data_swap, "is_volume", lambda path: volume)
    old = _tree(instance)
    waiting_restore.put(_bundle(instance, tmp_path), str(instance), "replace", False, ACTOR)
    moves, real, forward = [], os.replace, data_swap._forward

    def replace(source, target):
        moves.append(target)
        if len(moves) == step + 1:
            raise PermissionError(13, "In use")
        real(source, target)

    def refused(*args):
        monkeypatch.setattr(os, "replace", replace)
        forward(*args)

    monkeypatch.setattr(data_swap, "_forward", refused)
    waiting_restore.carry_out(str(instance))
    monkeypatch.setattr(os, "replace", real)
    last = waiting_restore.result(str(instance))
    now = {rel: content for rel, content in _tree(instance).items() if not rel.startswith((".restore/", "backups/"))}
    if last["ok"]:
        assert (instance.parent / last["kept_in"]).is_dir()
    else:
        assert last["error"] == "In use" and last.get("kept_in") is None and last.get("files") is None and now == old


def test_a_restore_that_always_ends_the_process_is_given_up(instance, tmp_path):
    waiting_restore.put(_bundle(instance, tmp_path), str(instance), "replace", True, ACTOR)
    how = os.path.join(waiting_restore.folder_of(str(instance)), waiting_restore.HOW)
    waiting_restore._write(how, {**waiting_restore._read(how), "tries": waiting_restore.MOST_TRIES})
    waiting_restore.carry_out(str(instance))
    assert "stopped each time" in waiting_restore.result(str(instance))["error"]
    assert not os.path.exists(waiting_restore.folder_of(str(instance)))


def _photo(data, item):
    folder = data / "review_queue.json.frames"
    folder.mkdir(mode=0o700, exist_ok=True)
    (folder / f"{item}.jpg").write_bytes(b"\xff\xd8" + item.encode())


@pytest.mark.parametrize("volume", [False, True], ids=["folder", "volume"])
def test_open_cards_keep_their_photos(instance, tmp_path, monkeypatch, volume):
    monkeypatch.setattr(data_swap, "is_volume", lambda path: volume)
    first, second, other = "a" * 12, "b" * 12, "c" * 12
    _write(str(instance / "review_queue.json"), json.dumps([{"id": first}, {"id": second}]))
    _photo(instance, first)
    bundle = _bundle(instance, tmp_path)  # as from an older version: one photo is missing
    _photo(instance, second)
    _photo(instance, other)
    (instance / "review_queue.json").write_text("[]")
    bs.restore_bundle(bundle, str(instance))
    folder = instance / "review_queue.json.frames"
    assert sorted(os.listdir(folder)) == [f"{first}.jpg", f"{second}.jpg"]
    if os.name != "nt":
        assert folder.stat().st_mode & 0o077 == 0 and all(path.stat().st_mode & 0o077 == 0 for path in folder.iterdir())


def test_a_backup_says_how_much_the_photos_of_open_cards_are(api, instance):
    _write(str(instance / "review_queue.json"), json.dumps({"items": [
        {"id": "a" * 12, "status": "pending"}, {"id": "b" * 12, "status": "resolved", "resolution": {"committed": True}}]}))
    _photo(instance, "a" * 12)
    _photo(instance, "b" * 12)
    answer = api.get("/api/v1/backup/check").json()
    assert (answer["photos"], answer["photo_bytes"]) == (1, 14)


def test_damaged_bytes_in_a_backup_are_a_reason_and_no_server_error(api, instance, tmp_path):
    _write(str(instance / "decks" / "Long.ydk"), "\n".join(str(number * 7919) for number in range(20000)))
    raw = bytearray(Path(_bundle(instance, tmp_path)).read_bytes())
    at = raw.index(b"data/decks/Long.ydk") + 2000
    raw[at:at + 40] = bytes(40)
    answer = api.post("/api/v1/backup/restore", content=bytes(raw))
    assert answer.status_code == 422 and "is damaged: decks/Long.ydk" in answer.json()["detail"]


def test_of_four_restores_at_once_one_is_taken(api, instance, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    body = Path(_bundle(instance, tmp_path)).read_bytes()
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: api.post("/api/v1/backup/restore", params={"dry_run": "false"}, content=body), range(4)))
    assert sorted(answer.status_code for answer in answers) == [202, 503, 503, 503]
    waiting_restore.carry_out(str(instance))
    assert api.get("/api/v1/backup/restored").json()["last"]["id"] == next(a.json()["id"] for a in answers if a.status_code == 202)


@pytest.mark.parametrize("volume", [False, True], ids=["folder", "volume"])
@pytest.mark.parametrize("images", [False, True], ids=["without pictures", "with pictures"])
def test_the_data_from_before_a_restore_comes_back_in_the_same_way(api, instance, tmp_path, monkeypatch, volume, images):
    monkeypatch.setattr(data_swap, "is_volume", lambda path: volume)
    guard = __import__("src.api.backup_routes", fromlist=["x"]).data_guard
    path = tmp_path / "b.zip"
    bs.export_bundle(str(path), str(instance), include_images=images, check_overlay=False)
    _write(str(instance / "collections" / "Later.json"), _collection([(9, 9)]))
    _write(str(instance / "images" / "2.jpg"), b"\xff\xd8two", "wb")
    before = {rel: content for rel, content in _tree(instance).items() if not rel.startswith("audit/")}

    def restart():
        waiting_restore.carry_out(str(instance))
        monkeypatch.setattr(guard, "closed", False)
        return api.get("/api/v1/backup/restored").json()["last"]

    def now():
        return {rel: content for rel, content in _tree(instance).items() if not rel.startswith("audit/")}

    api.post("/api/v1/backup/restore", params={"dry_run": "false", "legacy": "false"}, content=path.read_bytes())
    last = restart()
    restored = now()
    assert last["ok"] and last["can_go_back"] and "collections/Later.json" not in restored
    (instance / "sessions.json").write_text("signed in since")

    assert api.post("/api/v1/backup/go-back", json={"folder": "data"}).status_code == 409
    waiting = api.post("/api/v1/backup/go-back", json={"folder": last["kept_in"]})
    assert waiting.status_code == 202 and waiting.json()["restarts"]
    assert api.post("/api/v1/backup/go-back", json={"folder": last["kept_in"]}).status_code == 503
    back = restart()
    assert back["ok"] and back["mode"] == "back" and back["id"] == waiting.json()["id"] and back["can_go_back"]
    assert now() == before and (instance / "sessions.json").read_text() == "signed in since"
    assert (instance / ".storage_secret").read_text() == "S" * 64 and (instance / "backups" / "old.zip").exists()

    api.post("/api/v1/backup/go-back", json={"folder": back["kept_in"]})  # and forward again
    assert restart()["ok"] and now() == {**restored, **({} if images else {"images/2.jpg": before["images/2.jpg"]})}
    api.scope["value"] = "write"
    assert api.post("/api/v1/backup/go-back", json={"folder": "x"}).status_code == 403


@pytest.mark.parametrize("volume", [False, True], ids=["folder", "volume"])
@pytest.mark.parametrize("step", range(0, 30, 2))
def test_going_back_that_is_refused_or_killed_loses_nothing(instance, tmp_path, monkeypatch, volume, step):
    class Killed(BaseException):
        pass

    is_volume = data_swap.is_volume
    monkeypatch.setattr(data_swap, "is_volume", lambda path: volume or is_volume(path))
    bundle = _bundle(instance, tmp_path)
    _write(str(instance / "collections" / "Later.json"), _collection([(9, 9)]))
    before = {rel: content for rel, content in _tree(instance).items() if not rel.startswith("audit/")}
    kept = data_swap.shown(str(instance), bs.restore_bundle(bundle, str(instance), convert_legacy=False)["pre_restore_backup"])
    waiting_restore.put(kept, str(instance), "back", False, ACTOR)
    moves, real = [], os.replace

    def replace(source, target):
        moves.append(target)
        if len(moves) == step + 1:
            raise Killed
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", replace)
        patch.setattr(bs.shutil, "rmtree", lambda *a, **k: None)
        try:
            waiting_restore.carry_out(str(instance))
        except Killed:
            pass
    waiting_restore.carry_out(str(instance))
    last = waiting_restore.result(str(instance))
    assert last["ok"] and {rel: content for rel, content in _tree(instance).items() if not rel.startswith("audit/")} == before
    assert not (instance.parent / last["kept_in"] / "collections" / "Later.json").exists()


# --------------------------------------------------------------------------- the data from before


def _restart(api, instance, monkeypatch):
    waiting_restore.carry_out(str(instance))
    monkeypatch.setattr(__import__("src.api.backup_routes", fromlist=["x"]).data_guard, "closed", False)
    return api.get("/api/v1/backup/restored").json()["last"]


@pytest.mark.parametrize("volume", [False, True], ids=["folder", "volume"])
def test_every_kept_folder_is_named_can_be_used_and_is_deleted_only_when_asked(api, instance, tmp_path, monkeypatch, volume):
    monkeypatch.setattr(data_swap, "is_volume", lambda path: volume)
    body = Path(_bundle(instance, tmp_path)).read_bytes()
    kept = lambda: api.get("/api/v1/backup/kept").json()["folders"]  # noqa: E731
    assert kept() == []
    for number in range(3):
        _write(str(instance / "collections" / f"Later{number}.json"), _collection([(9, 9)]))
        api.post("/api/v1/backup/restore", params={"dry_run": "false", "legacy": "false"}, content=body)
        last = _restart(api, instance, monkeypatch)
    folders = kept()
    assert len(folders) == 3 and folders[0]["folder"] == last["kept_in"] and all(one["bytes"] > 500 for one in folders)
    assert folders[0]["at"] >= folders[2]["at"] > "2026"
    place = (instance.parent / folders[0]["folder"]).parent
    for name in ("mine", "99999999-999999", "20260230-000000"):  # not one of ours
        (place / f"{'before-' if volume else 'data.pre-restore-'}{name}").mkdir()
    assert kept() == folders

    for mode, content in (("merge", body), ("replace", body)):  # one that keeps nothing, and one that fails
        with monkeypatch.context() as patch:
            if mode == "replace":
                patch.setattr(bs, "restore_alone", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
            api.post("/api/v1/backup/restore", params={"dry_run": "false", "mode": mode}, content=content)
            last = _restart(api, instance, monkeypatch)
        assert last["ok"] == (mode == "merge") and not last["kept_in"] and kept() == folders
    with monkeypatch.context() as patch:
        patch.setattr(bs, "_take_along", lambda *a: (_ for _ in ()).throw(PermissionError(13, "Permission denied")))
        assert api.post("/api/v1/backup/go-back", json={"folder": folders[2]["folder"]}).status_code == 202
        assert not _restart(api, instance, monkeypatch)["ok"] and kept() == folders
    assert api.post("/api/v1/backup/go-back", json={"folder": folders[2]["folder"]}).status_code == 202  # the oldest one
    assert api.delete("/api/v1/backup/kept", params={"folder": folders[1]["folder"]}).status_code == 503  # not now
    assert _restart(api, instance, monkeypatch)["ok"] and (instance / "collections" / "Later0.json").exists()

    now = kept()
    assert len(now) == 3 and {one["folder"] for one in now[1:]} == {one["folder"] for one in folders[:2]}
    for wrong in ("data", "data.pre-restore-mine", "../data", folders[2]["folder"], ""):
        assert api.delete("/api/v1/backup/kept", params={"folder": wrong}).status_code == 404
    left = api.delete("/api/v1/backup/kept", params={"folder": now[1]["folder"]}).json()["folders"]
    assert left == [now[0], now[2]] == kept() and not (instance.parent / now[1]["folder"]).exists()
    assert (instance / "collections" / "Later0.json").exists() and (place / f"{'before-' if volume else 'data.pre-restore-'}mine").is_dir()


def test_a_page_says_which_process_does_not_go_on(instance, tmp_path, monkeypatch):
    waiting_restore.put(_bundle(instance, tmp_path), str(instance), "replace", False, ACTOR)
    try:
        waiting_restore.tell(str(instance), 12, 3400)
        assert waiting_restore.words(str(instance)) == "Restoring, please wait. 12 of 3,400 files"
        progress = os.path.join(waiting_restore.folder_of(str(instance)), waiting_restore.PROGRESS)
        os.utime(progress, (time.time() - 7 * 60,) * 2)
        assert "for 7 minutes" in waiting_restore.words(str(instance)) and f"process {os.getpid()} " in waiting_restore.words(str(instance))
    finally:
        waiting_restore.let_go()


# --------------------------------------------------------------------------- what a merge and a restore join


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_days_of_prices_from_an_archive_stay_known(instance, tmp_path, mode):
    from src.services.price_collection import PriceArchive

    def day(name):
        PriceArchive.write_file(str(instance / "prices" / "raw" / "tcgplayer" / f"{name}.json.gz"), {"date": name})

    for own in ("2026-12-01", "2026-12-02"):
        day(own)
    bundle = _bundle(instance, tmp_path)  # from before the import
    for older in ("2024-02-08", "2024-02-15"):
        day(older)
    _write(str(instance / "prices" / "archive.json"), {"schema_version": 1, "days": {"2024-02-08": None, "2024-02-15": None}})
    if mode == "merge":  # the other way round: the backup knows them and this computer does not
        bundle = _bundle(instance, tmp_path / "second")
        for name in ("archive.json", "raw/tcgplayer/2024-02-08.json.gz", "raw/tcgplayer/2024-02-15.json.gz"):
            (instance / "prices" / name).unlink()
        _write(str(instance / "prices" / "archive.json"), {"schema_version": 1, "days": {"2024-02-01": "damaged"}})
    assert bs.restore_bundle(bundle, str(instance), mode, convert_legacy=False)["verified"]
    archive = PriceArchive(str(instance / "prices"))
    assert archive.first_own_day("tcgplayer") == "2026-12-01" and archive.summary("tcgplayer")["missing_days"] == []
    assert len(archive.days("tcgplayer")) == 4 and ("2024-02-01" in archive.fetched()) == (mode == "merge")


@pytest.mark.parametrize("killed_at", [1, 9, 25])
def test_a_merge_that_was_stopped_says_how_many_files_it_added_in_all(instance, tmp_path, monkeypatch, killed_at):
    class Killed(BaseException):
        pass

    for number in range(30):
        _write(str(instance / "collections" / f"C{number}.json"), _collection([(number, 1)]))
    bundle = _bundle(instance, tmp_path)
    for number in range(30):
        (instance / "collections" / f"C{number}.json").unlink()
    waiting_restore.put(bundle, str(instance), "merge", False, ACTOR)
    extracted, real = [], bs._extract_verified

    def extract(*arguments):
        extracted.append(arguments)
        if len(extracted) == killed_at:
            raise Killed
        real(*arguments)

    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr(bs, "_extract_verified", extract)
        waiting_restore.carry_out(str(instance))
    waiting_restore.carry_out(str(instance))
    last = waiting_restore.result(str(instance))
    joined = sum(1 for rel in bs.JOINED if (instance / rel).exists())
    assert last["ok"] and 30 <= last["files"] <= 30 + joined + 5
    assert len(list((instance / "collections").glob("C*.json"))) == 30


# --------------------------------------------------------------------------- photos of cards that wait


def _queue(instance, *names, decided=()):
    _write(str(instance / "review_queue.json"), {"items": [
        {"id": name, "status": "discarded" if name in decided else "pending"} for name in names]})


def _photo(instance, name):
    _write(str(instance / "review_queue.json.frames" / f"{name}.jpg"), b"\xff\xd8" + name.encode(), "wb")


def _photos_in(bundle):
    with zipfile.ZipFile(bundle) as file:
        return sorted(name.rsplit("/", 1)[1] for name in file.namelist() if "review_queue.json.frames" in name)


def test_photos_of_waiting_cards_can_be_left_out(api, instance, tmp_path):
    _queue(instance, "a", "b")
    _photo(instance, "a")
    for photos, expected in ((None, ["a.jpg"]), ("true", ["a.jpg"]), ("false", [])):
        answer = api.get("/api/v1/backup/export", params={"images": "false", **({"photos": photos} if photos else {})})
        (tmp_path / "x.zip").write_bytes(answer.content)
        assert _photos_in(tmp_path / "x.zip") == expected
        assert json.loads(zipfile.ZipFile(tmp_path / "x.zip").read("data/review_queue.json"))["items"][0]["id"] == "a"
    assert bs.restore_bundle(str(tmp_path / "x.zip"), str(tmp_path / "new" / "data"), convert_legacy=False)["verified"]


def test_a_card_decided_while_a_backup_is_made_is_in_it_as_decided(instance, tmp_path, monkeypatch):
    _queue(instance, "a", "b")
    _photo(instance, "a")
    _photo(instance, "b")
    real = bs.shutil.copy2

    def copy(source, target, **more):
        if str(source).endswith("a.jpg") and os.path.exists(source):  # somebody decides about it at this moment
            _queue(instance, "a", "b", decided=("a",))
            os.remove(source)
        return real(source, target, **more)

    monkeypatch.setattr(bs.shutil, "copy2", copy)
    bundle = _bundle(instance, tmp_path)
    assert _photos_in(bundle) == ["b.jpg"]
    queue = json.loads(zipfile.ZipFile(bundle).read("data/review_queue.json"))
    assert [one["status"] for one in queue["items"]] == ["discarded", "pending"]


@pytest.mark.parametrize("has_queue", [True, False])
def test_a_merge_adds_no_photo_without_its_card(instance, tmp_path, has_queue):
    _queue(instance, "a", "b")
    _photo(instance, "a")
    _photo(instance, "b")
    bundle = _bundle(instance, tmp_path)
    for name in "ab":
        (instance / "review_queue.json.frames" / f"{name}.jpg").unlink()
    if has_queue:
        _queue(instance, "b", "c")
    else:
        (instance / "review_queue.json").unlink()
    report = bs.restore_bundle(bundle, str(instance), "merge", convert_legacy=False)
    assert report["verified"], report["mismatched"]
    assert sorted(os.listdir(instance / "review_queue.json.frames")) == (["b.jpg"] if has_queue else ["a.jpg", "b.jpg"])


@pytest.mark.parametrize("session", [True, False], ids=["with its session", "older backup"])
def test_the_cards_of_an_open_scan_session_keep_their_pictures(instance, tmp_path, monkeypatch, session):
    """No bundle has the pictures. They stay with the data from before too, for the way back."""
    if session:
        _write(str(instance / "scans" / "session.json"), "{}")
    monkeypatch.setattr(bs, "LOCAL_ONLY_DIRS", bs.LOCAL_ONLY_DIRS | {"scan_frames"})  # as where the scan session is
    bundle = _bundle(instance, tmp_path)
    _write(str(instance / "scans" / "session.json"), '{"later": true}')
    _write(str(instance / "scan_frames" / "a.jpg"), b"picture", "wb")
    report = bs.restore_bundle(bundle, str(instance), convert_legacy=False)
    assert report["verified"], report["mismatched"]
    # Pictures without a session would look like a session that was lost.
    assert [p.name for p in (instance / "scan_frames").glob("*")] == (["a.jpg"] if session else [])
    assert (Path(report["pre_restore_backup"]) / "scan_frames" / "a.jpg").read_bytes() == b"picture"


@pytest.mark.parametrize("network", [False, True])
def test_the_downloaded_second_look_stays_with_the_data_after_a_complete_restore(instance, tmp_path, network):
    """1.6 GB that no backup has: it goes over to the restored data, instead of staying with the data from before."""
    if network:  # the folder of the models is in the bundle too
        _write(str(instance / "models" / "small_print" / "glyphs.json"), "{}")
    bundle = _bundle(instance, tmp_path)
    _write(str(instance / "models" / "second_look" / "model.gguf"), "the model")
    report = bs.restore_bundle(bundle, str(instance), mode="replace")
    assert (instance / "models" / "second_look" / "model.gguf").read_text() == "the model"
    assert (instance / "models" / "small_print" / "glyphs.json").exists() is network
    assert not os.path.exists(os.path.join(report["pre_restore_backup"], "models", "second_look"))
