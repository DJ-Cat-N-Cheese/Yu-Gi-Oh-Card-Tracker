"""The server as a whole: start and stop, pages, pictures, errors, options, no NiceGUI."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main
from src.api.errors import error_body
from src.services import background, storage
from src.services.image_manager import image_manager
from src.services.ygo_api import ygo_service
from src.web import app as web_app
from src.web import media, pages
from tests.api_coverage_helpers import make_card
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

ROOT = Path(main.__file__).resolve().parent
JPEG = b"\xff\xd8\xff" + b"picture"


# --------------------------------------------------------------------------- no NiceGUI


def test_the_server_does_not_import_nicegui():
    mentions = re.compile(r"^\s*(import nicegui|from nicegui|from src\.ui|import src\.ui)", re.M)
    files = [ROOT / "main.py", ROOT / "build.py", *(ROOT / "src").rglob("*.py"), *(ROOT / "tests").rglob("*.py")]
    assert [str(f.relative_to(ROOT)) for f in files if mentions.search(f.read_text(encoding="utf-8"))] == []
    for name in ("requirements.txt", "requirements-test.txt"):
        assert "nicegui" not in (ROOT / name).read_text(encoding="utf-8")


def test_the_server_runs_where_nicegui_is_not_installed(tmp_path):
    code = ("import sys; sys.modules['nicegui'] = None\n"
            "from fastapi.testclient import TestClient\n"
            "import main\n"
            "with TestClient(main.app) as client:\n"
            "    print(client.get('/api/v1/session').json())\n")
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120,
                            env={**os.environ, "PYTHONPATH": str(ROOT), "OPENYUGI_OVERLAY_MIGRATION": "defer"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == ("{'signed_in': False, 'username': None, 'user_id': None, 'display_name': None, 'email': None, "
                                               "'role': None, 'registration': 'invite', 'default_password': False, 'live': None}")  # multi-user fields


# --------------------------------------------------------------------------- start, stop, options


def test_building_the_app_starts_nothing_and_the_lifespan_starts_and_stops_the_work(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls = []

    async def overlay():
        calls.append("overlay")

    def updates(step):
        async def run():
            calls.append(f"{step} updates")
        return run

    monkeypatch.setattr(web_app.audit, "recover", lambda: calls.append("recover"))
    monkeypatch.setattr(web_app.persistence, "finish_renames", lambda: calls.append("renames"))
    monkeypatch.setattr(web_app.catalog_updates.repair.operations, "recover", lambda: calls.append("operations"))
    monkeypatch.setattr(web_app.audit, "start_retry_worker", lambda: calls.append("retry"))
    monkeypatch.setattr(web_app.audit, "stop_retry_worker", lambda: calls.append("stop"))
    monkeypatch.setattr(web_app, "migrate_all", lambda _persistence: None)
    monkeypatch.setattr(web_app.ygo_service, "start_overlay_migration", overlay)
    monkeypatch.setattr(web_app, "update_scheduler", SimpleNamespace(start=updates("start"), stop=updates("stop")))
    monkeypatch.setattr(background, "_services", {})
    background.register("first", lambda: calls.append("start first"), lambda: calls.append("stop first"))
    background.register("second", updates("start second:"), updates("stop second:"))
    background.register("broken", lambda: 1 / 0, lambda: 1 / 0)
    app = web_app.create_app()
    assert calls == [] and not (tmp_path / "data").exists()
    with TestClient(app):
        assert calls == ["recover", "renames", "operations", "retry", "overlay", "start updates", "start first",
                         "start second: updates"] and (tmp_path / "data" / "images").is_dir()
    assert calls[-4:] == ["stop updates", "stop second: updates", "stop first", "stop"]


def test_a_failing_start_step_does_not_keep_the_server_down(monkeypatch, tmp_path, caplog):
    monkeypatch.chdir(tmp_path)

    async def overlay():
        pass

    def broken():
        raise OSError("disk")

    monkeypatch.setattr(web_app.audit, "recover", broken)
    monkeypatch.setattr(web_app, "migrate_all", lambda _persistence: None)
    monkeypatch.setattr(web_app.ygo_service, "start_overlay_migration", overlay)
    with TestClient(web_app.create_app()) as client:
        assert client.get("/api/v1/session").status_code == 200
    assert "Step failed: history recovery" in caplog.text


def test_options_come_from_the_command_line_then_the_environment(monkeypatch):
    monkeypatch.delenv("OPENYUGI_HOST", raising=False)
    monkeypatch.delenv("OPENYUGI_PORT", raising=False)
    options = main.parse_options([])
    assert (options.host, options.port, options.no_browser) == ("0.0.0.0", 8080, False)
    monkeypatch.setenv("OPENYUGI_HOST", "127.0.0.1")
    monkeypatch.setenv("OPENYUGI_PORT", "8110")
    options = main.parse_options([])
    assert (options.host, options.port) == ("127.0.0.1", 8110)
    assert main.parse_options(["--port", "9000", "--no-browser"]).port == 9000


def test_no_browser_window_without_a_screen(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("SSH_CONNECTION", "x")
    assert main.on_a_desktop() is False
    monkeypatch.delenv("SSH_CONNECTION")
    monkeypatch.setattr(main.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert main.on_a_desktop() is False
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(main.os, "getppid", lambda: 500)
    assert main.on_a_desktop() is True
    monkeypatch.setattr(main.os, "getppid", lambda: 1)  # a login service, which also starts it again after a crash
    assert main.on_a_desktop() is False


# --------------------------------------------------------------------------- pages


@pytest.fixture
def dist(tmp_path, monkeypatch):
    folder = tmp_path / "dist"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<title>app</title>")
    (folder / "icon.svg").write_text("<svg/>")
    (folder / "assets" / "index-abc.js").write_text("1")
    (tmp_path / "secret.txt").write_text("secret")
    monkeypatch.setattr(pages, "DIST_DIR", folder)
    return folder


def test_every_page_address_opens_the_app_without_signing_in(server, dist):
    client = server.browser(signed_in=False)
    for path in ("/", "/login", "/cards", "/cards/collection/Main.json", "/decks/My.Deck", "/index.html"):
        response = client.get(path)
        assert response.status_code == 200 and response.text == "<title>app</title>", path
        assert response.headers["cache-control"] == "no-cache"


def test_built_files_are_cached_by_their_name(server, dist):
    client = server.browser(signed_in=False)
    script = client.get("/assets/index-abc.js")
    assert "immutable" in script.headers["cache-control"] and "javascript" in script.headers["content-type"]
    assert client.get("/icon.svg").headers["cache-control"] == "no-cache"


def test_pages_and_json_are_compressed_and_pictures_are_not(server, dist, pictures):
    (dist / "assets" / "big-abc.js").write_text("const x = 1;" * 1000)
    (pictures / "images_dir" / "7.jpg").write_bytes(b"x" * 5000)
    client = server.browser()
    script = client.get("/assets/big-abc.js")
    assert script.headers["content-encoding"] == "gzip" and script.text == "const x = 1;" * 1000
    assert client.get("/api/openapi.json").headers["content-encoding"] == "gzip"
    assert "content-encoding" not in client.get("/assets/big-abc.js", headers={"Accept-Encoding": "identity"}).headers
    assert "content-encoding" not in client.get("/media/cards/7").headers


def test_missing_files_are_not_answered_with_the_app(server, dist):
    client = server.browser(signed_in=False)
    for path in ("/assets/old-version.js", "/assets/x", "/images/1.jpg", "/favicon.ico", "/.well-known/x", "/a.map"):
        assert client.get(path).status_code == 404, path


def test_a_page_address_may_end_like_a_file(server, dist):
    client = server.browser(signed_in=False)
    for path in ("/storage/Holos.jpg", "/decks/Locals/version.txt"):
        assert client.get(path).headers["content-type"].startswith("text/html"), path


@pytest.mark.parametrize("path", ["/%2e%2e/secret.txt", "/..%2fsecret.txt", "/assets/..%2f..%2fsecret.txt",
                                  "/%2fetc/passwd", "//etc/passwd", "/a%00b", "/" + "x" * 5000])
def test_pages_never_leave_their_folder(server, dist, path):
    response = server.browser(signed_in=False).get(path)
    assert "secret" not in response.text and "root:" not in response.text
    assert response.status_code in {200, 404}


def test_a_link_out_of_the_folder_is_not_followed(server, dist):
    (dist / "link.txt").symlink_to(dist.parent / "secret.txt")
    assert server.browser(signed_in=False).get("/link.txt").status_code == 404


def test_without_a_build_the_page_says_what_to_do(server, tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "DIST_DIR", tmp_path / "none")
    response = server.browser(signed_in=False).get("/")
    assert response.status_code == 503 and "npm run build" in response.text


def test_unknown_api_and_media_addresses_stay_json(server, dist):
    client = server.browser()
    for path in ("/api/v1/none", "/api", "/media/none"):
        response = client.get(path)
        assert response.status_code == 404 and response.json()["code"] == "not_found"
    assert client.get("/.well-known/appspecific/com.chrome.devtools.json").json() == {}


# --------------------------------------------------------------------------- pictures


@pytest.fixture
def pictures(tmp_path, monkeypatch):
    for name in ("images_dir", "sets_dir", "flags_dir"):
        folder = tmp_path / name
        folder.mkdir()
        monkeypatch.setattr(image_manager, name, str(folder))
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir()
    monkeypatch.setattr(storage, "STORAGE_IMG_DIR", str(storage_dir))
    monkeypatch.setattr(media, "missing_pictures", media.MissingPictures())
    return tmp_path


def test_a_picture_with_its_version_is_kept_and_otherwise_checked_again(server, pictures):
    path = pictures / "images_dir" / "7.jpg"
    for file in (path, pictures / "images_dir" / "7_high.jpg", pictures / "flags_dir" / "de.png",
                 pictures / "sets_dir" / "LOB.jpg", pictures / "storage" / "box.jpg"):
        file.write_bytes(JPEG)
    client, version = server.browser(), media.picture_version(str(path))
    fresh = client.get(f"/media/cards/7?v={version}")
    assert fresh.content == JPEG and fresh.headers["content-type"] == "image/jpeg"
    assert fresh.headers["cache-control"] == media.IMMUTABLE and fresh.headers["cache-control"].startswith("private")
    # A person can replace the picture of a set or a storage, and then it has to show at once.
    for address, kept in (("/media/cards/7", media.KEEP), ("/media/cards/7?size=large", media.KEEP), ("/media/flags/de", media.KEEP),
                          ("/media/cards/7?v=old", media.REVALIDATE), ("/media/sets/LOB", media.REVALIDATE), ("/media/storage/box.jpg", media.REVALIDATE)):
        response = client.get(address)
        assert response.headers["cache-control"] == kept, address
        assert client.get(address, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
    assert client.get("/media/cards/7", headers=server.bearer("read")).status_code == 200


def test_a_missing_picture_is_fetched_by_the_server_from_the_catalog(server, pictures, monkeypatch):
    asked = []
    card = make_card(7, "Blue-Eyes White Dragon", alt_image=8)

    async def load(language="en"):
        return [card]

    async def ensure(image_id, url, high_res=False):
        asked.append((image_id, url, high_res))
        path = image_manager.get_local_path(image_id, high_res)
        Path(path).write_bytes(JPEG)
        return path

    monkeypatch.setattr(ygo_service, "load_card_database", load)
    monkeypatch.setattr(ygo_service, "get_card", lambda card_id: card if card_id == 7 else None)
    monkeypatch.setattr(ygo_service, "get_card_index", lambda: {7: card})
    monkeypatch.setattr(image_manager, "ensure_image", ensure)
    client = server.browser()
    assert client.get("/media/cards/8").content == JPEG
    assert client.get("/media/cards/8").content == JPEG
    assert client.get("/media/cards/7?size=large").content == JPEG
    assert asked == [(8, "https://example.test/as.jpg", False), (7, "https://example.test/c.jpg", True)]
    # An id that is not in the catalog leads to no request.
    missing = client.get("/media/cards/999")
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store" and len(asked) == 2


def test_the_card_back(server, pictures, monkeypatch):
    path, asked = pictures / "card_back.jpg", []

    async def ensure():
        asked.append(1)
        return str(path) if path.exists() else None

    monkeypatch.setattr(image_manager, "ensure_card_back", ensure)
    client = server.browser()
    assert client.get("/media/card-back").status_code == client.get("/media/card-back").status_code == 404 and len(asked) == 1
    path.write_bytes(JPEG)
    media.missing_pictures.forget_failures()
    assert client.get("/media/card-back").content == JPEG


def test_the_picture_somebody_chose_for_a_set_is_shown_wherever_its_code_is(server, pictures, monkeypatch):
    name = "a" * 24 + ".jpg"

    async def info(code):
        return {"code": code, "picture": name}

    monkeypatch.setattr(media.ygo_service, "get_set_info", info)
    monkeypatch.setattr(media.image_manager, "sets_dir", str(pictures / "sets"))
    client = server.browser()
    assert client.get(f"/media/own-sets/{name}").status_code == 404
    (pictures / "sets" / "own").mkdir(parents=True)
    (pictures / "sets" / "own" / name).write_bytes(JPEG)
    assert client.get(f"/media/own-sets/{name}").content == client.get("/media/sets/LOB").content == client.get("/media/sets/LOB~legend-2").content == JPEG


@pytest.mark.asyncio
async def test_a_picture_is_fetched_once_and_failures_are_remembered():
    import asyncio

    calls, fetcher = [], media.MissingPictures()

    async def fails():
        calls.append(1)
        await asyncio.sleep(0.01)

    assert await asyncio.gather(*(fetcher.fetch("a", fails) for _ in range(5))) == [None] * 5
    assert await fetcher.fetch("a", fails) is None
    assert len(calls) == 1
    fetcher.forget_failures()
    await fetcher.fetch("a", fails)
    assert len(calls) == 2


@pytest.mark.parametrize("address", [
    "/media/cards/0", "/media/cards/abc", "/media/cards/..%2f7", "/media/cards/7?size=../x", "/media/sets/..", "/media/own-sets/..%2fsecret.txt",
    "/media/sets/a%2fb", "/media/sets/LOB~..", "/media/sets/LOB~a.b", "/media/flags/deu", "/media/flags/..", "/media/storage/..%2f..%2fsecret.txt",
    "/media/storage/.hidden.jpg", "/media/storage/Main.json", "/media/storage/link.jpg",
])
def test_pictures_never_leave_their_folder(server, pictures, address):
    (pictures / "secret.txt").write_text("secret")
    (pictures / "storage" / "Main.json").write_text("secret")
    (pictures / "storage" / ".hidden.jpg").write_text("secret")
    (pictures / "storage" / "link.jpg").symlink_to(pictures / "secret.txt")
    response = server.browser().get(address)
    assert response.status_code in {404, 422} and "secret" not in response.json().get("detail", "")


def test_storage_pictures_and_debug_files(server, pictures, monkeypatch):
    (pictures / "storage" / "box.png").write_bytes(b"png")
    client = server.browser()
    assert client.get("/media/storage/box.png").headers["content-type"] == "image/png"
    assert client.get("/media/debug/x.jpg").status_code == 404  # not registered unless switched on

    monkeypatch.chdir(pictures)
    (pictures / "debug").mkdir()
    (pictures / "debug" / "x.txt").write_text("scan")
    monkeypatch.setenv("OPENYUGI_ENABLE_DEBUG_STATIC", "1")
    with_debug = TestClient(web_app.create_app())
    admin, read = server.bearer("admin"), server.bearer("read")
    assert with_debug.get("/media/debug/x.txt", headers=admin).text == "scan"
    assert with_debug.get("/media/debug/x.txt", headers=read).status_code == 403
    assert with_debug.get("/media/debug/x.txt").status_code == 401
    assert with_debug.get("/media/debug/..%2fsecret.txt", headers=admin).status_code == 404


# --------------------------------------------------------------------------- errors


def test_errors_have_a_code_and_name_the_field(server):
    client = server.browser()
    response = client.post("/api/v1/keys", json={"name": "", "scope": "read"}, headers=WEB)
    body = response.json()
    assert response.status_code == 422 and body["code"] == "validation_failed" and body["field"] == "name"
    assert body["detail"][0]["loc"] == ["body", "name"]  # as before, for existing agents
    assert client.delete("/api/v1/keys/none", headers=WEB).json() == {"detail": "API key not found", "code": "not_found"}
    assert client.put("/api/v1/keys", headers=WEB).json()["code"] == "method_not_allowed"


def test_an_unexpected_error_does_not_reveal_anything(server, monkeypatch):
    admin = server.bearer("admin")

    def broken(*_):
        raise RuntimeError("/private/path")

    monkeypatch.setattr(server.keys, "list_keys", broken)
    response = TestClient(server.app, raise_server_exceptions=False).get("/api/v1/keys", headers=admin)
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error", "code": "internal_error"}


def test_an_object_as_detail_keeps_its_form_and_lifts_the_code():
    detail = {"code": "missing_values", "message": "Two prices are missing", "fields": ["price"],
              "problems": ["Pack 1 has no price"], "packs": 2}
    assert error_body(422, detail) == {"detail": detail, "code": "missing_values", "fields": ["price"],
                                       "problems": ["Pack 1 has no price"]}
    assert error_body(409, {"message": "x"})["code"] == "conflict"
    assert error_body(409, {"code": "inner"}, "own")["code"] == "own"


def test_the_api_keeps_the_routers_own_answers(server):  # noqa: F811
    client = server.browser()
    slash = client.get("/api/v1/collections/")
    assert slash.status_code == 307 and slash.headers["location"].endswith("/api/v1/collections")
    assert client.head("/api/v1/collections").status_code == 405
    assert client.delete("/media/cards/1", headers=WEB).status_code == 405
    for path in ("/api", "/api/", "/api/v1/nothing", "/media/nothing"):
        response = client.get(path)
        assert response.status_code == 404 and response.json()["code"] == "not_found", path
    assert client.get("/apixyz").headers["content-type"].startswith("text/html")  # a page address like any other


@pytest.mark.parametrize("path, body", [
    ("/collections", {"name": "Half \ud800"}),
    ("/ledger/transactions", {"note": "\ud800", "\udc00": 1}),
    ("/session", {"username": "\ud800", "password": "x"}),
])
def test_half_a_character_is_refused_with_an_answer_that_can_be_read(server, path, body):
    answer = server.browser().post(f"/api/v1{path}", content=json.dumps(body), headers={**WEB, "Content-Type": "application/json"})
    assert answer.status_code == 422
    assert answer.json()["code"] == "validation_failed"


def test_a_missing_package_is_named_with_the_command_that_installs_it(tmp_path):
    """After an update without installing the packages, or in the wrong Python environment."""
    (tmp_path / "uvicorn.py").write_text("raise ModuleNotFoundError('No module named uvicorn', name='uvicorn')")
    started = subprocess.run([sys.executable, str(ROOT / "main.py"), "--no-browser"], cwd=tmp_path, capture_output=True, text=True,
                             env={**os.environ, "PYTHONPATH": str(tmp_path)}, timeout=120)
    assert started.returncode == 1 and "Traceback" not in started.stderr
    assert "uvicorn is missing" in started.stderr and "-m pip install -r requirements.txt" in started.stderr
