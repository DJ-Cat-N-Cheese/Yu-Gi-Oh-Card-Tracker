"""The backup the app makes by itself before a new version changes the data."""

import json
import os
import shutil
import zipfile

import pytest
from fastapi.testclient import TestClient

from src.core import persistence as persistence_module
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core.persistence import PersistenceManager
from src.services import automatic_backup, backup_service
from src.services.jobs import JobRun, JobService
from tests.web_helpers import WEB, server  # noqa: F401


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A folder as the version before left it."""
    folder = tmp_path / "data"
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(folder))
    monkeypatch.setattr(automatic_backup.audit, "record", lambda *_args, **_more: None)
    monkeypatch.setattr(automatic_backup, "jobs", JobService())
    store = PersistenceManager(str(folder / "collections"), str(folder / "decks"))
    store.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name="Test Dragon", variants=[
        CollectionVariant(variant_id="v", set_code="AAA-EN001", rarity="Common", entries=[CollectionEntry(quantity=2)])])]), "Main.json")
    (folder / "decks" / "First.ydk").write_text("#main\n1\n")
    (folder / "images").mkdir()
    (folder / "images" / "1.jpg").write_bytes(b"picture")
    (folder / "api_keys.json").write_text("{}")
    return folder


def _files(data):
    return sorted(name for name in os.listdir(data / "backups") if name.endswith(".zip"))


def test_the_first_start_of_a_version_makes_one_backup(data):
    before = {path: path.read_bytes() for path in data.rglob("*") if path.is_file()}
    automatic_backup.before_update()
    (name,) = _files(data)
    with zipfile.ZipFile(data / "backups" / name) as bundle:
        assert {"data/collections/Main.json", "data/decks/First.ydk"} <= set(bundle.namelist())
        assert not any("images/" in one or "api_keys" in one for one in bundle.namelist())
    assert {path: path.read_bytes() for path in before} == before
    status = automatic_backup.status()
    assert (status["file"], status["problem"], automatic_backup.problem()) == (name, None, None)
    (run,) = automatic_backup.jobs.list()
    assert (run.state, run.counts["collections"], run.counts["decks"]) == ("done", 1, 1)
    automatic_backup.before_update()
    assert _files(data) == [name]


def test_it_can_be_restored(data, tmp_path):
    automatic_backup.before_update()
    copy = tmp_path / "copy"
    backup_service.restore_bundle(str(data / "backups" / _files(data)[0]), str(copy), convert_legacy=False)
    assert (copy / "collections" / "Main.json").read_bytes() == (data / "collections" / "Main.json").read_bytes()


def test_a_new_installation_has_nothing_to_save(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(tmp_path / "data"))
    os.makedirs(tmp_path / "data" / "collections")
    automatic_backup.before_update()
    assert automatic_backup.needed() is False and automatic_backup.status() == {"data_version": automatic_backup.DATA_VERSION}


def test_a_failure_is_told_and_tried_again_at_the_next_start(data, monkeypatch):
    usage = shutil.disk_usage(data)
    with monkeypatch.context() as full:
        full.setattr(automatic_backup.shutil, "disk_usage", lambda _path: usage._replace(free=10))
        with pytest.raises(backup_service.BackupError):
            automatic_backup.before_update()
    assert "not enough free space" in automatic_backup.problem() and _files(data) == []
    assert automatic_backup.jobs.list()[0].state == "failed"
    automatic_backup.before_update()
    assert automatic_backup.problem() is None and len(_files(data)) == 1


def test_the_reason_names_no_folder_of_the_server(data, monkeypatch):
    def refuse(*_args, **_more):
        raise PermissionError(13, "Permission denied", str(data / "backups"))

    monkeypatch.setattr(backup_service, "export_bundle", refuse)
    with pytest.raises(backup_service.BackupError):
        automatic_backup.before_update()
    assert automatic_backup.problem() == "Permission denied"


def test_only_the_last_three_of_its_own_stay(data):
    folder = data / "backups"
    folder.mkdir()
    old = [f"openyugi-before-update-2025010{day}-120000-000000.zip" for day in range(1, 5)]
    others = ["openyugi-backup-20250101-120000.zip", "my openyugi-before-update-20250101-120000-000000.zip"]
    for name in [*old, *others, old[0] + ".tmp"]:
        (folder / name).write_bytes(b"")
    (folder / ".openyugi-backup-killed" / "decks").mkdir(parents=True)  # an app that was killed left its copies
    (folder / ".openyugi-backup-killed" / ".lock").touch()
    automatic_backup.before_update()
    left = set(os.listdir(folder)) - {"status.json"}
    assert set(others) < left and {*old[2:], automatic_backup.status()["file"]} == left - set(others)


def test_one_that_fails_its_check_does_not_stay_or_count(data, monkeypatch):
    (data / "backups").mkdir()
    good = [f"openyugi-before-update-2025010{day}-120000-000000.zip" for day in range(1, 4)]
    for name in good:
        (data / "backups" / name).write_bytes(b"")
    with monkeypatch.context() as broken:
        broken.setattr(backup_service, "verify_bundle", lambda _path: (_ for _ in ()).throw(backup_service.BackupError("It is damaged")))
        for _start in range(4):
            with pytest.raises(backup_service.BackupError):
                automatic_backup.before_update()
            assert sorted(set(os.listdir(data / "backups")) - {"status.json", "started-2"}) == good
    assert automatic_backup.problem() == "It is damaged"


def test_the_one_from_before_the_update_stays_whoever_asks_for_more(data):
    automatic_backup.before_update()
    (first,) = _files(data)
    noted = automatic_backup.status()
    for _press in range(5):
        automatic_backup.make(JobRun("backup", "Backup"))
    files = _files(data)
    assert first in files and len(files) == 4 and sum("after-update" in name for name in files) == 3
    assert automatic_backup.status() == noted and noted["after_update"] is False


def test_one_made_after_a_failed_first_try_says_so(data, monkeypatch):
    (data / "backups").mkdir()
    old = "openyugi-before-update-20250101-120000-000000.zip"  # from before the update before
    (data / "backups" / old).write_bytes(b"")
    with monkeypatch.context() as full:
        full.setattr(automatic_backup, "_require_space", lambda _needed: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(backup_service.BackupError):
            automatic_backup.before_update()
    automatic_backup.make(JobRun("backup", "Backup"))
    status = automatic_backup.status()
    assert status["after_update"] is True and "after-update" in status["file"] and automatic_backup.problem() is None
    for _press in range(4):
        automatic_backup.make(JobRun("backup", "Backup"))
    assert old in _files(data)


def _starts_on_a_full_disk(monkeypatch):
    """Nothing can be written, but what is there can be renamed."""
    def no_space(*_args, **_more):
        raise OSError(28, "No space left on device")

    real = open
    with monkeypatch.context() as full:
        full.setattr(automatic_backup, "open", lambda path, mode="r", **more: real(path, mode, **more) if mode == "r" else no_space(), raising=False)
        full.setattr(automatic_backup, "_note", no_space)
        full.setattr(automatic_backup, "_require_space", no_space)
        with pytest.raises(backup_service.BackupError):
            automatic_backup.before_update()


@pytest.mark.parametrize("again", ["pressed", "started"])
def test_on_a_full_disk_the_one_from_before_the_update_stays(data, monkeypatch, again):
    with monkeypatch.context() as earlier:
        earlier.setattr(automatic_backup, "DATA_VERSION", 1)
        automatic_backup.before_update()
    (old,) = _files(data)
    _starts_on_a_full_disk(monkeypatch)
    (data / "collections" / "Main.json").write_text("{}")  # the new version changes the data
    if again == "started":
        automatic_backup.before_update()
    for _press in range(5):
        automatic_backup.make(JobRun("backup", "Backup"))
    assert old in _files(data) and automatic_backup.status()["after_update"] is (True)
    assert all("after-update" in name for name in _files(data) if name != old)


def test_without_any_file_to_rename_the_sign_follows_as_soon_as_there_is_space(data, monkeypatch):
    _starts_on_a_full_disk(monkeypatch)
    assert not (data / "backups").exists() or not os.listdir(data / "backups")
    assert automatic_backup.problem()  # a page asks
    automatic_backup.before_update()
    (file,) = _files(data)
    assert "after-update" in file


def test_the_sign_needs_no_folder_from_before(data, monkeypatch):
    with monkeypatch.context() as full:
        def makedirs(*_args, **_more):
            raise OSError(28, "No space left on device")
        full.setattr(automatic_backup.os, "makedirs", makedirs)
        with pytest.raises(backup_service.BackupError):
            automatic_backup.before_update()
    assert not (data / "backups").exists()
    assert automatic_backup.problem()  # a page asks, and there is space again
    automatic_backup.before_update()
    (file,) = _files(data)
    assert "after-update" in file


def test_a_backup_that_somebody_else_makes_is_left_alone(data, monkeypatch):
    """The command line packs its copies in the same folder while the app makes its own."""
    together = backup_service._copy_together
    started = []

    def copy(*args):
        copied = together(*args)
        if not started:
            started.append(True)
            automatic_backup.before_update()
        return copied

    monkeypatch.setattr(backup_service, "_copy_together", copy)
    export = str(data / "backups" / "by-hand.zip")
    assert backup_service.export_bundle(export, str(data))["counts"]["collections"] == 1
    backup_service.verify_bundle(export)
    assert len([name for name in _files(data) if name != "by-hand.zip"]) == 1


def test_only_what_is_surely_left_over_is_removed(data):
    folder = data / "backups"
    prefix = backup_service.STAGING_PREFIX
    for name in ("dead", "held", "new", "old"):
        (folder / f"{prefix}{name}").mkdir(parents=True)
    for name in ("dead", "held"):
        (folder / f"{prefix}{name}" / ".lock").touch()
    os.utime(folder / f"{prefix}old", (1, 1))
    with backup_service.process_lock(str(folder / f"{prefix}held" / ".lock")):
        automatic_backup.before_update()
    assert {name for name in os.listdir(folder) if name.startswith(prefix)} == {f"{prefix}held", f"{prefix}new"}


@pytest.mark.parametrize("when", ["copying", "packing"])
def test_a_backup_whose_copies_vanish_is_none(data, tmp_path, monkeypatch, when):
    export = tmp_path / "out" / "backup.zip"

    def lose():
        for name in os.listdir(export.parent):
            if name.startswith(backup_service.STAGING_PREFIX):
                shutil.rmtree(export.parent / name)

    if when == "copying":
        copy = shutil.copy2
        monkeypatch.setattr(backup_service.shutil, "copy2", lambda *paths: (lose(), copy(*paths)))
    else:
        together = backup_service._copy_together
        monkeypatch.setattr(backup_service, "_copy_together", lambda *args: (together(*args), lose())[0])
    with pytest.raises(backup_service.BackupError, match="try again"):
        backup_service.export_bundle(str(export), str(data))
    assert os.listdir(export.parent) == []


def test_a_start_that_was_stopped_halfway_is_still_the_first(data, monkeypatch):
    with monkeypatch.context() as killed:
        killed.setattr(automatic_backup, "make", lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            automatic_backup.before_update()
    automatic_backup.before_update()
    (file,) = _files(data)
    assert "before-update" in file and set(os.listdir(data / "backups")) == {file, "status.json"}


def test_a_clock_that_is_behind_does_not_cost_the_new_one(data):
    (data / "backups").mkdir()
    for day in range(1, 5):
        (data / "backups" / f"openyugi-before-update-v2-2999010{day}-120000-000000.zip").write_bytes(b"")
    automatic_backup.before_update()
    assert automatic_backup.status()["file"] in _files(data)
    made = automatic_backup.status()["file"]
    automatic_backup.make(JobRun("backup", "Backup"))
    assert made in _files(data) and len(_files(data)) == 5


def test_a_long_start_is_told_on_the_console(data, capsys):
    automatic_backup.before_update()
    told = capsys.readouterr().out
    assert "Making a backup of 1 MB" in told and "The backup is finished." in told and str(data) not in told


def test_a_damaged_note_means_another_backup(data):
    automatic_backup.before_update()
    (data / "backups" / "status.json").write_text("{")
    automatic_backup.before_update()
    assert len(_files(data)) == 2 and json.loads((data / "backups" / "status.json").read_text())["problem"] is None


def test_the_server_makes_it_before_it_answers(data, server, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.chdir(data.parent)
    from src.web import app as web_app

    monkeypatch.setattr(web_app.audit, "recover", lambda: seen.append(len(_files(data))))
    monkeypatch.setattr(web_app.ygo_service, "start_overlay_migration", lambda: None)
    monkeypatch.setenv("OPENYUGI_AUTO_UPDATES", "off")
    with TestClient(server.app):
        assert len(_files(data)) == 1
    assert seen == [1]  # before the first step that may write


def test_the_routes_need_admin(data, server, monkeypatch):  # noqa: F811
    from src.api import backup_routes

    started = []
    monkeypatch.setattr(backup_routes.jobs, "run_now", lambda kind: started.append(kind) or JobRun(kind, "Backup"))
    automatic_backup._note(problem="The disk is full")
    client, stranger = server.browser(), server.browser(signed_in=False)
    assert client.get("/api/v1/backup/automatic").json()["problem"] == "The disk is full"
    assert client.post("/api/v1/backup/automatic", headers=WEB).status_code == 202 and started == ["backup"]
    for scope in ("read", "write"):
        assert stranger.get("/api/v1/backup/automatic", headers=server.bearer(scope)).status_code == 403
        assert stranger.post("/api/v1/backup/automatic", headers=server.bearer(scope)).status_code == 403
    assert started == ["backup"]


@pytest.mark.parametrize("changed", [False, True])
def test_a_start_that_ended_before_the_backup_was_noted_does_not_make_it_again(data, monkeypatch, changed):
    with monkeypatch.context() as killed:
        killed.setattr(automatic_backup, "_note", lambda **_: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            automatic_backup.before_update()
    (first,) = _files(data)
    if changed:  # the version before ran again in between
        (data / "decks" / "First.ydk").write_text("#main\n2\n")
    automatic_backup.before_update()
    files = _files(data)
    assert len(files) == (2 if changed else 1) and first in files
    status = automatic_backup.status()
    assert (status["file"], status["problem"], status["after_update"]) == (files[-1], None, False)
    assert not automatic_backup.needed()
