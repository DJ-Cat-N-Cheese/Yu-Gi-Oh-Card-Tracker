"""What only a real server process shows: connections, memory and stopping."""

import http.client
import json
import os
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
