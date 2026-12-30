"""The logs for rare cases (``src/core/field_log.py``): private, bounded, harmless and connected."""

import json
import os
from types import SimpleNamespace

import pytest

from src.api import common
from src.core import field_log
from src.core import persistence
from src.core.models import Collection
from src.core.persistence import PersistenceManager
from src.services import scanning, set_products
from tests.scan_helpers import EngineError, Scanner, catalog, jpeg, seen, shows, value
from tests.web_helpers import WEB, server  # noqa: F401

API = "/api/v1"
TELLING = "Zyxxy Vault 98765.43 of Quorra"


@pytest.fixture
def logs(tmp_path):
    field_log.start(str(tmp_path / "logs"))
    yield tmp_path / "logs"
    field_log.stop()


def lines(logs, name="events"):
    field_log.flush()
    path = logs / f"{name}.log"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def app(server, tmp_path, monkeypatch, logs):  # noqa: F811
    async def cards():
        return catalog()["en"]

    scanner = Scanner(tmp_path)
    store = PersistenceManager(data_dir=str(tmp_path / "collections"))
    store.save_collection(Collection(name=TELLING, cards=[]), f"{TELLING}.json")
    monkeypatch.setattr(persistence, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(common, "persistence", store)
    monkeypatch.setattr(common, "card_database", cards, raising=False)
    monkeypatch.setattr(scanning, "scan_session", scanner.session)
    server.scanner, server.client, server.logs = scanner, server.browser(), logs
    server.client.headers.update(WEB)
    field_log.flush()
    for path in logs.glob("*.log"):  # the sign-in of the test itself
        path.unlink()
    field_log.start(str(logs))
    return server


def send(client, name="p1", picture=None, request="pagepress0001", **meta):
    return client.post(f"{API}/scan/captures", files={"frame": ("f.jpg", picture or jpeg(), "image/jpeg")},
                       data={"meta": json.dumps({"capture_id": name, "device_id": "phone", **meta})},
                       headers={"X-OpenYuGi-Request": request})


def report(client, *events, **batch):
    return client.post(f"{API}/app/reports", json={"page_id": "pageload0001", "build": "Ab3dE", "browser": "webkit",
                                                   "system": "ios", "events": list(events), **batch})


def test_nothing_is_written_until_it_is_started(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    field_log.write("x")
    assert not list(tmp_path.iterdir())


def test_a_press_can_be_followed_from_the_page_to_the_server(app):
    response = app.client.delete(f"{API}/collections/{TELLING}", headers={"X-OpenYuGi-Request": "pagepress0002", "If-Match": '"old"'})
    assert response.status_code >= 400
    assert report(app.client, {"kind": "change-refused", "at": 1, "request": "pagepress0002", "status": response.status_code,
                               "route": f"{API}/collections/{{filename}}", "method": "DELETE"}).status_code == 204
    request, told = lines(app.logs)
    assert (request["k"], request["id"], request["route"], request["status"]) == ("request", "pagepress0002", f"{API}/collections/{{filename}}", response.status_code)
    assert request["code"] == response.json()["code"] and request["ms"] >= 0 and request["v"]
    assert (told["of"], told["browser"], told["web"], told["k"]) == ("pagepress0002", "webkit", "Ab3dE", "change-refused")


def test_reading_is_written_only_if_it_fails(app):
    assert app.client.get(f"{API}/session").status_code == 200
    failed = app.client.get(f"{API}/collections/{TELLING}-missing").status_code
    assert failed >= 400
    (only,) = lines(app.logs)
    assert (only["method"], only["status"], only["route"]) == ("GET", failed, f"{API}/collections/{{filename}}")


def test_every_picture_has_a_line_that_says_why(app):
    app.scanner.engine.answers = [shows(seen("a", reason="rarity", rarity=value(None, options=("Common",)))), EngineError("timeout")] + [EngineError("timeout")] * 2
    assert send(app.client, "cap1", placement="x.1.1", began="laid", card=True, waited=3).json()["accepted"]
    app.scanner.work()
    assert send(app.client, "cap1", placement="x.1.1").json()["accepted"]  # the answer was lost
    send(app.client, "cap2", jpeg(9), placement="x.1.2")
    app.scanner.work()
    scan = lines(app.logs, "scan")
    first, again = scan[0], scan[1]
    assert (first["capture"], first["outcome"], first["question"], first["began"], first["placement"], first["own_line"]) == (
        "cap1", "needs_review", "rarity", "laid", "x.1.1", True)
    assert first["read_ms"] >= 0 and first["queued_ms"] >= 0 and first["taken"] < first["received"] and "rarity" in first["open"]
    assert (again["outcome"], again["id"]) == ("sent_again", "pagepress0001")
    assert [(one["capture"], one["outcome"], one["reason"]) for one in scan[2:]] == [
        ("cap2", "again", "timeout"), ("cap2", "again", "timeout"), ("cap2", "unread", "timeout")]


def test_a_second_line_of_the_same_card_names_the_first(app):
    app.scanner.engine.answers = [shows(seen("a")), shows(seen("b"))]
    for number, name in enumerate(("cap1", "cap2"), 1):
        send(app.client, name, jpeg(number), placement=f"x.1.{number}", began="laid", card=True)
        app.scanner.work()
    first, second = lines(app.logs, "scan")
    assert "same_card_as" not in first and second["same_card_as"] == first["item"] != second["item"]


def test_a_refused_picture_says_why(app):
    app.client.patch(f"{API}/scan/session", json={"paused": True})
    assert send(app.client).json() == {"accepted": False, "reason": "paused", "queue": 0, "item_id": None}
    (only,) = lines(app.logs, "scan")
    assert (only["outcome"], only["reason"], only["id"]) == ("refused", "paused", "pagepress0001")


@pytest.mark.parametrize("event", [
    {"kind": "anything"}, {"reason": "a b"}, {"reason": "x\nrequest"}, {"code": TELLING}, {"file": "../secret.js"},
    {"name": TELLING}, {"page": "/card/Quorra"}, {"capture": "a\n"}, {"error": "Error: Quorra"},
])
def test_a_report_takes_only_what_is_known(app, event):
    assert report(app.client, {"kind": "move", "at": 1, **event}).status_code == 422
    assert [one["k"] for one in lines(app.logs)] == ["request"]  # the refusal itself


def test_a_route_that_does_not_exist_is_not_written(app):
    assert report(app.client, {"kind": "change-lost", "at": 1, "route": "/api/v1/collections/Quorra"}).status_code == 204
    assert lines(app.logs)[-1]["route"] == "?"


def test_a_report_needs_the_same_sign_in_as_other_changes(app):
    del app.client.headers["X-OpenYuGi-Client"]
    assert report(app.client, {"kind": "move", "at": 1}).status_code == 403


def test_reports_are_limited_per_minute(app, monkeypatch):
    from src.api import routes_app
    monkeypatch.setattr(routes_app, "REPORT_BUDGET", field_log.Budget(3))
    for _ in range(3):
        assert report(app.client, *[{"kind": "move", "at": 1}] * 2).status_code == 204
    assert len(lines(app.logs)) == 3


def test_no_names_and_amounts_in_the_logs(app, caplog):
    card = catalog()["en"][0]
    telling = [TELLING, "Quorra", "98765", card.name, *(one.set_code for one in card.card_sets or []), "127.0.0.1", "testclient"]
    client = app.client
    client.post(f"{API}/collections", json={"name": "Quorra 98765"}, headers={"X-OpenYuGi-Request": "Quorra 98765"})
    client.post(f"{API}/collections/{TELLING}/cards", json={"card_id": card.id, "set_code": telling[4], "quantity": 98765})
    client.get(f"{API}/collections/{TELLING}-missing")
    client.post(f"{API}/storages", json={"name": TELLING, "type": "Box"})
    client.post(f"{API}/decks", json={"name": TELLING})
    client.patch(f"{API}/scan/session", json={"defaults": {"storage": TELLING}})
    app.scanner.engine.answers = [shows(seen("a"))]
    send(client, "cap1", card=True, place={"condition": "Near Mint", "storage": TELLING})
    app.scanner.work()
    report(client, {"kind": "page-error", "at": 1, "error": "TypeError", "file": "index-abc.js", "line": 3, "page": "/card/*"})
    field_log.flush()
    written = "".join(path.read_text() for path in app.logs.iterdir())
    assert written.count("\n") >= 6
    assert not [word for word in telling if word and word in written]


def test_the_files_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(field_log, "SIZE", 2000)
    field_log.start(str(tmp_path))
    for n in range(500):
        field_log.write("x", n=n)
        field_log.write("x", log="scan", n=n)
        if n % 100 == 0:
            field_log.flush()
    field_log.stop()
    files = list(tmp_path.iterdir())
    assert len(files) == 2 * (field_log.BACKUPS + 1)
    assert all(path.stat().st_size <= 2000 for path in files)


def test_a_full_disk_is_silent(tmp_path, monkeypatch, capsys):
    field_log.start(str(tmp_path))

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    for handler in field_log._handlers.values():
        monkeypatch.setattr(handler, "_open", full)
    field_log.write("x")
    field_log.flush()
    field_log.stop()
    assert capsys.readouterr().err == ""


def test_a_line_that_is_too_long_keeps_its_kind(logs):
    field_log.write("x", much="y" * 5000)
    (only,) = lines(logs)
    assert only["k"] == "x" and only["cut"] > 1000


def test_why_a_product_is_under_a_set_is_counted(logs, monkeypatch):
    monkeypatch.setattr(set_products, "_logged", {})
    set_products.products_of_sets([], [], {}, {}, [])
    set_products.products_of_sets([], [], {}, {}, [])
    assert [(one["k"], one["by_name"]) for one in lines(logs)] == [("set-products", 0)]


def test_the_version_is_the_commit():
    assert len(field_log.server_version()) == 10
