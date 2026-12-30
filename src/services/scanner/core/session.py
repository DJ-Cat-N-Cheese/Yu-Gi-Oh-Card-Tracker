"""One scanning session: pictures in, events out. No UI, no files, no global state.

    session = ScanSession(catalog, reader, images_dir="data/images")
    for event in session.add_frame(gray_or_bgr, FrameMeta("capture-1")):
        ...

``add_frame`` works on the calling thread (about half a second), so call it from
a worker. A card is reported as soon as it is named and the same item is then
updated; an unclear card never blocks the next one.

What was put down is one item, with evidence of its own. Nothing is merged or
dropped on a guess: a card that may be the same one again becomes an item in
review whose ``repeats`` names the other one.
"""
import logging
import uuid
from collections import OrderedDict
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable, Collection, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from src.core.utils import normalize_card_name

from .align import Picture, Placement, place_by_name, place_by_text
from .catalog import Card, CoreCatalog, NameMatch, Printing, code_language, fold, nearest, says_spanish, spanish_form
from .crop import Suggestion, suggest
from .helper import Answer, Question
from .light import BLUR, Light, measure
from . import portrait
from .portrait import CardPicture
from .rarity import by_likelihood
from .readers import Line, TextReader, choose_reader, read_with_each
from .second import SecondLook, Waiting
from .small_print import GlyphNet, PrintEvidence, PrintLook, code_area, code_cut, edition_cuts, lower_card, whole_picture

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FrameMeta:
    capture_id: str
    sequence: int = 0                   # several pictures of one tap on the shutter share the capture_id
    rotation: int = 0                   # clockwise degrees that make the picture upright
    device: Optional[str] = None        # random name the page makes up when it loads; ``placement`` counts within it
    placement: Optional[str] = None     # the device's own counter; changes when a card was put down
    covered: Optional[float] = None     # largest share of the card area hidden since the last placement
    force: bool = False                 # the user says: this is one more copy
    at: Optional[float] = None          # device clock in seconds; tells a card still arriving from the next one
    item: Optional[str] = None          # the id the app gave this placement already; a new card gets it if it is free
    began: Optional[str] = None         # how this placement began, if the device is sure: "moved" is the same card as
    #                                     before, only pushed or covered for a moment, "laid" is one more card
    watched: bool = False               # the device saw the card all the time and it did not change
    card: bool = False                  # the device sees that a card lies there, whether it can be read or not


@dataclass(frozen=True)
class Known:
    """A card reported before a restart of the server. See ``ScanSession.remember``."""
    item_id: str
    card_id: int
    device: Optional[str] = None
    placement: Optional[str] = None


@dataclass(frozen=True)
class Value:
    """A field with how sure it is: ``certain``, ``suggested`` or ``unknown``.

    ``options`` are for a person to choose from. For the edition, ``(True,)`` means that the word "Edition" was seen
    but not a readable "1st", and ``(False,)`` that another line was read, such as "Limited Edition". Empty: nothing was seen,
    which is no contradiction and no proof either. A choice for the whole session may complete only the first.
    """
    value: Any = None
    state: str = "unknown"
    options: Tuple[Any, ...] = ()


@dataclass(frozen=True)
class Proposal:
    """What the pictures say about every field, so that one tap can confirm the whole card. Never saved unasked.

    A field that nothing was read of is ``None``: a guess must not look like an answer. What a person may choose from
    is in the ``options`` of the item.
    """
    set_code: Optional[str]             # None: nothing of any code was read. Then rarity and language are, too.
    rarity: Optional[str]               # None: several are possible
    language: Optional[str]
    first_edition: Optional[bool]       # None: nothing is known, a person must say it
    card_id: Optional[int]
    image_id: Optional[int]             # None, like the variant: several artworks are possible
    variant_id: Optional[str]
    exists: bool                        # the catalogue has this printing
    complete: bool                      # every field has evidence of its own: can be confirmed as it is


@dataclass(frozen=True)
class Item:
    id: str
    state: str                          # reading, needs_review, ready
    reason: Optional[str]               # why it needs review; None when ready
    card_id: Optional[int]
    name: Optional[str]
    image_id: Optional[int]
    set_code: Value
    rarity: Value
    language: Value
    first_edition: Value
    variant_id: Optional[str]
    read_code: Optional[str]            # a clearly printed code the catalogue does not have
    evidence: Tuple[str, ...]
    pictures: int
    repeats: Optional[str] = None       # maybe the same copy as this item again. Only a person can tell.
    open: Tuple[str, ...] = ()          # everything that is not certain; ``reason`` is the first of it
    proposal: Optional[Proposal] = None
    likely: Tuple[Suggestion, ...] = ()     # without a complete proposal: at most five printings, the best first


@dataclass(frozen=True)
class Event:
    """``frame``: picture used or skipped. ``item``: new or changed card."""
    type: str
    capture_id: str
    item: Optional[Item] = None
    item_id: Optional[str] = None
    accepted: bool = True
    reason: Optional[str] = None
    more: bool = False                  # another picture of the same card would help
    after: float = 0.                   # seconds to wait for it: the card is lying still and nothing changes fast
    light: Optional[Light] = None
    again: bool = False                 # something was put down here, and it was taken for the same copy as before.
    #                                     Offer "one more copy": two alike cannot be told apart in a picture.
    code_area: Optional[Tuple[float, float, float, float]] = None   # where its code is printed, as shares of the
    #                                     upright picture: send the picture that is sharpest there next

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(eq=False)
class _Placed:
    """Working state of one card that was put down."""
    id: str
    key: Optional[Tuple[Optional[str], str]]    # device and its placement
    earlier: Tuple[tuple, ...] = field(default=(), kw_only=True)  # placements of the same card, before a hand moved it
    laid: bool = field(default=False, kw_only=True)     # the device saw it being put on what lay there
    below: Optional[str] = field(default=None, kw_only=True)    # the item that lay there then
    forced: Optional[tuple] = None      # capture with which the user added this copy
    repeats: Optional[str] = None
    asked: Optional[str] = None         # whom it asked about when a person answered. Kept, see ``_leads_to``.
    closed: bool = False                # a person saved, corrected or removed it
    away: bool = False                  # a person takes this card once more: it lies on no table and is not asked about
    card: Optional[Card] = None
    language: str = "EN"
    language_read: bool = False         # the effect text was matched in this language
    spanish: bool = False               # a word of Spanish print was read on the straightened card
    certain: bool = False               # name confirmed by artwork or by a printed code
    evidence: Optional[PrintEvidence] = None
    where: Optional[Placement] = None
    thumbnail: Optional[np.ndarray] = None
    picture: Optional[CardPicture] = None
    since: Optional[float] = None
    pictures: int = 0
    sharp_pictures: int = 0
    unread: bool = False                # a picture of it could not be read, and none since
    shown: Optional[Item] = None
    other: Optional[PrintEvidence] = None       # of the newest pictures, in which another code was read
    second: Optional["_Placed"] = None  # the same card as the second reader saw it, with evidence of its own
    unnamed: bool = False               # known from before a restart, but not which card it is
    guessed: bool = False               # only the helper read its name: shown to be confirmed, and any other reading counts more

    @property
    def done(self) -> bool:
        return self.closed or self.shown is not None and self.shown.reason in (None, "same_card")

    def unname(self) -> None:
        self.card = self.evidence = self.where = self.other = self.second = self.repeats = self.shown = self.picture = None
        self.certain = self.language_read = self.guessed = self.spanish = False


def _spanish_print(seen) -> bool:
    return says_spanish(line.text for line in seen.lower)


@dataclass(frozen=True)
class _Seen:
    """All that was read in one picture. Collected first, so a reader that fails has changed nothing."""
    gray: np.ndarray
    lines: Sequence[Line]
    match: Optional[NameMatch]
    where: Optional[Placement]
    place: Optional[np.ndarray]         # card -> picture, from the artwork or else from printed lines
    lower: Sequence[Line]
    light: Light
    picture: Optional[Picture] = None   # with what was worked out of it already, for a second try with a name


