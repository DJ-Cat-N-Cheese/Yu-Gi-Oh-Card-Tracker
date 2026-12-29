"""Notice a new card although the camera moves. The reference for the page's own code.

A hand-held camera moves all the time, so movement of the picture says
nothing. The device remembers what the card area looked like and finds that
content again in every picture. Three things can happen: it is still there
(same card, wherever the camera points), part of it is hidden (a hand), or it
is gone (another card).

A lamp in the hand, its reflection, a shadow or the exposure of the camera
change how bright a place is, not what is printed there. So content is
compared after every place was set against its own surroundings (``even``).

Everything here is plain arithmetic on 135 x 240 gray cells, so the browser
can do the same. The outline comes from the server once a card is located;
until then the guide frame stands in. Looking for the card's edges instead was
tried and fails on piles, sleeves and dark borders.
"""
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Optional, Tuple

import cv2
import numpy as np

WIDTH, HEIGHT = 135, 240
GRID_W, GRID_H = 20, 28
GUIDE = np.array([[16., 18.], [119., 18.], [119., 168.], [16., 168.]])


def sample(gray, x, y):
    x, y = np.clip(x, 0, WIDTH - 1.001), np.clip(y, 0, HEIGHT - 1.001)
    left, top = x.astype(np.int32), y.astype(np.int32)
    fx, fy = x - left, y - top
    return ((gray[top, left] * (1 - fx) + gray[top, left + 1] * fx) * (1 - fy)
            + (gray[top + 1, left] * (1 - fx) + gray[top + 1, left + 1] * fx) * fy)


def soften(gray):
    """3 x 3 mean."""
    padded = np.pad(gray.astype(np.float32), 1, mode="edge")
    rows = padded[:-2] + padded[1:-1] + padded[2:]
    return (rows[:, :-2] + rows[:, 1:-1] + rows[:, 2:]) / 9.


def even(gray):
    """What light does not change: each cell against its surroundings, in units of what varies there.

    A little blurred before, so that a blurred picture still matches a sharp one, and one that was turned is found."""
    soft, around = soften(soften(gray)), dict(ksize=(21, 21), borderType=cv2.BORDER_REPLICATE)
    middle = cv2.boxFilter(soft, -1, **around)
    spread = np.sqrt(np.maximum(0., cv2.boxFilter(soft * soft, -1, **around) - middle ** 2))
    return 40. * (soft - middle) / (spread + 3. + .05 * middle)      # noise of an even place stays small


@dataclass(frozen=True)
class Found:
    outline: np.ndarray
    match: float            # correlation of the remembered content with what is there now, -1 to 1
    hidden: float           # share of cells that look different although the rest fits


