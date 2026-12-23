"""Read the set code and the edition line from their known places on a located card.

Two independent readings: the text reader on the straightened lower card, and
a small recognition network that scores the codes this card can carry. The
network is optional. Without it more cards end in review, none is read wrong.
"""
import hashlib
import json
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import cv2
import numpy as np

from .align import CARD_H, CARD_W, rectify
from .catalog import DIGIT_SEEN_AS, REGIONS, code_language, fold, misread
from .edition import says_first, says_limited, says_other
from .readers import Line

logger = logging.getLogger(__name__)

_LOWER_TOP, _LOWER_SCALE = 270, 4.
_STRIP_SCALE = 5.
_CODE_BOX = (176, 275, 248, 297)
_LINK_CODE_BOX = (158, 275, 232, 297)
# The edition line stands at the bottom, on older cards under the picture: how far that is to the left, and the rows
# where it is tried, 11 high, the most likely first. Not there on a pendulum, which has text, or a link, never so old.
_EDITION_PLACES = ((0., (375.5, 374., 377., 372.5, 378.5, 371.)), (22.5, (281.5, 283., 280., 284.5, 278.5)))
_EDITION_WORD, _EDITION_FIRST, _EDITION_LINE = (58, 94), (47, 61), (48, 96)
_EDITION_WORDS = ("Edition", "Auflage", "Edizione")
_FIRST_TEXTS = ("1st", "1", "1s", "1*", '1"', "1'", "I*", "1e", "1a", "1.", "I", "Ist", "l", "1t")
# Ends of other words in the same place: "Limited", "Limitierte", "Duel Terminal".
_NOT_FIRST_TEXTS = ("", "ed", "ted", "ited", "d", "te", "al", "er", "re", "rte", "erte", "inal", "nal", "le")
# What the window shows of the lines that are not a first edition.
_OTHER_LINES = ("LimitedEditi", "LimitedEdit", "LimitedEd", "LIMITEDED", "LIMITEDEDI", "LimitierteA", "LimitierteAu",
                "UnlimitedE", "UnlimitedEd", "DuelTermin", "DuelTerm", "itedEdition", "mitedEdition", "iteAuflage",
                "tierteAuflage", "EditionLi", "EditionLim", "EditionLimi", "EditionLimit", "EdizioneL", "EdizioneLi",
                "EdizioneLim", "EdicionLi", "EdicionLim", "EdicionLimi")
# Where a printed code may stand on the card. A code anywhere else belongs to another card in the picture.
_CODE_PLACE, _LINK_CODE_PLACE = (160, 266, 262, 304), (142, 266, 246, 304)
_PENDULUM_CODE_PLACE = (8, 352, 120, 391)       # below the lower text, not seen on a recorded card yet
_FOOTER = 365
# Older cards have the edition line under the picture on the left, at the height of the code: x, then y.
_UNDER_PICTURE = (130, 268, 300)
_FREE_CODE = re.compile(r"[A-Z0-9]{3,4}-[A-Z]{2}[0-9O]{3}")
# Two letters after the hyphen of a real card: the languages here, those of Asia, and parts of a few special sets.
_PRINTED = {*REGIONS, "JP", "JA", "KR", "AE", "TC", "SC", "CN", "ES", "GA", "GC", "GE", "GG", "GJ", "GY", "IN", "SE", "SY"}
_OLD_FREE_CODE = re.compile(r"[A-Z0-9]{2,4}-[EGFISP]?[0-9O]{3}(?![A-Z0-9])")
_OLD_CODE = re.compile(r"[A-Z0-9]+-[EGFISP]?\d+")
_SET_LETTERS = re.compile(r"(?<![A-Z0-9])([A-Z0-9]{3,4})\s?[-–—]\s?[A-Z0-9]")


def lower_card(gray, matrix) -> np.ndarray:
    """The straightened lower part with local contrast, ready for the text reader."""
    view = rectify(gray, matrix, (0, _LOWER_TOP, CARD_W, CARD_H), _LOWER_SCALE)
    return cv2.createCLAHE(4, (4, 8)).apply(view)


@dataclass(frozen=True)
class _Word:
    text: str
    x: float            # its middle, in card coordinates
    y: float


def _words(lines: Iterable[Line], matrix: np.ndarray) -> List[_Word]:
    """Every read word with its place on the card. ``matrix``: pixels of the read picture -> card."""
    found = []
    for line in lines:
        corners = np.float32(line.corners).reshape(1, 4, 2)
        top_left, top_right, bottom_right, bottom_left = cv2.perspectiveTransform(corners, matrix)[0]
        start, end = (top_left + bottom_left) / 2, (top_right + bottom_right) / 2
        for reading in line.readings:
            for match in re.finditer(r"\S+", reading):
                x, y = start + (end - start) * (match.start() + match.end()) / 2 / len(reading)
                found.append(_Word(match[0], float(x), float(y)))
    return found


