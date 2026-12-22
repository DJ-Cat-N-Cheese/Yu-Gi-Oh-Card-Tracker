"""#612: defer the overlay migration on small servers and move an unmigrated instance."""

import asyncio
import json
import zipfile
from unittest.mock import patch

import pytest

import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.services import backup_service as bs
from tests.test_catalog_migration import SETS, UPSTREAM, _local_db, _Response


def _instance(root, monkeypatch):
    """A data/ folder whose card database predates the overlay; the service points at it."""
    data = root / "data"
    (data / "db").mkdir(parents=True)
    (data / "db" / "card_db.json").write_text(json.dumps(_local_db()))
    (data / "collections").mkdir()
    (data / "collections" / "Main.json").write_text(json.dumps({"name": "Main", "cards": []}))
    return _service(data, monkeypatch)


def _service(data, monkeypatch):
    monkeypatch.setattr(ygo_api, "DB_DIR", str(data / "db"))
    monkeypatch.setattr(ygo_api, "SETS_FILE", str(data / "db" / "sets.json"))
    service = ygo_api.YugiohService()
    service._sets_cache = dict(SETS)
    return data, service


def _startup(service):
    async def scenario():
        with patch.object(ygo_api.requests, "get", return_value=_Response(UPSTREAM)) as get:
            await service.start_overlay_migration()
            await asyncio.gather(*set(service._migration_tasks.values()))
        return get

    return asyncio.run(scenario())


def _migrate(service):
    with patch.object(ygo_api.requests, "get", return_value=_Response(UPSTREAM)):
        return asyncio.run(service.migrate_language("en"))


def _result(service):
    """What a migration decided: the overlay entries and the report items."""
    lang = service.get_overlay()["languages"]["en"]
    report = service.migration_report("en")
    return ({"cards": lang["cards"], "set_rules": lang["set_rules"]},
            {"counts": report["counts"], "items": report["items"], "needs_review": report["needs_review"]})


@pytest.fixture(autouse=True)
def _audit(tmp_path):
    audit.set_directory(str(tmp_path / "audit"))
    yield
    audit.set_directory(None)


