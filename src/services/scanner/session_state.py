"""
Pure-Python Card-Replacement & Duplicate State Machine for Continuous Hands-Free Scanning.

Zero dependency on OpenCV or PyTorch so it can run deterministically in any
environment (including lightweight CI) and be mirrored by the browser HUD loop.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Sequence, Tuple


class ScanSessionState(str, Enum):
    """Deterministic lifecycle states for the hands-free scanner."""

    IDLE = "idle"
    SETTLING = "settling"
    CAPTURE_READY = "capture_ready"
    LOCKED_STATIONARY = "locked_stationary"
    ABSENT_DEBOUNCE = "absent_debounce"
    SWAP_DETECTED = "swap_detected"


class SwapTrigger(str, Enum):
    """Reason a capture was triggered."""

    NONE = "none"
    INITIAL_PRESENT = "initial_present"
    PRESENT_AFTER_ABSENT = "present_after_absent"
    MOTION_BURST = "motion_burst"
    POSE_SHIFT = "pose_shift"
    SUBTLE_VISUAL_SHIFT = "subtle_visual_shift"
    DIFFERENT_CARD_DHASH = "different_card_dhash"
    FORCE_COPY = "force_copy"


@dataclass(frozen=True)
class StateMachineConfig:
    """Calibrated thresholds for 2-frame-debounced replacement detection (P8 v2)."""

    # Frames required for a newly placed card to settle before capture
    settle_frames: int = 2
    # Maximum inter-frame MAD considered "settled" (calm)
    settle_motion_max: float = 5.0

    # Signal 1A: Consecutive absent frames required to unlock (2-frame debounce)
    absent_debounce_frames: int = 2

    # Signal 1B: Inter-frame motion burst (hand occlusion / fast swipe)
    motion_burst_threshold: float = 14.0
    motion_burst_debounce_frames: int = 2

    # Signal 2: Physical pose / position / rotation / scale shift (drop-on-top swap)
    pose_disp_threshold: float = 10.0  # pixels (or >= 0.025 when normalized [0..1])
    pose_disp_norm_threshold: float = 0.025
    pose_angle_threshold: float = 1.5  # degrees
    pose_scale_threshold: float = 0.05  # 5% width/height/aspect delta

    # Signal 3: Subtle visual / illumination / pixel signature shift
    dhash_different_card_threshold: int = 10  # >=10/64 bits = clearly different card
    dhash_subtle_threshold: int = 4  # subtle shift when paired with border/hist delta
    subtle_ncc_threshold: float = 0.085  # 1 - NCC on aligned crop (P8 v2 spec)
    subtle_border_mad_threshold: float = 8.0  # border/edge MAD delta
    subtle_hist_threshold: float = 0.12  # L1 normalized histogram delta
    subtle_glare_p95_threshold: float = 1.05
    subtle_edge_diff_threshold: float = 0.30

    # Temporal debounce for Signal 2 & 3 while locked (suppresses single-frame jitter)
    swap_debounce_frames: int = 2


@dataclass(frozen=True)
class FrameObservation:
    """Lightweight per-frame metrics extracted by the browser HUD or camera pipeline."""

    card_present: bool
    timestamp: float = 0.0
    motion_mad: float = 0.0
    centroid: Optional[Tuple[float, float]] = None
    bbox: Optional[Tuple[float, float, float, float]] = None  # (x, y, w, h)
    angle_deg: Optional[float] = None
    dhash: Optional[int] = None  # 64-bit perceptual difference hash
    ncc_err: Optional[float] = None  # 1 - NCC against locked card (if precomputed)
    border_mad: Optional[float] = None  # border/background-edge MAD delta
    hist_delta: Optional[float] = None  # normalized histogram L1 delta
    glare_p95: Optional[float] = None
    edge_diff: Optional[float] = None
    signature: Optional[Tuple[float, ...]] = None  # optional feature/histogram vector


@dataclass(frozen=True)
class FrameDecision:
    """Deterministic output emitted for every processed frame."""

    should_capture: bool
    state: ScanSessionState
    trigger: SwapTrigger = SwapTrigger.NONE
    hud_badge: str = "Waiting"
    metrics: Dict[str, float] = field(default_factory=dict)


def hamming_distance_64(a: Optional[int], b: Optional[int]) -> int:
    """Computes Hamming distance between two 64-bit integer hashes."""
    if a is None or b is None:
        return 0
    return int((a ^ b) & 0xFFFFFFFFFFFFFFFF).bit_count()


def parse_dhash_hex(hex_str: Optional[str]) -> Optional[int]:
    """Parses a 16-char hex string from client JS into a 64-bit int hash."""
    if not hex_str:
        return None
    try:
        return int(str(hex_str).strip(), 16) & 0xFFFFFFFFFFFFFFFF
    except ValueError:
        return None


def _normalized_cross_correlation_error(
    vec_a: Sequence[float],
    vec_b: Sequence[float],
) -> float:
    """Computes 1 - NCC in [0, 2] between two equal-length float sequences."""
    n = min(len(vec_a), len(vec_b))
    if n == 0:
        return 0.0
    mean_a = sum(vec_a[:n]) / n
    mean_b = sum(vec_b[:n]) / n
    num = 0.0
    den_a = 0.0
    den_b = 0.0
    for i in range(n):
        da = vec_a[i] - mean_a
        db = vec_b[i] - mean_b
        num += da * db
        den_a += da * da
        den_b += db * db
    denom = math.sqrt(den_a * den_b)
    if denom <= 1e-12:
        # Both flat; fall back to L1 mean difference
        return sum(abs(vec_a[i] - vec_b[i]) for i in range(n)) / n
    ncc = max(-1.0, min(1.0, num / denom))
    return 1.0 - ncc


def _angle_delta_deg(a: float, b: float) -> float:
    """Minimal absolute angular difference in degrees in [0, 180]."""
    diff = abs(a - b) % 360.0
    return 360.0 - diff if diff > 180.0 else diff


def _hud_badge_for_state(state: ScanSessionState) -> str:
    mapping = {
        ScanSessionState.IDLE: "Waiting",
        ScanSessionState.SETTLING: "Settling",
        ScanSessionState.CAPTURE_READY: "Captured",
        ScanSessionState.LOCKED_STATIONARY: "Locked — Swap Card",
        ScanSessionState.ABSENT_DEBOUNCE: "Locked — Swap Card",
        ScanSessionState.SWAP_DETECTED: "Captured",
    }
    return mapping.get(state, "Waiting")


class CardReplacementStateMachine:
    """
    Deterministic 2-frame-debounced state machine for continuous hands-free scanning.

    Guarantees:
    - Stationary cards with camera jitter stay in LOCKED_STATIONARY and never double-count.
    - Consecutive identical physical copies are detected automatically via:
        1. PRESENT -> ABSENT (>=2 frames) -> PRESENT, or hand-occlusion motion burst + settle.
        2. Subtle physical pose/position/rotation/scale shift (2-frame debounced).
        3. Subtle visual/illumination/pixel signature shift (dHash + NCC/border/hist/glare, 2-frame debounced).
    - Single-frame flicker or quantization spikes never trigger false double-scans.
    - Manual `+1 Force Copy` override cleanly triggers a capture without breaking lock state.
    """

    def __init__(self, config: Optional[StateMachineConfig] = None):
        self.config = config or StateMachineConfig()
        self.state: ScanSessionState = ScanSessionState.IDLE
        self._locked_baseline: Optional[FrameObservation] = None
        self._pending_unlock_trigger: SwapTrigger = SwapTrigger.INITIAL_PRESENT

        self._settle_count: int = 0
        self._disruption_count: int = 0
        self._disruption_saw_absent: bool = False
        self._disruption_saw_motion: bool = False
        self._swap_candidate_count: int = 0
        self._swap_candidate_trigger: SwapTrigger = SwapTrigger.NONE

        # Session telemetry
        self.total_captures: int = 0
        self.force_copy_count: int = 0
        self.trigger_counts: Dict[str, int] = {}

    def reset(self) -> None:
        """Resets the state machine to IDLE (e.g., on camera stop or session clear)."""
        self.state = ScanSessionState.IDLE
        self._locked_baseline = None
        self._pending_unlock_trigger = SwapTrigger.INITIAL_PRESENT
        self._settle_count = 0
        self._disruption_count = 0
        self._disruption_saw_absent = False
        self._disruption_saw_motion = False
        self._swap_candidate_count = 0
        self._swap_candidate_trigger = SwapTrigger.NONE

    def _record_capture(self, trigger: SwapTrigger) -> None:
        self.total_captures += 1
        key = trigger.value
        self.trigger_counts[key] = self.trigger_counts.get(key, 0) + 1

    def record_external_capture(
        self,
        obs: FrameObservation,
        trigger: SwapTrigger | str = SwapTrigger.INITIAL_PRESENT,
    ) -> FrameDecision:
        """
        Synchronizes Python state-machine lock baseline & telemetry when a capture
        is triggered externally by the mirrored browser hands-free loop.
        """
        if isinstance(trigger, str):
            try:
                resolved_trigger = SwapTrigger(trigger)
            except ValueError:
                resolved_trigger = SwapTrigger.INITIAL_PRESENT
        else:
            resolved_trigger = trigger

        self._locked_baseline = obs
        self._settle_count = 0
        self._disruption_count = 0
        self._disruption_saw_absent = False
        self._disruption_saw_motion = False
        self._swap_candidate_count = 0
        self._swap_candidate_trigger = SwapTrigger.NONE
        self._pending_unlock_trigger = SwapTrigger.INITIAL_PRESENT
        self.state = ScanSessionState.LOCKED_STATIONARY
        self._record_capture(resolved_trigger)
        return FrameDecision(
            should_capture=True,
            state=ScanSessionState.CAPTURE_READY,
            trigger=resolved_trigger,
            hud_badge=_hud_badge_for_state(ScanSessionState.CAPTURE_READY),
            metrics={"motion_mad": obs.motion_mad},
        )

    def force_copy(self, current_obs: Optional[FrameObservation] = None) -> FrameDecision:
        """
        Manual `+1 Force Copy` override for the rare case where an identical card
        was stacked with zero detectable motion, pose, or visual delta.
        """
        self.force_copy_count += 1
        self._record_capture(SwapTrigger.FORCE_COPY)
        if current_obs is not None and current_obs.card_present:
            self._locked_baseline = current_obs
            self.state = ScanSessionState.LOCKED_STATIONARY
        self._swap_candidate_count = 0
        self._disruption_count = 0
        self._disruption_saw_absent = False
        self._disruption_saw_motion = False
        return FrameDecision(
            should_capture=True,
            state=ScanSessionState.CAPTURE_READY,
            trigger=SwapTrigger.FORCE_COPY,
            hud_badge="Captured",
            metrics={"force_copy": 1.0},
        )

    def _evaluate_locked_deltas(
        self, obs: FrameObservation
    ) -> Tuple[SwapTrigger, Dict[str, float]]:
        """
        Evaluates Signal 2 (pose shift) and Signal 3 (subtle visual/pixel shift)
        against the locked baseline.
        """
        base = self._locked_baseline
        if base is None:
            return SwapTrigger.NONE, {}

        cfg = self.config
        metrics: Dict[str, float] = {}

        # --- Signal 2: Pose / Position / Rotation / Scale ---
        pose_triggered = False
        if obs.centroid is not None and base.centroid is not None:
            dx = obs.centroid[0] - base.centroid[0]
            dy = obs.centroid[1] - base.centroid[1]
            disp = math.hypot(dx, dy)
            metrics["disp"] = disp
            is_normalized = (
                0.0 <= obs.centroid[0] <= 1.0
                and 0.0 <= obs.centroid[1] <= 1.0
                and 0.0 <= base.centroid[0] <= 1.0
                and 0.0 <= base.centroid[1] <= 1.0
            )
            thresh = cfg.pose_disp_norm_threshold if is_normalized else cfg.pose_disp_threshold
            if disp >= thresh:
                pose_triggered = True

        if obs.angle_deg is not None and base.angle_deg is not None:
            ang = _angle_delta_deg(obs.angle_deg, base.angle_deg)
            metrics["angle_diff"] = ang
            if ang >= cfg.pose_angle_threshold:
                pose_triggered = True

        if obs.bbox is not None and base.bbox is not None:
            _, _, bw, bh = base.bbox
            _, _, ow, oh = obs.bbox
            if bw > 1e-6 and bh > 1e-6:
                dw = abs(ow - bw) / bw
                dh = abs(oh - bh) / bh
                base_ar = bw / bh
                obs_ar = ow / max(oh, 1e-6)
                dar = abs(obs_ar - base_ar) / max(base_ar, 1e-6)
                scale_delta = max(dw, dh, dar)
                metrics["scale_delta"] = scale_delta
                if scale_delta >= cfg.pose_scale_threshold:
                    pose_triggered = True

        # --- Signal 3: Subtle Visual / Illumination / Pixel Signature ---
        dhash_dist = hamming_distance_64(obs.dhash, base.dhash)
        if obs.dhash is not None and base.dhash is not None:
            metrics["dhash_hamming"] = float(dhash_dist)

        ncc_err = obs.ncc_err
        if ncc_err is None and obs.signature is not None and base.signature is not None:
            ncc_err = _normalized_cross_correlation_error(obs.signature, base.signature)
        if ncc_err is not None:
            metrics["ncc_err"] = float(ncc_err)

        if obs.border_mad is not None:
            metrics["border_mad"] = float(obs.border_mad)
        if obs.hist_delta is not None:
            metrics["hist_delta"] = float(obs.hist_delta)

        if dhash_dist >= cfg.dhash_different_card_threshold:
            return SwapTrigger.DIFFERENT_CARD_DHASH, metrics

        if pose_triggered:
            return SwapTrigger.POSE_SHIFT, metrics

        subtle_visual = False
        if ncc_err is not None and ncc_err >= cfg.subtle_ncc_threshold:
            subtle_visual = True
        if obs.border_mad is not None and obs.border_mad >= cfg.subtle_border_mad_threshold:
            subtle_visual = True
        if obs.hist_delta is not None and obs.hist_delta >= cfg.subtle_hist_threshold:
            subtle_visual = True
        if (
            obs.glare_p95 is not None
            and obs.edge_diff is not None
            and obs.glare_p95 >= cfg.subtle_glare_p95_threshold
            and obs.edge_diff >= cfg.subtle_edge_diff_threshold
        ):
            subtle_visual = True
        if dhash_dist >= cfg.dhash_subtle_threshold and (
            (obs.border_mad is not None and obs.border_mad >= cfg.subtle_border_mad_threshold * 0.5)
            or (obs.hist_delta is not None and obs.hist_delta >= cfg.subtle_hist_threshold * 0.5)
            or (ncc_err is not None and ncc_err >= cfg.subtle_ncc_threshold * 0.6)
        ):
            subtle_visual = True

        if subtle_visual:
            return SwapTrigger.SUBTLE_VISUAL_SHIFT, metrics

        return SwapTrigger.NONE, metrics

    def process_frame(self, obs: FrameObservation) -> FrameDecision:
        """Advances the state machine by one observed frame and returns a FrameDecision."""
        cfg = self.config

        # --- Branch A: Unlocked states (IDLE / SETTLING) ---
        if self.state in (ScanSessionState.IDLE, ScanSessionState.SETTLING):
            if not obs.card_present:
                self.state = ScanSessionState.IDLE
                self._settle_count = 0
                return FrameDecision(
                    should_capture=False,
                    state=ScanSessionState.IDLE,
                    trigger=SwapTrigger.NONE,
                    hud_badge=_hud_badge_for_state(ScanSessionState.IDLE),
                )

            # Card is present; wait for calm settle_frames
            self.state = ScanSessionState.SETTLING
            if obs.motion_mad <= cfg.settle_motion_max:
                self._settle_count += 1
            else:
                self._settle_count = 0

            if self._settle_count >= cfg.settle_frames:
                trigger = self._pending_unlock_trigger
                self._locked_baseline = obs
                self._settle_count = 0
                self._disruption_count = 0
                self._disruption_saw_absent = False
                self._disruption_saw_motion = False
                self._swap_candidate_count = 0
                self._swap_candidate_trigger = SwapTrigger.NONE
                self._pending_unlock_trigger = SwapTrigger.INITIAL_PRESENT
                self.state = ScanSessionState.LOCKED_STATIONARY
                self._record_capture(trigger)
                return FrameDecision(
                    should_capture=True,
                    state=ScanSessionState.CAPTURE_READY,
                    trigger=trigger,
                    hud_badge=_hud_badge_for_state(ScanSessionState.CAPTURE_READY),
                    metrics={"motion_mad": obs.motion_mad},
                )

            return FrameDecision(
                should_capture=False,
                state=ScanSessionState.SETTLING,
                trigger=SwapTrigger.NONE,
                hud_badge=_hud_badge_for_state(ScanSessionState.SETTLING),
                metrics={"motion_mad": obs.motion_mad, "settle_count": float(self._settle_count)},
            )

        # --- Branch B: Locked states (LOCKED_STATIONARY / ABSENT_DEBOUNCE) ---
        # Unified Signal 1 (1A absence + 1B motion burst):
        # Absence and high-motion hand occlusion advance the same 2-frame disruption
        # counter so interleaved sequences like [motion, absent, settled] unlock
        # reliably while single-frame flicker stays suppressed.
        is_absent = not obs.card_present
        is_motion_burst = obs.motion_mad >= cfg.motion_burst_threshold

        if is_absent or is_motion_burst:
            self._disruption_count += 1
            if is_absent:
                self._disruption_saw_absent = True
            if is_motion_burst:
                self._disruption_saw_motion = True
            self._swap_candidate_count = 0

            unlock_threshold = (
                cfg.absent_debounce_frames
                if (self._disruption_saw_absent and not self._disruption_saw_motion)
                else cfg.motion_burst_debounce_frames
                if (self._disruption_saw_motion and not self._disruption_saw_absent)
                else min(cfg.absent_debounce_frames, cfg.motion_burst_debounce_frames)
            )

            if self._disruption_count >= unlock_threshold:
                unlock_trigger = (
                    SwapTrigger.PRESENT_AFTER_ABSENT
                    if (self._disruption_saw_absent and not self._disruption_saw_motion)
                    else SwapTrigger.MOTION_BURST
                )
                self._locked_baseline = None
                self._disruption_count = 0
                self._disruption_saw_absent = False
                self._disruption_saw_motion = False
                self._settle_count = 0
                self._pending_unlock_trigger = unlock_trigger
                self.state = ScanSessionState.IDLE if is_absent else ScanSessionState.SETTLING
                return FrameDecision(
                    should_capture=False,
                    state=self.state,
                    trigger=SwapTrigger.NONE,
                    hud_badge=_hud_badge_for_state(self.state),
                    metrics={"motion_mad": obs.motion_mad},
                )

            self.state = ScanSessionState.ABSENT_DEBOUNCE if is_absent else ScanSessionState.LOCKED_STATIONARY
            return FrameDecision(
                should_capture=False,
                state=self.state,
                trigger=SwapTrigger.NONE,
                hud_badge=_hud_badge_for_state(self.state),
                metrics={"motion_mad": obs.motion_mad, "disruption_count": float(self._disruption_count)},
            )

        # Card is present and below motion burst threshold -> clear disruption debounce
        self._disruption_count = 0
        self._disruption_saw_absent = False
        self._disruption_saw_motion = False
        self.state = ScanSessionState.LOCKED_STATIONARY

        # Only evaluate Signal 2 & 3 on settled frames
        if obs.motion_mad > cfg.settle_motion_max:
            return FrameDecision(
                should_capture=False,
                state=ScanSessionState.LOCKED_STATIONARY,
                trigger=SwapTrigger.NONE,
                hud_badge=_hud_badge_for_state(ScanSessionState.LOCKED_STATIONARY),
                metrics={"motion_mad": obs.motion_mad},
            )

        # Signals 2 & 3: Pose shift or subtle visual/pixel shift (2-frame debounced)
        candidate_trigger, metrics = self._evaluate_locked_deltas(obs)
        if candidate_trigger != SwapTrigger.NONE:
            self._swap_candidate_count += 1
            self._swap_candidate_trigger = candidate_trigger
            if self._swap_candidate_count >= cfg.swap_debounce_frames:
                # Confirmed physical replacement without empty mat!
                self._locked_baseline = obs
                self._swap_candidate_count = 0
                self._swap_candidate_trigger = SwapTrigger.NONE
                self.state = ScanSessionState.LOCKED_STATIONARY
                self._record_capture(candidate_trigger)
                return FrameDecision(
                    should_capture=True,
                    state=ScanSessionState.SWAP_DETECTED,
                    trigger=candidate_trigger,
                    hud_badge=_hud_badge_for_state(ScanSessionState.SWAP_DETECTED),
                    metrics=metrics,
                )
            return FrameDecision(
                should_capture=False,
                state=ScanSessionState.LOCKED_STATIONARY,
                trigger=SwapTrigger.NONE,
                hud_badge=_hud_badge_for_state(ScanSessionState.LOCKED_STATIONARY),
                metrics=metrics,
            )

        # Stationary card confirmed — suppress duplicate
        self._swap_candidate_count = 0
        self._swap_candidate_trigger = SwapTrigger.NONE
        return FrameDecision(
            should_capture=False,
            state=ScanSessionState.LOCKED_STATIONARY,
            trigger=SwapTrigger.NONE,
            hud_badge=_hud_badge_for_state(ScanSessionState.LOCKED_STATIONARY),
            metrics=metrics,
        )


@dataclass
class SessionSlotTracker:
    """Optional binder auto-increment slot tracker (e.g. 3x3 = 9 slots/page)."""

    enabled: bool = False
    page: int = 1
    slot: int = 1
    slots_per_page: int = 9

    def label(self) -> str:
        return f"P{self.page}·S{self.slot}"

    def advance(self) -> str:
        """Advances to the next slot if enabled and returns the new slot label."""
        if not self.enabled:
            return self.label()
        self.slot += 1
        if self.slot > max(1, self.slots_per_page):
            self.slot = 1
            self.page += 1
        return self.label()

    def rewind(self) -> str:
        """Rewinds one slot (e.g. on Undo) if enabled."""
        if not self.enabled:
            return self.label()
        if self.slot > 1:
            self.slot -= 1
        elif self.page > 1:
            self.page -= 1
            self.slot = max(1, self.slots_per_page)
        return self.label()


def atomic_save_json(path: str, payload: Any) -> None:
    """
    Crash-safe atomic JSON write (temp file in same directory + fsync + os.replace).
    Prevents truncation/corruption of scans_temp.json during long sessions.
    """
    abs_path = os.path.abspath(path)
    directory = os.path.dirname(abs_path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".openyugi-tmp-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, abs_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
