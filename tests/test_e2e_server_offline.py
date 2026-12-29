"""The server of the browser tests has no internet, and neither have the processes it starts (the jobs of updates)."""

import os
import subprocess
import sys
from pathlib import Path

E2E = Path(__file__).resolve().parent.parent / "web" / "e2e"


def test_a_process_of_the_test_server_looks_up_no_address(monkeypatch):
    monkeypatch.syspath_prepend(str(E2E))
    import server

    monkeypatch.setenv("PYTHONPATH", "")
    server._hand_on()
    ask = "import socket\ntry:\n    socket.getaddrinfo('example.org', 443)\nexcept OSError as error:\n    print(error)"
    done = subprocess.run([sys.executable, "-c", ask], env=dict(os.environ), capture_output=True, text=True, timeout=60)
    assert "no internet" in done.stdout, done.stderr