class Patch:
    """The content of one outline, found again after shift, turn and change of size. All pictures as ``even`` gives them."""

    def __init__(self, picture: np.ndarray, outline: np.ndarray):
        self.outline = np.asarray(outline, float)
        a, b, c, d = self.outline
        # A little inside the border, so that a loose outline does not remember the table.
        u, v = np.meshgrid(np.linspace(.06, .94, GRID_W), np.linspace(.05, .95, GRID_H))
        points = (a + u[..., None] * (b - a)) * (1 - v[..., None]) + (d + u[..., None] * (c - d)) * v[..., None]
        self.centre = self.outline.mean(0)
        self.x, self.y = (points - self.centre).reshape(-1, 2).T
        self.values = sample(picture, self.x + self.centre[0], self.y + self.centre[1])
        gx = (sample(picture, self.x + self.centre[0] + 1, self.y + self.centre[1])
              - sample(picture, self.x + self.centre[0] - 1, self.y + self.centre[1])) / 2
        gy = (sample(picture, self.x + self.centre[0], self.y + self.centre[1] + 1)
              - sample(picture, self.x + self.centre[0], self.y + self.centre[1] - 1)) / 2
        # Change of the cells for: shift x, shift y, size, turn, brightness, contrast.
        self.slope = np.stack([gx, gy, gx * self.x + gy * self.y, gy * self.x - gx * self.y,
                               np.ones_like(gx), self.values - self.values.mean()], 1)
        self.contrast = float(self.values.std())

    def _read(self, picture, pose):
        dx, dy, size, turn = pose
        return sample(picture, self.centre[0] + dx + size * self.x - turn * self.y,
                      self.centre[1] + dy + size * self.y + turn * self.x)

    @staticmethod
    def _alike(a, b):
        a, b = a - a.mean(), b - b.mean()
        return float((a * b).sum() / max(1e-6, np.sqrt((a * a).sum() * (b * b).sum())))

    def find(self, picture: np.ndarray, start=(0., 0., 1., 0.), reach: int = 12) -> "tuple[Found, tuple]":
        # Coarse: every fourth cell on a grid of shifts around the last place.
        few = slice(None, None, 3)
        best = -2., start
        for sx in range(-reach, reach + 1, 3):
            for sy in range(-reach, reach + 1, 3):
                pose = start[0] + sx, start[1] + sy, start[2], start[3]
                there = sample(picture, self.centre[0] + pose[0] + pose[2] * self.x[few] - pose[3] * self.y[few],
                               self.centre[1] + pose[1] + pose[2] * self.y[few] + pose[3] * self.x[few])
                alike = self._alike(there, self.values[few])
                if alike > best[0]:
                    best = alike, pose
        pose = best[1]
        # Fine: least squares; cells that fit badly (hand, reflection) lose their say.
        for _ in range(8):
            error = self._read(picture, pose) - self.values
            spread = max(4., 1.5 * float(np.median(np.abs(error - np.median(error)))))
            weight = 1 / (1 + ((error - np.median(error)) / spread) ** 2)
            left = (self.slope * weight[:, None]).T @ self.slope + np.eye(6) * 1e-3
            step = np.linalg.solve(left, (self.slope * weight[:, None]).T @ error)
            # The picture moved by ``step`` relative to the remembered one: go there with the opposite sign.
            dx, dy, size, turn = pose
            pose = (dx - size * step[0] + turn * step[1], dy - size * step[1] - turn * step[0],
                    float(np.clip(size * (1 - step[2]) + turn * step[3], .5, 2.)),
                    float(np.clip(turn * (1 - step[2]) - size * step[3], -.8, .8)))
            if abs(step[0]) + abs(step[1]) < .02:
                break
        there = self._read(picture, pose)
        gain, offset = self._light(there)
        error = np.abs(there - offset - gain * self.values)
        hidden = float((error > max(12., .55 * gain * self.contrast)).mean())
        x, y = (self.outline - self.centre).T
        outline = np.stack([self.centre[0] + pose[0] + pose[2] * x - pose[3] * y,
                            self.centre[1] + pose[1] + pose[2] * y + pose[3] * x], 1)
        return Found(outline, self._alike(there, self.values), hidden), pose

    def _light(self, there):
        """Brightness and contrast of the part that fits: from the better half of the cells."""
        gain, offset = 1., float(np.median(there - self.values))
        for _ in range(3):
            error = np.abs(there - offset - gain * self.values)
            good = error <= np.median(error)
            a, b = self.values[good], there[good]
            spread = float(((a - a.mean()) ** 2).sum())
            gain = float(np.clip(((a - a.mean()) * (b - b.mean())).sum() / max(1e-6, spread), .3, 3.))
            offset = float(b.mean() - gain * a.mean())
        return gain, offset


@dataclass(frozen=True)
class Step:
    """What the device knows after one picture."""
    placement: int                      # goes up when a card was put down
    new: bool                           # this picture starts a placement: send one
    steady: bool
    covered: float                      # largest hidden share since the last placement
    outline: np.ndarray
    began: Optional[str] = None         # with ``new``: "moved" or "laid", if that is certain; see ``_Movement``


