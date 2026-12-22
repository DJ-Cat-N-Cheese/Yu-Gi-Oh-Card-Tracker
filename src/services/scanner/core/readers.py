"""Text readers. The core needs one that returns lines with their position; which one is a detail."""
import base64
import hashlib
import importlib.util
import json
import logging
import os
import re
import selectors
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from itertools import chain, repeat
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Line:
    text: str
    confidence: float
    corners: Tuple[float, ...]          # x, y of top left, top right, bottom right, bottom left
    others: Tuple[str, ...] = ()
    proof: bool = True                  # False from a weaker reader: what it reads of the printing is only proposed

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


def _test_picture() -> np.ndarray:
    return cv2.putText(np.full((240, 640), 235, np.uint8), "1st Edition", (40, 140), cv2.FONT_HERSHEY_SIMPLEX, 2., 20, 3)


class AppleVisionReader:
    """A small helper process around macOS text recognition. It uses the Neural Engine.

    Only one helper runs at a time, and it ends with this reader. ``deadline`` (``time.monotonic``) is when whoever
    asked stops waiting. ``state``: ``cold``; ``preparing`` until the first answer, for five minutes at most; then
    ``ready``, or ``failing`` when that did not come or a helper follows one that failed.
    """
    name = "apple_vision"

    def __init__(self, folder: str = "", first_timeout: float = PREPARING, timeout: float = 10., simple: bool = False):
        self._folder, self._first_timeout, self._timeout = folder, first_timeout, timeout
        self._simple = simple               # the "fast" level of macOS: weaker, but it needs no preparation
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
            self._process = subprocess.Popen([*command, *["fast"] * self._simple], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
        self.read(_test_picture())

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

    def _line(self, text, score, corners, others) -> Line:
        if len(corners) != 8:
            raise ValueError("four corners expected")
        return Line(str(text), float(score), tuple(map(float, corners)), tuple(map(str, others)),
                    not self._simple)


def _fast(folder: str) -> AppleVisionReader:
    return AppleVisionReader(folder, first_timeout=8., timeout=5., simple=True)


class MacReader:
    """Text recognition of macOS, with a weaker reader for the time in which it does not answer.

    The accurate level sometimes fails for minutes: macOS cannot prepare its models, and a helper that was refused once
    never recovers. So it is prepared in the background, with a new helper for every attempt, and pictures never wait
    for it longer than a moment. Meanwhile the "fast" level reads, or docTR where it is installed. ``state``: ``cold``,
    ``preparing``, ``ready``, ``simple`` while a weaker reader helps out, ``failing`` when none of them answers.
    """
    name = "apple_vision"
    WAIT = 3.                           # seconds the first picture waits for the accurate level
    PAUSES = (0., 30., 60., 120., 300., 600.)       # before the attempts; the last one from then on

    def __init__(self, folder: str = "", best: Optional[AppleVisionReader] = None, others: Optional[Sequence] = None):
        self.deadline = float("inf")
        self._best = best or AppleVisionReader(folder, timeout=6.)
        self._others = others if others is not None else [
            _fast(folder),
            *([DoctrReader()] if DoctrReader.installed() else [])]
        self._ready, self._closed = threading.Event(), threading.Event()
        self._preparing: Optional[threading.Thread] = None
        self._helped: Optional[bool] = None
        self._helping = False               # a weaker reader runs

    @property
    def inner(self) -> Sequence:
        return self._others

    def read_accurate(self, gray: np.ndarray) -> List[Line]:
        """With the accurate level or not at all. When it stops answering, it is prepared again in the background."""
        if not self._ready.is_set():
            raise TimeoutError("The accurate text recognition of macOS is not ready at the moment.")
        try:
            self._best.deadline = self.deadline
            return self._best.read(gray)
        except (OSError, EOFError):
            self._best.close()
            self._start()
            raise

    def _release_others(self) -> None:
        """The accurate level reads again: the memory of those that helped out is given back."""
        if self._helping:
            self._helping = False
            for reader in self._others:
                reader.close()

    @property
    def state(self) -> str:
        if self._ready.is_set():
            return "ready"
        if self._helped is not None:
            return "simple" if self._helped else "failing"
        return "preparing" if self._preparing else "cold"

    def _prepare_best(self) -> None:
        for pause in chain(self.PAUSES, repeat(self.PAUSES[-1])):
            if self._closed.wait(pause):
                return
            try:
                self._best.deadline = float("inf")
                self._best.prepare()
                self._ready.set()
                return
            except (OSError, EOFError, ReaderUnavailable) as error:
                if not self._closed.is_set():
                    logger.warning("Accurate text recognition not ready (%s)", error)
                    self._best.close()

    def _start(self) -> None:
        self._ready.clear()
        self._closed.clear()
        self._preparing = threading.Thread(target=self._prepare_best, name="accurate-reader", daemon=True)
        self._preparing.start()

    def prepare(self) -> None:
        self.read(_test_picture())

    def read(self, gray: np.ndarray) -> List[Line]:
        if self._preparing is None:
            self._start()
        if self._helped is None:
            self._ready.wait(max(0., min(self.WAIT, self.deadline - time.monotonic())))
        if self._ready.is_set():
            try:
                lines = self.read_accurate(gray)
                self._release_others()
                return lines
            except (OSError, EOFError):
                pass
        self._helping = True
        for reader in self._others:
            try:
                reader.deadline = self.deadline
                lines = reader.read(gray)
                self._helped = True
                return lines
            except (OSError, EOFError, ReaderUnavailable):
                if isinstance(reader, AppleVisionReader):
                    reader.close()
        self._helped = False
        raise TimeoutError("no text recognition answers")

    def close(self) -> None:
        self._closed.set()
        process = self._best._process
        if process:
            process.kill()                  # ends the wait of the background attempt
        if self._preparing:
            self._preparing.join(5.)
        self._preparing, self._helped = None, None
        self._ready.clear()
        for reader in (self._best, *self._others):
            reader.close()


# docTR sometimes sees two words in one set code: "LOB- EN001".
_SPLIT_CODE = re.compile(r"\b([A-Z0-9]{2,4}) ?- ?([A-Z]{0,2}[0-9O]{3})\b")


class DoctrReader:
    """The slower reader for Windows and Linux. Its models are loaded in the background when scanning starts, the very
    first time after a download of 165 MB. Pictures of that time are not lost: they are asked for again.

    The small print network comes from the same weights as this reader, so both make the same mistakes. What only this
    reader read of the printing is therefore a proposal: its lines are no ``proof``.
    """
    name = "doctr"
    WAIT, RETRY = 20., 60.               # seconds a picture waits for the models; until a failed start is repeated

    def __init__(self, load: Optional[Callable] = None):
        self.deadline = float("inf")
        self._load, self._model = load or self._models, None
        self._loading: Optional[threading.Thread] = None
        self._failed: Optional[float] = None
        self._slowest = 0.
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        if self._model is not None:
            return "ready"
        return "failing" if self._failed is not None else "preparing" if self._loading else "cold"

    @staticmethod
    def installed() -> bool:
        return all(importlib.util.find_spec(name) is not None for name in ("doctr", "torch"))

    @staticmethod
    def _models():
        import torch
        from doctr.models import crnn_vgg16_bn, db_resnet50, ocr_predictor
        from doctr.models.detection.differentiable_binarization.pytorch import default_cfgs as detection
        from doctr.models.recognition.crnn.pytorch import default_cfgs as recognition

        from .network import weights

        torch.set_num_threads(max(2, min(6, (os.cpu_count() or 4) // 2)))
        finder = db_resnet50(pretrained=False, pretrained_backbone=False)
        finder.from_pretrained(weights("db_resnet50", detection["db_resnet50"]["url"]))
        letters = crnn_vgg16_bn(pretrained=False, pretrained_backbone=False)
        letters.from_pretrained(weights("crnn_vgg16_bn", recognition["crnn_vgg16_bn"]["url"]))
        return ocr_predictor(det_arch=finder, reco_arch=letters, assume_straight_pages=True)

    def _start(self) -> None:
        def work():
            try:
                self._model = self._load()
            except Exception as error:
                logger.warning("Text recognition could not be loaded (%s: %s)", type(error).__name__, error)
                self._failed = time.monotonic()

        self._failed = None
        self._loading = threading.Thread(target=work, name="doctr", daemon=True)
        self._loading.start()

    def close(self) -> None:
        self._model = None

    def prepare(self) -> None:
        self.read(_test_picture())

    def read(self, gray: np.ndarray) -> List[Line]:
        with self._lock:
            if self._model is None:
                if self._loading is None or self._failed is not None and time.monotonic() - self._failed >= self.RETRY:
                    self._start()
                self._loading.join(max(0., min(self.WAIT, self.deadline - time.monotonic())))
                if self._model is None:
                    raise TimeoutError("text recognition is not ready yet")
            began = time.monotonic()
            if began + self._slowest > self.deadline:       # it cannot be interrupted, so it is not begun
                raise TimeoutError("no time left for this picture")
            page = self._model([cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)]).pages[0]
            self._slowest = max(self._slowest, time.monotonic() - began)
        height, width = gray.shape[:2]
        lines = []
        for block in page.blocks:
            for line in block.lines:
                if not line.words:
                    continue
                points = np.array(line.geometry, float).reshape(-1, 2) * [width, height]
                (x0, y0), (x1, y1) = points.min(0), points.max(0)
                text = " ".join(word.value for word in line.words)
                lines.append(Line(_SPLIT_CODE.sub(r"\1-\2", text),
                                  min(float(word.confidence) for word in line.words),
                                  (x0, y0, x1, y0, x1, y1, x0, y1), proof=False))
        return lines


class ChosenReader:
    """A weaker text reader that a person chose on a Mac. While it does not answer, the automatic choice reads.

    ``state``: ``chosen`` while it works, ``replaced`` while the other one reads for it.
    """
    WAIT = 3.                               # seconds a picture waits for the models of docTR
    PAUSE = 60.                             # after a failure, until it is asked again: a hanging one costs seconds

    def __init__(self, chosen, automatic: Callable[[], TextReader]):
        self.deadline = float("inf")
        self._chosen, self._make_automatic = chosen, automatic
        self._automatic: Optional[TextReader] = None
        self._ask_after = 0.
        self.name = chosen.name
        self._state = "cold"
        if isinstance(chosen, DoctrReader):
            chosen.WAIT = self.WAIT

    @property
    def state(self) -> str:
        return self._state

    @property
    def inner(self) -> Sequence:
        return [reader for reader in (self._chosen, self._automatic) if reader]

    def prepare(self) -> None:
        self.read(_test_picture())

    def read(self, gray: np.ndarray) -> List[Line]:
        # docTR that has finished loading is asked at once.
        if time.monotonic() >= self._ask_after or self._chosen.state == "ready":
            self._chosen.deadline = self.deadline
            try:
                lines = self._chosen.read(gray)
            except (OSError, EOFError, ReaderUnavailable) as error:
                logger.warning("The chosen text reader does not answer (%s)", type(error).__name__)
                if isinstance(self._chosen, AppleVisionReader):
                    self._chosen.close()
                self._ask_after = time.monotonic() + self.PAUSE
            else:
                self._state = "chosen"
                self._release_automatic()
                return lines
        self._state = "failing"
        try:
            self._automatic = self._automatic or self._make_automatic()
            self._automatic.deadline = self.deadline
            lines = self._automatic.read(gray)
        except (OSError, EOFError, ReaderUnavailable):
            self._ask_after = 0.                # nobody reads: the next picture asks both
            raise
        self._state = "replaced"
        return lines

    def _release_automatic(self) -> None:
        reader, self._automatic = self._automatic, None
        if reader:
            reader.close()

    def close(self) -> None:
        self._chosen.close()
        self._release_automatic()
        self._state = "cold"


def available_readers() -> Tuple[str, ...]:
    """What a person can choose here. Starts and loads nothing."""
    found = ("accurate", "fast") if AppleVisionReader.command() else ()
    return (*found, "doctr") if DoctrReader.installed() else found


def choose_reader(name: Optional[str] = None, folder: str = "") -> TextReader:
    """The reader with this name from ``available_readers``, or the automatic choice: also when it is that one, or not here."""
    def automatic():
        return create_reader(folder=folder)
    if "accurate" not in available_readers() or name not in ("fast", "doctr") or name not in available_readers():
        return automatic()
    return ChosenReader(DoctrReader() if name == "doctr" else _fast(folder), automatic)


def read_with_each(gray: np.ndarray, current: TextReader, folder: str = "") -> List[Dict[str, Any]]:
    """What every reader of this computer sees in one picture, one after the other. For people to look at only.

    It never loads docTR, and never starts a second accurate helper beside one that is being prepared: both are an
    ``error`` in words. The reader in use goes on as before.
    """
    running = [current, *getattr(current, "inner", ())]
    running += [one for reader in running[1:] for one in getattr(reader, "inner", ())]
    mac = next((one for one in running if isinstance(one, MacReader)), None)
    loaded = next((one for one in running if isinstance(one, DoctrReader) and (one is current or one.state == "ready")), None)

    def with_own(reader: AppleVisionReader) -> List[Line]:
        reader.deadline = current.deadline
        try:
            return reader.read(gray)
        finally:
            reader.close()

    def accurate():
        if mac is None:
            return with_own(AppleVisionReader(folder, first_timeout=20.))
        mac.deadline = current.deadline
        return mac.read_accurate(gray)

    def doctr():
        if loaded is None:
            raise TimeoutError("Not loaded, because it needs about 3 GB of memory. Choose it as the text reader first.")
        loaded.deadline = current.deadline
        return loaded.read(gray)

    ways = {"accurate": accurate, "fast": lambda: with_own(_fast(folder)), "doctr": doctr}
    found = []
    for name in available_readers():
        began, lines, error = time.monotonic(), [], None
        try:
            lines = [{"text": line.text, "confidence": round(line.confidence, 3)} for line in ways[name]()]
        except (OSError, EOFError, ReaderUnavailable) as problem:
            error = str(problem) or "no answer"
        found.append({"reader": name, "ms": round((time.monotonic() - began) * 1000, 1), "lines": lines, "error": error})
    return found


def create_reader(prefer: Optional[str] = None, folder: str = "") -> TextReader:
    """The reader of this machine; ``folder`` is where its helper program may be kept.

    Raises ReaderUnavailable with a message for the user.

    On a Mac that is always the built-in one; docTR only when asked for by name.
    """
    if prefer in (None, "apple_vision") and AppleVisionReader.command(folder):
        return MacReader(folder)
    if (prefer == "doctr" or prefer is None and sys.platform != "darwin") and DoctrReader.installed():
        return DoctrReader()
    raise ReaderUnavailable(
        "reader_missing",
        "Scanning needs a text reader. On a Mac it is built in, on Windows and Linux it is the package "
        "python-doctr: install the requirements and start OpenYuGi again. Cards can still be added by search, list or import.")