@dataclass(frozen=True)
class _Unread:
    """A picture of a card without a name, while the helper is asked about it."""
    seen: _Seen
    image: np.ndarray
    meta: FrameMeta
    table: Optional[_Placed]            # what lay there for the session then


class _Reading:
    """The second reader with a time limit of its own: the first one's belongs to another picture.

    One picture takes several readings. When the better reader comes back between them, the second one was closed, and
    asking it again would load it for nothing. So that is looked at before each reading, and once more after it, for a
    return at the very moment the reading began.
    """

    def __init__(self, reader, deadline: float, wanted):
        self._reader, self._deadline, self._wanted = reader, deadline, wanted

    def read(self, gray: np.ndarray) -> List[Line]:
        if self._wanted() is not self._reader:
            raise TimeoutError("the second reader is not needed any more")
        try:
            return self._reader.read(gray, self._deadline)
        finally:
            if self._wanted() is not self._reader:
                self._reader.close()


def _thumbnail(gray):
    height, width = gray.shape
    view = gray[int(height * .06):int(height * .84), int(width * .08):int(width * .92)]
    small = cv2.resize(view, (48, 64), interpolation=cv2.INTER_AREA).astype(np.float32)
    small -= cv2.GaussianBlur(small, (0, 0), 6)
    return small / max(1e-3, float(np.linalg.norm(small)))


def _stretch(gray):
    """A second look: lift the shadows and even out the contrast around a reflection."""
    lifted = cv2.LUT(gray, (255 * (np.arange(256) / 255.) ** .6).astype(np.uint8))
    return cv2.createCLAHE(4., (12, 8)).apply(lifted)


