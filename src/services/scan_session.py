"""The scan session: pictures in, cards out, and nothing on the way lost or counted twice.

One session per installation; it survives a reload of the page and a restart of the server. It is one file,
``data/scans/session.json``, replaced as a whole with every change, so card, question, undo and "this picture
was read" always belong together. Pictures lie in ``data/scan_frames`` (private, not in a backup).

* A picture that was accepted is on disk before the answer goes out. It leaves only when its result is stored.
  If it cannot be read, it is tried again later and then waits as "unread" for a person.
* Every physical card is one :class:`ScanItem`. Its ``id`` stays the same through review, retry and saving and is
  the ledger's ``source_ref``. One more copy is a new item.
* What the scanner is not certain about is ``needs_review``: a question on the Review page, never saved by itself.
* Whether a picture shows a new card, the same one or perhaps a second copy is decided by the scanner core alone
  (``src/services/scan_core.py``).
* After a person changed, removed or answered a card, later pictures no longer change it.

``needs_review`` items are the review queue. Entries of the older ``data/review_queue.json`` are taken over once.
"""

from __future__ import annotations

import glob
import hashlib
import io
import json
import logging
import os
import threading
import time
import uuid
import weakref
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable, Container, Deque, Dict, Iterable, Iterator, List, Literal, Mapping, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, Field, field_validator

from src.core import field_log, live, work_done
from src.core.audit import audit
from src.core.persistence import persistence
from src.core.utils import generate_variant_id, language_of_code
from src.services import printing_names, scan_log
from src.services.printing_moves import NAMES, chosen_now, line_stays, told_apart
from src.services.scan_core import CardSeen, CoreUnavailable, Known, PictureFailed, Reading, ScanCore
from src.services.scan_printings import code_of
from src.services.scanner.finish_evidence import concrete_rarity

logger = logging.getLogger(__name__)

PARTS = ("card", "printing", "rarity", "artwork", "language", "edition")
# The core's reason -> what to ask. A reason this version does not know makes everything uncertain.
QUESTIONS = {
    "no_card": "card", "unconfirmed": "card", "code_not_in_catalog": "printing", "set_code": "printing",
    "edition": "edition", "rarity": "rarity", "language": "language", "artwork": "artwork",
    "same_card": "possible_copy",
}
MAX_WAITING = 60  # pictures that wait to be read: more than anybody lays down while a slow computer catches up
ARRIVING = 1.0  # seconds; nobody lays down two cards this fast
KEPT_AT_MOST = 24 * 60 * 60  # seconds; a device throws away an older picture, so no longer wait is believed
MAX_TRIES = 3
SETTLE_SECONDS = 5.0  # without a new useful picture the card on the table is as clear as it gets
UNAVAILABLE_SECONDS = 30.0  # then look again whether the scanner works
CAMERA_SECONDS = 60.0  # a device that sent nothing for so long no longer holds the camera
KEPT_UNDO, KEPT_RESULTS, KEPT_GONE, KEPT_FINISHED_CARDS, KEPT_LAID = 50, 500, 5000, 300, 100
KEPT_SHOWN = 300
MAX_KEPT = 20  # of those that wait for the accurate reader; more are listed as not read at once
BETTER_SECONDS, BETTER_AGAIN = 600.0, 5.0  # so long a chosen picture waits for the accurate reader, and so often that one is asked for
BLURRED_TRIES = 3  # pictures of one card that are read before those of the next, as long as nothing can be seen on them
FRAME_SIDE, ROW_SIDE = 1920, 240

State = Literal["reading", "needs_review", "ready", "saved", "removed"]
Scope = Literal["scan", "review"]
# The page that sends the request. "Undo" on a page never takes back what another device did.
acting_device: ContextVar[Optional[str]] = ContextVar("openyugi_scan_device", default=None)
# The page a person acts on: its "Undo" offers the step, wherever the change itself belongs.
acting_page: ContextVar[Optional[Scope]] = ContextVar("openyugi_scan_page", default=None)


# file: the session that holds its cards in memory, for ``printing_moves.py``
open_sessions: "weakref.WeakValueDictionary[str, ScanSession]" = weakref.WeakValueDictionary()


class SessionError(RuntimeError):
    """Refused; nothing was changed."""

    def __init__(self, code: str, message: str, *, status: int = 409, field: Optional[str] = None, current: Any = None) -> None:
        super().__init__(message)
        self.code, self.status, self.field, self.current = code, status, field, current


class LikelyPrinting(BaseModel):
    """What the scanner takes the card for while it is not certain. ``read``: this very set code was read."""

    model_config = {"frozen": True}

    set_code: str
    rarity: str
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    read: bool = False


class Proposal(LikelyPrinting):
    """A whole answer of the scanner, with nothing left to say. Still a question: a person has to press."""

    language: str
    first_edition: bool


class Fits(BaseModel):
    """``language`` and ``first_edition`` are ``None`` if nothing is known about them: then agreeing is not enough."""

    set_code: str
    rarity: str
    image_id: Optional[int]
    variant_id: Optional[str]
    language: Optional[str]
    first_edition: Optional[bool]


class ScanItem(BaseModel):
    model_config = {"frozen": True}

    id: str
    order: int
    revision: int = 1
    storage_choice: int = 0  # session revision when a person last moved the card, not a renaming or deletion
    person_revision: int = 0  # the last one that a person made; those after it are readings that came later
    created_at: str
    changed_at: str
    state: State
    source: Literal["camera", "copy", "review_queue", "older_session"] = "camera"
    card_id: Optional[int] = None
    name: Optional[str] = None
    set_code: Optional[str] = None
    rarity: Optional[str] = None
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None
    condition: str = "Near Mint"
    storage: Optional[str] = None
    position: Optional[str] = None
    quantity: int = 1  # more than one only for a question taken over from the older queue
    certain: Tuple[str, ...] = ()  # of PARTS: read without doubt, or said by a person
    question: Optional[str] = None  # one of PARTS, possible_copy, or product (from which opened one it is)
    note: str = ""
    for_all: Tuple[str, ...] = ()  # of ``certain``: not read on this card, but said about all of them
    device: Optional[str] = None  # whose camera saw it
    laid_at: Optional[float] = None  # on the clock of that device
    laid_clearly: bool = False  # its device saw it being put down on the card before
    unseen: bool = False  # it was laid down, and nothing could be read on it yet
    slot_due: bool = False  # it gets the next free slot as soon as it is known to be a card of its own
    slot_shown: Optional[Tuple[int, int]] = None  # page and slot that stood on the page when it was laid down
    derived: Tuple[str, ...] = ()  # of ``certain``: not printed on the card, but it follows from what was read
    codes: Tuple[str, ...] = ()
    rarities: Tuple[str, ...] = ()
    read_code: Optional[str] = None
    code_of_another: bool = False  # ``read_code`` belongs to another card: one that lay beside it in the picture
    looks_first: bool = False  # only a part of "1st Edition" could be read: shown, but not chosen
    looks_other: bool = False  # another line was seen there, such as Limited Edition
    evidence: Tuple[str, ...] = ()
    likely: Tuple[LikelyPrinting, ...] = ()  # best first; only an order, nothing of it is chosen
    proposal: Optional[Proposal] = None
    other_languages: Tuple[str, ...] = ()  # than English, that the picture may show
    copy_of: Optional[str] = None
    is_copy: bool = False  # a person said: not the card before once more, but one more copy
    seen_again: Tuple[str, ...] = ()  # placements that showed this card once more, and nobody saw one more copy being put down
    asked: bool = False  # it was on the Review page
    skipped: bool = False  # always: there is no "later" any more, an open card just stays open. Older sessions and backups have it
    edited: bool = False  # by a person: pictures no longer change it
    review_entry: Optional[str] = None  # its id in the older review queue
    from_import: bool = False
    operation_id: Optional[str] = None
    collection: Optional[str] = None  # where it was saved
    new_printing: bool = False  # a person chose it, the catalog does not have it
    pictures_due: bool = False  # saved, and its pictures still have to be stored
    taken_again: bool = False  # removed, and laid down once more it is a new card, also after a restart
    leaving: bool = False  # cleared before its pictures were stored: goes as soon as they are
    picture_problem: Optional[str] = None  # the card is saved, its picture is not
    picture_note: Optional[str] = None  # its picture is kept, but not as expected
    product: Optional[str] = None  # what a person said: an opening, or NO_PRODUCT
    product_pack: Optional[int] = None
    product_order: Optional[str] = None  # it is the copy that was ordered: the lot of that purchase
    product_note: Optional[str] = None  # why it is asked from which product it is
    filed: bool = False  # saved by itself, because a product is being opened (scan_filing.py)
    corrected: Dict[str, str] = Field(default_factory=dict)  # by the catalog repair: what each changed here (printing_moves.scans_follow)
    scan_of: Optional[str] = None  # the first save that kept a scan of it; saved again after an undo, it is the same scan

    @field_validator("skipped", mode="before")
    @classmethod
    def _never_skipped(cls, value: Any) -> bool:
        """A card that was skipped before the update, in the list, in a step to undo or in a restored backup, waits like the others."""
        return False

    @property
    def saved_as(self) -> Optional[str]:
        """Names its scan: the first save, also when that was undone and the card saved again."""
        return self.scan_of or self.operation_id

    def fits(self) -> Optional["Fits"]:
        """The one printing that goes with everything that was read, as something to agree to. Never chosen by itself."""
        if self.state not in ("reading", "needs_review") or self.card_id is None or self.question in ("card", "possible_copy", "product"):
            return None
        read = [one for one in self.likely if one.read]
        one = self.proposal or (read[0] if len(read) == 1 else self.likely[0] if len(self.likely) == 1 else None)
        if one is None:
            return None
        named = self.proposal
        return Fits(set_code=one.set_code, rarity=one.rarity, image_id=one.image_id or self.image_id, variant_id=one.variant_id,
                    language=named.language if named else self.language or language_of_code(one.set_code),
                    first_edition=named.first_edition if named else True if self.first_edition is None and self.looks_first else self.first_edition)

    @property
    def open_parts(self) -> List[str]:
        return [part for part in PARTS if part not in self.certain]


class Capture(BaseModel):
    model_config = {"frozen": True}

    id: str
    order: int
    digest: str
    received_at: str
    meta: Dict[str, Any]
    state: Literal["waiting", "unread"] = "waiting"
    tries: int = 0
    problem: Optional[str] = None
    file: Optional[str] = None  # its name, if it was found without its session

    @property
    def file_name(self) -> str:
        return self.file or f"capture-{_digest(self.id, 32)}.jpg"


class CaptureResult(BaseModel):
    model_config = {"frozen": True}

    digest: str
    accepted: bool
    reason: Optional[str] = None
    item_id: Optional[str] = None
    more: bool = False
    after: float = 0.0
    lamp: bool = False


class Defaults(BaseModel):
    """The last choices. There is none for edition or rarity: a guess would look like a reading (see SameForAll)."""

    language: str = "EN"  # only offered first in a question; never an answer
    condition: str = "Near Mint"
    storage: Optional[str] = None


class SameForAll(BaseModel):
    """What the owner said about every card of this session, for example "all are 1st Edition". Never set by the app,
    and gone when the list is saved or cleared: it was said about the cards of that list."""

    language: Optional[str] = None
    first_edition: Optional[bool] = None
    mixed_editions: bool = False  # both occur, so every card is asked about on its own


class AutoSlot(BaseModel):
    enabled: bool = False
    page: int = Field(1, ge=1)
    slot: int = Field(1, ge=1)
    slots_per_page: int = Field(9, ge=1, le=100)

    @property
    def position(self) -> str:
        return f"P{self.page}-S{self.slot}"

    def first_free(self, taken: Container[str]) -> "AutoSlot":
        """This one, or the next one that is not taken."""
        free = self
        while free.position in taken:
            full = free.slot >= free.slots_per_page
            free = free.model_copy(update={"page": free.page + full, "slot": 1 if full else free.slot + 1})
        return free


Reader = Literal["automatic", "accurate", "fast", "doctr"]


class SessionSettings(BaseModel):
    collection: Optional[str] = None  # chosen for scans; without it they go to the open one: preferences.where_cards_go()
    by_itself: bool = False  # nobody chose it: it was the open one when the first card came, and counts until they are saved
    kept_for: Optional[str] = None  # and as long as cards are scanned into this opened product
    before_merge: Optional[str] = None  # it was chosen, and is a part of ``collection`` now
    defaults: Defaults = Defaults()
    same_for_all: SameForAll = SameForAll()
    auto_slot: AutoSlot = AutoSlot()
    paused: bool = False
    hands_free: bool = True
    sound: bool = True
    vibration: bool = True
    rotation: Literal[0, 90, 180, 270] = 0
    keep_card_pictures: bool = True
    keep_camera_pictures: bool = False
    reading_paused: bool = False  # pictures are taken, and wait
    reader: Reader = "automatic"
    second_look: bool = False  # a small language model reads what the scanner left open; it has to be downloaded first
    result_ms: int = Field(2500, ge=0, le=10_000)  # how long the card that was read stands over the camera picture
    not_from: List[str] = Field(default_factory=list)  # openings and sealed products nobody wants to be asked about again


class UndoEntry(BaseModel):
    id: str
    at: str
    scope: Scope
    summary: str
    before: Dict[str, Optional[ScanItem]]
    after: Dict[str, Optional[int]]  # revision of each item afterwards; None: it was gone
    captures: List[Capture] = Field(default_factory=list)  # pictures it took off the waiting list
    by_scanner: bool = False  # a card that was scanned; everything else somebody did
    slot: Tuple[AutoSlot, AutoSlot]
    same: Optional[Tuple[SameForAll, SameForAll]] = None
    device: Optional[str] = None  # which page did it
    operation_id: Optional[str] = None  # a save: undone in the collection, and this step goes with it
    saved_from: Dict[str, ScanItem] = Field(default_factory=dict)  # a card that was filed by itself, as it was before
    about: List[str] = Field(default_factory=list)  # saved cards that ``operation_id`` changed later
    named: bool = False  # the page said which one it is; one from before an update does not
    final: str = ""  # why it cannot be taken back; such a step stands there so that no older one is taken instead


class NewPrinting(BaseModel):
    """Saved, and still to be added to the catalog."""

    model_config = {"frozen": True}

    operation_id: str
    card_id: int
    set_code: str
    rarity: str
    image_id: Optional[int] = None


class LastSeen(BaseModel):
    """The card of the last picture. It may still lie there after a restart, whatever became of it in the list."""

    item_id: str
    card_id: Optional[int] = None
    device: Optional[str] = None
    placement: Optional[str] = None
    order: int = 0  # of its first picture: a later one of an earlier card does not bring that back to the top


class Laid(BaseModel):
    """Which card a placement of a device turned out to be. More pictures of it may still wait, also after a restart."""

    model_config = {"frozen": True}

    item_id: str
    order: int
    device: Optional[str] = None
    placement: str
    at: Optional[float] = None  # of its first picture, on the clock of that device
    sequence: int = 0  # of its first picture
    card_id: Optional[int] = None  # that was read on it
    began: Optional[str] = None


class StorageReturn(BaseModel):
    """A rename or a deletion undone in the source while scans are in the merged collection."""

    names: List[Tuple[str, str]]
    only: Optional[Dict[str, List[str]]] = None


class SessionState(BaseModel):
    version: int = 1
    revision: int = 0
    order: int = 0
    settings: SessionSettings = SessionSettings()
    storage_returns: List[StorageReturn] = Field(default_factory=list)
    items: Dict[str, ScanItem] = Field(default_factory=dict)
    captures: Dict[str, Capture] = Field(default_factory=dict)
    results: Dict[str, CaptureResult] = Field(default_factory=dict)
    undo: List[UndoEntry] = Field(default_factory=list)
    gone: List[str] = Field(default_factory=list)  # cards that left the session; the scanner may still name them
    joined: List[str] = Field(default_factory=list)  # entries of placements that turned out to be the card before
    hidden: Dict[str, ScanItem] = Field(default_factory=dict)  # what was read on the placements of ``seen_again``
    last_seen: Optional[LastSeen] = None
    laid: Dict[str, Laid] = Field(default_factory=dict)  # by ``item`` in the meta of its pictures, the newest last
    new_printings: List[NewPrinting] = Field(default_factory=list)
    cleared: List[str] = Field(default_factory=list)  # saved cards taken off the list; the last of them keep the straightened picture
    taken_over: List[str] = Field(default_factory=list)
    older_held: bool = False  # after a damaged file: cards of the older pages are taken over only if a person says so
    kept_files: List[str] = Field(default_factory=list)  # pictures of a session that could not be read
    hide_scans: Dict[str, List[str]] = Field(default_factory=dict)  # undone save -> its cards, whose kept scans are still to be hidden


def _in_storages(document: Any, names: Container[str], file: str, is_target: bool, path: str = "") -> Iterator[Tuple[str, Dict[str, Any]]]:
    """Every place in the stored session that names one of these storages of ``file``, with its path, such as ``items/<id>``
    or ``undo/<id of the step>/before/<id>``."""
    if isinstance(document, dict):
        if document.get("storage") in names and (document["collection"] == file if document.get("collection") else is_target):
            yield path, document
        parts: Iterable[Tuple[Any, Any]] = document.items()
    else:
        parts = ((part.get("id", at) if isinstance(part, dict) else at, part) for at, part in enumerate(document))
    for name, part in parts:
        if isinstance(part, (dict, list)):
            yield from _in_storages(part, names, file, is_target, f"{path}/{name}" if path else str(name))


def _coming_back(places: Mapping[str, Sequence[str]], steps: Container[str]) -> Callable[[str], bool]:
    """Whether what now is at a path was in the storage when :meth:`ScanSession.in_storage` said ``places``. ``steps``: those
    that can be undone now. A card whose steps were undone since is as it was before the first of them."""
    was = set(places["scans"])
    ids = was if any("/" not in one for one in was) else set()  # from an earlier version; "" for the settings
    undone: Dict[str, bool] = {}
    recorded = set(places.get("steps", ()))
    for path in places.get("steps", ()):
        _, step, kind, item = path.split("/", 3)
        if kind == "before" and step not in steps:
            undone.setdefault(f"items/{item}", path in was)

    def comes_back(path: str) -> bool:
        # A later edit (for example to the condition) kept the moved card in its before-image too.
        if "revision" in places and path.startswith("undo/") and path not in recorded:
            _, _, kind, item = path.split("/", 3)
            if kind == "before":
                path = f"items/{item}"
        return undone.get(path, path in was or not ids.isdisjoint(path.split("/")) or "" in ids and path.startswith("settings"))

    return comes_back


