"""What only a real server process shows: connections, memory and stopping."""

import contextlib
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = {"X-OpenYuGi-Client": "web", "Content-Type": "application/json"}
SESSION = "/api/v1/session"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="stops the server with SIGTERM")


@pytest.fixture
def process(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    environment = {name: value for name, value in os.environ.items() if not name.startswith("OPENYUGI_")}
    with open(tmp_path / "output.txt", "w") as output:
        server = subprocess.Popen([sys.executable, "-B", str(ROOT / "tests" / "server_process.py"), str(port)],
                                  cwd=tmp_path, env={**environment, "OPENYUGI_REPO": str(ROOT), "OPENYUGI_AUTO_UPDATES": "off"},
                                  stdout=output, stderr=output)

    def connect() -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", port, timeout=30)

    def log() -> str:
        return (tmp_path / "output.txt").read_text()

    try:
        for _ in range(600):
            try:
                connection = connect()
                connection.request("GET", SESSION)
                response = connection.getresponse()
                assert response.status == 200 and response.read()
                break
            except OSError:
                assert server.poll() is None, log()
                time.sleep(0.1)
        else:
            pytest.fail(log())
        connection.request("POST", SESSION, b'{"username": "admin", "password": "admin"}', WEB)
        signed_in = connection.getresponse()
        assert signed_in.status == 200 and signed_in.read()
        user = {**WEB, "Cookie": signed_in.headers["Set-Cookie"].partition(";")[0]}

        def wait_for(name: str) -> None:
            while not (tmp_path / name).exists():
                assert server.poll() is None, log()
                time.sleep(0.05)

        yield SimpleNamespace(server=server, port=port, connect=connect, log=log, folder=tmp_path, user=user,
                              wait_for=wait_for)
    finally:
        if server.poll() is None:
            server.kill()
        server.wait()


def _head(process, request: str, headers: dict) -> bytes:
    lines = [f"{request} HTTP/1.1", f"Host: 127.0.0.1:{process.port}", *(f"{name}: {value}" for name, value in headers.items())]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def _in_background(connection, *request):
    result = {}

    def run():
        try:
            connection.request(*request)
            response = connection.getresponse()
            result.update(status=response.status, body=response.read())
        except (OSError, http.client.HTTPException) as error:
            result["error"] = error

    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


# --------------------------------------------------------------------------- unexpected errors


def test_the_connection_survives_an_unexpected_error(process):
    connection = process.connect()
    connection.request("GET", "/api/v1/test/fail", headers=process.user)
    response = connection.getresponse()
    assert json.loads(response.read()) == {"detail": "Internal server error", "code": "internal_error"}
    assert response.status == 500 and "default-src 'self'" in response.headers["Content-Security-Policy"]
    used = connection.sock
    connection.request("POST", "/api/v1/test/body", b'{"next": 1}', process.user)
    response = connection.getresponse()
    assert response.status == 200 and json.loads(response.read()) == {"next": 1}
    assert connection.sock is used and used is not None
    assert "RuntimeError: on purpose" in process.log()


# --------------------------------------------------------------------------- large bodies


def _memory_kb(pid: int) -> int:
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)]))


