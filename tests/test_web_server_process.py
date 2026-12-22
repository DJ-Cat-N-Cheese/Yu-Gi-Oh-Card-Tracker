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