@dataclass(frozen=True)
class _Result:
    """What the scanner said about one picture, until it is stored."""

    capture: Capture
    reading: Reading
    view: bytes  # the picture for looking at
    straight: Dict[str, bytes]  # the straightened cards
    better_soon: bool = False  # a simpler text reader read it while the accurate one is being prepared


@dataclass
class Camera:
    id: str
    name: str
    since: float
    seen: float


def _iso(seconds: Optional[float] = None) -> str:
    moment = datetime.now(timezone.utc) if seconds is None else datetime.fromtimestamp(seconds, timezone.utc)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _laid_down(waited: Optional[float]) -> Optional[str]:
    """When a card was laid down whose picture waited on the device that long; None if it came at once or that is nonsense.
    Seconds and not a time of day: the clocks of the two may differ."""
    if waited is None or not 0 < waited < float("inf"):
        return None
    return _iso(time.time() - min(waited, KEPT_AT_MOST))


def _digest(text: str, length: int) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:length]


def write_private(path: str, data: bytes) -> None:
    """Complete or not at all, only for this user."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    temporary = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        remove_file(temporary)
        raise


@dataclass(frozen=True)
class PictureKept:
    """What became of the picture of a saved card. ``again``: not stored yet, it stays due."""

    problem: Optional[str] = None
    note: Optional[str] = None
    again: bool = False


# What belongs to one card and its save, never to a copy of it.
STORE = "scan_session"  # its name among the stores of the operations service
NO_PRODUCT = "none"  # said by a person: from no opened product
OF_ONE_SAVE = ("product", "product_pack", "product_order", "product_note", "filed", "operation_id", "collection", "pictures_due", "leaving", "picture_problem", "picture_note", "scan_of")


def _card_file(item_id: str, card: bool = False) -> str:
    return f"{item_id}{'.card' if card else ''}.jpg"


def remove_file(path: str) -> bool:
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False


def _small(picture: bytes, rotation: int = 0, side: int = FRAME_SIDE) -> bytes:
    """For looking at in a question: upright, no metadata, at most full HD. ``rotation``: clockwise."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(picture)) as image:
        image.draft("RGB", (side, side))  # a large JPEG is read smaller at once
        view = ImageOps.exif_transpose(image).convert("RGB")
    if rotation:
        view = view.rotate(-rotation, expand=True)
    view.thumbnail((side, side))
    out = io.BytesIO()
    view.save(out, "JPEG", quality=85)
    return out.getvalue()


def _never(*_values: Any) -> Optional[str]:
    return None


def edition_fits(read: Optional[bool], looks_first: bool, wanted: bool) -> Optional[bool]:
    """Whether the edition that was said for all cards settles this one. "Unlimited" does, if nothing on the picture says
    otherwise: the scanner never says it by itself. "1st Edition" needs a sign of it; without one (``None``) it is only the
    first answer in the question, because a pile may be mixed and nobody would notice the wrong one."""
    shown = True if read is None and looks_first else read
    if shown is None:
        return None if wanted else True
    return shown == wanted


def _next_question(certain: Iterable[str]) -> Optional[str]:
    return next((part for part in ("card", "printing", "rarity", "language", "artwork", "edition") if part not in certain), None)


_REGION_LANGUAGE = {"SP": "ES"}  # the core names Spanish as set codes do


def _likely_of(card: CardSeen) -> Tuple[LikelyPrinting, ...]:
    return tuple(LikelyPrinting(set_code=one.set_code, rarity=one.rarity, image_id=one.image_id, variant_id=one.variant_id, read=one.read)
                 for one in card.likely if concrete_rarity(one.rarity))


def _proposal_of(card: CardSeen) -> Optional[Proposal]:
    """Only a complete one, of a printing that exists. Half of one would have to be asked about anyway."""
    one = card.proposal
    if one is None or not one.complete or not one.exists or one.card_id != card.card_id or not concrete_rarity(one.rarity):
        return None
    if not (one.set_code and one.language) or one.first_edition is None:
        return None
    return Proposal(set_code=one.set_code, rarity=one.rarity, image_id=one.image_id, variant_id=one.variant_id, read=True,
                    language=_REGION_LANGUAGE.get(one.language, one.language), first_edition=one.first_edition)


def _agrees(proposal: Proposal, fields: Mapping[str, Any], certain: Sequence[str]) -> bool:
    """A proposal never says something else than what is certain, or than what a person said."""
    names = {"printing": "set_code", "rarity": "rarity", "artwork": "image_id", "language": "language", "edition": "first_edition"}
    return all(getattr(proposal, name) == fields[name] for part, name in names.items() if part in certain)


def fields_of(card: CardSeen, same: Optional[SameForAll] = None, one_artwork: bool = False,
              contradiction: Callable[[Optional[int], Optional[str], Optional[str]], Optional[str]] = _never) -> Dict[str, Any]:
    """What the scanner saw as fields of an item. "Ready" is believed only if every part is there and certain.

    ``same`` is what the owner said about all cards of this session. It fills only what the scanner could not read, the
    edition only if the picture supports it (``edition_fits``); if the scanner saw something else, the card becomes a question. ``one_artwork``: the card exists with one artwork
    only, so it cannot be another one. ``contradiction`` says why a set code and a language exclude each other.
    """
    fields: Dict[str, Any] = dict(
        card_id=card.card_id, name=card.name, set_code=card.set_code.value, rarity=card.rarity.value, image_id=card.image_id,
        variant_id=card.variant_id, language=card.language.value, first_edition=card.first_edition.value, read_code=card.read_code,
        copy_of=card.repeats, codes=tuple(code for code in card.set_code.options if code), rarities=tuple(r for r in card.rarity.options if r),
        evidence=card.evidence, note="", likely=_likely_of(card), proposal=None, looks_first=card.first_edition.value is None and True in card.first_edition.options,
        looks_other=card.first_edition.value is None and card.first_edition.options == (False,),
        other_languages=tuple(option for option in dict.fromkeys((*card.language.options, card.language.value)) if option not in (None, "EN")))
    said, against = set(), []
    for part, name in (("edition", "first_edition"), ("language", "language")):
        wanted = getattr(same, name, None)
        if wanted is None:
            continue
        fits = edition_fits(fields[name], fields["looks_first"], wanted) if part == "edition" else fields[name] in (None, wanted)
        if fits:
            if fields[name] is None:
                fields["for_all"] = (*fields.get("for_all", ()), part)
            fields[name] = wanted
            said.add(part)
        elif fits is False:
            against.append(part)
    language_read = "language" in said or (bool(fields["language"]) and card.language.state == "certain")
    # A set code without a region is an English one, unless the text says something else.
    derived = (not language_read and fields["language"] == "EN" and bool(card.set_code.value) and language_of_code(card.set_code.value) is None
               and not any(option != "EN" for option in card.language.options))
    fields["derived"] = ("language",) if derived else ()
    if against:
        fields["note"] = "The picture shows something else than you chose for all cards."
    excluded = contradiction(card.card_id, fields["set_code"], fields["language"])
    if excluded and "language" not in against:
        fields["note"] = excluded
        said.discard("language")
        against.append("language")
    there = {
        "card": card.card_id is not None and bool(card.name),
        "printing": bool(card.set_code.value) and card.set_code.state == "certain",
        "rarity": concrete_rarity(card.rarity.value) and card.rarity.state == "certain",
        "language": language_read or derived,
        "edition": "edition" in said or card.first_edition.value is not None and card.first_edition.state == "certain",
        "artwork": card.image_id is not None,
    }
    missing = next((part for part in (*PARTS, *against) if not there[part] or part in against), None)
    if card.ready and card.reason is None and card.repeats is None and missing is None:
        return {**fields, "state": "ready", "question": None, "certain": PARTS, "likely": ()}
    question = "possible_copy" if card.repeats else QUESTIONS.get(card.reason or "", missing or "card")
    sure: List[str] = []
    if question != "card" and (card.reason in QUESTIONS or card.ready and card.reason is None and missing in against):
        # The core names one doubt. A guessed artwork or language could hide behind it, so those are not sure.
        nothing_else = card.reason in (None, "same_card")
        doubted = {question, QUESTIONS.get(card.reason or "")}
        sure = [part for part in PARTS if there[part] and part not in against and (part not in doubted or part in said) and (
            part in ("card", "printing", "rarity", "edition") or part in said
            or (part == "language" and (card.language.state == "certain" or nothing_else))
            or (part == "artwork" and (one_artwork or nothing_else)))]
    elif card.reason == "unconfirmed" and there["edition"] and "edition" not in against:
        sure = ["edition"]  # the line was read on the card itself, whichever card it is
    # Said for all cards, so it is not asked again for a card about which more is open.
    sure += [part for part in PARTS if part in said and part not in sure]
    if question in said:
        question = _next_question(sure)
    proposal = None if against else _proposal_of(card)
    if proposal and _agrees(proposal, fields, sure) and contradiction(card.card_id, proposal.set_code, proposal.language) is None:
        fields["proposal"] = proposal
    return {**fields, "state": "needs_review" if question else "ready", "question": question, "certain": tuple(sure)}


def _expects(entry: UndoEntry, item_id: str, old: int, new: int) -> UndoEntry:
    return entry.model_copy(update={"after": {**entry.after, item_id: new}}) if entry.after.get(item_id) == old else entry


def _only_line(entry: UndoEntry, item_id: str) -> bool:
    """This step took only the line of a saved card. Whatever became of the card since, that is no reason not to undo it."""
    before = entry.before.get(item_id)
    return before is not None and before.filed  # not by its state: that follows if the saving is undone


class _Draft:
    """The next state. Items are never changed in place, so throwing the draft away leaves nothing behind."""

    def __init__(self, state: SessionState, now: str, open_collection: Callable[[], Optional[str]]) -> None:
        self.now, self.touched, self.open_collection = now, False, open_collection
        self.step_id: Optional[str] = None
        self.put_aside: List[Capture] = []
        self.final = ""  # this change is a step that cannot be taken back
        self.cleared: Set[str] = set()  # lines of saved cards that Undo brings back, too
        self.followed: List[ScanItem] = []  # as they were before the scanner changed them
        self.joins: Dict[str, str] = {}  # an entry that is gone, and the one it turned out to belong to
        self.rules: Dict[str, str] = {}  # why something happens to a line, for ``scan_log.lines``
        self.state = state.model_copy()
        for name in ("items", "captures", "results", "laid", "hidden"):
            setattr(self.state, name, dict(getattr(state, name)))
        for name in ("undo", "gone", "joined", "cleared", "taken_over", "kept_files", "new_printings"):
            setattr(self.state, name, list(getattr(state, name)))
        self.state.hide_scans = dict(state.hide_scans)

    def rule(self, item_id: str, rule: str) -> None:
        """Say why this line is made, joined, asks or goes. The first that is said stays."""
        self.rules.setdefault(item_id, rule)

    def order(self) -> int:
        self.state.order += 1
        return self.state.order

    def add(self, item_id: str, **fields: Any) -> ScanItem:
        if item_id in self.state.items:
            raise ValueError(f"The card {item_id} is there already")  # writing over it would lose one
        self.touched = True
        item = ScanItem(**{"id": item_id, "order": self.order(), "created_at": self.now, "changed_at": self.now, **fields})
        self.state.items[item_id] = item
        return item

    def change(self, item: ScanItem, **fields: Any) -> ScanItem:
        self.touched = True
        changed = ScanItem(**{**item.model_dump(), "person_revision": item.revision + 1, **fields, "revision": item.revision + 1, "changed_at": self.now})
        self.state.items[item.id] = changed
        return changed

    def follow_scanner(self, item: ScanItem, **fields: Any) -> ScanItem:
        """The scanner knows more about a card. What people did to it before (its condition, its place) can still be
        undone, and then what the scanner found out stays."""
        changed = self.follow(item, **fields)
        for place, entry in enumerate(self.state.undo):
            before = entry.before.get(item.id)
            # What was read since then was filled up with what was said for all. If that is undone, the old question is back.
            if before is None or entry.same and entry.same[0] != entry.same[1]:
                continue
            found = fields
            if item.is_copy and not before.is_copy:
                # The scanner answers to "one more copy". Without that word it is not known whether the card counts at all.
                found = {name: value for name, value in fields.items() if name not in ("state", "question", "copy_of")}
                if before.state == "reading" and changed.state != "reading":
                    found["state"] = "needs_review"
            self.state.undo[place] = entry.model_copy(update={"before": {**entry.before, item.id: before.model_copy(update=found)}})
        return changed

    def follow(self, item: ScanItem, **fields: Any) -> ScanItem:
        """A change that nobody made. The last thing a person did to the card can still be undone, and brings back what was before."""
        changed = self.change(item, person_revision=item.person_revision, **fields)
        self.followed.append(item)
        self.state.undo = [_expects(entry, item.id, item.revision, changed.revision) for entry in self.state.undo]
        return changed

    def bring_back(self, before: ScanItem) -> None:
        """As it was, but with a new revision. It counts as edited: a person decided about it. Not if nothing was read on it yet:
        its pictures come back too, and what is on them still belongs into this line."""
        now = self.state.items.get(before.id)
        back = self.change(before.model_copy(update={"revision": max(before.revision, now.revision if now else 0),
                                                     "scan_of": before.scan_of or (now.scan_of if now else None)}),
                           edited=before.edited or not (before.unseen and before.state == "reading"))
        self.state.gone = [gone for gone in self.state.gone if gone != before.id]
        self.state.cleared = [cleared for cleared in self.state.cleared if cleared != before.id]
        # The step before this one left the card exactly like that, so it is the next that can be undone.
        self.state.undo = [_expects(entry, before.id, before.revision, back.revision) for entry in self.state.undo]

    def never_there(self, item_id: str) -> None:
        """Undo of a new card: what was done to it earlier, while it was still being read, goes with it."""
        without = [entry.model_copy(update={"before": {i: b for i, b in entry.before.items() if i != item_id},
                                            "after": {i: r for i, r in entry.after.items() if i != item_id}})
                   if item_id in entry.after else entry for entry in self.state.undo]
        self.state.undo = [entry for entry in without if entry.after or entry.captures or entry.operation_id or entry.final]

    def drop(self, item_id: str) -> None:
        self.touched = True
        item = self.state.items.pop(item_id, None)
        if item:
            self.state.gone += [item_id, *item.seen_again]
            for name in item.seen_again:
                self.state.hidden.pop(name, None)
            if item.state == "saved":  # if the saving is undone, it can be saved with its picture again
                self.state.cleared.append(item_id)

    def join(self, item: ScanItem, into: str, *, known: bool = False) -> None:
        """This entry was no card of its own. Nobody decided about it yet, so nothing of it stays. ``known``: the scanner
        has it as a card and may still name it; that brings it back no more."""
        self.touched = True
        self.never_there(item.id)
        del self.state.items[item.id]
        self.joins[item.id] = into
        self.state.joined.append(item.id)
        if known:
            self.state.gone.append(item.id)
        slot = self.state.settings.auto_slot
        last = slot.model_copy(update={"page": slot.page - (slot.slot == 1), "slot": slot.slot - 1 or slot.slots_per_page})
        if item.position and item.position == f"P{last.page}-S{last.slot}":  # the next card gets it
            self.set_settings(self.state.settings.model_copy(update={"auto_slot": last}))

    def see_again(self, line: ScanItem, read: ScanItem, **better: Any) -> None:
        """This placement showed the card of ``line`` once more, and it cannot be told whether it is one more copy: no line of
        its own and no question, but the line says so. ``read``: what it would be as a line."""
        item_id = read.id
        item = self.state.items.get(item_id)
        self.touched = True
        self.state.hidden[item_id] = read
        ids = tuple(dict.fromkeys((*line.seen_again, item_id, *(item.seen_again if item else ()))))
        if read.order < line.order:  # read later, but laid down before
            better.update(order=read.order, laid_at=read.laid_at, laid_clearly=read.laid_clearly)
        self.rule(item_id, "seen_again")
        if ids != line.seen_again or better:
            (self.follow_scanner if better else self.follow)(line, seen_again=ids, **better)
        if item:
            self.join(item, line.id)

    def set_apart(self, old: SessionState) -> None:
        """More was read on a line, and now a placement that seemed to show it once more contradicts it: that one is a card of
        its own after all, and a person is asked about it. What a person said about a line contradicts no picture."""
        for line in list(self.state.items.values()):
            if not line.seen_again or line.edited or old.items.get(line.id) is line:
                continue
            for read in [self.state.hidden[name] for name in line.seen_again if name in self.state.hidden]:
                if _contradict(line, read):
                    line = self.follow(line, seen_again=tuple(name for name in line.seen_again if name != read.id))
                    del self.state.hidden[read.id]
                    self.state.joined = [name for name in self.state.joined if name != read.id]
                    self.rule(read.id, "contradicts_the_line")
                    has_slot = bool(read.position) or read.slot_due
                    self.state.items[read.id] = read.model_copy(update={"position": self.position(read.storage, read.slot_shown) if has_slot else None, "slot_due": False, "state": "needs_review", "question": "possible_copy", "copy_of": line.id, "asked": True,
                                                                        "revision": read.revision + 1, "changed_at": self.now})

    def put_capture(self, capture: Capture) -> None:
        self.touched = True
        self.state.captures[capture.id] = capture

    def set_aside(self, capture: Capture, reading: Reading) -> None:
        """A person decided about a picture that was not read. Undo brings it back."""
        self.finish_capture(capture, reading)
        self.put_aside.append(capture)

    def finish_capture(self, capture: Capture, reading: Reading) -> None:
        self.touched = True
        self.state.captures.pop(capture.id, None)
        self.state.results[capture.id] = CaptureResult(digest=capture.digest, accepted=reading.accepted, reason=reading.reason,
                                                       item_id=reading.item_id, more=reading.more, after=reading.after, lamp=reading.lamp)

    def hide_scans(self, operation_id: str, item_ids: Sequence[str]) -> None:
        self.touched = True
        self.state.hide_scans[operation_id] = [*self.state.hide_scans.get(operation_id, ()), *item_ids]

    def set_settings(self, settings: SessionSettings) -> None:
        self.touched = True
        self.state.settings = settings

    def next_position(self) -> Optional[str]:
        """The slot for one more copy."""
        return self.position(self.state.settings.defaults.storage)

    def place(self, capture: Capture) -> Dict[str, Any]:
        """Condition and place of a new card: what stood on the page when its picture was taken. It may be read much later,
        when the next cards already go somewhere else; then it gets no slot of theirs."""
        place = {**_place_now(self.state.settings), **capture.meta.get("place", {})}
        return {"created_at": capture.meta.get("since", capture.received_at), "condition": place["condition"], "storage": place["storage"], "position": self.position(place["storage"], _slot_shown(place)) if place["slot"] else None}

    def position(self, storage: Optional[str], shown: Optional[Tuple[int, int]] = None) -> Optional[str]:
        """The slot of a card: the one that the page showed when it was laid down (``shown``), or the next free one after it.
        Cards laid down quickly all saw the same one. Without ``shown`` it is the slot of the settings."""
        settings = self.state.settings
        slot = settings.auto_slot
        if shown:
            slot = slot.model_copy(update={"page": shown[0], "slot": shown[1]})
        elif not slot.enabled or storage != settings.defaults.storage:
            return None
        return slot.first_free(self._taken(storage)).position

    def _taken(self, storage: Optional[str]) -> Set[str]:
        """The slots that cards of this session have there, also those saved into the collection that the next ones go to."""
        there = [item for item in self.state.items.values() if item.position and item.storage == storage and item.state != "removed" and not item.leaving]
        into = (self.state.settings.collection or self.open_collection()) if any(item.state == "saved" for item in there) else None
        return {str(item.position) for item in there if item.state != "saved" or item.collection == into}

    def move_slot_on(self) -> None:
        """The settings, and with them the page, always name a slot that is free."""
        settings = self.state.settings
        free = settings.auto_slot.first_free(self._taken(settings.defaults.storage)) if settings.auto_slot.enabled else settings.auto_slot
        if free is not settings.auto_slot:
            self.set_settings(settings.model_copy(update={"auto_slot": free}))

    def note_laid(self, capture: Capture) -> None:
        meta = capture.meta
        self.state.laid.setdefault(meta["item"], Laid(item_id=meta["item"], order=capture.order, device=meta["device"], placement=meta["placement"],
                                                      at=meta.get("at"), sequence=meta.get("sequence") or 0, began=meta.get("began")))

    def lines_before_move(self, name: str) -> Iterator[ScanItem]:
        """The lines of the placements before this one, the newest first, for as long as the page is sure that a hand only moved
        the card that lay there. It stops at a placement that is not known here."""
        one = self.state.laid[name]
        while one.began == "moved":
            base, number = _placement_number(one.placement)
            before = [other for other in self.state.laid.values() if other.device == one.device and other.order < one.order
                      and _placement_number(other.placement) == (base, number - 1)]
            if not before:
                return
            one = max(before, key=lambda other: other.order)
            item = self.state.items.get(one.item_id) or next((item for item in self.state.items.values() if one.item_id in item.seen_again), None)
            if item and item.state != "removed":
                yield item

    def lay_down(self, capture: Capture) -> None:
        """The page saw a card being put down. Its entry stands there before anything is read, in the order of putting down."""
        item_id = capture.meta["item"]
        if item_id in self.state.items or item_id in self.state.gone or item_id in self.state.joined:
            return
        place = {**_place_now(self.state.settings), **capture.meta["place"]}
        self.rules[f"made {item_id}"] = "laid"
        self.add(item_id, order=capture.order, state="reading", question="card", unseen=True, slot_due=bool(place["slot"]), slot_shown=_slot_shown(place),
                 condition=place["condition"], storage=place["storage"], device=capture.meta["device"], laid_at=capture.meta.get("at"),
                 laid_clearly=capture.meta.get("began") == "laid", created_at=capture.meta.get("since", self.now))


