"""A second reader in the background, for cards that a weaker first one named but could not settle.

Pictures wait here, at most one for each card, and are read one at a time and at low priority. Nothing in the scan session changes in
this thread: ``collect`` hands over what was read, and the session decides by its usual rules.
"""
import logging
import threading
import time
from collections import Counter, OrderedDict
from typing import Any, Callable, List, NamedTuple, Optional

import numpy as np

from .readers import stand_back

logger = logging.getLogger(__name__)


class Waiting(NamedTuple):
    item_id: str
    gray: np.ndarray
    image: np.ndarray
    meta: Any
    sharpness: float


class SecondLook:
    MOST_WAITING = 20                   # pictures of about 6 MB. The oldest makes room, its card stays open.
    READINGS = 3                        # for one card
    LOADING = 120.                      # seconds the models may take, the first time with a download
    AGAIN = .5                          # seconds until a reader that is still loading is asked again

    def __init__(self, look: Callable[[Any, Waiting], Any], wanted: Callable[[], Optional[Any]]):
        """``wanted``: the reader to use now, or ``None``. ``look(reader, waiting)`` reads one picture."""
        self._look, self._wanted = look, wanted
        self._waiting: "OrderedDict[str, Waiting]" = OrderedDict()
        self._read: List[tuple] = []
        self._readings: Counter = Counter()
        self._now: Optional[str] = None
        self._change = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._closed = False

    @property
    def busy(self) -> bool:
        """Something is waiting, being read or read and not collected."""
        with self._change:
            return bool(self._waiting or self._now or self._read)

    def add(self, one: Waiting) -> None:
        with self._change:
            if self._closed or self._readings[one.item_id] + (self._now == one.item_id) >= self.READINGS:
                return
            before = self._waiting.get(one.item_id)
            if before is None or one.sharpness >= before.sharpness:
                self._waiting[one.item_id] = one            # keeps its place in the queue
            while len(self._waiting) > self.MOST_WAITING:
                self._waiting.popitem(last=False)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="second-reader", daemon=True)
                self._thread.start()
            self._change.notify()

    def forget(self, item_id: str) -> None:
        with self._change:
            self._waiting.pop(item_id, None)

    def clear(self) -> None:
        with self._change:
            self._waiting.clear()
            self._read.clear()
            self._readings.clear()

    def collect(self) -> List[tuple]:
        """What was read since the last call: ``(waiting, seen)``."""
        if self._wanted() is None:
            self.clear()                                    # the better reader is back, or memory is short
        with self._change:
            read, self._read = self._read, []
            return read

    def close(self) -> None:
        with self._change:
            self._closed = True
            self._waiting.clear()
            self._change.notify()

    def _work(self) -> None:
        stand_back()
        while True:
            with self._change:
                while not self._waiting:
                    if self._closed or not self._change.wait(30.) and not self._waiting:
                        self._thread = None
                        return
                _, one = self._waiting.popitem(last=False)
                self._now = one.item_id
            seen = None
            try:
                seen = self._try(one)
            except Exception as error:                      # this picture says nothing more; its card stays open
                logger.warning("Second reading failed (%s)", type(error).__name__)
            with self._change:
                self._readings[one.item_id] += 1
                if seen is not None and self._now is not None:
                    self._read.append((one, seen))
                self._now = None

    def _try(self, one: Waiting) -> Any:
        end = time.monotonic() + self.LOADING
        while not self._closed:
            reader = self._wanted()
            if reader is None:
                return None
            try:
                return self._look(reader, one)
            except TimeoutError:
                if self._wanted() is not reader:
                    return None                             # the better reader came back in the middle of the picture
                if reader.state != "preparing" or time.monotonic() >= end:
                    raise
                time.sleep(self.AGAIN)                      # the models are being loaded
        return None
