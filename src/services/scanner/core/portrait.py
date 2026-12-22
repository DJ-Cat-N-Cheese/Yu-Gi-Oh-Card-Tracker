"""The straightened colour picture of the user's own card. The core makes it; keeping it is the server's job."""
from dataclasses import dataclass
from typing import Optional, Sequence

import cv2
import numpy as np

from .align import CARD_H, CARD_W, Picture, rectify

# 750 x 1095. A full HD camera shows a card about 850 to 950 pixels wide, so more would only be interpolation.
SCALE = 2.8
QUALITY = 88


@dataclass(frozen=True)
class CardPicture:
    jpeg: bytes                 # carries no metadata: no place, no device, no time
    width: int
    height: int
    colour: bool
    image_id: int               # the catalogue artwork it was straightened with
    capture_id: str             # the camera picture it comes from
    quality: float              # 0 to 1, to compare pictures of the same card


def _quality(card: np.ndarray) -> float:
    """Sharp and free of reflections. Both count, because a sharp picture can be half white."""
    gray = card if card.ndim == 2 else cv2.cvtColor(card, cv2.COLOR_BGR2GRAY)
    burnt = cv2.blur((gray >= 250).astype(np.float32), (13, 13)) > .8
    detail = np.abs(cv2.Laplacian(gray, cv2.CV_32F))
    detail[cv2.dilate(burnt.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0] = 0      # its border is no detail
    sharp = float(detail.mean())
    return round(sharp / (sharp + 6.) * max(0., 1 - 2 * float(burnt.mean())), 4)


def take(image: np.ndarray, matrix: np.ndarray, image_id: int, capture_id: str,
         better_than: Optional[CardPicture] = None) -> Optional[CardPicture]:
    """The picture of a located card, or ``better_than`` when that one is at least as good."""
    card = rectify(image, matrix, (0, 0, CARD_W, CARD_H), SCALE)
    quality = _quality(card)
    if better_than is not None and better_than.quality >= quality:
        return better_than
    ok, data = cv2.imencode(".jpg", card, [cv2.IMWRITE_JPEG_QUALITY, QUALITY, cv2.IMWRITE_JPEG_OPTIMIZE, 1])
    if not ok:
        return better_than
    return CardPicture(data.tobytes(), card.shape[1], card.shape[0], card.ndim == 3, image_id, capture_id, quality)


def from_frame(image: np.ndarray, image_ids: Sequence[int], images_dir: str,
               capture_id: str = "") -> Optional[CardPicture]:
    """For a frame kept in review: straighten it once a person has said which card it is.

    ``None`` when the artwork cannot be found. Show the frame itself then, or no scan.
    """
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    where = Picture(gray).locate(image_ids, images_dir)
    return take(image, where.matrix, where.image_id, capture_id) if where else None