def _placement_number(name: str) -> Tuple[str, int]:
    """The page counts its placements; ``~2`` is added here to a name that was used twice."""
    base, _, number = name.partition("~")[0].rpartition(".")
    return base, int(number) if number.isdigit() else -1


def _place_now(settings: SessionSettings) -> Dict[str, Any]:
    return {"condition": settings.defaults.condition, "storage": settings.defaults.storage, "slot": settings.auto_slot.enabled}


def _slot_shown(place: Mapping[str, Any]) -> Optional[Tuple[int, int]]:
    """Not known from a page of an earlier version: there it only says that slots are given."""
    slot = place["slot"]
    return (slot["page"], slot["slot"]) if isinstance(slot, dict) else None


def summary_name(item: ScanItem) -> str:
    return " ".join(filter(None, (item.name or "an unknown card", item.set_code)))


def _as_stored(item: ScanItem, changes: Dict[str, Any]) -> Dict[str, Any]:
    """``changes`` without a code and rarity that only say back what this line's printing is shown as (#687)."""
    code, rarity = changes.get("set_code"), changes.get("rarity", item.rarity)
    same_printing = changes.get("variant_id", item.variant_id) == item.variant_id and changes.get("card_id", item.card_id) == item.card_id
    if not code or not same_printing or not (item.card_id and item.set_code and item.rarity):
        return changes
    saved_as = item.variant_id or generate_variant_id(item.card_id, item.set_code, item.rarity, item.image_id)
    if printing_names.shown(item.card_id, saved_as, item.set_code, item.rarity, item.image_id) != (code, rarity):
        return changes
    return {name: value for name, value in changes.items() if name not in ("set_code", "rarity")}


def summary_of(word: str, items: Sequence[ScanItem]) -> str:
    return f"{word} {summary_name(items[0])}" if len(items) == 1 else f"{word} {len(items)} cards"


def edition_words(first: bool, count: int) -> str:
    return f"{'1st Edition' if first else 'Unlimited'} for {count} {'card' if count == 1 else 'cards'}"


def _contradict(one: ScanItem, other: ScanItem) -> bool:
    """Whether something was read on one of them that the other does not have: then they are not one card seen twice. What is
    only a guess, or was said for all cards, contradicts nothing."""
    def both(part: str) -> bool:
        return all(part in item.certain and part not in item.for_all for item in (one, other))

    def says(mine: ScanItem, theirs: ScanItem) -> bool:
        """What is not certain on ``mine``, but was read there: another language, or a code that the catalog does not have."""
        return (bool(mine.other_languages) and "language" in theirs.certain and "language" not in theirs.for_all and theirs.language not in mine.other_languages
                or bool(mine.read_code) and not (mine.code_of_another or theirs.code_of_another) and (theirs.set_code if "printing" in theirs.certain else theirs.read_code) not in (None, mine.read_code))

    return (both("printing") and _printing(one)[1] != _printing(other)[1] or both("rarity") and _printing(one)[2] != _printing(other)[2]
            or both("language") and one.language != other.language or both("edition") and one.first_edition != other.first_edition
            or (both("artwork") or all("artwork" in item.evidence for item in (one, other))) and one.image_id != other.image_id
            or says(one, other) or says(other, one))


def _is_new(item: ScanItem) -> bool:
    """A card of this session, not an old question that was taken over."""
    return item.review_entry is None and not item.from_import


def _printing(item: ScanItem) -> Tuple[Optional[int], str, str]:
    return item.card_id, (item.set_code or "").casefold(), (item.rarity or "").casefold()


def _twin(cards: Sequence[ScanItem], item: ScanItem) -> Optional[ScanItem]:
    """The neighbour of ``item`` that counts already and may be the same card. A line without a name between them is no other
    card. A card that was clearly laid down on the one before is one more copy, unless it came faster than anybody lays one down."""
    def clearly(at: int) -> bool:
        one, before = cards[at], cards[at - 1] if at else None
        at_once = (before is not None and one.device == before.device and one.laid_at is not None and before.laid_at is not None
                   and 0 <= one.laid_at - before.laid_at < ARRIVING)
        return one.laid_clearly and not at_once

    def is_other(one: ScanItem) -> bool:
        """As far as it is known: a line that is still open says nothing about what is open."""
        return one.card_id not in (None, item.card_id) or any(
            part in one.certain and mine != theirs for part, mine, theirs in zip(("printing", "rarity"), _printing(item)[1:], _printing(one)[1:]))

    place = next(at for at, one in enumerate(cards) if one.id == item.id)
    at = place
    while at > 0 and not clearly(at):
        at -= 1
        if is_other(cards[at]):
            break
        if cards[at].state in ("ready", "saved"):
            return cards[at]
    for at in range(place + 1, len(cards)):
        if clearly(at) or cards[at].is_copy or is_other(cards[at]):
            break
        if cards[at].state in ("ready", "saved"):
            return cards[at]
    return None


