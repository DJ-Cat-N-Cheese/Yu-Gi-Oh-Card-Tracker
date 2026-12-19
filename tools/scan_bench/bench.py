"""Scanner benchmark (#626): top-1 / top-5 / latency per method on the labelled real frames.

    python -m tools.scan_bench.bench [--methods current,setcode,phash,orb,embed] [--limit N] [--degrade]

Every method starts from the same raw frame. Frames from a camera with a rotation
setting are saved upside down, so methods that work on the warped card try both
0 and 180 degrees and keep the better answer. Results go to stdout as a markdown
table and to ``debug/scan_bench/results.json`` (per-frame predictions included).
"""
import argparse
import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

import cv2
import numpy as np

from tools.scan_bench.refs import IMAGES_DIR, labelled_frames

OUT_DIR = os.path.join("debug", "scan_bench")
LIVE_SIZE: Optional[tuple] = None  # --live: 1280x720 JPEG q82, what hands-free capture sends
REF_DIR = IMAGES_DIR  # --images-dir: a different reference set (e.g. only what an instance has)


# ----------------------------------------------------------------------------- catalog

class Catalog:
    def __init__(self):
        import asyncio

        from src.services.ygo_api import ygo_service

        self.svc = ygo_service
        self.cards = {c.id: c for c in asyncio.run(ygo_service.load_card_database("en"))}
        self.image_to_card = {img.id: c.id for c in self.cards.values() for img in (c.card_images or [])}

    def refs(self) -> List[tuple]:
        """``[(image_id, card_id, path)]`` for catalog images on disk."""
        out = []
        for name in sorted(os.listdir(REF_DIR)):
            m = re.match(r"^(\d+)\.jpg$", name)
            if m and int(m.group(1)) in self.image_to_card:
                out.append((int(m.group(1)), self.image_to_card[int(m.group(1))], os.path.join(REF_DIR, name)))
        return out


# ----------------------------------------------------------------------------- shared steps

ART = (50, 110, 500, 490)  # x, y, w, h on a 600x875 card (CardScanner.roi_art)
SET_ROI = (300, 580, 290, 80)  # CardScanner.roi_set_id_search


def crop(card: np.ndarray, roi) -> np.ndarray:
    x, y, w, h = roi
    return card[y:y + h, x:x + w]


REF_SIZE: Optional[tuple] = None  # (w, h): downscale references first, like the app's stored images


def ref_card(path: str) -> np.ndarray:
    img = cv2.imread(path)
    if REF_SIZE and img.shape[1] > REF_SIZE[0]:
        img = cv2.resize(img, REF_SIZE, interpolation=cv2.INTER_AREA)
    return cv2.resize(img, (600, 875), interpolation=cv2.INTER_AREA)


def phash(img: np.ndarray, size: int = 16) -> np.ndarray:
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    g = cv2.resize(g, (size * 4, size * 4), interpolation=cv2.INTER_AREA).astype(np.float32)
    d = cv2.dct(g)[:size, :size]
    return (d > np.median(d)).flatten()


def ranked(scores: Dict[int, float], k: int = 5) -> List[int]:
    return [cid for cid, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:k]]


class Detector:
    """The current pipeline's card detection + warp (classic contour), reused by the new methods."""

    def __init__(self):
        from src.services.scanner.pipeline import CardScanner

        self.scanner = CardScanner()

    def warp(self, frame: np.ndarray) -> Optional[np.ndarray]:
        warped, info = self.scanner.detect_and_orient_card(frame, prep_method="classic")
        return None if info.get("no_card_detected") else warped


# ----------------------------------------------------------------------------- methods

class Method:
    name = ""

    def predict(self, frame: np.ndarray, warped: Optional[np.ndarray]) -> Dict[str, Any]:
        raise NotImplementedError