# Behind the passcode there is room for a "1st" of which only the "1" was read. "LIMITED EDITION" is far longer and
# there in capitals, so a small "dition" is asked for.
_BEHIND_PASSCODE = re.compile(r"(\d{4,8})\W{0,2}\s?(1\S{0,2}|[Il|][sS5]\S?)\s?[EÉeé]dition\b")
_WITH_PASSCODE = re.compile(r"(?<!\d)(\d{8})(?!\d)")
# Where the passcode stands on every card. If it is read just there, the card lies where it was found, and its bottom shows.
_PASSCODE_PLACE = (20, 370, 35, 388)
_PASSCODE_GROUND = (12, 374, 43, 385)
_EVEN, _WHITE, _MOSTLY_WHITE = (.8, 1.27), 250, .1
# The languages in which the line says "Edition", "Auflage" or "Edizione", as the network knows it, and was tried out.
_ENGLISH_CODE = re.compile(r"[A-Z0-9]+-(?:EN?)?\d+")
_LOWER_TO_CARD = np.float64([[1 / _LOWER_SCALE, 0, 0], [0, 1 / _LOWER_SCALE, _LOWER_TOP], [0, 0, 1]])


def _edition_lines(lower: Iterable[Line], pendulum: bool) -> List[Line]:
    """What was read at the two places where the edition is printed. A pendulum card has text at one of them."""
    found = []
    for line in lower:
        x, y = line.left / _LOWER_SCALE, _LOWER_TOP + (line.top + line.height / 2) / _LOWER_SCALE
        right, first, last = _UNDER_PICTURE
        if x < 140 and line.top > (_FOOTER - _LOWER_TOP) * _LOWER_SCALE or not pendulum and x < right and first <= y <= last:
            found.append(line)
    return found


def _is_first_edition(footer: Iterable[Line]) -> bool:
    readings = [reading for line in footer if line.left < 140 * _LOWER_SCALE for reading in line.readings]
    return any(map(says_first, readings)) and not any(map(says_other, readings))


def _behind_passcode(lines: Iterable[Line], passcodes: Iterable[int]) -> Tuple[bool, bool]:
    """Whether a line with the passcode of this very card says "1st Edition", or another edition.

    No place is needed for that: no other card has this passcode in front of its edition.
    """
    first = other = False
    own = {f"{number:08d}" for number in passcodes}
    for line in lines:
        for reading in line.readings:
            whole = _WITH_PASSCODE.search(reading)
            if whole and whole[1] in own:
                rest = reading[whole.end():]
                other = other or says_other(rest)
                first = first or says_first(rest)
            short = _BEHIND_PASSCODE.search(reading)
            first = first or bool(short) and any(number.endswith(short[1]) for number in own)
    return first and not other, other


def _shows_passcode(lower: Iterable[Line], passcodes: Iterable[int]) -> bool:
    """Whether the passcode of this very card is read at its place."""
    own = {f"{number:08d}" for number in passcodes}
    left, top, right, bottom = _PASSCODE_PLACE
    return any(left <= word.x <= right and top <= word.y <= bottom and own & set(_WITH_PASSCODE.findall(word.text))
               for word in _words(lower, _LOWER_TO_CARD))


def _evenly_lit(gray, matrix) -> bool:
    """Whether both places of the edition line are as bright as the ground of the passcode. A reflection, a finger or a
    shadow over the line alone would look empty, too."""
    def ground(left, top, right, bottom):
        view = rectify(gray, matrix, (left, top, right, bottom), 3.)
        return float(np.percentile(view, 80)), float((view >= _WHITE).mean())

    usual, _ = ground(*_PASSCODE_GROUND)
    places = [ground(_EDITION_WORD[0] - 10 - left, rows[0] - 1, _EDITION_WORD[1] - left, rows[0] + 10)
              for left, rows in _EDITION_PLACES]
    return all(usual * _EVEN[0] <= light <= usual * _EVEN[1] and white <= _MOSTLY_WHITE for light, white in places)


def _log_softmax(raw, floor, temperature):
    raw = raw / temperature
    odds = np.exp(raw - raw.max(1, keepdims=True))
    odds /= odds.sum(1, keepdims=True)
    return np.log((1 - floor) * odds + floor / odds.shape[1])


def ctc_scores(log_probs: np.ndarray, texts: np.ndarray, blank: int) -> np.ndarray:
    """log P(text | picture) for texts of one length (one per row), summed over all ways to spell them out."""
    count, length = texts.shape
    if not length:
        return np.full(count, float(log_probs[:, blank].sum()))
    if len(log_probs) < 2 * length:
        return np.full(count, -99.)
    states = np.full((count, 2 * length + 1), blank)
    states[:, 1::2] = texts
    skip = np.zeros(states.shape, bool)
    skip[:, 3::2] = texts[:, 1:] != texts[:, :-1]
    steps = log_probs[:, states]
    score = np.full(states.shape, -np.inf)
    score[:, :2] = steps[0, :, :2]
    before, two = np.full(states.shape, -np.inf), np.full(states.shape, -np.inf)
    for step in steps[1:]:
        before[:, 1:], two[:, 2:] = score[:, :-1], score[:, :-2]
        best = np.logaddexp(score, before)
        score = np.where(skip, np.logaddexp(best, two), best) + step
    return np.logaddexp(score[:, -1], score[:, -2])


def ctc_score(log_probs: np.ndarray, symbols: Sequence[int], blank: int) -> float:
    return float(ctc_scores(log_probs, np.array(symbols, int).reshape(1, -1), blank)[0])


