"""Hands-free capture gate (#626): one capture per card placement.

The browser loop proposes a frame when the card looks settled. This gate decides on the
server whether that frame becomes a scan:

* **sharp** - variance of the Laplacian over the reticle region (refocus frames are soft);
* **cooldown** - at most one capture per ``cooldown_s``;
* **not a duplicate** - the perceptual hash (64-bit DCT pHash of the reticle region) is
  compared with every frame seen since the last capture (the placement), so slow drift
  (refocus, exposure, glare, small shifts) stays "the same card". A frame within
  ``dup_bits`` of the placement is accepted again only after the card has really left
  (the browser reports ``absent_ms`` >= ``leave_ms``) or as a forced copy.

Every decision is kept (``history``) for the Debug Lab. Thresholds were calibrated on the
labelled real frames: see ``tools/scan_bench/gating.py``.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Deque, Dict, Optional

# The browser reticle (see _computeFrameMetrics in src/ui/scan.py): x 22-78 %, y 8-92 %.
RETICLE = (0.22, 0.08, 0.78, 0.92)


@dataclass
class GateConfig:
    min_sharpness: float = 60.0
    cooldown_s: float = 2.0
    dup_bits: int = 10  # of 64; refocus <= 2, exposure/jitter <= 14, other cards median 24
    near_bits: int = 18  # between dup_bits and this, the thumbnail correlation decides
    dup_ncc: float = 0.95  # same card >= 0.93 (p1 0.98); other cards <= 0.96 (p99 0.935)
    leave_ms: float = 800.0


@dataclass
class GateDecision:
    accepted: bool
    reason: str
    trigger: str
    sharpness: float
    phash: str
    distance: Optional[int]
    ncc: Optional[float]
    since_last_s: Optional[float]
    absent_ms: Optional[float]
    at: float = field(default_factory=time.time)

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _reticle(gray: Any) -> Any:
    h, w = gray.shape[:2]
    x0, y0, x1, y1 = RETICLE
    return gray[int(h * y0):int(h * y1), int(w * x0):int(w * x1)]


def sharpness(gray_roi: Any) -> float:
    """Variance of the Laplacian at a fixed 480 px width (resolution-independent)."""
    import cv2

    h, w = gray_roi.shape[:2]
    if w > 0 and w != 480:
        gray_roi = cv2.resize(gray_roi, (480, max(1, int(h * 480 / w))), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray_roi, cv2.CV_64F).var())


def phash64(gray_roi: Any) -> int:
    import cv2
    import numpy as np

    small = cv2.resize(gray_roi, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    d = cv2.dct(small)[:8, :8].flatten()
    med = float(np.median(d[1:]))
    bits = 0
    for i, v in enumerate(d):
        if v > med:
            bits |= 1 << i
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def thumbnail(gray_roi: Any) -> Any:
    """Zero-mean, unit-norm 48x64 thumbnail: the dot product of two is their NCC."""
    import cv2
    import numpy as np

    g = cv2.resize(gray_roi, (48, 64), interpolation=cv2.INTER_AREA).astype(np.float32)
    g = cv2.GaussianBlur(g, (0, 0), 1.0)
    g -= g.mean()
    return g / (float(np.linalg.norm(g)) + 1e-6)


def frame_signature(frame_bgr: Any) -> tuple:
    """``(sharpness, phash, thumbnail)`` of the reticle region of a BGR frame."""
    import cv2

    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY) if frame_bgr.ndim == 3 else frame_bgr
    roi = _reticle(gray)
    return sharpness(roi), phash64(roi), thumbnail(roi)


def _changed_after_motion(previous: Any, current: Any) -> bool:
    """Reject small shifts and localized glare before offering a copy for review.

    Measure typical pixel change in standard deviations after aligning the
    thumbnails. This is only a review trigger, never proof of a physical swap.
    """
    import cv2
    import numpy as np

    if previous is None or current is None or current.shape != (64, 48):
        return False
    a, b = previous * 55, current * 55  # undo unit norm for ECC on 48x64
    try:
        _, warp = cv2.findTransformECC(
            a, b, np.eye(2, 3, dtype=np.float32), cv2.MOTION_TRANSLATION,
            (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 15, .01),
        )
        if np.max(np.abs(warp[:, 2])) < 2:
            b = cv2.warpAffine(b, warp, (48, 64), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    except cv2.error:
        # Large changes can defeat registration. Compare the original pair.
        pass

    def standardize(image):
        center = image[3:-3, 3:-3]
        return (center - center.mean()) / max(float(center.std()), 1e-6)

    return float(np.median(np.abs(standardize(a) - standardize(b)))) > .05


class CaptureGate:
    """Thread-safe; one per scan page session."""

    def __init__(self, config: Optional[GateConfig] = None, history: int = 50):
        self.config = config or GateConfig()
        self.history: Deque[GateDecision] = deque(maxlen=history)
        self._placement: Deque[tuple] = deque(maxlen=32)  # (phash, thumbnail) of the current placement
        self._last_at: Optional[float] = None
        self._lock = threading.Lock()
        self.accepted = 0
        self.rejected = 0

    def reset(self) -> None:
        with self._lock:
            self._placement.clear()
            self._last_at = None

    def decide(self, frame_bgr: Any, trigger: str = "", absent_ms: Optional[float] = None,
               now: Optional[float] = None, force: bool = False,
               enqueue: Optional[Callable[[str], bool]] = None) -> GateDecision:
        sharp, h, thumb = frame_signature(frame_bgr)
        return self.decide_signature(sharp, h, thumb, trigger, absent_ms, now, force, enqueue)

    def _same_placement(self, h: int, thumb: Any) -> tuple:
        """``(is_same, min_distance, best_ncc)`` against the frames of the current placement."""
        cfg = self.config
        dist, best_ncc, same = None, None, False
        for ph, pt in self._placement:
            d = hamming(h, ph)
            dist = d if dist is None else min(dist, d)
            if d <= cfg.near_bits and thumb is not None and pt is not None:
                ncc = float((thumb * pt).sum())
                best_ncc = ncc if best_ncc is None else max(best_ncc, ncc)
                same = same or ncc >= cfg.dup_ncc
            same = same or d <= cfg.dup_bits
        return same, dist, best_ncc

    def decide_signature(self, sharp: float, h: int, thumb: Any = None, trigger: str = "",
                         absent_ms: Optional[float] = None, now: Optional[float] = None,
                         force: bool = False,
                         enqueue: Optional[Callable[[str], bool]] = None) -> GateDecision:
        """Commit a placement only after the optional nonblocking enqueue succeeds."""
        cfg = self.config
        now = time.monotonic() if now is None else now
        with self._lock:
            same, dist, ncc = self._same_placement(h, thumb)
            since = (now - self._last_at) if self._last_at is not None else None
            if force:
                ok, reason = True, "forced_copy"
            elif sharp < cfg.min_sharpness:
                ok, reason = False, "blurry"
            elif since is not None and since < cfg.cooldown_s:
                ok, reason = False, "cooldown"
            elif same:
                if absent_ms is not None and absent_ms >= cfg.leave_ms:
                    ok, reason = True, "same_card_again"
                elif (trigger == "settled_after_motion" and ncc is not None and ncc < .9999
                      and _changed_after_motion(self._placement[-1][1], thumb)):
                    # Opt-in stack mode. Motion can be a passing hand. Require
                    # human review, never convert a repeated frame into an add.
                    ok, reason = True, "possible_copy"
                else:
                    ok, reason = False, "duplicate"
            else:
                ok, reason = True, "new_card"
            if ok and enqueue is not None and not enqueue(reason):
                ok, reason = False, "queue_full"
            if ok:
                if reason != "forced_copy":
                    self._placement.clear()
                self._placement.append((h, thumb))
                self._last_at = now
                self.accepted += 1
            else:
                if reason == "duplicate" or (reason == "cooldown" and same):
                    self._placement.append((h, thumb))  # follow drift within the placement
                self.rejected += 1
            d = GateDecision(ok, reason, trigger, round(sharp, 1), f"{h:016x}", dist,
                             None if ncc is None else round(ncc, 3),
                             None if since is None else round(since, 2), absent_ms)
            self.history.append(d)
            return d
