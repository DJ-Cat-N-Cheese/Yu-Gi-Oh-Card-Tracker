"""The scanner lab: what the recognition sees on one photo, and how it does on labelled ones.

Blocking functions: call them off the event loop (``asyncio.to_thread``).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

IMAGES_DIR = os.path.join("data", "images")
RAW_DIR = os.path.join("data", "scans", "raw_images")
EXPORT_DIR = os.path.join("debug", "scan_bench")


def _data_url(img: Any, width: int = 360) -> Optional[str]:
    import cv2

    if img is None or getattr(img, "size", 0) == 0:
        return None
    h, w = img.shape[:2]
    if w > width:
        img = cv2.resize(img, (width, max(1, int(h * width / w))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii") if ok else None


def _picture_steps(pixels: Any, card: Any) -> Dict[str, Any]:
    """Where the card lies in the photo, and the places that are read on it. Uses no text reader."""
    import cv2

    from src.services.scanner.core import align

    where = None
    if card is not None:
        gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
        where = align.Picture(gray).locate([image.id for image in card.card_images or ()][:8] or [card.id], IMAGES_DIR)
    photo = pixels.copy()
    if where is not None:
        cv2.polylines(photo, [where.outline.reshape(-1, 1, 2).astype("int32")], True, (0, 255, 0), max(3, photo.shape[1] // 300))
    steps = {"quad": _data_url(photo, 480), "quad_found": where is not None}
    if where is None:
        return steps
    width, height = align.CARD_W, align.CARD_H
    for name, box, scale in (("warped", (0, 0, width, height), 2.8), ("art", (32, 71, 237, 277), 2.),
                             ("name_roi", (14, 14, 226, 46), 2.), ("set_roi", (0, 270, width, 300), 2.),
                             ("edition_roi", (0, 364, width, height), 2.)):
        steps[name] = _data_url(align.rectify(pixels, where.matrix, box, scale), 720)
    return steps


def _each_reader(pixels: Any) -> List[Dict[str, Any]]:
    """What every text reader saw, for people to compare. The analysis is right without it."""
    from src.services import scan_api

    try:
        return scan_api._core().read_with_each(pixels)
    except RuntimeError as error:
        logger.warning("The text readers were not compared (%s)", error)
        return []


def analyze(content: bytes, rotation: int = 0) -> Dict[str, Any]:
    """Read one photo by itself. Returns pictures of the steps, what was read, and the decision."""
    from src.services import scan_api

    started = time.perf_counter()
    result = scan_api.identify(content, rotation=rotation)
    total_ms = (time.perf_counter() - started) * 1000
    best, certain = result["best"] or {}, result["auto_accept"]
    pixels = scan_api._decode(content, rotation)
    steps = _picture_steps(pixels, _card(best.get("card_id")))
    steps["readers"] = _each_reader(pixels)
    steps["ocr"] = {"set_code": result["read_code"] or best.get("set_code"), "name": best.get("name"),
                    "raw": "; ".join(best.get("why") or ())}
    top = list({one["card_id"]: {"card_id": one["card_id"], "name": one["name"], "score": one["confidence"]}
                for one in reversed(result["candidates"])}.values())[::-1]
    return {
        "card_detected": result["card_detected"],
        "steps": steps,
        "methods": [{"method": "Text, artwork and small print", "top": top, "confident": bool(best) and best["confidence"] == 1.0,
                     "ms": round(total_ms, 1), "detail": "open: " + (", ".join(result["open_questions"]) or "nothing")}],
        "total_ms": round(total_ms, 1),
        "decision": {
            "card_id": best.get("card_id"), "name": best.get("name"), "set_code": best.get("set_code"),
            "card_confident": bool(best) and best["confidence"] == 1.0, "auto_accept": certain,
            "review_reason": result["review_reason"],
        },
    }


def _card(card_id: Optional[int]) -> Any:
    from src.services.ygo_api import ygo_service

    return ygo_service.lookup_card_by_id_or_image(card_id) if card_id is not None else None


def labelled_frames(raw_dir: str = RAW_DIR) -> List[tuple]:
    out = []
    if not os.path.isdir(raw_dir):
        return out
    for name in sorted(os.listdir(raw_dir)):
        m = re.match(r"^(\d+)(?:\(\d+\))?\.(?:jpe?g|png)$", name, re.I)
        if m:
            out.append((os.path.join(raw_dir, name), int(m.group(1))))
    return out


def save_label(content: bytes, card_id: int, raw_dir: str = RAW_DIR) -> str:
    """Store an image as a labelled frame ``<card_id>.jpg`` / ``<card_id>(n).jpg``; returns its path."""
    os.makedirs(raw_dir, exist_ok=True)
    n = 0
    while True:
        path = os.path.join(raw_dir, f"{int(card_id)}({n}).jpg" if n else f"{int(card_id)}.jpg")
        try:
            handle = open(path, "xb")  # the name belongs to whoever makes the file, also of two at the same moment
            break
        except FileExistsError:
            n += 1
    try:
        with handle:
            handle.write(content)
    except BaseException:
        os.remove(path)
        raise
    return path


LIVE_SIZE = (1280, 720)  # a photo at the size of a modest camera
LIVE_QUALITY = 82


def _as_live_frame(data: bytes) -> bytes:
    import cv2
    import numpy as np

    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return data
    if frame.shape[1] > LIVE_SIZE[0]:
        frame = cv2.resize(frame, LIVE_SIZE, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, LIVE_QUALITY])
    return buf.tobytes() if ok else data


def run_benchmark(rotation: int, progress: Optional[Callable[[int, int], None]] = None,
                  raw_dir: str = RAW_DIR) -> Dict[str, Any]:
    """Read every labelled photo by itself at camera size; what was not right goes into a JSON file.

    An exception of ``progress`` ends the run: that is how it is stopped.
    """
    from src.services import scan_api

    frames = labelled_frames(raw_dir)
    rows = []
    for i, (path, label) in enumerate(frames):
        with open(path, "rb") as f:
            data = _as_live_frame(f.read())
        started = time.perf_counter()
        try:
            r = scan_api.identify(data, rotation=rotation)
            err = None
        except Exception as e:  # keep going; the row records the error
            r, err = {}, str(e)
        ids = []
        for c in r.get("candidates") or []:
            if c.get("card_id") not in ids:
                ids.append(c.get("card_id"))
        rows.append({"file": os.path.basename(path), "label": label, "top": ids[:5],
                     "card_confident": (r.get("best") or {}).get("confidence") == 1.0, "auto_accept": bool(r.get("auto_accept")),
                     "review_reason": r.get("review_reason"), "error": err,
                     "ms": round((time.perf_counter() - started) * 1000, 1)})
        if progress:
            progress(i + 1, len(frames))
    n = len(rows) or 1
    confident = [r for r in rows if r["card_confident"]]
    summary = {
        "schema_version": 1,
        "frames": len(rows),
        "rotation": rotation,
        "resolution": f"{LIVE_SIZE[0]}x{LIVE_SIZE[1]} JPEG q{LIVE_QUALITY}",
        "top1": sum(bool(r["top"]) and r["top"][0] == r["label"] for r in rows) / n,
        "top5": sum(r["label"] in r["top"] for r in rows) / n,
        "confident": len(confident),
        "confident_precision": (sum(r["top"][:1] == [r["label"]] for r in confident) / len(confident)) if confident else None,
        "median_ms": sorted(r["ms"] for r in rows)[len(rows) // 2] if rows else None,
    }
    failures = [r for r in rows if r["top"][:1] != [r["label"]] or not r["card_confident"]]
    os.makedirs(EXPORT_DIR, exist_ok=True)
    export = os.path.join(EXPORT_DIR, f"lab-failures-{time.strftime('%Y%m%d-%H%M%S')}.json")
    with open(export, "w") as f:
        json.dump({"summary": summary, "failures": failures}, f, indent=1)
    summary["failures"] = failures
    summary["export"] = export
    return summary