class GlyphNet:
    """A small recognition network for one line of print, run by OpenCV without torch.

    It is not part of this repository: ``network.py`` makes it on the user's
    computer. The file is compared with its checksum before every use.
    """
    WIDTH = 256

    def __init__(self, folder: str):
        info = json.loads(Path(folder, "glyphs.json").read_text(encoding="utf-8"))
        model = Path(folder, "glyphs.onnx").read_bytes()
        if hashlib.sha256(model).hexdigest() != info["sha256"]:
            raise ValueError("small print network does not match its checksum")
        self._symbols = {char: i for i, char in enumerate(info["vocabulary"])}
        self._blank = len(info["vocabulary"])
        plain = [char for char in self._symbols if char.isascii()]
        self._columns = {char: at for at, char in enumerate(plain)}
        self._kept = [self._symbols[char] for char in plain] + [self._blank]
        self._mean = np.float32(info["mean"])[:, None, None]
        self._std = np.float32(info["std"])[:, None, None]
        self._net = cv2.dnn.readNetFromONNX(np.frombuffer(model, np.uint8))

    @classmethod
    def load(cls, folder: str) -> Optional["GlyphNet"]:
        try:
            return cls(folder)
        except (OSError, ValueError, KeyError, cv2.error) as exc:
            logger.info("Small print network not used (%s)", type(exc).__name__)
            return None

    def _raw(self, crop: np.ndarray) -> np.ndarray:
        height, width = crop.shape
        width = min(self.WIDTH, max(32, round(width * 32 / height)))
        small = cv2.resize(crop, (width, 32), interpolation=cv2.INTER_AREA)
        canvas = np.full((32, self.WIDTH), float(np.median(small)), np.float32)
        canvas[:, :width] = small
        picture = (np.repeat(canvas[None], 3, 0) / 255 - self._mean) / self._std
        self._net.setInput(picture[None].astype(np.float32))
        output = self._net.forward().reshape(-1, self._blank + 1)
        return output[:max(4, round(width / 4) + 2)]

    def views(self, crops: Sequence[np.ndarray], temperature: float, floor: float = .001) -> List["View"]:
        """What the network sees in each crop. Texts can be compared with it later."""
        found = []
        for crop in crops:
            log = _log_softmax(self._raw(crop), floor, temperature)
            free = float(log.max(1).sum())
            found.append(View(log[:, self._kept].astype(np.float16), free))
        return found

    def explain_codes(self, views: Sequence["View"], codes: Iterable[str]) -> Dict[str, float]:
        """As ``explain``, for set codes: knows what this print looks like to the network."""
        spelled = {code: _seen_as(code) for code in codes}
        merged = []
        for view in views:
            log = view.log.astype(np.float32)
            seen = log.copy()
            for digit, glyphs in DIGIT_SEEN_AS.items():
                for glyph, share in glyphs.items():
                    column = self._columns[digit]
                    seen[:, column] = np.logaddexp(seen[:, column], log[:, self._columns[glyph]] + math.log(share))
            merged.append(View(seen, view.free))
        scores = self.explain(merged, sorted({text for forms in spelled.values() for text in forms}))
        return {code: max(scores.get(text, -20.) + math.log(share) for text, share in forms.items())
                for code, forms in spelled.items()}

    def explain(self, views: Sequence["View"], texts: Iterable[str], worst: float = -20.) -> Dict[str, float]:
        """How well each text explains the best view, compared with the best free reading (about 0)."""
        columns, by_length = self._columns, {}
        for text in texts:
            if all(char in columns for char in text):
                by_length.setdefault(len(text), []).append(text)
        found = {}
        for length, group in by_length.items():
            symbols = np.array([[columns[char] for char in text] for text in group], int).reshape(len(group), length)
            scores = np.full(len(group), worst)
            for view in views:
                scores = np.maximum(scores, ctc_scores(view.log, symbols, len(columns)) - view.free)
            found.update(zip(group, map(float, scores)))
        return found


# The dash of a code, seen as a letter or not at all: shares as in ``DIGIT_SEEN_AS``. The thin "I-" melts into one "F".
_DASH_SEEN_AS, _I_DASH_AS_F = .08, .7


def _seen_as(code: str) -> Dict[str, float]:
    """The code and what its dash turns into, each with its share."""
    before, dash, after = code.partition("-")
    forms = {code: 1.}
    if dash:
        forms.update({before + "F" + after: _DASH_SEEN_AS, before + after: _DASH_SEEN_AS})
        if before.endswith("I"):
            forms[before[:-1] + "F" + after] = _I_DASH_AS_F
    return forms


@dataclass(frozen=True)
class View:
    log: np.ndarray         # steps x (plain characters, blank)
    free: float


def _normalize(strip):
    strip = strip.astype(np.float32)
    strip = strip - cv2.GaussianBlur(strip, (0, 0), 18)
    low, high = np.percentile(strip, (2, 98))
    return np.clip((strip - low) * 255 / max(6, high - low), 0, 255)


def _trim(line):
    """Cut to the inked columns. The left end moves with the length of the set prefix."""
    ink = np.abs(cv2.Sobel(line, cv2.CV_32F, 1, 0)).mean(0)
    ink = cv2.blur(ink[None], (25, 1))[0]
    columns = np.flatnonzero(ink > .45 * np.percentile(ink, 80))
    if len(columns) < 20:
        return line
    run = max(np.split(columns, np.flatnonzero(np.diff(columns) > 30) + 1), key=len)
    return line[:, max(0, run[0] - 4):run[-1] + 5] if len(run) > 60 else line


