"""Storage and settings routes, and scope checks for every #571 route on main.app."""

import io
import json
import os
import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from tests.api_coverage_helpers import build_env, client, env, history, picture  # noqa: F401

from src.api import routes_settings
from src.api.errors import install_error_handlers
from src.core import config as app_config_module
from src.core import config_manager as scanner_config_module
from src.core.config import ConfigManager
from src.core.models import Collection, StorageDefinition
from src.services import auth_middleware
from src.services import storage as storage_module
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter

PNG = picture()


@pytest.fixture
def images(tmp_path, monkeypatch):
    directory = tmp_path / "storage_images"
    monkeypatch.setattr(storage_module, "STORAGE_IMG_DIR", str(directory))
    return directory


@pytest.fixture
def settings_files(tmp_path, monkeypatch):
    manager = ConfigManager(str(tmp_path / "config.json"))
    monkeypatch.setattr(app_config_module, "config_manager", manager)
    monkeypatch.setattr(scanner_config_module, "CONFIG_PATH", str(tmp_path / "scanner_config.json"))
    return manager


def _seed(env):
    env.pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Binder A")]), "main.json")


# --------------------------------------------------------------------------- storage


def test_storage_crud_rename_moves_cards_and_delete_unassigns(client, env, images):
    _seed(env)
    r = client.post("/api/v1/collections/main.json/storage",
                    json={"name": "Box 1", "type": "Box", "layout_type": "box", "dividers": [" A ", "", "B"]})
    assert r.status_code == 201 and r.json()["dividers"] == ["A", "B"] and r.json()["card_count"] == 0
    assert client.post("/api/v1/collections/main.json/storage", json={"name": "Box 1"}).status_code == 409
    assert client.post("/api/v1/collections/main.json/storage", json={"name": "a/b"}).status_code == 400
    client.post("/api/v1/collections/main.json/cards", json={
        "card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 2, "storage_location": "Box 1"})
    assert client.get("/api/v1/collections/main.json/storage/Box 1").json()["card_count"] == 2

    r = client.patch("/api/v1/collections/main.json/storage/Box 1", json={"name": "Box One", "description": "Trades"})
    assert r.status_code == 200 and r.json()["card_count"] == 2 and r.json()["description"] == "Trades"
    col = env.pm.load_collection("main.json")
    assert col.cards[0].variants[0].entries[0].storage_location == "Box One"
    assert client.patch("/api/v1/collections/main.json/storage/Box One", json={"name": "Binder A"}).status_code == 409
    assert client.patch("/api/v1/collections/main.json/storage/Nope", json={"type": "Box"}).status_code == 404
    assert client.patch("/api/v1/collections/main.json/storage/Box One", json={"image_path": "../../config.json"}).status_code == 400
    assert client.patch("/api/v1/collections/main.json/storage/Box One", json={"image_path": "missing.png"}).status_code == 400

    r = client.delete("/api/v1/collections/main.json/storage/Box One", params={"remap_to": "Binder A"})
    assert r.status_code == 200 and [s["name"] for s in r.json()] == ["Binder A"]
    assert r.json()[0]["card_count"] == 2
    assert client.delete("/api/v1/collections/main.json/storage/Binder A", params={"remap_to": "Nope"}).status_code == 400
    assert client.delete("/api/v1/collections/main.json/storage/Binder A").status_code == 200
    assert env.pm.load_collection("main.json").cards[0].variants[0].entries[0].storage_location is None
    actions = {(e["entity_id"], e["action"]) for e in history("storage")}
    assert ("main.json/Box 1", "create") in actions and ("main.json/Binder A", "delete") in actions


def test_an_older_storage_with_a_slash_can_be_read_renamed_and_deleted(client, env, images):
    """#593: new names have no slash, but the old pages allowed it."""
    env.pm.save_collection(Collection(name="Main", storage_definitions=[
        StorageDefinition(name="A/B"), StorageDefinition(name="C/D/E"), StorageDefinition(name="A")]), "main.json")
    client.post("/api/v1/collections/main.json/cards", json={
        "card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 2, "storage_location": "A/B"})
    one = "/api/v1/collections/main.json/storage/A%2FB"
    assert client.get(one).json()["card_count"] == 2
    assert client.get("/api/v1/collections/main.json/storage/A").json()["name"] == "A"
    assert client.get(f"{one}/image").status_code == 404
    assert client.post(f"{one}/image", content=PNG, headers={"Content-Type": "image/png"}).status_code == 200
    assert client.get(f"{one}/image").content == PNG
    assert client.patch(one, json={"description": "Trades"}).json()["name"] == "A/B"  # the name may stay
    assert client.patch(one, json={"name": "F/G"}).status_code == 400
    renamed = client.patch(one, json={"name": "A and B"})
    assert renamed.status_code == 200 and renamed.json()["card_count"] == 2 and renamed.json()["image_path"]
    assert client.get(one).status_code == 404
    assert client.delete("/api/v1/collections/main.json/storage/C%2FD%2FE").status_code == 200
    assert [s.name for s in env.pm.load_collection("main.json").storage_definitions] == ["A and B", "A"]


def test_half_an_emoji_is_refused_before_it_is_stored(client, env, images):
    client.app.middleware_stack = None  # built anew, with the handlers of the real app
    install_error_handlers(client.app)
    _seed(env)
    before = client.get("/api/v1/collections/main.json").json()
    half = '{"name": "Box 9", "description": "Dragons \\ud83d"}'
    sent = {"content": half, "headers": {"Content-Type": "application/json"}}
    assert client.post("/api/v1/collections/main.json/storage", **sent).status_code == 422
    assert client.patch("/api/v1/collections/main.json", **sent).status_code == 422
    assert client.get("/api/v1/collections/main.json").json() == before
    whole = {"name": "Box 9", "description": "Dragons \U0001f600"}
    assert client.post("/api/v1/collections/main.json/storage", json=whole).status_code < 300


def test_storage_image_upload_is_sniffed_and_named_by_server(client, env, images):
    _seed(env)
    r = client.post("/api/v1/collections/main.json/storage/Binder A/image",
                    files={"file": ("../../evil.png", PNG, "image/png")})
    assert r.status_code == 200, r.text
    name = r.json()["image_path"]
    assert re.fullmatch(r"Binder-A-[0-9a-f]{12}\.png", name)
    assert (images / name).read_bytes() == PNG
    assert not (images.parent / "evil.png").exists()
    assert client.get("/api/v1/collections/main.json/storage/Binder A/image").content == PNG
    assert history("storage_image")[0]["after"]["bytes"] == len(PNG)
    bad = client.post("/api/v1/collections/main.json/storage/Binder A/image",
                      files={"file": ("x.png", b"<svg onload=alert(1)>", "image/png")})
    assert bad.status_code == 400
    missing = client.post("/api/v1/collections/main.json/storage/Nope/image", files={"file": ("x.png", PNG, "image/png")})
    assert missing.status_code == 404
    assert len(list(images.iterdir())) == 1
    # A replaced image stays for undo, and goes when nothing has used it for 30 days.
    r = client.post("/api/v1/collections/main.json/storage/Binder A/image",
                    content=PNG + b"2", headers={"Content-Type": "image/png"})  # raw body works too
    assert r.status_code == 200, r.text
    second = r.json()["image_path"]
    assert {p.name for p in images.iterdir()} == {name, second}
    for file in images.iterdir():
        os.utime(file, (0, 0))
    assert client.patch("/api/v1/collections/main.json/storage/Binder A", json={"image_path": None}).json()["image_path"] is None
    assert [p.name for p in images.iterdir()] == [second]


def test_a_damaged_picture_is_refused_and_every_whole_one_is_taken(client, env, images):
    _seed(env)
    send = lambda data: client.post("/api/v1/collections/main.json/storage/Binder A/image", content=data, headers={"Content-Type": "image/png"})  # noqa: E731
    whole = [picture(kind) for kind in ("JPEG", "PNG", "GIF", "WEBP")]
    for data in (*whole, b"\x89PNG\r\n\x1a\n" + b"\0" * 32):
        cut = send(data[:len(data) // 2])
        assert cut.status_code == 400 and "damaged" in cut.json()["detail"]
    assert not images.exists() or not list(images.iterdir())
    several = picture("MPO", save_all=True, append_images=[Image.new("RGB", (64, 48), "red")])  # as some phones save a photo
    for data in (*whole, several):
        answer = send(data)
        assert answer.status_code == 200, answer.text
        assert (images / answer.json()["image_path"]).read_bytes() == data


def test_the_size_in_the_header_counts_before_a_picture_is_reduced(client, env, images, monkeypatch):
    from src.api import routes_storage
    from src.services import card_pictures, card_scans, scan_api, set_pictures

    _seed(env)
    photo = Image.new("RGB", (640, 480), "navy")
    kinds = {name: io.BytesIO() for name in ("one pass", "progressive", "gray", "png")}
    photo.save(kinds["one pass"], "JPEG")
    photo.save(kinds["progressive"], "JPEG", progressive=True)
    photo.convert("L").save(kinds["gray"], "JPEG")
    photo.save(kinds["png"], "PNG")
    kinds = {name: file.getvalue() for name, file in kinds.items()}
    several_passes = bytearray(kinds["one pass"])  # the first pass has only one of the three colours
    several_passes[several_passes.index(b"\xff\xda") + 4] = 1
    # A marker without a length. Whoever takes the next two bytes for one goes on at 0x10002, in a comment with another picture.
    comment = lambda body: b"\xff\xfe" + (len(body) + 2).to_bytes(2, "big") + body  # noqa: E731
    start = b"\xff\xd8\xff\xd0" + comment(bytes(65000))
    misleading = start + comment(bytes(0x10002 - len(start) - 4) + kinds["one pass"][2:]) + kinds["progressive"][2:]
    send = lambda data: client.post("/api/v1/collections/main.json/storage/Binder A/image", content=data, headers={"Content-Type": "image/png"})  # noqa: E731
    assert [send(data).status_code for data in kinds.values()] == [200] * 4
    for module, name in ((routes_storage, "MAX_PIXELS"), (scan_api, "MAX_PIXELS"), (set_pictures, "MAX_PIXELS"),
                         (card_pictures, "MOST_PIXELS"), (card_scans, "MOST_PIXELS")):
        monkeypatch.setattr(module, name, 640 * 480 - 1)  # an eighth of each side would be far below
    assert [send(kinds[name]).status_code for name in ("one pass", "gray")] == [200, 200]
    monkeypatch.setattr("PIL.ImageFile.ImageFile.load", lambda self: pytest.fail("it was unpacked"))
    for data in (kinds["progressive"], bytes(several_passes), misleading, kinds["png"]):
        answer = send(data)
        assert answer.status_code == 400 and "too many pixels" in answer.json()["detail"]
    for data in kinds.values():
        with pytest.raises(scan_api.ImageTooLarge):
            scan_api.check_dimensions(data)
        with pytest.raises(card_pictures.UnusablePicture, match="million pixels"):  # artworks, and a picture chosen for a set
            card_pictures.check(data)
        with pytest.raises(card_scans.ScanError, match="million pixels"):
            card_scans._webp(data, (100, 100))
        assert set_pictures._prepared(data) is None


def test_a_picture_that_would_fill_the_memory_is_refused_unpacked(client, env, images, monkeypatch):
    from src.api import routes_storage

    _seed(env)
    monkeypatch.setattr(routes_storage, "MAX_PIXELS", 64 * 48 - 1)
    send = lambda data: client.post("/api/v1/collections/main.json/storage/Binder A/image", content=data, headers={"Content-Type": "image/png"})  # noqa: E731
    with monkeypatch.context() as patched:
        patched.setattr("PIL.PngImagePlugin.PngImageFile.load", lambda self: pytest.fail("it was unpacked"))
        answer = send(PNG)
    assert answer.status_code == 400 and "too many pixels" in answer.json()["detail"]
    assert send(picture("JPEG")).status_code == 200  # is read in an eighth of its size, so a large photo fits


def test_image_still_used_by_another_storage_is_kept(client, env, images):
    env.pm.save_collection(Collection(name="Main", storage_definitions=[
        StorageDefinition(name="Binder A"), StorageDefinition(name="Binder B")]), "main.json")
    name = client.post("/api/v1/collections/main.json/storage/Binder A/image",
                       files={"file": ("a.png", PNG, "image/png")}).json()["image_path"]
    assert client.patch("/api/v1/collections/main.json/storage/Binder B", json={"image_path": name}).status_code == 200
    client.post("/api/v1/collections/main.json/storage/Binder A/image", files={"file": ("b.png", PNG, "image/png")})
    assert (images / name).exists()


def test_oversized_upload_is_refused_before_the_body_is_read(client, env, images):
    _seed(env)
    from src.api import routes_storage

    reads = []

    def body():
        for _ in range(4):
            reads.append(1)
            yield b"\0" * (1024 * 1024)

    r = client.post("/api/v1/collections/main.json/storage/Binder A/image", content=body(),
                    headers={"Content-Type": "image/png", "Content-Length": str(routes_storage.MAX_UPLOAD_BODY + 1)})
    assert r.status_code == 413
    assert reads == []  # refused on Content-Length, nothing streamed

    def endless():
        for _ in range(20):
            reads.append(1)
            yield b"\0" * (1024 * 1024)

    r = client.post("/api/v1/collections/main.json/storage/Binder A/image", content=endless(),
                    headers={"Content-Type": "image/png"})  # chunked, no length
    assert r.status_code == 413
    assert list(images.iterdir()) == [] if images.exists() else True


# --------------------------------------------------------------------------- settings


def test_settings_never_expose_secrets_and_updates_are_audited(client, env, settings_files):
    r = client.get("/api/v1/settings")
    assert r.status_code == 200
    text = r.text
    assert "auth" not in text and "hash" not in text and "password" not in text
    assert r.json()["app"]["language"] == "en"

    r = client.patch("/api/v1/settings/app", json={"language": "de", "bulk_add_page_size": 25})
    assert r.status_code == 200 and r.json()["app"]["language"] == "de"
    on_disk = json.loads(open(settings_files.config_file).read())
    assert on_disk["language"] == "de" and on_disk["auth_password_hash"]  # credentials kept
    for body in ({"auth_password_hash": "x"}, {"auth_username": "x"}, {"bulk_add_page_size": 0}, {"language": "xx"}, {}):
        assert client.patch("/api/v1/settings/app", json=body).status_code in (400, 422), body
    assert json.loads(open(settings_files.config_file).read())["auth_password_hash"] == on_disk["auth_password_hash"]

    r = client.patch("/api/v1/settings/scanner", json={"rotation": 90})
    assert r.status_code == 200 and r.json()["scanner"]["rotation"] == 90
    assert client.patch("/api/v1/settings/scanner", json={"rotation": 45}).status_code == 422
    assert client.patch("/api/v1/settings/scanner", json={"unknown": 1}).status_code == 422
    assert client.patch("/api/v1/settings/scanner", json={"ocr_tracks": ["doctr"]}).status_code == 422  # went with the old reader
    entity_ids = {e["entity_id"] for e in history("settings")}
    assert {"config", "scanner_config"} <= entity_ids


# --------------------------------------------------------------------------- scopes on main.app


class _StubSyncJob:
    running = False
    status = {"state": "idle"}
    last_report = None

    def start(self, options):
        self.status = {"state": "started", "dry_run": options.dry_run}

    async def run(self, options):
        return {"dry_run": options.dry_run}

    def cancel(self):
        return False


@pytest.fixture
def keyed(tmp_path, monkeypatch, images, settings_files):
    import main

    env = build_env(tmp_path, monkeypatch)
    service = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", service)
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=1000))

    _seed(env)
    # #621: the image sync routes run against a stub job (no catalog scan, no network).
    from src.services import image_sync

    monkeypatch.setattr(image_sync, "sync_job", _StubSyncJob())
    monkeypatch.setattr(image_sync, "IMAGES_DIR", str(tmp_path / "card_images"))
    keys = {scope: service.create_key(f"{scope}-key", scope).key for scope in ("read", "write", "admin")}
    client = TestClient(main.app, follow_redirects=False)
    yield SimpleNamespace(client=client, keys=keys, env=env)
    client.close()
    from src.core.audit import audit

    audit.set_directory(None)


PRE_571_ROUTES = {  # covered by tests/test_api_keys.py since #581
    ("GET", "/api/v1/collections"), ("GET", "/api/v1/collections/{filename}"), ("POST", "/api/v1/collections"),
    ("DELETE", "/api/v1/collections/{filename}"), ("GET", "/api/v1/collections/{filename}/cards"),
    ("GET", "/api/v1/collections/{filename}/cards/{card_id}"), ("POST", "/api/v1/collections/{filename}/cards"),
    ("PATCH", "/api/v1/collections/{filename}/cards/{card_id}"),
    ("DELETE", "/api/v1/collections/{filename}/cards/{card_id}"),
    ("GET", "/api/v1/db/cards"), ("GET", "/api/v1/db/cards/{card_id}"), ("GET", "/api/v1/db/sets"),
    ("GET", "/api/v1/db/sets/{set_code}"), ("POST", "/api/v1/db/import/set"), ("POST", "/api/v1/db/import/card"),
    ("POST", "/api/v1/db/import/card/preview"), ("POST", "/api/v1/db/import/set/preview"),
    ("GET", "/api/v1/collections/{filename}/changelog"), ("GET", "/api/v1/history"),
    ("GET", "/api/v1/history/status"), ("GET", "/api/v1/history/{entry_id}/full"),
    ("GET", "/api/v1/history/{entry_id}"),
}

SCAN = "0" * 32
ROUTES = [  # (method, path, minimum scope)
    ("GET", "/api/v1/home", "read"),
    ("GET", "/api/v1/catalog/products", "read"),
    ("GET", "/api/v1/db/sets/{set_code}/products", "read"),
    ("GET", "/api/v1/collections/main.json/added", "read"),
    ("GET", "/api/v1/add/decks", "read"),
    ("GET", "/api/v1/add/decks/cards", "read"),
    ("GET", "/api/v1/history/events", "read"),
    ("GET", "/api/v1/history/events/E", "read"),
    ("GET", "/api/v1/history/totals", "read"),
    ("GET", "/api/v1/playtest/duels", "read"),
    ("POST", "/api/v1/playtest/duels", "write"),
    ("GET", "/api/v1/playtest/duels/D", "read"),
    ("DELETE", "/api/v1/playtest/duels/D", "write"),
    ("POST", "/api/v1/playtest/duels/D/actions", "write"),
    ("GET", "/api/v1/collections/main.json/export", "read"),
    ("GET", "/api/v1/collections/main.json/last-changes", "read"),
    ("PATCH", "/api/v1/collections/main.json", "write"),
    ("POST", "/api/v1/collections/main.json/rename", "write"),
    ("POST", "/api/v1/collections/merge", "write"), ("GET", "/api/v1/collections/merges", "read"),
    ("GET", "/api/v1/collections/deleted", "read"),
    ("POST", "/api/v1/collections/merges/x/delete-sources", "admin"),
    ("POST", "/api/v1/collections/merges/x/restore-sources", "admin"),
    ("POST", "/api/v1/collections/merges/x/undo", "write"),
    ("POST", "/api/v1/collections/deleted/x/restore", "admin"),
    ("PATCH", "/api/v1/collections/main.json/entries", "write"),
    ("POST", "/api/v1/collections/main.json/entries/move", "write"),
    ("POST", "/api/v1/collections/main.json/batch", "write"),
    ("GET", "/api/v1/collections/main.json/storage", "read"),
    ("GET", "/api/v1/collections/main.json/storage/Binder A", "read"),
    ("GET", "/api/v1/collections/main.json/storage/Binder A/image", "read"),
    ("POST", "/api/v1/collections/main.json/storage", "write"),
    ("PATCH", "/api/v1/collections/main.json/storage/Binder A", "write"),
    ("DELETE", "/api/v1/collections/main.json/storage/Binder A", "write"),
    ("POST", "/api/v1/collections/main.json/storage/Binder A/image", "write"),
    ("GET", "/api/v1/decks", "read"),
    ("GET", "/api/v1/decks/tree", "read"),
    ("GET", "/api/v1/deck-folders", "read"),
    ("GET", "/api/v1/decks/X", "read"),
    ("GET", "/api/v1/decks/X/ownership?collection=main.json", "read"),
    ("GET", "/api/v1/decks/X/export", "read"),
    ("GET", "/api/v1/decks/X/summary", "read"),
    ("GET", "/api/v1/decks/X/pull-list?collection=main.json", "read"),
    ("POST", "/api/v1/decks", "write"),
    ("POST", "/api/v1/decks/import", "write"),
    ("POST", "/api/v1/decks/summary", "write"),
    ("POST", "/api/v1/decks/bulk-move", "write"),
    ("POST", "/api/v1/decks/restore", "write"),
    ("PUT", "/api/v1/decks/X", "write"),
    ("PATCH", "/api/v1/decks/X/metadata", "write"),
    ("POST", "/api/v1/decks/X/rename", "write"),
    ("POST", "/api/v1/decks/X/move", "write"),
    ("POST", "/api/v1/decks/X/duplicate", "write"),
    ("POST", "/api/v1/deck-folders", "write"),
    ("PATCH", "/api/v1/deck-folders", "write"),
    ("POST", "/api/v1/deck-folders/rename", "write"),
    ("GET", "/api/v1/decks/X/suggestions", "read"),
    ("POST", "/api/v1/decks/X/suggestions", "write"),
    ("POST", "/api/v1/decks/X/suggestions/S/apply", "write"),
    ("POST", "/api/v1/decks/X/suggestions/S/dismiss", "write"),
    ("POST", "/api/v1/decks/X/suggestions/S/undo", "write"),
    ("GET", "/api/v1/deck-proposals", "read"),
    ("POST", "/api/v1/deck-proposals", "write"),
    ("POST", "/api/v1/deck-proposals/P/apply", "write"),
    ("POST", "/api/v1/deck-proposals/P/dismiss", "write"),
    ("POST", "/api/v1/deck-proposals/P/undo", "write"),
    ("GET", "/api/v1/deck-copies?collection=main.json", "read"),
    ("DELETE", "/api/v1/decks/X", "admin"),
    ("POST", "/api/v1/decks/bulk-delete", "admin"),
    ("DELETE", "/api/v1/deck-folders?path=X", "admin"),
    ("GET", "/api/v1/settings", "admin"),
    ("GET", "/api/v1/settings/memory", "read"),
    ("PATCH", "/api/v1/settings/memory", "admin"),
    ("PATCH", "/api/v1/settings/app", "admin"),
    ("PATCH", "/api/v1/settings/scanner", "admin"),
    ("GET", "/api/v1/users", "admin"),
    ("POST", "/api/v1/users", "admin"),
    ("PATCH", "/api/v1/users/U", "admin"),
    ("POST", "/api/v1/users/U/password", "admin"),
    ("DELETE", "/api/v1/users/U/sessions", "admin"),
    ("DELETE", "/api/v1/users/U?confirm=x", "admin"),  # multi-user: deleting, quarantine, administrators' backups
    ("GET", "/api/v1/users/deleted", "admin"),
    ("POST", "/api/v1/users/deleted/Q/restore", "admin"),
    ("DELETE", "/api/v1/users/deleted/Q?confirm=x", "admin"),
    ("GET", "/api/v1/users/backup", "admin"),
    ("GET", "/api/v1/users/U/backup", "admin"),
    ("POST", "/api/v1/users/U/backup/check", "admin"),
    ("POST", "/api/v1/users/U/backup/restore?confirm=x", "admin"),
    ("PATCH", "/api/v1/session/profile", "write"),
    ("GET", "/api/v1/session/backup", "admin"),
    ("GET", "/api/v1/invitations", "admin"),
    ("POST", "/api/v1/invitations", "admin"),
    ("DELETE", "/api/v1/invitations/I", "admin"),
    ("GET", "/api/v1/registration", "admin"),
    ("PATCH", "/api/v1/registration", "admin"),
    ("POST", "/api/v1/session/backup/check", "admin"),
    ("POST", "/api/v1/session/backup/restore", "admin"),
    ("GET", "/api/v1/prices/history?card_id=1", "read"),
    ("GET", "/api/v1/prices/latest?card_id=1", "read"),
    ("POST", "/api/v1/undo", "write"),
    ("GET", "/api/v1/prices/chart?card_id=1&set_code=A-EN001&rarity=Rare", "read"),
    ("GET", "/api/v1/prices/value?item=card:1/x", "read"),
    ("GET", "/api/v1/prices/links?item=card:1/x", "read"),
    ("PUT", "/api/v1/prices/links", "write"),
    ("POST", "/api/v1/prices/links/undo", "write"),
    ("DELETE", "/api/v1/prices/links?item=card:1/x", "write"),
    ("GET", "/api/v1/prices/current", "read"),
    ("GET", "/api/v1/prices/current/{version}", "read"),
    ("GET", "/api/v1/collections/main.json/value-history", "read"),
    ("POST", "/api/v1/prices/points", "write"),
    ("POST", "/api/v1/prices/points/batch", "write"),
    ("GET", "/api/v1/purchases", "read"),
    ("GET", "/api/v1/purchases/summary", "read"),
    ("GET", "/api/v1/purchases/cards/1", "read"),
    ("GET", "/api/v1/purchases/PX", "read"),
    ("POST", "/api/v1/purchases", "write"),
    ("PUT", "/api/v1/purchases/PX", "write"),
    ("DELETE", "/api/v1/purchases/PX?remove_cards=false", "write"),
    ("GET", "/api/v1/scan/status", "read"),
    ("POST", "/api/v1/scan", "write"),
    ("POST", "/api/v1/scan/X/commit", "write"),
    ("GET", "/api/v1/scan/second-look", "read"),
    ("DELETE", "/api/v1/scan/second-look", "admin"),
    ("GET", "/api/v1/images/89631139.jpg", "read"),
    ("GET", "/api/v1/card-pictures", "read"),
    ("GET", "/api/v1/card-pictures/1", "read"),
    ("GET", "/api/v1/card-scans", "read"),
    ("POST", "/api/v1/card-scans", "write"),
    ("POST", "/api/v1/card-scans/undo", "write"),
    ("GET", f"/api/v1/card-scans/{SCAN}/picture", "read"),
    ("PUT", f"/api/v1/card-scans/{SCAN}/printing", "write"),
    ("PUT", f"/api/v1/card-scans/{SCAN}/link", "write"),
    ("POST", f"/api/v1/card-scans/{SCAN}/bring-back", "write"),
    ("DELETE", f"/api/v1/card-scans/{SCAN}", "admin"),  # removed for good after 30 days
    ("POST", "/api/v1/db/cards/1/artworks", "admin"),
    ("GET", "/api/v1/images/sync", "admin"),
    ("POST", "/api/v1/images/sync", "admin"),
    ("POST", "/api/v1/images/sync/cancel", "admin"),
    ("GET", "/api/v1/app/manifest", "read"),
    ("GET", "/api/v1/live/poll?after=0&server_id=another&topics=jobs", "read"),
    ("GET", "/api/v1/app/catalog/V/cards", "read"),
    ("GET", "/api/v1/app/catalog/V/printings", "read"),
    ("GET", "/api/v1/app/catalog/V/texts", "read"),
    ("GET", "/api/v1/app/prices/V", "read"),
    ("GET", "/api/v1/app/search?q=dragon", "read"),
    ("GET", "/api/v1/app/vocabulary", "read"),
    ("GET", "/api/v1/collections/main.json/compact", "read"),
    ("GET", "/api/v1/preferences", "read"),
    ("PATCH", "/api/v1/preferences", "write"),
    ("GET", "/api/v1/updates", "read"),
    ("GET", "/api/v1/updates/prices", "read"),
    ("GET", "/api/v1/updates/catalog", "read"),
    ("GET", "/api/v1/updates/catalog/questions", "read"),
    ("GET", "/api/v1/updates/catalog/left-out", "read"),
    ("POST", "/api/v1/updates/catalog/questions", "admin"),
    ("GET", "/api/v1/updates/catalog/announced", "read"),
    ("GET", "/api/v1/updates/catalog/doubts", "read"),
    ("GET", "/api/v1/updates/catalog/runs", "read"),
    ("GET", "/api/v1/updates/catalog/runs/{update_id}", "read"),
    ("POST", "/api/v1/updates/catalog/runs/{update_id}/undo", "admin"),
    ("GET", "/api/v1/updates/catalog/repair", "read"),
    ("POST", "/api/v1/updates/catalog/repair", "admin"),
    ("POST", "/api/v1/updates/catalog/repair/answers", "admin"),
    ("POST", "/api/v1/updates/catalog/answers/{answer_id}/undo", "admin"),
    ("GET", "/api/v1/updates/catalog/repairs", "read"),
    ("GET", "/api/v1/updates/catalog/repairs/{repair_id}", "read"),
    ("POST", "/api/v1/updates/catalog/repairs/{repair_id}/undo", "admin"),
    ("GET", "/api/v1/updates/ban-lists", "read"),
    ("GET", "/api/v1/updates/ban-lists/{list_id}", "read"),
    ("POST", "/api/v1/updates/ban-lists/{list_id}/take-over", "admin"),
    ("POST", "/api/v1/updates/ban-lists/{list_id}/undo", "admin"),
    ("PATCH", "/api/v1/updates", "admin"),
    ("POST", "/api/v1/updates/run", "admin"),
    ("GET", "/api/v1/jobs", "read"),
    ("GET", "/api/v1/jobs/J", "read"),
    ("POST", "/api/v1/jobs/J/cancel", "admin"),
    ("GET", "/api/v1/recovery", "read"),
    ("GET", "/api/v1/recovery/K.unsaved/file", "read"),
    ("POST", "/api/v1/recovery/K.unsaved/restore", "write"),
    ("DELETE", "/api/v1/recovery/K.unsaved", "admin"),
]
ORDER = ["read", "write", "admin"]


def test_every_new_route_enforces_its_scope(keyed):
    for method, path, needed in ROUTES:
        for scope in ORDER:
            response = keyed.client.request(method, path, headers={"Authorization": f"Bearer {keyed.keys[scope]}"})
            allowed = ORDER.index(scope) >= ORDER.index(needed)
            if allowed:
                assert response.status_code != 403, (method, path, scope, response.text)
            else:
                assert response.status_code == 403, (method, path, scope, response.status_code)
                # A read key's mutation is refused for lacking 'write' before 'admin' is checked.
                expected = "write" if scope == "read" and method != "GET" else needed
                assert response.json() == {"detail": f"Insufficient scope: requires '{expected}'", "code": "forbidden"}
        assert keyed.client.request(method, path).status_code == 401


def test_all_new_routes_are_listed_in_the_scope_table():
    """Every route of the new area modules appears in ROUTES, so none skips the scope test."""
    from src.api.auth import iter_routes

    def to_template(path: str) -> str:
        path = re.sub(r"\?.*$", "", path)
        path = path.replace("/collections/main.json", "/collections/{filename}").replace("Binder A", "{name:path}")
        path = path.replace("/purchases/cards/1", "/purchases/cards/{card_id}").replace("/purchases/PX", "/purchases/{order_id}")
        path = path.replace(SCAN, "{scan_id}").replace("/card-pictures/1", "/card-pictures/{card_id}")
        path = path.replace("/db/cards/1/", "/db/cards/{card_id}/")
        path = path.replace("/scan/X/", "/scan/{scan_id}/").replace("/images/89631139.jpg", "/images/{filename}")
        path = path.replace("/catalog/V/", "/catalog/{version}/").replace("/prices/V", "/prices/{version}")
        path = path.replace("/prices/own/card/1/v", "/prices/own/{key:path}")
        path = path.replace("/events/E", "/events/{event_id}").replace("/duels/D", "/duels/{duel_id}")
        path = path.replace("/suggestions/S/", "/suggestions/{suggestion_id}/").replace("/deck-proposals/P/", "/deck-proposals/{proposal_id}/")
        path = path.replace("/merges/x/", "/merges/{merge_id}/").replace("/deleted/x/", "/deleted/{deleted_id}/")
        path = path.replace("/jobs/J", "/jobs/{job_id}").replace("/recovery/K.unsaved", "/recovery/{name}")
        path = re.sub(r"/users/U(?=/|$)", "/users/{user_id}", path)
        path = re.sub(r"/users/deleted/Q(?=/|$)", "/users/deleted/{entry}", path)
        path = re.sub(r"/invitations/I$", "/invitations/{invitation_id}", path)
        return re.sub(r"/decks/X(?=/|$)", "/decks/{filename}", path)

    listed = {(method, to_template(path)) for method, path, _ in ROUTES}
    # R1-07: every area router route except those that existed before #571.
    from src.api.routes import AREA_ROUTERS

    present = {
        (method, route.path)
        for area in AREA_ROUTERS
        for route in iter_routes(area.routes)
        for method in getattr(route, "methods", None) or ()
    }
    assert present, "no area routes found"
    # The catalog area (#591) keeps its own scope table, tested in tests/test_catalog_overlay.py.
    from tests.test_catalog_overlay import CATALOG_SCOPE_TABLE
    # So do the scan session and Review, and ledger, sealed products and openings.
    from tests.test_ledger_api import LEDGER_SCOPE_TABLE
    from tests.test_exchange_rates import SCOPES as RATE_SCOPES
    from tests.test_money_entries import SCOPES as MONEY_SCOPES
    from tests.test_price_imports import IMPORT_ROUTES
    from tests.test_scan_lab import LAB_ROUTES
    from tests.test_set_pictures import SAMPLE_AND_SET_PICTURES
    from tests.test_scan_session_api import SCOPE_TABLE

    assert present - PRE_571_ROUTES - listed - set(CATALOG_SCOPE_TABLE) - set(LEDGER_SCOPE_TABLE) - set(MONEY_SCOPES) - set(RATE_SCOPES) - SCOPE_TABLE - LAB_ROUTES - IMPORT_ROUTES - SAMPLE_AND_SET_PICTURES == set()
    assert listed - present == set(), "ROUTES names a route that does not exist"


def test_a_legacy_storage_ending_in_image_is_read_only_when_no_shorter_name_wins(client, env, images):
    root = "/api/v1/collections/main.json/storage/"
    one = root + "Old%2FBox%2Fimage"
    env.pm.save_collection(Collection(name="Main", storage_definitions=[
        StorageDefinition(name="Old/Box/image"), StorageDefinition(name="Case"), StorageDefinition(name="Case/image")]), "main.json")
    assert client.get(root + "Gone/image").status_code == 404
    assert client.get(one).json()["name"] == "Old/Box/image"
    assert client.get(one).json()["card_count"] == 0
    assert client.post(f"{one}/image", content=PNG, headers={"Content-Type": "image/png"}).status_code == 200
    assert client.get(f"{one}/image").content == PNG
    assert client.get(root + "Case%2Fimage").status_code == 404
    assert client.post(root + "Case/image", content=PNG, headers={"Content-Type": "image/png"}).status_code == 200
    assert client.get(root + "Case%2Fimage").content == PNG
    assert client.patch(one, json={"name": "Legacy box"}).json()["name"] == "Legacy box"
    assert client.delete(root + "Case%2Fimage").status_code == 200
    assert client.get(root + "Case/image").content == PNG
