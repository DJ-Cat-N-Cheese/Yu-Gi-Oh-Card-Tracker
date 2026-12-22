"""Text readers. The core needs one that returns lines with their position; which one is a detail."""
import base64
import ctypes
import functools
import hashlib
import importlib.util
import json
import logging
import os
import re
import selectors
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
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


# What the accurate level of macOS needs. For its preparation, one to two and a half minutes, macOS takes up to 4.7 GB
# of disk space for a moment, and below about 11.7 GB it throws prepared models away again (measured on macOS 27, see
# docs/ScannerCore.md). So it is prepared only with ``SPACE_GB`` free. What was prepared before needs no space: with
# ``KEPT_GB`` it is tried for ``KEPT_SECONDS``. Room is never made by deleting anything.
SPACE_GB, KEPT_GB, KEPT_SECONDS = 18, 12, 10.
DOCTR_MEMORY_GB = 6                     # that must be available before docTR is loaded, which takes up to 4.4


def stand_back() -> None:
    """This thread works at low priority from now on, so that the pictures and other programs go first."""
    try:
        if sys.platform == "darwin":
            ctypes.CDLL(None).pthread_set_qos_class_self_np(0x11, 0)            # "utility"
        elif sys.platform.startswith("linux"):
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
    except (OSError, AttributeError):
        logger.debug("Low priority is not available here")


def free_space_gb(folder: str) -> float:
    try:
        return shutil.disk_usage(folder if folder and os.path.isdir(folder) else os.path.expanduser("~")).free / 1e9
    except OSError:
        return 0.


def available_memory_gb() -> Optional[float]:
    """On a Mac: pages that are free, or that macOS counts as not used lately. ``None`` if that is not known."""
    try:
        said = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
        size = int(re.search(r"page size of (\d+) bytes", said)[1])
        pages = {name: int(count) for name, count in re.findall(r"^Pages ([a-z ]+):\s+(\d+)\.", said, re.MULTILINE)}
        return size * (pages["free"] + pages["speculative"] + pages["inactive"]) / 1e9
    except (OSError, subprocess.SubprocessError, TypeError, KeyError):
        return None