# Where the code usually starts in its strip (median over recorded cards), and how much a row further off counts less.
_CODE_ROW, _ROW_OFF = 41., 30.


def line_crops(gray, matrix, link: bool = False, by_lines: bool = False) -> List[np.ndarray]:
    """A few tight crops of the line with the code, most likely one first.

    ``by_lines``: the place comes from printed lines and is less exact. Then the black text on its bright box just
    below must not win over a dim code: contrast counts relative to the light, and rows close to the usual one more."""
    box = _LINK_CODE_BOX if link else _CODE_BOX
    strip = rectify(gray, matrix, box, _STRIP_SCALE)
    light = strip.astype(np.float32)
    edges = np.abs(np.diff(np.log(light + 12) if by_lines else light, axis=1))
    rows = np.minimum(edges, np.percentile(edges, 99)).mean(1)
    height = int(5.5 * _STRIP_SCALE)
    strength = np.convolve(rows, np.ones(height), "valid")
    if by_lines:
        strength *= np.exp(-.5 * ((np.arange(len(strength)) - _CODE_ROW) / _ROW_OFF) ** 2)
    top = int(strength.argmax())
    crops = []
    for offset in (0, -4, 4):
        start = max(0, top - 3 + offset)
        line = strip[start:start + height + 6]
        if len(line) > 10:
            line = _normalize(line)
            crops.append(_trim(line))
            if not offset:
                crops.append(line)
    return crops


def _neighbours(code: str) -> List[str]:
    """The codes one digit or one set letter away. They may exist, whether or not the catalogue lists them here.

    Glyphs that look alike are no neighbours: nobody can tell them apart, and no two sets differ only by them.
    """
    letters = code.split("-")[0]
    other_sets = [code[:at] + char + code[at + 1:] for at in range(len(letters)) for char in
                  "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" if fold(char) != fold(code[at])] if "-" in code else []
    return other_sets + [code[:at] + digit + code[at + 1:] for at in range(max(0, len(code) - 3), len(code))
            for digit in "0123456789" if digit != code[at] and code[at] != "-"]


# The word at its place, the "1st" itself before it, and no line such as "Limited Edition" instead. ``EDITION_END``:
# where the end of another word stands before "Edition", the word is no sign of a first edition either.
EDITION_WORD, EDITION_FIRST, EDITION_END, EDITION_OTHER = 12., 1.5, -1., -10.
# A place with nothing printed on it. Where the passcode was readable, a "1st Edition" never came below 18.
EDITION_EMPTY = 6.


@dataclass(frozen=True)
class EditionLine:
    word: float         # how much better "Edition" explains its place than nothing printed there
    first: float        # how much better a "1st" explains the place before it than the end of another word
    other: float        # how much better a line such as "Limited Edition" explains the whole
    strongest: float = 99.  # ``word`` in the strip where it is highest, also where it is too weak to say anything
    at_bottom: bool = False     # seen at the bottom of the card, not under the picture

    @property
    def has_word(self) -> bool:
        return self.word >= EDITION_WORD and self.first > EDITION_END and self.other <= EDITION_OTHER

    @property
    def is_first(self) -> bool:
        return self.has_word and self.first >= EDITION_FIRST

    @property
    def is_other(self) -> bool:
        return self.word >= EDITION_WORD and self.other > 0


def read_edition(gray, matrix, net: GlyphNet, only_bottom: bool = False) -> EditionLine:
    """The strip in which the word stands out most, or the first one that answers.

    Each strip is judged by itself. Beside the line there is always an empty one, so the best of all strips for
    "nothing printed" would say nothing about the strip with the word.
    """
    def explain(place, left, row, texts):
        crop = _normalize(rectify(gray, matrix, (place[0] - left, row, place[1] - left, row + 11), _STRIP_SCALE))
        return net.explain(net.views([crop], 1.5), texts, worst=-200.)

    def lead(found, texts, against):
        return max(found[text] for text in texts) - max(found[text] for text in against)

    whole = [first + word for first in ("", "1st", "1re", "1a", "1.") for word in _EDITION_WORDS]
    best, strongest = EditionLine(-99., -99., -99.), -99.
    for left, rows in _EDITION_PLACES[:1] if only_bottom else _EDITION_PLACES:
        for row in rows:
            word = lead(explain(_EDITION_WORD, left, row, (*_EDITION_WORDS, "")), _EDITION_WORDS, ("",))
            strongest = max(strongest, word)
            if word < EDITION_WORD or word <= best.word:
                continue
            first = explain(_EDITION_FIRST, left, row, (*_FIRST_TEXTS, *_NOT_FIRST_TEXTS))
            line = explain(_EDITION_LINE, left, row, (*_OTHER_LINES, *whole))
            best = EditionLine(word, lead(first, _FIRST_TEXTS, _NOT_FIRST_TEXTS), lead(line, _OTHER_LINES, whole), at_bottom=left == 0)
            if best.is_first or best.is_other:
                return best
    return replace(best, strongest=strongest)