class ScanSession:
    """Thread-safe. No call waits for the scanner: everything the core does runs on one worker."""

    def __init__(self, folder: str = os.path.join("data", "scans"), frames: str = os.path.join("data", "scan_frames"), *,
                 core: ScanCore, old_queue: Callable[[], Any] = lambda: None,
                 old_settings: Callable[[], Dict[str, Any]] = dict, take_over: bool = True, start_worker: bool = True) -> None:
        self.path = os.path.join(folder, "session.json")
        self.marks = os.path.join(folder, "taken_over.json")
        self.old_scans = os.path.join(folder, "scans_temp.json")
        self.frames = frames
        self.core = core
        self.core.on_status = self._tell_engine
        self.core.known = self.known_cards
        self.second_look_switched: Callable[[bool], None] = lambda on: None  # may take a moment, so without the lock
        self.core.wanted_reader = lambda: self.state.settings.reader
        self.core.on_item = self._item_followed
        self._old_queue, self._old_settings, self._start_worker = old_queue, old_settings, start_worker
        self._takes_over = take_over
        self._mine = threading.local()
        self._reading: Optional[str] = None  # the picture the scanner has, until its result is stored
        self.lock = threading.RLock()  # taken after the lock of an operation and before those of collections, see src/core/file_locks.py
        self._wake = threading.Condition(self.lock)
        self._state: Optional[SessionState] = None
        self.notice: Optional[str] = None  # for the page: something about the stored session
        self.camera: Optional[Camera] = None
        self._unstored: Optional[_Result] = None
        self._corrections: List[Callable[[Any], bool]] = []  # of printings, since the start; for what was read before them
        self._read_since = 0  # how many there were when ``_reading`` began
        self._errands: Deque[Callable[[], None]] = deque()
        self._blocked_until = 0.0
        self._for_better: Dict[str, float] = {}  # pictures that wait for the accurate reader, and until when at most
        self._ask_better_at = 0.0
        self._looked_at: "OrderedDict[Tuple[Any, Any], None]" = OrderedDict()  # cards that were put down and read once, newest last
        self._shown: "OrderedDict[Tuple[str, int], ScanItem]" = OrderedDict()  # what a page may still show of a card, see ``as_seen``
        self._blurred: Dict[Tuple[Any, Any], int] = {}  # cards of which no picture was of use yet, and how many were read
        self._busy_at = time.monotonic()
        self._worker: Optional[threading.Thread] = None
        self._stopped = False
        self.being_saved: Callable[[], Iterable[str]] = lambda: ()  # cards of a save that is not finished yet
        # Stores the pictures of some saved cards, or hides those of an undone save. False: nothing is to be done.
        self.store_pictures: Callable[[], bool] = lambda: False
        # From src/services/scan_filing.py. Puts the next card to the product that is being opened. False: nothing is to be done.
        self.file_cards: Callable[[], bool] = lambda: False
        self.to_be_filed: Callable[[], Set[str]] = set  # ready cards whose product is not decided yet
        self.is_undone: Callable[[str], bool] = lambda _operation_id: False
        self.renamed_from: Optional[str] = None  # what the collection for new cards was called until a rename, or the Undo of a merge
        self.open_collection: Callable[[], Optional[str]] = lambda: None  # where cards go that nobody chose a collection for
        self.opens_product: Callable[[], Optional[str]] = lambda: None  # the one that cards are being scanned into
        open_sessions[os.path.abspath(self.path)] = self
        self.take_back: Callable[[Sequence[ScanItem], str], None] = lambda _items, _step: None  # filed cards, out of the collection
        # Hears once what became of a picture: its id, the card, and why it was of no use.
        self.was_read: Callable[[str, Optional[CardSeen], Optional[str]], None] = lambda _capture, _card, _failure: None

    # ------------------------------------------------------------------ the file
    @property
    def state(self) -> SessionState:
        """Read it, never change it."""
        with self.lock:
            if self._state is None:
                self._open()
            assert self._state is not None
            return self._state

    def _open(self) -> None:
        state: Optional[SessionState] = None
        lost = False
        try:
            with open(self.path, encoding="utf-8") as file:
                state = SessionState.model_validate(json.load(file))
        except FileNotFoundError:
            lost = self._was_there()
        except ValueError as error:  # damaged from outside; an OSError is raised, it may pass
            os.replace(self.path, f"{self.path}.damaged-{int(time.time())}")
            logger.error("The scan session cannot be read (%s)", type(error).__name__)
            lost = True
        marks = self._read_marks()
        self._state = state or SessionState(settings=self._first_settings(), taken_over=marks, older_held=lost)
        try:
            if lost:
                self._keep_all_pictures()
            if set(self._state.taken_over) - set(marks):
                self._write_marks(self._state)
            if self._takes_over and not self._state.older_held:
                self.take_over()
            self.settle()  # whoever was still showing cards to the camera is gone
        except BaseException:
            self._state = None  # the next call starts over; nothing of it was stored
            raise
        self._sweep()
        if self._state.captures or self._state.hide_scans or self.pictures_due():
            self._ensure_worker()

    # After a damaged file nothing is thrown away and nothing is taken for granted.
    def _damaged(self) -> List[str]:
        return sorted(glob.glob(f"{glob.escape(self.path)}.damaged-*"))

    def _was_there(self) -> bool:
        """The session file is missing although there was a session."""
        return bool(self._damaged() or os.path.exists(self.marks) or self._picture_files())

    def _picture_files(self) -> List[str]:
        try:
            with os.scandir(self.frames) as found:
                return sorted(file.name for file in found if file.is_file() and not file.name.endswith(".tmp"))
        except FileNotFoundError:
            return []

    def _keep_all_pictures(self) -> None:
        """Pictures that were not read yet wait for a person, the others stay where they are."""
        with self.change(by_person=False) as draft:
            draft.touched = True
            for name in self._picture_files():
                if not name.startswith("capture-"):
                    draft.state.kept_files.append(name)
                    continue
                with open(os.path.join(self.frames, name), "rb") as file:
                    digest = hashlib.sha256(file.read()).hexdigest()
                capture_id = f"found-{name.removesuffix('.jpg')}"
                draft.put_capture(Capture(id=capture_id, order=draft.order(), digest=digest, received_at=draft.now, file=name, state="unread",
                                          problem="session_damaged", meta={"capture_id": capture_id, "rotation": draft.state.settings.rotation}))
            found = len(draft.state.captures)
        kept = f"It was kept as {os.path.basename(self._damaged()[-1])}." if self._damaged() else "Its file is gone."
        waiting = f" {found} pictures were not read yet; decide about them here." if found else ""
        self.notice = f"The stored scan session could not be read. {kept} A new one was started.{waiting}"

    def _read_marks(self) -> List[str]:
        """What was taken over from the older pages, kept apart from the session: without it those cards would come again."""
        try:
            with open(self.marks, encoding="utf-8") as file:
                return [str(mark) for mark in json.load(file)]
        except FileNotFoundError:
            return []
        except (ValueError, TypeError) as error:
            logger.error("The list of cards taken over from the older pages cannot be read (%s)", type(error).__name__)
            return []

    def _write_marks(self, state: SessionState) -> None:
        text = json.dumps(state.taken_over)
        persistence._atomic_write_text(self.marks, lambda file: file.write(text))

    def _first_settings(self) -> SessionSettings:
        """The choices made on the older page."""
        old = {key: value for key, value in self._old_settings().items() if value is not None}
        try:
            return SessionSettings(
                collection=old.get("scan_target_collection"),
                defaults=Defaults(language=old.get("scan_default_lang", "EN"), condition=old.get("scan_default_cond", "Near Mint"),
                                  storage=old.get("scan_default_storage") or None),
                auto_slot=AutoSlot(enabled=old.get("scan_auto_slot", False), page=old.get("scan_slot_page", 1),
                                   slot=old.get("scan_slot_num", 1), slots_per_page=old.get("scan_slots_per_page", 9)),
                hands_free=old.get("scan_hands_free", True), sound=old.get("scan_chime_enabled", True), rotation=old.get("rotation", 0),
                result_ms=min(max(int(old.get("result_ms", 2500)), 0), 10_000),
                keep_card_pictures=old.get("save_warped_scan", True), keep_camera_pictures=old.get("save_raw_scan", False))
        except ValueError as error:
            logger.warning("The settings of the older scan page were not taken over: %s", error)
            return SessionSettings()

    @contextmanager
    def change(self, summary: str = "", *, undo: Optional[Scope] = None, by_person: bool = True, only_names: bool = False) -> Iterator[_Draft]:
        """One change of the session, stored completely or not at all, then told to the open pages. ``only_names``: something
        is called differently now. That says nothing new about the cards, so no line is joined, set apart or asked about."""
        with self.lock:
            old = self.state
            files = self._files(old)
            draft = _Draft(old, _iso(), self.open_collection)
            yield draft
            if not draft.touched:
                return
            if not only_names:
                draft.set_apart(old)
                self._ask_doubled(old, draft, by_person)
            new = draft.state
            ids = [i for i in {**old.items, **new.items} if old.items.get(i) is not new.items.get(i)]
            draft.move_slot_on()
            if by_person:
                self._refuse_if_being_saved(i for i in ids if i in old.items)
            # A saved card that leaves the list is safe in the collection; undoing the saving brings it back.
            undone = [i for i in ids if i in draft.cleared or not (i in old.items and old.items[i].state == "saved")]
            if undo and (undone or draft.put_aside or draft.final):
                new.undo.append(self._undo_entry(acting_page.get() or undo, summary, undone, old, new, draft.now).model_copy(update={"captures": draft.put_aside, "final": draft.final}))
                draft.step_id = new.undo[-1].id
            if any(_is_new(new.items[i]) for i in new.items.keys() - old.items.keys()):
                self._keep_collection(old, new)
            self._trim(new)
            # Choosing another target abandons the way back. A rename of either collection keeps it.
            if not new.settings.before_merge or (old.settings.before_merge != new.settings.before_merge and old.settings.collection != new.settings.collection):
                new.storage_returns = []
            new.revision = old.revision + 1
            text = new.model_dump_json()
            persistence._atomic_write_text(self.path, lambda file: file.write(text))
            work_done.note_saved()
            self._state = new
            for item in draft.followed:
                self._shown[item.id, item.revision] = item
            while len(self._shown) > KEPT_SHOWN:
                self._shown.popitem(last=False)
            self._mine.step_id = draft.step_id or getattr(self._mine, "step_id", None)
            if old.taken_over != new.taken_over:
                try:
                    self._write_marks(new)
                except OSError as error:  # the session is saved and holds them too; the next start writes them
                    logger.warning("The list of cards taken over from the older pages was not written (%s)", type(error).__name__)
            if by_person and summary:
                audit.record("scan_session", "session", undo or "change", summary=summary, source="scan",
                             before={i: self._short(old.items.get(i)) for i in ids[:50]}, after={i: self._short(new.items.get(i)) for i in ids[:50]},
                             metadata={"cards": len(ids)})
            for name in files - self._files(new):  # nobody can ask for them any more, and they are private
                self._remove_picture(name)
            self._tell(old, new, ids, draft.joins)
            scan_log.lines(old.items, new.items, draft.joins, draft.rules, by_person)
            self._wake.notify_all()

    @staticmethod
    def _ask_doubled(old: SessionState, draft: _Draft, by_person: bool) -> None:
        """No card counts twice, whoever made it ready: the scanner, a person, an API client. Its neighbour in the list has the
        same printing, and nobody saw it being put down: then a person is asked first whether it is one more copy. A line that
        the scanner alone made is no line of its own then: its neighbour says that the card was seen again."""
        now = draft.state.items
        changed = [item for item in now.values() if item.state == "ready" and old.items.get(item.id) is not item]
        cards = sorted((one for one in now.values() if one.source == "camera" and one.state != "removed" and _is_new(one)), key=lambda one: one.order) if changed else []
        for item in changed:
            before = old.items.get(item.id)
            if (item.source != "camera" or item.card_id is None or item.is_copy or not _is_new(item) or before and before.state == "saved"
                    or before and before.state == "ready" and _printing(before) == _printing(item)):
                continue
            twin = _twin(cards, item)
            if twin and told_apart(twin.corrected, twin.id, item.corrected, item.id):
                continue
            if twin and twin.state == "ready" and not by_person and not item.edited and not _contradict(twin, item):
                draft.see_again(twin, item)
                cards = [now.get(one.id, one) for one in cards if one.id != item.id]
            elif twin:  # nobody has seen the revision in between, so it keeps its number
                draft.rule(item.id, "two_alike")
                now[item.id] = item.model_copy(update={"state": "needs_review", "question": "possible_copy", "copy_of": twin.id, "asked": True})
                cards[next(at for at, one in enumerate(cards) if one is item)] = now[item.id]

    def _under_way(self, state: SessionState) -> bool:
        return any(item.state in ("reading", "needs_review", "ready") and _is_new(item) for item in state.items.values()) or (
            state.settings.kept_for is not None and state.settings.kept_for == self._product())

    def _product(self) -> Optional[str]:
        try:
            return self.opens_product()
        except Exception:  # the ledger cannot be read; scanning goes on without it
            return None

    def chosen_collection(self) -> Optional[str]:
        now = self.state
        return None if now.settings.by_itself and not self._under_way(now) else now.settings.collection

    def _keep_collection(self, old: SessionState, new: SessionState) -> None:
        """The first card keeps the collection that is open now. Whatever is opened later, here or on another device, the
        cards after it go there too, until somebody chooses another one for them."""
        now, product = new.settings, self._product()
        if now.collection and not now.by_itself:
            return
        if now.collection and self._under_way(old):
            new.settings = now.model_copy(update={"kept_for": product})
        elif to := self.open_collection():
            new.settings = now.model_copy(update={"collection": to, "by_itself": True, "kept_for": product, "before_merge": None})

    def rename_printings(self, edit: Callable[[Any], bool], before_write: Callable[[], None]) -> bool:
        """The catalog repair corrected printings, or took that back (``printing_moves.py``). False: nothing is open yet,
        only the file has to change."""
        if self._state is None:
            return False
        self._corrections.append(edit)
        self._rename(edit, before_write)
        return True

    def _corrected(self, card: CardSeen, since: int) -> CardSeen:
        """What the scanner said with the catalog of before, in the names of now. ``since``: how many corrections there were
        when it began."""
        likely = [{name: getattr(one, name) for name in LikelyPrinting.model_fields} for one in card.likely]
        proposal = card.proposal and {name: getattr(card.proposal, name) for name in ("card_id", "set_code", "rarity", "image_id", "variant_id")}
        line = {"id": card.id, "card_id": card.card_id, "set_code": card.set_code.value, "rarity": card.rarity.value, "image_id": card.image_id,
                "variant_id": card.variant_id, "codes": list(card.set_code.options), "rarities": list(card.rarity.options), "likely": likely, "proposal": proposal}
        if not any([edit({"items": {card.id: line}}) for edit in self._corrections[since:]]):
            return card
        return replace(card, card_id=line["card_id"], image_id=line["image_id"], variant_id=line["variant_id"],
                       set_code=replace(card.set_code, value=line["set_code"], options=tuple(line["codes"])),
                       rarity=replace(card.rarity, value=line["rarity"], options=tuple(line["rarities"])),
                       likely=tuple(LikelyPrinting(**one) for one in line["likely"]),
                       proposal=proposal and SimpleNamespace(**{**vars(card.proposal), **line["proposal"]}))

    def rename_storages(self, file: str, renamed: Mapping[str, str], is_target: bool, only: Optional[Mapping[str, Sequence[str]]] = None) -> None:
        """Cards that lie in a storage of this collection, or are to go there, follow its new name; also what Undo brings
        back. ``is_target``: the cards that wait go to this collection. ``only``: an answer of :meth:`in_storage`."""
        def edit(document: Any) -> bool:
            changed = self._move_storages(document, file, renamed, is_target, only)
            if file == document["settings"]["before_merge"]:
                # Changes in the source apply to the waiting cards only when they return. Keep their order:
                # the destination of a deletion may itself have been renamed before or after Undo.
                pending = document["storage_returns"]
                step = {"names": [[old, new] for old, new in renamed.items()], "only": only}
                if not pending or pending[-1] != step:
                    pending.append(step)
                    changed = True
            return changed

        self._rename(edit, lambda: None)

    def back_from_merge(self, file: str, storages: Mapping[str, str]) -> None:
        """Switch back and apply any storage returns in one write. Saved cards already name their collection."""
        def edit(document: Any) -> bool:
            document["settings"].update(collection=file, before_merge=None)
            self._move_storages(document, "", storages, True, None)
            for step in document["storage_returns"]:
                self._move_storages(document, "", dict(step["names"]), True, step["only"])
            document["storage_returns"] = []
            return True

        self._rename(edit, lambda: None)

    @staticmethod
    def _move_storages(document: Any, file: str, renamed: Mapping[str, str], is_target: bool, only: Optional[Mapping[str, Sequence[str]]]) -> bool:
        comes_back = None if only is None else _coming_back(only, {step["id"] for step in document["undo"]})
        at = int(only["revision"][0]) if only and "revision" in only else None
        found = [part for path, part in _in_storages(document, renamed, file, is_target)
                 if (comes_back is None or comes_back(path)) and (at is None or part.get("storage_choice", 0) <= at)]
        for part in found:
            part["storage"] = renamed[part["storage"]]
        return bool(found)

    def in_storage(self, file: str, name: str, moved_to: str, is_target: bool) -> Dict[str, List[str]]:
        """``scans``: what :meth:`rename_storages` would change. ``steps``: how cards were before a step that can be undone, if
        in this storage or in ``moved_to``, the oldest first."""
        document = self.state.model_dump(mode="json")
        return {"revision": [str(document["revision"])], "scans": [path for path, _ in _in_storages(document, (name,), file, is_target)],
                "steps": [path for path, _ in _in_storages({"undo": document["undo"]}, (name, moved_to), file, is_target)]}

    def _rename(self, edit: Callable[[Any], bool], before_write: Callable[[], None]) -> None:
        with self.change(by_person=False, only_names=True) as draft:
            document = draft.state.model_dump(mode="json")
            if not edit(document):
                return
            before_write()
            named = SessionState.model_validate(document)
            draft.touched = True
            for name in SessionState.model_fields.keys() - {"items", "revision"}:
                setattr(draft.state, name, getattr(named, name))
            for item in list(draft.state.items.values()):
                now = named.items[item.id]
                if now != item:
                    changed = draft.change(item, **{name: getattr(now, name) for name in ScanItem.model_fields if getattr(now, name) != getattr(item, name)})
                    draft.state.undo = [_expects(entry, item.id, item.revision, changed.revision) for entry in draft.state.undo]

    @staticmethod
    def _undo_entry(scope: Scope, summary: str, ids: Sequence[str], old: SessionState, new: SessionState, now: str) -> UndoEntry:
        return UndoEntry(id=f"scan-{uuid.uuid4().hex[:12]}", at=now, scope=scope, summary=summary, device=acting_device.get(), named=acting_page.get() is not None, before={i: old.items.get(i) for i in ids},
                         after={i: new.items[i].revision if i in new.items else None for i in ids},
                         slot=(old.settings.auto_slot, new.settings.auto_slot), same=(old.settings.same_for_all, new.settings.same_for_all))

    @staticmethod
    def _short(item: Optional[ScanItem]) -> Optional[Dict[str, Any]]:
        names = {"state", "card_id", "name", "set_code", "rarity", "image_id", "language", "first_edition", "condition", "storage", "position"}
        return item.model_dump(include=names) if item else None

    @staticmethod
    def _trim(state: SessionState) -> None:
        # Scanned cards are counted apart: many of them must not push out what a person did.
        kept: List[UndoEntry] = []
        forgotten: Set[str] = set()  # their cards; an earlier step for one of them could never be undone
        for entry in reversed(state.undo):
            if sum(other.by_scanner == entry.by_scanner for other in kept) < KEPT_UNDO and forgotten.isdisjoint(entry.after):
                kept.append(entry)
            else:
                forgotten.update(entry.after)
        state.undo = kept[::-1]
        needed = {i for entry in state.undo for i in entry.after}
        finished = [i.id for i in state.items.values() if i.state in ("saved", "removed") and i.id not in needed and not i.pictures_due]
        for item_id in finished[:-KEPT_FINISHED_CARDS]:
            del state.items[item_id]
            state.gone.append(item_id)
        state.gone = state.gone[-KEPT_GONE:]
        state.joined = state.joined[-KEPT_RESULTS:]
        state.cleared = state.cleared[-KEPT_FINISHED_CARDS:]
        for capture_id in list(state.results)[:-KEPT_RESULTS]:
            del state.results[capture_id]
        for laid in list(state.laid)[:-KEPT_LAID]:
            del state.laid[laid]

    # ------------------------------------------------------------------ telling the pages
    def counts(self, state: Optional[SessionState] = None) -> Dict[str, int]:
        """Physical cards by state, and pictures."""
        state = state or self.state
        counts = dict.fromkeys(("reading", "needs_review", "skipped", "ready", "saved"), 0)  # "skipped" stays 0, for old scripts
        for item in state.items.values():
            if item.state in counts and not item.leaving:
                counts[item.state] += item.quantity
        waiting = sum(capture.state == "waiting" for capture in state.captures.values())
        due = sum(item.pictures_due and item.state == "saved" for item in state.items.values())
        asks_edition = 0
        if state.settings.same_for_all.first_edition is None and not state.settings.same_for_all.mixed_editions:
            asks_edition = sum(item.quantity for item in state.items.values() if item.state == "needs_review" and self._edition_open(item))
        return {**counts, "asks_edition": asks_edition, "waiting_pictures": waiting, "unread_pictures": len(state.captures) - waiting, "pictures_due": due,
                "pictures_unlinked": sum(item.state == "saved" and item.picture_note is not None for item in state.items.values()),
                "pictures_missing": sum(item.state == "saved" and item.picture_problem is not None for item in state.items.values())}

    def _tell(self, old: SessionState, new: SessionState, ids: Sequence[str], joins: Mapping[str, str]) -> None:
        for item_id in ids:
            item = new.items.get(item_id)
            if item is None or item.state == "removed":
                live.publish("scan", "item.removed", {"id": item_id, **({"into": joins[item_id]} if item_id in joins else {})})
            else:
                live.publish("scan", "item.changed", {"id": item_id, "revision": item.revision, "state": item.state})
        before, after = self.counts(old), self.counts(new)
        if before != after or old.settings != new.settings:
            live.publish("scan", "session.changed", {"revision": new.revision, "counts": after})
        if any(item is not None and (item.state == "needs_review" or item.asked) for i in ids for item in (old.items.get(i), new.items.get(i))):
            live.publish("review", "review.changed", {"pending": after["needs_review"], "skipped": after["skipped"]})

    def _tell_engine(self) -> None:
        live.publish("scan", "engine.changed", self.core.status())

    # ------------------------------------------------------------------ pictures of cards
    def picture_path(self, item_id: str, card: bool = False) -> str:
        """The camera picture, or with ``card`` the straightened card."""
        return os.path.join(self.frames, _card_file(item_id, card))

    def small_frame(self, item_id: str) -> Optional[bytes]:
        """For a row of the list."""
        picture = self.frame(item_id, card=True) or self.frame(item_id)
        return _small(picture, side=ROW_SIDE) if picture else None

    def frame(self, item_id: str, card: bool = False) -> Optional[bytes]:
        item = self.state.items.get(item_id)
        if item is None:
            return None
        try:
            with open(self.picture_path(item_id, card), "rb") as file:
                return file.read()
        except FileNotFoundError:
            capture = None if card else self._capture_of(item)
            if capture:
                return self.capture_picture(capture.id)
            queue = self._old_queue() if item.review_entry and not card else None
            return queue.read_scan_frame(item.review_entry) if queue else None

    def has_frame(self, item: ScanItem, card: bool = False) -> bool:
        return bool(item.review_entry and not item.from_import and not card) or os.path.exists(self.picture_path(item.id, card)) or (
            not card and self._capture_of(item) is not None)

    def _capture_of(self, item: ScanItem) -> Optional[Capture]:
        """The picture of a card that is still to be read."""
        return next((capture for capture in list(self.state.captures.values()) if capture.meta.get("item") == item.id), None) if item.unseen else None

    def _sweep(self) -> None:
        """Remove the pictures nobody can ask for any more."""
        known = self._files(self.state)
        try:
            for name in self._picture_files():
                if name not in known:
                    self._remove_picture(name)
        except OSError as error:
            logger.warning("Old scan pictures were not looked through: %s", error)

    def _remove_picture(self, name: str) -> None:
        try:
            remove_file(os.path.join(self.frames, name))
        except OSError as error:
            logger.warning("An old scan picture was not removed (%s)", type(error).__name__)

    def _files(self, state: SessionState) -> Set[str]:
        """The pictures this state still needs: of cards in the list or in an undo step, and pictures not read yet."""
        cards = {*state.items, *(i for entry in state.undo for i in entry.before)}
        return {*state.kept_files, *(capture.file_name for capture in state.captures.values()),
                *(capture.file_name for entry in state.undo for capture in entry.captures),
                *(_card_file(i, card) for i in cards for card in (False, True)), *(_card_file(i, True) for i in state.cleared)}

    def delete_finished_pictures(self) -> int:
        """The camera pictures of answered questions."""
        with self.lock:
            done = [item for item in self.state.items.values() if item.asked and item.state in ("saved", "removed") and not item.pictures_due]
            removed = sum(remove_file(self.picture_path(item.id)) for item in done)
            entries = [item.review_entry for item in done if item.review_entry]
            queue = self._old_queue() if entries else None
            return removed + sum(bool(queue.delete_scan_frame(entry)) for entry in entries if queue)

    # ------------------------------------------------------------------ camera
    def camera_now(self) -> Optional[Camera]:
        with self.lock:
            if self.camera and time.monotonic() - self.camera.seen > CAMERA_SECONDS:
                self.camera = None
            return self.camera

    def take_camera(self, device_id: str, name: str, take_over: bool = False) -> Camera:
        """One device sends pictures. Another one gets the camera only if it asks for that explicitly."""
        with self.lock:
            now, holder = time.monotonic(), self.camera_now()
            if holder and holder.id != device_id and not take_over:
                raise SessionError("camera_in_use", f"{holder.name} is scanning now.", current={"name": holder.name})
            if holder and holder.id == device_id:
                holder.name, holder.seen = name, now
                return holder
            self.camera = Camera(device_id, name, now, now)
            live.publish("scan", "camera.changed", {"name": name, "taken_over": holder is not None})
            return self.camera

    def release_camera(self, device_id: str) -> None:
        with self.lock:
            if self.camera and self.camera.id == device_id:
                self.camera = None
                live.publish("scan", "camera.changed", {"name": None, "taken_over": False})

    # ------------------------------------------------------------------ captures
    def submit(self, capture_id: str, picture: bytes, meta: Dict[str, Any], device_id: str) -> Dict[str, Any]:
        """Take a picture in. ``accepted`` means: it is stored and will be read. The same ``capture_id`` is one picture."""
        digest = hashlib.sha256(picture).hexdigest()
        field_log.note(capture=capture_id)  # on the line of this request
        with self.lock:
            state = self.state
            known = state.captures.get(capture_id) or state.results.get(capture_id)
            if known is not None:
                if known.digest != digest:
                    raise SessionError("capture_id_reused", "This capture_id belongs to another picture.", field="capture_id")
                scan_log.again(capture_id)
                return self._answer(True, item_id=self._entry_of(known.meta) if isinstance(known, Capture) else known.item_id)
            holder = self.camera_now()
            earlier = meta.get("camera")  # the card was laid down while this device was scanning: it must not get lost
            if holder and holder.id != device_id and not earlier:
                return self._refused(capture_id, "other_camera")
            if state.settings.paused and not earlier:
                return self._refused(capture_id, "paused")
            if self.core.status()["status"] == "unavailable" and (not self.core.can_start() or time.monotonic() < self._blocked_until):
                return self._refused(capture_id, "scanner_unavailable")
            if self.counts()["waiting_pictures"] - len(self._for_better) >= MAX_WAITING:
                return self._refused(capture_id, "queue_full")
            capture = Capture(id=capture_id, order=state.order + 1, digest=digest, received_at=_iso(),
                              meta={"rotation": state.settings.rotation, **meta, "capture_id": capture_id, "device": device_id,
                                    "place": {**_place_now(state.settings), **(meta.get("place") or {})}})
            since = _laid_down(meta.get("waited"))
            capture.meta.pop("waited", None)
            if since:
                capture.meta["since"] = since  # the line counts from then: a product opened later does not take the card
            if self._put_down(capture):
                capture.meta["placement"] = self._own_name(capture.meta)
            laid = self._put_down(capture)
            if laid:
                capture.meta["item"] = f"laid-{_digest(f'{device_id} {laid[1]}', 24)}"
            path = self._capture_path(capture)
            write_private(path, picture)
            try:
                with self.change(by_person=False) as draft:
                    capture = capture.model_copy(update={"order": draft.order()})
                    draft.put_capture(capture)
                    if laid:
                        draft.note_laid(capture)
                    if laid and meta.get("card"):
                        draft.lay_down(capture)
            except BaseException:
                remove_file(path)
                raise
            now = time.monotonic()
            if holder and holder.id == device_id:
                holder.seen = now
            elif holder is None and earlier != "held":  # after a restart of the server the scanning device simply goes on
                self.camera = Camera(device_id, "Another device", now, now)
            live.publish("scan", "capture.queued", {"capture_id": capture_id})
            self._ensure_worker()
            return self._answer(True, item_id=self._entry_of(capture.meta))

    def _own_name(self, meta: Mapping[str, Any]) -> str:
        """The name of this placement. A device may use a name twice, for example an old page whose counter began again: its
        card must not be taken for the one that had the name before."""
        name, at = str(meta["placement"]), meta.get("at")
        mine = [one for one in self.state.laid.values() if one.device == meta["device"]]
        same = [one for one in mine if one.placement == name or one.placement.startswith(f"{name}~")]
        for one in reversed(same):
            if at is None or one.at is None:
                return one.placement
            others = any(other not in same and other.at is not None and one.at < other.at < at for other in mine)  # laid down since
            if not others and at > one.at - ARRIVING and (at < one.at or (meta.get("sequence") or 0) >= one.sequence):
                return one.placement
        return f"{name}~{len(same) + 1}" if same else name

    def _refused(self, capture_id: str, reason: str) -> Dict[str, Any]:
        scan_log.refused(capture_id, reason, self.counts()["waiting_pictures"])
        return self._answer(False, reason)

    def _answer(self, accepted: bool, reason: Optional[str] = None, item_id: Optional[str] = None) -> Dict[str, Any]:
        return {"accepted": accepted, "reason": reason, "queue": self.counts()["waiting_pictures"], "item_id": item_id}

    def _entry_of(self, meta: Mapping[str, Any]) -> Optional[str]:
        """The entry of the card on this picture, if there is one already."""
        name = meta.get("item") or ""
        item_id = self.state.laid[name].item_id if name in self.state.laid else name
        return item_id if item_id in self.state.items else None

    def _capture_path(self, capture: Capture) -> str:
        return os.path.join(self.frames, capture.file_name)

    def try_again(self, capture_id: str) -> None:
        with self.change("Read a picture again", undo="scan") as draft:
            draft.final = "The picture is being read again, or was."
            draft.put_capture(self._unread(draft, capture_id).model_copy(update={"state": "waiting", "tries": 0, "problem": None}))
        self._ensure_worker()

    def ask_about(self, capture_id: str) -> str:
        """An unread picture becomes a card with an open question. Returns the item."""
        item_id = f"picture-{_digest(capture_id, 24)}"
        with self.change("Put an unread picture into Review", undo="review") as draft:
            capture = self._unread(draft, capture_id)
            path = self._capture_path(capture)
            try:
                with open(path, "rb") as file:
                    write_private(self.picture_path(item_id), _small(file.read(), capture.meta.get("rotation", 0)))
            except (OSError, ValueError) as error:  # the card counts more than its picture
                logger.warning("The picture %s cannot be shown (%s)", os.path.basename(path), type(error).__name__)
            draft.rule(item_id, "unread_picture")
            draft.add(item_id, state="needs_review", question="card", asked=True, edited=True, **draft.place(capture))
            draft.set_aside(capture, Reading(reason="unread", item_id=item_id))
        return item_id

    def discard_capture(self, capture_id: str) -> None:
        """Also one that still waits, but not the one being read: it may be a card in a moment."""
        with self.change("Discarded a picture", undo="scan") as draft:
            if capture_id in draft.state.captures and capture_id == self._reading:
                raise SessionError("being_read", "This picture is being read right now. Its card appears in a moment.")
            capture = self._waiting(draft, capture_id)
            draft.set_aside(capture, Reading(accepted=False, reason="discarded"))
            scan_log.line(capture, "discarded")
            laid = self._laid(draft, capture)
            if laid and not self._more_of(draft, laid.id):
                draft.drop(laid.id)
        self.was_read(capture_id, None, "discarded")

    def capture_picture(self, capture_id: str) -> Optional[bytes]:
        capture = self.state.captures.get(capture_id)
        if capture is None:
            return None
        try:
            with open(self._capture_path(capture), "rb") as file:
                return _small(file.read(), capture.meta.get("rotation", 0))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _waiting(draft: _Draft, capture_id: str) -> Capture:
        capture = draft.state.captures.get(capture_id)
        if capture is None:
            raise SessionError("not_found", "This picture is no longer waiting.", status=404)
        return capture

    def _unread(self, draft: _Draft, capture_id: str) -> Capture:
        capture = self._waiting(draft, capture_id)
        if capture.state != "unread":
            raise SessionError("still_waiting", "This picture is still being read.")
        return capture

    # ------------------------------------------------------------------ the worker
    def _ensure_worker(self) -> None:
        if self._start_worker and not self._stopped and (self._worker is None or not self._worker.is_alive()):
            self._worker = threading.Thread(target=self._work, name="scan-session", daemon=True)
            self._worker.start()

    def start(self) -> None:
        """With the server: go on with what the last run left undone."""
        with self.lock:
            self._stopped = False
            state = self.state
            if state.captures or state.hide_scans or self.pictures_due() or self.ready():
                self._ensure_worker()

    def stop(self) -> None:
        """Pictures that were not read yet are read after the next start."""
        with self.lock:
            self._stopped = True
            self._wake.notify_all()
        if self._worker:
            self._worker.join(5.0)
        self.core.stop()

    def _work(self) -> None:
        while not self._stopped:
            try:
                if not self.step():
                    with self.lock:
                        if not self._stopped and not self._errands and self._next() is None:
                            self._wake.wait(1.0)
            except Exception:  # for example a full disk: the picture is still there and is read again
                logger.exception("A step of the scan session failed; trying again")
                time.sleep(2.0)

    def step(self) -> bool:
        """The worker's next piece of work. False: there is none."""
        if self._unstored:
            self._store_result()
            self._reading = None
            return True
        with self.lock:
            errand = self._errands.popleft() if self._errands else None
            capture = None if errand else self._next()
            self._reading = capture.id if capture else None
            self._read_since = len(self._corrections) if capture else self._read_since
        if errand:
            errand()
        elif capture:
            self._read(capture)
            if not self._unstored:
                self._reading = None
        elif self.file_cards():  # only when no picture waits, so that a card is not put into a pack before an earlier one
            return True
        elif self.store_pictures():
            return True
        if time.monotonic() - self._busy_at > SETTLE_SECONDS and not self._unstored:
            self.settle()
        return bool(errand or capture)

    def _next(self) -> Optional[Capture]:
        if time.monotonic() < self._blocked_until or self.state.settings.reading_paused:
            return None
        now = time.monotonic()
        self._look_for_better(now)
        waiting = [capture for capture in self.state.captures.values() if capture.state == "waiting" and self._for_better.get(capture.id, 0.0) <= now]
        # Each card once, in the order they were put down; only then more pictures, of the card that lies there now before
        # those that are gone. Read by arrival, a slow computer falls further behind with every card. A picture that failed
        # is read again when nothing newer waits. The core knows by ``placement`` where each belongs.
        rank = {card: -place for place, card in enumerate(self._looked_at, 1)}
        return min(waiting, key=lambda capture: (capture.tries, rank.get(self._put_down(capture), -len(rank) - 1), capture.order), default=None)

    @staticmethod
    def _put_down(capture: Capture) -> Optional[Tuple[Any, Any]]:
        """The card of this picture. ``None``: a card of its own, such as one that a person added with the button."""
        placement = capture.meta.get("placement")
        return None if placement is None or capture.meta.get("force") else (capture.meta.get("device"), placement)

    def _waits_for_better(self, capture: Capture, soon: bool) -> bool:
        """No card came of a chosen picture. Whether it is kept, because the accurate reader is still being prepared."""
        now = time.monotonic()
        if not self._for_better:
            self._ask_better_at = now + BETTER_AGAIN
        if not soon or capture.id not in self._for_better and len(self._for_better) >= MAX_KEPT:
            return False
        return now < self._for_better.setdefault(capture.id, now + BETTER_SECONDS)

    def _look_for_better(self, now: float) -> None:
        """Once the accurate reader is ready, the pictures that waited for it are read. The simple one would see the same once more."""
        if not self._for_better or now < self._ask_better_at:
            return
        self._ask_better_at = now + BETTER_AGAIN
        self._for_better = {name: until for name, until in self._for_better.items() if name in self.state.captures}
        if self.core.better_soon():
            self.core.ask_for_better()
        else:
            self._for_better = dict.fromkeys(self._for_better, now)

    @staticmethod
    def _stands_alone(capture: Capture) -> bool:
        """A person sent this picture, and no other one of its card follows: a file, or the button where the page follows no card."""
        return bool(capture.meta.get("file") or capture.meta.get("card") and ScanSession._put_down(capture) is None)

    def _read(self, capture: Capture) -> None:
        soon = self.core.better_soon()  # also if it gets ready during this very picture
        scan_log.reading_begins(capture.id)
        try:
            with open(self._capture_path(capture), "rb") as file:
                picture = file.read()
            if hashlib.sha256(picture).hexdigest() != capture.digest:
                raise PictureFailed("picture_damaged", "The stored picture is damaged.", again=False)
            reading = self.core.read(picture, capture.meta)
            scan_log.was_read(capture.id)
        except CoreUnavailable as error:
            self._blocked_until = time.monotonic() + UNAVAILABLE_SECONDS
            logger.warning("Pictures wait, the scanner does not work: %s", error)
            self._tell_engine()
            return
        except FileNotFoundError:
            return self._failed(capture, PictureFailed("picture_missing", "The stored picture is gone.", again=False))
        except PictureFailed as error:
            return self._failed(capture, error)
        self._unstored = _Result(capture, reading, *self._pictures_of(capture, reading, picture), better_soon=soon or self.core.better_soon())
        self._store_result()

    def _store_result(self) -> None:
        """If this fails (a full disk), exactly this result is stored later. The scanner is not asked twice."""
        result = self._unstored
        assert result is not None
        capture, reading = result.capture, result.reading
        with self.lock:
            if capture.id not in self.state.captures:  # everything was deleted while it was read
                self._unstored = None
                return
            if card := self._put_down(capture):
                self._blurred[card] = self._blurred.get(card, 0) + 1
                if reading.item_id or reading.reason == "no_card" or self._blurred[card] >= BLURRED_TRIES:
                    self._looked_at.setdefault(card)
                    del self._blurred[card]
                while len(self._looked_at) > 100:
                    self._looked_at.popitem(last=False)
            busy = set(self.being_saved())
            known = set(self.state.items)
            with self.change(by_person=False) as draft:
                named = {card.id: self._under_own_name(draft, self._corrected(card, self._read_since)) for card in reading.cards}
                reading = replace(reading, cards=tuple(named.values()), item_id=named[reading.item_id].id if reading.item_id in named else reading.item_id)
                shown = [card.id for card in reading.cards if self._put_card(draft, card, reading.more, busy, capture)]
                again_on = self._seen_on(draft, reading.item_id)
                if again_on:
                    reading = replace(reading, item_id=again_on.id)
                laid = self._laid(draft, capture)
                if laid and reading.accepted and reading.item_id not in (None, laid.id) and (
                        reading.item_id in draft.state.items or reading.item_id in draft.state.gone):
                    draft.rule(laid.id, "seen_again" if again_on else "moved")
                    draft.join(laid, reading.item_id)  # the card before, moved by a hand
                    laid = None
                self._join_unread(draft, capture, reading)
                # Said only while the edition is open and no other line, such as "Limited Edition", was seen there.
                item = draft.state.items.get(reading.item_id or "")
                reading = replace(reading, lamp=reading.lamp and item is not None and self._edition_open(item) and not item.looks_other)
                # Not read, but the scanner knows which card it was: that card asks for itself, the picture need not.
                tries = capture.tries + 1
                again = reading.unread and tries < MAX_TRIES
                left = reading.unread and not again and laid is None and (reading.item_id not in draft.state.items)
                problem, held = "not_read", False
                if self._stands_alone(capture) and laid is None and not reading.unread and not (reading.accepted and reading.item_id in draft.state.items):
                    # The scanner waits for a second picture before it shows a card without a name, and here none comes.
                    again = held = self._waits_for_better(capture, result.better_soon)
                    left, tries = not again, 1  # what is newer goes first
                    problem = "reader_preparing" if again else reading.reason or "not_named"
                if again or left:
                    draft.put_capture(capture.model_copy(update={"tries": tries, "state": "waiting" if again else "unread", "problem": problem}))
                else:
                    draft.finish_capture(capture, reading)
                # A blurry picture says nothing about the card that is being read: that ends with another card, with
                # nothing lying there, or with time.
                if not held and (reading.item_id or reading.reason == "no_card"):
                    self._settle_in(draft, (reading.item_id, laid and laid.id) if (reading.more or again) and not draft.state.settings.paused else ())
                if not held and (reading.item_id or reading.reason == "no_card" or laid):
                    self._busy_at = time.monotonic()
                enough = self._drop_needless(draft, capture, reading) if not (again or left) else []
                if laid and laid.id not in shown and not os.path.exists(self.picture_path(laid.id)):
                    shown.append(laid.id)
                self._keep_pictures(shown, result)
                if reading.item_id:
                    self._note_seen(draft, capture, reading)
            self._unstored = None
            # Where did it go: its own line may have been joined into another, or it shows an earlier card once more.
            # Only this picture's own card: a reading also carries late words about earlier ones.
            names = {capture.meta.get("item"), reading.item_id} - {None}
            into = draft.joins.get(capture.meta.get("item") or "") or next(
                (one.id for one in self.state.items.values() if not names.isdisjoint(one.seen_again)), None)
            if into not in known:  # made by this very picture
                into = None
            merged = into and (draft.rules.get(capture.meta.get("item") or "") or "seen_again")
            shows = self.state.items.get(into or reading.item_id or "") or (laid and self.state.items.get(laid.id))
            twin = shows and shows.card_id and next((one.id for one in self.state.items.values()
                                                     if one.card_id == shows.card_id and one.id != shows.id and one.state != "removed"), None)
            scan_log.line(capture, "again" if again else "unread" if left else shows.state if shows else "no_line",
                          reason=problem if again or left else merged or reading.reason or (None if shows else "nothing_new"), item=shows,
                          same_card_as=twin or None,
                          own_line=shows and not into and (shows.order == capture.order or shows.id not in known))
            late = self.state.items.get(reading.item_id or "")
            if late and late.taken_again and late.state == "removed":  # after a restart the scanner takes it for a card that counts
                self.done_with([late.id], again=True)
        if not again:
            self._for_better.pop(capture.id, None)
            card = reading.cards[-1] if reading.cards else None
            self.was_read(capture.id, card, problem if left else None if reading.accepted else reading.reason or "not_accepted")
        if again or left:
            live.publish("scan", "capture.failed", {"capture_id": capture.id, "reason": problem, "unread": left})
            return
        live.publish("scan", "capture.done", {
            "capture_id": capture.id, "accepted": reading.accepted, "reason": reading.reason, "item_id": reading.item_id,
            "more": reading.more, "after": reading.after, "lamp": reading.lamp})
        for needless in enough:
            self.was_read(needless, None, "enough")
            live.publish("scan", "capture.done", {"capture_id": needless, "accepted": True, "reason": None, "item_id": reading.item_id, "more": False,
                                                  "after": 0.0, "lamp": False})

    def _drop_needless(self, draft: _Draft, read: Capture, reading: Reading) -> List[str]:
        """The page sends more pictures of a card before it hears about the first. If the card is clear, they need no reading."""
        card, item = self._put_down(read), draft.state.items.get(reading.item_id or "")
        if card is None or item is None or item.state != "ready" or reading.more or not reading.accepted or not reading.cards:
            return []
        needless = [one for one in draft.state.captures.values() if one.state == "waiting" and one.meta.get("auto") and one.id != read.id and self._put_down(one) == card]
        for one in needless:
            draft.finish_capture(one, Reading(item_id=item.id))
            scan_log.line(one, "enough", item=item)
        return [one.id for one in needless]

    @staticmethod
    def _note_seen(draft: _Draft, capture: Capture, reading: Reading) -> None:
        assert reading.item_id
        name, order = capture.meta.get("item"), capture.order
        if name:
            draft.note_laid(capture)
            order = draft.state.laid[name].order
            read = next((card.card_id for card in reading.cards if card.card_id is not None), draft.state.laid[name].card_id)
            draft.state.laid[name] = draft.state.laid[name].model_copy(update={"item_id": reading.item_id, "card_id": read})
        item, last = draft.state.items.get(reading.item_id), draft.state.last_seen
        if last and last.order > order:
            return
        card_id = next((card.card_id for card in reading.cards if card.id == reading.item_id), None) or (
            last.card_id if last and last.item_id == reading.item_id else item.card_id if item else None)
        draft.state.last_seen = LastSeen(item_id=reading.item_id, card_id=card_id, device=capture.meta.get("device"),
                                         placement=capture.meta.get("placement"), order=order)

    def known_cards(self) -> List[Known]:
        """For the scanner after a restart: without it, a card that still lies there would be counted again. Saved, removed
        and cleared cards count as well, but not those that are to be new cards."""
        with self.lock:
            last = self.state.last_seen
            # A placement records the scanner's reading. Review may since have corrected it.
            chosen = {item.id: item.card_id for item in self.state.items.values()
                      if item.edited and item.state in ("ready", "saved") and item.card_id}
            if last and last.item_id in self.state.items and self.state.items[last.item_id].taken_again:
                last = None
            if last and last.item_id in chosen:
                last = last.model_copy(update={"card_id": chosen[last.item_id]})
            laid: Dict[str, List[Laid]] = {}
            for one in self.state.laid.values():
                laid.setdefault(one.item_id, []).append(one)
            cards = [known for item in sorted(self.state.items.values(), key=lambda item: item.order)
                     if item.card_id and item.source == "camera" and not item.taken_again and not (last and item.id == last.item_id)
                     for known in [Known(item.id, chosen.get(item.id) or one.card_id or item.card_id, one.device, one.placement) for one in laid.get(item.id, ())] or [Known(item.id, item.card_id)]]
            if last and last.card_id:  # the last one, and of its placements the last
                cards = [*cards, *(Known(last.item_id, last.card_id, one.device, one.placement) for one in laid.get(last.item_id, ()) if one.placement != last.placement),
                         Known(last.item_id, last.card_id, last.device, last.placement)]
            return cards[-KEPT_FINISHED_CARDS:]

    def _failed(self, capture: Capture, error: PictureFailed) -> None:
        tries = capture.tries + 1
        unread = not error.again or tries >= MAX_TRIES
        with self.change(by_person=False) as draft:
            if capture.id not in draft.state.captures:  # everything was deleted while it was read
                return
            laid = self._laid(draft, capture)
            if unread and laid:  # its entry asks what it is, the picture need not
                self._keep_pictures([laid.id], _Result(capture, Reading(), self.capture_picture(capture.id) or b"", {}))
                draft.finish_capture(capture, Reading(accepted=False, reason=error.code, item_id=laid.id))
                self._busy_at = time.monotonic()
            else:
                draft.put_capture(capture.model_copy(update={"tries": tries, "state": "unread" if unread else "waiting", "problem": error.code}))
        scan_log.line(capture, "unread" if unread else "again", reason=error.code, item=laid)
        if unread:
            self.was_read(capture.id, None, error.code)
        live.publish("scan", "capture.failed", {"capture_id": capture.id, "reason": error.code, "unread": unread})

    @staticmethod
    def _laid(draft: _Draft, capture: Capture) -> Optional[ScanItem]:
        """The entry that this picture made when it came in, as long as nothing could be read on it and nobody decided about it."""
        item = draft.state.items.get(capture.meta.get("item") or "")
        return item if item and item.unseen and not item.edited and item.state in ("reading", "needs_review") else None

    @staticmethod
    def _more_of(draft: _Draft, item_id: str) -> bool:
        return any(capture.state == "waiting" and capture.meta.get("item") == item_id for capture in draft.state.captures.values())

    def _join_unread(self, draft: _Draft, capture: Capture, reading: Reading) -> None:
        """The card was read, and a hand had only moved it. Lines of it on which nothing could be read, such as a picture with
        a finger in front, are no other cards. "moved" may be a mistake, so they go only if the same card as before is read
        now, or if the card is read for the first time after them. Not one that the page saw being put down."""
        name, card = capture.meta.get("item"), draft.state.items.get(reading.item_id or "")
        if not (reading.accepted and name in draft.state.laid and card and card.card_id is not None):
            return
        unread = []
        for line in draft.lines_before_move(name):
            if line.id == card.id:  # the card from before lies there: what could not be read in between was it too
                break
            if not (line.unseen and line.card_id is None and not line.edited and not line.laid_clearly
                    and line.state in ("reading", "needs_review") and not self._more_of(draft, line.id)):
                return
            unread.append(line)
        else:
            unread = [line for line in unread if line.order < card.order]
        new = card.id not in self.state.items or self.state.items[card.id].unseen
        for line in unread:
            card = draft.state.items[card.id]
            # The line was there first, so its slot is the card's; no card after them moves.
            if new and line.order < card.order and line.position and (card.position or card.slot_due) and card.storage == line.storage:
                draft.follow_scanner(line, position=card.position)
                draft.follow_scanner(card, position=line.position, slot_due=False)
            draft.rule(line.id, "moved_unread")
            draft.join(draft.state.items[line.id], card.id)

    def _pictures_of(self, capture: Capture, reading: Reading, picture: bytes) -> Tuple[bytes, Dict[str, bytes]]:
        """What to show with the cards. Never a reason to lose one."""
        item = self.state.items.get(capture.meta.get("item") or "")
        if not reading.cards and not (item and item.unseen):
            return b"", {}
        straight = {card.id: jpeg for card in reading.cards for jpeg in [self.core.picture(card.id)] if jpeg}
        try:
            return _small(picture, capture.meta.get("rotation", 0)), straight
        except (OSError, ValueError) as error:
            logger.warning("The picture of a scanned card cannot be shown (%s)", type(error).__name__)
            return b"", straight

    def _keep_pictures(self, item_ids: Sequence[str], result: _Result) -> None:
        for item_id in item_ids:
            for card, data in ((False, result.view), (True, result.straight.get(item_id.partition("~")[0], b""))):
                try:
                    if data:
                        write_private(self.picture_path(item_id, card), data)
                except OSError as error:
                    logger.warning("A picture of a scanned card could not be kept (%s)", type(error).__name__)

    @staticmethod
    def _under_own_name(draft: _Draft, card: CardSeen) -> CardSeen:
        """The scanner names a card after its placement. If the line of that name is gone and another card is clearly seen now,
        the device has used the name twice, and this card gets a line of its own. The same card brings nothing back."""
        laid = draft.state.laid.get(card.id)
        if laid is None:
            return card
        def is_out(item_id: str) -> bool:
            item = draft.state.items.get(item_id)
            return item.state == "removed" if item else item_id in draft.state.gone

        now = laid.item_id if laid.item_id.startswith(f"{card.id}~") else card.id
        is_gone = is_out(now) or now not in draft.state.items and is_out(laid.item_id)  # it had turned out to be the card of that line
        if is_gone and card.card_id is not None and laid.card_id not in (None, card.card_id) and "artwork" in card.evidence:
            now = f"{card.id}~{int(now.partition('~')[2] or 1) + 1}"
        elif is_gone and now not in draft.state.items and now not in draft.state.gone:
            draft.touched = True
            draft.state.gone.append(now)
        return replace(card, id=now)

    def _put_card(self, draft: _Draft, card: CardSeen, more: bool, busy: Iterable[str], capture: Optional[Capture]) -> bool:
        """What the scanner says now about one card. A person's decision and a saved card stay as they are."""
        old = draft.state.items.get(card.id)
        if card.id in busy or (old is None and card.id in draft.state.gone) or (old and (old.edited or old.state in ("saved", "removed"))):
            return False
        if old and old.is_copy:  # a person said so; the scanner may not have heard it yet
            card = replace(card, repeats=None, **({"ready": True, "reason": None} if card.reason == "same_card" else {}))
        if self._is_seen_again(draft, card, old, busy, capture):
            return False
        about = draft.state.items.get(card.repeats or "") or self._seen_on(draft, card.repeats)
        if about and self._asks_instead(draft, about, old, card):
            card = replace(card, repeats=None, **({"ready": True, "reason": None} if card.reason == "same_card" else {}))
        fields = self._fields_of(draft, card)
        if old and old.seen_again and old.state == "ready" and fields["state"] != "ready" and (about is None or about.id == old.id):
            return False  # read well when it was seen again, and that counts more
        if (fields["state"] == "needs_review" or not card.ready) and more and not (old and old.asked):
            fields["state"] = "reading"
        if old is None:
            if capture is None:
                return False  # only a picture brings a new card
            taken = any(item.order == capture.order for item in draft.state.items.values())
            draft.add(card.id, **fields, **draft.place(capture), device=capture.meta.get("device"), laid_at=capture.meta.get("at"),
                      laid_clearly=capture.meta.get("began") == "laid", is_copy=bool(capture.meta.get("force")),
                      order=draft.order() if taken else capture.order)
        else:
            if old.unseen and card.card_id is not None:
                fields["unseen"] = False
                fields.update(self._slot_of(draft, old))
            if fields["state"] != "ready" and old.seen_again:
                fields.update(self._suggested(old.model_copy(update=fields), [draft.state.hidden[name] for name in old.seen_again if name in draft.state.hidden]))
            if any(getattr(old, name) != value for name, value in fields.items()):
                draft.follow_scanner(old, **fields)
        self._join_brief(draft, draft.state.items[card.id])
        return True

    def _fields_of(self, draft: _Draft, card: CardSeen) -> Dict[str, Any]:
        return {**fields_of(card, draft.state.settings.same_for_all, self.core.one_artwork(card.card_id), self.core.contradiction),
                "code_of_another": bool(card.read_code) and self.core.is_of_another(card.card_id, card.read_code)}

    @staticmethod
    def _seen_on(draft: _Draft, item_id: Optional[str]) -> Optional[ScanItem]:
        """The line of the card that this placement showed once more."""
        return next((item for item in draft.state.items.values() if item_id in item.seen_again), None)

    def _is_seen_again(self, draft: _Draft, card: CardSeen, old: Optional[ScanItem], busy: Iterable[str], capture: Optional[Capture]) -> bool:
        """The scanner cannot tell whether this is the card of an earlier line once more: covered, pushed, or uncovered again.
        Then that line says so. What was clearly seen being put down is a line of its own, and so is what was asked already."""
        line = marked = self._seen_on(draft, card.id)
        fields = self._fields_of(draft, replace(card, repeats=None, **({"ready": True, "reason": None} if card.reason == "same_card" else {})))
        laid = draft.state.laid.get(card.id)
        meta = {"device": laid.device, "at": laid.at, "began": laid.began} if laid else capture.meta if capture else {}
        place = capture and {**_place_now(draft.state.settings), **capture.meta.get("place", {})}
        read = ScanItem(**{"id": card.id, "order": laid.order if laid else capture.order if capture else draft.state.order, "created_at": capture and capture.meta.get("since") or draft.now, "changed_at": draft.now,
                           **({name: getattr(old, name) for name in ("order", "created_at", "condition", "storage", "position", "slot_due", "slot_shown", "laid_at", "laid_clearly", "device")} if old else
                              {**({"condition": place["condition"], "storage": place["storage"], "slot_due": bool(place["slot"]), "slot_shown": _slot_shown(place)} if place else {}), "device": meta.get("device"), "laid_at": meta.get("at"), "laid_clearly": meta.get("began") == "laid"}),
                           **fields})
        if marked:
            is_done = marked.state in ("saved", "removed") or marked.leaving or marked.id in busy
            if card.card_id is None or marked.name == card.name and (card.repeats or is_done) and (marked.edited or not _contradict(marked, read)):
                if not is_done:
                    draft.see_again(marked, read, **self._better(draft, marked, read, fields))
                return True
            draft.follow(marked, seen_again=tuple(one for one in marked.seen_again if one != card.id))  # another card after all
            draft.state.hidden.pop(card.id, None)
            return False
        if not card.repeats or old and (old.is_copy or old.question == "possible_copy"):
            return False
        line = draft.state.items.get(card.repeats) or self._seen_on(draft, card.repeats)
        if (line is None or line.id == card.id or line.state not in ("reading", "needs_review", "ready") or line.leaving or line.id in busy
                or line.name != card.name or _contradict(line, read)):
            return False
        if (line if (line.laid_at or 0.0, line.order) > (read.laid_at or 0.0, read.order) else read).laid_clearly:
            return False
        draft.see_again(line, read, **self._better(draft, line, read, fields))
        return True

    @staticmethod
    def _asks_instead(draft: _Draft, line: ScanItem, old: Optional[ScanItem], card: CardSeen) -> bool:
        """Read in the other order than laid down: ``line`` was clearly laid down after ``card``, so it is the one that may be
        one more copy. It counts without a question if no other card lay between them."""
        if old is None or line.order <= old.order or not line.laid_clearly or line.state not in ("reading", "needs_review", "ready") or line.edited or line.is_copy:
            return False
        others = any(old.order < one.order < line.order and one.name not in (None, card.name) for one in draft.state.items.values())
        if others and line.state == "ready":
            draft.rule(line.id, "maybe_one_more")
            draft.follow_scanner(line, state="needs_review", question="possible_copy", copy_of=old.id, asked=True)
        return True

    def _better(self, draft: _Draft, line: ScanItem, read: ScanItem, fields: Dict[str, Any]) -> Dict[str, Any]:
        """What was open on the line, if it is read well now. Only a picture that surely shows the same card answers for it;
        any other may show a copy from another set, so what was read there is only suggested."""
        if (read.state != "ready" or line.state not in ("reading", "needs_review") or line.source != "camera" or line.edited or line.is_copy
                or line.question in ("possible_copy", "product")):
            return {}
        if self._was_only_moved(draft, line, read.id):
            return {**fields, "unseen": False, **self._slot_of(draft, line)}
        return self._suggested(line, [*(draft.state.hidden[name] for name in line.seen_again if name in draft.state.hidden and name != read.id), read])

    @staticmethod
    def _was_only_moved(draft: _Draft, line: ScanItem, item_id: str) -> bool:
        """The page followed the card of ``line`` to this placement. Every placement between them has to be such a move."""
        def when(name: str) -> Tuple[float, int]:
            return laid[name].at or 0.0, laid[name].order

        laid, name = draft.state.laid, item_id
        others = {*line.seen_again, *draft.state.joined, *draft.state.gone}  # they lead to the line, but nobody knows whether they are its card
        while name in laid and laid[name].began == "moved":
            name = max((one for one in laid if laid[one].device == laid[name].device and when(one) < when(name)), key=when, default="")
            if name and laid[name].item_id == line.id and name not in others:
                return True
        return False

    @staticmethod
    def _suggested(line: ScanItem, reads: Iterable[ScanItem]) -> Dict[str, Any]:
        """The printings that were read where perhaps the same card lay, in front of what the scanner thinks likely."""
        if {"printing", "rarity", "artwork"} <= set(line.certain):
            return {}
        found = {(one.set_code, one.rarity, one.image_id): LikelyPrinting(set_code=one.set_code, rarity=one.rarity, image_id=one.image_id, variant_id=one.variant_id, read=True)
                 for one in reads if one.state == "ready" and one.set_code and one.rarity and not _contradict(line, one)}
        likely = (*found.values(), *(one for one in line.likely if (one.set_code, one.rarity, one.image_id) not in found))
        return {"likely": likely} if likely != line.likely else {}

    @staticmethod
    def _slot_of(draft: _Draft, item: ScanItem) -> Dict[str, Any]:
        """Its slot. Cards that were laid down before it and are not read yet get theirs first: the binder is filled in that order."""
        if not item.slot_due:
            return {}
        for one in sorted(draft.state.items.values(), key=lambda one: one.order):
            if one.order < item.order and one.slot_due and one.state in ("reading", "needs_review"):
                draft.follow_scanner(one, slot_due=False, position=one.position or draft.position(one.storage, one.slot_shown))
        return {"slot_due": False, "position": item.position or draft.position(item.storage, item.slot_shown)}

    @staticmethod
    def _join_brief(draft: _Draft, item: ScanItem) -> None:
        """The edge of this card was in the picture for a moment before it was laid down, and the card below looked like one
        more. Nobody lays down two cards that fast."""
        if item.laid_at is None or item.card_id is None:
            return
        before = sorted((one for one in draft.state.items.values() if one.source == "camera" and one.device == item.device
                         and one.laid_at is not None and one.laid_at < item.laid_at), key=lambda one: (one.laid_at, one.order))[-2:]
        if len(before) < 2:
            return
        first, brief = before
        assert brief.laid_at is not None
        if (item.laid_at - brief.laid_at < ARRIVING and brief.state in ("reading", "needs_review") and not (brief.edited or brief.is_copy)
                and first.card_id == brief.card_id != item.card_id and brief.copy_of in (first.id, first.copy_of or first.id)):
            if first.state in ("reading", "needs_review", "ready") and not first.leaving and not _contradict(first, brief):
                draft.see_again(first, brief)

    def _item_followed(self, card: CardSeen) -> None:
        """The scanner worked a card out anew, without a picture: a person had said that it is one more copy. Comes from any
        thread, so it only waits for the worker here."""
        with self.lock:
            since = len(self._corrections)
            self._errand(lambda: self._take_in(self._corrected(card, since)))

    def _take_in(self, card: CardSeen) -> None:
        with self.lock:
            busy = set(self.being_saved())
            with self.change(by_person=False) as draft:
                card = self._under_own_name(draft, card)
                # This ends no reading: pictures of the card may still come. What does is another card, an empty table or time.
                old = draft.state.items.get(card.id)
                kept = None if old or card.card_id is None else next((one for one in draft.state.captures.values() if one.problem and one.meta.get("item") == card.id), None)
                if self._put_card(draft, card, old is not None and old.state == "reading", busy, kept):
                    if kept:  # a picture without a card was read after all
                        reading = Reading(item_id=card.id, cards=(card,))
                        self._keep_pictures([card.id], _Result(kept, reading, *self._pictures_of(kept, reading, self.capture_picture(kept.id) or b"")))
                        draft.finish_capture(kept, reading)
                    self._settle_in(draft, [item.id for item in draft.state.items.values() if item.state == "reading"])

    def confirm_copies(self, item_ids: Sequence[str], seen: Optional[Mapping[str, int]] = None) -> List[ScanItem]:
        """A person says: each of these is one more copy, not the card before once more. That is all it says; what else is
        open is asked next, and the scanner goes on with the card."""
        with self.lock:
            items = self.open_items(item_ids, seen, late=True)
            other = [item.id for item in items if item.question != "possible_copy" or item.review_entry]
            if other:
                raise SessionError("no_question", "It is not asked whether this is one more copy.", current={"item_ids": other})
            with self.change(summary_of("One more copy of", items), undo="review") as draft:
                for item in items:
                    following = _next_question(item.certain)
                    state = "reading" if item.state == "reading" else "needs_review" if following else "ready"
                    draft.change(item, is_copy=True, copy_of=None, state=state, question=following or (None if state == "reading" else "possible_copy"), asked=True)
            for item in items:
                self._errand(lambda item_id=item.id: self._tell_copy(item_id))
            return [self.item(item.id) for item in items]

    def _tell_copy(self, item_id: str) -> None:
        """Runs on the worker. ``True``: the scanner is busy, and the card comes through ``_item_followed`` or with the next picture."""
        card = self.core.confirm_copy(item_id)
        if isinstance(card, CardSeen):
            self._take_in(card)

    def settle(self) -> None:
        """No better picture will come: what is still unclear becomes a question."""
        with self.change(by_person=False) as draft:
            self._settle_in(draft)

    def _settle_in(self, draft: _Draft, still_reading: Iterable[Optional[str]] = ()) -> None:
        """Every other card is as clear as it gets, unless a picture of it still waits to be read."""
        names = [capture.meta.get("item") or "" for capture in draft.state.captures.values() if capture.state == "waiting"]
        more = {*still_reading, *(draft.state.laid[name].item_id if name in draft.state.laid else name for name in names)}
        for item in list(draft.state.items.values()):
            if item.state == "reading" and item.id not in more:
                draft.rule(item.id, "settled")
                item = draft.follow_scanner(item, state="needs_review" if item.question else "ready", **self._slot_of(draft, item))
            if item.state == "needs_review" and not item.asked:
                draft.follow_scanner(item, asked=True)
        draft.move_slot_on()  # undoing the step gives the slot back
        # A card gets its undo entry once, when it is first ready or asked about.
        for item in list(draft.state.items.values()):
            old = self.state.items.get(item.id)
            if item is not old and item.source == "camera" and item.state in ("ready", "needs_review") and (old is None or old.state == "reading"):
                entry = self._undo_entry("scan", f"Scanned {summary_name(item)}", [item.id], self.state, draft.state, draft.now)
                draft.state.undo.append(entry.model_copy(update={"before": {item.id: None}, "by_scanner": True, "device": item.device}))

    # ------------------------------------------------------------------ what people do
    def item(self, item_id: str) -> ScanItem:
        item = self.state.items.get(item_id)
        if item is None:
            raise SessionError("not_found", "This card is not in the scan session.", status=404)
        return item

    def _refuse_if_being_saved(self, ids: Iterable[str]) -> None:
        busy = set(self.being_saved())
        if busy and not busy.isdisjoint(ids):
            raise SessionError("being_saved", "These cards are being saved right now. Try again in a moment.")

    def as_seen(self, item: ScanItem, seen: Optional[int]) -> ScanItem:
        """The card as a person saw it, if only the scanner changed it since. Then the person's answer is about that, and it
        counts more than what was read later."""
        shown = self._shown.get((item.id, seen)) if seen is not None and seen >= item.person_revision else None
        return shown.model_copy(update={"revision": item.revision}) if shown and item.state in ("reading", "needs_review", "ready") else item

    def open_items(self, item_ids: Sequence[str], seen: Optional[Mapping[str, int]] = None, *, late: bool = False) -> List[ScanItem]:
        """Cards that can still be changed; all of them, or an error. ``seen``: the revision a person looked at, by card.
        ``late``: a reading that came since is no reason to refuse."""
        items = [self.item(item_id) for item_id in dict.fromkeys(item_ids)]
        if late and seen:
            seen = {**seen, **{item.id: item.revision for item in items if self.as_seen(item, seen.get(item.id)) is not item}}
        if not items:
            raise SessionError("nothing_chosen", "No card was chosen.", status=422, field="item_ids")
        changed = [item for item in items if seen is not None and seen.get(item.id) != item.revision]
        if changed:
            named = "This card was" if len(items) == 1 else f"{len(changed)} of these cards were" if len(changed) > 1 else f"{summary_name(changed[0])} was"
            raise SessionError("item_changed", f"{named} changed meanwhile. Look again.",
                               current={"items": [{"id": item.id, "revision": item.revision} for item in changed]})
        for item in items:
            if item.state in ("saved", "removed"):
                raise SessionError(f"already_{item.state}", f"{summary_name(item)} is already {item.state}.", current={"id": item.id})
        return items

    @staticmethod
    def _edition_open(item: ScanItem) -> bool:
        """The one question about the edition of all cards here is also about this one."""
        return (item.state in ("needs_review", "reading") and not item.from_import and item.review_entry is None
                and "edition" not in item.certain)

    def edition_said(self, first: bool) -> Dict[str, Dict[str, Any]]:
        """The edition was said for all cards: what that answers of the cards that wait already. A card whose picture does not
        support it keeps its question."""
        answered: Dict[str, Dict[str, Any]] = {}
        for item in self.state.items.values():
            if not self._edition_open(item) or not edition_fits(item.first_edition, item.looks_first, first):
                continue
            certain = tuple(part for part in PARTS if part in item.certain or part == "edition")
            fields: Dict[str, Any] = {"first_edition": first, "certain": certain, **({"for_all": (*item.for_all, "edition")} if item.first_edition is None else {})}
            following = _next_question(certain) if item.question == "edition" else item.question
            if following is None and item.state == "needs_review":
                fields.update(state="ready", edited=True)
            else:
                fields["question"] = following
            answered[item.id] = fields
        return answered

    def say_edition(self, draft: "_Draft", first: bool, answered: Mapping[str, Dict[str, Any]]) -> None:
        """Also for the cards that wait already (``answered``, from ``edition_said``) and for those that follow."""
        for item_id, fields in answered.items():
            draft.change(draft.state.items[item_id], **fields)
        same = draft.state.settings.same_for_all.model_copy(update={"first_edition": first, "mixed_editions": False})
        draft.set_settings(draft.state.settings.model_copy(update={"same_for_all": same}))

    def update_settings(self, changes: Dict[str, Any]) -> SessionSettings:
        """Settings for all cards. An edition said for all is a step that can be undone if it answered cards that waited."""
        first = (changes.get("same_for_all") or {}).get("first_edition")
        with self.lock:
            answered = self.edition_said(first) if first is not None else {}
            words = edition_words(first, len(answered)) if first is not None and answered else ""
            settings = self._update_settings(changes, answered, words)
            self.done_with(item_id for item_id, fields in answered.items() if fields.get("state") == "ready")
        if "second_look" in changes:
            self.second_look_switched(settings.second_look)
        return settings

    def _update_settings(self, changes: Dict[str, Any], answered: Dict[str, Dict[str, Any]], words: str) -> SessionSettings:
        with self.change(words, undo="scan" if answered else None) as draft:
            if answered:
                self.say_edition(draft, changes["same_for_all"]["first_edition"], answered)
            now = draft.state.settings.model_dump()
            if "collection" in changes:
                now.update(before_merge=None, by_itself=False, kept_for=None)
                self.renamed_from = None
            for name, value in changes.items():
                now[name] = {**now[name], **value} if isinstance(value, dict) else value
            same = changes.get("same_for_all") or {}
            if same.get("first_edition") is not None:
                now["same_for_all"]["mixed_editions"] = False
            elif same.get("mixed_editions") is None and "mixed_editions" in same:
                now["same_for_all"]["mixed_editions"] = False
            elif same.get("mixed_editions"):
                now["same_for_all"]["first_edition"] = None
            draft.set_settings(SessionSettings.model_validate(now))
            if draft.state.settings.paused:
                self._settle_in(draft)
            return draft.state.settings

    def edit(self, item_ids: Sequence[str], changes: Dict[str, Any], *, seen: Optional[Mapping[str, int]] = None, more_copies: int = 0) -> List[ScanItem]:
        """Change cards, all or none. What an unclear card is belongs to its question; only condition and place are free.
        ``more_copies``: so many more of each, in the same step."""
        with self.lock:
            items = self.open_items(item_ids, seen, late=len(item_ids) == 1 and not changes.keys() - {"condition", "storage", "position"})
            unclear = [item.id for item in items if item.state != "ready"]
            if unclear and (more_copies or changes.keys() - {"condition", "storage", "position"}):
                raise SessionError("needs_review", f"{len(unclear)} of these cards still have an open question. Answer it first.",
                                   current={"item_ids": unclear})
            for item in items if changes.keys() & {"language", "set_code"} else ():
                self.refuse_contradiction(item, changes.get("card_id", item.card_id), changes.get("set_code", item.set_code), changes.get("language", item.language))
            asked = changes
            with self.change(summary_of("Changed", items), undo="scan") as draft:
                for item in items:
                    changes = _as_stored(item, asked)
                    chosen = {"corrected": chosen_now(item.corrected)} if not changes.keys().isdisjoint(NAMES) else {}
                    if changes.get("storage", item.storage) != item.storage:
                        chosen["storage_choice"] = draft.state.revision + 1
                    if any(getattr(item, name) != value for name, value in {**changes, **chosen}.items()):
                        draft.change(item, **changes, **chosen, **({"edited": True} if item.state == "ready" else {}),
                                     **({"derived": ()} if "language" in changes and "derived" not in changes else {}),
                                     **({"for_all": tuple(part for part in item.for_all if part != "edition")} if "first_edition" in changes else {}))
                copies = [(item.id, self._put_copy(draft, draft.state.items[item.id])) for item in items for _ in range(more_copies)]
            for source, new_id in copies:
                self._copy_pictures(source, new_id)
            self.done_with(item.id for item in items if item.state == "ready")
            return [self.item(item.id) for item in items]

    def remove(self, item_ids: Sequence[str], *, seen: Optional[Mapping[str, int]] = None, scope: Scope = "scan", again: bool = False) -> int:
        """``again``: these cards are taken once more, so what lies there is a new card for the scanner, also the same one."""
        with self.lock:
            items = self.open_items(item_ids, seen, late=len(item_ids) == 1)
            with self.change(summary_of("Discarded" if scope == "review" else "Removed", items), undo=scope) as draft:
                for item in items:
                    draft.change(item, state="removed", edited=True, taken_again=again)
            self.done_with((item.id for item in items), again)
            return len(items)

    def add_copy(self, item_id: str, seen_again: Optional[str] = None) -> ScanItem:
        """One more copy: a card of its own with its own id. ``seen_again``: which of the times that the card was seen again was
        that copy. It is counted once, however often it is said, and the line comes back if there is nothing to count."""
        with self.lock:
            item = self.item(item_id)
            if item.state in ("removed", "reading"):
                raise SessionError("already_removed" if item.state == "removed" else "still_reading", f"{summary_name(item)} is {item.state}.")
            if seen_again is not None and seen_again not in item.seen_again:
                return item
            with self.change(f"One more copy of {summary_name(item)}", undo="scan") as draft:
                new_id = self._put_copy(draft, item)
                if seen_again is not None:
                    draft.change(item, seen_again=tuple(name for name in item.seen_again if name != seen_again))
                    draft.state.gone.append(seen_again)
                    draft.state.hidden.pop(seen_again, None)
            self._copy_pictures(item.id, new_id)
            return self.item(new_id)

    @staticmethod
    def _put_copy(draft: _Draft, item: ScanItem) -> str:
        new_id = uuid.uuid4().hex
        keep = item.model_dump(exclude={"id", "order", "revision", "created_at", "changed_at", *OF_ONE_SAVE})
        draft.add(new_id, **{**keep, "state": "needs_review" if item.state == "needs_review" else "ready", "source": "copy", "quantity": 1, "seen_again": (),
                             "copy_of": item.id, "edited": True, "position": draft.next_position()})
        return new_id

    def _copy_pictures(self, item_id: str, new_id: str) -> None:
        for card in (False, True):
            try:
                with open(self.picture_path(item_id, card), "rb") as file:
                    write_private(self.picture_path(new_id, card), file.read())
            except OSError:
                pass

    def clear(self) -> Tuple[int, Optional[str]]:
        """Empty the list of ready and saved cards. Returns the number of unsaved cards and the undo step. Open questions stay in Review, and pictures that were not read stay too:
        those that waited for the accurate reader are listed as not read, so that their cards do not turn up in the next list."""
        with self.lock:
            self.settle()
            self._mine.step_id = None
            leaving = [item for item in self.state.items.values() if item.state in ("ready", "saved") and not item.leaving]
            ready = sum(item.quantity for item in leaving if item.state == "ready")
            with self.change(f"Cleared {ready} scanned cards", undo="scan") as draft:
                for item in leaving:
                    if item.pictures_due:
                        draft.change(item, leaving=True)
                    else:
                        draft.drop(item.id)
                for kept in [one for one in draft.state.captures.values() if one.id in self._for_better and one.id != self._reading]:
                    draft.put_capture(kept.model_copy(update={"state": "unread"}))
                self._for_better.clear()
                slot = draft.state.settings.auto_slot.model_copy(update={"page": 1, "slot": 1})
                draft.set_settings(draft.state.settings.model_copy(update={"auto_slot": slot, "same_for_all": SameForAll(), "not_from": []}))
            self._errand(self.core.clear)
            return ready, self._mine.step_id

    def delete_all(self) -> Tuple[int, Optional[str]]:
        """Every line goes, whatever is open about it, and the pictures that wait. Returns the number of cards and the one undo
        step that brings all of it back. Saved cards stay in the collection, and cards that are being saved right now in the list."""
        with self.lock:
            self.settle()
            self._mine.step_id = None
            busy = set(self.being_saved())
            items = [item for item in self.state.items.values() if item.state != "removed" and not item.leaving and item.id not in busy]
            count = sum(item.quantity for item in items if item.state != "saved" or item.filed)
            aside = list(self.state.captures.values())
            with self.change(f"Deleted {count} scanned cards", undo="scan") as draft:
                for capture in aside:
                    draft.set_aside(capture, Reading(accepted=False, reason="discarded"))
                for item in items:
                    if item.state != "saved":
                        draft.change(item, state="removed", edited=True, taken_again=True)
                        continue
                    if item.filed:
                        draft.cleared.add(item.id)
                    if item.pictures_due:
                        draft.change(item, leaving=True)
                    else:
                        draft.drop(item.id)
                if draft.state.last_seen and any(item.id == draft.state.last_seen.item_id for item in items if item.state == "saved"):
                    draft.state.last_seen = None  # its line is gone, so nothing else says that it is a new card then
                if items or aside:
                    slot = draft.state.settings.auto_slot.model_copy(update={"page": 1, "slot": 1})
                    draft.set_settings(draft.state.settings.model_copy(update={"auto_slot": slot, "same_for_all": SameForAll(), "not_from": []}))
            # The scanner still knows them, so a later picture of one brings nothing back. Laid down once more, each is a new card.
            self.done_with((item.id for item in items), again=True)
        for capture in aside:
            self.was_read(capture.id, None, "discarded")
            live.publish("scan", "capture.done", {"capture_id": capture.id, "accepted": True, "reason": None, "item_id": None, "more": False, "after": 0.0, "lamp": False})
        return count, self._mine.step_id

    def _errand(self, work: Callable[[], None]) -> None:
        self._errands.append(work)
        self._wake.notify_all()
        self._ensure_worker()

    def done_with(self, item_ids: Iterable[str], again: bool = False) -> None:
        """A person decided about these cards; the scanner need not follow them any more."""
        with self.lock:
            for item_id in item_ids:
                item = self.state.items.get(item_id)
                chosen = item.card_id if item and item.edited and item.state == "ready" and not again else None
                self._errand(lambda item_id=item_id, chosen=chosen: self.core.done_with(item_id, again, chosen))

    # ------------------------------------------------------------------ undo
    def undo_list(self, scope: Optional[Scope] = None, limit: int = 20, device: Optional[str] = None) -> List[Dict[str, Any]]:
        """Latest first. ``device``: only what this one did; then ``limit`` counts for each page, so that many scans do not
        push out what was answered."""
        with self.lock:
            entries: List[UndoEntry] = []
            for entry in reversed(self.state.undo):
                if entry.operation_id and self.is_undone(entry.operation_id):
                    continue
                same_kind = sum(device is None or other.scope == entry.scope for other in entries)
                if scope in (None, entry.scope) and device in (None, entry.device) and same_kind < limit:
                    entries.append(entry)
            return [{"id": e.id, "at": e.at, "scope": e.scope, "summary": e.summary, "operation_id": e.operation_id, "possible": not why, "reason": why}
                    for e in entries for why in [self._why_not(e)]]

    @contextmanager
    def one_step(self) -> Iterator[None]:
        """What is done inside, by this thread, is one thing a person did: :meth:`undo_id` then names its step, or nothing.
        "Undo" in a message names it, so that never an earlier step or a card scanned meanwhile is taken back instead."""
        self._mine.step_id, self._mine.inside = None, True
        try:
            yield
        finally:
            self._mine.inside = False

    def refuse_contradiction(self, item: ScanItem, card_id: Optional[int], set_code: Optional[str], language: Optional[str]) -> None:
        """A set code and a language that exclude each other are never taken, whoever says so."""
        excluded = self.core.contradiction(card_id, set_code, language)
        if excluded:
            raise SessionError("contradiction", excluded, status=422, field="language",
                               current={"item_id": item.id, "set_code": set_code, "language": language, "code_language": language_of_code(set_code or "")})

    def made_now(self) -> Optional[str]:
        return self._mine.step_id

    def undo_id(self, item_id: Optional[str] = None) -> Optional[str]:
        """The latest step, or the latest one that changed this card. While a person changes something: that step."""
        if item_id is not None and getattr(self._mine, "inside", False):
            return self._mine.step_id
        return next((e.id for e in reversed(self.state.undo) if item_id is None or item_id in e.after), None)

    def _filing(self, state: SessionState, item: ScanItem) -> Optional[UndoEntry]:
        """The step that put this card to its product, if nothing was done to it in the collection since."""
        for entry in reversed(state.undo):
            if item.id in entry.about and not self.is_undone(entry.operation_id or ""):
                return None
            if item.id in entry.saved_from and entry.operation_id == item.operation_id:
                return entry
        return None

    def _why_not(self, entry: UndoEntry, state: Optional[SessionState] = None) -> str:
        state = state or self.state
        if entry.final:
            return entry.final
        for item_id, revision in entry.after.items():
            if _only_line(entry, item_id):
                continue
            item = state.items.get(item_id)
            cleared = item is None and not any(i == item_id and r is None for e in state.undo for i, r in e.after.items())
            if item is not None and item.state == "saved" and item.filed:  # it went there by itself, and comes back the same way
                filing = self._filing(state, item)
                if filing is None:
                    return "The card was changed in the collection since. Undo that first."
                item = filing.saved_from[item_id]
            if cleared or (item is not None and item.state == "saved"):
                return "The card was saved to the collection. Undo the saving first."
            if (item.revision if item else None) != revision:
                return "The card was changed since. Undo the later change first."
        return ""

    def undo(self, entry_id: Optional[str] = None, scope: Optional[Scope] = None) -> Dict[str, Any]:
        """Take back one change, whichever page made it; without an id the latest one of ``scope``. Cards that went to an
        opened product by themselves meanwhile are taken out of the collection with it."""
        with self.lock:
            entry = self._can_undo(entry_id, scope)
            filed = [item for item in map(self.state.items.get, entry.after) if item is not None and item.state == "saved" and not _only_line(entry, item.id)]
            if not filed:
                with self.change(f"Undid: {entry.summary}") as draft:
                    self._undo_in(draft, entry)
        if filed:
            self.take_back(filed, entry.id)  # without the lock: the collection is locked first
            with self.lock:
                if any(e.id == entry.id for e in self.state.undo):  # somebody answered in the middle of it
                    raise SessionError("cannot_undo", "The cards are out of the collection again, but were changed meanwhile. Look at them in Review.")
        self.done_with(entry.before)
        self._ensure_worker()
        return {"id": entry.id, "scope": entry.scope, "summary": entry.summary, "item_ids": list(entry.before)}

    def _can_undo(self, entry_id: Optional[str], scope: Optional[Scope]) -> UndoEntry:
        entry = next((e for e in reversed(self.state.undo) if (e.id == entry_id if entry_id else scope in (None, e.scope))), None)
        if entry is None:
            raise SessionError("nothing_to_undo", "There is nothing to undo.", status=404)
        if entry.operation_id:
            raise SessionError("is_a_save", "The latest step is a save. Undo it with its operation_id.", current={"operation_id": entry.operation_id})
        why = self._why_not(entry)
        if why:
            raise SessionError("cannot_undo", why)
        return entry

    @staticmethod
    def _undo_in(draft: _Draft, entry: UndoEntry) -> None:
        draft.state.undo = [e for e in draft.state.undo if e.id != entry.id]
        for item_id, before in entry.before.items():
            now = draft.state.items.get(item_id)
            if _only_line(entry, item_id):
                assert before is not None
                if now is None:  # its picture is stored by now
                    draft.bring_back(before.model_copy(update={"pictures_due": False}))
                elif now.leaving:
                    draft.change(now, leaving=False)
            elif before is not None:
                draft.bring_back(before)
            elif now is not None and (entry.captures or now.source == "copy"):  # its picture waits again, or it never was a card
                draft.never_there(item_id)
                draft.drop(item_id)
            elif now is not None:
                draft.never_there(item_id)
                draft.change(now, state="removed", edited=True)
        for capture in entry.captures:
            draft.put_capture(capture)
            draft.state.results.pop(capture.id, None)
        for name, step in (("auto_slot", entry.slot), ("same_for_all", entry.same)):
            if step and step[0] != step[1] and getattr(draft.state.settings, name) == step[1]:
                draft.set_settings(draft.state.settings.model_copy(update={name: step[0]}))

    def taken_back(self, item_id: str, operation_id: str, step: Optional[str]) -> None:
        """The card that ``operation_id`` had filed is out of the collection, because ``step`` is undone. With the last card
        that is done here too, so a crash leaves nothing in between. Can be called again."""
        with self.change(by_person=False) as draft:
            now = draft.state.items.get(item_id)
            filing = next((e for e in draft.state.undo if e.operation_id == operation_id and item_id in e.saved_from), None)
            if now is not None and now.state == "saved" and now.operation_id == operation_id and filing:
                self._unsave(draft, filing.saved_from[item_id], operation_id)
                self._ask_product(draft, draft.state.items[item_id], None)
                draft.state.undo = [e for e in draft.state.undo if e is not filing]
            entry = next((e for e in draft.state.undo if e.id == step), None)
            if entry and not self._why_not(entry, draft.state):
                self._undo_in(draft, entry)

    @staticmethod
    def _unsave(draft: _Draft, item: ScanItem, operation_id: str) -> None:
        saved_as = item.scan_of or operation_id
        draft.bring_back(item.model_copy(update={"scan_of": saved_as}))
        draft.hide_scans(saved_as, [item.id])
        draft.state.new_printings = [printing for printing in draft.state.new_printings if printing.operation_id != operation_id]

    # ------------------------------------------------------------------ saving (src/services/scan_saving.py)
    def ready(self) -> List[ScanItem]:
        return [item for item in self.state.items.values() if item.state == "ready"]

    def is_saved(self, item_id: str) -> bool:
        item = self.state.items.get(item_id)
        return item.state == "saved" if item else item_id in self.state.cleared

    def mark_saved(self, item_ids: Sequence[str], operation_id: str, collection: str, device: Optional[str] = None, *,
                   filed: bool = False) -> List[ScanItem]:
        """The collection has these cards. Can be called again for the same operation. Returns the cards marked now.
        ``filed``: this one went to an opened product by itself, and the list goes on."""
        with self.change(by_person=False) as draft:
            waiting = [item for i in item_ids for item in [draft.state.items.get(i)] if item and item.state not in ("saved",)]
            saved = [draft.change(item, state="saved", operation_id=operation_id, collection=collection, pictures_due=True, filed=filed) for item in waiting]
            for item in saved:
                if item.new_printing and item.card_id and item.set_code and item.rarity:
                    printing = NewPrinting(operation_id=operation_id, card_id=item.card_id, set_code=item.set_code, rarity=item.rarity, image_id=item.image_id)
                    if printing not in draft.state.new_printings:
                        draft.state.new_printings.append(printing)
            if saved and not filed and not any(item.state in ("ready", "reading") for item in draft.state.items.values()):
                draft.set_settings(draft.state.settings.model_copy(update={"same_for_all": SameForAll()}))
            if saved:
                scan = next((entry for entry in draft.state.undo if entry.by_scanner and set(entry.after) == {saved[0].id}), None) if filed else None
                if scan and not saved[0].asked and not saved[0].product:  # laid down and saved by itself: one step, and one undo
                    draft.state.undo = [entry for entry in draft.state.undo if entry is not scan]
                step = self._undo_entry("scan", summary_of("Scanned" if filed else "Saved", saved), (), self.state, draft.state, draft.now)
                step = step.model_copy(update={"device": device, "operation_id": operation_id, "saved_from": {item.id: item for item in waiting} if filed else {}})
                # What an answer sent into a product is no step of its own to the person: "Undo" means the answer.
                answer = next((entry for entry in reversed(draft.state.undo) if not entry.by_scanner and saved[0].id in entry.after), None) if filed else None
                # A page from before the update looks for the saving itself: its answers are steps of Review to it.
                if answer and answer.named:
                    draft.state.undo.insert(draft.state.undo.index(answer), step.model_copy(update={"scope": answer.scope, "device": answer.device}))
                else:
                    draft.state.undo.append(step)
        self.done_with(item.id for item in saved)
        self._ensure_worker()
        return saved

    # ------------------------------------------------------------------ opened products (src/services/scan_filing.py)
    @staticmethod
    def _ask_product(draft: _Draft, item: ScanItem, note: Optional[str]) -> None:
        draft.rule(item.id, "product")
        draft.follow(item, state="needs_review", question="product", product=None, product_pack=None, product_order=None,
                     product_note=note or None, asked=True, edited=True)

    def ask_product(self, item: ScanItem, note: str = "") -> None:
        """More than one opened product fits this card, or something speaks against the only one."""
        with self.change(by_person=False) as draft:
            now = draft.state.items.get(item.id)
            if now is not None and now.revision == item.revision and now.state == "ready":
                self._ask_product(draft, now, note)

    def say_product(self, seen: Mapping[str, int], product: str, pack: Optional[int], order: Optional[str]) -> None:
        with self.lock:
            items = self.open_items(list(seen), seen, late=True)
            unclear = [item.id for item in items if item.state != "ready" and item.question != "product"]
            if unclear:
                raise SessionError("needs_review", f"{len(unclear)} of these cards still have an open question. Answer it first.", current={"item_ids": unclear})
            with self.change(summary_of("Answered for", items), undo="review" if any(item.state != "ready" for item in items) else "scan") as draft:
                for item in items:
                    draft.change(item, state="ready", product=None if order else product, product_pack=pack, product_order=order, product_note=None,
                                 edited=True)
            self.done_with(item.id for item in items)

    def note_operation(self, summary: str, operation_id: str, item_ids: Sequence[str]) -> None:
        """Something was done to cards that are saved already. It is the last thing this device did, so Undo offers it."""
        with self.change(by_person=False) as draft:
            if not any(entry.operation_id == operation_id for entry in draft.state.undo):
                draft.touched = True
                draft.state.undo.append(self._undo_entry(acting_page.get() or "scan", summary, (), self.state, draft.state, draft.now).model_copy(update={"operation_id": operation_id, "about": list(item_ids)}))

    def follow_operation(self, item_ids: Sequence[str], fields: Dict[str, Any], undoes: Optional[str], stay: Sequence[Sequence[Any]] = ()) -> None:
        """A saved card was corrected or taken out, or that was undone. Can be called again. ``stay``: the printings that the
        collection got back under an old name."""
        with self.change(by_person=False) as draft:
            for item in filter(None, map(draft.state.items.get, item_ids)):
                line = item.model_dump(mode="json")
                if stay and line_stays(line, stay):
                    before = ScanItem.model_validate(line)
                    item = draft.change(item, **{name: getattr(before, name) for name in (*NAMES, "corrected") if name in ScanItem.model_fields})
                if any(getattr(item, name) != value for name, value in fields.items()):
                    draft.change(item, **fields)
            if undoes and any(entry.operation_id == undoes for entry in draft.state.undo):
                draft.touched = True
                draft.state.undo = [entry for entry in draft.state.undo if entry.operation_id != undoes]

    def pictures_due(self) -> List[ScanItem]:
        """Saved cards whose pictures still have to be stored. They stay in the session until then, also after a crash."""
        return [item for item in self.state.items.values() if item.pictures_due and item.state == "saved"]

    def pictures_stored(self, stored: Dict[str, PictureKept], items: Sequence[ScanItem]) -> None:
        """What became of the pictures of ``items``. Where the save was undone meanwhile, they are to be hidden."""
        with self.change(by_person=False) as draft:
            for item in items:
                now = draft.state.items.get(item.id)
                if now and now.state == "saved" and now.operation_id == item.operation_id:
                    kept = stored[item.id]
                    if kept.again:  # still due; written down once, not at every try
                        if now.picture_problem != kept.problem:
                            draft.change(now, picture_problem=kept.problem)
                        continue
                    now = draft.change(now, pictures_due=False, picture_problem=kept.problem, picture_note=kept.note, leaving=False)
                    if item.leaving and not now.picture_problem:
                        draft.drop(item.id)
                elif item.saved_as:
                    draft.hide_scans(item.saved_as, [item.id])

    def printing_added(self, printing: NewPrinting) -> None:
        with self.change(by_person=False) as draft:
            draft.touched = printing in draft.state.new_printings
            draft.state.new_printings = [other for other in draft.state.new_printings if other != printing]

    def scans_hidden(self, operation_id: str) -> None:
        with self.change(by_person=False) as draft:
            draft.touched = draft.state.hide_scans.pop(operation_id, None) is not None

    def mark_unsaved(self, items: Sequence[ScanItem], operation_id: str, *, filed: bool = False) -> None:
        """The saving ``operation_id`` was undone: its cards wait in the list again. ``filed``: it was saved by itself. If nobody had
        decided about it, it is gone with its saving; otherwise the question from which product it is stands again."""
        with self.change(by_person=False) as draft:
            for item in items:
                now = draft.state.items.get(item.id)
                if now is None or (now.state == "saved" and now.operation_id == operation_id):
                    if now is not None:  # it knows the other lines, too (``told_apart``)
                        item = item.model_copy(update={"corrected": {**item.corrected, **{by: mark for by, mark in now.corrected.items() if by in item.corrected}}})
                    self._unsave(draft, item, operation_id)
                    if filed and (item.asked or item.product):
                        self._ask_product(draft, draft.state.items[item.id], None)
                    elif filed:
                        draft.follow_scanner(draft.state.items[item.id], state="removed")
            draft.state.new_printings = [printing for printing in draft.state.new_printings if printing.operation_id != operation_id]
            step = next((entry for entry in draft.state.undo if entry.operation_id == operation_id), None)
            draft.state.undo = [entry for entry in draft.state.undo if entry is not step]
            if step and step.same and draft.state.settings.same_for_all == step.same[1]:  # what was said about these cards counts again
                draft.set_settings(draft.state.settings.model_copy(update={"same_for_all": step.same[0]}))
        self._ensure_worker()

    # ------------------------------------------------------------------ what the older pages left
    def take_over(self, leave: bool = False) -> None:
        """Cards of the older scan page and its open questions, each exactly once. Their files are not changed.
        ``leave``: a person says that they are not wanted here."""
        with self.change(by_person=False) as draft:
            items = dict(draft.state.items)
            self._take_over_scans(draft)
            self._take_over_queue(draft)
            if leave:
                draft.state.items = items
            if draft.state.older_held:
                draft.touched, draft.state.older_held = True, False

    @property
    def asks_about_older(self) -> bool:
        """The session was damaged, so nobody knows which cards of the older pages are saved already."""
        return self._takes_over and self.state.older_held

    def _take_over_scans(self, draft: _Draft) -> None:
        try:
            with open(self.old_scans, "rb") as file:
                body = file.read()
            digest = hashlib.sha256(body).hexdigest()[:12]
            if any(mark.startswith("scans:") for mark in draft.state.taken_over):
                if f"scans:{digest}" not in draft.state.taken_over:  # some may be here already; taking them again could double them
                    self.notice = "The older scan page has cards that were not taken over. They are still in its list (scans_temp.json)."
                return
            rows = self._old_rows(json.loads(body))
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            logger.error("The scans of the older page cannot be read (%s)", type(error).__name__)
            self.notice = "The cards of the older scan page (scans_temp.json) could not be read. The file was not changed."
            return
        for place, (quantity, fields) in enumerate(rows):
            complete = bool(fields["card_id"] and fields["set_code"] and concrete_rarity(fields["rarity"]))
            excluded = self.core.contradiction(fields["card_id"], fields["set_code"], fields["language"]) if complete else None
            state = dict(state="needs_review", question="language", asked=True, note=excluded,
                         certain=tuple(part for part in PARTS if part != "language")) if excluded else dict(
                state="ready" if complete else "needs_review", question=None if complete else "printing", asked=not complete,
                certain=PARTS if complete else ("card",))
            for copy in range(quantity):
                draft.add(f"older-{digest}-{place}-{copy}", source="older_session", edited=True, **state, **fields)
        draft.touched = True
        draft.state.taken_over.append(f"scans:{digest}")

    @staticmethod
    def _old_rows(content: Any) -> List[Tuple[int, Dict[str, Any]]]:
        if isinstance(content, list):  # the oldest form: one row per card
            return [(1, dict(card_id=row["card_id"], name=row.get("name"), set_code=row.get("set_code"), rarity=row.get("rarity"),
                             image_id=row.get("image_id"), variant_id=row.get("variant_id"), language=row.get("language") or "EN",
                             first_edition=bool(row.get("first_edition")))) for row in content if row.get("card_id")]
        return [(int(entry.get("quantity") or 1),
                 dict(card_id=card["card_id"], name=card.get("name"), set_code=variant.get("set_code"), rarity=variant.get("rarity"),
                      image_id=variant.get("image_id"), variant_id=variant.get("variant_id"), language=entry.get("language") or "EN",
                      first_edition=bool(entry.get("first_edition")), condition=entry.get("condition") or "Near Mint",
                      storage=entry.get("storage_location"), position=entry.get("storage_position")))
                for card in content.get("cards", ()) for variant in card.get("variants", ()) for entry in variant.get("entries", ())]

    def _take_over_queue(self, draft: _Draft) -> None:
        queue = self._old_queue()
        if queue is None:
            return
        ask = {"ambiguous_rarity": "rarity", "ambiguous_art": "artwork", "ambiguous_variant": "printing"}
        for entry in queue.list_items(status=None):
            # Answered, but the older page did not note that the card arrived: better asked again than lost.
            unsure = bool(entry.status == "resolved" and entry.source == "scan" and entry.resolution and not entry.resolution.committed)
            mark = f"review:{entry.id}"
            if mark in draft.state.taken_over or not (entry.status in ("pending", "skipped") or unsure):
                continue
            seen = entry.field_confidences if entry.source == "scan" else {"language": 1, "edition": 1}
            draft.add(f"review-{entry.id}", source="review_queue", state="needs_review", asked=True,
                      edited=True, question=ask.get(entry.reason, "card"), card_id=entry.card_id, name=entry.name, set_code=entry.set_code,
                      note="This was answered before, but it is not certain that the card was added." if unsure else entry.reason_detail,
                      rarities=tuple(entry.rarity_candidates), condition=entry.condition, storage=entry.storage_location,
                      quantity=entry.quantity, review_entry=entry.id, from_import=entry.source == "import",
                      language=entry.language if seen.get("language") and entry.language != "Unknown" else None,
                      first_edition=entry.first_edition if seen.get("edition") else None, created_at=_iso(entry.created_at))
            draft.state.taken_over.append(mark)
