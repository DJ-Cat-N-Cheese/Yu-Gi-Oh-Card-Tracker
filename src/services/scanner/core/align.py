"""Find a known card in a picture by its artwork, and with it the place of every printed line."""
import functools
import os
import re
from dataclasses import dataclass, replace
from typing import Iterable, Optional, Tuple

import cv2
import numpy as np
from rapidfuzz import fuzz

from .catalog import fold

# Card coordinates used throughout the core: the catalogue pictures' own size.
CARD_W, CARD_H = 268, 391
_REF_W, _REF_H = 400, 583
_ART = (48, 106, 350, 407)          # x0, y0, x1, y1 of the illustration in _REF units
_FEATURES = 2500
_FRAME_W, _FRAME_H = 135, 240
FRAME = [(x / _FRAME_W, y / _FRAME_H) for x, y in ((16, 18), (119, 18), (119, 168), (16, 168))]     # as ``GUIDE`` in follow.py


@dataclass(frozen=True)
class Placement:
    matrix: np.ndarray              # card coordinates -> picture pixels
    inliers: int
    image_id: int
    others: Tuple[int, ...] = ()    # artworks of the card that fit nearly as well or have no local picture
    seen: Optional[np.ndarray] = None   # around the points of the artwork that were found, in the picture

    def in_front(self, shape: Tuple[int, ...]) -> float:
        """Share of the artwork that was seen in the frame of the page. Of a card under another one, or beside it, little is."""
        if self.seen is None:
            return 0.
        height, width = shape[:2]
        across = min(width, height * _FRAME_W / _FRAME_H)       # the page follows the middle of the picture, 9 : 16
        down = across * _FRAME_H / _FRAME_W
        frame = np.float32(FRAME) * (across, down) + ((width - across) / 2, (height - down) / 2)
        x0, y0, x1, y1 = np.float32(_ART) * CARD_W / _REF_W
        whole = cv2.perspectiveTransform(np.float32([[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]]), self.matrix)[0]
        shown = cv2.intersectConvexConvex(self.seen.astype(np.float32), frame.astype(np.float32))[0]
        return float(shown / max(1., cv2.contourArea(whole.astype(np.float32))))

    @property
    def outline(self) -> np.ndarray:
        corners = np.float32([[[0, 0], [CARD_W, 0], [CARD_W, CARD_H], [0, CARD_H]]])
        return cv2.perspectiveTransform(corners, self.matrix)[0]


def _enhance(gray, strong):
    return cv2.createCLAHE(3.0, (8, 8)).apply(gray) if strong else gray


@functools.lru_cache(maxsize=64)
def _reference(path: str, modified: int, strong: bool):
    image = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if image is None:
        return None
    x0, y0, x1, y1 = _ART
    art = cv2.resize(image, (_REF_W, _REF_H))[y0:y1, x0:x1]
    points, features = cv2.SIFT_create(contrastThreshold=.015).detectAndCompute(_enhance(art, strong), None)
    if features is None or len(points) < 10:
        return None
    return np.float32([p.pt for p in points]) + [x0, y0], features


def comparable(path: str) -> bool:
    """Whether the scanner can use this card picture. Reads the file, whatever was read before."""
    return _reference.__wrapped__(path, 0, False) is not None


