"""Art verification of candidate cards (#626).

OCR and the art index each propose candidate cards; neither alone is reliable on real
webcam frames (foil glare, sleeves, German cards, upside-down cameras). This module
answers one question for a short candidate list: *does the art on the card in front of
the camera match this card's artwork?* It embeds the warped card's art crop (YOLO26l-cls
features, both 0 and 180 degrees) and compares it with every artwork of each candidate.

A missing reference image is fetched through the app's image manager (a few per scan at
most), so cards that were never browsed can still be confirmed. Measured on 49 labelled
real frames against 14,485 references (tools/scan_bench): see VERIFY_MIN_MARGIN.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Calibrated on the labelled real set (see module docstring and the PR benchmark).
VERIFY_MIN_SCORE = 0.72
# Recalibrated on the owner's 14,485 reference images (#626 R1-01): an absolute score is not
# safe (a wrong card reached 0.85 on a degraded frame), the lead over the next card is. Narrow
# leads are accepted only when the printed passcode agrees (ScannerManager._verify_identity).
VERIFY_MIN_MARGIN = 0.055  # held-out safe: 0 wrong across 200 random splits (#626 R2-01)
MAX_FETCHES_PER_SCAN = 4
REF_CACHE_SIZE = 512
CARD_SIZE = (600, 875)
ART_ROI = (50, 110, 500, 490)  # x, y, w, h on CARD_SIZE (CardScanner.roi_art)


@dataclass
class Verdict:
    card_id: Optional[int]
    image_id: Optional[int]
    score: float
    margin: float
    confident: bool
    scores: Dict[int, float] = field(default_factory=dict)  # card_id -> best cosine
    image_ids: Dict[int, int] = field(default_factory=dict)  # card_id -> best artwork id
    rotation: int = 0
    unverifiable: List[int] = field(default_factory=list)  # candidates with no reference image

    def as_dict(self) -> Dict[str, Any]:
        return {
            "card_id": self.card_id, "image_id": self.image_id, "score": round(self.score, 4),
            "margin": round(self.margin, 4), "confident": self.confident, "rotation": self.rotation,
            "scores": {str(k): round(v, 4) for k, v in sorted(self.scores.items(), key=lambda kv: -kv[1])[:5]},
            "unverifiable": self.unverifiable,
        }


def art_crop(card_bgr: Any) -> Any:
    import cv2

    if card_bgr.shape[1] != CARD_SIZE[0] or card_bgr.shape[0] != CARD_SIZE[1]:
        card_bgr = cv2.resize(card_bgr, CARD_SIZE, interpolation=cv2.INTER_AREA)
    x, y, w, h = ART_ROI
    return card_bgr[y:y + h, x:x + w]


class ArtVerifier:
    """Scores candidate cards against the warped card. Thread-safe; reference vectors are cached."""

    def __init__(self, embed: Callable[[Any], Any], images_dir: str = os.path.join("data", "images"),
                 fetch: bool = True):
        self.embed = embed
        self.images_dir = images_dir
        self.fetch = fetch
        # Thresholds (the Debug Lab can change them until restart)
        self.min_score = VERIFY_MIN_SCORE
        self.min_margin = VERIFY_MIN_MARGIN
        self._cache: "OrderedDict[str, Any]" = OrderedDict()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ vectors
    def _vec(self, img: Any) -> Optional[Any]:
        import numpy as np

        v = self.embed(img)
        if v is None:
            return None
        v = np.asarray(v, dtype=np.float32).ravel()
        n = float(np.linalg.norm(v))
        return v / n if n > 0 else None

    def _ref_vec(self, path: str) -> Optional[Any]:
        import cv2

        try:
            key = f"{path}:{os.stat(path).st_mtime_ns}"
        except OSError:
            return None
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        img = cv2.imread(path)
        vec = self._vec(art_crop(img)) if img is not None else None
        with self._lock:
            self._cache[key] = vec
            while len(self._cache) > REF_CACHE_SIZE:
                self._cache.popitem(last=False)
        return vec

    def _ref_path(self, image_id: int) -> Optional[str]:
        for suffix in ("", "_high"):
            p = os.path.join(self.images_dir, f"{image_id}{suffix}.jpg")
            if os.path.exists(p):
                return p
        return None

    def _fetch(self, missing: Dict[int, str]) -> None:
        """Download missing reference artworks (only from a worker thread without an event loop)."""
        if not missing or not self.fetch:
            return
        try:
            asyncio.get_running_loop()
            return  # never block a running event loop
        except RuntimeError:
            pass
        from src.services.image_manager import image_manager

        async def go():
            await asyncio.gather(*(image_manager.ensure_image(iid, url) for iid, url in missing.items()),
                                 return_exceptions=True)
        try:
            asyncio.run(go())
        except Exception as e:  # network errors leave the candidate unverifiable
            logger.warning("Reference fetch failed: %s", e)

    # ------------------------------------------------------------------ verdict
    def verify(self, warped: Any, candidates: Iterable[Tuple[int, List[Tuple[int, Optional[str]]]]],
               min_score: Optional[float] = None, min_margin: Optional[float] = None) -> Verdict:
        """``candidates``: ``[(card_id, [(image_id, url), ...])]`` in priority order."""
        import cv2
        import numpy as np

        cands = []
        seen = set()
        for cid, images in candidates:
            if cid not in seen:
                seen.add(cid)
                cands.append((cid, list(images)))
        missing: Dict[int, str] = {}
        for _cid, images in cands:
            for iid, url in images:
                if self._ref_path(iid) is None and url and len(missing) < MAX_FETCHES_PER_SCAN:
                    missing[iid] = url
        self._fetch(missing)

        queries = []
        for rot, img in ((0, warped), (180, cv2.rotate(warped, cv2.ROTATE_180))):
            q = self._vec(art_crop(img))
            if q is not None:
                queries.append((rot, q))
        scores: Dict[int, float] = {}
        best_image: Dict[int, int] = {}
        best_rot: Dict[int, int] = {}
        unverifiable = []
        for cid, images in cands:
            found = False
            for iid, _url in images:
                path = self._ref_path(iid)
                ref = self._ref_vec(path) if path else None
                if ref is None:
                    continue
                found = True
                for rot, q in queries:
                    s = float(np.dot(q, ref))
                    if s > scores.get(cid, -1.0):
                        scores[cid], best_image[cid], best_rot[cid] = s, iid, rot
            if not found:
                unverifiable.append(cid)
        if not scores:
            return Verdict(None, None, 0.0, 0.0, False, unverifiable=unverifiable)
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        top_id, top = ranked[0]
        margin = top - (ranked[1][1] if len(ranked) > 1 else 0.0)
        min_score = self.min_score if min_score is None else min_score
        min_margin = self.min_margin if min_margin is None else min_margin
        confident = top >= min_score and margin >= min_margin
        return Verdict(top_id, best_image[top_id], top, margin, confident, scores=scores,
                       image_ids=best_image, rotation=best_rot[top_id], unverifiable=unverifiable)
