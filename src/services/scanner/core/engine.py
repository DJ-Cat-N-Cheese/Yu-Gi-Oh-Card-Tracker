"""Run a scan session in its own process, started on the first picture and stopped when nobody scans.

The server stays free of models, reference pictures and OpenCV threads, a
crash costs one picture instead of the server, and after the idle time all of
the memory is given back. The cards seen survive a stop, a crash and a hang:
after every change the process hands over its memory. A picture it could not
read leaves its card open and visible.

``add_frame`` blocks for the time of one recognition. Call it from a worker.
"""
import logging
import multiprocessing
import os
import pickle
import signal
import sys
import threading
import time
from collections import deque, namedtuple
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np

from .crop import CropMatch, match_crop
from .helper import Answer, Question
from .network import NetworkSetup
from .portrait import CardPicture
from .readers import PICTURE, PREPARING, SPACE_GB, ReaderUnavailable, available_readers
from .session import Event, FrameMeta, Item, Known, ScanSession

logger = logging.getLogger(__name__)

# The few catalogue fields recognition uses. Sending these is much cheaper than whole records.
_Record = namedtuple("_Record", "id name type desc card_images card_sets race atk def_ linkval",
                     defaults=(None,) * 4)
_Image = namedtuple("_Image", "id")
_Set = namedtuple("_Set", "set_code set_rarity image_id variant_id set_name")
Cards = Dict[str, List[_Record]]


def slim(cards_by_language: Dict[str, Iterable]) -> Cards:
    return {language: [_Record(card.id, card.name, card.type, card.desc,
                               tuple(_Image(image.id) for image in card.card_images or ()),
                               tuple(_Set(s.set_code, s.set_rarity, s.image_id, s.variant_id, s.set_name)
                                     for s in card.card_sets or ()),
                               *(getattr(card, name, None) for name in ("race", "atk", "def_", "linkval")))
                       for card in cards]
            for language, cards in cards_by_language.items()}


class EngineError(RuntimeError):
    """The request was not answered. The cards seen so far are kept, and the same request may be sent again."""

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
    # Beside the network, whose own folder is replaced as a whole.
    beside = os.path.dirname(os.path.abspath(network_dir)) if network_dir else ""
    folder = beside and os.path.join(beside, "text_reader")
    return ScanSession(CoreCatalog(cards), create_reader(folder=folder), images_dir, GlyphNet.load(network_dir), reader_folder=folder)


_CHANGES = {"add_frame", "unread", "forget", "confirm_copy", "remember", "clear", "second_opinions", "take_help"}       # commands that change the memory


@dataclass
class _Memory:
    """All that the session knows, pickled by the process and opened only by it. Both sides keep a copy."""
    items: Dict[str, bytes] = field(default_factory=dict)
    rest: Optional[bytes] = None
    known: Sequence[Known] = ()         # the least of it, readable whatever happens to the rest

    def update(self, change: tuple) -> None:
        cleared, items, self.rest, self.known = change
        if cleared:
            self.items = {}
        self.items.update(items)

    def __bool__(self) -> bool:
        return self.rest is not None


def _change(session) -> tuple:
    def dump(value):
        return pickle.dumps(value, pickle.HIGHEST_PROTOCOL)

    cleared, items, rest = session.changes()
    return cleared, {name: dump(item) for name, item in items.items()}, dump(rest), session.known()


def _go_on(session, memory: _Memory) -> None:
    """Continue from this memory. If it cannot be opened, the cards seen are at least still known."""
    if not memory:
        session.clear()
        return
    try:
        session.restore({name: pickle.loads(item) for name, item in memory.items.items()}, pickle.loads(memory.rest))
    except Exception as error:
        logger.warning("Memory of the scan session not usable (%s)", type(error).__name__, exc_info=True)
        session.clear()
        session.remember(memory.known)