class Current(Method):
    """The deployed pipeline end to end (scan API path), with the frame's rotation setting."""
    name = "current"

    def __init__(self, rotation: int):
        from src.services import scan_api

        self.api, self.rotation = scan_api, rotation
        manager = scan_api._manager()
        manager.debug_dir = os.path.join(OUT_DIR, "art_index-" + os.path.basename(os.path.normpath(REF_DIR)))
        manager.images_dir = REF_DIR
        os.makedirs(manager.debug_dir, exist_ok=True)
        manager._build_art_index()

    def predict(self, frame, warped):
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
        r = self.api.identify(buf.tobytes(), rotation=self.rotation)
        ids = []
        for c in r["candidates"]:
            if c["card_id"] not in ids:
                ids.append(c["card_id"])
        return {"top": ids[:5], "confident": bool(r.get("card_confident")), "auto_accept": bool(r.get("auto_accept")),
                "review_reason": r.get("review_reason"), "identity": r.get("identity")}


class SetCode(Method):
    """EasyOCR on the set-code region (both orientations) and a catalog lookup."""
    name = "setcode"
    PATTERN = re.compile(r"\b([A-Z0-9]{2,5})-([A-Z]{0,2})(\d{2,3})\b")

    def __init__(self, cat: Catalog, scanner):
        self.cat, self.scanner = cat, scanner
        self.codes: Dict[str, set] = {}
        for c in cat.cards.values():
            for s in c.card_sets or []:
                if s.set_code:
                    self.codes.setdefault(self.key(s.set_code), set()).add(c.id)

    @staticmethod
    def key(code: str) -> str:
        """Region-free key: LOB-EN005, LOB-DE005 and LOB-005 all map to LOB-005."""
        m = re.match(r"^([A-Z0-9]+)-([A-Z]{0,2})(\d+)$", code.upper())
        return f"{m.group(1)}-{int(m.group(3)):03d}" if m else code.upper()

    def read(self, card: np.ndarray) -> List[str]:
        roi = crop(card, SET_ROI)
        roi = cv2.resize(roi, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        texts = self.scanner.get_easyocr().readtext(roi, detail=0, paragraph=False)
        joined = " ".join(texts).upper().replace(" ", "").replace("—", "-").replace("_", "-")
        fixed = joined.replace("O", "0") if False else joined
        out = []
        for m in self.PATTERN.finditer(fixed):
            out.append(f"{m.group(1)}-{m.group(2)}{m.group(3)}")
        # OCR confuses O/0, I/1, S/5 in the number part: try a corrected variant
        for m in re.finditer(r"([A-Z0-9]{2,5})-([A-Z]{0,2})([0-9OISZB]{3})", joined):
            num = m.group(3).translate(str.maketrans("OISZB", "01528"))
            out.append(f"{m.group(1)}-{m.group(2)}{num}")
        return out

    def predict(self, frame, warped):
        if warped is None:
            return {"top": [], "confident": False}
        found: List[int] = []
        codes = []
        for card in (warped, cv2.rotate(warped, cv2.ROTATE_180)):
            for code in self.read(card):
                codes.append(code)
                for cid in sorted(self.codes.get(self.key(code), ())):
                    if cid not in found:
                        found.append(cid)
            if found:
                break
        return {"top": found[:5], "confident": len(found) == 1, "codes": codes}


class PHash(Method):
    name = "phash"

    def __init__(self, cat: Catalog):
        self.refs = [(cid, phash(crop(ref_card(p), ART))) for _, cid, p in cat.refs()]

    def predict(self, frame, warped):
        if warped is None:
            return {"top": [], "confident": False}
        best: Dict[int, float] = {}
        for card in (warped, cv2.rotate(warped, cv2.ROTATE_180)):
            h = phash(crop(card, ART))
            for cid, rh in self.refs:
                s = 1.0 - np.count_nonzero(h != rh) / h.size
                best[cid] = max(best.get(cid, 0.0), s)
        top = ranked(best)
        s = sorted(best.values(), reverse=True)
        return {"top": top, "score": s[0], "margin": s[0] - s[1], "confident": s[0] - s[1] > 0.08}


class ORB(Method):
    """ORB features on the art crop, ratio test + RANSAC homography inliers."""
    name = "orb"

    def __init__(self, cat: Catalog):
        self.orb = cv2.ORB_create(nfeatures=700)
        self.bf = cv2.BFMatcher(cv2.NORM_HAMMING)
        self.refs = []
        for _, cid, p in cat.refs():
            kp, des = self.orb.detectAndCompute(cv2.cvtColor(crop(ref_card(p), ART), cv2.COLOR_BGR2GRAY), None)
            if des is not None:
                self.refs.append((cid, kp, des))

    def inliers(self, kp, des, rkp, rdes) -> int:
        pairs = self.bf.knnMatch(des, rdes, k=2)
        good = [m for m, n in (p for p in pairs if len(p) == 2) if m.distance < 0.75 * n.distance]
        if len(good) < 8:
            return len(good) // 2
        src = np.float32([kp[m.queryIdx].pt for m in good])
        dst = np.float32([rkp[m.trainIdx].pt for m in good])
        _, mask = cv2.findHomography(src, dst, cv2.RANSAC, 6.0)
        return int(mask.sum()) if mask is not None else 0

    def predict(self, frame, warped):
        if warped is None:
            return {"top": [], "confident": False}
        best: Dict[int, float] = {}
        for card in (warped, cv2.rotate(warped, cv2.ROTATE_180)):
            kp, des = self.orb.detectAndCompute(cv2.cvtColor(crop(card, ART), cv2.COLOR_BGR2GRAY), None)
            if des is None:
                continue
            for cid, rkp, rdes in self.refs:
                best[cid] = max(best.get(cid, 0), self.inliers(kp, des, rkp, rdes))
        if not best:
            return {"top": [], "confident": False}
        s = sorted(best.values(), reverse=True) + [0]
        return {"top": ranked(best), "score": s[0], "confident": s[0] >= 20 and s[0] >= 2 * s[1]}


class Embed(Method):
    """The YOLO26l-cls embedding (the #616 art index) on the warped art crop."""
    name = "embed"

    def __init__(self, cat: Catalog, scanner):
        self.scanner = scanner
        ids, vecs = [], []
        for _, cid, p in cat.refs():
            v = scanner.extract_yolo_features(crop(ref_card(p), ART))
            if v is not None:
                ids.append(cid)
                vecs.append(v / np.linalg.norm(v))
        self.ids, self.mat = ids, np.vstack(vecs).astype(np.float32)

    def predict(self, frame, warped):
        if warped is None:
            return {"top": [], "confident": False}
        best: Dict[int, float] = {}
        for card in (warped, cv2.rotate(warped, cv2.ROTATE_180)):
            v = self.scanner.extract_yolo_features(crop(card, ART))
            for cid, s in zip(self.ids, self.mat @ (v / np.linalg.norm(v))):
                best[cid] = max(best.get(cid, -1.0), float(s))
        s = sorted(best.values(), reverse=True)
        return {"top": ranked(best), "score": s[0], "confident": s[0] >= 0.75 and s[0] - s[1] > 0.05}


# ----------------------------------------------------------------------------- runner

def degrade(frame: np.ndarray, seed: int) -> np.ndarray:
    """Synthetic degradation: blur, darker, JPEG 50 (the frame stays labelled)."""
    rng = np.random.default_rng(seed)
    f = cv2.GaussianBlur(frame, (7, 7), 0)
    f = cv2.convertScaleAbs(f, alpha=float(rng.uniform(0.6, 0.8)), beta=0)
    return cv2.imdecode(cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 50])[1], cv2.IMREAD_COLOR)


