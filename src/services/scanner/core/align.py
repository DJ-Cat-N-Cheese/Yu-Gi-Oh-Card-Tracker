"""Find a known card in a picture by its artwork, and with it the place of every printed line."""
import functools
import os
from dataclasses import dataclass, replace
from typing import Iterable, Optional, Tuple

import cv2
import numpy as np

# Card coordinates used throughout the core: the catalogue pictures' own size.
CARD_W, CARD_H = 268, 391
_REF_W, _REF_H = 400, 583
_ART = (48, 106, 350, 407)          # x0, y0, x1, y1 of the illustration in _REF units
_FEATURES = 2500


@dataclass(frozen=True)
class Placement:
    matrix: np.ndarray              # card coordinates -> picture pixels
    inliers: int
    image_id: int
    others: Tuple[int, ...] = ()    # artworks of the card that fit nearly as well or have no local picture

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

    def _fit(self, reference, strong) -> Optional[Tuple[np.ndarray, int]]:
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
        if cv2.contourArea(cv2.convexHull(inliers)) < 10000:
            return None
        outline = cv2.perspectiveTransform(
            np.float32([[[0, 0], [_REF_W, 0], [_REF_W, _REF_H], [0, _REF_H]]]), matrix)[0]
        sides = np.linalg.norm(outline - np.roll(outline, 1, axis=0), axis=1)
        if (not np.isfinite(outline).all() or not cv2.isContourConvex(outline)
                or sides.min() < 200 or sides.max() > 2.4 * sides.min()):
            return None
        return matrix @ np.diag([_REF_W / CARD_W, _REF_H / CARD_H, 1.]), int(mask.sum())

    def locate(self, image_ids: Iterable[int], images_dir: str) -> Optional[Placement]:
        """The best placement over all artworks of a card. Never downloads a picture.

        Artworks of one card are often recoloured or redrawn: every one is
        compared, and those not ruled out are named in ``others``.
        """
        image_ids = list(image_ids)
        best, fits, missing = None, {}, set()
        for strong in (False, True):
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
                    best = Placement(found[0], found[1], image_id)
                if found:
                    fits[image_id] = max(found[1], fits.get(image_id, 0))
            if best:
                near = {i for i, inliers in fits.items() if best.inliers < 1.5 * inliers} | missing
                return replace(best, others=tuple(sorted(near - {best.image_id})))
        return None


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
