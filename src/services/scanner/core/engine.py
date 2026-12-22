"""Run a scan session in its own process, started on the first picture and stopped when nobody scans.

The server stays free of models, reference pictures and OpenCV threads, a
crash costs one picture instead of the server, and after the idle time all of
the memory is given back. The card on the table survives a stop.

``add_frame`` blocks for the time of one recognition. Call it from a worker.
"""
import logging
import multiprocessing
import os
import threading
import time
from collections import namedtuple
from typing import Any, Callable, Dict, Iterable, List, Optional

import numpy as np

from .crop import CropMatch, match_crop
from .network import NetworkSetup
from .portrait import CardPicture
from .readers import ReaderUnavailable
from .session import Event, FrameMeta

logger = logging.getLogger(__name__)

# The few catalogue fields recognition uses. Sending these is much cheaper than whole records.
_Record = namedtuple("_Record", "id name type desc card_images card_sets")
_Image = namedtuple("_Image", "id")
_Set = namedtuple("_Set", "set_code set_rarity image_id variant_id")
Cards = Dict[str, List[_Record]]


def slim(cards_by_language: Dict[str, Iterable]) -> Cards:
    return {language: [_Record(card.id, card.name, card.type, card.desc,
                               tuple(_Image(image.id) for image in card.card_images or ()),
                               tuple(_Set(s.set_code, s.set_rarity, s.image_id, s.variant_id)
                                     for s in card.card_sets or ()))
                       for card in cards]
            for language, cards in cards_by_language.items()}


