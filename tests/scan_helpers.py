"""A scan session with fictional cards and a scanner that says what the test wants."""

from __future__ import annotations

import io
import threading
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from src.core.models import ApiCard
from src.services.review_desk import ReviewDesk
from src.services.scan_core import ScanCore
from src.services.scan_session import ScanSession
from tests import lock_order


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


class ReaderUnavailable(RuntimeError):
    code = "no_reader"


class EngineError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def value(content: Any = None, state: str = "certain", options: Tuple[Any, ...] = ()) -> Any:
    return SimpleNamespace(value=content, state=state if content is not None else "unknown", options=options)


def seen(item_id: str = "a", reason: Optional[str] = None, **changes: Any) -> Any:
    """A card as the core reports it; without a ``reason`` everything is certain."""
    fields: Dict[str, Any] = dict(
        id=item_id, state="needs_review" if reason else "ready", reason=reason, card_id=1, name="Test Dragon", image_id=1, variant_id=None,
        set_code=value("AAA-EN001"), rarity=value("Ultra Rare"), language=value("EN"), first_edition=value(False), read_code=None,
        evidence=("name", "artwork", "set_code"), repeats=None)
    return SimpleNamespace(**{**fields, **changes})


def frame(item_id: Optional[str] = "a", **changes: Any) -> Any:
    return SimpleNamespace(**{**dict(type="frame", item=None, item_id=item_id, accepted=True, reason=None, more=False, after=0.0), **changes})


def shows(card: Any, **changes: Any) -> List[Any]:
    return [frame(card.id, **changes), SimpleNamespace(type="item", item=card, item_id=card.id)]


class FakeEngine:
    """Answers with ``answers`` in turn; an exception is raised, and a function is asked with the meta."""

    def __init__(self) -> None:
        self.answers: List[Any] = []
        self.metas: List[Meta] = []
        self.told: List[Tuple[Any, ...]] = []
        self.status = "ready"

    def add_frame(self, _image: Any, meta: Meta) -> List[Any]:
        self.metas.append(meta)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer(meta) if callable(answer) else answer

    def picture(self, item_id: str) -> Any:
        return SimpleNamespace(jpeg=b"\xff\xd8\xffstraight " + item_id.encode())

    def details(self) -> Dict[str, Any]:
        return {"status": self.status, "message": None, "reader": "test"}

    def __getattr__(self, name: str) -> Any:
        if name not in ("forget", "clear", "catalog_changed", "stop", "remember"):
            raise AttributeError(name)
        return lambda *values: self.told.append((name, *values))


def card(card_id: int, name: str, *printings: Tuple[Any, ...], images: Tuple[int, ...] = ()) -> ApiCard:
    return ApiCard(
        id=card_id, name=name, type="Effect Monster", frameType="effect", desc="",
        card_images=[{"id": i, "image_url": "", "image_url_small": ""} for i in images or (card_id,)],
        card_sets=[{"set_name": "Alpha", "set_code": code, "set_rarity": rarity, "variant_id": f"{code}-{rarity}-{image}", "card_image_id": image}
                   for code, rarity, image in printings])


def catalog() -> Dict[str, List[ApiCard]]:
    return {"en": [
        card(1, "Test Dragon", ("AAA-EN001", "Ultra Rare", 1), ("AAA-EN001", "Common", 1), ("BBB-EN007", "Rare", 1), ("BBB-EN007", "Rare", 11),
             images=(1, 11)),
        card(2, "Test Trap", ("AAA-EN002", "Common", 2)),
        card(3, "Test Twins", ("CCC-EN003", "Common", None), images=(3, 33)),
    ]}


def jpeg(shade: int = 0) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (300, 300), (shade * 20 % 256, 90, 40)).save(out, "JPEG")
    return out.getvalue()


class Scanner:
    """The session under test, driven step by step instead of by its thread."""

    def __init__(self, folder: Any, **options: Any) -> None:
        self.folder, self.options, self.count = folder, options, 0
        self.start()

    def start(self) -> None:
        """Also a restart: nothing survives but the files."""
        self.engine = FakeEngine()
        core = ScanCore(SimpleNamespace(_cards_cache=catalog()), make_engine=lambda *_a, **_k: self.engine)
        core._meta_type = lambda: Meta  # type: ignore[method-assign]
        self.session = lock_order.watch(ScanSession(str(self.folder / "scans"), str(self.folder / "scan_frames"), core=core, start_worker=False, **self.options))
        self.desk = ReviewDesk(self.session, catalog, self.options.get("old_queue", lambda: None))

    def send(self, *, capture_id: Optional[str] = None, **meta: Any) -> Dict[str, Any]:
        self.count += 1
        return self.session.submit(capture_id or f"c{self.count}", jpeg(self.count), meta, "phone")

    def scan(self, answer: Any, **meta: Any) -> None:
        self.engine.answers.append(answer)
        assert self.send(**meta)["accepted"]
        self.work()

    def work(self) -> None:
        while self.session.step():
            pass

    def items(self, state: Optional[str] = None) -> List[Any]:
        return [item for item in self.session.state.items.values() if state in (None, item.state)]


def in_threads(*calls: Any) -> List[Any]:
    """Run at the same moment; results or errors in order."""
    results: List[Any] = [None] * len(calls)
    ready = threading.Barrier(len(calls))

    def run(place: int, call: Any) -> None:
        ready.wait()
        try:
            results[place] = call()
        except Exception as error:
            results[place] = error

    threads = [threading.Thread(target=run, args=pair) for pair in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results