def run(methods: List[str], limit: Optional[int], degraded: bool) -> Dict[str, Any]:
    cat = Catalog()
    det = Detector()
    builders: Dict[str, Callable[[], Method]] = {
        "current": lambda: Current(rotation=180),
        "current0": lambda: Current(rotation=0),
        "setcode": lambda: SetCode(cat, det.scanner),
        "phash": lambda: PHash(cat),
        "orb": lambda: ORB(cat),
        "embed": lambda: Embed(cat, det.scanner),
    }
    impl = {m: builders[m]() for m in methods}
    if "current0" in impl:
        impl["current0"].name = "current0"
    frames = labelled_frames()[:limit] if limit else labelled_frames()
    rows: Dict[str, Dict[str, Any]] = {m: {"top1": 0, "top5": 0, "ms": [], "confident": 0, "confident_ok": 0,
                                           "preds": []} for m in methods}
    det_ms, detected = [], 0
    for i, (path, label) in enumerate(frames):
        frame = cv2.imread(path)
        if LIVE_SIZE:
            frame = cv2.resize(frame, LIVE_SIZE, interpolation=cv2.INTER_AREA)
            frame = cv2.imdecode(cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])[1], cv2.IMREAD_COLOR)
        if degraded:
            frame = degrade(frame, i)
        t = time.perf_counter()
        warped = det.warp(frame)
        det_ms.append((time.perf_counter() - t) * 1000)
        detected += warped is not None
        for m, method in impl.items():
            t = time.perf_counter()
            p = method.predict(frame, warped)
            ms = (time.perf_counter() - t) * 1000 + (0 if m.startswith("current") else det_ms[-1])
            r = rows[m]
            r["ms"].append(ms)
            top = p.get("top") or []
            r["top1"] += bool(top) and top[0] == label
            r["top5"] += label in top[:5]
            if p.get("confident"):
                r["confident"] += 1
                r["confident_ok"] += bool(top) and top[0] == label
            r["preds"].append({"file": os.path.basename(path), "label": label, **{k: v for k, v in p.items()}})
        print(f"{i + 1}/{len(frames)} {os.path.basename(path)} " +
              " ".join(f"{m}={'ok' if rows[m]['preds'][-1]['top'][:1] == [label] else 'x'}" for m in impl), flush=True)
    n = len(frames)
    summary = {"frames": n, "detected": detected, "degraded": degraded, "detect_ms": float(np.median(det_ms)),
               "methods": {}}
    for m, r in rows.items():
        summary["methods"][m] = {
            "top1": r["top1"] / n, "top5": r["top5"] / n, "median_ms": float(np.median(r["ms"])),
            "confident": r["confident"], "confident_precision": (r["confident_ok"] / r["confident"]) if r["confident"] else None,
        }
    os.makedirs(OUT_DIR, exist_ok=True)
    tag = "degraded" if degraded else "real"
    with open(os.path.join(OUT_DIR, f"results-{tag}-{'-'.join(methods)}.json"), "w") as f:
        json.dump({"summary": summary, "rows": {m: r["preds"] for m, r in rows.items()}}, f, indent=1, default=str)
    return summary


