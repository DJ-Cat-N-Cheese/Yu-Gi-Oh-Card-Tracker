"""Match saved card pictures to their exact printing, one after the other (D8-05).

The handler of the ``scan_match`` job. It only reads the pictures. What it
finds goes to ``store``, which keeps the assignment and writes the history.
"""
import hashlib
import logging
import os
import re
import stat
from dataclasses import dataclass
from io import BytesIO
from typing import Any, Callable, Collection, Iterator, List, Optional, Protocol, Tuple

from src.services.scanner.core.crop import CropMatch
from src.services.scanner.core.engine import EngineError

logger = logging.getLogger(__name__)

# Raise it when the scanner reads better: open scans are then tried again, settled ones never.
MATCHER_VERSION = 1

# What the old scan page wrote: 12345678.jpg, 12345678(1).jpg
_NAME = re.compile(r"(\d{1,10})(?:\((\d{1,6})\))?\.(?:jpe?g|png|webp)", re.IGNORECASE)
_MOST_BYTES, _MOST_PIXELS = 20_000_000, 40_000_000


@dataclass(frozen=True)
class OldScan:
    name: str
    card_id: int
    sha256: str         # a file with new content is a new scan


class ScanStore(Protocol):
    """Kept by the server. ``save`` must give the same result when the same scan comes twice."""

    def settled(self, scan: OldScan, version: int) -> bool:
        """True if a printing is assigned, a person decided, or this version already left it open."""

    def save(self, scan: OldScan, match: CropMatch, version: int) -> None:
        """``certain``: assign it. Otherwise: list it with its suggestions."""


def find_scans(folder: str) -> List[Tuple[str, int]]:
    """File name and card number, in a fixed order. Other files are left alone."""
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    found = [(match[0], int(match[1]), int(match[2] or 0)) for match in map(_NAME.fullmatch, names) if match]
    return [(name, card) for name, card, _ in sorted(found, key=lambda one: (one[1], one[2], one[0]))]


def _read(path: str) -> Optional[bytes]:
    """The content of a regular file of sensible size. Links are not followed."""
    try:
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                         | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    with os.fdopen(handle, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MOST_BYTES:
            return None
        return file.read(_MOST_BYTES + 1)


def _decode(data: bytes):
    import cv2
    import numpy as np
    from PIL import Image

    try:
        with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as header:
            if header.width * header.height > _MOST_PIXELS:
                return None
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def _open(card_id: int, reason: str) -> CropMatch:
    return CropMatch("open", (reason,), card_id, *[None] * 8, ())


def make_handler(folder: str, engine, store: ScanStore,
                 owned: Callable[[int], Collection[str]] = lambda card_id: ()) -> Callable[[Any], Iterator[None]]:
    """The generator for the job runner. ``owned(card_id)``: variant IDs in the collection, for the order only."""

    def match_old_scans(job) -> Iterator[None]:
        scans = find_scans(folder)
        done = set()
        if job.position:
            names = [name for name, _ in scans]
            # Everything up to the last one. If that file is gone, start again: settled scans are skipped anyway.
            last = job.position.get("last")
            done = set(names[:names.index(last) + 1]) if last in names else set()
        job.total = len(scans)
        if not done:
            job.done = 0
        waiting, in_a_row, proven = [], 0, None     # not answered by the reader; the last picture that was
        for name, card_id in scans:
            if name in done:
                continue
            state = "skipped"
            data = _read(os.path.join(folder, name))
            if data is None:
                state = "unreadable"
            else:
                scan = OldScan(name, card_id, hashlib.sha256(data).hexdigest())
                if not store.settled(scan, MATCHER_VERSION):
                    try:
                        while True:
                            try:
                                match = _match(engine, data, card_id, owned)
                                break
                            except EngineError as error:
                                if error.code != "reader_preparing":
                                    raise
                                yield                   # it has an end of its own, then it is an outage
                    except EngineError as error:
                        if error.code == "reader_simple":
                            raise               # not for this picture alone: go on here when the better one is back
                        # An outage says nothing about the picture. Nothing is saved, and it is tried again.
                        logger.warning("Old scan has to wait (%s)", error.code)
                        waiting.append((name, card_id))
                        in_a_row += 1
                        if in_a_row >= 3:
                            raise               # it does not come back at the moment
                        yield
                        continue
                    in_a_row, proven = 0, (data, card_id)
                    store.save(scan, match, MATCHER_VERSION)
                    state = match.state
            job.counts[state] = job.counts.get(state, 0) + 1
            job.done += 1
            if not waiting:                     # a later start begins again at the first one that waits
                job.position = {"last": name}
            yield

        for name, card_id in waiting:
            data = _read(os.path.join(folder, name))
            if data is None:
                state = "unreadable"
            else:
                try:
                    match = _match(engine, data, card_id, owned)
                except EngineError as error:
                    # Is it this picture, or does the reader not work at all? One that it has read before tells.
                    if proven is None or error.code == "reader_simple":
                        raise
                    _match(engine, *proven, owned)
                    if engine.details()["simple"]:
                        raise                   # only the weaker reader works, and that proves nothing against it
                    try:
                        match = _match(engine, data, card_id, owned)    # the reader may have come back just now
                    except EngineError as again:
                        if again.code in ("reader_simple", "reader_preparing") or engine.details()["simple"]:
                            raise
                        logger.warning("Old scan not matched (%s)", again.code)
                        match = _open(card_id, "recognition_failed")
                store.save(OldScan(name, card_id, hashlib.sha256(data).hexdigest()), match, MATCHER_VERSION)
                state = match.state
            job.counts[state] = job.counts.get(state, 0) + 1
            job.done += 1
            yield
        if scans:
            job.position = {"last": scans[-1][0]}

    return match_old_scans


def _match(engine, data, card_id, owned) -> CropMatch:
    picture = _decode(data)
    if picture is None:
        return _open(card_id, "unreadable")
    try:
        return engine.match_crop(picture, card_id, owned(card_id))
    except ValueError:                  # too small, or a card the catalogue does not have
        return _open(card_id, "unknown_card_or_picture")
    except EngineError as error:
        if error.code != "recognition_failed":
            raise
        return _open(card_id, error.code)       # the program stumbled over this very picture