def printed(gray: np.ndarray) -> float:
    """Share of the guide in which something is printed. A hand or an empty table is smooth."""
    (left, top), _, (right, bottom), _ = GUIDE.astype(int)
    part = gray[top:bottom, left:right].astype(np.float32)
    detail = np.abs(4 * part[1:-1, 1:-1] - part[:-2, 1:-1] - part[2:, 1:-1] - part[1:-1, :-2] - part[1:-1, 2:])
    height, width = (size // 10 * 10 for size in detail.shape)
    return float((detail[:height, :width].reshape(height // 10, 10, width // 10, 10).mean((1, 3)) > 6).mean())


def foreign(gray: np.ndarray, picture: np.ndarray, *known: np.ndarray) -> float:
    """Share of the guide that is printed and shows nothing of the ``known`` pictures, not even a little beside it.

    ``picture`` is ``even(gray)``, and the known ones are given like that."""
    (left, top), _, (right, bottom), _ = GUIDE.astype(int)
    detail = _tiles(np.abs(4 * gray[1:-1, 1:-1] - gray[:-2, 1:-1] - gray[2:, 1:-1] - gray[1:-1, :-2] - gray[1:-1, 2:]),
                    left, top, right, bottom).mean((1, 3)) > 6
    here, best = _flat(_tiles(picture, left, top, right, bottom)), np.full(detail.shape, -1.)
    for one in known:
        for dy in (-2, 0, 2):
            for dx in (-2, 0, 2):
                there = _flat(_tiles(one, left + dx, top + dy, right + dx, bottom + dy))
                best = np.maximum(best, (here * there).sum((1, 3)))
    return float((detail & (best < .6)).mean())


def _tiles(values, left, top, right, bottom, size=10):
    rows, columns = (bottom - top) // size, (right - left) // size
    return values[top:top + rows * size, left:left + columns * size].reshape(rows, size, columns, size).astype(np.float64)


def _flat(tiles):
    """Without brightness and contrast: only the pattern counts."""
    tiles = tiles - tiles.mean((1, 3), keepdims=True)
    return tiles / np.maximum(1e-6, np.sqrt((tiles ** 2).sum((1, 3), keepdims=True)))


def _follow(card: Patch, picture: np.ndarray, pose) -> "tuple[Found, tuple]":
    """From its last place; after a jerk of the hand further around. The place stays if it is not seen."""
    found, now = card.find(picture, pose)
    if found.match < PlacementFollower.GONE:
        again, other = card.find(picture, reach=24)
        if again.match > found.match:
            found, now = again, other
    return found, now if found.match >= PlacementFollower.GONE else pose


class _Movement:
    """What happened between two pictures at rest: was the card only moved, or one more laid on it, also if it is the same?

    The card before is followed forwards and the one that lies there now backwards. A hand that pushes a card leaves
    most of it in view, so at every moment one of the two is seen. A card that is laid down hides the one below, which
    does not move, and is itself still tilted, blurred and far away then: for some pictures neither is seen, but print
    that lies in no picture at rest. If a hand covered everything for a moment, nobody knows what it did there. A card
    that was lifted or pushed away before it was out of sight may be the one that lies there now, and so may one that
    lies exactly where it lay. One that lies on the very same spot and looks the same is the same: something was only
    carried over it.
    """
    SEEN = .72                          # correlation: this card, wherever it is
    CLEAR = .9                          # at least this alike: nothing lies over it
    HAND = .1                           # strange print: with less, nobody laid a card down
    CARD = .5, .25, .2                  # and with so much somebody did, if neither was seen in 0, 1, or 2 and more pictures.
    #                                     The band of a lamp lies on every card alike, so with one few pictures show neither.
    #                                     Fitted on five recordings; a sixth, not used for it, was the only independent check
    THERE = .97, 1.5                    # as alike and as near: nobody touched it
    # After what looked like laying a card down, the card from before may lie there untouched, with something only carried
    # over it: on the very same spot and turn (cameras' noise .1 cells), looking the same (.83 and more, also when the
    # light changed). One laid down by hand lies 2 cells off or more; a different one looks alike with .65 at most.
    SAME_SPOT = .8, .5                  # alike and near: it is that card
    LIKE_IT = .75                       # in between, within THERE: it may be either, nothing is said
    STAYED = 2.                         # cells: not moved before it was out of sight
    SMOOTH = .15                        # printed share of the guide: with less, a hand covers everything
    LONGEST = 45

    def __init__(self, card: Patch, picture: np.ndarray):
        self.card, self.rest = card, picture
        self._pose = 0., 0., 1., 0.
        self._pictures: Deque[Tuple[np.ndarray, np.ndarray, float]] = deque()
        self._lost = False              # a picture in which it was not seen is gone from the memory
        self._gone = self._moved = False    # out of sight once; and before that no longer where it lay

    def add(self, gray: np.ndarray, picture: np.ndarray, found: Optional[Found] = None) -> None:
        """``found``: the card in this picture, if the caller has looked for it already."""
        if found is None:
            found, self._pose = _follow(self.card, picture, self._pose)
        self._gone = self._gone or found.match < PlacementFollower.GONE
        self._moved = self._moved or not self._gone and found.match >= self.SEEN and self._shift(found) > self.STAYED
        self._pictures.append((gray, picture, found.match))
        if len(self._pictures) > self.LONGEST:
            self._lost |= self._pictures.popleft()[2] < self.SEEN

    def _shift(self, found: Found) -> float:
        return float(np.abs(found.outline - self.card.outline).max())

    def was(self, now: Patch) -> Optional[str]:
        last = self._pictures[-1][1]
        unseen, over, strange, smooth = 0, 0., 0., False
        first = next((at for at, (_, _, match) in enumerate(self._pictures) if match < self.CLEAR), None)
        pose, together = (0., 0., 1., 0.), first is None    # one picture in which both are seen
        for gray, picture, match in reversed(list(self._pictures)[first:] if first is not None else []):
            found, pose = _follow(now, picture, pose)
            best, together = max(match, found.match), together or min(match, found.match) >= PlacementFollower.GONE
            if best < self.CLEAR:
                print_there = foreign(gray, picture, self.rest, last)
                strange = max(strange, print_there)
                if best < self.SEEN:
                    unseen, over, smooth = unseen + 1, max(over, print_there), smooth or printed(gray) < self.SMOOTH
        found, _ = self.card.find(last, reach=24)
        shift = self._shift(found)
        none, one, more = self.CARD
        if strange >= (one if unseen else none) or unseen > 1 and over >= more:
            if found.match >= self.SAME_SPOT[0] and shift <= self.SAME_SPOT[1]:
                return "moved"
            in_place = found.match >= self.LIKE_IT and shift <= self.THERE[1]
            return None if self._lost or self._moved or smooth or in_place else "laid"
        if not self._gone:
            return "moved"              # followed all the way
        if self._lost or strange >= self.HAND:
            return None                 # nobody knows
        if not unseen:                  # no picture shows how one became the other: then it may be another card
            return "moved" if together or now.find(self.rest, reach=24)[0].match >= PlacementFollower.GONE else None
        return "moved" if found.match >= self.THERE[0] and shift <= self.THERE[1] else None


class PlacementFollower:
    """Feed every second camera picture. Send a frame when ``new``, then the sharpest steady ones."""
    SAME, GONE = .8, .55                # correlation: surely the same content; surely not
    COVERED = .3                        # hidden share that counts as a hand over the card
    CALM = .035                         # movement between two pictures, share of the outline's height
    CONTRAST = 6.                       # an empty, even table has nothing to follow
    PRINTED = .3                        # share of the guide: any card has more, a hand or a table less
    AT_REST = 8                         # pictures in which nothing moved

    def __init__(self, outline: Optional[np.ndarray] = None):
        self._area = GUIDE if outline is None else np.asarray(outline, float)
        self._card: Optional[Patch] = None
        self._pose = 0., 0., 1., 0.
        self._before: Optional[Patch] = None
        self._calm = 0
        self._changed = True
        self._covered = 0.
        self._movement: Optional[_Movement] = None      # since a card lay still, with nothing in front of it
        self.placement = 0

    def located(self, outline: np.ndarray) -> None:
        """The server found the card: use its true outline for the next one."""
        self._area = np.asarray(outline, float)

    def add(self, gray: np.ndarray) -> Step:
        gray = np.asarray(gray, np.float32)
        picture, steady = even(gray), False
        if self._before is not None:
            moved, _ = self._before.find(picture, reach=9)
            height = np.linalg.norm(moved.outline[3] - moved.outline[0])
            shift = np.linalg.norm(moved.outline - self._before.outline, axis=1).max() / max(1., height)
            steady = moved.match >= self.SAME and moved.hidden < .12 and shift < self.CALM
        self._calm = self._calm + 1 if steady else 0
        self._before = Patch(picture, self._area)

        outline = self._area
        if self._card is not None:
            found, self._pose = _follow(self._card, picture, self._pose)
            if found.match >= self.GONE:
                outline = found.outline
                self._covered = max(self._covered, found.hidden)
            else:
                self._covered = 1.
            self._changed = self._changed or self._covered >= self.COVERED
            if self._movement is not None:
                self._movement.add(gray, picture, found if self._movement.card is self._card else None)
        new = self._changed and self._calm >= 2 and self._before.contrast >= self.CONTRAST
        covered, began = self._covered, None
        if new and printed(gray) >= self.PRINTED:       # a hand that lies still is no card
            began = self._movement and self._movement.was(self._before)
            self._movement = _Movement(self._before, picture)
        elif self._movement is not None and not self._changed and self._calm >= self.AT_REST:
            self._movement = _Movement(self._before, picture)    # better than the first picture, where the hand was still there
        if new:
            self.placement += 1
            self._card, self._pose = self._before, (0., 0., 1., 0.)
            self._changed, self._covered, outline = False, 0., self._area
        return Step(self.placement, new, steady, covered, outline, began)


CODE = (.5, .42, .92, .62)     # part of the upright picture: left, top, right, bottom
TILE = 16                      # of the picture at half size


def sharpness(gray: np.ndarray, area: Optional[Tuple[float, float, float, float]] = None) -> float:
    """Detail of a full-size gray picture where the small print is. Moving and unfocused pictures lose it first.

    ``area`` is ``code_area`` of the last answer. Without it the part of the picture where the code of a
    card usually lies is measured, in tiles: 7 of 10 are at least this sharp, so a hard edge or a reflection does not
    count for the rest. Compare values of one card and one area only.
    """
    height, width = gray.shape
    if area is not None:
        x0, y0, x1, y1 = area
        part = gray[int(y0 * height):int(np.ceil(y1 * height)), int(x0 * width):int(np.ceil(x1 * width))]
        if min(part.shape) < 8:
            return 0.
        calm = cv2.GaussianBlur(part.astype(np.float32), (0, 0), 1.)    # noise of a dark picture is no detail
        return float(cv2.Laplacian(calm, cv2.CV_32F)[1:-1, 1:-1].var() / max(4., float(calm.var())))
    x0, y0, x1, y1 = CODE
    part = gray[int(height * y0):int(height * y1):2, int(width * x0):int(width * x1):2].astype(np.float32)
    centre = part[1:-1, 1:-1] * 4
    detail = (centre - part[:-2, 1:-1] - part[2:, 1:-1] - part[1:-1, :-2] - part[1:-1, 2:]) ** 2
    tiles = sorted(float(detail[y:y + TILE, x:x + TILE].mean()) for y in range(0, detail.shape[0], TILE)
                   for x in range(0, detail.shape[1], TILE))
    return tiles[int(.3 * (len(tiles) - 1))]


class SharpestPicture:
    """Which picture of a placement to send. Reading costs the same for a blurred one and brings nothing.

    The first goes out soon, because a soft picture is enough for the name.
    Later ones wait while the camera is still getting sharper, and are always
    the sharpest not sent yet. The core adds up what it reads in all of them.
    """
    FIRST_WAIT, LONGEST_WAIT = .12, 1.2     # seconds
    RISING, POOR = 1.1, .5                  # against the pictures before; against the best one seen

    def __init__(self, keep: int = 8):
        self._waiting: Deque[Tuple[float, float, Any]] = deque(maxlen=keep)
        self._since: Optional[float] = None
        self._sent = 0
        self._last = self._best = 0.
        self._newest: Deque[float] = deque(maxlen=3)

    def add(self, picture: Any, sharp: float, at: float) -> None:
        if self._since is None:
            self._since = at
        self._waiting.append((sharp, at, picture))
        self._newest.append(sharp)
        self._best = max(self._best, sharp)

    def measure_again(self, measure: Callable[[Any], float]) -> None:
        """The place of the code became known: values measured elsewhere do not compare with the new ones."""
        self._waiting = deque(((measure(picture), at, picture) for _, at, picture in self._waiting),
                              maxlen=self._waiting.maxlen)
        self._best = max((one[0] for one in self._waiting), default=0.)
        self._newest.clear()
        self._newest.extend([one[0] for one in self._waiting][-3:])

    def take(self, now: float) -> Optional[Any]:
        """The next picture to send, or None to wait. Ask when the server is free and wants one more."""
        if not self._waiting:
            return None
        start = self._since if not self._sent else self._last
        if self._sent == 0:
            if now - start < self.FIRST_WAIT:
                return None
        best = max(self._waiting, key=lambda one: one[0])
        if self._sent and now - start < self.LONGEST_WAIT and (
                self._getting_sharper() or best[0] < self.POOR * self._best):
            return None
        self._waiting.remove(best)
        self._sent, self._last = self._sent + 1, now
        return best[2]

    def _getting_sharper(self) -> bool:
        newest = self._newest
        return bool(newest) and newest[-1] >= self._best and newest[-1] > self.RISING * newest[0]