def _own_group() -> bool:
    """Everything this process starts ends with it, also when it is killed."""
    try:
        os.setpgid(0, 0)
        return True
    except (AttributeError, OSError):
        return False


def _end_group(leader: int) -> None:
    try:
        os.killpg(leader, signal.SIGKILL)
    except (AttributeError, OSError):       # no groups on this system, or nobody left in it
        pass


def _state(session) -> tuple:
    """The state of the reader, of its accurate level, whether the second reader still has something to tell, and why the
    reader could not be loaded."""
    reader = session.reader
    return getattr(reader, "state", "ready"), getattr(reader, "accurate", None), getattr(session, "waiting", False), getattr(reader, "reason", None)


def _questions(session) -> list:
    """What this command left open for the helper, see ``use_helper``."""
    return getattr(session, "take_questions", list)()


def _serve(pipe, make_session, cards, images_dir, network_dir, memory) -> None:
    own_group = _own_group()
    session = None
    try:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit())        # the server ends: clean up below
        try:
            session = make_session(cards, images_dir, network_dir)
        except ReaderUnavailable as error:
            pipe.send(("unavailable", error.code, str(error)))
            return
        del cards
        if memory:
            _go_on(session, memory)
        pipe.send(("ready", session.reader.name, session.net is not None, _state(session)))
        while True:
            limit, command, *values = pipe.recv()
            if command == "stop":
                return
            session.reader.deadline = time.monotonic() + limit
            try:
                answer = (match_crop(session, *values) if command == "match_crop"
                          else getattr(session, command)(*values))
                change = _change(session) if command in _CHANGES else None
                if change:
                    memory.update(change)
                pipe.send(("ok", answer, change, _state(session), _questions(session)))
            except ValueError as error:
                pipe.send(("invalid", str(error)))
            except (OSError, EOFError) as error:            # the text reader, even at the second try
                logger.warning("Picture not read (%s)", type(error).__name__)
                pipe.send(("not_read", _state(session)))
            except Exception as error:                      # one bad picture must not end the session
                logger.warning("Recognition failed (%s)", type(error).__name__, exc_info=True)
                _go_on(session, memory)                     # undo what the picture may have changed halfway
                pipe.send(("failed", type(error).__name__))
    except (EOFError, BrokenPipeError, KeyboardInterrupt):
        pass                                                # the server went away
    finally:
        if session is not None:
            getattr(session, "close", session.reader.close)()
        pipe.close()
        if own_group and multiprocessing.parent_process() is not None:
            _end_group(os.getpid())                         # nothing it started may stay behind