def test_a_stranger_cannot_fill_the_memory(process):
    before = _memory_kb(process.server.pid)
    size = 200 * 1024 * 1024
    with socket.create_connection(("127.0.0.1", process.port), timeout=30) as raw:
        raw.sendall(_head(process, f"POST {SESSION}", {**WEB, "Content-Length": size}))
        assert raw.recv(100).startswith(b"HTTP/1.1 413")  # before a single byte of the body
        chunk = b"x" * (1024 * 1024)
        try:
            for _ in range(size // len(chunk)):
                raw.sendall(chunk)
        except OSError:
            pass  # hanging up would be fine too
    assert _memory_kb(process.server.pid) - before < 60 * 1024


@pytest.mark.parametrize("start", [b"GET / HTTP/1.1\r\nHost: x\r\nX: ", b"GET /"])
def test_headers_and_addresses_have_a_limit(process, start):
    with socket.create_connection(("127.0.0.1", process.port), timeout=10) as raw:
        raw.sendall(start)
        sent = 0
        with pytest.raises(OSError):  # refused: the server hangs up
            while sent < 8 * 1024 * 1024:
                sent += raw.send(b"x" * 16 * 1024)
                time.sleep(0.001)
    connection = process.connect()
    connection.request("GET", SESSION, headers={"X-Long": "x" * 32 * 1024})  # long, but still fine
    assert connection.getresponse().status == 200


# --------------------------------------------------------------------------- stopping


def test_a_long_change_is_finished_before_the_server_stops(process):
    thread, answer = _in_background(process.connect(), "POST", "/api/v1/test/save?seconds=4", None, process.user)
    time.sleep(0.5)
    process.server.send_signal(signal.SIGTERM)
    thread.join()
    assert answer == {"status": 200, "body": b'{"saved":true}'}
    process.server.wait(timeout=20)
    assert (process.folder / "saved.txt").read_text() == "saved"
    assert "as soon as these changes are finished: POST /api/v1/test/save" in process.log()
    assert "cut off" not in process.log()


def test_an_edit_waiting_for_its_save_is_written_at_the_end(process):
    """Also if the request that makes the edit is still running when the server is told to stop."""
    thread, answer = _in_background(process.connect(), "POST", "/api/v1/test/edit?seconds=2", None, process.user)
    time.sleep(0.5)
    process.server.send_signal(signal.SIGTERM)
    thread.join()
    assert answer["status"] == 200 and not (process.folder / "edit.txt").exists()
    process.server.wait(timeout=20)
    assert (process.folder / "edit.txt").read_text() == "edited"


def test_idle_and_live_connections_do_not_hold_up_the_server(process):
    from websockets.sync.client import connect

    idle = process.connect()
    idle.request("GET", SESSION)
    idle.getresponse().read()
    headers = {"Cookie": process.user["Cookie"]}
    address = f"127.0.0.1:{process.port}"
    with connect(f"ws://{address}/api/v1/test/live", additional_headers=headers, origin=f"http://{address}") as live:
        assert live.recv() == "hello"
        process.server.send_signal(signal.SIGTERM)
        process.server.wait(timeout=20)
    assert "cut off" not in process.log()


def test_whoever_waits_for_news_does_not_hold_up_the_server(process):
    """The real live channel hears of a change, and both ways to listen end with the server."""
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    def ask(method, path, body=None):
        connection = process.connect()
        connection.request(method, path, body, process.user)
        return json.loads(connection.getresponse().read())

    position = ask("GET", SESSION)["live"]
    address = f"127.0.0.1:{process.port}"
    with connect(f"ws://{address}/api/v1/live", additional_headers={"Cookie": process.user["Cookie"]},
                 origin=f"http://{address}") as channel:
        channel.send(json.dumps({"subscribe": ["collection"], "resume": position}))
        assert json.loads(channel.recv())["type"] == "ready"
        ask("POST", "/api/v1/collections", b'{"name": "Fresh"}')
        assert json.loads(channel.recv(timeout=10))["topic"] == "collection:Fresh.json"
        address = f"/api/v1/live/poll?after={ask('GET', SESSION)['live']['seq']}&server_id={position['server_id']}&topics=jobs"
        thread, answer = _in_background(process.connect(), "GET", address, None, process.user)
        time.sleep(0.5)
        started = time.monotonic()
        process.server.send_signal(signal.SIGTERM)
        with pytest.raises(ConnectionClosed):
            while True:
                channel.recv(timeout=10)
        process.server.wait(timeout=20)
        thread.join()
    assert time.monotonic() - started < 1.0  # the limit for readers is 1 s in this test
    assert answer["status"] == 200
    assert "cut off" not in process.log()


def test_reading_and_silent_clients_are_cut_off_and_named(process):
    thread, answer = _in_background(process.connect(), "GET", "/api/v1/test/read", None, process.user)
    with socket.create_connection(("127.0.0.1", process.port)) as silent:
        silent.sendall(_head(process, "POST /api/v1/test/body", {**process.user, "Content-Length": "50"}) + b"{")
        process.wait_for("reading.txt")
        time.sleep(0.3)
        process.server.send_signal(signal.SIGTERM)
        process.server.wait(timeout=20)
    thread.join()
    assert answer.get("status") != 200
    log = process.log()
    assert "cut off: GET /api/v1/test/read" in log and "cut off: POST /api/v1/test/body" in log


def test_a_visitor_who_keeps_sending_does_not_hold_up_the_server(process):
    with socket.create_connection(("127.0.0.1", process.port)) as visitor:
        visitor.sendall(_head(process, f"POST {SESSION}", {**WEB, "Content-Length": "16000"}))
        time.sleep(0.5)  # the request has begun; a signal that comes before it finds nothing to cut off
        process.server.send_signal(signal.SIGTERM)
        for _ in range(200):
            try:
                visitor.sendall(b" ")
            except OSError:
                break
            if process.server.poll() is not None:
                break
            time.sleep(0.1)
        process.server.wait(timeout=10)  # it was cut off already; only the end of the process is slow on a busy computer
    assert f"cut off: POST {SESSION}" in process.log()


@pytest.mark.parametrize(("first", "second"), [(signal.SIGINT, signal.SIGINT), (signal.SIGTERM, signal.SIGTERM),
                                               (signal.SIGTERM, signal.SIGINT)])
def test_a_second_signal_ends_a_change_that_hangs(process, first, second):
    thread, _ = _in_background(process.connect(), "POST", "/api/v1/test/save?seconds=60", None, process.user)
    process.wait_for("saving.txt")
    process.server.send_signal(first)
    process.server.send_signal(first)  # one key press that arrives twice does not count as two
    time.sleep(1.5)
    assert process.server.poll() is None and "press Ctrl+C again" in process.log()
    process.server.send_signal(second)
    assert process.server.wait(timeout=5) == 1
    thread.join()
    assert "Stopped at once. Not finished, probably lost: POST /api/v1/test/save" in process.log()
    assert "Traceback" not in process.log() and not (process.folder / "saved.txt").exists()


def test_a_second_signal_names_edits_that_are_not_saved(process):
    connection = process.connect()
    connection.request("POST", "/api/v1/test/edit?seconds=0", None, process.user)
    connection.getresponse().read()
    thread, _ = _in_background(process.connect(), "POST", "/api/v1/test/save?seconds=60", None, process.user)
    process.wait_for("saving.txt")
    process.server.send_signal(signal.SIGTERM)
    time.sleep(0.7)
    process.server.send_signal(signal.SIGTERM)
    process.server.wait(timeout=5)
    thread.join()
    assert "edits of x.json" in process.log()


# ------------------------------------------------------------------------------------- restoring a backup
def _ask(process, method, path, body=None, headers=None):
    connection = process.connect()
    connection.request(method, path, body, {**process.user, **(headers or {})})
    answer = connection.getresponse()
    text = answer.read()
    connection.close()
    return answer.status, json.loads(text) if text and "json" in answer.headers.get("Content-Type", "") else text, answer.headers


def _until(process, wanted, seconds=60):
    for _ in range(seconds * 10):
        try:
            status, body, headers = _ask(process, "GET", "/api/v1/collections")
            if wanted(status, body, headers):
                return status, body, headers
        except (OSError, http.client.HTTPException):
            pass
        assert process.server.poll() is None, process.log()
        time.sleep(0.1)
    pytest.fail(process.log())


def test_after_a_restore_nobody_sees_or_saves_old_data(process):
    """The server starts itself again, and a page from before can do nothing any more."""
    assert _ask(process, "POST", "/api/v1/collections", b'{"name": "Old"}')[0] in (200, 201)
    _, backup, headers = _ask(process, "GET", "/api/v1/backup/export?images=false&allow_pending_migration=true")
    old_page = {"X-OpenYuGi-Data": headers["X-OpenYuGi-Data"]}
    assert _ask(process, "POST", "/api/v1/collections", b'{"name": "Later"}')[0] in (200, 201)

    saving = threading.Thread(target=_ask, args=(process, "POST", "/api/v1/test/save?seconds=1.5"))
    saving.start()  # a change that is being made is finished before anything else happens
    process.wait_for("saving.txt")
    status, waiting, _ = _ask(process, "POST", "/api/v1/backup/restore?dry_run=false", backup, {"Content-Type": "application/zip"})
    assert status == 202 and waiting["restarts"]
    refused = []
    try:
        refused.append(_ask(process, "POST", "/api/v1/collections", b'{"name": "TooLate"}')[0])
    except (OSError, http.client.HTTPException):
        refused.append(503)
    assert refused == [503]
    saving.join()
    assert (process.folder / "saved.txt").exists()

    _, _, headers = _until(process, lambda status, _, headers: status == 200 and headers["X-OpenYuGi-Data"] != old_page["X-OpenYuGi-Data"])
    names = json.dumps(_ask(process, "GET", "/api/v1/collections")[1])
    assert "Old" in names and "Later" not in names and "TooLate" not in names
    last = _ask(process, "GET", "/api/v1/backup/restored")[1]["last"]
    assert last["ok"] and last["id"] == waiting["id"]
    assert (process.folder / last["kept_in"] / "collections" / "Later.json").exists()
    for method, body in (("GET", None), ("POST", b'{"name": "FromAnOldPage"}')):
        status, answer, _ = _ask(process, method, "/api/v1/collections", body, old_page)
        assert (status, answer["code"]) == (409, "data_replaced")
    assert not (process.folder / "data" / "collections" / "FromAnOldPage.json").exists()

    for there, gone in (("Later", "\n"), ("Old", "Later")):  # back, and forward again
        name = headers["X-OpenYuGi-Data"]
        status, waiting, _ = _ask(process, "POST", "/api/v1/backup/go-back", json.dumps({"folder": last["kept_in"]}).encode())
        assert status == 202 and waiting["restarts"], waiting
        _, _, headers = _until(process, lambda status, _, headers: status == 200 and headers["X-OpenYuGi-Data"] != name)
        names = json.dumps(_ask(process, "GET", "/api/v1/collections")[1])
        assert there in names and gone not in names
        last = _ask(process, "GET", "/api/v1/backup/restored")[1]["last"]
        assert last["ok"] and last["mode"] == "back" and last["id"] == waiting["id"] and last["can_go_back"]
    assert "Traceback" not in process.log()
    process.server.send_signal(signal.SIGTERM)  # still the same process for whoever started it
    assert process.server.wait(30) in (0, -signal.SIGTERM)


def test_an_edit_or_a_job_after_a_restore_brings_nothing_old_back(process):
    """Everything the server had in memory is gone: cards, own ban lists, preferences, and a job in the middle of a step."""
    data = process.folder / "data"

    def ok(method, path, body=None):
        status, answer, headers = _ask(process, method, f"/api/v1{path}", None if body is None else json.dumps(body).encode())
        assert status in (200, 201), (path, answer, process.log()[-3000:])
        return answer, headers

    def card(number):
        return next(c for c in json.loads((data / "db" / "card_db.json").read_text()) if c["id"] == number)

    (data / "db").mkdir(exist_ok=True)
    cards = [{"id": number, "name": f"Card {number}", "type": "Spell Card", "frameType": "spell", "desc": "First"} for number in (1, 2)]
    (data / "db" / "card_db.json").write_text(json.dumps(cards))
    (data / "db" / "sets.json").write_text("{}")
    ok("PUT", "/banlists/Mine", {"cards": {"1": "Limited"}})
    ok("PATCH", "/preferences", {"guest": True})
    backup, headers = ok("GET", "/backup/export?images=false&allow_pending_migration=true")
    cards[0]["name"] = "Later name"  # an update after the backup, which the server then has in memory
    (data / "db" / "card_db.json").write_text(json.dumps(cards))
    ok("PATCH", "/db/cards/1", {"desc": "Later text"})
    ok("PUT", "/banlists/Mine", {"cards": {"1": "Forbidden"}})
    ok("PATCH", "/preferences", {"guest": False})
    assert ok("GET", "/db/cards/1")[0]["name"] == "Later name"
    ok("POST", "/test/job")
    process.wait_for("job.txt")

    status, _, _ = _ask(process, "POST", "/api/v1/backup/restore?dry_run=false", backup, {"Content-Type": "application/zip"})
    assert status == 202
    _until(process, lambda status, _, new: status == 200 and new["X-OpenYuGi-Data"] != headers["X-OpenYuGi-Data"])
    ok("PATCH", "/db/cards/2", {"desc": "Edited"})  # would write everything that is in memory
    ok("PATCH", "/preferences", {"recent_storages": ["Box"]})
    ok("PUT", "/banlists/Other", {"cards": {"2": "Limited"}})
    time.sleep(3.5)  # the job would have ended its step by now
    shown = {number: ok("GET", f"/db/cards/{number}")[0] for number in (1, 2)}
    assert (card(1)["name"], shown[1]["name"], shown[1]["desc"], shown[2]["desc"]) == ("Card 1", "Card 1", "First", "Edited")
    assert "Later" not in (data / "db" / "overlay.json").read_text()
    assert ok("GET", "/preferences")[0]["guest"] is True and ok("GET", "/banlists/Mine")[0]["cards"] == {"1": "Limited"}
    assert not list(data.glob("job-*.txt"))
    assert not [job for job in ok("GET", "/jobs")[0]["jobs"] if job["kind"] == "test_long"]


def test_data_replaced_from_outside_is_noticed(process):
    """``python -m src.cli backup restore`` although the server runs."""
    assert _ask(process, "POST", "/api/v1/collections", b'{"name": "Old"}')[0] in (200, 201)
    _, backup, headers = _ask(process, "GET", "/api/v1/backup/export?images=false&allow_pending_migration=true")
    (process.folder / "b.zip").write_bytes(backup)
    assert _ask(process, "POST", "/api/v1/collections", b'{"name": "Later"}')[0] in (200, 201)
    done = subprocess.run([sys.executable, "-m", "src.cli", "backup", "restore", str(process.folder / "b.zip"), "--yes", "--data-dir",
                           str(process.folder / "data")], cwd=process.folder, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True)
    assert done.returncode == 0, done.stderr
    try:
        assert _ask(process, "POST", "/api/v1/collections", b'{"name": "TooLate"}')[0] == 503
    except (OSError, http.client.HTTPException):
        pass
    old = headers["X-OpenYuGi-Data"]
    _until(process, lambda status, _, headers: status == 200 and headers["X-OpenYuGi-Data"] != old)
    names = json.dumps(_ask(process, "GET", "/api/v1/collections")[1])
    assert "Old" in names and "Later" not in names and "TooLate" not in names


@pytest.mark.parametrize("after, child_too", [(0.4, False), (0.7, True), (1.0, False), (1.3, True), (1.8, False)])
def test_a_server_killed_while_it_restores_and_started_again_has_all_or_nothing(tmp_path, after, child_too):
    """The process that restores can outlive its server. The next server then waits for it, and says so."""
    from src.core import waiting_restore
    from src.services import backup_service

    data, files = tmp_path / "data", 500
    (data / "collections").mkdir(parents=True)

    def fill(count, note):
        for number in range(count):
            (data / "collections" / f"C{number}.json").write_text(json.dumps({"name": f"C{number}", "description": note, "cards": []}))

    fill(files, "new")
    backup_service.export_bundle(str(tmp_path / "b.zip"), str(data), check_overlay=False)
    shutil.rmtree(data / "collections")
    (data / "collections").mkdir()
    fill(20, "old")
    waiting_restore.put(str(tmp_path / "b.zip"), str(data), "replace", False, {"kind": "user", "name": "admin"})
    waiting_restore.let_go()

    environment = {name: value for name, value in os.environ.items() if not name.startswith("OPENYUGI_")}
    said, servers = set(), []

    def start():
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with open(tmp_path / "output.txt", "a") as output:
            servers.append(subprocess.Popen([sys.executable, "-B", str(ROOT / "main.py"), "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
                                            cwd=tmp_path, env={**environment, "OPENYUGI_AUTO_UPDATES": "off"}, stdout=output, stderr=output))
        return port

    try:
        start()
        time.sleep(after)
        children = subprocess.run(["pgrep", "-P", str(servers[0].pid)], capture_output=True, text=True).stdout.split()
        servers[0].kill()
        servers[0].wait()
        for child in children if child_too else ():
            with contextlib.suppress(ProcessLookupError):  # it was finished
                os.kill(int(child), signal.SIGKILL)
        port = start()
        for _ in range(600):
            assert servers[1].poll() is None, (tmp_path / "output.txt").read_text()
            try:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                connection.request("GET", SESSION)
                answer = connection.getresponse()
                body = json.loads(answer.read())
                if answer.status == 200:
                    break
                assert answer.status == 503 and answer.headers["X-OpenYuGi-Restarting"], body
                said.add(body["detail"])
            except OSError:
                pass
            time.sleep(0.05)
        else:
            pytest.fail((tmp_path / "output.txt").read_text())
        notes = [json.loads(path.read_text())["description"] for path in (data / "collections").glob("*.json")]
        assert notes == ["new"] * files
        last = waiting_restore.result(str(data))
        assert last["ok"] and last["files"] == files and len(list((tmp_path / last["kept_in"] / "collections").glob("*.json"))) == 20
        assert all(text.startswith("Restoring, please wait.") for text in said)
    finally:
        for server in servers:
            server.kill()
            server.wait()


def test_a_restore_that_stands_still_names_its_process_and_goes_on_once_that_is_ended(tmp_path):
    from src.core import waiting_restore
    from src.services import backup_service

    data, files = tmp_path / "data", 3000
    (data / "collections").mkdir(parents=True)
    for number in range(files):
        (data / "collections" / f"C{number}.json").write_text(json.dumps({"name": f"C{number}", "cards": []}))
    backup_service.export_bundle(str(tmp_path / "b.zip"), str(data), check_overlay=False)
    waiting_restore.put(str(tmp_path / "b.zip"), str(data), "replace", False, {"kind": "user", "name": "admin"})
    waiting_restore.let_go()
    progress = Path(waiting_restore.folder_of(str(data))) / waiting_restore.PROGRESS
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def ask():
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", SESSION)
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read())

    environment = {name: value for name, value in os.environ.items() if not name.startswith("OPENYUGI_")}
    with open(tmp_path / "output.txt", "w") as output:
        server = subprocess.Popen([sys.executable, "-B", str(ROOT / "main.py"), "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
                                  cwd=tmp_path, env={**environment, "OPENYUGI_AUTO_UPDATES": "off"}, stdout=output, stderr=output)
    try:
        for _ in range(3000):
            now = json.loads(progress.read_text())
            if now["done"]:
                break
            time.sleep(0.01)
        child = now["process"]
        assert str(child) in subprocess.run(["pgrep", "-P", str(server.pid)], capture_output=True, text=True).stdout.split()
        os.kill(child, signal.SIGSTOP)
        time.sleep(0.2)
        assert "minutes" not in ask()[1]["detail"]
        os.utime(progress, (time.time() - 6 * 60,) * 2)
        status, body = ask()
        assert status == 503 and "Nothing has moved for 6 minutes" in body["detail"] and f"process {child} " in body["detail"]
        os.kill(child, signal.SIGKILL)
        for _ in range(600):
            with contextlib.suppress(OSError):
                if ask()[0] == 200:
                    break
            time.sleep(0.05)
        assert waiting_restore.result(str(data))["ok"] and len(list((data / "collections").glob("*.json"))) == files
    finally:
        server.kill()
        server.wait()
