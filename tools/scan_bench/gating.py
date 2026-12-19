"""Capture-gate calibration and placement simulation (#626).

    python -m tools.scan_bench.gating

From each labelled real frame it builds what a webcam sends while one card lies under
it: refocus blur, exposure drift, small shifts, a glare spot, and frames proposed by the
browser loop every ~0.4 s. Placements follow each other (card A, gone, card B, ...), with
some cards placed twice in a row and some swapped without leaving (stacks). It prints
the pHash distances (same card vs different cards), the sharpness floor, and the number
of captures per placement under the gate.
"""
import itertools
import random
from typing import List, Tuple

import cv2
import numpy as np

from src.services.scanner.capture_gate import CaptureGate, frame_signature, hamming
from tools.scan_bench.refs import labelled_frames


def load(path: str) -> np.ndarray:
    f = cv2.imread(path)
    return cv2.resize(f, (1280, 720), interpolation=cv2.INTER_AREA)


def variants(frame: np.ndarray, rng: random.Random, n: int = 8) -> List[Tuple[str, np.ndarray]]:
    """Same card, same placement: what changes between frames while it lies still."""
    out = []
    h, w = frame.shape[:2]
    for i in range(n):
        f = frame.copy()
        kind = ["refocus", "exposure", "shift", "glare", "noise"][i % 5]
        if kind == "refocus":
            f = cv2.GaussianBlur(f, (0, 0), rng.uniform(0.8, 2.5))
        elif kind == "exposure":
            f = cv2.convertScaleAbs(f, alpha=rng.uniform(0.75, 1.25), beta=rng.uniform(-15, 15))
        elif kind == "shift":
            m = np.float32([[1, 0, rng.uniform(-0.01, 0.01) * w], [0, 1, rng.uniform(-0.01, 0.01) * h]])
            f = cv2.warpAffine(f, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
        elif kind == "glare":
            overlay = f.copy()
            cv2.ellipse(overlay, (int(w * rng.uniform(.35, .65)), int(h * rng.uniform(.3, .7))),
                        (int(w * .05), int(h * .07)), 0, 0, 360, (255, 255, 255), -1)
            f = cv2.addWeighted(overlay, 0.3, f, 0.7, 0)
        else:
            f = np.clip(f.astype(np.int16) + np.int16(rng.gauss(0, 1)) +
                        np.random.default_rng(i).normal(0, 4, f.shape).astype(np.int16), 0, 255).astype(np.uint8)
        out.append((kind, f))
    return out


def main() -> None:
    rng = random.Random(626)
    frames = labelled_frames()
    imgs = {p: load(p) for p, _ in frames}
    sigs = {p: frame_signature(imgs[p]) for p, _ in frames}

    same, blur_sharp, sharp_ok = [], [], []
    for p, _ in frames:
        base = sigs[p][1]
        sharp_ok.append(sigs[p][0])
        for kind, f in variants(imgs[p], rng):
            s, h, _ = frame_signature(f)
            same.append(hamming(base, h))
            if kind == "refocus":
                blur_sharp.append(s)
    diff = [hamming(sigs[a][1], sigs[b][1]) for (a, la), (b, lb) in itertools.combinations(frames, 2) if la != lb]
    cfg = CaptureGate().config
    blocked = sum(1 for (a, la), (b, lb) in itertools.combinations(frames, 2) if la != lb and (
        hamming(sigs[a][1], sigs[b][1]) <= cfg.dup_bits or (hamming(sigs[a][1], sigs[b][1]) <= cfg.near_bits and
                                                            float((sigs[a][2] * sigs[b][2]).sum()) >= cfg.dup_ncc)))
    print(f"different-card pairs the gate would call the same card (swap without lifting): "
          f"{blocked}/{len(diff)} = {blocked / len(diff):.1%}")
    print(f"pHash same card: median {np.median(same):.0f}, p95 {np.percentile(same, 95):.0f}, max {max(same)}")
    print(f"pHash different cards: min {min(diff)}, p1 {np.percentile(diff, 1):.0f}, median {np.median(diff):.0f}")
    print(f"sharpness sharp frames: min {min(sharp_ok):.0f}, p10 {np.percentile(sharp_ok, 10):.0f}; "
          f"refocus-blurred: median {np.median(blur_sharp):.0f}, p90 {np.percentile(blur_sharp, 90):.0f}")

    # Placement simulation: every card once, 1 in 5 placed again after leaving, 1 in 5 swapped onto
    # the previous card without leaving (stack). Browser proposes a frame every 0.4 s for 6 s.
    gate = CaptureGate()
    t, placements, counts = 0.0, 0, []
    order = [p for p, _ in frames]
    for i, p in enumerate(order):
        repeats = 2 if i % 5 == 0 else 1
        for r in range(repeats):
            absent = None if (i % 5 == 3 and r == 0) else 1500.0  # swap without leaving
            placements += 1
            before = gate.accepted
            seq = [imgs[p]] + [f for _, f in variants(imgs[p], rng, 15)]
            for k, f in enumerate(seq):
                gate.decide(f, trigger="initial_present" if k == 0 else "settled",
                            absent_ms=absent if k == 0 else 0.0, now=t)
                t += 0.4
            counts.append(gate.accepted - before)
            if counts[-1] != 1:
                last = list(gate.history)[-len(seq):]
                print(f"  {p.split('/')[-1]} absent={absent}: " + ", ".join(
                    f"{d.reason}:{d.distance}" for d in last if d.accepted or d.reason != "duplicate"))
            t += 1.5
    hist = {c: counts.count(c) for c in sorted(set(counts))}
    print(f"{placements} placements, captures per placement: {hist}; "
          f"rejections: {dict((r, sum(d.reason == r for d in gate.history)) for r in ('blurry', 'cooldown', 'duplicate'))} (last 50)")


if __name__ == "__main__":
    main()