class ScanEngine:
    """``status`` is ``stopped``, ``starting``, ``ready``, ``paused`` or ``unavailable``.

    While macOS gets its text recognition ready, it stays ``starting`` and ``message`` says so. Pictures of that time
    are not lost: their cards stay open, and the next picture finds the same helper further on.
    """
    GETTING_READY = "Getting text recognition ready. This can take a few minutes the first time."
    # Why the accurate level of a Mac does not read, by ``accurate`` in ``details``. A simpler one helps out meanwhile.
    SIMPLER = {"preparing": "More accurate reading is being prepared. Until then more cards need your confirmation.",
               "space": f"More accurate reading needs {SPACE_GB} GB of free disk space. Until then more cards need your confirmation.",
               "faulty": "More accurate reading does not work properly on this Mac at the moment. More cards need your confirmation."}
    REPLACED = ("The text reader you chose does not answer at the moment. The automatic choice reads instead. It changes "
                "back by itself.")
    NO_DOWNLOAD = ("Text recognition could not be downloaded, because its makers' server cannot be reached. It is tried "
                   "again every minute while you scan. Cards can still be added by search.")
    REPLACED_NO_DOWNLOAD = ("The text reader you chose could not be downloaded yet. The automatic choice reads instead. The "
                            "download is tried again by itself.")
    # What the page is told in these states of the reader. In all but the first an open result may only be due to it.
    WORKING = {"ready": None, "simple": SIMPLER["preparing"], "chosen": None, "replaced": REPLACED}
    LIVE = 60.                          # seconds after a picture of the camera in which the scan session counts as running
    SCANNING = "Not compared while cards are being scanned. Try again a minute after the last picture."
    FAILURES, PAUSE = 3, 60.            # after so many unread pictures in a row, one try in so many seconds
    PREPARE_AGAIN = 5.
    COLLECT = 1.                        # seconds between questions to the second reader
    TAP = 1.                            # seconds a tap waits before it is only accepted
    GRACE = 5.                          # seconds the process has to answer after the limit it was given

    def __init__(self, load_cards: Callable[[], Dict[str, Iterable]], images_dir: str, network_dir: str = "",
                 *, idle_seconds: float = 300., start_timeout: float = 240., timeout: float = PICTURE,
                 on_status: Callable[[str, Optional[str]], None] = lambda status, message: None,
                 make_session: Callable = _default_session,
                 network: Optional[NetworkSetup] = None,
                 on_item: Optional[Callable[[Item], None]] = None,
                 on_question: Callable[[Question], None] = lambda question: None):
        self._load_cards, self._images_dir, self._network_dir = load_cards, images_dir, network_dir
        self._idle, self._start_timeout, self._timeout = idle_seconds, start_timeout, timeout
        self._on_status, self._make_session, self._on_item = on_status, make_session, on_item
        self._on_question = on_question
        self._lock = threading.RLock()
        self._process = self._pipe = self._timer = None
        self._memory = _Memory()
        self._remembered: List[Known] = []
        self._forgotten: "deque[str]" = deque()     # waiting for a free moment of the process
        self._again: set = set()                    # those of them that are taken once more
        self._confirmed: "deque[str]" = deque()
        self._late: List[Item] = []                 # answers for which no picture came, and no ``on_item``
        self._waiting = False                       # the second reader works on something
        self._collector: Optional[threading.Timer] = None
        self._accurate: Optional[str] = None
        self._reader_reason: Optional[str] = None
        self._ended = False                         # by ``stop``, perhaps while a command was running
        self._depth = 0
        self._reader_state = "cold"
        self._new_catalog = False
        self._limits: Dict[str, float] = {}
        self._new_limits = False
        self._chosen: Optional[str] = None
        self._new_reader = False
        self._helper = self._new_helper = False
        self._failures, self._paused_until = 0, 0.
        self._used, self._live = 0., float("-inf")      # the last command, the last picture of the camera
        self.status, self.message = "stopped", None
        self.reader: Optional[str] = None
        self._new_network = False
        self.network = network or NetworkSetup(network_dir)
        self.network._on_change = self._network_changed

    def details(self) -> Dict[str, Any]:
        """For the status line of the page: which reader works, and what became of the small print network.

        ``accurate``: the accurate level of a Mac in one word, ``ready``, ``preparing``, ``space`` or ``faulty``. ``None``
        elsewhere, before the start, and with another reader chosen. ``needs_gb``: the free disk space it needs.
        ``reader_reason``: why the text reader could not be loaded, for example ``download_failed``, or ``None``.
        """
        return dict(status=self.status, message=self.message, reader=self.reader,
                    simple=self._weaker, chosen=self._chosen, network=self.network.details(),
                    accurate=self._accurate, needs_gb=SPACE_GB, reader_reason=self._reader_reason)

    def _hint(self) -> Optional[str]:
        """What the page is told while this reader works."""
        if self._reader_state == "replaced" and self._reader_reason == "download_failed":
            return self.REPLACED_NO_DOWNLOAD
        if self._reader_state == "simple":
            return self.SIMPLER.get(self._accurate, self.SIMPLER["preparing"])
        return self.WORKING[self._reader_state]

    @property
    def _weaker(self) -> bool:
        return self._reader_state in self.WORKING and self._reader_state != "ready"

    @staticmethod
    def readers() -> Tuple[str, ...]:
        """The text readers a person can choose here, out of ``accurate``, ``fast`` and ``doctr``. Starts nothing."""
        return available_readers()

    def set_reader(self, name: Optional[str]) -> None:
        """Read with this one from the next picture on, until the app ends. ``None``: automatic. Never waits.

        ``ValueError`` if it is not one of ``readers()``. If it stops answering later, the automatic choice reads.
        """
        if name is not None and name not in self.readers():
            raise ValueError(f"The text reader {name} is not available on this computer.")
        if name != self._chosen:
            self._chosen, self._new_reader = name, True

    def use_helper(self, on: bool) -> None:
        """Whether somebody answers questions about what stays open. Then ``on_question`` gets them, from any thread and
        while a picture may be waiting, so it must return at once. Never waits; counts from the next picture on."""
        if on != self._helper:
            self._helper, self._new_helper = on, True

    def take_help(self, answer: Answer) -> None:
        """What the helper read. If it settles something, ``on_item`` gets the item. Waits while a picture is read."""
        item = None
        try:
            with self._answering(), self._busy():
                if self._process is not None and self._helper:
                    item = self._command("take_help", answer)
        except (EngineError, ValueError) as error:
            logger.warning("Answer of the helper not taken (%s)", error)
        self._deliver([item] if item is not None else [])

    def read_with_each(self, image: np.ndarray) -> List[Dict[str, Any]]:
        """For the lab: what each of ``readers()`` sees in this picture, one after the other. Decides nothing.

        One dict each: ``reader``, ``ms``, ``lines`` (``text``, ``confidence``) and ``error`` in words, or ``None``.
        It takes seconds in which no card can be read, so while cards are scanned every ``error`` says to come back later.
        """
        if time.monotonic() - self._live < self.LIVE:
            return [{"reader": name, "ms": None, "lines": [], "error": self.SCANNING} for name in self.readers()]
        with self._answering():
            return self._ask("read_with_each", image)

    def _network_changed(self) -> None:
        self._new_network = self.network.state == "ready"
        self._set_status(self.status, self.message)

    # -- pictures ---------------------------------------------------------

    def add_frame(self, image: np.ndarray, meta: FrameMeta) -> List[Event]:
        """One picture. If it cannot be read even now, its card stays open: ``not_read`` in the events.

        Raises ``ValueError`` for an unusable picture, and ``EngineError`` only when recognition does not start again.
        """
        self._live = time.monotonic()
        with self._answering(), self._busy():
            try:
                events = self._read("add_frame", image, meta)
            except EngineError as error:
                if self._ended:
                    raise
                logger.warning("Picture not read (%s)", error.code)
                events = self._ask("unread", meta)
            self._live = time.monotonic()
            items, self._late = [*self._late, *self._confirm_waiting()], []
            return [*events, *(Event("item", meta.capture_id, item=item, item_id=item.id) for item in items)]

    def read_picture(self, image: np.ndarray) -> Item:
        """One finished picture of one card: named, ready or open. The card on the table is not touched."""
        with self._answering():
            return self._read("read_picture", image)

    def prepare(self) -> None:
        """Get text recognition ready in the background. Call it when the app starts; it returns at once.

        Only on a Mac: elsewhere the reader takes about 3 GB of memory and is loaded when scanning starts.
        """
        if sys.platform != "darwin":
            return
        threading.Thread(target=self._prepare, name="scanner-prepare", daemon=True).start()

    def _prepare(self) -> None:
        while True:
            try:
                with self._answering():
                    self._ask("prepare")
                return
            except (EngineError, ReaderUnavailable) as error:
                if self._ended or self._reader_state != "preparing":
                    logger.warning("Text recognition not prepared (%s)", error.code)
                    return
            time.sleep(self.PREPARE_AGAIN)          # pictures go first
            if self._ended:
                return

    def picture(self, item_id: str) -> Optional[CardPicture]:
        """The straightened colour picture of the item, for the server to keep. ``None`` if the card was not located.

        Never waits: it comes from the copy of the memory kept here.
        """
        kept = self._memory.items.get(item_id)
        if kept is None or item_id in self._forgotten:
            return None
        try:
            return pickle.loads(kept).picture
        except Exception as error:
            logger.warning("Picture of an item not usable (%s)", type(error).__name__)
            return None

    def match_crop(self, crop: np.ndarray, card_id: int, owned=()) -> CropMatch:
        """The exact printing of a saved scan, by the same rules as a live one. The card on the table is not touched."""
        with self._answering():
            found = self._read("match_crop", crop, card_id, tuple(owned))
            if self._weaker and found.state != "certain":
                raise EngineError("reader_simple", self._hint() or
                                  "Old scans wait until the automatic text reader is chosen again.")    # later again
            return found

    def forget(self, item_id: str, again: bool = False) -> None:
        """Never waits: while a picture is being read, it counts from the next one on."""
        if again:
            self._again.add(item_id)
        self._forgotten.append(item_id)
        if self._lock.acquire(blocking=False):
            try:
                if self._process is not None:
                    self._forget_waiting()
            except EngineError as error:
                logger.warning("Forgotten with the next picture (%s)", error.code)
            finally:
                self._lock.release()

    def confirm_copy(self, item_id: str) -> Union[Item, bool, None]:
        """The user says: the repeated card is one more copy. ``None`` if the item is unknown or already settled.

        Waits a second at most. ``True``: accepted while a picture is being read. The item comes with the events of
        that picture. If it is none of the live ones, ``on_item`` gets it when it is done, or else the next live one
        brings it.
        """
        if not self._lock.acquire(timeout=self.TAP):
            if item_id not in self._memory.items:
                return None
            if item_id not in self._confirmed:      # tapped twice
                self._confirmed.append(item_id)
            self._answer_waiting()                  # it may have ended just now
            return True
        try:
            return self._tell("confirm_copy", item_id)
        finally:
            self._lock.release()

    def _confirm_waiting(self) -> List[Item]:
        items = []
        while self._confirmed:
            try:
                item = self._ask("confirm_copy", self._confirmed[0])
            except EngineError as error:                # what the picture brought must not be lost over this
                logger.warning("Confirmed with the next picture (%s)", error.code)
                break
            self._confirmed.popleft()
            if item is not None:
                items.append(item)
        return items

    @contextmanager
    def _answering(self):
        """Around a command that may take long: answers that came meanwhile are dealt with when it is over."""
        try:
            yield
        finally:
            self._answer_waiting()

    def _answer_waiting(self) -> None:
        """Without waiting: whoever has the lock now does it when that command is over."""
        items: List[Item] = []
        while self._confirmed and not self._ended and self._lock.acquire(blocking=False):
            try:
                items += self._confirm_waiting()
                if self._confirmed:
                    break                               # not now: with the next command
            except ReaderUnavailable as error:
                logger.warning("Not confirmed (%s)", error.code)
                break
            finally:
                self._lock.release()
        self._deliver(items)

    def _collect_soon(self) -> None:
        if self._collector is None:
            self._collector = threading.Timer(self.COLLECT, self._collect)
            self._collector.daemon = True
            self._collector.start()

    def _collect(self) -> None:
        """Fetch what the second reader found. Pictures go first: while one is read, this waits for the next time."""
        self._collector = None
        items: List[Item] = []
        if not self._lock.acquire(blocking=False):
            self._collect_soon()
            return
        try:
            if self._process is None or self._ended:
                return
            with self._busy():
                items = self._command("second_opinions")
            if self._on_item is None:                   # under the lock, as the pictures that take them along
                self._late, items = [*self._late, *items], []
        except (EngineError, ValueError) as error:
            logger.warning("Second reading not fetched (%s)", error)
        finally:
            self._lock.release()
        self._deliver(items)

    def _deliver(self, items: List[Item]) -> None:
        """Items that changed without a picture: at once to ``on_item``, or else with the next live picture."""
        if self._on_item is None:
            self._late += items
            return
        for item in items:
            try:
                self._on_item(item)
            except Exception:
                logger.exception("Scanner item listener failed")

    def remember(self, items: Sequence[Known]) -> None:
        """Call once after a start of the server with the items of the open scan session, oldest first.

        Nothing is started for it. Without it the card still on the table would come back as a new one.
        """
        with self._lock:
            self._remembered = list(items)

    def clear(self) -> None:
        with self._lock:
            self._remembered = []
            self._forgotten.clear()
            self._again.clear()
            self._confirmed.clear()
            self._late = []
            self._tell("clear")

    def catalog_changed(self) -> None:
        """Use the new catalogue from the next picture on. The card on the table is kept. Never waits."""
        self._new_catalog = True

    def set_limits(self, limits: Dict[str, float]) -> None:
        """Use these from the next picture on, also in every later process, until the app ends. Never waits.

        ``ScanSession.LIMITS`` names them with their bounds; ``ValueError`` for anything else.
        """
        ScanSession.check_limits(limits)
        self._limits = {**self._limits, **limits}
        self._new_limits = True

    # -- process ----------------------------------------------------------

    @contextmanager
    def _busy(self):
        """The lock for a command. A ``stop`` from now on ends the command, whatever it is doing."""
        with self._lock:
            if not self._depth:
                self._ended = False
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1

    def _check_ended(self) -> None:
        if self._ended:
            raise EngineError("engine_stopped", "Recognition was stopped.")

    def _tell(self, command, *values):
        """Commands about the memory of the session. A stopped one is started for it only if it has any."""
        with self._busy():
            if self._process is not None or self._memory:
                return self._ask(command, *values)
            return None

    def _read(self, command, *values):
        """Commands that need the text reader. After several failures in a row it gets a rest."""
        with self._busy():
            if self._failures >= self.FAILURES and time.monotonic() < self._paused_until:
                raise EngineError("reader_paused", self.message or "")
            try:
                answer = self._ask(command, *values)
                if command == "add_frame" and answer and answer[0].reason == "not_read":
                    self._failed()
                    return answer
            except EngineError as error:
                if error.code != "recognition_failed":
                    self._failed()
                if error.code == "reader_failed" and self._reader_state == "preparing":
                    raise EngineError("reader_preparing", self.GETTING_READY) from error
                raise
            if self._failures:
                self._failures = 0
                self._works()
            return answer

    def _failed(self) -> None:
        if self._reader_state == "preparing":
            return
        self._failures += 1
        if self._failures >= self.FAILURES:
            self._paused_until = time.monotonic() + self.PAUSE
            self._set_status("paused", self.NO_DOWNLOAD if self._reader_reason == "download_failed" else
                             "Text recognition does not answer at the moment. It is tried again every minute. Cards can "
                             "still be added by search.")

    def _forget_waiting(self) -> None:
        while self._forgotten:
            item_id = self._forgotten[0]
            self._command("forget", item_id, item_id in self._again)
            self._forgotten.popleft()
            self._again.discard(item_id)

    def _ask(self, command, *values):
        with self._busy():
            if self._new_catalog:
                self._new_catalog = False
                self._stop()
            self._start()
            if self._new_network:
                self._new_network = False
                self.network.found(bool(self._command("use_network", self._network_dir)))
            if self._new_limits:
                self._new_limits = False
                self._command("set_limits", self._limits)
            if self._new_reader:
                self._new_reader = False
                self.reader = self._command("use_reader", self._chosen)
            if self._new_helper:
                self._new_helper = False
                self._command("use_helper", self._helper)
            if self._remembered:
                known, self._remembered = self._remembered, []      # once, whatever becomes of it
                try:
                    self._command("remember", known)
                except (EngineError, ValueError) as error:
                    logger.warning("Earlier items not remembered (%s)", error)
                    self._start()
            self._forget_waiting()
            return self._command(command, *values)

    def _command(self, command, *values):
        kind, *answer = self._exchange((self._timeout, command, *values), self._timeout + self.GRACE)
        self._used = time.monotonic()
        if kind == "ok":
            value, change, state, questions = answer
            self._reader_is(state)
            for question in questions:
                self._on_question(question)
            if change:
                self._memory.update(change)
            return value
        if kind == "invalid":
            raise ValueError(answer[0])
        if kind == "not_read":
            self._reader_is(answer[0])
            raise EngineError("reader_failed", "Text recognition did not answer.")
        raise EngineError("recognition_failed", "This picture could not be recognised.")

    def _reader_is(self, state: tuple) -> None:
        self._reader_state, self._accurate, self._waiting, self._reader_reason = state
        if self._waiting:
            self._collect_soon()
        if self.status in ("starting", "ready"):
            self._works()

    def _works(self) -> None:
        if self._reader_state in self.WORKING:
            message = self._hint()
            if (self.status, self.message) != ("ready", message):
                self._set_status("ready", message)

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
        message = self.message
        self._set_status("starting", message or self.GETTING_READY)
        try:
            cards = slim(self._load_cards())
            self._check_ended()                     # loading takes seconds, and there was nothing to kill yet
            context = multiprocessing.get_context("spawn")
            self._pipe, child = context.Pipe()
            # Without a limit the matrix library takes every core for a job of a few milliseconds.
            before = {name: os.environ.get(name) for name in ("VECLIB_MAXIMUM_THREADS", "OMP_NUM_THREADS",
                                                              "OPENBLAS_NUM_THREADS")}
            os.environ.update({name: value or "2" for name, value in before.items()})
            try:
                self._process = context.Process(
                    target=_serve, name="scanner", daemon=True,
                    args=(child, self._make_session, cards, self._images_dir, self._network_dir, self._memory))
                self._process.start()
                self._check_ended()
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
        self._used = time.monotonic()
        self._new_limits, self._new_reader = bool(self._limits), self._chosen is not None
        self.reader, self._new_network, self._new_helper = answer[1], False, self._helper
        self._reader_state, self._accurate, self._waiting, self._reader_reason = answer[3]
        if self._network_dir:
            self.network.found(answer[2])
        if self._failures >= self.FAILURES:
            self._set_status("paused", message)
        elif self._reader_state == "ready":
            self._set_status("ready")
        else:
            self._set_status("starting", self.GETTING_READY)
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
            if time.monotonic() - self._used >= (PREPARING if self._reader_state == "preparing" else self._idle):
                self._stop()
            else:
                self._watch()

    def stop(self) -> None:
        """End the process and give its memory back. The next picture starts it again where it was.

        Never waits for a picture: one that is being read is given up, its ``add_frame`` raises ``engine_stopped``.
        The same while recognition starts.
        """
        self._ended = True                          # first, or a process that starts right now is overlooked
        if not self._lock.acquire(blocking=False):
            process = self._process
            if process and process.pid:
                _end_group(process.pid)
                process.kill()
            return
        try:
            self._stop()
        finally:
            self._lock.release()

    def _stop(self) -> None:
        if self._process is None:
            return
        try:
            self._pipe.send((0., "stop"))
            self._process.join(5.)
        except OSError:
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
            _end_group(process.pid)             # with everything it started, before another one may begin
            if process.is_alive():
                process.kill()
            process.join(5.)
        if self.status != "stopped":
            self._set_status("stopped", self.message if self._failures >= self.FAILURES else None)

    def _set_status(self, status: str, message: Optional[str] = None) -> None:
        self.status, self.message = status, message
        try:
            self._on_status(status, message)
        except Exception:
            logger.exception("Scanner status listener failed")