class ScanSession:
    ENOUGH_PICTURES, MOST_PICTURES = 6, 12     # sharp ones at full pace; all of them
    SLOW = 2.                           # seconds between further pictures of a card lying still
    # May be changed while it runs, within these bounds: they only decide how often a card is looked at, not what is
    # certain or which card is a new one.
    LIMITS = {"ENOUGH_PICTURES": (2, 12), "MOST_PICTURES": (4, 24), "SLOW": (.5, 10.)}
    KEEP = 12                           # newest cards that may still get pictures; of older ones the result is kept
    ANSWERS = 128
    CHOICES = 5                         # printings offered when the proposal is not complete
    DEVICES = 8                         # a page gets a new name whenever it is loaded
    MIN_LINES = 2                       # fewer lines and no name: hand, table or blur, not a card
    MANY_POINTS = 60        # of an artwork: enough for an uncertain name without a look at the others
    CLEARLY = 2.            # so many times the matching points of the next artwork
    IN_FRONT = .5           # share of an artwork that is seen: no other card lies on it
    NUDGED = .35
    SAME_VIEW = .8
    ARRIVING = 1.                       # seconds
    SHARPER = 1.15                      # than the picture the helper has already
    MOST_UNREAD = 6                     # pictures of about 8 MB kept until the helper answers

    def __init__(self, catalog: CoreCatalog, reader: TextReader, images_dir: str,
                 net: Optional[GlyphNet] = None, new_id: Callable[[], str] = lambda: uuid.uuid4().hex, reader_folder: str = ""):
        self.catalog, self.reader, self.images_dir, self.net = catalog, reader, images_dir, net
        self._new_id, self._reader_folder = new_id, reader_folder
        # Pictures of several devices may arrive in turns: each has a table of its own.
        self._device: Optional[str] = None      # the one whose picture is looked at now
        self._tables: "OrderedDict[Optional[str], _Placed]" = OrderedDict()     # what lies there
        self._doubts: Dict[Optional[str], int] = {}     # another card, named by one picture in the middle of a placement
        self._known: "OrderedDict[str, _Placed]" = OrderedDict()     # all of the scan session, by item
        self._touched: set = set()              # items changed since the last ``changes``
        self._cleared = False
        self._nudges = 0
        self._answered: "OrderedDict[tuple, List[Event]]" = OrderedDict()
        self._second = SecondLook(self._look_again, self._second_reader)
        self._helper = False                    # somebody answers questions about what stays open
        self._asked: "OrderedDict[str, float]" = OrderedDict()      # items with a question, and how sharp its picture was
        self._aside: Dict[Optional[str], str] = {}      # by device: the card on the table that was to be taken again
        self._questions: Dict[str, Question] = {}       # since the last ``take_questions``
        self._unread: "OrderedDict[str, _Unread]" = OrderedDict()   # the pictures of questions about cards without a name

    @property
    def _table(self) -> Optional[_Placed]:
        return self._tables.get(self._device)

    @_table.setter
    def _table(self, placed: _Placed) -> None:
        self._aside.pop(self._device, None)
        self._tables[self._device] = placed
        self._tables.move_to_end(self._device)
        while len(self._tables) > self.DEVICES:
            self._doubts.pop(self._tables.popitem(last=False)[0], None)

    # -- pictures ---------------------------------------------------------

    def add_frame(self, image: np.ndarray, meta: FrameMeta) -> List[Event]:
        """Repeating a (device, capture_id, sequence) gives the first answer again and changes nothing."""
        key = meta.device, meta.capture_id, meta.sequence
        if key in self._answered:
            return self._answered[key]
        self._device = meta.device
        image = self._upright(image, meta.rotation)
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        try:
            seen = self._look(gray, meta)
        except (OSError, EOFError) as error:
            logger.warning("Picture not read (%s)", type(error).__name__)
            return self.unread(meta)
        events = self._use(seen, image, meta)
        placed = self._known.get(events[0].item_id)
        if placed is not None and placed.card is not None:  # else a better reader may see more in the same picture later
            self._answered[key] = events
        self._ask_second(events[0], seen, image, meta)
        self._ask_helper(events[0], seen, image, meta)
        while len(self._answered) > self.ANSWERS:
            self._answered.popitem(last=False)
        return events

    def unread(self, meta: FrameMeta) -> List[Event]:
        """This picture could not be read. The card stays open and visible; the same capture may be sent again."""
        self._device = meta.device
        placed, table = self._find(meta), self._table
        if placed is None:
            here = table is not None and (
                table.forced == self._capture(meta) if meta.force
                else self._same_placement(table, meta) or meta.began == "moved" or meta.covered is not None and meta.covered < self.NUDGED)
            placed = table if here else self._start(meta, forced=self._capture(meta) if meta.force else None)
        self._touched.add(placed.id)
        events = [Event("frame", meta.capture_id, item_id=placed.id, accepted=False, reason="not_read",
                        more=not placed.done)]
        if not placed.done:
            placed.unread = True
            events += self._show(placed, meta, always=True)
        return events

    def read_picture(self, image: np.ndarray) -> Item:
        """One finished picture of one card, such as an uploaded photo. The card on the table is not touched.

        ``state`` is ``ready`` when name and printing are certain; otherwise ``name`` and ``reason`` say how far it
        came. Raises ``OSError`` when the text reader does not answer.
        """
        alone = ScanSession(self.catalog, self.reader, self.images_dir, self.net, lambda: "picture")
        image = self._upright(image, 0)
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        meta = FrameMeta("picture")
        alone._use(alone._look(gray, meta), image, meta)
        placed = alone._table or _Placed("picture", None, pictures=1)
        second = getattr(self.reader, "second", None)
        if second is not None and second.state == "ready" and not placed.done:      # loaded already, or not at all
            try:
                alone._take_second(placed, self._look_again(second, Waiting("", gray, image, meta, 0.), self.reader.deadline),
                                   image, meta)
            except (OSError, EOFError) as error:
                logger.warning("Second reading failed (%s)", type(error).__name__)
        return alone._item(placed)

    # -- a second reader --------------------------------------------------

    def _second_reader(self):
        return getattr(self.reader, "second", None)

    @property
    def waiting(self) -> bool:
        """Whether ``second_opinions`` will have something to tell."""
        return self._second.busy

    def _ask_second(self, event, seen, image, meta) -> None:
        """What only a weaker reader read and could not settle is read again in the background, if there is one for it."""
        placed = self._known.get(event.item_id) if event.accepted else None
        if (placed is None or placed.done or all(line.proof for line in seen.lines)
                or getattr(self.reader, "second", None) is None):
            return
        self._second.add(Waiting(placed.id, seen.gray, image, meta, seen.light.sharpness))

    def _look_again(self, reader, one, deadline=float("inf")) -> _Seen:
        """Runs in the thread of the second reader and touches nothing of this session."""
        alone = ScanSession(self.catalog, _Reading(reader, deadline, self._second_reader), self.images_dir)
        return alone._look(one.gray, one.meta)

    def second_opinions(self) -> List[Item]:
        """The items that changed by what the second reader saw since the last call."""
        items = []
        for one, seen in self._second.collect():
            placed = self._known.get(one.item_id)
            if placed is None or placed.done:           # saved, corrected or settled meanwhile
                continue
            before = placed.shown
            self._take_second(placed, seen, one.image, one.meta)
            if placed.shown != before:
                items.append(placed.shown)
        return items

    def _take_second(self, placed, seen, image, meta) -> None:
        """Its readings are never added to those of the first reader: one picture is one vote. They make evidence of
        their own, by the same rules, and the item shows whichever says more."""
        match = seen.match
        if match is not None:
            self._drop_guess(placed, match.card)
        if match is None or placed.other is not None or placed.card not in (None, match.card):
            return                                      # another name than before is no answer
        second = placed.second or _Placed(placed.id, placed.key, forced=placed.forced, asked=placed.asked, laid=placed.laid, below=placed.below)
        if second.card not in (None, match.card):
            return
        self._touched.add(placed.id)
        second.pictures += 1
        self._add_evidence(second, seen)
        placed.second = second
        if placed.picture is None:
            self._photograph(placed, seen, image, meta)
        placed.shown = self._item(placed)
        if placed.done and self._rank(self._judge(placed)) < self._rank(placed.shown):
            for name in ("card", "language", "language_read", "spanish", "certain", "evidence", "where", "repeats"):
                setattr(placed, name, getattr(second, name))
        if placed.done:
            placed.second = None
            placed.evidence.release()

    @staticmethod
    def _rank(item) -> int:
        if item.card_id is None:
            return 0
        return 3 if item.reason in (None, "same_card") else 2 if item.proposal and item.proposal.complete else 1

    def _item(self, placed) -> Item:
        """What the pictures say, by the first reader or, if that says more, by the second."""
        item, second = self._judge(placed), placed.second
        if second is None or second.card is None:
            return item
        other = self._judge(second)
        if self._rank(other) <= self._rank(item) or self._against(placed, second):
            return item
        placed.repeats = second.repeats
        return replace(other, pictures=item.pictures)

    @staticmethod
    def _against(placed, second) -> bool:
        """The first reader read another code, or another line than that of a first edition."""
        if placed.evidence is None:
            return False
        code = second.evidence.code()
        return code is not None and any(fold(read) != fold(code) for read in (*placed.evidence.free, *placed.evidence.reads)) \
            or placed.evidence.edition_hint() is False and bool(second.evidence.first_edition())

    # -- a helper ---------------------------------------------------------

    def use_helper(self, on: bool) -> None:
        self._helper = on
        if not on:
            self._asked.clear()
            self._questions.clear()
            self._unread.clear()

    def take_questions(self) -> List[Question]:
        questions, self._questions = [*self._questions.values()], {}
        return questions

    def _ask_helper(self, event, seen, image, meta) -> None:
        """Offer what this picture shows of an open code or edition, or all of it if nothing says which card it is. Of the
        pictures of a card only clearly sharper ones."""
        if not self._helper:
            return
        placed = self._known.get(event.item_id)
        if placed is None or placed.card is None or placed.guessed:
            self._ask_name(event, seen, image, meta)
            return
        if self._unread.get(placed.id) is not None:     # it was read after all
            self._ask_no_more(placed.id)
        self._ask_print(placed, event.accepted, seen, image)

    def _here(self, meta) -> Optional[_Placed]:
        """The card this picture says it is of."""
        table = self._table
        return table if table is not None and self._same_placement(table, meta) else self._find(meta)

    def _ask_name(self, event, seen, image, meta) -> None:
        placed = self._here(meta) if event.item_id is None else self._known.get(event.item_id) if event.accepted else None
        if placed is None:                              # too little was read even for that; the app may have an entry of it
            item_id = meta.item if event.item_id is None and meta.card and meta.began != "moved" else None
            if item_id is None or item_id in self._known:
                return
            if self._table is not None and self._table.guessed:     # another card lies there now, "moved" means that one
                del self._tables[self._device]
        elif placed.closed or placed.away or placed.card is not None and not placed.guessed:
            return
        else:
            item_id = placed.id
        if seen.match is not None or seen.light.sharpness < self.SHARPER * self._asked.get(item_id, 0.):
            return
        self._unread[item_id] = _Unread(seen, image, meta, self._table)
        while len(self._unread) > self.MOST_UNREAD:
            self._unread.popitem(last=False)
        self._questions[item_id] = Question(item_id, 0, whole=whole_picture(image))
        self._note_asked(item_id, seen)

    def _note_asked(self, item_id, seen) -> None:
        self._asked[item_id] = seen.light.sharpness
        while len(self._asked) > self.KEEP:
            self._asked.popitem(last=False)

    def _ask_print(self, placed, accepted, seen, image) -> None:
        parts = self._open_print(placed)
        if not parts:
            self._ask_no_more(placed.id)
            return
        if not accepted or seen.place is None or seen.match is None or seen.match.card is not placed.card \
                or seen.light.sharpness < self.SHARPER * self._asked.get(placed.id, 0.):
            return
        card = placed.card
        code = code_cut(image, seen.place, card.link, card.pendulum) if "set_code" in parts else None
        self._questions[placed.id] = Question(
            placed.id, card.ids[0], code, tuple(placed.evidence.spellings) if code else (),
            edition_cuts(image, seen.place, card.link, card.pendulum) if "edition" in parts else ())
        self._note_asked(placed.id, seen)

    def _ask_no_more(self, item_id: str) -> None:
        self._unread.pop(item_id, None)
        if self._asked.pop(item_id, None) is not None:
            self._questions[item_id] = Question(item_id, 0)

    @staticmethod
    def _open_print(placed) -> set:
        """What the helper may settle. Which card it is must be certain, and that no other copy came in between."""
        if placed.done or placed.shown is None or placed.evidence is None or not placed.certain or placed.other is not None:
            return set()
        return {"set_code", "edition"} & set(placed.shown.open)

    def take_help(self, answer: Answer) -> Optional[Item]:
        """The item, if the answer settled something that is still open. By the rules for all evidence, see ``help``."""
        if answer.name:
            return self._take_name(answer)
        placed = self._known.get(answer.item_id)
        if placed is None or not self._open_print(placed) or placed.card.ids[0] != answer.card_id:
            return None
        before = placed.shown
        self._touched.add(placed.id)
        placed.evidence.help(answer.code, answer.first_edition)
        placed.shown = self._item(placed)
        if placed.done:
            placed.evidence.release()
        if not self._open_print(placed):
            self._ask_no_more(placed.id)
        return placed.shown if placed.shown != before else None

    def _take_name(self, answer: Answer) -> Optional[Item]:
        """The name takes the place of the title that could not be read, by the usual rules: the artwork, or text and values of
        the usual reading, confirm the card, and so does its set code. Otherwise it is only shown, for a person to say yes."""
        waiting = list(self._unread)
        later = waiting[waiting.index(answer.item_id) + 1:] if answer.item_id in waiting else []
        unread, placed = self._unread.pop(answer.item_id, None), self._known.get(answer.item_id)
        if unread is None or placed is not None and (placed.done or placed.card is not None and not placed.guessed):
            return None                                 # settled meanwhile
        seen, meta = unread.seen, unread.meta
        self._device = meta.device
        seen = self._with_name(seen, answer.name)
        if seen is None:
            return None
        if placed is None:
            placed = self._known[answer.item_id] = _Placed(answer.item_id, self._key(meta), since=meta.at, pictures=1,
                                                           thumbnail=_thumbnail(seen.gray), laid=meta.began == "laid")
            # Only if nothing was put down since, not even a card that could not be read either.
            if self._table is unread.table and not any(self._unread[one].meta.device == meta.device for one in later):
                self._table = placed
        before = placed.shown
        self._touched.add(placed.id)
        placed.unname()
        # Without the network: it would hold up the next picture, and the helper is asked about the code anyway.
        self._add_evidence(placed, seen, self._print_look(self._new_evidence(seen.match.card, seen.match.card.spellings(), False), seen))
        code = (answer.code or "").strip().upper()
        fits = nearest(code, placed.card.spellings()) is not None
        # A code that is printed on another card speaks against the name, whatever else fits.
        placed.certain = (placed.certain or fits) and not self.catalog.is_on_another(code, placed.card)
        placed.guessed = not placed.certain
        self._photograph(placed, seen, unread.image, meta)
        placed.shown = self._item(placed)
        self._asked.pop(placed.id, None)
        if placed.done:
            placed.evidence.release()
        elif placed.certain:
            self._ask_print(placed, True, seen, unread.image)
        return placed.shown if placed.shown != before else None

    def _with_name(self, seen: _Seen, name: str) -> Optional[_Seen]:
        """The same picture, with this name read where a title stands. ``None``: it still says nothing about the card."""
        if len(normalize_card_name(name)) < 4:
            return None
        lines, picture = [Line(name, 1., (0., -1e4) * 4, proof=False), *seen.lines], seen.picture or Picture(seen.gray)
        matches = self._identify(lines)
        match, where = self._name(picture, lines, matches)
        if match is None:
            match, where = self._by_shortlist(picture, lines, matches)
        if match is None:
            return None
        place = where.matrix if where is not None else place_by_text(seen.lines)
        if place is None:
            place = place_by_name(seen.lines, match.card.names, match.card.text_starts)
        return replace(seen, match=match, where=where, place=place)

    @staticmethod
    def _drop_guess(placed: Optional[_Placed], card: Card) -> None:
        """The usual reading names a card: what the helper alone had read counts no more."""
        if placed is not None and placed.guessed:
            if placed.card is not card:
                placed.unname()
            placed.guessed = False

    def clear(self) -> None:
        """Forget all cards seen, for example when the collection changes."""
        self._tables.clear()
        self._aside.clear()
        self._doubts.clear()
        self._known.clear()
        self._touched.clear()
        self._second.clear()
        self._questions = {item_id: Question(item_id, 0) for item_id in self._asked}
        self._asked.clear()
        self._unread.clear()
        self._cleared = True

    def forget(self, item_id: str, again: bool = False, card_id: Optional[int] = None) -> None:
        """The user corrected, saved or removed this item: later pictures must not change it.

        The card may still lie there. It stays known, so it is not reported as a new one. ``again``: it is to be taken once
        more, so with the next placement it is a new one, wherever it lies.
        """
        placed = self._known.get(item_id)
        self._ask_no_more(item_id)
        if placed is not None:
            self._touched.add(item_id)
            placed.asked, placed.repeats = placed.repeats or placed.asked, None
            # After a person settled a guess, another name with matching artwork means another card,
            # even if the camera thought the first one was only moved. Compare with the person's choice.
            if placed.guessed:
                chosen = self.catalog.by_id.get(card_id) if card_id is not None else None
                if chosen is not None and chosen is not placed.card:
                    placed.unname()
                    placed.card = chosen
                placed.guessed = False
            placed.closed, placed.picture, placed.second = True, None, None
            self._second.forget(item_id)
            if placed.evidence is not None:
                placed.evidence.release()
            if again:
                placed.away = True
                for device in [device for device, one in self._tables.items() if one is placed]:
                    del self._tables[device]
                    self._doubts.pop(device, None)
                    self._aside[device] = item_id           # where it lay, in case the removal is undone
            elif placed.away:                               # undone: it lies where it lay, unless another came
                placed.away = False
                for device in [device for device, one in self._aside.items() if one == item_id]:
                    del self._aside[device]
                    self._tables.setdefault(device, placed)

    def remember(self, items: Sequence[Known]) -> None:
        """After a restart: the items of this scan session that were not removed, oldest first.

        The card that still lies there then is a question, or nothing at all when the device and its placement
        are given and unchanged. It never comes back as a second ready card.
        """
        for item in items:
            try:
                card = self.catalog.by_id.get(int(item.card_id))
            except (TypeError, ValueError):
                card = None
            if not isinstance(item.item_id, str):
                continue
            key = (item.device, item.placement) if item.placement is not None else None
            if item.item_id in self._known:
                if key and self._find(FrameMeta("", device=item.device, placement=item.placement)) is None:
                    self._rename(self._known[item.item_id], FrameMeta("", device=item.device, placement=item.placement))
                continue
            placed = self._known[item.item_id] = _Placed(item.item_id, key, closed=True, card=card,
                                                         unnamed=card is None)
            self._touched.add(placed.id)
            if key:
                self._device = item.device
                self._table = placed
            else:
                self._tables.clear()

    def confirm_copy(self, item_id: str) -> Optional[Item]:
        """The user says this repeated card is one more copy. What was read of it so far counts."""
        placed = self._known.get(item_id)
        if placed is None or placed.closed:
            return None
        self._touched.add(item_id)
        placed.asked, placed.repeats = placed.repeats or placed.asked, None
        placed.forced = placed.forced or ("confirmed",)
        if placed.second is not None:
            placed.second.asked, placed.second.repeats, placed.second.forced = placed.asked, None, placed.forced
        placed.shown = self._item(placed)
        return placed.shown

    def prepare(self) -> None:
        """Get the text reader ready before the first card."""
        getattr(self.reader, "prepare", lambda: None)()

    def close(self) -> None:
        self._second.close()
        self.reader.close()

    def use_reader(self, name: Optional[str]) -> str:
        """Read with this one from the next picture on, see ``choose_reader``. What was read before stays."""
        old, self.reader = self.reader, choose_reader(name, self._reader_folder)
        old.close()
        return self.reader.name

    def read_with_each(self, image: np.ndarray) -> List[Dict[str, Any]]:
        """What each text reader sees in this picture. Nothing in the session changes."""
        image = self._upright(image, 0)
        return read_with_each(image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), self.reader, self._reader_folder)

    def use_network(self, folder: str) -> bool:
        """Load the small print network that was prepared meanwhile. Counts from the next picture on."""
        self.net = GlyphNet.load(folder)
        for placed in self._known.values():
            for one in (placed, placed.second):
                if one is not None and one.evidence is not None:
                    one.evidence.connect(self.net, one.evidence.spellings)
        return self.net is not None

    def known(self) -> List[Known]:
        """The items in the form ``remember`` takes, in case ``restore`` is not possible."""
        return [Known(p.id, p.card.ids[0] if p.card else None, *(p.key or (None, None))) for p in self._known.values()]

    def changes(self) -> Tuple[bool, Dict[str, _Placed], Dict[str, Any]]:
        """The memory of this session, to go on with in another process: whether all before is void, the items
        changed since the last call, and the rest. ``restore`` takes all items and the last rest."""
        cleared, self._cleared = self._cleared, False
        items = {i: placed for i, placed in self._known.items() if i in self._touched}
        self._touched = set()
        return cleared, items, dict(tables={device: placed.id for device, placed in self._tables.items()}, device=self._device,
                                    answered=self._answered, doubts=self._doubts, aside=self._aside)

    def restore(self, items: Dict[str, _Placed], rest: Dict[str, Any]) -> None:
        """Go on after ``changes``. The catalogue may be newer: cards are looked up again."""
        self._known, self._answered, self._doubts = OrderedDict(items), rest["answered"], rest["doubts"]
        self._touched, self._cleared = set(), False
        self._device, self._aside = rest["device"], dict(rest.get("aside", ()))
        self._tables = OrderedDict((device, self._known[i]) for device, i in rest["tables"].items() if i in self._known)
        for placed in self._known.values():
            if placed.card is None:
                continue
            card = next((self.catalog.by_id[i] for i in placed.card.ids if i in self.catalog.by_id), None)
            for evidence in (placed.evidence, placed.other):
                if evidence is not None:
                    evidence.connect(self.net, card.spellings() if card else {}, self._impossible(card) if card else None)
            placed.card = card or placed.card
        for placed in self._known.values():
            second = placed.second
            if second is not None and second.card is not None:
                card = next((self.catalog.by_id[i] for i in second.card.ids if i in self.catalog.by_id), None)
                second.evidence.connect(self.net, card.spellings() if card else {}, self._impossible(card) if card else None)
                second.card = card or second.card

    @staticmethod
    def _upright(image, rotation):
        if image is None or image.ndim not in (2, 3) or min(image.shape[:2]) < 200:
            raise ValueError("picture too small")
        if image.dtype != np.uint8 or image.ndim == 3 and image.shape[2] not in (1, 3, 4):
            raise ValueError("picture must be gray or colour with 8 bits")
        if image.ndim == 3 and image.shape[2] != 3:
            image = image[..., 0] if image.shape[2] == 1 else cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
        turns = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        if rotation % 360 not in turns:
            raise ValueError("rotation must be a multiple of 90")
        turn = turns[rotation % 360]
        return image if turn is None else cv2.rotate(image, turn)

    def picture(self, item_id: str) -> Optional[CardPicture]:
        """The best straightened picture of this item so far. Ask when saving, before ``forget``.

        It belongs to the item, not to the card name: a correction takes it along.
        """
        placed = self._known.get(item_id)
        return placed.picture if placed else None

    def match_crop(self, crop: np.ndarray, card_id: int, owned: Collection[str] = (),
                   limit: int = 6) -> Tuple[Item, Optional[str], Tuple[Suggestion, ...]]:
        """One finished picture of a single card, said to be ``card_id``. Same rules as a live picture.

        Returns the item, the name of another card when the picture clearly shows one, and the printings to choose
        from. It neither uses nor changes the card on the table. See ``crop.py`` for the function to call.
        """
        said = self.catalog.by_id.get(card_id)
        if said is None:
            raise ValueError("card not in the catalogue")
        crop = self._upright(crop, 0)
        gray = crop if crop.ndim == 2 else cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        placed = _Placed("crop", None, pictures=1)
        picture, lines = Picture(gray), self.reader.read(gray)
        matches = self._identify(lines)
        where = picture.locate(said.images[:8], self.images_dir)
        about = next((m for m in matches if m.card is said), None)
        if about is None or not about.named:
            other = self._other_card(picture, matches, said, located=where is not None)
            if other is not None:
                return self._item(placed), other, ()
        if where is not None or about is not None and about.named:
            match = about or NameMatch(said, 0., 0., False, "EN")
            lower = self.reader.read(lower_card(gray, where.matrix)) if where is not None else ()
            place = where.matrix if where is not None else None
            self._add_evidence(placed, _Seen(gray, lines, match, where, place, lower, measure(gray)))
        item = self._item(placed)
        return item, None, self._suggest(placed if placed.card else _Placed("crop", None, card=said), item, limit, owned)

    def _other_card(self, picture, matches, said, located) -> Optional[str]:
        """Another card, by its artwork or by a complete name. A located artwork of ``said`` needs both."""
        for match in matches[:2]:
            if match.card is said or not match.named:
                continue
            if picture.locate(match.card.images[:8], self.images_dir) is not None or not located:
                return match.card.name
        return None

    def _look(self, gray, meta) -> _Seen:
        """Read the picture. Changes nothing in the session."""
        lines = self._lines(gray)
        matches = self._identify(lines)
        picture = Picture(gray)
        match, where = self._name(picture, lines, matches)
        if match is None:
            both = [*lines, *self._lines(_stretch(gray))]
            matches = self._identify(both)
            match, where = self._name(picture, both, matches)
            if match is None:
                match, where = self._by_shortlist(picture, both, matches)
            lines = both
        if match is not None and not meta.force:
            match, where = self._in_front(picture, match, where, matches, meta)
        lower, place = (), where.matrix if where is not None else None
        if place is None and match is not None:
            place = place_by_text(lines)
            if place is None:
                place = place_by_name(lines, match.card.names, match.card.text_starts)
        if place is not None:
            lower = self._lines(lower_card(gray, place))        # of a finished card, too: it may be another copy
        return _Seen(gray, lines, match, where, place, lower, measure(gray, where.matrix if where is not None else None), picture)

    def _lines(self, gray) -> List[Line]:
        """A slow or broken reader starts again by itself; the picture gets a second try."""
        try:
            return self.reader.read(gray)
        except (OSError, EOFError):
            return self.reader.read(gray)

    def _use(self, seen, image, meta) -> List[Event]:
        match, light = seen.match, seen.light

        def skipped(reason, more=True, item_id=None):
            return [Event("frame", meta.capture_id, item_id=item_id, accepted=False, light=light, more=more,
                          reason=reason)]

        if match is None and len(seen.lines) < self.MIN_LINES:
            return skipped("blurry" if light.sharpness < BLUR else "no_card")
        if match is not None and not meta.force:
            self._drop_guess(self._table if meta.began == "moved" and self._table is not None else self._here(meta), match.card)
        nudges = self._nudges
        placed, problem = self._belongs(seen, meta)
        again = self._nudges != nudges
        self._touched.add(placed.id)
        if problem:
            return skipped(problem, problem == "unsure", placed.id)
        look = None
        if placed.evidence is not None and match is not None and match.card is placed.card:
            look = self._print_look(placed.evidence, seen)
        split = self._other_copy(placed, seen, look, meta)
        if split is not None:
            placed, again = split, False
            self._touched.add(placed.id)
        elif placed.done or placed.evidence is not None and placed.evidence.pictures >= self.MOST_PICTURES:
            # Possibly saved already. Later pictures only tell whether this is still the same card.
            placed.thumbnail = _thumbnail(seen.gray)
            doubt = placed.other is not None
            if match is not None and match.card is placed.card and not placed.closed and not doubt:
                self._photograph(placed, seen, image, meta)
            return [Event("frame", meta.capture_id, item_id=placed.id, light=light, again=again or doubt, more=doubt)]
        placed.pictures += 1
        # Cameras refocus after every card. Those pictures may name it but do not use up its chances.
        placed.sharp_pictures += light.sharpness >= BLUR
        placed.unread = False
        if match is not None:
            if split is None and placed.other is None:
                self._add_evidence(placed, seen, look)
            if placed.other is None:
                self._photograph(placed, seen, image, meta)
        placed.thumbnail = _thumbnail(seen.gray)
        shown = self._show(placed, meta)
        item = placed.shown or self._item(placed)
        more = not placed.done and item.reason != "rarity" and placed.pictures < self.MOST_PICTURES
        after = self.SLOW if more and placed.sharp_pictures >= self.ENOUGH_PICTURES else 0.
        area = code_area(seen.place, placed.card.link, *seen.gray.shape[::-1]) \
            if more and seen.place is not None and placed.card is not None else None
        return [Event("frame", meta.capture_id, item_id=placed.id, more=more, after=after, light=light,
                      again=again, code_area=area),
                *(replace(event, more=more) for event in shown), *self._asked_about(placed, meta)]

    def _asked_about(self, placed, meta) -> List[Event]:
        """Those that were taken for this card once more: what was read of it now may show that they are others. And those
        after it that were read sooner: the answer is the same whichever picture comes first."""
        events, later = [], False
        for one in self._known.values():
            later = later or one is placed
            follows = later and one.below is not None and one.repeats is placed.repeats is None and (one.card is placed.card or one.below == placed.id)
            if one is not placed and (one.repeats == placed.id or follows) and one.card is not None and not one.closed:
                about = self._earlier_copy(one)
                if about != one.repeats:
                    one.repeats = about
                    self._touched.add(one.id)
                    events += self._show(one, meta)
        return events

    @staticmethod
    def _print_look(evidence, seen) -> PrintLook:
        return evidence.look(seen.gray, seen.place, seen.lines, seen.lower, seen.where is None)

    def _other_copy(self, placed, seen, look, meta) -> Optional[_Placed]:
        """Another code than before is read on the same card, and the device noticed no change.

        Such pictures are kept apart. One of them alone may be a misreading and only makes a question. Two in a
        row begin an item of their own, with their own evidence and nothing of the card before.
        """
        evidence, match = placed.evidence, seen.match
        if look is None or not look.placed:
            return None
        before = evidence.code() or next((code for code, _ in evidence.reads.most_common(1)), None)
        if before is None:
            return None
        one = self._new_evidence(match.card, evidence.spellings)
        one.language = evidence.language
        one.count(look)
        now = set(look.found or [code for code in [one.code()] if code] or look.free)
        if not now or fold(before) in map(fold, now):
            placed.other = None
            return None
        evidence.doubt(now)
        if placed.other is None or not now & (set(placed.other.free) | set(placed.other.reads) | {placed.other.code()}):
            placed.other = one
            return None
        if meta.watched:                        # one card, and nobody knows which code is right: that is asked
            return None
        other, placed.other = placed.other, None
        other.count(look)
        new = self._start(meta)
        new.card, new.evidence, new.where, new.certain = match.card, other, seen.where, True
        new.language, new.language_read = match.language, match.language_read
        new.spanish = _spanish_print(seen)
        new.repeats = self._earlier_copy(new)
        return new

    def _show(self, placed, meta, always=False) -> List[Event]:
        """The item, if it changed. A picture without any name is shown only when a second one agrees."""
        item = self._item(placed)
        changed = placed.shown is None or replace(item, pictures=placed.shown.pictures) != placed.shown
        if not changed or not (always or item.card_id is not None or placed.pictures >= 2 or placed.shown):
            return []
        placed.shown = item
        if placed.done and placed.evidence is not None:
            placed.evidence.release()
        return [Event("item", meta.capture_id, item=item, item_id=item.id)]

    @classmethod
    def check_limits(cls, limits: Dict[str, float]) -> None:
        for name, value in limits.items():
            if name not in cls.LIMITS:
                raise ValueError(f"{name} cannot be changed")
            low, high = cls.LIMITS[name]
            if not low <= value <= high:
                raise ValueError(f"{name} must be between {low} and {high}")

    def set_limits(self, limits: Dict[str, float]) -> None:
        self.check_limits(limits)
        for name, value in limits.items():
            setattr(self, name, value)

    def _new_evidence(self, card, spellings, network=True) -> PrintEvidence:
        return PrintEvidence(spellings, card.link, self.net if network else None, card.pendulum, self._impossible(card), card.ids)

    def _impossible(self, card) -> Callable[[str], bool]:
        return lambda code: self.catalog.cannot_be_on(code, card)

    def _photograph(self, placed, seen, image, meta) -> None:
        if seen.where is not None:
            placed.picture = portrait.take(image, seen.where.matrix, seen.where.image_id, meta.capture_id,
                                           placed.picture, seen.gray)

    # -- which card -------------------------------------------------------

    def _identify(self, lines):
        # The title is the topmost printed line; what lies around the card may add a few more.
        ordered = sorted(lines, key=lambda line: line.top)
        top = [line for line in ordered[:4] if not any(self._covers(line, other) for other in ordered[:8])][:3]
        return self.catalog.identify([line.text for line in lines], headings=[line.text for line in top])

    def _artworks(self, card) -> Sequence[int]:
        """All of them once; afterwards only the one that lies there."""
        old = self._table
        if old is not None and old.card is card and old.where is not None and not old.where.others:
            return [old.where.image_id]
        return card.images[:8]

    @staticmethod
    def _covers(line, below) -> bool:
        """In a pile the title of the card underneath looks out right above the title of the one on top."""
        height, other = line.height, below.height
        return (height < below.top - line.top + height / 2 and below.top - line.top < 4 * height
                and .75 * height < other < 1.4 * height and abs(below.left - line.left) < 2.5 * height)

    def _name(self, picture, lines, matches) -> Tuple[Optional[NameMatch], Optional[Placement]]:
        """The name counts when two areas of the text agree, or when the artwork confirms it."""
        for match in matches[:3]:
            if match.score < .45:
                break
            where = picture.locate(self._artworks(match.card), self.images_dir)
            if where is not None and (match.named or where.inliers >= self.MANY_POINTS):
                return match, where
            if where is not None:                   # cards of one family share parts of their artwork
                return self._clearest(picture, [one.card for one in matches], matches)
        named = [match for match in matches if match.named]
        if named:
            rivals = [match for match in matches if match is not named[0] and (match.named or match.heading)]
            if all(named[0].score - rival.score >= .25 or named[0].title - rival.title >= .1 for rival in rivals):
                return named[0], None
        # Title hidden by a reflection: a nearly complete effect text that fits no other card.
        by_text = sorted(matches, key=lambda match: -match.text)
        if by_text and not named and by_text[0].text >= .8 and (
                len(by_text) == 1 or by_text[0].text - by_text[1].text >= .3):
            return by_text[0], None
        return None, None

    def _in_front(self, picture, match, where, matches, meta) -> Tuple[NameMatch, Optional[Placement]]:
        """With two cards in view the one in the frame is scanned, whichever name was read first. While the device says that
        nothing was put down, that is the card on the table, as long as its artwork is still seen."""
        table, shape = self._table, picture.gray.shape
        known = table.card if table is not None and table.where is not None else None
        shown = where.in_front(shape) if where is not None else 0.
        cards = [] if shown >= self.IN_FRONT else [one.card for one in matches[:3] if one.score >= .45]
        if known is not None and known is not match.card:
            cards.insert(0, known)
        stays = known if known is not None and self._same_placement(table, meta) else None
        first = match.card
        for card in cards:
            if card is first:
                continue
            there = picture.locate(self._artworks(card), self.images_dir)
            seen = there.in_front(shape) if there is not None else 0.
            if seen >= self.IN_FRONT and (seen > shown or card is stays):
                match = next((one for one in matches if one.card is card), NameMatch(card, .8, 0., False, "EN"))
                where, shown = there, seen
                if card is stays:
                    break
        return match, where

    def _by_shortlist(self, picture, lines, matches) -> Tuple[Optional[NameMatch], Optional[Placement]]:
        """A damaged title and what the card says about itself only make a shortlist; the artwork must decide clearly."""
        ordered = [line.text for line in sorted(lines, key=lambda line: line.top)]
        return self._clearest(picture, self.catalog.shortlist(ordered), matches)

    def _clearest(self, picture, cards, matches) -> Tuple[Optional[NameMatch], Optional[Placement]]:
        """The card whose artwork fits far better than that of every other one of these."""
        found = []
        for strong in (False, True):
            found = found or [(where.inliers, card, where) for card in cards for where in [
                picture.locate(card.images[:4], self.images_dir, (strong,))] if where is not None]
        found.sort(key=lambda one: -one[0])
        if not found or len(found) > 1 and found[0][0] < self.CLEARLY * found[1][0]:
            return None, None
        _, card, where = found[0]
        return next((match for match in matches if match.card is card), NameMatch(card, .8, 0., False, "EN")), where

    # -- which copy -------------------------------------------------------

    @staticmethod
    def _key(meta):
        return (meta.device, meta.placement) if meta.placement is not None else None

    def _same_placement(self, placed, meta) -> bool:
        return meta.placement is None or self._is_at(placed, self._key(meta))

    @staticmethod
    def _is_at(placed, key) -> bool:
        return placed.key == key or key in placed.earlier

    def _find(self, meta) -> Optional[_Placed]:
        """An earlier card to which this picture says it belongs.

        Only with a device name: a counter alone starts at 1 again when the page is loaded again.
        """
        if meta.device is None or meta.placement is None or meta.force:
            return None
        key = self._key(meta)
        if self._table is not None and self._is_at(self._table, key):
            return None
        return next((p for p in reversed(self._known.values()) if self._is_at(p, key)), None)

    def _belongs(self, seen, meta) -> Tuple[_Placed, Optional[str]]:
        """The card this picture belongs to, or the reason why it is not used."""
        table, doubt = self._table, self._doubts.pop(self._device, None)
        card = seen.match.card if seen.match is not None else None
        if meta.force:
            tapped = table is not None and table.forced == self._capture(meta)
            return (table if tapped else self._start(meta, forced=self._capture(meta))), None
        if table is None:
            late = self._find(meta)             # a picture from before the card was to be taken again
            other = late is not None and None is not card is not late.card is not None and self._is_clear(seen.where, seen)
            return late if late is not None and late.away and not other else self._start(meta), None
        # Another name and its artwork in the picture weigh more than what the device saw of the movement.
        another = card is not None and card is not table.card is not None and seen.where is not None
        if meta.began == "moved" and not another and not self._same_placement(table, meta) and self._find(meta) is None:
            self._rename(table, meta)
        if not self._same_placement(table, meta):
            late = self._find(meta)
            if late is None:
                return self._put_down(seen, meta), None
            if card is None or card is late.card or late.card is None and (card is not table.card or meta.item):
                return late, None               # taken before the next card came, read when there was time
            if card is table.card:
                # The next card, just before the device noticed it: a picture of that one.
                return table, "late" if table.closed else None
            return self._start(meta), None
        if card is None or table.card is None or card is table.card:
            return table, None
        # Another card, and the device noticed no hand. One misread title must not make an entry.
        if seen.where is None and doubt != card.ids[0]:
            self._doubts[self._device] = card.ids[0]
            return table, "unsure"
        if not meta.watched or self._are_two(table, seen):
            return self._start(meta), None
        # The device knows better: nothing was put down, so one of the two names was misread.
        if table.closed or table.certain and seen.where is None:
            return table, "unsure"
        table.unname()
        return table, None

    def _are_two(self, table, seen) -> bool:
        """Both artworks were clearly seen in the frame. Whatever the device says, for example because it used the name of a
        placement twice, no misread name explains that."""
        known_before = table.closed and table.where is None     # from before a restart
        return self._is_clear(seen.where, seen) and (known_before or self._is_clear(table.where, seen))

    def _is_clear(self, where, seen) -> bool:
        return where is not None and where.inliers >= self.MANY_POINTS and where.in_front(seen.gray.shape) >= self.IN_FRONT

    def _put_down(self, seen, meta) -> _Placed:
        """The device saw something change. Is it still the card on the table, or a new one?"""
        table, card = self._table, seen.match.card if seen.match is not None else None
        same = card is None or table.card is None or card is table.card
        arriving = (None not in (meta.at, table.since) and table.key is not None and table.key[0] == meta.device
                    and 0 <= meta.at - table.since < self.ARRIVING)     # nobody changes cards this fast
        if table.card is None:
            still = table.thumbnail is not None and float(
                (table.thumbnail * _thumbnail(seen.gray)).sum()) >= self.SAME_VIEW
        else:
            # Hardly covered: a nudge or a shadow. Covered or unknown: a hand moved the card or put a second
            # copy on it, perhaps exactly on top. A picture cannot tell, so that is a card of its own at first.
            still = meta.covered is not None and meta.covered < self.NUDGED
        # The page saw a card at rest each time. If nothing can be read on one of them, nobody knows that it is the same card.
        arriving = arriving and meta.began != "laid" and (None not in (card, table.card) or meta.item is None or meta.began == "moved")
        if same and (arriving or still and meta.began != "laid"):
            self._rename(table, meta)
            self._nudges += 1
            return table
        placed = self._start(meta)
        placed.laid = meta.began == "laid"
        if None in (meta.at, table.since) or meta.at >= table.since:     # otherwise it lay there before that card, and was read later
            placed.below = table.id
        return placed

    def _rename(self, table, meta) -> None:
        """The device counts one more placement, and it is the same card. Pictures under the old name may still come."""
        table.earlier = (*table.earlier, table.key)[-20:] if table.key else table.earlier
        table.key = self._key(meta)

    def _start(self, meta, forced=None) -> _Placed:
        own = meta.item if meta.item and meta.item not in self._known and not meta.force else self._new_id()
        placed = self._table = _Placed(own, self._key(meta), forced=forced, since=meta.at)
        self._known[placed.id] = placed
        self._touched.add(placed.id)
        old = list(self._known.values())[-self.KEEP - 2:-self.KEEP - 1]
        for one in old:                         # nothing is forgotten, but its pictures are no longer needed
            one.thumbnail = one.other = None
            for evidence in (one.evidence, one.second and one.second.evidence):
                if evidence is not None:
                    evidence.release()
            self._touched.add(one.id)
        return placed

    @staticmethod
    def _capture(meta) -> tuple:
        return meta.device, meta.capture_id

    def _leads_to(self, one, placed) -> bool:
        """Whether the question of ``one``, open or answered, leads to ``placed``, over any number of items.

        Then ``placed`` must not ask about ``one``: "the same card again" to every question would remove them all.
        """
        passed = set()
        while one is not None and one.id not in passed:
            passed.add(one.id)
            about = one.repeats or one.asked
            if about == placed.id:
                return True
            one = self._known.get(about)
        return False

    def _counts(self, placed) -> bool:
        """The device saw it being put on the same card: one more copy. Which card lay below may be read later."""
        below = self._known.get(placed.below)
        return placed.laid and below is not None and (below.card is None or below.card is placed.card)

    def _earlier_copy(self, placed) -> Optional[str]:
        """The same card seen before in this session: lying there still, uncovered again, or one more copy.

        Only another printing, certainly read on both, is another card. That holds for every one of them, saved
        or not: between two copies of one printing no picture can tell. A card of which only the helper read the name asks
        a person anyway, so no other card asks about it.
        """
        if placed.forced or self._counts(placed):
            return None
        code = placed.evidence.code() if placed.evidence is not None else None
        order = list(self._known)
        everything = list(self._known.values())
        here = order.index(placed.id) if placed.id in self._known else len(order)
        # Of what came after it and was read sooner, only what came before one more was seen being put down: that one asks.
        after = everything[here + 1:]
        after = after[:next((at for at, one in enumerate(after) if one.card is placed.card and one.laid), len(after))]
        for one in reversed(everything[:here] + after):
            if one.away or self._leads_to(one, placed):
                continue
            if one.card is not placed.card:
                if one.unnamed and order[-2:] == [one.id, placed.id]:
                    return one.id               # it lay there before the restart, and nobody knows what it was
                continue
            if one.guessed and not one.closed:
                continue                        # it is a question itself; once it counts, the app compares it with its neighbours
            theirs = one.evidence.code() if one.evidence is not None else None
            if None in (code, theirs) or code == theirs:
                about = self._known.get(one.repeats)
                return one.id if about is None or about.away else about.id
        return None

    # -- which printing ---------------------------------------------------

    def _add_evidence(self, placed, seen, look=None) -> None:
        match, where = seen.match, seen.where
        if placed.card is None:
            placed.card, placed.certain, placed.where = match.card, False, None
            placed.evidence = self._new_evidence(match.card, match.card.spellings())
        if match.language_read or not placed.language_read:
            placed.language, placed.language_read = match.language, match.language_read
        placed.evidence.language = placed.language if placed.language_read else None
        placed.spanish |= _spanish_print(seen)
        placed.evidence.located = placed.evidence.located or where is not None or match.confirmed
        placed.evidence.count(look or self._print_look(placed.evidence, seen))
        if where is not None:
            placed.where, placed.certain = where, True
        elif placed.evidence.reads or match.confirmed:
            placed.certain = True               # name and printed code agree, or name, text and values
        placed.repeats = self._earlier_copy(placed)

    def _printings(self, placed, code) -> List[Printing]:
        return placed.card.printings.get(placed.card.spellings().get(code, code), [])

    def _judge(self, placed) -> Item:
        card = placed.card
        if card is None:
            nothing = Value()
            return Item(placed.id, "needs_review", "not_read" if placed.unread else "no_card", None, None, None, nothing, nothing, nothing, nothing,
                        None, None, (), placed.pictures)
        evidence = placed.evidence
        code, unknown = evidence.code(), evidence.unknown_code()
        suggestions = evidence.suggestions()
        if code:
            set_code = Value(code, "certain")
        elif evidence.readable() and not unknown:
            set_code = Value(suggestions[0], "suggested", tuple(suggestions[:4]))
        else:
            set_code = Value(None, "unknown", tuple(suggestions[:4]))
        printings = self._printings(placed, set_code.value) if set_code.value else []
        possible_rarities, complete = card.rarities(set_code.value) if printings else (set(), False)
        rarities = by_likelihood(possible_rarities)
        one_rarity = complete and len(rarities) == 1
        # With a likely code it is as likely as that: shown beside it, not left empty.
        rarity = Value(rarities[0], "certain" if code else "suggested") if one_rarity else Value(None, "unknown", rarities)
        spoken = code_language(code) if code else None
        # Spanish print says what no catalogue text can. It only changes what is proposed, never what is asked.
        spanish = self._as_spanish(placed)
        if spanish:
            set_code = self._in_spanish(placed, set_code)
        language = Value(spoken or ("SP" if spanish else placed.language), "suggested")
        edition = self._edition_of(evidence, printings)
        chosen = printings if one_rarity else []
        possible = {placed.where.image_id, *placed.where.others} if placed.where else set(card.images)
        if chosen:
            # A card listed twice shows its artwork twice; the code says which record is meant.
            records = {p.card_id for p in chosen}
            possible = {i for i in possible if card.owners.get(i) in records} or possible
        seen = next(iter(possible)) if len(possible) == 1 else None
        listed = {p.image_id for p in chosen if p.image_id}
        # A code without region is English on paper; the text must not say otherwise.
        language_open = placed.language_read and spoken != placed.language if spoken else (
            not placed.language_read or placed.language != "EN")

        missing = []
        if unknown:
            missing.append("code_not_in_catalog")
        if not placed.certain:
            missing.append("unconfirmed")
        if not code and not unknown:
            missing.append("set_code")
        if edition.value is None:
            missing.append("edition")
        if not one_rarity:
            missing.append("rarity")
        if language_open if code else not placed.language_read:
            missing.append("language")
        if seen is None or listed and seen not in listed:
            missing.append("artwork")
        if placed.repeats:
            missing.append("same_card")
        reason = missing[0] if missing else None
        image = seen or (placed.where.image_id if placed.where else next(iter(listed), None))
        exact = [p for p in chosen if p.image_id in (image, None)] or chosen
        if spoken and not language_open:
            language = Value(spoken, "certain")
        proof = ["name"]
        if placed.where:
            proof.append("artwork")
        if evidence.reads or code:
            proof.append("set_code")
        item = Item(placed.id, "needs_review" if reason else "ready", reason,
                    exact[0].card_id if exact else card.ids[0], card.name,
                    image or (card.images[0] if card.images else None), set_code, rarity, language, edition,
                    exact[0].variant_id if len(exact) == 1 and reason is None
                    and self._is_catalog_code(card, code) else None,
                    unknown, tuple(proof), placed.pictures, placed.repeats, tuple(missing))
        if unknown or not missing:
            return item
        proposal = self._propose(placed, code, suggestions, item)
        return replace(item, proposal=proposal, likely=() if proposal.complete else self._suggest(
            placed, item, self.CHOICES, artworks=possible if placed.where else ()))

    @staticmethod
    def _suggest(placed, item, limit, owned=(), artworks=()) -> Tuple[Suggestion, ...]:
        evidence = placed.evidence
        spanish = ScanSession._as_spanish(placed)
        return suggest(placed.card, item, limit, owned, artworks, evidence.codes_read() if evidence is not None else (),
                       "SP" if spanish else placed.language, spanish or placed.language_read)

    @staticmethod
    def _edition_of(evidence, printings) -> Value:
        first = evidence.first_edition()
        if first and any(p.no_first for p in printings):
            return Value(None, "unknown", (False,))
        hint = evidence.edition_hint() if first is None else None
        return Value(first, "unknown" if first is None else "certain", () if hint is None else (hint,))

    @staticmethod
    def _as_spanish(placed) -> bool:
        """Spanish print, and no code of another region was read, not even once. A code without a region says nothing."""
        return placed.spanish and placed.evidence.code() is None and all(
            code_language(code) in (None, "SP") for code in placed.evidence.codes_read())

    def _in_spanish(self, placed, value: Value) -> Value:
        spellings = placed.card.spellings()
        options = tuple(dict.fromkeys(spanish_form(option, spellings) for option in value.options))
        return Value(value.value and spanish_form(value.value, spellings), value.state, options)

    def _propose(self, placed, code, suggestions, item) -> Optional[Proposal]:
        """Only what the pictures say something about. The rest stays ``None`` and is asked, however likely an answer is."""
        card, evidence, image = placed.card, placed.evidence, item.image_id
        likely = code or next((first for first in suggestions[:1] if evidence.may_propose(first)), None)
        spanish = self._as_spanish(placed)
        if likely and spanish:
            likely = spanish_form(likely, card.spellings())
        rarities, clear = card.rarities(likely) if likely else (set(), False)
        rarity = next(iter(rarities)) if clear and len(rarities) == 1 else None
        found = [p for p in (self._printings(placed, likely) if likely else ()) if rarity is None or p.rarity == rarity]
        found = [p for p in found if p.image_id == image] or found
        edition = item.first_edition
        # Another line was read, such as "Limited Edition": not a first one, unless one picture shows a line that is no
        # such one. The word alone is no "1st" either: both are asked.
        other = edition.options == (False,) and not evidence.edition_seen()
        first = edition.value if edition.value is not None else False if other else None
        spoken, read = code_language(likely) if likely else None, placed.language if placed.language_read else None
        if spanish:
            read = "SP"
        # A code without region is English on paper. Where code and text disagree, or neither says it, it is asked.
        if spoken:
            language = spoken if read in (None, spoken) else None
        else:
            language = read if likely is None or read == "EN" else None
        settled = not {"artwork", "unconfirmed"} & set(item.open)
        variant = found[0].variant_id if rarity and len(found) == 1 and self._is_catalog_code(card, likely) else None
        return Proposal(likely, rarity, language, first, found[0].card_id if found else card.ids[0],
                        (found[0].image_id if found and found[0].image_id else image) if settled else None,
                        variant if settled else None,
                        bool(found), bool(found) and settled and None not in (rarity, first, language))

    @staticmethod
    def _is_catalog_code(card, code) -> bool:
        return code in card.printings