def test_defer_setting_skips_the_startup_migration_and_builds_nothing(tmp_path, monkeypatch):
    data, service = _instance(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENYUGI_OVERLAY_MIGRATION", "defer")
    original = (data / "db" / "card_db.json").read_bytes()

    get = _startup(service)

    assert get.call_count == 0 and service._migration_tasks == {}
    assert sorted(p.name for p in (data / "db").iterdir()) == ["card_db.json"]  # no overlay, no copy
    assert (data / "db" / "card_db.json").read_bytes() == original
    status = service.migration_status("en")
    assert status["status"] == "deferred" and status["deferred_by"] == "OPENYUGI_OVERLAY_MIGRATION=defer"
    # The app keeps working on the old database.
    cards = {c.id: c for c in asyncio.run(service.load_card_database("en"))}
    assert cards[1].desc == "Owner's corrected text." and 950000001 in cards
    # Running it by hand (POST /api/v1/db/overlay/migration) still works.
    assert _migrate(service)["status"] == "done"
    assert service.migration_status("en")["status"] == "done"


def test_the_status_says_running_while_a_migration_works(tmp_path, monkeypatch):
    """#615: also with the setting that defers the one at startup."""
    _, service = _instance(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENYUGI_OVERLAY_MIGRATION", "defer")
    seen = []

    def download(answer):
        def get(*_, **__):
            seen.append(service.migration_status("en"))
            if isinstance(answer, Exception):
                raise answer
            return answer

        with patch.object(ygo_api.requests, "get", side_effect=get):
            return asyncio.run(service.migrate_language("en"))

    with pytest.raises(ygo_api.CatalogMigrationDeferred):
        download(ygo_api.requests.ConnectionError("offline"))
    assert service.migration_status("en")["status"] == "deferred"
    assert download(_Response(UPSTREAM))["status"] == "done"
    assert {one["status"] for one in seen} == {"running"} and "deferred_by" not in seen[0]
    assert service.migration_status("en")["status"] == "done"


def test_startup_migrates_languages_one_at_a_time(tmp_path, monkeypatch):
    data, service = _instance(tmp_path, monkeypatch)
    (data / "db" / "card_db_de.json").write_text(json.dumps(_local_db()))
    running, overlap = [], []
    real = service.migrate_language

    async def tracked(language="en"):
        running.append(language)
        overlap.append(len(running))
        try:
            return await real(language)
        finally:
            running.remove(language)

    monkeypatch.setattr(service, "migrate_language", tracked)
    _startup(service)
    assert max(overlap) == 1
    assert {service.migration_status(lang)["status"] for lang in ("en", "de")} == {"done"}


def test_default_export_still_refuses_while_the_migration_is_pending(tmp_path, monkeypatch):
    data, service = _instance(tmp_path, monkeypatch)
    with pytest.raises(bs.BackupError, match="allow_pending_migration"):
        bs.export_bundle(str(tmp_path / "b.zip"), str(data), overlay_service=service)
    assert not (tmp_path / "b.zip").exists()


def test_unmigrated_export_restored_elsewhere_migrates_to_the_same_result(tmp_path, monkeypatch):
    source, service = _instance(tmp_path / "vps", monkeypatch)
    bundle = tmp_path / "unmigrated.zip"
    manifest = bs.export_bundle(str(bundle), str(source), overlay_service=service, allow_pending_migration=True)
    assert manifest["overlay_migration"] == {"en": "pending"}
    with zipfile.ZipFile(bundle) as z:
        assert json.loads(z.read("manifest.json"))["overlay_migration"] == {"en": "pending"}
        # The old-style database travels unchanged.
        assert z.read("data/db/card_db.json") == (source / "db" / "card_db.json").read_bytes()

    _migrate(service)
    expected = _result(service)

    target = tmp_path / "mac" / "data"
    bs.restore_bundle(str(bundle), str(target), convert_legacy=False)
    target, fresh = _service(target, monkeypatch)
    assert fresh.migration_status("en")["status"] == "pending"
    _startup(fresh)  # the target runs it at startup
    assert fresh.migration_status("en")["status"] == "done"
    assert _result(fresh) == expected
    assert expected[1]["counts"]["possible_deletions"] and expected[0]["cards"]


def test_api_and_cli_export_flag(tmp_path, monkeypatch, capsys):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src import cli
    from src.api import backup_routes
    from src.api.auth import Principal, get_principal

    data, service = _instance(tmp_path, monkeypatch)
    monkeypatch.setattr(ygo_api, "ygo_service", service)
    monkeypatch.setattr(backup_routes, "DATA_DIR", str(data))
    app = FastAPI()
    app.include_router(backup_routes.router)
    app.dependency_overrides[get_principal] = lambda: Principal(kind="api_key", name="k", scope="admin")
    client = TestClient(app)

    refused = client.get("/api/v1/backup/export", params={"images": "false"})
    assert refused.status_code == 409 and "pending" in refused.json()["detail"]
    allowed = client.get("/api/v1/backup/export", params={"images": "false", "allow_pending_migration": "true"})
    assert allowed.status_code == 200
    with zipfile.ZipFile(__import__("io").BytesIO(allowed.content)) as z:
        assert json.loads(z.read("manifest.json"))["overlay_migration"] == {"en": "pending"}

    out = tmp_path / "cli.zip"
    base = ["backup", "export", "--output", str(out), "--no-images", "--data-dir", str(data)]
    assert cli.main(base) == 1 and not out.exists()
    assert "--allow-pending-migration" in capsys.readouterr().err
    assert cli.main(base + ["--allow-pending-migration"]) == 0 and out.exists()
