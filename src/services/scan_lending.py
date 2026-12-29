"""One scanner engine, lent to one account at a time (multi-user; docs/MultiUser.md).

The recognition engine (text readers, picture networks) is expensive: one of them per account would not fit into a
small server. It also remembers the cards on one table, so pictures of two tables must not be mixed. So every account
has a scan session of its own (queue, results, questions, target collection, pictures, all in its own folder), and the
engine is lent: the account that reads pictures holds it; the others' pictures wait in their own queues.

Fair: the holder keeps the engine while it reads. It passes to the next account that waits when the holder has read
nothing for :data:`IDLE_SECONDS`, or when it has held it for :data:`SLICE_SECONDS` while somebody waited. When it
passes, the engine forgets the old table and learns the new account's last cards.

:class:`LentCore` is what a scan session sees: the interface of :class:`src.services.scan_core.ScanCore`. Commands that
only spare the engine work (forget a card, a picture of a card) are left out while another account holds it: the
session is right without them, as ``ScanCore._tell`` says.
"""

from __future__ import annotations

import logging
import threading
import time
import weakref
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from src.services.scan_core import CardSeen, CoreUnavailable, Known, Reading, ScanCore

logger = logging.getLogger(__name__)

IDLE_SECONDS = 20.0  # the holder read nothing for so long: the next account may take the engine
SLICE_SECONDS = 120.0  # the longest one account holds it while another one waits
WAIT_SECONDS = 3.0  # how soon a waiting session asks again
STALE_SECONDS = 30.0  # a waiting account that has not asked again for so long has given up its place
IN_USE = "in_use"


