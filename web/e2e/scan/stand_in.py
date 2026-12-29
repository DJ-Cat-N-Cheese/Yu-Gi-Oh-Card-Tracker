"""Stands in for the recognition in the browser tests: the pictures say in twelve black or white blocks what they show.

``fakeCamera.ts`` draws them. Nine blocks are the number of a card of ``demo.py``, three say what is wrong with it.
Everything else is the real scan session, its questions and its saving.
"""

import io
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import numpy as np

CARD, RARITY, BLURRY, UNREADABLE, EDITION, SAME_CARD, NOTHING_CLEAR, SAME_CARD_EDITION = range(8)
GUIDE = (16 / 135, 18 / 240, 119 / 135, 168 / 240)  # left, top, right, bottom of the card in the upright 9:16 part


@dataclass(frozen=True)
class Meta:
    """The fields of the core's ``FrameMeta``."""

    capture_id: str
    sequence: int = 0
    rotation: int = 0
    device: Optional[str] = None
    placement: Optional[str] = None
    covered: Optional[float] = None
    force: bool = False
    at: Optional[float] = None
    item: Optional[str] = None
    began: Optional[str] = None
    watched: bool = False


def _part(value: Any, *options: Any) -> Any:
    return SimpleNamespace(value=value, state="unknown" if value is None else "certain", options=options)


def _card_area(image: Any) -> Any:
    height, width = image.shape[:2]
    crop = min(width, height * 9 / 16)
    left, top = (width - crop) / 2, (height - crop * 16 / 9) / 2
    x0, y0, x1, y1 = (GUIDE[0] * crop, GUIDE[1] * crop * 16 / 9, GUIDE[2] * crop, GUIDE[3] * crop * 16 / 9)
    return image[int(top + y0):int(top + y1), int(left + x0):int(left + x1)]


def _blocks(card: Any) -> int:
    """The blocks stand across the card, between 84 and 90 percent of its height."""
    height, width = card.shape[:2]
    row = card[int(height * 0.855):int(height * 0.885)].mean(axis=(0, 2))
    return sum(1 << place for place in range(12) if row[int(width * (0.05 + (place + 0.5) * 0.075))] > 128)


def _mirrors(card: Any) -> bool:
    """Whether the white bar of a lamp lies across the card. It hides the edition of a card that is clear otherwise."""
    height, width = card.shape[:2]
    return bool(card[int(height * 0.42):int(height * 0.45), int(width * 0.2):int(width * 0.8)].min() > 230)


