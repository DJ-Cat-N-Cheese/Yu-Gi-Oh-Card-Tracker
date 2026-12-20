"""Hands-free capture gate (#626): one capture per card placement.

The browser loop proposes a frame when the card looks settled. This gate decides on the
server whether that frame becomes a scan:

* **sharp** - variance of the Laplacian over the reticle region (refocus frames are soft);
* **cooldown** - at most one capture per ``cooldown_s``;
* **not a duplicate** - compare the reticle hash and registered texture to the
  last accepted placement. Rejected frames never move that reference. A same-art
  copy needs an empty reticle for ``leave_ms`` or an explicit forced copy.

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
    cooldown_s: float = 0.55
    dup_bits: int = 10  # of 64; refocus <= 2, exposure/jitter <= 14, other cards median 24
    near_bits: int = 18  # between dup_bits and this, the thumbnail correlation decides
    dup_ncc: float = 0.985  # shortcut for near-identical frames; glare alone can exceed .95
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
    native_sharpness: Optional[float] = None
    luminance: Optional[float] = None
    detail: Optional[float] = None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _reticle(gray: Any) -> Any:
    h, w = gray.shape[:2]
    x0, y0, x1, y1 = RETICLE
    return gray[int(h * y0):int(h * y1), int(w * x0):int(w * x1)]


def _scaled(gray_roi):
    import cv2

    h, w = gray_roi.shape[:2]
    if w > 0 and w != 480:
        return cv2.resize(gray_roi, (480, max(1, int(h * 480 / w))), interpolation=cv2.INTER_AREA)
    return gray_roi


def sharpness(gray_roi: Any) -> float:
    """Variance of the Laplacian at a fixed 480 px width (resolution-independent)."""
    import cv2

    return float(cv2.Laplacian(_scaled(gray_roi), cv2.CV_32F).var())


def _quality(roi):
    """Distinguish a dim, detailed image from low contrast, sensor noise or blur.

    Laplacian variance drops quadratically with exposure. Compare it to gradient
    energy after light smoothing to measure fine detail independently of gain.
    All measurements use unenhanced camera pixels.
    """
    import cv2
    import numpy as np

    native = float(cv2.Laplacian(roi, cv2.CV_32F).var())
    small = _scaled(roi)
    sharp = float(cv2.Laplacian(small, cv2.CV_32F).var())
    mean = float(small.mean())
    detail = None
    weak = False
    if mean < 130:
        smooth = cv2.GaussianBlur(small.astype(np.float32), (5, 5), .8)
        dx = cv2.Sobel(smooth, cv2.CV_32F, 1, 0)
        dy = cv2.Sobel(smooth, cv2.CV_32F, 0, 1)
        energy = float(np.mean(dx * dx + dy * dy))
        detail = 1000 * float(cv2.Laplacian(smooth, cv2.CV_32F).var()) / max(energy, 1)
        weak = (sharp >= 5 and energy >= 42 and detail >= 6 and
                float(cv2.resize(small, (64, 64), interpolation=cv2.INTER_AREA).std()) >= 6)
    return sharp, native, mean, detail, weak, small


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
    """Zero-mean, unit-norm 144x144 thumbnail: the dot product of two is their NCC."""
    import cv2
    import numpy as np

    g = cv2.resize(gray_roi, (144, 144), interpolation=cv2.INTER_AREA).astype(np.float32)
    g = cv2.GaussianBlur(g, (0, 0), .7)
    g -= g.mean()
    return g / (float(np.linalg.norm(g)) + 1e-6)


def frame_signature(frame_bgr: Any) -> tuple:
    """``(sharpness, phash, thumbnail)`` of the reticle region of a BGR frame."""
    import cv2

    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY) if frame_bgr.ndim == 3 else frame_bgr
    roi = _reticle(gray)
    return sharpness(roi), phash64(roi), thumbnail(roi)


def _landmarks(image):
    """Retain only compact, rotation-invariant landmarks of a scaled reticle."""
    import cv2
    import numpy as np

    if image is None or min(image.shape[:2]) < 128:
        return None
    image = cv2.resize(image, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    detector = cv2.ORB_create(300, nlevels=4, fastThreshold=9)
    points, descriptors = detector.detectAndCompute(image, None)
    if len(points) < 10:
        return None
    scale = np.float32([144 / image.shape[1], 144 / image.shape[0]])
    return np.float32([p.pt for p in points]) * scale, descriptors


def _landmark_poses(first, second):
    """Estimate a larger rotation or shift than optical flow can follow."""
    import cv2
    import numpy as np

    if first is None or second is None:
        return
    points, features = first
    other, targets = second
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(features, targets, k=2)
    matches = [a for a, b in pairs if a.distance < .80 * b.distance]
    if len(matches) < 6:
        return
    src = np.float32([points[m.queryIdx] for m in matches])
    dst = np.float32([other[m.trainIdx] for m in matches])
    # A translated stack may expose only a narrow band of features.
    # A similarity pose cannot shear that band into a different picture.
    # It still has to pass the same multi-tile texture comparison below.
    rigid, support = cv2.estimateAffinePartial2D(src, dst, ransacReprojThreshold=1.5)
    if (rigid is not None and support.sum() >= 6
            and np.max(np.abs(rigid[:2, :2] - np.eye(2))) < .35
            and 24 <= np.max(np.abs(rigid[:, 2])) < 55):
        yield rigid
    if len(matches) < 10:
        return
    warp, inliers = cv2.estimateAffine2D(src, dst, ransacReprojThreshold=1.5)
    if (warp is not None and inliers.sum() >= 10
            and np.max(np.abs(warp[:, :2] - np.eye(2))) < .45
            and np.max(np.abs(warp[:, 2])) < 55):
        yield warp


def _matching_art(previous: Any, current: Any, first=None, second=None) -> bool:
    """Compare local contrast after registering the central picture.

    Desk edges and the shared card frame can dominate a global hash. Track
    texture in the middle, constrain the pose change, then require agreement
    across several tiles so a reflection or a hand can obscure part of the art.
    """
    if previous is None or current is None or current.shape != (144, 144):
        return False

    import cv2
    import numpy as np

    def gray(image):
        return np.clip(image * (144 * 42) + 128, 0, 255).astype(np.uint8)

    a, b = gray(previous), gray(current)
    poses = [b]
    mask = np.zeros_like(a)
    mask[20:124, 32:112] = 255
    points = cv2.goodFeaturesToTrack(a, 100, .015, 5, mask=mask)
    if points is not None and len(points) >= 6:
        tracked, valid, _ = cv2.calcOpticalFlowPyrLK(a, b, points, None, winSize=(15, 15), maxLevel=2)
        keep = valid.ravel() > 0
        if keep.sum() >= 6:
            warp, inliers = cv2.estimateAffine2D(points[keep], tracked[keep], ransacReprojThreshold=2)
            if (warp is not None and inliers.sum() >= 6
                    and np.max(np.abs(warp[:, :2] - np.eye(2))) < .35
                    and np.max(np.abs(warp[:, 2])) < 42):
                poses.append(cv2.warpAffine(b, warp, (144, 144), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP))

    for warp in _landmark_poses(first, second):
        poses.append(cv2.warpAffine(b, warp, (144, 144), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP))
        if points is None or len(points) < 10 or np.max(np.abs(warp[:, 2])) < 24:
            continue
        # Coarse descriptor coordinates may be off by a few pixels on
        # lower-resolution feeds. Refine only local tracks near that pose.
        predicted = cv2.transform(points, warp)
        tracked, valid, _ = cv2.calcOpticalFlowPyrLK(
            a, b, points, predicted.copy(), flags=cv2.OPTFLOW_USE_INITIAL_FLOW,
            winSize=(11, 11), maxLevel=0)
        error = np.linalg.norm((tracked - predicted).reshape(-1, 2), axis=1)
        keep = (valid.ravel() > 0) & (error < 4)
        if keep.sum() < 10:
            continue
        refined, inliers = cv2.estimateAffine2D(points[keep], tracked[keep], ransacReprojThreshold=1.5)
        if (refined is not None and inliers.sum() >= 10
                and np.max(np.abs(refined[:, :2] - np.eye(2))) < .35
                and np.max(np.abs(refined[:, 2])) < 55):
            poses.append(cv2.warpAffine(b, refined, (144, 144), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP))

    def tiles(image, floor=3.):
        cells = image[16:128, 32:112].reshape(7, 16, 5, 16).astype(np.float32)
        cells -= cells.mean(axis=(1, 3), keepdims=True)
        return cells / np.maximum(cells.std(axis=(1, 3), keepdims=True), floor)

    def texture(image):
        # A fixed reflection can light up most of the picture. Compare
        # high-frequency detail independently of the broad illumination.
        gray = image.astype(np.float32)
        return tiles(gray - cv2.GaussianBlur(gray, (0, 0), 1.2), floor=1.)

    baseline = tiles(a)
    edges = texture(a)
    for pose in poses:
        correlation = (baseline * tiles(pose)).mean(axis=(1, 3))
        # Near-identical texture around a localized occlusion survives
        # even when the middle of the picture is entirely washed out.
        agreement = correlation > .76
        # A hand may leave only one strip exposed. Check neighboring
        # interior texture too, so a stationary desk edge is insufficient.
        strip = (correlation > .98).sum(axis=0)
        aligned = agreement.sum(axis=0)
        fine = (edges * texture(pose)).mean(axis=(1, 3))
        if (fine > .50).sum() >= 12 and (fine[1:-1, 1:-1] > .50).sum() >= 5:
            return True
        if (correlation > .94).sum() >= 12 and (fine > .35).sum() >= 12:
            return True
        if ((strip[0] >= 6 and aligned[1] >= 5) or (strip[-1] >= 6 and aligned[-2] >= 5)):
            # An occluder hides detail near the center. A new picture on
            # the same desk retains detail even if the outer strip matches.
            center = np.s_[32:112, 64:80]
            if pose[center].std() < .35 * a[center].std():
                return True
    return False


class CaptureGate:
    """Thread-safe; one per scan page session."""

    def __init__(self, config: Optional[GateConfig] = None, history: int = 50):
        self.config = config or GateConfig()
        self.history: Deque[GateDecision] = deque(maxlen=history)
        self._placement: Optional[tuple] = None  # accepted (phash, thumbnail, landmarks)
        self._soft = None
        self._last_at: Optional[float] = None
        self._lock = threading.Lock()
        self.accepted = 0
        self.rejected = 0
        self.retry_target = None
        self._retried_index = None

    def arm_unknown(self, index, item_id):
        """One additional exposure of the current placement, never a new copy."""
        with self._lock:
            if (self._placement is None or index != self.accepted or not item_id
                    or self.retry_target or self._retried_index == index):
                return False
            self.retry_target = item_id
            return True

    def reset(self) -> None:
        with self._lock:
            self._soft = None
            self._placement = None
            self.retry_target = None
            self._last_at = None

    def decide(self, frame_bgr: Any, trigger: str = "", absent_ms: Optional[float] = None,
               now: Optional[float] = None, force: bool = False,
               enqueue: Optional[Callable[[str], bool]] = None) -> GateDecision:
        import cv2

        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY) if frame_bgr.ndim == 3 else frame_bgr
        roi = _reticle(gray)
        sharp, native, mean, detail, usable, scaled = _quality(roi)
        return self.decide_signature(sharp, phash64(roi), thumbnail(roi), trigger, absent_ms,
                                     now, force, enqueue, native=native, mean=mean, detail=detail,
                                     dim_usable=usable, landmarks=_landmarks(scaled))

    def _same_placement(self, h: int, thumb: Any, landmarks) -> tuple:
        """Compare only to the accepted frame, never a chain of rejected proposals."""
        if self._placement is None:
            return False, None, None
        previous_hash, previous_thumb, previous_landmarks = self._placement
        distance = hamming(h, previous_hash)
        ncc = None
        if previous_thumb is not None and thumb is not None:
            ncc = float((thumb * previous_thumb).sum())
        # Glare and a common card frame can dominate the hash. With texture
        # available, require strong correlation or registered local agreement.
        same_hash = distance <= self.config.dup_bits and ncc is None
        near = (distance <= self.config.near_bits and ncc is not None
                and ncc >= self.config.dup_ncc)
        registered = not near and _matching_art(previous_thumb, thumb, previous_landmarks, landmarks)
        return same_hash or near or registered, distance, ncc

    def decide_signature(self, sharp: float, h: int, thumb: Any = None, trigger: str = "",
                         absent_ms: Optional[float] = None, now: Optional[float] = None,
                         force: bool = False,
                         enqueue: Optional[Callable[[str], bool]] = None, *,
                         native=None, mean=None, detail=None, dim_usable=False, landmarks=None) -> GateDecision:
        """Commit a placement only after the optional nonblocking enqueue succeeds."""
        cfg = self.config
        now = time.monotonic() if now is None else now
        with self._lock:
            same, dist, ncc = self._same_placement(h, thumb, landmarks)
            since = (now - self._last_at) if self._last_at is not None else None
            # A brief placement may stay soft through the entire focus cycle.
            # Require two matching, well-lit proposals clearly distinct from
            # the accepted placement. Neither rejection moves the duplicate lock.
            previous = self._soft
            self._soft = None
            if (not force and not same and dist is not None and dist > cfg.near_bits
                    and ncc is not None and ncc < .94 and 20 <= sharp < cfg.min_sharpness <= 60
                    and mean is not None and mean >= 75 and detail is not None and detail >= 3.5
                    and not dim_usable and trigger == "settled_after_motion"):
                self._soft = now, h, thumb
                if (previous is not None and .12 <= now - previous[0] <= .6
                        and hamming(h, previous[1]) <= 4
                        and float((thumb * previous[2]).sum()) >= .985):
                    # Use the existing mandatory review path for weak detail.
                    dim_usable = True
                    self._soft = None
            if force:
                ok, reason = True, "forced_copy"
            elif (sharp < cfg.min_sharpness and not (dim_usable and cfg.min_sharpness <= 60)) or (
                    mean is not None and mean < 75 and not dim_usable):
                ok, reason = False, "blurry"
            elif since is not None and since < cfg.cooldown_s:
                ok, reason = False, "cooldown"
            elif same:
                if absent_ms is not None and absent_ms >= cfg.leave_ms:
                    ok, reason = True, "same_card_again"
                elif self.retry_target and enqueue is not None:
                    ok, reason = True, "unknown_retry"
                else:
                    ok, reason = False, "duplicate"
            elif (ncc is not None and ncc >= .75 and dist is not None
                  and (ncc >= .90 or dist <= cfg.dup_bits
                       or (trigger == "settled_after_motion" and dist <= cfg.near_bits))):
                # Similar framing with conflicting local texture. Always
                # review a hash collision. Stack mode extends this to near
                # matches after motion. The worker may subsequently prove a
                # different identity and artwork on adjacent page captures.
                ok, reason = True, "possible_copy"
            else:
                ok, reason = True, "new_card"
            if ok and reason != "unknown_retry" and (sharp < cfg.min_sharpness or (mean is not None and mean < 60)):
                reason = "dim_possible_copy" if reason == "possible_copy" else "dim_review"
            if ok and enqueue is not None and not enqueue(reason):
                ok, reason = False, "queue_full"
            if ok and reason == "unknown_retry":
                # Keep the original spatial anchor and physical count.
                self._retried_index = self.accepted
                self.retry_target = None
            elif ok:
                self.retry_target = None
                self._placement = (h, thumb, landmarks)
                self._last_at = now
                self.accepted += 1
            else:
                self.rejected += 1
            d = GateDecision(ok, reason, trigger, round(sharp, 1), f"{h:016x}", dist,
                             None if ncc is None else round(ncc, 3),
                             None if since is None else round(since, 2), absent_ms,
                             native_sharpness=None if native is None else round(native, 1),
                             luminance=None if mean is None else round(mean, 1),
                             detail=None if detail is None else round(detail, 2))
            self.history.append(d)
            return d
