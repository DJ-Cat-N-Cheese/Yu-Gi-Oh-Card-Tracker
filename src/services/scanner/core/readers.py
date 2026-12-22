"""Text readers. The core needs one that returns lines with their position; which one is a detail."""
import base64
import hashlib
import importlib.util
import json
import logging
import os
import selectors
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Protocol, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Line:
    text: str
    confidence: float
    corners: Tuple[float, ...]          # x, y of top left, top right, bottom right, bottom left
    others: Tuple[str, ...] = ()

    @property
    def readings(self) -> Tuple[str, ...]:
        return (self.text, *self.others)

    @property
    def left(self) -> float:
        return min(self.corners[::2])

    @property
    def top(self) -> float:
        return min(self.corners[1::2])

    @property
    def height(self) -> float:
        x, y = self.corners[::2], self.corners[1::2]
        return ((x[3] - x[0]) ** 2 + (y[3] - y[0]) ** 2) ** .5      # along the letters, also when tilted


class TextReader(Protocol):
    name: str

    def read(self, gray: np.ndarray) -> List[Line]: ...
    def close(self) -> None: ...


class ReaderUnavailable(RuntimeError):
    """No text reader can run here. ``code`` is stable; the text is for people."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# Seconds one picture may take. The engine waits for the reader exactly as long, so neither gives up while the other
# still works. Before its first answer macOS prepares the models for the helper, which may take minutes on a busy
# computer and begins again when it is interrupted; it may also refuse pictures for a while. In that time the helper is
# kept, and a refused one is asked again only after a pause.
PICTURE, PREPARING, ASK_AGAIN = 45., 300., 20.


def build_helper(folder: str) -> Optional[str]:
    """The text helper as a program of its own in ``folder``, built only when its source is new.

    macOS keeps the prepared models for a program it knows; a script would be a new one at every start.
    """
    source = Path(__file__).with_name("text_reader.swift")
    try:
        program = Path(folder) / f"text_reader-{hashlib.sha256(source.read_bytes()).hexdigest()[:16]}"
        if not program.is_file():
            Path(folder).mkdir(parents=True, exist_ok=True)
            partial = program.with_name(f".{program.name}.{os.getpid()}")
            try:
                subprocess.run(["/usr/bin/swiftc", "-O", str(source), "-o", str(partial)], check=True, timeout=180,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                os.replace(partial, program)
            finally:
                partial.unlink(missing_ok=True)
            for old in Path(folder).glob("text_reader-*"):
                if old != program:
                    old.unlink(missing_ok=True)
        return str(program)
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("Text helper not built, the script is used instead (%s)", type(error).__name__)
        return None


class AppleVisionReader:
    """A small helper process around macOS text recognition. It uses the Neural Engine.

    Only one helper runs at a time, and it ends with this reader. ``deadline`` (``time.monotonic``) is when whoever
    asked stops waiting. ``state``: ``cold``; ``preparing`` until the first answer, for five minutes at most; then
    ``ready``, or ``failing`` when that did not come or a helper follows one that failed.
    """
    name = "apple_vision"

    def __init__(self, folder: str = "", first_timeout: float = PREPARING, timeout: float = 10.):
        self._folder, self._first_timeout, self._timeout = folder, first_timeout, timeout
        self.deadline = float("inf")
        self._process: Optional[subprocess.Popen] = None
        self._warm, self._started, self._ask_after = False, 0., 0.
        self._first = True                  # nothing went wrong yet that waiting would not mend
        self._unsent, self._answer, self._owed = memoryview(b""), bytearray(), False
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        if self._process is None:
            return "cold"
        return "ready" if self._warm else "preparing" if self._first else "failing"

    @staticmethod
    def command(folder: str = "") -> Optional[List[str]]:
        """The installed app brings the helper along, ready built. From the source it is built here."""
        if sys.platform != "darwin":
            return None
        source = Path(__file__).with_name("text_reader.swift")
        if source.with_suffix("").is_file():
            return [str(source.with_suffix(""))]
        if not source.is_file() or not os.path.exists("/usr/bin/swift"):
            return None
        program = build_helper(folder) if folder else None
        return [program] if program else ["/usr/bin/swift", str(source)]

    def close(self) -> None:
        process, self._process = self._process, None
        self._warm, self._owed, self._ask_after = False, False, 0.
        if process:
            process.kill()
            process.wait(timeout=2)
            process.stdin.close()
            process.stdout.close()

    def _exchange(self, payload: bytes) -> list:
        if self._process is None:
            command = self.command(self._folder)
            if not command:
                raise ReaderUnavailable("reader_missing", "Text recognition of macOS is not available.")
            self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0)
            self._started = time.monotonic()
            for stream in (self._process.stdin, self._process.stdout):
                os.set_blocking(stream.fileno(), False)
        end = time.monotonic() + self._timeout if self._warm else self._started + self._first_timeout
        end = min(end, self.deadline)
        if self._owed:
            self._finish(end)               # the answer for a picture nobody waits for any more
        self._unsent, self._answer, self._owed = memoryview(payload), bytearray(), True
        return self._finish(end)

    def _finish(self, end: float) -> list:
        """Send what is left of the picture and wait for its line. May be called again after a ``TimeoutError``."""
        for stream, event in ((self._process.stdin, selectors.EVENT_WRITE),
                              (self._process.stdout, selectors.EVENT_READ)):
            with selectors.DefaultSelector() as selector:
                selector.register(stream, event)
                while self._unsent if event == selectors.EVENT_WRITE else not self._answer.endswith(b"\n"):
                    if not selector.select(max(0., end - time.monotonic())):
                        raise TimeoutError("text recognition did not answer")
                    if event == selectors.EVENT_WRITE:
                        self._unsent = self._unsent[os.write(stream.fileno(), self._unsent):]
                        continue
                    chunk = os.read(stream.fileno(), 65536)
                    if not chunk:
                        raise EOFError("text recognition stopped")
                    self._answer.extend(chunk)
        self._owed = False
        rows = json.loads(self._answer)
        if rows is None and not self._warm:
            self._ask_after = time.monotonic() + ASK_AGAIN
            raise TimeoutError("text recognition is not ready yet")
        self._warm, self._first = True, False
        return rows

    def prepare(self) -> None:
        """Read a small picture, so that macOS gets its models ready before the first card."""
        self.read(cv2.putText(np.full((240, 640), 235, np.uint8), "1st Edition", (40, 140),
                              cv2.FONT_HERSHEY_SIMPLEX, 2., 20, 3))

    def read(self, gray: np.ndarray) -> List[Line]:
        ok, image = cv2.imencode(".jpg", gray, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if not ok:
            raise ValueError("invalid picture")
        with self._lock:
            if time.monotonic() >= self.deadline or time.monotonic() < self._ask_after:
                raise TimeoutError("no time left for this picture, or too early to ask again")
            try:
                rows = self._exchange(base64.b64encode(image) + b"\n")
                return [self._line(*row) for row in rows]
            except TimeoutError:
                if self._warm or time.monotonic() >= self._started + self._first_timeout:
                    self._first = False
                    self.close()
                raise
            except (OSError, EOFError):
                self.close()
                raise
            except (TypeError, ValueError) as error:
                self.close()
                raise OSError("text recognition gave an unusable answer") from error

    @staticmethod
    def _line(text, score, corners, others) -> Line:
        if len(corners) != 8:
            raise ValueError("four corners expected")
        return Line(str(text), float(score), tuple(map(float, corners)), tuple(map(str, others)))


class DoctrReader:
    """The slower reader for Linux and Windows. Loads its models on the first picture."""
    name = "doctr"

    def __init__(self):
        self._model = None
        self._lock = threading.Lock()

    @staticmethod
    def installed() -> bool:
        return all(importlib.util.find_spec(name) is not None for name in ("doctr", "torch"))

    def close(self) -> None:
        self._model = None

    def read(self, gray: np.ndarray) -> List[Line]:
        with self._lock:
            if self._model is None:
                from doctr.models import ocr_predictor
                self._model = ocr_predictor(det_arch="db_resnet50", reco_arch="crnn_vgg16_bn", pretrained=True,
                                            assume_straight_pages=True)
            page = self._model([cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)]).pages[0]
        height, width = gray.shape[:2]
        lines = []
        for block in page.blocks:
            for line in block.lines:
                if not line.words:
                    continue
                points = np.array(line.geometry, float).reshape(-1, 2) * [width, height]
                (x0, y0), (x1, y1) = points.min(0), points.max(0)
                lines.append(Line(" ".join(word.value for word in line.words),
                                  min(float(word.confidence) for word in line.words),
                                  (x0, y0, x1, y0, x1, y1, x0, y1)))
        return lines


def create_reader(prefer: Optional[str] = None, folder: str = "") -> TextReader:
    """The reader of this machine; ``folder`` is where its helper program may be kept.

    Raises ReaderUnavailable with a message for the user.

    docTR only runs when asked for by name: it downloads model weights whose
    licence its project does not state.
    """
    if prefer in (None, "apple_vision") and AppleVisionReader.command(folder):
        return AppleVisionReader(folder)
    if prefer == "doctr" and DoctrReader.installed():
        return DoctrReader()
    raise ReaderUnavailable(
        "reader_missing",
        "Scanning needs a text reader, and there is none for this computer yet. On a Mac it is built in. "
        "Cards can still be added by search, list or import.")
