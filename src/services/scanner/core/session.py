"""One scanning session: pictures in, events out. No UI, no files, no global state.

    session = ScanSession(catalog, reader, images_dir="data/images")
    for event in session.add_frame(gray_or_bgr, FrameMeta("capture-1")):
        ...

``add_frame`` works on the calling thread (about half a second), so call it from
a worker. A card is reported as soon as it is named and the same item is then
updated; an unclear card never blocks the next one.
"""
import logging
import uuid
from collections import OrderedDict
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from .align import Picture, Placement, outline_shift
from .catalog import Card, CoreCatalog, NameMatch, Printing, code_language
from .light import BLUR, Light, measure
from . import portrait
from .portrait import CardPicture
from .rarity import by_likelihood
from .readers import Line, TextReader
from .small_print import GlyphNet, PrintEvidence

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FrameMeta:
    capture_id: str
    sequence: int = 0
    rotation: int = 0                   # clockwise degrees that make the picture upright
    placement: Optional[str] = None     # the device's own counter; changes when a card was put down
    covered: Optional[float] = None     # largest share of the card area hidden since the last placement
    force: bool = False                 # the user says: this is one more copy
    at: Optional[float] = None          # device clock in seconds; tells a card still arriving from the next one


@dataclass(frozen=True)
class Value:
    """A field with how sure it is: ``certain``, ``suggested`` or ``unknown``."""
    value: Any = None
    state: str = "unknown"
    options: Tuple[Any, ...] = ()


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


@dataclass(frozen=True)
class Event:
    """``frame``: picture used or skipped. ``item``: new or changed card. ``copy_question``: same card again."""
    type: str
    capture_id: str
    item: Optional[Item] = None
    item_id: Optional[str] = None
    accepted: bool = True
    reason: Optional[str] = None
    more: bool = False                  # another picture of the same card would help
    after: float = 0.                   # seconds to wait for it: the card is lying still and nothing changes fast
    light: Optional[Light] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(eq=False)
