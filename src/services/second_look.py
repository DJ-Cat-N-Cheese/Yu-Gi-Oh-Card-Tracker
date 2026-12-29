"""The second look at hard cards: a small language model reads the set code or the edition that the scanner left open.

It works beside the scanner and never holds it up: questions wait in a short list, the oldest makes room, and what a person
or the scanner settles meanwhile is not asked. Which answers count is decided by the scanner core (``core/helper.py`` and
``ScanSession.take_help``). Whatever goes wrong here, scanning goes on without it.
"""

from __future__ import annotations

import errno
import logging
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Optional, Tuple

from src.services.local_model import Cancelled, DownloadFailed, FilesChanged, Model, ModelFailed, ModelFiles

logger = logging.getLogger(__name__)

MEMORY = 2_500_000_000  # bytes, about, while it is loaded
NOT_HERE = "Not available on this computer. It needs a Mac with Apple silicon, or Windows or Linux on an Intel or AMD processor."
NO_START = "It did not start, perhaps for lack of memory. Scanning goes on without it, and it is tried again in a few minutes."
CHANGED = "A file was damaged or changed, so it was deleted and not used. Download it again."
TOO_SLOW = "It takes too long on this computer. Scanning goes on without it, and it is tried again in a few minutes."


@dataclass(frozen=True)
class State:
    """``state``: off, missing, downloading, ready, loading, paused or unavailable."""

    state: str
    message: Optional[str]
    done_bytes: int
    download_bytes: int
    memory_bytes: int
    downloaded: bool
    on_disk: bool