class Picture:
    """One upright gray camera picture with its features, computed once and only when needed."""

    def __init__(self, gray: np.ndarray):
        self.gray = gray
        self._scale = min(1., 1080 / gray.shape[0])
        self._features = {}

    def features(self, strong: bool):
        if strong not in self._features:
            small = cv2.resize(self.gray, None, fx=self._scale, fy=self._scale, interpolation=cv2.INTER_AREA)
            sift = cv2.SIFT_create(nfeatures=_FEATURES, contrastThreshold=.015)
            points, found = sift.detectAndCompute(_enhance(small, strong), None)
            self._features[strong] = (np.float32([p.pt for p in points]) / self._scale, found)
        return self._features[strong]

    def _fit(self, reference, strong) -> Optional[Tuple[np.ndarray, int, np.ndarray]]:
        points, features = self.features(strong)
        if features is None or len(points) < 10:
            return None
        pairs = cv2.BFMatcher().knnMatch(reference[1], features, k=2)
        good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < .81 * p[1].distance]
        if len(good) < 10:
            return None
        source = np.float32([reference[0][m.queryIdx] for m in good])
        target = np.float32([points[m.trainIdx] for m in good])
        matrix, mask = cv2.findHomography(source, target, cv2.RANSAC, 4 / self._scale)
        if matrix is None or mask.sum() < max(10, .25 * len(good)):
            return None
        inliers = source[mask.ravel() > 0].astype(np.float32)
        hull = cv2.convexHull(inliers)
        if cv2.contourArea(hull) < 10000:
            return None
        outline = cv2.perspectiveTransform(
            np.float32([[[0, 0], [_REF_W, 0], [_REF_W, _REF_H], [0, _REF_H]]]), matrix)[0]
        sides = np.linalg.norm(outline - np.roll(outline, 1, axis=0), axis=1)
        if (not np.isfinite(outline).all() or not cv2.isContourConvex(outline)
                or sides.min() < 200 or sides.max() > 2.4 * sides.min()):
            return None
        return matrix @ np.diag([_REF_W / CARD_W, _REF_H / CARD_H, 1.]), int(mask.sum()), cv2.perspectiveTransform(hull, matrix)[:, 0]

    def locate(self, image_ids: Iterable[int], images_dir: str, passes=(False, True)) -> Optional[Placement]:
        """The best placement over all artworks of a card. Never downloads a picture.

        Artworks of one card are often recoloured or redrawn: every one is
        compared, and those not ruled out are named in ``others``. The second pass finds pale artworks.
        """
        image_ids = list(image_ids)
        best, fits, missing = None, {}, set()
        for strong in passes:
            for image_id in image_ids:
                path = os.path.join(images_dir, f"{image_id}.jpg")
                try:
                    reference = _reference(path, os.stat(path).st_mtime_ns, strong)
                except OSError:
                    missing.add(image_id)
                    continue
                if reference is None:           # damaged, or a picture without any detail: cannot be ruled out
                    missing.add(image_id)
                    continue
                found = self._fit(reference, strong)
                if found and (best is None or found[1] > best.inliers):
                    best = Placement(found[0], found[1], image_id, seen=found[2])
                if found:
                    fits[image_id] = max(found[1], fits.get(image_id, 0))
            if best:
                near = {i for i, inliers in fits.items() if best.inliers < 1.5 * inliers} | missing
                return replace(best, others=tuple(sorted(near - {best.image_id})))
        return None


# Printed lines that always stand at the same place (medians over 29 recorded cards), in card coordinates.
_TYPE_LEFT, _VALUES_RIGHT = (19.1, 301.), (249.1, 364.3)
_TITLE_LEFT, _TEXT_LEFT, _KIND_RIGHT = (18.2, 30.4), (19.3, 301.6), (243.3, 56.6)
# A line is the title or the start of the text from this likeness on. The right end of a line counts less than its left
# one; how stiff the card is; and by how many card pixels a line may miss its place.
_SAME_TEXT, _FAR_END, _STIFF, _LINES_OFF = 80, .6, 60., 6.
_TYPE_LINE = re.compile(r"\W?[A-ZÀ-Ü][A-ZÀ-Ü -]+\s?/.*[A-ZÀ-Ü]\s?\]?$")
_VALUES_LINE = re.compile(r"ATK\s?/\s?[\d?]+.*(?:DEF|LINK)\W?\s?[\d?]+$")
_KIND_LINE = re.compile(r"\W?(?:SPELL|TRAP) CARD\b|\W?(?:ZAUBER|FALLEN)KARTE\b")


def _ends(line) -> Tuple[complex, complex]:
    """Middle of the left and of the right end."""
    corners = [complex(x, y) for x, y in zip(line.corners[::2], line.corners[1::2])]
    return (corners[0] + corners[3]) / 2, (corners[1] + corners[2]) / 2


