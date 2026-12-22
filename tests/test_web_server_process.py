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
                                  cwd=tmp_path, env={**environment, "OPENYUGI_REPO": str(ROOT)},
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
                assert connection.getresponse().status == 200
                break
            except OSError:
                assert server.poll() is None, log()
                time.sleep(0.1)
        else:
            pytest.fail(log())
        yield SimpleNamespace(server=server, port=port, connect=connect, log=log, folder=tmp_path)
    finally:
        if server.poll() is None:
            server.kill()
        server.wait()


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
    connection.request("GET", "/test/fail")
    response = connection.getresponse()
    assert json.loads(response.read()) == {"detail": "Internal server error", "code": "internal_error"}
    assert response.status == 500 and "default-src 'self'" in response.headers["Content-Security-Policy"]
    used = connection.sock
    connection.request("POST", "/test/body", b'{"next": 1}', WEB)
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
        raw.sendall(f"POST {SESSION} HTTP/1.1\r\nHost: x\r\nX-OpenYuGi-Client: web\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {size}\r\n\r\n".encode())
        assert raw.recv(100).startswith(b"HTTP/1.1 413")  # before a single byte of the body
        chunk = b"x" * (1024 * 1024)
        try:
            for _ in range(size // len(chunk)):
                raw.sendall(chunk)
        except OSError:
            pass  # hanging up would be fine too
    assert _memory_kb(process.server.pid) - before < 60 * 1024


# --------------------------------------------------------------------------- stopping


def test_a_long_change_is_finished_before_the_server_stops(process):
    thread, answer = _in_background(process.connect(), "POST", "/test/save?seconds=4")
    time.sleep(0.5)
    process.server.send_signal(signal.SIGTERM)
    thread.join()
    assert answer == {"status": 200, "body": b'{"saved":true}'}
    process.server.wait(timeout=20)
    assert (process.folder / "saved.txt").read_text() == "saved"
    assert "as soon as these changes are finished: POST /test/save" in process.log()
    assert "cut off" not in process.log()


def test_an_edit_waiting_for_its_save_is_written_at_the_end(process):
    """Also if the request that makes the edit is still running when the server is told to stop."""
    thread, answer = _in_background(process.connect(), "POST", "/test/edit?seconds=2")
    time.sleep(0.5)
    process.server.send_signal(signal.SIGTERM)
    thread.join()
    assert answer["status"] == 200 and not (process.folder / "edit.txt").exists()
    process.server.wait(timeout=20)
    assert (process.folder / "edit.txt").read_text() == "edited"


def test_idle_and_live_connections_do_not_hold_up_the_server(process):
    from websockets.sync.client import connect

    idle = process.connect()
    idle.request("POST", SESSION, b'{"username": "admin", "password": "admin"}', WEB)
    signed_in = idle.getresponse()
    signed_in.read()
    headers = {"Cookie": signed_in.headers["Set-Cookie"].partition(";")[0]}
    address = f"127.0.0.1:{process.port}"
    with connect(f"ws://{address}/test/live", additional_headers=headers, origin=f"http://{address}") as live:
        assert live.recv() == "hello"
        process.server.send_signal(signal.SIGTERM)
        process.server.wait(timeout=20)
    assert "cut off" not in process.log()


def test_reading_and_silent_clients_are_cut_off_and_named(process):
    thread, answer = _in_background(process.connect(), "GET", "/test/read")
    with socket.create_connection(("127.0.0.1", process.port)) as silent:
        silent.sendall(b"POST /test/body HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                       b"Content-Length: 50\r\n\r\n{")
        while not (process.folder / "reading.txt").exists():
            time.sleep(0.05)
        time.sleep(0.3)
        process.server.send_signal(signal.SIGTERM)
        process.server.wait(timeout=20)
    thread.join()
    assert answer.get("status") != 200
    log = process.log()
    assert "cut off: GET /test/read" in log and "cut off: POST /test/body" in log
