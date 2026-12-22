"""Reads a saved product page of Cardmarket: its price chart, its offers and which printing it is about.

A page can come from anywhere, and one made on purpose can keep a parser busy for minutes. So :func:`parse` never
searches back and forth, and :class:`PageReader` runs it in a process of its own that is ended when it takes too long.
Meanwhile the server answers everybody else.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

MAX_BYTES = 5 * 1024 * 1024  # a page with all its offers has about one
MAX_TAGS = 200_000  # each needs about a kilobyte of memory; ten times what a long page has
MAX_ENTRIES = 5000  # days of a chart, offers of a page
MAX_TEXT = 300
PAGE_SECONDS = 15.0
ALL_SECONDS = 60.0

READ_PAGE = "--read-price-page"

_RARITY = re.compile(r"\((?:V\.\d+\s*-\s*)?([^)]+(?:Rare|Ultra|Common|Ghost|Ultimate|Prismatic))\)", re.IGNORECASE)
_SAVED_FROM = "saved from url=("


class Unreadable(ValueError):
    """The text says why, for people."""


def _between(text: str, start: str, end: str, at: int = 0) -> str:
    """What stands between the next two marks."""
    begin = text.find(start, at)
    stop = text.find(end, begin + len(start)) if begin >= 0 else -1
    return text[begin + len(start):stop] if stop >= 0 else ""


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return 0.0


def _euros(text: str) -> float:
    """``1.234,56 €``. 0 if it is no price, or one in another currency."""
    digits = re.sub(r"€|EUR|\s", "", text)
    if "," in digits:
        digits = digits.replace(".", "").replace(",", ".")
    return _number(digits)


def _chart(page: str) -> List[Tuple[str, float]]:
    start = page.find("var myLineChart")
    chart = page.find("new Chart(", start) if start >= 0 else -1
    if chart < 0:
        return []
    body = _between(page, "{", "});", chart)
    labels, values = _between(body, '"labels":[', "]"), _between(body, '"data":[', "]")
    if not labels or not values:
        return []
    days = [label.strip().strip('"').strip() for label in labels.split(",", MAX_ENTRIES)[:MAX_ENTRIES]]
    return list(zip(days, [_number(value) for value in values.split(",", MAX_ENTRIES)[:MAX_ENTRIES]]))


def _text(element: Any) -> str:
    return element.get_text()[:MAX_TEXT].strip() if element else ""


def _offer(row: Any) -> Optional[Dict[str, Any]]:
    place = row.select_one('.seller-name .icon[aria-label^="Item location:"]')
    count = _text(row.select_one(".amount-container .item-count"))
    offer = {
        "seller_name": _text(row.select_one(".seller-name a")),
        "seller_location": place["aria-label"].replace("Item location: ", "")[:MAX_TEXT].strip() if place else "",
        "condition": _text(row.select_one(".article-condition .badge")),
        "first_edition": row.select_one('.st_SpecialIcon[aria-label="First Edition"]') is not None,
        "quantity": int(count) if count.isdecimal() and len(count) < 7 else 1,
        "comment": _text(row.select_one(".product-comments span.text-truncate")),
        "price": _euros(_text(row.select_one(".price-container .color-primary") or row.select_one(".mobile-offer-container .color-primary"))),
    }
    return offer if offer["seller_name"] and offer["price"] > 0 else None


def _about(soup: Any, page: str) -> Dict[str, str]:
    about: Dict[str, str] = {}
    title = soup.select_one("title")
    if title:
        about["title"] = _text(title)
    for name, value in zip(soup.select("dl.labeled dt", limit=100), soup.select("dl.labeled dd", limit=100)):
        key = {"Number": "number", "Printed in": "printed_in", "Rarity": "rarity"}.get(_text(name))
        if key == "rarity":
            icon = value.select_one("svg")
            words = icon and (icon.get("data-bs-original-title") or icon.get("aria-label"))
            about[key] = words[:MAX_TEXT] if words else _text(value)
        elif key:
            about[key] = _text(value)
    if not about.get("rarity"):
        found = _RARITY.search(about.get("title", ""))
        if found:
            about["rarity"] = found.group(1).strip()
    start = page.find(_SAVED_FROM)
    if start >= 0:  # the browser's own note: <!-- saved from url=(0056)https://... -->
        address = page[start + len(_SAVED_FROM):start + len(_SAVED_FROM) + 2000].partition(")")[2].split("-->")[0].split()
        if address and address[0].startswith(("https://", "http://")):
            about["url"] = address[0]
    return about


def parse(page: str) -> Dict[str, Any]:
    """``prices`` (day, euros), ``offers`` and ``card_info``. In time that grows with the length of the page."""
    data: Dict[str, Any] = {"prices": _chart(page), "offers": [], "card_info": {}}
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return data
    soup = BeautifulSoup(page, "html.parser")
    data["card_info"] = _about(soup, page)
    inside = set()  # rows in rows are no offers; looking through each of them again would take forever
    for row in soup.select("div.article-row"):
        if id(row) in inside:
            continue
        inside.update(id(one) for one in row.select("div.article-row"))
        offer = _offer(row)
        if offer:
            data["offers"].append(offer)
        if len(data["offers"]) >= MAX_ENTRIES:
            break
    return data


class PageReader:
    """One process for all pages of an import; ``with`` ends it."""

    def __init__(self) -> None:
        self._process: Optional[subprocess.Popen] = None
        self._until = time.monotonic() + ALL_SECONDS

    def __enter__(self) -> "PageReader":
        return self

    def __exit__(self, *_: Any) -> None:
        self._stop()

    def _stop(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            process.kill()
            process.wait()
            for pipe in (process.stdin, process.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass

    def parse(self, page: str) -> Dict[str, Any]:
        content = page.encode("utf-8", errors="replace")
        if len(content) > MAX_BYTES:
            raise Unreadable(f"This page is larger than {MAX_BYTES // 1024 ** 2} MB.")
        if page.count("<") > MAX_TAGS:
            raise Unreadable("This page has too many parts.")
        seconds = min(PAGE_SECONDS, self._until - time.monotonic())
        if seconds <= 0:
            raise Unreadable("Reading took too long. Import fewer pages at once.")
        if self._process is None:
            # In the packaged app ``sys.executable`` is the app itself; main.py handles this argument first.
            command = [sys.executable, READ_PAGE] if getattr(sys, "frozen", False) else [sys.executable, "-I", os.path.abspath(__file__)]
            try:
                self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as error:
                raise Unreadable(f"The page reader could not be started ({type(error).__name__}).") from None
        process = self._process
        timer = threading.Timer(seconds, process.kill)
        timer.start()
        try:
            process.stdin.write(len(content).to_bytes(8, "big") + content)
            process.stdin.flush()
            answer = process.stdout.readline()
        except OSError:
            answer = b""
        finally:
            timer.cancel()
        if not answer.endswith(b"\n"):
            self._stop()
            raise Unreadable("This page could not be read.")
        return json.loads(answer)


def serve() -> None:
    """What the process does until its input ends."""
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (int(ALL_SECONDS), int(ALL_SECONDS)))  # also when the app has crashed
    except (ImportError, ValueError, OSError):  # Windows has none
        pass
    while True:
        head = sys.stdin.buffer.read(8)
        if len(head) < 8:
            return
        page = sys.stdin.buffer.read(int.from_bytes(head, "big")).decode("utf-8", errors="replace")
        sys.stdout.buffer.write(json.dumps(parse(page)).encode() + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve()
