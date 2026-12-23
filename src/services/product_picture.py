"""Pictures of sealed products as every page shows them: only the product, without an empty border, as large as needed.

* A plain white background becomes transparent, so that the picture has no box on a dark page.
* A picture of several packs side by side becomes that of the first one.

Both only happen if the edges are found for sure: either the outline has no hollows, as with a pack or a box, or only small
ones, as with an open box, and the product is darker than the background all around it. If neither is true, the search may have run into a white part of the product.
The picture then stays as it is, and so does every one on a machine without OpenCV.
"""

from __future__ import annotations

import io
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image

try:
    import cv2
except ImportError:  # an installation without scanning
    cv2 = None

SIZE = (640, 1040)  # sharp on the set page at double resolution
LARGE = 520  # the middle of width and height that is enough there
WORK = 1600  # nothing is gained by looking for edges in more pixels than this
WHITE = 246  # a background that was saved as JPEG is not quite white
CLEAR = 24  # less alpha than this is nothing, or a shadow
SOLID, OPEN = 0.94, 0.88  # how much of its hull a product covers, and an open box
BITE = 0.05  # of the longer side: the silver ends of a pack can be as white as the background
DARKER, ALL_AROUND = 215, 0.92  # an edge that is this dark for this much of its length is that of the product
PACK = (0.44, 0.66)  # width by height of a booster pack
ALIKE = 0.06
SHADOW = 0.15  # packs side by side can touch at their corners and with their shadows

Box = Tuple[int, int, int, int]  # left, top, right, bottom


def prepare(content: bytes) -> bytes:
    """The picture as WebP. Raises what Pillow raises for one that cannot be read."""
    with Image.open(io.BytesIO(content)) as opened:
        clear = "A" in opened.getbands() or "transparency" in opened.info
        picture = opened.convert("RGBA" if clear else "RGB")
    picture.thumbnail((WORK, WORK), Image.Resampling.LANCZOS)
    picture = picture.convert("RGBA")
    pixels = np.asarray(picture)
    seen = pixels[..., 3] > CLEAR
    if seen.mean() > 0.995:  # no transparent background
        background = _white_around(pixels[..., :3])
        if background is None:
            return _saved(picture)
        packs = _packs(~background)
        solid = not packs and _solid(~background)
        if solid:
            background = ~_closed(~background)
        elif not packs and not (_solid(~background, OPEN) and _sharp(pixels[..., :3], ~background)):  # it stays white, but without an empty border
            box = _bounds(~background)
            return _saved(picture.crop(box) if box else picture)
        picture.putalpha(_soft(~background))
        seen = ~background
    else:
        packs = _packs(seen)
    box = packs[0] if packs else _bounds(seen)
    return _saved(picture.crop(box) if box else picture)