class ScannerPool:
    """The shared engine and who holds it. Thread-safe. :attr:`lock` guards only who holds it: the engine has a lock of its
    own, and it calls back into scan sessions, which take their own locks; holding this one meanwhile could deadlock."""

    def __init__(self, core: ScanCore, *, idle_seconds: float = IDLE_SECONDS, slice_seconds: float = SLICE_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.core = core
        self.lock = threading.RLock()
        self._idle, self._slice, self._clock = idle_seconds, slice_seconds, clock
        self._holder: Optional[str] = None
        self._since = 0.0  # when the holder took it
        self._used = 0.0  # its last reading
        self._waiting: "OrderedDict[str, float]" = OrderedDict()  # accounts whose pictures wait, first come first
        self._lent: "weakref.WeakValueDictionary[str, LentCore]" = weakref.WeakValueDictionary()
        core.on_status = self._status_changed
        core.known = lambda: self._of_holder("known", list)()
        core.wanted_reader = lambda: self._of_holder("wanted_reader", lambda: "automatic")()
        core.on_item = lambda card: self._of_holder("on_item", lambda _card: None)(card)
        core.wants_help = lambda: self._of_holder("wants_help", lambda: False)()
        core.on_question = lambda question: self._of_holder("on_question", lambda _question: None)(question)

    # ------------------------------------------------------------------ accounts
    def lent(self, account: str) -> "LentCore":
        """The core of an account's scan session (``account``: its id, or ``"owner"`` for the taken-over account)."""
        with self.lock:
            found = self._lent.get(account)
            if found is None:
                found = LentCore(self, account)
                self._lent[account] = found
            return found

    def _of_holder(self, name: str, otherwise: Callable[..., Any]) -> Callable[..., Any]:
        holder = self._lent.get(self._holder) if self._holder is not None else None
        return getattr(holder, name) if holder is not None else otherwise

    def _status_changed(self) -> None:
        for lent in list(self._lent.values()):
            try:
                lent.on_status()
            except Exception:  # one page that cannot be told must not keep the others from it
                logger.exception("A scan session could not be told about the scanner")

    @property
    def holder(self) -> Optional[str]:
        return self._holder

    def waiting(self) -> List[str]:
        with self.lock:
            return list(self._waiting)

    # ------------------------------------------------------------------ lending
    def take(self, account: str) -> bool:
        """Whether ``account`` holds the engine now; it is handed over if it is free or its turn has come.
        ``False``: another account holds it, and this one is next in line after those already waiting."""
        with self.lock:
            now = self._clock()
            for gone in [name for name, asked in self._waiting.items() if now - asked > STALE_SECONDS and name != account]:
                del self._waiting[gone]
            if self._holder == account:
                self._waiting.pop(account, None)
                return True
            first = next(iter(self._waiting), account)
            free = self._holder is None or now - self._used >= self._idle or (now - self._since >= self._slice and self._waiting)
            if not (free and first == account):
                self._waiting[account] = now  # keeps its place in the line, and shows that it still waits
                return False
            before = self._holder
            self._waiting.pop(account, None)
            self._holder, self._since, self._used = account, now, now
        if before is not None and before != account:
            # Outside the lock: the engine may call back into a session, which takes that session's lock.
            # The old table is forgotten; the engine learns the new one's last cards, one of which may still lie there.
            self.core.clear()
            lent = self._lent.get(account)
            self.core._tell("remember", lent.known() if lent is not None else [])
            logger.info("The scanner passes to another account")
        return True

    def used(self, account: str) -> None:
        with self.lock:
            if self._holder == account:
                self._used = self._clock()

    def give_back(self, account: str) -> None:
        """The account stops scanning (its session stops, or it is deleted)."""
        with self.lock:
            self._waiting.pop(account, None)
            held = self._holder == account
            if held:
                self._holder = None
        if held:
            self.core.clear()

    def state_for(self, account: str) -> Dict[str, Any]:
        """For an account's page: whether it holds the engine, and how many accounts wait before it. Names no other account."""
        with self.lock:
            line = list(self._waiting)
            return {"holds": self._holder == account, "in_use": self._holder not in (None, account),
                    "before": line.index(account) if account in line else 0}


class LentCore:
    """What one account's scan session sees of the shared engine (the interface of ``ScanCore``)."""

    def __init__(self, pool: ScannerPool, account: str) -> None:
        self._pool, self.account = pool, account
        self.on_status: Callable[[], None] = lambda: None
        self.known: Callable[[], List[Known]] = list
        self.wanted_reader: Callable[[], str] = lambda: "automatic"
        self.on_item: Callable[[CardSeen], None] = lambda card: None
        self.wants_help: Callable[[], bool] = lambda: False
        self.on_question: Callable[[Any], None] = lambda question: None

    @property
    def _core(self) -> ScanCore:
        return self._pool.core

    def _holds(self) -> bool:
        return self._pool.holder == self.account

    # ------------------------------------------------------------------ the same for everybody
    def status(self) -> Dict[str, Any]:
        found = dict(self._core.status())
        lent = self._pool.state_for(self.account)
        if lent["in_use"] and found.get("status") == "ready":
            found["message"] = "The scanner is reading another account's cards. Your pictures wait and are read next."
        return found

    def readers(self) -> List[str]:
        return self._core.readers()

    def better_soon(self) -> bool:
        return self._core.better_soon()

    def ask_for_better(self) -> None:
        """Preparing the accurate text reader helps every account; it does not touch anybody's table."""
        self._core.ask_for_better()

    def is_of_another(self, card_id: Optional[int], set_code: Optional[str]) -> bool:
        return self._core.is_of_another(card_id, set_code)

    def can_start(self) -> bool:
        return self._core.can_start()

    def one_artwork(self, card_id: Optional[int]) -> bool:
        return self._core.one_artwork(card_id)

    def contradiction(self, card_id: Optional[int], set_code: Optional[str], language: Optional[str]) -> Optional[str]:
        return self._core.contradiction(card_id, set_code, language)

    def identify(self, pixels: Any) -> Tuple[CardSeen, Any]:
        """One photo by itself: the engine does not remember it, so any account may ask, one at a time."""
        return self._core.identify(pixels)

    def read_with_each(self, pixels: Any) -> List[Dict[str, Any]]:
        return self._core.read_with_each(pixels)

    # ------------------------------------------------------------------ only while it holds the engine
    def read(self, jpeg: bytes, capture: Dict[str, Any]) -> Reading:
        """Raises ``CoreUnavailable("in_use")`` while another account holds the engine: the session keeps the picture and
        tries again (``UNAVAILABLE_SECONDS``)."""
        if not self._pool.take(self.account):
            raise CoreUnavailable(IN_USE, "The scanner is reading another account's cards. Your pictures wait and are read next.")
        try:
            return self._core.read(jpeg, capture)
        finally:
            self._pool.used(self.account)

    def take_help(self, answer: Any) -> None:
        if self._holds():
            self._core.take_help(answer)

    def done_with(self, item_id: str, again: bool = False, card_id: Optional[int] = None) -> None:
        if self._holds():
            self._core.done_with(item_id, again, card_id)

    def confirm_copy(self, item_id: str) -> Union[CardSeen, bool, None]:
        return self._core.confirm_copy(item_id) if self._holds() else None

    def clear(self) -> None:
        if self._holds():
            self._core.clear()

    def picture(self, item_id: str) -> Optional[bytes]:
        return self._core.picture(item_id) if self._holds() else None

    def stop(self) -> None:
        """This account's session stops; the engine stays for the others."""
        self._pool.give_back(self.account)


def stop_engine(pool: ScannerPool) -> None:
    """With the server."""
    pool.core.stop()


__all__ = ["IDLE_SECONDS", "IN_USE", "WAIT_SECONDS", "LentCore", "SLICE_SECONDS", "ScannerPool", "stop_engine"]
