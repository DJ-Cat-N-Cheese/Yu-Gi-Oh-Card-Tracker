"""The only place that knows the scanner core (``src/services/scanner/core``).

The scan session hands over one picture and gets a :class:`Reading`; how the core recognises cards,
follows the one on the table and notices a repeated picture is its own business. A change of the core's
interface is a change of this file only.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import io
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, fields
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from src.services import lab_scanner
from src.services.card_scans import contradiction

logger = logging.getLogger(__name__)

PACKAGE = "src.services.scanner.core"
IMAGES_DIR = os.path.join("data", "images")
NETWORK_DIR = os.path.join("data", "models", "small_print")
_REGION = re.compile(r"-[A-Z]{1,2}(?=\d)")  # of a set code


# What may be changed in the scan lab: label, step and usual value. The core has the bounds (``ScanSession.LIMITS``).
LIMITS = {
    "ENOUGH_PICTURES": ("Sharp pictures of a card at full pace", 1, 6),
    "MOST_PICTURES": ("Most pictures of a card", 1, 12),
    "SLOW": ("Seconds between pictures after that", 0.5, 2),
}


@dataclass(frozen=True)
class Part:
    """One thing about a card and how sure the scanner is: ``certain``, ``suggested`` or ``unknown``."""

    value: Any = None
    state: str = "unknown"
    options: Tuple[Any, ...] = ()


@dataclass(frozen=True)
class CardSeen:
    id: str
    ready: bool
    reason: Optional[str]
    card_id: Optional[int]
    name: Optional[str]
    image_id: Optional[int]
    variant_id: Optional[str]
    set_code: Part = Part()
    rarity: Part = Part()
    language: Part = Part()
    first_edition: Part = Part()
    read_code: Optional[str] = None  # clearly printed, but not in the catalog
    evidence: Tuple[str, ...] = ()
    open: Tuple[str, ...] = ()  # everything a person still has to say
    proposal: Any = None  # the core's most likely printing as a whole
    likely: Tuple[Any, ...] = ()  # without a complete proposal: a few printings, the best first
    repeats: Optional[str] = None  # maybe that card once more, maybe one more copy: only a person can tell


@dataclass(frozen=True)
class Reading:
    """What one picture led to."""

    accepted: bool = True
    reason: Optional[str] = None
    item_id: Optional[str] = None  # the card the picture belongs to
    more: bool = False  # another picture of the same card would help
    after: float = 0.0  # seconds to wait for it
    lamp: bool = False  # a lamp mirrors on the card, and the camera leaves the rest of it dark
    cards: Tuple[CardSeen, ...] = ()

    @property
    def unread(self) -> bool:
        """The reader did not answer. The card is known to lie there; the same picture may be sent again."""
        return self.reason == "not_read"


class CoreUnavailable(RuntimeError):
    """Nothing can be recognised on this computer now; the pictures have to wait."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class PictureFailed(RuntimeError):
    """This picture was not read. ``again``: another try may help."""

    def __init__(self, code: str, message: str, again: bool = True) -> None:
        super().__init__(message)
        self.code, self.again = code, again


def installed() -> bool:
    try:
        return importlib.util.find_spec(PACKAGE) is not None
    except ImportError:
        return False


def _engine_type() -> Any:
    return importlib.import_module(f"{PACKAGE}.engine").ScanEngine


def _part(value: Any) -> Part:
    return Part(value.value, value.state, tuple(value.options))


def _language(value: Any) -> Part:
    """The core names Spanish as set codes do, the app as everybody else."""
    part = _part(value)
    return Part({"SP": "ES"}.get(part.value, part.value), part.state, tuple({"SP": "ES"}.get(option, option) for option in part.options))


def _card(item: Any) -> CardSeen:
    return CardSeen(
        id=item.id, ready=item.state == "ready", reason=item.reason, card_id=item.card_id, name=item.name,
        image_id=item.image_id, variant_id=item.variant_id, set_code=_part(item.set_code), rarity=_part(item.rarity),
        language=_language(item.language), first_edition=_part(item.first_edition), read_code=item.read_code,
        evidence=tuple(item.evidence), open=tuple(getattr(item, "open", ())),
        proposal=getattr(item, "proposal", None),
        likely=tuple(getattr(item, "likely", None) or ()), repeats=getattr(item, "repeats", None))


