"""Reads the text of one PDF in a process of its own. Started by ``pdf.py``, in the packaged app through ``main.py``.

A PDF can be built to use endless time or memory. Here that ends this process, not the app.
Reads the file from standard input; answers with one JSON object.
"""

import io
import json
import os
import re
import sys
import threading
import time
from typing import Any, Callable, Optional

EXIT_MEMORY = 70
EXIT_TIME = 71


def _limit_time(seconds: float, wait: float) -> None:
    """``seconds`` of the processor, ``wait`` by the clock. ``pdf.py`` stops this process too, but only while the app is alive."""
    try:
        import resource

        whole = max(1, int(seconds) + 1)
        resource.setrlimit(resource.RLIMIT_CPU, (whole, whole))
    except (ImportError, ValueError, OSError):
        pass

    def watch() -> None:
        end = time.monotonic() + wait
        while time.process_time() < seconds and time.monotonic() < end:
            time.sleep(0.05)
        os._exit(EXIT_TIME)

    threading.Thread(target=watch, daemon=True).start()


def own_memory(status: str) -> Optional[int]:
    """Bytes from ``/proc/self/status``: the most this program used so far, or else what it uses now."""
    sizes = dict(re.findall(r"^(VmHWM|VmRSS):\s*(\d+) kB$", status, re.M))
    size = sizes.get("VmHWM") or sizes.get("VmRSS")
    return int(size) * 1024 if size else None


def _memory_meter() -> Callable[[], int]:
    """On Linux ``ru_maxrss`` starts with the size of the app that started this program, so it only helps out there."""
    import resource

    unit = 1 if sys.platform == "darwin" else 1024
    inherited = 0 if sys.platform == "darwin" else resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    def used() -> int:
        size = None
        if sys.platform != "darwin":
            try:
                with open("/proc/self/status", encoding="ascii", errors="replace") as handle:
                    size = own_memory(handle.read())
            except OSError:
                pass
        return size if size is not None else (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - inherited) * unit

    return used


def _limit_memory(limit: int) -> None:
    try:
        import resource
    except ImportError:  # Windows: the time limit and pypdf's own limits remain
        return
    try:
        resource.setrlimit(resource.RLIMIT_AS, (limit * 2, limit * 2))  # address space; macOS ignores it
    except (ValueError, OSError):
        pass
    used = _memory_meter()

    def watch() -> None:
        while True:
            if used() > limit:
                os._exit(EXIT_MEMORY)
            time.sleep(0.02)

    threading.Thread(target=watch, daemon=True).start()


def _read_fonts_once(pypdf: Any) -> None:
    """pypdf reads the letters of a font again on every page, which is nearly all of its work. One document, so the
    number of the table names it. If another pypdf is built differently, it only stays slow."""
    from pypdf.generic import IndirectObject

    read = getattr(getattr(pypdf, "_cmap", None), "_parse_to_unicode", None)
    if read is None:
        return
    known: dict = {}

    def once(font: Any, *more: Any, **named: Any) -> Any:
        if more or named:
            return read(font, *more, **named)
        table = font.raw_get("/ToUnicode") if "/ToUnicode" in font else None
        if not isinstance(table, IndirectObject):
            return read(font)
        key = (table.idnum, table.generation)
        if key not in known:
            known[key] = read(font)
        letters, numbers = known[key]
        return dict(letters), list(numbers)

    pypdf._cmap._parse_to_unicode = once


def main(max_pages: int, max_chars: int, max_memory: int, max_seconds: float, max_wait: float) -> dict:
    _limit_time(max_seconds, max_wait)
    _limit_memory(max_memory)
    import logging

    import pypdf

    _read_fonts_once(pypdf)
    logging.disable(logging.CRITICAL)
    try:
        reader = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read()))
        if reader.is_encrypted and not reader.decrypt(""):
            return {"error": "password"}
        pages = len(reader.pages)
        if pages > max_pages:
            return {"error": "pages", "pages": pages}
        parts, size, empty = [], 0, []
        for number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            if not text.strip():
                empty.append(number)
            size += len(text)
            if size > max_chars:
                return {"error": "text"}
            parts.append(text)
        return {"text": "\n".join(parts), "empty": empty}
    except MemoryError:
        os._exit(EXIT_MEMORY)
    except Exception as exc:  # whatever a broken file makes pypdf raise
        return {"error": "broken", "detail": type(exc).__name__}


def run(arguments: list) -> None:
    answer = main(*(int(value) for value in arguments[:3]), *(float(value) for value in arguments[3:5]))
    sys.stdout.buffer.write(json.dumps(answer).encode("ascii"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    run(sys.argv[1:])