class SecondLook:
    MOST = 6  # questions that wait
    WAIT = 1.5  # seconds: the next pictures of the same card often settle it
    TRIES = 3  # questions about one card, each with a sharper picture
    IDLE = 300.0
    PAUSE = 600.0
    FAILURES = 2  # unanswered questions in a row

    def __init__(self, folder: str, on_answer: Callable[[Any], None], files: Optional[ModelFiles] = None,
                 make_model: Callable[[ModelFiles], Any] = Model) -> None:
        self._files, self._on_answer, self._make_model = files or ModelFiles(folder), on_answer, make_model
        self._changed = threading.Condition()
        self._on = False
        self._waiting: "OrderedDict[str, Tuple[float, Any]]" = OrderedDict()  # when to ask, and the question
        self._asked: Counter = Counter()
        self._worker: Optional[threading.Thread] = None
        self._model: Any = None
        self._loading = False
        self._failures, self._paused_until = 0, 0.0
        self._message: Optional[str] = None
        self._download: Optional[threading.Event] = None  # set: cancelled
        self._fetcher: Optional[threading.Thread] = None
        self._done = 0
        self._ready = self._files.ready()

    # -- the switch -------------------------------------------------------

    def switch(self, on: bool, download: bool = True) -> None:
        """``download``: fetch what is missing. Not at the start of the app: only a person starts it."""
        with self._changed:
            self._on, self._message, self._failures, self._paused_until = on, None, 0, 0.0
            if not on and self._download is not None:
                self._download.set()
            if on and download and not self._ready and self._files.program is not None and (self._download is None or self._download.is_set()):
                self._download, self._done = threading.Event(), 0
                self._fetcher = threading.Thread(target=self._fetch, args=(self._download, self._fetcher), name="second-look-download", daemon=True)
                self._fetcher.start()
            model = self._forget() if not on else None
        if model is not None:
            model.stop()

    def stop(self) -> None:
        """The app ends."""
        self.switch(False)

    def _forget(self) -> Any:
        """Under the lock. The model that is to be stopped, if one is loaded."""
        self._waiting.clear()
        self._asked.clear()
        self._changed.notify_all()
        model, self._model, self._loading = self._model, None, False
        return model

    def _fetch(self, cancelled: threading.Event, before: Optional[threading.Thread]) -> None:
        if before is not None:
            before.join()  # it was cancelled, and may still write to the same file

        def progress(done: int) -> None:
            if self._download is cancelled:
                self._done = done

        message = None
        try:
            self._files.fetch(progress, cancelled)
        except Cancelled:
            pass
        except DownloadFailed as error:
            message = str(error)
        except Exception:
            logger.exception("Download of the second look failed")
            message = "The download failed."
        with self._changed:
            if self._download is cancelled:
                self._download, self._ready = None, self._files.ready()
                self._message = message
                self._changed.notify_all()

    def delete(self) -> None:
        """Switch it off first. ``OSError`` if a file cannot be deleted."""
        with self._changed:
            self._changed.wait_for(lambda: self._download is None, timeout=10.0)  # one that was just cancelled
            if self._on or self._download is not None:
                raise OSError(errno.EBUSY, "it is still in use")
            if self._files.there():
                self._files.delete()
            self._ready = False

    def state(self) -> State:
        with self._changed:
            if self._files.program is None:
                state, message = "unavailable", NOT_HERE
            elif self._download is not None and not self._download.is_set():
                state, message = "downloading", None
            elif not self._on:
                state, message = "off", None
            elif not self._ready:
                state, message = "missing", self._message
            elif time.monotonic() < self._paused_until:
                state, message = "paused", self._message
            else:
                state, message = "loading" if self._loading else "ready", None
            return State(state, message, self._done if state == "downloading" else 0, self._files.total, MEMORY, self._ready, self._files.there())

    @property
    def helps(self) -> bool:
        return self._on and self._ready and time.monotonic() >= self._paused_until

    # -- questions --------------------------------------------------------

    def offer(self, question: Any) -> None:
        """Returns at once. A question that asks nothing takes back the earlier one about this card."""
        with self._changed:
            if not question:
                self._waiting.pop(question.item_id, None)
                self._asked.pop(question.item_id, None)
                return
            if not self.helps or self._asked[question.item_id] >= self.TRIES:
                return
            due, _ = self._waiting.get(question.item_id, (time.monotonic() + self.WAIT, None))
            self._waiting[question.item_id] = due, question
            while len(self._waiting) > self.MOST:
                self._waiting.popitem(last=False)
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, name="second-look", daemon=True)
                self._worker.start()
            self._changed.notify_all()

    def _next(self) -> Any:
        """The next question when it is due, or ``None`` after a while without any."""
        end = time.monotonic() + self.IDLE
        while self._on:
            now = time.monotonic()
            due = next(iter(self._waiting.values()), (end, None))[0]
            if due > now:
                self._changed.wait(min(due, end) - now)
                continue
            if not self._waiting:
                break
            item_id, (_, question) = self._waiting.popitem(last=False)
            self._asked[item_id] += 1
            return question
        return None

    def _work(self) -> None:
        while True:
            with self._changed:
                question = self._next()
                if question is None:
                    self._worker = None
                    model = self._forget()
                    break
            try:
                self._ask(question)
            except Exception:
                logger.exception("The second look failed")
                self._failed(NO_START)
        if model is not None:
            model.stop()

    def _ask(self, question: Any) -> None:
        from src.services.scanner.core.helper import answer  # with the first question: the scanner is there then

        model = self._loaded()
        if model is None:
            return
        try:
            found = answer(question, model.ask)
        except ModelFailed as error:
            if self._model is model:  # otherwise it was switched off meanwhile
                logger.warning("No answer from the second look (%s)", error)
                self._failures += 1
                if self._failures >= self.FAILURES:
                    self._failed(TOO_SLOW)
            return
        self._failures = 0
        if found and self._model is model:
            self._on_answer(found)

    def _loaded(self) -> Any:
        with self._changed:
            if self._model is not None or not self.helps:
                return self._model
            model = self._model = self._make_model(self._files)
            self._loading = True
        try:
            model.start()
        except FilesChanged as error:
            logger.warning("Files of the second look are not the ones that were downloaded: %s", error)
            with self._changed:
                self._ready, self._message = False, CHANGED
                if self._model is model:
                    self._forget()
            return None
        except (ModelFailed, OSError) as error:
            if self._model is model:
                logger.warning("The second look did not start (%s)", error)
                if self._files.ready():
                    self._failed(NO_START)
                else:  # a file was deleted meanwhile: that is what to say, and the download is offered
                    with self._changed:
                        self._ready, self._message = False, None
                        self._forget()
            return None
        with self._changed:
            if self._model is not model:
                return None
            self._loading = False
        return model

    def _failed(self, message: str) -> None:
        with self._changed:
            self._message, self._failures, self._paused_until = message, 0, time.monotonic() + self.PAUSE
            model = self._forget()
        if model is not None:
            model.stop()
