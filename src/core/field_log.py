"""What happened and how long it took, to look into a rare case afterwards: ``logs/events.log`` and ``logs/scan.log``.

One JSON object per line. Nothing personal is written: no names of cards, sets, collections, storage places or decks,
no amounts, no addresses of the network and no accounts. Routes are written as patterns. Nothing is sent anywhere.

Writing never fails and never waits: lines go into a bounded queue that one thread writes, and on a full disk or a
full queue they are lost. Each file is at most :data:`SIZE` bytes and has :data:`BACKUPS` older ones, so both logs
together take at most 20 MB.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any, Dict, Optional

SIZE = 2 * 1024 * 1024
BACKUPS = 4
LINE = 1000  # characters; longer lines are cut to their kind
NAMES = ("events", "scan")

# Of the request being answered: ``{"id": ..., "code": ...}``. Threads that the request starts see the same.
current: ContextVar[Optional[Dict[str, Any]]] = ContextVar("openyugi_field_log", default=None)

_queue: "queue.Queue[Optional[tuple[str, str]]]" = queue.Queue(maxsize=2000)
_thread: Optional[threading.Thread] = None
_handlers: Dict[str, "_Quiet"] = {}


class _Quiet(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:  # a full disk: the line is lost, silently
        pass


def start(folder: str = "logs") -> None:
    """Without this call nothing is written, so tests and tools leave no files."""
    global _thread
    stop()
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return
    for name in NAMES:
        _handlers[name] = _Quiet(os.path.join(folder, f"{name}.log"), maxBytes=SIZE, backupCount=BACKUPS,
                                 encoding="utf-8", delay=True)
    _thread = threading.Thread(target=_write_lines, name="field-log", daemon=True)
    _thread.start()


def stop() -> None:
    global _thread
    if _thread:
        _write_tallies(every=True)
        _queue.put(None)
        _thread.join(5.0)
        _thread = None
    for handler in _handlers.values():
        handler.close()
    _handlers.clear()


def flush() -> None:
    """Until everything written so far is in the files, also what is still being counted."""
    if _thread:
        _write_tallies(every=True)
        _queue.join()


def active() -> bool:
    return _thread is not None


def note(**facts: Any) -> None:
    """Add to what is logged about the request being answered."""
    if (request := current.get()) is not None:
        request.update(facts)


_tallies: Dict[tuple, list] = {}  # (kind, log, facts) -> [number, since, when due]
_tally_lock = threading.Lock()


def count(kind: str, number: int = 1, *, log: str = "events", **facts: Any) -> None:
    """For what may happen very often: one line a minute for each ``kind`` and ``facts``, with how many and since when."""
    if not _thread or number <= 0:
        return
    with _tally_lock:
        key = (kind, log, tuple(sorted(facts.items())))
        if key not in _tallies and len(_tallies) >= 100:
            key = (kind, log, ())
        entry = _tallies.setdefault(key, [0, datetime.now(timezone.utc).isoformat(timespec="milliseconds"), time.monotonic() + 60])
        entry[0] += number


def _write_tallies(every: bool = False) -> None:
    with _tally_lock:
        due = [key for key, entry in _tallies.items() if every or time.monotonic() >= entry[2]]
        found = [(key, _tallies.pop(key)) for key in due]
    for (kind, log, facts), (number, since, _) in found:
        write(kind, log=log, n=number, since=since, **dict(facts))


def write(kind: str, *, log: str = "events", **facts: Any) -> None:
    """One line. ``facts`` that are ``None`` are left out."""
    if not _thread:
        return
    try:
        request = current.get()
        line = {"t": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "v": server_version(), "k": kind,
                **({"id": request["id"]} if request else {}), **{key: value for key, value in facts.items() if value is not None}}
        text = json.dumps(line, separators=(",", ":"), default=lambda _value: "?")
        if len(text) > LINE:
            text = json.dumps({"t": line["t"], "v": line["v"], "k": kind, "cut": len(text)}, separators=(",", ":"))
        _queue.put_nowait((log, text))
    except Exception:  # logging never makes anything fail
        pass


def _write_lines() -> None:
    while True:
        try:
            entry = _queue.get(timeout=5.0)
        except queue.Empty:
            _write_tallies()
            continue
        try:
            if entry is None:
                return
            log, text = entry
            if handler := _handlers.get(log):
                handler.handle(logging.makeLogRecord({"msg": text, "levelno": logging.INFO}))
        except Exception:
            pass
        finally:
            _queue.task_done()
        _write_tallies()


_version: Optional[str] = None


def server_version() -> str:
    """The commit that runs, read from ``.git``; ``?`` without one."""
    global _version
    if _version is None:
        _version = _commit(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))) or "?"
    return _version


def _commit(root: str) -> Optional[str]:
    def read(path: str) -> str:
        with open(path, encoding="utf-8") as file:
            return file.read().strip()

    try:
        git = os.path.join(root, ".git")
        if os.path.isfile(git):  # a worktree
            git = os.path.join(root, read(git).split("gitdir:", 1)[1].strip())
        head = read(os.path.join(git, "HEAD"))
        if head.startswith("ref: "):
            ref = head[5:]
            common = os.path.join(git, read(os.path.join(git, "commondir"))) if os.path.exists(os.path.join(git, "commondir")) else git
            try:
                head = read(os.path.join(common, ref))
            except OSError:
                head = next(line.split()[0] for line in read(os.path.join(common, "packed-refs")).splitlines() if line.endswith(ref))
        return head[:10] if re.fullmatch(r"[0-9a-f]{40}", head) else None
    except (OSError, IndexError, StopIteration):
        return None


def web_build() -> str:
    """The build of the web app that is served, as the page says it of itself (``buildOf`` in web/src/api/reportSender.ts):
    the name of its main file, without the "index-" that the build of the browser tests puts before it."""
    try:
        index = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "dist", "index.html")
        with open(index, encoding="utf-8") as file:
            found = re.search(r'<script type="module"[^>]* src="/assets/(?:index-)?([A-Za-z0-9_-]+)\.js"', file.read())
        return found[1] if found else "?"
    except OSError:
        return "?"


class Budget:
    """At most ``most`` per ``seconds``; what goes beyond is counted."""

    def __init__(self, most: int, seconds: float = 60.0) -> None:
        self.most, self.seconds = most, seconds
        self.since, self.used, self.dropped = 0.0, 0, 0
        self._lock = threading.Lock()

    def take(self, wanted: int) -> int:
        with self._lock:
            now = time.monotonic()
            if now - self.since >= self.seconds:
                self.since, self.used = now, 0
            given = max(0, min(wanted, self.most - self.used))
            self.used += given
            self.dropped += wanted - given
            return given