def _saved(picture: Image.Image) -> bytes:
    if picture.getextrema()[3][0] == 255:
        picture = picture.convert("RGB")
    picture.thumbnail(SIZE, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    picture.save(out, "WEBP", quality=88)
    return out.getvalue()


def _white_around(pixels: np.ndarray) -> Optional[np.ndarray]:
    """Where the white background is: all white that hangs together with the edge of the picture. ``None`` without one.
    A product can reach the edges, but not the corners."""
    if cv2 is None:
        return None
    white = (pixels.min(axis=2) >= WHITE).astype(np.uint8)
    if sum(int(white[row, column]) for row in (0, -1) for column in (0, -1)) < 3:
        return None
    framed = np.pad(white, 1, constant_values=1)  # so that it hangs together all around
    _, found = cv2.connectedComponents(framed, connectivity=4)
    return found[1:-1, 1:-1] == found[0, 0]


def _soft(seen: np.ndarray) -> Image.Image:
    """The outline a pixel further in, without the light rim that is left of the background, and smooth."""
    inner = cv2.erode(seen.astype(np.uint8) * 255, np.ones((3, 3), np.uint8), iterations=1, borderValue=0)
    return Image.fromarray(cv2.GaussianBlur(inner, (3, 3), 0))


def _bounds(seen: np.ndarray) -> Optional[Box]:
    rows, columns = np.flatnonzero(seen.any(axis=1)), np.flatnonzero(seen.any(axis=0))
    return (int(columns[0]), int(rows[0]), int(columns[-1]) + 1, int(rows[-1]) + 1) if len(rows) else None


def _solid(seen: np.ndarray, least: float = SOLID) -> bool:
    points = cv2.findNonZero(seen.astype(np.uint8))
    if points is None:
        return False
    outlines, _ = cv2.findContours(seen.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    biggest = max(outlines, key=cv2.contourArea)
    hull = cv2.contourArea(cv2.convexHull(points))
    return hull > 0 and cv2.contourArea(biggest) / hull >= least


def _closed(seen: np.ndarray) -> np.ndarray:
    """Without the bites that the search has taken out of the outline."""
    size = round(max(seen.shape) * BITE) | 1
    room = np.pad(seen.astype(np.uint8), size)
    return cv2.morphologyEx(room, cv2.MORPH_CLOSE, np.ones((size, size), np.uint8))[size:-size, size:-size] == 1


def _sharp(pixels: np.ndarray, seen: np.ndarray) -> bool:
    """Whether what lies three pixels inside the outline is darker than the background."""
    kernel = np.ones((3, 3), np.uint8)
    inside = cv2.erode(seen.astype(np.uint8), kernel, iterations=3, borderValue=1)
    rim = (inside == 1) & (cv2.erode(inside, kernel, borderValue=1) == 0)
    return bool(rim.any()) and float((pixels.min(axis=2)[rim] < DARKER).mean()) >= ALL_AROUND


def quality(content: bytes) -> float:
    """How good a prepared picture looks, from 0 to 1: how large the product is in it, and whether it stands free."""
    with Image.open(io.BytesIO(content)) as picture:
        size = min(1.0, (picture.width * picture.height) ** 0.5 / LARGE)
        if "A" in picture.getbands():
            return size
        corners = [picture.convert("RGB").getpixel((x, y)) for x in (1, picture.width - 2) for y in (1, picture.height - 2)]
    return size * (0.3 if sum(min(corner) >= WHITE - 10 for corner in corners) >= 3 else 0.85)


def _runs(used: np.ndarray, gap: int) -> List[Tuple[int, int]]:
    """The stretches that are used, with at least ``gap`` of nothing between two of them."""
    at = np.flatnonzero(used)
    if not len(at):
        return []
    ends = np.flatnonzero(np.diff(at) > gap)
    return [(int(at[first]), int(at[last]) + 1) for first, last in zip([0, *(ends + 1)], [*ends, len(at) - 1])]


def _packs(seen: np.ndarray) -> List[Box]:
    """The packs of a picture that shows nothing but several of the same shape, in reading order. Else none."""
    if cv2 is None:
        return []
    gap = max(1, round(max(seen.shape) * 0.004))
    boxes: List[Box] = []
    for top, bottom in _runs(seen.mean(axis=1) > SHADOW, gap):
        row = seen[top:bottom]
        for left, right in _runs(row.mean(axis=0) > SHADOW, gap):
            inside = _bounds(row[:, left:right])
            if inside:
                boxes.append((left + inside[0], top + inside[1], left + inside[2], top + inside[3]))
    if len(boxes) < 2:
        return []
    widths, heights = [r - l for l, _, r, _ in boxes], [b - t for _, t, _, b in boxes]
    alike = all(max(sizes) - min(sizes) <= ALIKE * max(sizes) for sizes in (widths, heights))
    shaped = all(PACK[0] <= width / height <= PACK[1] for width, height in zip(widths, heights))
    return boxes if alike and shaped and all(_solid(seen[t:b, l:r]) for l, t, r, b in boxes) else []