def build_helper(folder: str) -> Optional[str]:
    """The text helper as a program of its own in ``folder``, built only when its source is new.

    macOS keeps the prepared models by the name of the program and the one it is signed with, which the compiler takes
    from the file it writes. So both are always the same, and only the folder changes.
    """
    source = Path(__file__).with_name("text_reader.swift")
    try:
        program = Path(folder) / f"text_reader-{hashlib.sha256(source.read_bytes()).hexdigest()[:16]}" / "text_reader"
        if program.parent.is_file():            # from before, when the program itself had that name
            program.parent.unlink()
        if not program.is_file():
            program.parent.mkdir(parents=True, exist_ok=True)
            partial = program.parent / f"building-{os.getpid()}" / program.name
            partial.parent.mkdir(exist_ok=True)
            try:
                subprocess.run(["/usr/bin/swiftc", "-O", str(source), "-o", str(partial)], check=True, timeout=180,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                os.replace(partial, program)
            finally:
                shutil.rmtree(partial.parent, ignore_errors=True)
            for old in Path(folder).glob("text_reader-*"):
                if old.is_dir() and old != program.parent:
                    shutil.rmtree(old, ignore_errors=True)
                elif old.is_file():
                    old.unlink(missing_ok=True)
        return str(program)
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("Text helper not built, the script is used instead (%s)", type(error).__name__)
        return None


def _test_picture() -> np.ndarray:
    return cv2.putText(np.full((240, 640), 235, np.uint8), "1st Edition", (40, 140), cv2.FONT_HERSHEY_SIMPLEX, 2., 20, 3)


_CHECK_WORDS = ("THIS CARD IS READ BY THE SCANNER ONLY TO SEE WHETHER EVERY LINE COMES BACK COMPLETE AND IN ORDER "
                "BEFORE USE").split()


@functools.lru_cache(maxsize=1)
def _drawn() -> Tuple[np.ndarray, Tuple[str, ...]]:
    lines, picture, y = [], np.full((960, 1080), 225, np.uint8), 40
    number = 0
    for size in (.5, .6, .7, .85, 1.):
        for words in (3, 6, 9, 12, 15):
            text = " ".join((_CHECK_WORDS * 3)[number % 9:number % 9 + words])
            text = text if number % 2 else text.capitalize()
            font, thick = (cv2.FONT_HERSHEY_COMPLEX if number % 2 else cv2.FONT_HERSHEY_SIMPLEX), 1 if size < .9 else 2
            number += 1
            (width, height), _ = cv2.getTextSize(text, font, size, thick)
            if width <= picture.shape[1] - 60:
                y += int(height * 2.1) + 4
                cv2.putText(picture, text, (30, y), font, size, 20, thick, cv2.LINE_AA)
                lines.append(text)
    return picture[:y + 40], tuple(lines)


def check_picture() -> np.ndarray:
    """Lines of many lengths and sizes. A faulty preparation left out only those of some lengths."""
    return _drawn()[0]


def is_sound(lines: Sequence[Line]) -> bool:
    """Whether every line of the drawn picture was read, each one for itself. Single letters may be wrong, as always."""
    def plain(text):
        return re.sub(r"[^A-Z]", "", text.upper())

    def alike(one):
        return SequenceMatcher(None, drawn, one, autojunk=False).ratio()
    read = [plain(line.text) for line in lines]
    for drawn in map(plain, _drawn()[1]):
        best = max(read, key=alike, default="")
        if alike(best) < .85:
            return False
        read.remove(best)
    return True


class AppleVisionReader:
    """A small helper process around macOS text recognition. It uses the Neural Engine.

    Only one helper runs at a time, and it ends with this reader. ``deadline`` (``time.monotonic``) is when whoever
    asked stops waiting. ``state``: ``cold``; ``preparing`` until the first answer, for five minutes at most; then
    ``ready``, or ``failing`` when that did not come or a helper follows one that failed.
    """
    name = "apple_vision"

    def __init__(self, folder: str = "", first_timeout: float = PREPARING, timeout: float = 10., simple: bool = False,
                 home: str = ""):
        self.home = home                    # where macOS shall keep the models it prepares for this helper
        self._folder, self._timeout = folder, timeout
        self.first_timeout = self.longest = first_timeout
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

    def _environment(self) -> Optional[Dict[str, str]]:
        if not self.home:
            return None
        os.makedirs(os.path.join(self.home, "Library", "Caches"), exist_ok=True)
        return {**os.environ, "CFFIXED_USER_HOME": self.home}

    def _exchange(self, payload: bytes) -> list:
        if self._process is None:
            command = self.command(self._folder)
            if not command:
                raise ReaderUnavailable("reader_missing", "Text recognition of macOS is not available.")
            self._process = subprocess.Popen([*command, *["fast"] * self._simple], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0, env=self._environment())
            self._started = time.monotonic()
            for stream in (self._process.stdin, self._process.stdout):
                os.set_blocking(stream.fileno(), False)
        end = time.monotonic() + self._timeout if self._warm else self._started + self.first_timeout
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
                if self._warm or time.monotonic() >= self._started + self.first_timeout:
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
    """Text recognition of macOS, with weaker readers for the time in which its accurate level cannot be used.

    The accurate level needs disk space to be prepared, and a helper that was refused once never recovers. A finished
    preparation may also be a faulty one, which then leaves out whole lines every time. So it is prepared in the
    background, only with enough space, with a new helper for every attempt, and it reads a drawn picture before any
    card. Pictures never wait for it longer than a moment: meanwhile the "fast" level reads. ``second`` is docTR for what
    that leaves open, where it is installed and memory allows it.

    ``state``: ``cold``, ``preparing``, ``ready``, ``simple`` while a weaker reader helps out, ``failing`` when none of
    them answers. ``accurate``: ``ready``, ``preparing``, ``space`` (too little free) or ``faulty``.
    """
    name = "apple_vision"
    WAIT = 3.                           # seconds the first picture waits for the accurate level
    PAUSES = (0., 30., 60., 120., 300., 600.)       # before the attempts; the last one from then on
    LOOK_AGAIN = 30.                    # seconds until the free space is looked at again
    MOST_FAULTY, LATER = 3, 3600.       # after so many faulty preparations in a row it rests for an hour each time
    MEMORY_AGAIN = 30.

    def __init__(self, folder: str = "", best: Optional[AppleVisionReader] = None, others: Optional[Sequence] = None):
        self.deadline = float("inf")
        self._folder = folder
        home = os.path.join(folder, "prepared") if folder else ""
        self._best = best or AppleVisionReader(folder, timeout=6., home=home)
        self._others = others if others is not None else [
            _fast(folder),
            *([DoctrReader(background=True)] if DoctrReader.installed() else [])]
        self._ready, self._closed = threading.Event(), threading.Event()
        self._preparing: Optional[threading.Thread] = None
        self._helped: Optional[bool] = None
        self._helping = False               # a weaker reader runs
        self._why = "preparing"
        self._memory = (float("-inf"), False)       # when it was looked at, and whether there is enough

    @property
    def inner(self) -> Sequence:
        return self._others

    @property
    def accurate(self) -> str:
        return "ready" if self._ready.is_set() else self._why

    @property
    def second(self) -> Optional["DoctrReader"]:
        """docTR, if it may read now what the "fast" level left open. Loads nothing."""
        if self._ready.is_set() or not self._helped:
            return None
        return next((reader for reader in self._others if isinstance(reader, DoctrReader) and self._fits(reader)), None)

    def _fits(self, reader) -> bool:
        """docTR that is not loaded yet needs memory that nobody uses. Not known means no."""
        if not isinstance(reader, DoctrReader) or reader.state in ("ready", "preparing"):
            return True
        if time.monotonic() - self._memory[0] >= self.MEMORY_AGAIN:
            self._memory = time.monotonic(), (available_memory_gb() or 0.) >= DOCTR_MEMORY_GB
        return self._memory[1]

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

    # What lies in ``home`` was made for our helper alone. The mark says that this preparation passed the check.
    def _mark(self) -> str:
        return os.path.join(self._best.home, "checked") if self._best.home else ""

    def _limit(self) -> Optional[float]:
        """Seconds the next attempt may take, or ``None``: too little space for one."""
        free = free_space_gb(self._folder)
        if free >= SPACE_GB:
            return PREPARING
        return KEPT_SECONDS if free >= KEPT_GB and self._mark() and os.path.exists(self._mark()) else None

    def _prepare_best(self) -> None:
        pauses, faulty, kept_tried = chain(self.PAUSES, repeat(self.PAUSES[-1])), 0, False
        pause = next(pauses)
        while not self._closed.wait(pause):
            limit = self._limit()
            if limit is None or limit == KEPT_SECONDS and kept_tried:
                self._why, pause = "space", self.LOOK_AGAIN
                continue
            kept_tried = limit == KEPT_SECONDS
            self._why, pause = "preparing", next(pauses)
            try:
                self._best.deadline = float("inf")
                self._best.first_timeout = min(limit, self._best.longest)
                sound = is_sound(self._best.read(check_picture()))
            except (OSError, EOFError, ReaderUnavailable) as error:
                if not self._closed.is_set():
                    logger.warning("Accurate text recognition not ready (%s)", error)
                    self._best.close()
                continue
            if self._closed.is_set():
                return
            if sound:
                self._passed()
                self._ready.set()
                return
            faulty += 1
            logger.warning("Accurate text recognition was prepared with faults (%d)", faulty)
            self._why = "faulty"
            self._best.close()
            if not self._discard():
                return
            if faulty >= self.MOST_FAULTY:
                pause = self.LATER

    def _passed(self) -> None:
        try:
            if self._mark():
                Path(self._mark()).touch()
        except OSError:
            pass                                # then it is only not tried with little space

    def _discard(self) -> bool:
        """Throw away what was prepared for our helper, so that it is prepared anew. Only ever our own folder."""
        if not self._best.home:
            return False
        shutil.rmtree(self._best.home, ignore_errors=True)
        return not os.path.exists(self._mark())

    def _start(self) -> None:
        self._ready.clear()
        self._closed.clear()
        self._why = "preparing"
        self._preparing = threading.Thread(target=self._prepare_best, name="accurate-reader", daemon=True)
        self._preparing.start()

    def prepare(self) -> None:
        self.read(_test_picture())

    def read(self, gray: np.ndarray) -> List[Line]:
        if self._preparing is None:
            self._start()
        if self._helped is None:
            end = min(time.monotonic() + self.WAIT, self.deadline)
            while time.monotonic() < end and not self._ready.wait(.05) and self._why == "preparing":
                pass
        if self._ready.is_set():
            try:
                lines = self.read_accurate(gray)
                self._release_others()
                return lines
            except (OSError, EOFError):
                pass
        self._helping = True
        for reader in self._others:
            if not self._fits(reader):
                continue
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

    def __init__(self, load: Optional[Callable] = None, background: bool = False):
        """``background``: it only helps out, so it is loaded at low priority and uses one thread. (A second one of torch
        would keep the usual priority: measured. The matrix library of macOS adds one at the low priority.)"""
        self.deadline = float("inf")
        self.background = background
        self.reason: Optional[str] = None               # of the last failed start, for example "download_failed"
        threads = 1 if background else max(2, min(6, (os.cpu_count() or 4) // 2))
        self._load, self._model = load or functools.partial(self._models, threads), None
        self._loading: Optional[threading.Thread] = None
        self._failed: Optional[float] = None
        self._slowest = 0.
        self._lock = threading.Lock()
        self._change = threading.Lock()                 # of ``_model`` and ``_loading``, never held for long

    @property
    def state(self) -> str:
        if self._model is not None:
            return "ready"
        return "failing" if self._failed is not None else "preparing" if self._loading else "cold"

    @staticmethod
    def installed() -> bool:
        return all(importlib.util.find_spec(name) is not None for name in ("doctr", "torch"))

    @staticmethod
    def _models(threads: int):
        import torch
        from doctr.models import crnn_vgg16_bn, db_resnet50, ocr_predictor
        from doctr.models.detection.differentiable_binarization.pytorch import default_cfgs as detection
        from doctr.models.recognition.crnn.pytorch import default_cfgs as recognition

        from .network import weights

        torch.set_num_threads(threads)
        finder = db_resnet50(pretrained=False, pretrained_backbone=False)
        finder.from_pretrained(weights("db_resnet50", detection["db_resnet50"]["url"]))
        letters = crnn_vgg16_bn(pretrained=False, pretrained_backbone=False)
        letters.from_pretrained(weights("crnn_vgg16_bn", recognition["crnn_vgg16_bn"]["url"]))
        return ocr_predictor(det_arch=finder, reco_arch=letters, assume_straight_pages=True)

    def _start(self) -> threading.Thread:
        def finished(model=None, reason=None) -> None:
            with self._change:
                if self._loading is threading.current_thread():     # else it was closed meanwhile
                    self._model, self.reason = model, reason
                    self._failed = time.monotonic() if reason else None

        def work():
            if self.background:
                stand_back()
            try:
                finished(self._load())
            except Exception as error:
                logger.warning("Text recognition could not be loaded (%s: %s)", type(error).__name__, error)
                finished(reason=getattr(error, "reason", None) or "failed")

        loading = threading.Thread(target=work, name="doctr", daemon=True)
        with self._change:
            self._failed, self._loading = None, loading
        loading.start()
        return loading

    def close(self) -> None:
        with self._change:
            self._model = self._loading = None

    def prepare(self) -> None:
        self.read(_test_picture())

    def read(self, gray: np.ndarray, deadline: Optional[float] = None) -> List[Line]:
        """``deadline``: of this picture alone, for a second one who reads with it."""
        with self._lock:
            deadline = self.deadline if deadline is None else deadline
            if self._model is None:
                loading = self._loading
                if loading is None or self._failed is not None and time.monotonic() - self._failed >= self.RETRY:
                    loading = self._start()
                loading.join(max(0., min(self.WAIT, deadline - time.monotonic())))
                if self._model is None:
                    raise TimeoutError("text recognition is not ready yet")
            began = time.monotonic()
            if began + self._slowest > deadline:       # it cannot be interrupted, so it is not begun
                raise TimeoutError("no time left for this picture")
            model = self._model
            if model is None:
                raise TimeoutError("text recognition was closed")
            page = model([cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)]).pages[0]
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
    def reason(self) -> Optional[str]:
        return getattr(self._chosen, "reason", None)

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
        if mac is None:         # preparing it needs disk space and a check, which only the automatic choice does
            raise TimeoutError("Not running, because another text reader is chosen. Choose the automatic one first.")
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