class EngineError(RuntimeError):
    """This picture was not recognised. The next one starts a fresh process."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _default_session(cards: Cards, images_dir: str, network_dir: str):
    import cv2

    from .catalog import CoreCatalog
    from .readers import create_reader
    from .session import ScanSession
    from .small_print import GlyphNet

    cv2.setNumThreads(2)
    reader = create_reader()
    return ScanSession(CoreCatalog(cards), reader, images_dir, GlyphNet.load(network_dir))


def _serve(pipe, make_session, cards, images_dir, network_dir, state) -> None:
    session = None
    try:
        try:
            session = make_session(cards, images_dir, network_dir)
            del cards
            if state is not None:
                session.restore(state)
        except ReaderUnavailable as error:
            pipe.send(("unavailable", error.code, str(error)))
            return
        pipe.send(("ready", session.reader.name, session.net is not None))
        while True:
            command, *values = pipe.recv()
            if command == "stop":
                pipe.send(("state", session.state()))
                return
            try:
                answer = (match_crop(session, *values) if command == "match_crop"
                          else getattr(session, command)(*values))
                pipe.send(("ok", answer))
            except (ValueError, KeyError) as error:
                pipe.send(("invalid", str(error)))
            except Exception as error:                      # one bad picture must not end the session
                logger.warning("Recognition failed (%s)", type(error).__name__, exc_info=True)
                pipe.send(("failed", type(error).__name__))
    except (EOFError, BrokenPipeError, KeyboardInterrupt):
        pass                                                # the server went away
    finally:
        if session is not None:
            session.reader.close()


class ScanEngine:
    """``status`` is ``stopped``, ``starting``, ``ready`` or ``unavailable``."""

    def __init__(self, load_cards: Callable[[], Dict[str, Iterable]], images_dir: str, network_dir: str = "",
                 *, idle_seconds: float = 300., start_timeout: float = 240., timeout: float = 30.,
                 on_status: Callable[[str, Optional[str]], None] = lambda status, message: None,
                 make_session: Callable = _default_session,
                 network: Optional[NetworkSetup] = None):
        self._load_cards, self._images_dir, self._network_dir = load_cards, images_dir, network_dir
        self._idle, self._start_timeout, self._timeout = idle_seconds, start_timeout, timeout
        self._on_status, self._make_session = on_status, make_session
        self._lock = threading.RLock()
        self._process = self._pipe = self._timer = None
        self._state: Any = None
        self._used = 0.
        self.status, self.message = "stopped", None
        self.reader: Optional[str] = None
        self._new_network = False
        self.network = network or NetworkSetup(network_dir)
        self.network._on_change = self._network_changed

    def details(self) -> Dict[str, Any]:
        """For the status line of the page: which reader works, and what became of the small print network."""
        return dict(status=self.status, message=self.message, reader=self.reader, network=self.network.details())

    def _network_changed(self) -> None:
        self._new_network = self.network.state == "ready"
        self._set_status(self.status, self.message)

    # -- pictures ---------------------------------------------------------

    def add_frame(self, image: np.ndarray, meta: FrameMeta) -> List[Event]:
        return self._ask("add_frame", image, meta)

    def picture(self, item_id: str) -> Optional[CardPicture]:
        """The straightened colour picture of the item, for the server to keep. ``None`` if the card was not located."""
        return self._tell("picture", item_id)

    def match_crop(self, crop: np.ndarray, card_id: int, owned=()) -> CropMatch:
        """The exact printing of a saved scan, by the same rules as a live one. The card on the table is not touched."""
        return self._ask("match_crop", crop, card_id, tuple(owned))

    def forget(self, item_id: str) -> None:
        self._tell("forget", item_id)

    def clear(self) -> None:
        self._tell("clear")

    def catalog_changed(self) -> None:
        """Use the new catalogue from the next picture on. The card on the table is kept."""
        self.stop()

    # -- process ----------------------------------------------------------

    def _tell(self, command, *values):
        """Commands about the memory of the session. A stopped one is started for it only if it has any."""
        with self._lock:
            if self._process is not None or self._state is not None:
                return self._ask(command, *values)
            return None

    def _ask(self, command, *values):
        with self._lock:
            self._start()
            if self._new_network:
                self._new_network = False
                self.network.found(bool(self._exchange(("use_network", self._network_dir), self._timeout)[1]))
            answer = self._exchange((command, *values), self._timeout)
            self._used = time.monotonic()
            kind = answer[0]
            if kind == "ok":
                return answer[1]
            if kind == "invalid":
                raise ValueError(answer[1])
            raise EngineError("recognition_failed", "This picture could not be recognised.")

    def _exchange(self, message, timeout):
        try:
            if message is not None:
                self._pipe.send(message)
            if not self._pipe.poll(timeout):
                raise EngineError("engine_timeout", "Recognition took too long and was restarted.")
            return self._pipe.recv()
        except EngineError:
            self._kill()
            raise
        except (EOFError, OSError) as error:
            self._kill()
            raise EngineError("engine_stopped", "Recognition stopped unexpectedly and starts again.") from error

    def _start(self) -> None:
        if self._process is not None:
            return
        self._set_status("starting")
        try:
            cards = slim(self._load_cards())
            context = multiprocessing.get_context("spawn")
            self._pipe, child = context.Pipe()
            # Without a limit the matrix library takes every core for a job of a few milliseconds.
            before = {name: os.environ.get(name) for name in ("VECLIB_MAXIMUM_THREADS", "OMP_NUM_THREADS",
                                                              "OPENBLAS_NUM_THREADS")}
            os.environ.update({name: value or "2" for name, value in before.items()})
            try:
                self._process = context.Process(
                    target=_serve, name="scanner", daemon=True,
                    args=(child, self._make_session, cards, self._images_dir, self._network_dir, self._state))
                self._process.start()
            finally:
                for name, value in before.items():
                    if value is None:
                        os.environ.pop(name, None)
            child.close()
            answer = self._exchange(None, self._start_timeout)
        except BaseException:
            self._kill()
            raise
        if answer[0] == "unavailable":
            self._kill()
            self._set_status("unavailable", answer[2])
            raise ReaderUnavailable(answer[1], answer[2])
        self._state = None
        self._used = time.monotonic()
        self.reader, self._new_network = answer[1], False
        if self._network_dir:
            self.network.found(answer[2])
        self._set_status("ready")
        self._watch()

    def _watch(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._timer = threading.Timer(max(.05, self._used + self._idle - time.monotonic()), self._idle_check)
        self._timer.daemon = True
        self._timer.start()

    def _idle_check(self) -> None:
        with self._lock:
            if self._process is None:
                return
            if time.monotonic() - self._used >= self._idle:
                self.stop()
            else:
                self._watch()

    def stop(self) -> None:
        """End the process and give its memory back. The next picture starts it again where it was."""
        with self._lock:
            if self._process is None:
                return
            try:
                answer = self._exchange(("stop",), 10.)
                self._state = answer[1] if answer[0] == "state" else None
                self._process.join(5.)
            except EngineError:
                pass
            self._kill()

    def _kill(self) -> None:
        process, pipe, timer = self._process, self._pipe, self._timer
        self._process = self._pipe = self._timer = None
        if timer:
            timer.cancel()
        if pipe:
            pipe.close()
        if process and process.pid:
            if process.is_alive():
                process.kill()
            process.join(5.)
        if self.status != "stopped":
            self._set_status("stopped")

    def _set_status(self, status: str, message: Optional[str] = None) -> None:
        self.status, self.message = status, message
        try:
            self._on_status(status, message)
        except Exception:
            logger.exception("Scanner status listener failed")