def table(summary: Dict[str, Any]) -> str:
    lines = [f"{summary['frames']} frames ({'degraded' if summary['degraded'] else 'real'}), card detected in "
             f"{summary['detected']}, detection {summary['detect_ms']:.0f} ms",
             "| method | top-1 | top-5 | median ms | confident (precision) |", "|---|---|---|---|---|"]
    for m, s in summary["methods"].items():
        prec = f"{s['confident_precision']:.0%}" if s["confident_precision"] is not None else "-"
        lines.append(f"| {m} | {s['top1']:.0%} | {s['top5']:.0%} | {s['median_ms']:.0f} | {s['confident']} ({prec}) |")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--methods", default="setcode,phash,orb,embed")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--degrade", action="store_true")
    ap.add_argument("--live", action="store_true", help="downscale frames like hands-free capture")
    ap.add_argument("--images-dir", help="reference images (default data/images)")
    ap.add_argument("--ref-size", help="e.g. 268x391 (the app's stored image size)")
    a = ap.parse_args()
    if a.live:
        LIVE_SIZE = (1280, 720)
    if a.images_dir:
        REF_DIR = a.images_dir
    if a.ref_size:
        REF_SIZE = tuple(int(v) for v in a.ref_size.split("x"))
    print(table(run(a.methods.split(","), a.limit, a.degrade)))