def reading_of(events: List[Any]) -> Reading:
    """The core's events for one picture as one answer."""
    frame = next((event for event in events if event.type == "frame"), None)
    cards = tuple(_card(event.item) for event in events if event.type == "item" and event.item is not None)
    unknown = {event.type for event in events} - {"frame", "item"}
    if unknown:
        raise PictureFailed("unknown_event", f"The scanner answered something this version does not know: {sorted(unknown)}", again=False)
    if frame is None:
        return Reading(cards=cards, item_id=cards[-1].id if cards else None)
    return Reading(accepted=frame.accepted, reason=frame.reason, item_id=frame.item_id, more=frame.more, after=frame.after,
                   lamp=getattr(getattr(frame, "light", None), "advice", None) == "move_lamp", cards=cards)


def _tell_the_lab(events: List[Any], reading: Reading) -> None:
    card = reading.cards[-1] if reading.cards else None
    light = next((event.light for event in events if getattr(event, "light", None) is not None), None)
    measured = {name: getattr(light, name) for name in ("sharpness", "brightness", "glare")} if light is not None else None
    lab_scanner.decided(reading.accepted, reading.reason or (card.reason if card else None), card.name if card else None, measured)


def _name(capture: Mapping[str, Any]) -> str:
    return "Picture " + str(capture.get("capture_id", ""))[-6:]


def _log_lines(reading: Reading) -> List[str]:
    """For the log in the scan lab: what was found, and how sure the scanner is."""
    lines = [] if reading.accepted else [f"not used, {(reading.reason or 'unknown').replace('_', ' ')}"]
    for card in reading.cards:
        parts = [f"{name} {part.value or '/'.join(map(str, part.options)) or 'not read'} ({part.state})"
                 for name, part in (("set code", card.set_code), ("rarity", card.rarity), ("language", card.language), ("1st edition", card.first_edition))]
        lines.append(", ".join([card.name or "card not recognized", *parts, "ready" if card.ready else f"asks: {(card.reason or 'unknown').replace('_', ' ')}"]))
    return lines


def _pixels(jpeg: bytes) -> Any:
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(jpeg)) as image:
        upright = ImageOps.exif_transpose(image).convert("RGB")
    return np.asarray(upright)[:, :, ::-1].copy()  # the core expects blue first, as OpenCV has it


def _all_cards(service: Any) -> Dict[str, Any]:
    """Every catalog language on this computer. Runs on the worker."""
    from src.services.ygo_api import _read_cards_file

    cards = dict(service._cards_cache)
    for language in service.database_languages():
        if language not in cards:
            try:
                cards[language] = _read_cards_file(service._get_db_file(language))
            except (OSError, ValueError) as error:
                logger.warning("The scanner goes without the %s catalog: %s", language, error)
    if not cards:
        raise CoreUnavailable("no_catalog", "There is no card catalog yet. Update the catalog first.")
    return cards


@dataclass(frozen=True)
class Known:
    """A card reported before this start; the fields of the core's own class."""

    item_id: str
    card_id: int
    device: Optional[str] = None
    placement: Optional[str] = None


def _takes(make: Callable[..., Any], name: str) -> bool:
    try:
        return name in inspect.signature(make).parameters
    except (TypeError, ValueError):
        return False