@dataclass(frozen=True)
class PrintLook:
    """What one picture shows of the printing, before it counts for any card."""
    hints: Set[str]                             # codes of the card, read somewhere
    placed: bool = False                        # the place of the card is known; without it nothing below is
    found: Set[str] = frozenset()               # codes of the card, read where the code is printed
    free: Set[str] = frozenset()                # complete codes exactly as read there
    letters: Set[str] = frozenset()             # set letters as read there, folded
    views: Optional[list] = None                # for the network, and what it says to the codes of the card
    values: Optional[Dict[str, float]] = None
    supported: Set[str] = frozenset()           # codes of the card for which this picture alone speaks
    edition_read: bool = False                  # by the text reader, the whole "1st Edition"
    edition_word: bool = False                  # by the network: the word at its place ...
    edition_first: bool = False                 # ... and the "1st" before it
    edition_at_bottom: bool = False             # ... at the bottom of the card, not under the picture
    edition_other: bool = False                 # another line, such as "Limited Edition"
    edition_limited: bool = False               # ... and it was read in full
    edition_empty: bool = False                 # nothing is printed there, on a card whose passcode was read
    edition_trace: bool = False                 # something may be printed there
    proof: bool = True                          # read by a reader whose lines may prove something


# Cuts for the helper, which reads better with a little of the surroundings: the code, and the places of the edition.
_CODE_CUT, _LINK_CODE_CUT, _PENDULUM_CODE_CUT = (152, 268, 260, 304), (134, 268, 260, 304), (8, 350, 122, 391)
_EDITION_CUTS = ((12, 366, 150, 391), (12, 270, 150, 300))      # the second one not on a pendulum or a link, as above


def _cut(image, matrix, box, scale: float, stretch: bool = False) -> bytes:
    x0, y0, x1, y1 = box
    to_picture = np.asarray(matrix, np.float64) @ np.float64([[1 / scale, 0, x0], [0, 1 / scale, y0], [0, 0, 1]])
    view = cv2.warpPerspective(image, to_picture, (round((x1 - x0) * scale), round((y1 - y0) * scale)),
                               flags=cv2.WARP_INVERSE_MAP | cv2.INTER_CUBIC, borderValue=(128, 128, 128))
    if stretch:
        light = view.astype(np.float32)
        low, high = np.percentile(light if light.ndim == 2 else light.mean(2), (1, 97))
        view = np.clip((light - low) * 235 / max(12, high - low) + 10, 0, 255).astype(np.uint8)
    return cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, 93])[1].tobytes()


def whole_picture(image, side: int = 1024) -> bytes:
    """All of it, for a card of which nothing is known."""
    factor = min(1., side / max(image.shape[:2]))
    small = cv2.resize(image, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA) if factor < 1 else image
    return cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 93])[1].tobytes()


def code_cut(image, matrix, link: bool, pendulum: bool) -> bytes:
    return _cut(image, matrix, _PENDULUM_CODE_CUT if pendulum else _LINK_CODE_CUT if link else _CODE_CUT, 8.)


def edition_cuts(image, matrix, link: bool, pendulum: bool) -> Tuple[bytes, ...]:
    return tuple(_cut(image, matrix, box, 6., stretch=True) for box in _EDITION_CUTS[:1 if link or pendulum else 2])


def code_area(matrix: np.ndarray, link: bool, width: int, height: int) -> Optional[Tuple[float, float, float, float]]:
    """x0, y0, x1, y1 of the printed code as shares of the picture, or None when it lies outside."""
    x0, y0, x1, y1 = _LINK_CODE_BOX if link else _CODE_BOX
    corners = cv2.perspectiveTransform(np.float32([[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]]), np.float64(matrix))[0]
    left, top = np.clip(corners.min(0) / (width, height), 0, 1)
    right, bottom = np.clip(corners.max(0) / (width, height), 0, 1)
    if (right - left) * width < 24 or (bottom - top) * height < 8:
        return None
    return tuple(round(float(value), 4) for value in (left, top, right, bottom))