class _Placed:
    """Working state of the card on the table."""
    id: str
    device_placement: Optional[str]
    names: Dict[int, List[NameMatch]] = field(default_factory=dict)
    card: Optional[Card] = None
    language: str = "EN"
    language_read: bool = False         # the effect text was matched in this language
    certain: bool = False               # name confirmed by artwork or by a printed code
    evidence: Optional[PrintEvidence] = None
    where: Optional[Placement] = None
    thumbnail: Optional[np.ndarray] = None
    lines: List[Sequence[Line]] = field(default_factory=list)
    picture: Optional[CardPicture] = None
    picture_final: bool = False         # maybe another copy lies there now
    since: Optional[float] = None
    pictures: int = 0
    sharp_pictures: int = 0
    shown: Optional[Item] = None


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
    KEEP = 12                           # earlier cards that late pictures can still improve
    MIN_LINES = 2                       # fewer lines and no name: hand, table or blur, not a card
    UNMOVED, NUDGED = .02, .35
    SAME_VIEW = .8
    ARRIVING = 1.                       # seconds

    def __init__(self, catalog: CoreCatalog, reader: TextReader, images_dir: str,
                 net: Optional[GlyphNet] = None, new_id: Callable[[], str] = lambda: uuid.uuid4().hex):
        self.catalog, self.reader, self.images_dir, self.net = catalog, reader, images_dir, net
        self._new_id = new_id
        self._placed: Optional[_Placed] = None
        self._earlier: "OrderedDict[str, _Placed]" = OrderedDict()
        self._answered: "OrderedDict[Tuple[str, int], List[Event]]" = OrderedDict()

    # -- pictures ---------------------------------------------------------

    def add_frame(self, image: np.ndarray, meta: FrameMeta) -> List[Event]:
        """Repeating a (capture_id, sequence) gives the first answer again and changes nothing."""
        key = meta.capture_id, meta.sequence
        if key in self._answered:
            return self._answered[key]
        image = self._upright(image, meta.rotation)
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        events = self._read(gray, image, meta)
        self._answered[key] = events
        while len(self._answered) > 256:
            self._answered.popitem(last=False)
        return events

    def clear(self) -> None:
        """Forget all cards seen, for example when the collection changes."""
        self._placed = None
        self._earlier.clear()

    def forget(self, item_id: str) -> None:
        """The user corrected, saved or removed this item: later pictures must not change it."""
        if self._placed and self._placed.id == item_id:
            self._placed = None
        for key in [k for k, placed in self._earlier.items() if placed.id == item_id]:
            self._earlier[key] = None

    def use_network(self, folder: str) -> bool:
        """Load the small print network that was prepared meanwhile. Counts from the next picture on."""
        self.net = GlyphNet.load(folder)
        for placed in [self._placed, *self._earlier.values()]:
            if placed is not None and placed.evidence is not None:
                placed.evidence.connect(self.net, placed.evidence.spellings)
        return self.net is not None

    def state(self) -> Dict[str, Any]:
        """The memory of this session, to go on with in another process."""
        return dict(placed=self._placed, earlier=self._earlier, answered=self._answered)

    def restore(self, state: Dict[str, Any]) -> None:
        """Go on after ``state``. The catalogue may be newer: cards are looked up again."""
        self._placed, self._earlier, self._answered = state["placed"], state["earlier"], state["answered"]
        for placed in [self._placed, *self._earlier.values()]:
            if placed is None or placed.card is None:
                continue
            card = next((self.catalog.by_id[i] for i in placed.card.ids if i in self.catalog.by_id), None)
            placed.evidence.connect(self.net, card.spellings() if card else {})
            placed.card = card or placed.card

    @staticmethod
    def _upright(image, rotation):
        if image is None or image.ndim not in (2, 3) or min(image.shape[:2]) < 200:
            raise ValueError("picture too small")
        turns = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        if rotation % 360 not in turns:
            raise ValueError("rotation must be a multiple of 90")
        turn = turns[rotation % 360]
        return image if turn is None else cv2.rotate(image, turn)

    def picture(self, item_id: str) -> Optional[CardPicture]:
        """The best straightened picture of this item so far. Ask when saving, before ``forget``.

        It belongs to the item, not to the card name: a correction takes it along.
        """
        placed = next((p for p in [self._placed, *self._earlier.values()] if p and p.id == item_id), None)
        return placed.picture if placed else None

    def match_crop(self, crop: np.ndarray, card_id: int) -> Tuple[Item, Optional[str]]:
        """One finished picture of a single card, said to be ``card_id``. Same rules as a live picture.

        Returns the item and, when the picture clearly shows another card, that card's name. It neither
        uses nor changes the card on the table. See ``crop.py`` for the function to call.
        """
        said = self.catalog.by_id.get(card_id)
        if said is None:
            raise KeyError(card_id)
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
                return self._item(placed), other
        if where is not None or about is not None and about.named:
            match = about or NameMatch(said, 0., 0., False, "EN")
            placed.lines.append(lines)
            self._add_evidence(placed, match, where, lines, gray)
        return self._item(placed), None

    def _other_card(self, picture, matches, said, located) -> Optional[str]:
        """Another card, by its artwork or by a complete name. A located artwork of ``said`` needs both."""
        for match in matches[:2]:
            if match.card is said or not match.named:
                continue
            if picture.locate(match.card.images[:8], self.images_dir) is not None or not located:
                return match.card.name
        return None

    def _photograph(self, placed, where, image, gray, meta) -> None:
        if where is not None and not placed.picture_final:
            placed.picture = portrait.take(image, where.matrix, where.image_id, meta.capture_id, placed.picture,
                                           gray)

    def _read(self, gray, image, meta) -> List[Event]:
        light = measure(gray)
        lines = self.reader.read(gray)
        matches = self._identify(lines)
        picture = Picture(gray)
        match, where = self._name(picture, lines, matches)
        if match is None:
            again = self.reader.read(_stretch(gray))
            both = [*lines, *again]
            matches = self._identify(both)
            match, where = self._name(picture, both, matches)
            if match is None:
                match, where = self._by_fragment(picture, both, matches)
            lines = both
        if where is not None:
            light = measure(gray, where.matrix)

        if match is None and len(lines) < self.MIN_LINES:
            return [Event("frame", meta.capture_id, accepted=False, light=light, more=True,
                          reason="blurry" if light.sharpness < BLUR else "no_card")]
        late = meta.placement in self._earlier and not meta.force
        if late:
            # Taken before the next card came and read when there was time. It may only add to its own card.
            placed, question = self._earlier[meta.placement], None
            if placed is None or placed.card and match and match.card is not placed.card:
                return [Event("frame", meta.capture_id, accepted=False, light=light, reason="late")]
        else:
            placed, question = self._placement(match, where, gray, meta)
        if question is not None:
            return question + [Event("frame", meta.capture_id, item_id=placed.id, reason="same_card", light=light)]
        if placed.shown is not None and placed.shown.state == "ready":
            # Possibly saved already. Later pictures only tell whether this is still the same card.
            placed.where, placed.thumbnail = where or placed.where, _thumbnail(gray)
            if match is not None and match.card is placed.card:
                self._photograph(placed, where, image, gray, meta)
            return [Event("frame", meta.capture_id, item_id=placed.id, light=light)]
        placed.pictures += 1
        # Cameras refocus after every card. Those pictures may name it but do not use up its chances.
        placed.sharp_pictures += light.sharpness >= BLUR
        placed.lines.append(lines)
        if match is not None:
            self._add_evidence(placed, match, where, lines, gray)
            self._photograph(placed, where, image, gray, meta)
        placed.thumbnail = _thumbnail(gray)
        item = self._item(placed)
        more = item.state != "ready" and item.reason != "rarity" and placed.pictures < self.MOST_PICTURES
        after = self.SLOW if more and placed.sharp_pictures >= self.ENOUGH_PICTURES else 0.
        events = [Event("frame", meta.capture_id, item_id=placed.id, more=more, after=after, light=light)]
        # A picture without any name is shown only when a second one agrees that something lies there.
        changed = placed.shown is None or replace(item, pictures=placed.shown.pictures) != placed.shown
        if changed and (item.card_id is not None or placed.pictures >= 2 or placed.shown):
            placed.shown = item
            events.append(Event("item", meta.capture_id, item=item, item_id=item.id, more=more))
        return events

    # -- which card -------------------------------------------------------

    def _identify(self, lines):
        # The title is the topmost printed line; what lies around the card may add a few more.
        ordered = sorted(lines, key=lambda line: line.top)
        top = [line for line in ordered[:4] if not any(self._covers(line, other) for other in ordered[:8])][:3]
        return self.catalog.identify([line.text for line in lines], headings=[line.text for line in top])

    def _artworks(self, card) -> Sequence[int]:
        """All of them once; afterwards only the one that lies there."""
        old = self._placed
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
            if where is not None:
                return match, where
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

    def _by_fragment(self, picture, lines, matches) -> Tuple[Optional[NameMatch], Optional[Placement]]:
        """A damaged title only makes a shortlist; the artwork must decide, and for one card alone."""
        ordered = [line.text for line in sorted(lines, key=lambda line: line.top)]
        cards = self.catalog.by_title_fragment(ordered)
        found = [(card, where) for card in cards
                 for where in [picture.locate(card.images[:4], self.images_dir)] if where is not None]
        if len(found) != 1:
            return None, None
        return NameMatch(found[0][0], .8, 0., False, "EN"), found[0][1]

    def _placement(self, match, where, gray, meta) -> Tuple[_Placed, Optional[List[Event]]]:
        """The card this picture belongs to. A second answer means: same card, ask instead of adding."""
        old = self._placed
        moved = meta.placement is not None and old is not None and meta.placement != old.device_placement
        if old is None or meta.force:
            return self._start(meta), None
        if (moved and old.card is None and None not in (meta.at, old.since)
                and 0 <= meta.at - old.since < self.ARRIVING):
            old.device_placement = meta.placement       # nobody changes cards this fast: it was still moving
            return old, None
        if match is None:
            if not moved:
                return old, None
            alike = old.thumbnail is not None and float((old.thumbnail * _thumbnail(gray)).sum()) >= self.SAME_VIEW
            if alike:
                old.device_placement = meta.placement
                return old, None
            return self._start(meta), None
        if old.card is None:
            if not moved:
                return old, None
            # The unnamed picture before may have been this card in motion.
            old_view = old.thumbnail
            if old_view is not None and float((old_view * _thumbnail(gray)).sum()) >= self.SAME_VIEW:
                old.device_placement = meta.placement
                return old, None
            return self._start(meta), None
        if match.card is not old.card:
            return self._start(meta), None
        if not moved:
            return old, None
        old.device_placement = meta.placement
        unmoved = (where is not None and old.where is not None
                   and outline_shift(where.outline, old.where.outline) < self.UNMOVED)
        # Hardly covered: a nudge or a shadow. Covered: a hand moved the card, or put a second copy on it,
        # perhaps exactly on top. A picture cannot tell, so the item gets a question and nothing is added.
        if meta.covered < self.NUDGED if meta.covered is not None else unmoved:
            return old, None
        old.picture_final = True
        return old, [Event("copy_question", meta.capture_id, item_id=old.id,
                           reason="same_place" if unmoved else "moved")]

    def _start(self, meta) -> _Placed:
        if self._placed is not None and self._placed.device_placement not in (None, meta.placement):
            self._earlier[self._placed.device_placement] = self._placed
            while len(self._earlier) > self.KEEP:
                self._earlier.popitem(last=False)
        self._placed = _Placed(self._new_id(), meta.placement, since=meta.at)
        return self._placed

    # -- which printing ---------------------------------------------------

    def _add_evidence(self, placed, match, where, lines, gray) -> None:
        if placed.card is None:
            placed.card = match.card
            placed.evidence = PrintEvidence(match.card.spellings(), match.card.link, self.net)
            for earlier in placed.lines[:-1]:
                placed.evidence.add_whole_read(earlier)
        if match.text >= .3 or not placed.language_read:
            placed.language, placed.language_read = match.language, match.text >= .3
        placed.evidence.add_whole_read(lines)
        if where is not None:
            placed.where, placed.certain = where, True
            placed.evidence.add(gray, where.matrix, self.reader, match.card.ids)
        elif placed.evidence.reads:
            placed.certain = True

    def _printings(self, placed, code) -> List[Printing]:
        return placed.card.printings.get(placed.card.spellings().get(code, code), [])

    def _item(self, placed) -> Item:
        card = placed.card
        if card is None:
            nothing = Value()
            return Item(placed.id, "needs_review", "no_card", None, None, None, nothing, nothing, nothing, nothing,
                        None, None, (), placed.pictures)
        evidence = placed.evidence
        code, unknown = evidence.code(), evidence.unknown_code()
        ranking = evidence.ranking()
        options = tuple(c for c, score in ranking[:4] if score > ranking[0][1] - 40) if ranking else ()
        if code:
            set_code = Value(code, "certain")
            printings = self._printings(placed, code)
        else:
            readable = bool(evidence.reads) or evidence.pictures and ranking and len(ranking) > 1 \
                and ranking[0][1] - ranking[1][1] > 3
            set_code = Value(options[0] if readable and not unknown else None,
                             "suggested" if readable and not unknown else "unknown", options)
            printings = self._printings(placed, set_code.value) if set_code.value else []
        rarities = by_likelihood(p.rarity for p in printings)
        if code and len(rarities) == 1:
            rarity = Value(rarities[0], "certain")
        else:
            rarity = Value(None, "unknown", rarities)
        spoken = code_language(code) if code else None
        language = Value(spoken or placed.language, "suggested")
        first = evidence.first_edition()
        edition = Value(first, "unknown" if first is None else "certain")
        chosen = printings if len(rarities) == 1 else []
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

        if unknown:
            reason = "code_not_in_catalog"
        elif not placed.certain:
            reason = "unconfirmed"
        elif not code:
            reason = "set_code"
        elif first is None:
            reason = "edition"
        elif rarity.state != "certain":
            reason = "rarity"
        elif language_open:
            reason = "language"
        elif seen is None or listed and seen not in listed:
            reason = "artwork"
        else:
            reason = None
        image = seen or (placed.where.image_id if placed.where else next(iter(listed), None))
        exact = [p for p in chosen if p.image_id in (image, None)] or chosen
        if spoken and not language_open:
            language = Value(spoken, "certain")
        proof = ["name"]
        if placed.where:
            proof.append("artwork")
        if evidence.reads or code:
            proof.append("set_code")
        return Item(placed.id, "needs_review" if reason else "ready", reason,
                    exact[0].card_id if exact else card.ids[0], card.name,
                    image or (card.images[0] if card.images else None), set_code, rarity, language, edition,
                    exact[0].variant_id if len(exact) == 1 and reason is None
                    and self._is_catalog_code(card, code) else None,
                    unknown, tuple(proof), placed.pictures)

    @staticmethod
    def _is_catalog_code(card, code) -> bool:
        return code in card.printings