class ScanCore:
    """Blocking; used by the worker of the scan session, except :meth:`status` and :meth:`identify`."""

    def __init__(self, service: Any, on_status: Callable[[], None] = lambda: None,
                 make_engine: Optional[Callable[..., Any]] = None) -> None:
        self._service, self._make_engine = service, make_engine
        self.on_status = on_status
        self.wanted_reader: Callable[[], str] = lambda: "automatic"
        self._reader = "automatic"
        self.wants_help: Callable[[], bool] = lambda: False  # whether somebody takes questions about what stays open
        self.on_question: Callable[[Any], None] = lambda question: None  # returns at once
        self.known: Callable[[], List[Known]] = list  # the last cards, oldest first; one of them may still lie there
        self.on_item: Callable[[CardSeen], None] = lambda card: None  # a card that was finished without a new picture
        self._engine: Any = None
        self._starting = threading.Lock()  # the agents' photo scan may be first
        self._cards: Any = None  # the catalog the engine knows
        self._read: Any = None  # the English catalog as the engine got it
        self._counted: Any = None  # the catalog ``_known`` was made from
        self._known: Dict[int, Any] = {}

    def status(self) -> Dict[str, Any]:
        """``{status, message, reader}``; ``status`` is stopped, starting, ready or unavailable."""
        if self._engine is not None:
            details = self._engine.details()
            return {"status": details["status"], "message": details.get("message"), "reader": details.get("reader")}
        if not self.can_start():
            return {"status": "unavailable", "message": "The scanner is not part of this installation.", "reader": None}
        return {"status": "stopped", "message": None, "reader": None}

    def better_soon(self) -> bool:
        """A simpler text reader helps out while the accurate one is being prepared: what it cannot read may be read then."""
        details = self._engine.details() if self._engine is not None else {}
        return bool(details.get("simple")) and details.get("accurate") == "preparing"

    def ask_for_better(self) -> None:
        """Returns at once; :meth:`better_soon` knows more a moment later."""
        if hasattr(self._engine, "prepare"):
            self._engine.prepare()

    def readers(self) -> List[str]:
        """The text readers a person can choose here. Empty: this scanner core chooses by itself only."""
        try:
            engine = self._engine or (_engine_type() if self._make_engine is None and installed() else None)
        except ImportError:  # the core is there, its packages are not (an installation without the scanner's extras)
            return []
        return list(engine.readers()) if hasattr(engine, "readers") else []

    def _use_reader(self, engine: Any) -> None:
        wanted = self.wanted_reader()
        if wanted != self._reader and hasattr(engine, "set_reader"):
            self._reader = wanted
            try:
                engine.set_reader(None if wanted == "automatic" else wanted)
            except ValueError:  # it was there when it was chosen; a picture must not fail because of it
                logger.warning("The text reader %s cannot run here; the scanner chooses by itself", wanted)
                engine.set_reader(None)

    def take_help(self, answer: Any) -> None:
        """An answer to such a question. If it settles something, :attr:`on_item` gets the card."""
        self._tell("take_help", answer)

    def can_start(self) -> bool:
        return self._engine is not None or self._make_engine is not None or installed()

    def one_artwork(self, card_id: Optional[int]) -> bool:
        """Whether the catalog knows exactly one artwork of this card."""
        card = self._card(card_id)
        return card is not None and len({image.id for image in card.card_images or ()}) == 1

    def is_of_another(self, card_id: Optional[int], set_code: Optional[str]) -> bool:
        """Whether the catalog has this set code, but on another card."""
        if not set_code or self._card(card_id) is None:
            return False
        wanted = _REGION.sub("-", set_code.upper())             # in whichever language: the catalog may have only the English one
        return any(_REGION.sub("-", printing.set_code.upper()) == wanted for card in self._known.values() if card.id != card_id
                   for printing in card.card_sets or ())

    def contradiction(self, card_id: Optional[int], set_code: Optional[str], language: Optional[str]) -> Optional[str]:
        """Why a card with this set code cannot be in this language, in a sentence, or ``None``. The rule is the one of the kept scans."""
        return contradiction(self._card(card_id), {"set_code": set_code, "language": language}) if set_code and language else None

    def _catalog(self) -> Dict[str, Any]:
        cards = _all_cards(self._service)
        self._read = cards.get("en")
        return cards

    def _card(self, card_id: Optional[int]) -> Any:
        """From the catalog of the app. After a start nobody may have opened it yet, and while it is updated it is not there:
        then the one the engine has, or the last one. Without a card the checks above would let everything pass."""
        cards = getattr(self._service, "_cards_cache", {}).get("en") or self._counted or self._read
        if cards is None:
            try:
                cards = self._catalog().get("en")
            except (CoreUnavailable, AttributeError):  # no catalog on this computer
                cards = None
        if cards is not None and cards is not self._counted:
            self._known = {card.id: card for card in cards}
            self._counted = cards
        return self._known.get(card_id)

    def _start(self) -> Any:
        """The engine, which knows the catalog the app has now."""
        with self._starting:
            engine = self._started()
            cards = getattr(self._service, "_cards_cache", {}).get("en")
            if cards is not self._cards:  # updated since; the engine reads it before the next picture
                if self._cards is not None:
                    engine.catalog_changed()
                self._cards = cards
            self._use_reader(engine)
            if hasattr(engine, "use_helper"):
                engine.use_helper(self.wants_help())
            return engine

    def _started(self) -> Any:
        if self._engine is None:
            make = self._make_engine
            if make is None:
                if not installed():
                    raise CoreUnavailable("not_installed", "The scanner is not part of this installation.")
                make = _engine_type()
            more = {"on_item": lambda item: self.on_item(_card(item))} if _takes(make, "on_item") else {}
            if _takes(make, "on_question"):
                more["on_question"] = lambda question: self.on_question(question)
            self._engine = make(self._catalog, IMAGES_DIR, NETWORK_DIR,
                                on_status=lambda _status, _message: self.on_status(), **more)
            self._offer_limits(self._engine)
            self._tell("remember", self.known())
        return self._engine

    @staticmethod
    def _offer_limits(engine: Any) -> None:
        if not hasattr(engine, "set_limits"):
            return
        bounds = importlib.import_module(f"{PACKAGE}.session").ScanSession.LIMITS
        for name, (label, step, usual) in LIMITS.items():
            if name in bounds:
                low, high = bounds[name]
                lab_scanner.offer(lab_scanner.Limit(name, label, low, high, step, usual,
                                                    lambda value, name=name: engine.set_limits({name: value})))

    def read(self, jpeg: bytes, capture: Dict[str, Any]) -> Reading:
        """Recognise one picture. ``capture`` holds the fields of the core's ``FrameMeta``."""
        name, began = _name(capture), time.monotonic()
        lab_scanner.note(f"{name}: reading, {len(jpeg) // 1024} kB")
        try:
            events = self._events(jpeg, capture)
            reading = reading_of(events)
        except (CoreUnavailable, PictureFailed) as error:
            lab_scanner.note(f"{name}: {error.code}. {error}", bad=True)
            if isinstance(error, PictureFailed):
                lab_scanner.decided(False, error.code)
            raise
        for line in _log_lines(reading):
            lab_scanner.note(f"{name}: {line}")
        lab_scanner.note(f"{name}: done after {round((time.monotonic() - began) * 1000)} ms" + (", another picture would help" if reading.more else ""))
        _tell_the_lab(events, reading)
        return reading

    def _events(self, jpeg: bytes, capture: Dict[str, Any]) -> List[Any]:
        try:
            engine = self._start()
            meta_type = self._meta_type()
            known = {field.name for field in fields(meta_type)}
            return list(engine.add_frame(_pixels(jpeg), meta_type(**{k: v for k, v in capture.items() if k in known})))
        except (CoreUnavailable, PictureFailed):
            raise
        except Exception as error:
            raise self._translated(error) from error

    def identify(self, pixels: Any) -> Tuple[CardSeen, Any]:
        """One photo by itself, for the scan API: what was seen, and that card in the catalog. The session does not notice."""
        try:
            seen = _card(self._start().read_picture(pixels))
        except (CoreUnavailable, PictureFailed):
            raise
        except Exception as error:
            raise self._translated(error) from error
        return seen, self._card(seen.card_id)

    def read_with_each(self, pixels: Any) -> List[Dict[str, Any]]:
        """For the lab: what each text reader of this computer sees in the photo. Decides nothing."""
        try:
            engine = self._start()
            return list(engine.read_with_each(pixels)) if hasattr(engine, "read_with_each") else []
        except CoreUnavailable:
            raise
        except Exception as error:
            raise self._translated(error) from error

    def _meta_type(self) -> Any:
        return importlib.import_module(f"{PACKAGE}.session").FrameMeta

    @staticmethod
    def _translated(error: Exception) -> RuntimeError:
        """By name, because importing the core's error classes would load it."""
        kinds = {kind.__name__ for kind in type(error).__mro__}
        code = str(getattr(error, "code", "") or "recognition_failed")
        if "ReaderUnavailable" in kinds:
            return CoreUnavailable(code, str(error))
        if isinstance(error, ValueError):
            return PictureFailed("invalid_picture", str(error), again=False)
        if "EngineError" not in kinds:
            logger.error("The scanner failed", exc_info=error)
        return PictureFailed(code, str(error) or "This picture could not be recognised.")

    def done_with(self, item_id: str, again: bool = False, card_id: Optional[int] = None) -> None:
        """A person corrected, saved or removed the card: later pictures must not change it. ``again``: it is taken once more."""
        if card_id is not None:
            self._tell("forget", item_id, again, card_id)
        else:
            self._tell("forget", item_id, *([True] if again else []))

    def confirm_copy(self, item_id: str) -> Union[CardSeen, bool, None]:
        """A person says: the repeated card is one more copy. ``True``: :attr:`on_item` or a later picture brings it.
        ``None``: unknown or settled already."""
        found = self._tell("confirm_copy", item_id)
        return found if found is None or isinstance(found, bool) else _card(found)

    def clear(self) -> None:
        self._tell("clear")

    def picture(self, item_id: str) -> Optional[bytes]:
        """The straightened picture of the card as JPEG, if there is one."""
        picture = self._tell("picture", item_id)
        return picture.jpeg if picture is not None else None

    def _tell(self, command: str, *values: Any) -> Any:
        """These only spare the core work or add a picture; the session is right without them."""
        if self._engine is None:
            return None
        try:
            return getattr(self._engine, command)(*values)
        except Exception as error:
            logger.warning("The scanner did not take %s (%s: %s)", command, type(error).__name__, error)
            return None

    def stop(self) -> None:
        self._tell("stop")
