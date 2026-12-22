"""Answers in the place of the app while a backup is restored before the app starts: what is going on, and how far it is.

Only the standard library: nothing of the app is loaded yet, and nothing here reads the data."""

from __future__ import annotations

import json
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Iterator, Optional, Tuple

RESTARTING = "X-OpenYuGi-Restarting"  # the web app then waits as for a server that is away, and shows the text
PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="2">
<meta name="viewport" content="width=device-width"><title>OpenYuGi</title>
<style>body{{font:16px system-ui;margin:20vh auto;max-width:28em;padding:0 1em;color-scheme:light dark}}</style></head>
<body><p role="status">{text}</p></body></html>"""


@contextmanager
def shown(address: Optional[Tuple[str, int]], text: Callable[[], str]) -> Iterator[None]:
    """While the block runs, ``address`` answers every request with ``text``. If the address is not free, nobody does."""

    class Answer(BaseHTTPRequestHandler):
        def answer(self) -> None:
            wants_page = "text/html" in self.headers.get("Accept", "") and self.command in ("GET", "HEAD")
            words = text()
            body = (PAGE.format(text=words) if wants_page else json.dumps({"detail": words, "code": "restarting"})).encode()
            self.send_response(503)
            for name, value in (("Content-Type", "text/html; charset=utf-8" if wants_page else "application/json"), ("Content-Length", str(len(body))),
                                ("Retry-After", "2"), ("Cache-Control", "no-store"), ("X-OpenYuGi-Nothing-Saved", "true"), (RESTARTING, "true"), ("Connection", "close")):
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = answer

        def log_message(self, *_: object) -> None:
            pass

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if address and ":" in address[0] else socket.AF_INET
        daemon_threads = True

        def server_bind(self) -> None:  # without asking for the name of this computer, which can take long
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind(self.server_address)
            self.server_name, self.server_port = str(self.server_address[0]), self.server_address[1]

        def handle_error(self, *_: object) -> None:  # somebody went away
            pass

    server = None
    if address:
        try:
            server = Server(address, Answer)
        except OSError:
            pass
    if server is None:
        yield
        return
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