def place_by_name(lines, names: Iterable[str], starts: Iterable[str]) -> Optional[np.ndarray]:
    """Card -> picture from the printed lines of a known card: its title, its type line and values or the start of
    its text. As ``place_by_text``, it proves nothing about which card it is.

    ``names`` and ``starts`` are the folded names and beginnings of the text of this card, in every language.
    """
    folded = [fold(line.text) for line in lines]

    def only(found):
        return found[0] if len(found) == 1 else None

    def like(text, wanted):
        return max((fuzz.ratio(text, one[:len(text)] if len(one) > 1.2 * len(text) else one) for one in wanted), default=0)

    title = only([line for line, text in zip(lines, folded) if len(text) >= 4
                  and max((fuzz.ratio(text, name) for name in names), default=0) >= _SAME_TEXT])
    kind = only([line for line in lines if len(line.text) >= 8 and _TYPE_LINE.match(line.text) and "ATK" not in line.text])
    values = only([line for line in lines if _VALUES_LINE.search(line.text)])
    text = None if kind else only([line for line, text in zip(lines, folded)
                                   if len(text) >= 14 and like(text, starts) >= _SAME_TEXT])
    # Where a line starts (the values: where they end), and whether its far end tells the tilt.
    anchors = [(at, _ends(line)[end], _ends(line)[1 - end], line) for at, end, line in
               ((_TITLE_LEFT, 0, title), (_TYPE_LEFT, 0, kind), (_TEXT_LEFT, 0, text), (_VALUES_RIGHT, 1, values)) if line]
    if len(anchors) < 2:
        return None
    turn = np.linalg.lstsq(np.array([row for (x, y), *_ in anchors for row in ((x, -y, 1, 0), (y, x, 0, 1))]),
                           np.array([value for _, seen, *_ in anchors for value in (seen.real, seen.imag)]), rcond=None)[0]
    factor = complex(turn[0], turn[1])
    if abs(factor) < .8:
        return None
    rows, wanted = [], []
    for (x, y), seen, far, line in anchors:
        left, right = _ends(line)
        if left == right or abs(np.angle((right - left) / factor)) > np.radians(4):
            return None                             # these lines do not belong to one card seen from above
        rows += [(x, y, 1, 0, 0, 0), (0, 0, 0, x, y, 1)]
        wanted += [seen.real, seen.imag]
        if line is not values:                      # both ends stand at one height, which shows the tilt of the card
            rows.append(tuple(_FAR_END * v for v in (0, 0, 0, x + abs(far - seen) / abs(factor), y, 1)))
            wanted.append(_FAR_END * far.imag)
    # Six numbers, held close to a turn and a size.
    rows += [(_STIFF, 0, 0, 0, -_STIFF, 0), (0, _STIFF, 0, _STIFF, 0, 0)]
    fit = np.linalg.lstsq(np.array(rows, float), np.array([*wanted, 0., 0.]), rcond=None)[0]
    place = np.array([fit[:3], fit[3:], [0., 0., 1.]])
    off = [abs(complex(*(place @ (x, y, 1.))[:2]) - seen) for (x, y), seen, *_ in anchors]
    return place if max(off) <= _LINES_OFF * abs(factor) else None


def place_by_text(lines) -> Optional[np.ndarray]:
    """Card -> picture from printed lines, for a card whose artwork is hidden by a reflection.

    Good enough to find the small print of the lower card. It proves nothing about which card it is.
    """
    types = [line for line in lines if len(line.text) >= 8 and _TYPE_LINE.match(line.text) and "ATK" not in line.text]
    values = [line for line in lines if _VALUES_LINE.search(line.text)]
    kinds = [line for line in lines if _KIND_LINE.match(line.text)]
    if len(types) == len(values) == 1 and not kinds:
        used, points = [types[0], values[0]], [(_TYPE_LEFT, _ends(types[0])[0]), (_VALUES_RIGHT, _ends(values[0])[1])]
        check = None
    elif len(kinds) == 1 and not types and not values:
        start, end = _ends(kinds[0])
        if start == end:
            return None
        # Seen along the label, so that a turned card has an above and a below as well.
        seen = [(line, (_ends(line)[0] - start) / (end - start)) for line in lines]
        above = [(at.imag, i) for i, (_, at) in enumerate(seen) if at.imag < -.05 and at.real < 0]
        below = [(at.imag, i) for i, (line, at) in enumerate(seen) if at.imag > .05 and len(line.text) > 25]
        if not above or not below:
            return None
        used = [lines[min(above)[1]], lines[min(below)[1]]]
        points = [(_TITLE_LEFT, _ends(used[0])[0]), (_TEXT_LEFT, _ends(used[1])[0])]
        check = _KIND_RIGHT, _ends(kinds[0])[1]     # a line read only in part shows here
    else:
        return None
    # A turn and a size, as one complex factor.
    (card_a, seen_a), (card_b, seen_b) = points
    factor = (seen_b - seen_a) / (complex(*card_b) - complex(*card_a))
    if abs(factor) < .8:
        return None
    for line in used:
        left, right = _ends(line)
        if left == right or abs(np.angle((right - left) / factor)) > np.radians(4):
            return None                             # these lines do not belong to one card seen from above
    if check and abs((check[1] - seen_a) / factor - (complex(*check[0]) - complex(*card_a))) > 8:
        return None
    shift = seen_a - factor * complex(*card_a)
    return np.array([[factor.real, -factor.imag, shift.real], [factor.imag, factor.real, shift.imag], [0., 0., 1.]])


def rectify(gray, matrix, box, scale: float, border: int = cv2.BORDER_REPLICATE):
    """Cut a box given in card coordinates out of the picture, straightened."""
    x0, y0, x1, y1 = box
    to_card = np.float64([[1 / scale, 0, x0], [0, 1 / scale, y0], [0, 0, 1]])
    size = int(round((x1 - x0) * scale)), int(round((y1 - y0) * scale))
    return cv2.warpPerspective(gray, matrix @ to_card, size,
                               flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP, borderMode=border)


def outline_shift(first: np.ndarray, second: np.ndarray) -> float:
    """Largest corner movement as a share of the card's height."""
    height = max(1., np.linalg.norm(first[3] - first[0]), np.linalg.norm(second[3] - second[0]))
    return float(np.linalg.norm(first - second, axis=1).max() / height)