class StandIn:
    def __init__(self, cards: Any) -> None:
        self._cards, self._ids, self._pictures, self._seen, self._kinds = cards, {}, {}, {}, {}

    def add_frame(self, image: Any, meta: Meta) -> List[Any]:
        area = _card_area(np.rot90(image, -meta.rotation // 90))  # clockwise
        number, kind = _blocks(area) & 511, _blocks(area) >> 9
        if kind == BLURRY:
            return [self._frame(None, accepted=False, reason="blurry", more=True, after=0.3)]
        if kind == UNREADABLE or number == 0:
            return [self._frame(None, accepted=False, reason="not_read")]
        lamp = kind == CARD and _mirrors(area)
        kind = EDITION if lamp else kind
        place = (meta.device, meta.placement or meta.capture_id)
        item_id = self._ids.setdefault(place, meta.item or uuid.uuid4().hex)
        self._pictures[item_id] = area
        self._kinds[item_id] = number, kind
        item = self._item(item_id, number, kind)
        self._seen.setdefault(number, item_id)
        return [self._frame(item_id, light=SimpleNamespace(sharpness=90.0, brightness=20.0, glare=0.1 if lamp else 0.0, advice="move_lamp" if lamp else None)), SimpleNamespace(type="item", item=item, item_id=item_id)]

    def _item(self, item_id: str, number: int, kind: int) -> Any:
        card = next(card for card in self._cards()["en"] if card.id == 1000 + number)
        printing = card.card_sets[0]
        reason = {RARITY: "rarity", EDITION: "edition", SAME_CARD: "same_card", NOTHING_CLEAR: "no_card", SAME_CARD_EDITION: "edition"}.get(kind)
        unclear = kind == NOTHING_CLEAR
        likely, proposal = (), None
        if kind == RARITY and 50 <= number < 60:  # the set code could not be read; two printings are likely
            reason, likely = "set_code", tuple(self._printing(card, step) for step in (1, 0))
        elif kind == RARITY and 60 <= number < 70:  # nothing is certain, but all of it is likely
            reason, proposal = "set_code", self._printing(card, 1, language="EN", first_edition=False, card_id=card.id, exists=True, complete=True)
        no_code = reason == "set_code"
        word_seen = (True,) if 30 <= number < 40 else ()  # of "1st Edition" only the word could be read
        return SimpleNamespace(
            id=item_id, state="needs_review" if reason else "ready", reason=reason, card_id=None if unclear else card.id, name=None if unclear else card.name,
            image_id=None if unclear else card.id, variant_id=None, set_code=_part(None if unclear or no_code else printing.set_code),
            rarity=_part(None, printing.set_rarity, "Common") if unclear or kind == RARITY and not no_code else _part(None) if no_code else _part(printing.set_rarity),
            language=_part(None if unclear else "EN"), first_edition=_part(None, *word_seen) if unclear or no_code or kind in (EDITION, SAME_CARD_EDITION) else _part(False), read_code=None,
            evidence=() if unclear else ("name", "artwork", "set_code"), repeats=self._seen.get(number) if kind in (SAME_CARD, SAME_CARD_EDITION) else None,
            likely=likely, proposal=proposal)

    @staticmethod
    def _printing(card: Any, step: int, **more: Any) -> Any:
        one = card.card_sets[step]
        return SimpleNamespace(variant_id=one.variant_id, set_code=one.set_code, rarity=one.set_rarity, image_id=card.id, owned=False, read=True, **more)

    @staticmethod
    def _frame(item_id: Optional[str], accepted: bool = True, reason: Optional[str] = None, more: bool = False, after: float = 0.0,
               light: Any = None) -> Any:
        return SimpleNamespace(type="frame", item=None, item_id=item_id, accepted=accepted, reason=reason, more=more, after=after, light=light)

    def picture(self, item_id: str) -> Any:
        from PIL import Image

        if item_id not in self._pictures:
            return None
        out = io.BytesIO()
        Image.fromarray(self._pictures[item_id][:, :, ::-1]).save(out, "JPEG", quality=85)
        return SimpleNamespace(jpeg=out.getvalue())

    def confirm_copy(self, item_id: str) -> Any:
        """As the core: the card once more, now that it counts. ``None``: not known."""
        number, kind = self._kinds.get(item_id, (0, 0))
        return self._item(item_id, number, {SAME_CARD: 0, SAME_CARD_EDITION: EDITION}[kind]) if kind in (SAME_CARD, SAME_CARD_EDITION) else None

    def clear(self) -> None:
        """A new list. A card of an earlier one is no longer "scanned before"; the app forgets its picture after a while."""
        self._seen.clear()

    @staticmethod
    def readers() -> Any:
        return "accurate", "fast"

    def set_reader(self, _name: Optional[str]) -> None:
        """Every reader sees the same blocks."""

    def details(self) -> Dict[str, Any]:
        return {"status": "ready", "message": None, "reader": "stand-in"}

    def __getattr__(self, name: str) -> Any:
        if name not in ("forget", "catalog_changed", "stop", "remember"):
            raise AttributeError(name)
        return lambda *_values: None


class NoModel:
    """The files of the second look: a download that never ends, so that nothing is fetched and it can be cancelled."""

    program, total, started = object(), 1_570_092_819, False

    def ready(self) -> bool:
        return False

    def there(self) -> bool:
        return self.started

    def fetch(self, progress: Any, cancelled: Any) -> None:
        from src.services.local_model import Cancelled

        self.started = True
        progress(431_000_000)
        cancelled.wait()
        raise Cancelled

    def delete(self) -> None:
        self.started = False


def install() -> None:
    """Before the app is made: the scan session asks this instead of the scanner."""
    from src.services import scanning

    core = scanning.scanner_pool.core  # the engine of the server, lent to one account at a time (multi-user)
    core._make_engine = lambda cards, *_places, **_options: StandIn(cards)
    core._meta_type = lambda: Meta
    scanning.second_look._files = NoModel()