class PrintEvidence:
    """Everything read about the printing of one placed card, added up over its pictures.

    One picture is one vote, however often the code was read in it.
    """
    # Fixed on three recorded sessions (research round 1). Units: log likelihood.
    CODE_MARGIN, CODE_FIT, READ_BONUS = 8., -9., 12.
    # The network alone must also prefer the code to its neighbours, which nobody asked it about before.
    # Without this a code missing in the catalogue is taken for the listed one next to it.
    NEIGHBOUR_LEAD, NEIGHBOUR_LEAD_UNREAD = 2., 3.      # with one reading of the code, and without any
    # Where the artwork says which card it is, few codes are left. Then this is enough for one that a picture shows
    # clearly. Chosen on half of 220 cards, with the printed code in the catalogue and without it, checked on the others.
    CLEAR_FIT, CLEAR_LEAD = -7., 1.
    IMPOSSIBLE_LEAD = 1.5                   # by so much a code that cannot be on this card may be seen better
    # Pictures of a card lying still repeat the same error. Beyond this many they refine the
    # average but add no weight, so waiting never turns a doubtful code into a certain one.
    MAX_WEIGHT = 6

    def __init__(self, spellings: Dict[str, str], link: bool, net: Optional[GlyphNet], pendulum: bool = False,
                 impossible: Optional[Callable[[str], bool]] = None, passcodes: Iterable[int] = ()):
        """``impossible``: whether a code cannot stand on this card, by the catalogue. It counts once ``located`` is set."""
        self.spellings, self._link, self._pendulum, self._net = spellings, link, pendulum, net
        self._cannot_be, self._passcodes = impossible, tuple(passcodes)
        self.located = False                # the artwork says which card this is, whatever its small print looks like
        self.scores = dict.fromkeys(spellings, 0.)
        self.reads: Counter = Counter()     # pictures in which a code of this card was read at its place
        self._proofs: Counter = Counter()   # those of them that count as proof, see Line.proof
        self.hints: Counter = Counter()     # read somewhere, place unknown: orders suggestions, proves nothing
        self.free: Counter = Counter()      # complete codes exactly as read at their place
        self.letters: Counter = Counter()   # pictures in which these set letters were read at their place, folded
        self.pictures = 0
        self.language: Optional[str] = None     # of the effect text, if it was read
        self._views: List[List[View]] = []
        self._leads: Dict[tuple, float] = {}
        self._best_fit = -99.
        self._editions: List[PrintLook] = []
        self._edition_other = False
        self._final: Optional[tuple] = None
        self._helped_code: Optional[str] = None     # by the helper, see ``help``. No proof, and never against a reading.
        self._helped_first = False

    def __getstate__(self):
        return {**self.__dict__, "_net": None, "_cannot_be": None}     # network and catalogue are loaded, never sent

    def connect(self, net: Optional[GlyphNet], spellings: Dict[str, str], impossible: Optional[Callable[[str], bool]] = None) -> None:
        """Go on with this evidence after a restart. Codes new in the catalogue start without any."""
        self._net, self.spellings, self._cannot_be = net, spellings, impossible or self._cannot_be
        self._leads = {}
        lowest = min(self.scores.values(), default=0.)
        self.scores = {code: self.scores.get(code, lowest) for code in spellings}

    def release(self) -> None:
        """No more pictures will be added: keep the result and give the memory back."""
        if self._final is None:
            self._final = (self._own_code(),)
            self._views = []

    def _known_codes(self, words: Iterable[_Word]) -> Set[str]:
        """Codes of this card that equal a read word, apart from look-alike glyphs."""
        by_fold: Dict[str, List[str]] = {}
        for code in self.spellings:
            by_fold.setdefault(fold(code), []).append(code)
        return {by_fold[key][0] for key in {fold(word.text) for word in words} if len(by_fold.get(key, ())) == 1}

    def _at_code_place(self, word: _Word) -> bool:
        places = [_LINK_CODE_PLACE if self._link else _CODE_PLACE] + [_PENDULUM_CODE_PLACE] * self._pendulum
        return any(x0 <= word.x <= x1 and y0 <= word.y <= y1 for x0, y0, x1, y1 in places)

    def look(self, gray, matrix: Optional[np.ndarray], whole: Sequence[Line], lower: Sequence[Line],
             by_lines: bool = False) -> PrintLook:
        """Read one picture; nothing is counted yet. ``whole`` was read in all of it, ``lower`` in its
        ``lower_card``. ``matrix`` is None if the card was not found in it; then no place is known and nothing in
        it can prove a printing."""
        beside = _behind_passcode((*whole, *lower), self._passcodes)
        proof = all(line.proof for line in (*whole, *lower))
        if matrix is None:
            return PrintLook(self._known_codes(_words(whole, np.eye(3))), edition_read=beside[0],
                             edition_other=beside[1], proof=proof)
        words = [word for word in [*_words(whole, np.linalg.inv(matrix)), *_words(lower, _LOWER_TO_CARD)]
                 if self._at_code_place(word)]
        found = self._known_codes(words)
        forms = [_FREE_CODE] + [_OLD_FREE_CODE] * any(map(_OLD_CODE.fullmatch, self.spellings))
        free = {match[0] for word in words for form in forms
                for match in [form.search(word.text.upper())] if match}
        # Where the whole code was read, too, a reading that lacks its first letter is only a cut one. And nothing was
        # ever printed with a region such as "FN": that is a misread code, not another one.
        free = {read for read in free if (_FREE_CODE.fullmatch(read) is None or read.split("-")[1][:2] in _PRINTED)
                and not any(fold(code) != fold(read) and fold(code).endswith(fold(read)) for code in found)}
        letters = {fold(match[1]) for word in words
                   for match in [_SET_LETTERS.search(word.text.upper())] if match}
        views = values = None
        supported = set(found)
        if self._net is not None and self.spellings:
            views = self._net.views(line_crops(gray, matrix, self._link, by_lines)[:1 if found else 3], 2.)
            values = self._net.explain_codes(views, self.spellings)
            best = max(values, key=values.get)
            if values[best] > self.CODE_FIT:
                supported.add(best)

        lines = _edition_lines(lower, self._pendulum)
        read = _is_first_edition(lines) or beside[0]
        other = any(says_other(reading) for line in lines for reading in line.readings)
        word = first = at_bottom = empty = trace = False
        if self._net is not None and not (read and proof):   # in full: needs no second opinion
            seen = read_edition(gray, matrix, self._net, self._link or self._pendulum)
            word, first, other = seen.has_word, seen.is_first, other or seen.is_other
            at_bottom = word and seen.at_bottom
            trace = seen.strongest > EDITION_EMPTY
            empty = not trace and _shows_passcode(lower, self._passcodes) and _evenly_lit(gray, matrix)
        readings = [reading for line in lines for reading in line.readings]
        limited = any(map(says_limited, readings)) and not any(map(says_first, readings))
        return PrintLook(set(), True, found, free, letters, views, values, supported, read, word, first, at_bottom,
                         other or beside[1], limited, empty, trace, proof)

    def add(self, *picture, **options) -> None:
        """Read one picture and count it. Arguments as for ``look``."""
        self.count(self.look(*picture, **options))

    def count(self, look: PrintLook) -> None:
        self.hints.update(sorted(look.hints))       # sorted: of two seen equally often the first one counts
        # One picture that says something else is a contradiction, however many say "first".
        self._edition_other = self._edition_other or look.edition_other
        if look.edition_read or look.edition_word or look.edition_first or look.edition_limited \
                or look.edition_empty or look.edition_trace:
            self._editions.append(replace(look, views=None, values=None))
        if not look.placed:
            return
        self.pictures += 1
        self.reads.update(sorted(look.found))
        if look.proof:
            self._proofs.update(sorted(look.found))
        self.free.update(sorted(look.free))
        self.letters.update(look.letters)
        if look.values is not None:
            for code, value in look.values.items():
                self.scores[code] += value
            self._best_fit = max([self._best_fit, *look.values.values()])
            self._views.append(look.views)
            self._leads = {}

    def doubt(self, codes: Iterable[str]) -> None:
        """Another code was read on this card once. It is a question from now on."""
        self.free.update(sorted(codes))

    def ranking(self) -> List[tuple]:
        weight = min(1., self.MAX_WEIGHT / max(1, self.pictures))
        total = {code: weight * score + self.READ_BONUS * self._proofs[code] for code, score in self.scores.items()}
        return sorted(total.items(), key=lambda item: (-item[1], -self.hints[item[0]], item[0]))

    def _impossible(self, code: str) -> bool:
        return self.located and self._cannot_be is not None and self._cannot_be(code)

    def _by_letters(self) -> List[str]:
        """The codes of the language read whose set letters were read, too."""
        return [code for code in self.spellings if self._in_language(code)
                and self.letters[fold(code.split("-")[0])]]

    def _in_language(self, code: str) -> bool:
        return self.language is None or code_language(code) in (None, self.language)

    def suggestions(self) -> List[str]:
        """All codes of this card for a person to choose from, the most likely one first."""
        ranking = [code for code, _ in self.ranking()]
        read = set(self._by_letters())
        return sorted(ranking, key=lambda code: (not self._in_language(code), code not in read))

    def speaks_for(self, code: str) -> bool:
        """Whether something of this very code was read, not only the name of a card that has it."""
        if self.reads[code] or self.hints[code]:
            return True
        ranking = self.ranking()
        clear = len(ranking) == 1 or len(ranking) > 1 and ranking[0][1] - ranking[1][1] > self.CODE_MARGIN
        return bool(self._views and clear and ranking[0][0] == code and self._best_fit > self.CODE_FIT)

    def may_propose(self, code: str) -> bool:
        """Whether one tap may confirm it: never contradicted, and either proven by two readings, unless the network
        clearly sees another code, or the network prefers it to every other: a little to what was read once, clearly
        to what only a weaker reader read, or nobody."""
        if not self.speaks_for(code) or any(fold(read) != fold(code) for read in (*self.free, *self.reads)):
            return False
        proofs = self._proofs[code]
        if not self._views or self._net is None:
            return proofs >= 2
        return self._lead(code) > (-self.NEIGHBOUR_LEAD if proofs >= 2 else 0. if proofs else self.NEIGHBOUR_LEAD)

    def codes_read(self) -> Set[str]:
        """The codes of this card that were read themselves, not only their set letters or another number."""
        code = self.code()
        return {*self.reads, *self.hints, *([code] if code else [])}

    def readable(self) -> bool:
        """Whether anything of the code was read, so that the first suggestion is more than the first of a list."""
        ranking = self.ranking()
        return bool(self.reads or self.hints or self._by_letters()) or bool(
            self.pictures and len(ranking) > 1 and ranking[0][1] - ranking[1][1] > 3)

    def unknown_code(self) -> Optional[str]:
        """A code read the same way in two pictures that this card does not have in the catalogue."""
        known = {fold(code) for code in self.spellings}
        for code, count in self.free.most_common():
            if count >= 2 and fold(code) not in known:
                return code
        return None

    def _lead(self, code: str, impossible: bool = False) -> float:
        """How much better the network finds this code than any code one character away and any other of the card.

        Where the effect text was read, the codes of other languages are no rivals, as in ``code``. Nor is a code that
        cannot stand on this card, once the artwork says which one it is. ``impossible``: against those alone."""
        key = code, self.language, self.located, impossible
        if key not in self._leads:
            total = Counter()
            others = {one for one in self.spellings if fold(one) != fold(code) and self._in_language(one)}
            near = {one for one in _neighbours(code) if self._impossible(one) == impossible}
            texts = [code, *sorted(near if impossible else others | near)]
            for views in self._views:
                found = self._net.explain_codes(views, texts)
                if max(found.values()) > self.CODE_FIT:     # too blurred for all of them: it says nothing about any
                    total.update(found)
            own = total.pop(code, 0.)
            self._leads[key] = own - max(total.values(), default=own)
        return self._leads[key]

    def _stands_alone(self, code: str) -> bool:
        """Every other code of this card differs in two characters or more, so one misread character makes none of the other.
        Read once is then enough, if the network had a look at it as well."""
        own = fold(code)
        return self._net is not None and bool(self._views) and all(len(other) != len(own) or sum(map(str.__ne__, other, own)) >= 2
                   for other in map(fold, self.spellings) if other != own)

    def help(self, code: Optional[str], first: bool) -> None:
        """What the helper read, see ``helper.py``. It settles only what the pictures left open, also after ``release``."""
        self._helped_code = code if code in self.spellings else self._helped_code
        self._helped_first = self._helped_first or first

    def code(self) -> Optional[str]:
        """The one code the evidence supports, or None. Never the least bad of several."""
        return self._own_code() or self._code_of_helper()

    def _code_of_helper(self) -> Optional[str]:
        """Nothing that was read on the card may say otherwise: another code of it, one read twice, or one that is
        neither a small misreading nor impossible here."""
        code = self._helped_code
        if code not in self.spellings or self.unknown_code() or any(count and read != code for read, count in self.reads.items()):
            return None
        return None if any(misread(read, code) is None and not self._impossible(read) for read in self.free) else code

    def _own_code(self) -> Optional[str]:
        if self._final is not None:
            return self._final[0] if self._final[0] in self.spellings else None
        ranking = self.ranking()
        if not ranking or self.unknown_code():
            return None
        code, score = ranking[0]
        margin = score - ranking[1][1] if len(ranking) > 1 else 99.
        if margin <= self.CODE_MARGIN and self.language and code_language(code) in (None, self.language):
            # The effect text is in this language, so the same code of another region is no rival.
            rivals = [s for c, s in ranking[1:] if code_language(c) in (None, self.language)]
            margin = score - rivals[0] if rivals else 99.
        if margin <= self.CODE_MARGIN or any(n and c != code for c, n in self.reads.items()):
            return None
        if any(fold(read) != fold(code) and not self._impossible(read) for read in self.free):
            return None                             # read differently at the same place, if only once
        if self._proofs[code] >= 2 or self._proofs[code] and self.located and self._stands_alone(code):
            # The reader may repeat an error. Where the network clearly sees another code, it is a question.
            return code if self._net is None or not self._views or self._lead(code) > -self.NEIGHBOUR_LEAD else None
        fits = self._net is not None and self._views and self._best_fit > self.CODE_FIT
        lead = self.NEIGHBOUR_LEAD if self._proofs[code] else self.NEIGHBOUR_LEAD_UNREAD
        if self.located and self._cannot_be is not None and self._best_fit > self.CLEAR_FIT:
            lead = self.CLEAR_LEAD
        if not fits or self._lead(code) <= lead:
            return None
        # The catalogue may lack a whole set. If a code of such a set is seen clearly better, it is a question, unless
        # the reader, which knows nothing of the catalogue, read this very code. Where it read such a code, less is enough.
        limit = 0. if any(read in _neighbours(code) for read in self.free) else -self.IMPOSSIBLE_LEAD
        return code if self._proofs[code] or self._lead(code, True) > limit else None

    def _edition_looks(self) -> List[PrintLook]:
        """Only pictures that show the same copy: a line seen before another code came to light proves nothing.

        Where the line itself is seen on one of them, a picture without any readable code may add to it."""
        code = self._own_code()
        looks = [look for look in self._editions if code is None or code in look.supported]
        if code is not None and any(look.edition_read or look.edition_word for look in looks):
            looks += [look for look in self._editions if not (look.supported or look.free or look.hints)]
        return looks

    def first_edition(self) -> Optional[bool]:
        """True, or False if another line was read in full or the place is empty on a card that is clearly visible."""
        own = self._own_first_edition()
        return True if own is None and self._helped_first and not self._edition_other else own

    def _own_first_edition(self) -> Optional[bool]:
        looks = self._edition_looks()
        first = any(look.edition_read or look.edition_first for look in looks)
        if any(look.edition_limited and look.proof for look in looks) and not first:
            return False
        if self._edition_other or not looks:
            return None
        if any(look.edition_empty for look in looks):
            # Whatever may be the line in any picture, of this copy or not, makes it a question.
            seen = any(look.edition_trace or look.edition_read or look.edition_word for look in self._editions)
            return None if seen or not _ENGLISH_CODE.fullmatch(self._own_code() or "") else False
        # At the bottom of the card the word at its place is enough. In "Limited Edition" it starts much further to the
        # right there (measured: 89 to 97 instead of 56 to 66), so it is not found, even if glare hides what stands before
        # it. Under the picture nobody has measured that, and "Édition Limitée" begins with the word: there, and where the
        # language is not known, a clear "1st" is needed, too.
        code = self._own_code()
        known = code and code_language(code) or self.language or ("EN" if code else None)
        clear, second = any(look.edition_first for look in looks), known in ("EN", "DE")
        return True if any(look.edition_word and (clear or second and look.edition_at_bottom) or look.edition_read and look.proof for look in looks) else None

    def edition_seen(self) -> bool:
        """Whether any picture shows the line of a first edition, or its word without a readable "1st"."""
        return any(look.edition_read or look.edition_word or look.edition_first for look in self._editions)

    def edition_hint(self) -> Optional[bool]:
        """What was seen of the line, for a person to confirm. False only if another line was read, such as "Limited
        Edition". None: nothing was seen. That says nothing: in half of the pictures the line is there all the same."""
        if self._edition_other:
            return False
        return True if any(look.edition_read or look.edition_word for look in self._edition_looks()) else None
