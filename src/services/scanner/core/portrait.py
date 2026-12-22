"""The straightened colour picture of the user's own card. The core makes it; keeping it is the server's job."""
from dataclasses import dataclass
from typing import Optional, Sequence

import cv2
import numpy as np

from .align import CARD_H, CARD_W, Picture, rectify

# 750 x 1095. A full HD camera shows a card about 850 to 950 pixels wide, so more would only be interpolation.
SCALE = 2.8
QUALITY = 88
_RATE_SCALE = 1.4


# Where the edition line stands: x0, y0, x1, y1 as shares of the picture. To show next to the question. At the bottom,
# and on older cards under the picture.
EDITION_PLACES = ((.17, .955, .37, .997), (.08, .708, .36, .758))


@dataclass(frozen=True)
class CardPicture:
    jpeg: bytes                 # carries no metadata: no place, no device, no time
    width: int
    height: int
    colour: bool
    image_id: int               # the catalogue artwork it was straightened with
    capture_id: str             # the camera picture it comes from
    quality: float              # 0 to 1, to compare pictures of the same card
    complete: float = 1.        # share of the card that was in the camera picture; the rest is black


def _rate(gray: np.ndarray, matrix: np.ndarray):
    """(quality, share of the card inside the picture), from a small version: this runs for every frame."""
    small = rectify(gray, matrix, (0, 0, CARD_W, CARD_H), _RATE_SCALE)
    burnt = cv2.blur((small >= 250).astype(np.float32), (7, 7)) > .8
    detail = np.abs(cv2.Laplacian(small, cv2.CV_32F))
    detail[cv2.dilate(burnt.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0] = 0      # its border is no detail
    sharp = float(detail.mean())
    grid = np.stack(np.meshgrid(np.linspace(0, CARD_W, 12), np.linspace(0, CARD_H, 17)), -1).reshape(1, -1, 2)
    x, y = cv2.perspectiveTransform(grid.astype(np.float32), matrix)[0].T
    inside = float(((x >= 0) & (y >= 0) & (x < gray.shape[1]) & (y < gray.shape[0])).mean())
    return round(sharp / (sharp + 10.) * max(0., 1 - 2 * float(burnt.mean())) * inside ** 2, 4), round(inside, 3)


def take(image: np.ndarray, matrix: np.ndarray, image_id: int, capture_id: str,
         better_than: Optional[CardPicture] = None, gray: Optional[np.ndarray] = None) -> Optional[CardPicture]:
    """The picture of a located card, or ``better_than`` unless this one is clearly better."""
    if gray is None:
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    quality, complete = _rate(gray, matrix)
    if better_than is not None and quality <= 1.05 * better_than.quality:
        return better_than
    card = rectify(image, matrix, (0, 0, CARD_W, CARD_H), SCALE, border=cv2.BORDER_CONSTANT)
    ok, data = cv2.imencode(".jpg", card, [cv2.IMWRITE_JPEG_QUALITY, QUALITY])
    if not ok:
        return better_than
    return CardPicture(data.tobytes(), card.shape[1], card.shape[0], card.ndim == 3, image_id, capture_id, quality,
                       complete)


def from_frame(image: np.ndarray, image_ids: Sequence[int], images_dir: str,
               capture_id: str = "") -> Optional[CardPicture]:
    """For a frame kept in review: straighten it once a person has said which card it is.

    ``None`` when the artwork cannot be found. Show the frame itself then, or no scan.
    """
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    where = Picture(gray).locate(image_ids, images_dir)
    return take(image, where.matrix, where.image_id, capture_id) if where else None
