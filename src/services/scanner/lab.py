"""Debug Lab analysis (#626): pipeline steps, per-method results, labelled benchmark.

Blocking functions: call them off the event loop (``asyncio.to_thread``).
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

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


def _card_name(card_id: Any) -> str:
    from src.services.ygo_api import ygo_service

    try:
        card = ygo_service.lookup_card_by_id_or_image(int(card_id))
    except (TypeError, ValueError):
        card = None
    return card.name if card is not None else str(card_id)


def _top(ids: List[Any], scores: Optional[Dict[Any, float]] = None, k: int = 5) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for cid in ids:
        if cid is None or cid in seen:
            continue
        seen.add(cid)
        out.append({"card_id": cid, "name": _card_name(cid),
                    "score": None if scores is None else scores.get(cid)})
        if len(out) >= k:
            break
    return out


def analyze(content: bytes, rotation: int = 0) -> Dict[str, Any]:
    """Run the pipeline on one image and return the step images and the per-method table."""
    import cv2

    from src.services import scan_api
    from src.services.ygo_api import ygo_service

    manager = scan_api._manager()
    scanner = manager.scanner
    if scanner is None:
        raise RuntimeError(scan_api.status()["message"])
    frame = scan_api._rotate(scan_api._decode(content), rotation)

    steps: Dict[str, Any] = {}
    contour = scanner.find_card_contour(frame)
    overlay = frame.copy()
    if contour is not None:
        cv2.polylines(overlay, [contour.reshape(-1, 1, 2).astype("int32")], True, (0, 255, 0), max(3, frame.shape[1] // 300))
    steps["quad"] = _data_url(overlay, 480)
    steps["quad_found"] = contour is not None

    lock = manager.inference_lock
    if not lock.acquire(timeout=scan_api.QUEUE_TIMEOUT):
        raise RuntimeError("The scanner is busy; try again shortly")
    started = time.perf_counter()
    try:
        report = scan_api._run_pipeline(manager, frame)
    finally:
        lock.release()
    total_ms = (time.perf_counter() - started) * 1000

    warped = report.get("warped_image_data")
    if warped is not None:
        steps["warped"] = _data_url(warped)
        steps["warped_180"] = _data_url(cv2.rotate(warped, cv2.ROTATE_180))
        steps["art"] = _data_url(scanner.get_roi_crop(warped, "art"))
        steps["set_roi"] = _data_url(scanner.get_roi_crop(warped, "set_id"), 300)
        steps["name_roi"] = _data_url(scanner.get_roi_crop(warped, "name"), 360)
    ocr = report.get("best_ocr")
    steps["ocr"] = {"set_code": getattr(ocr, "set_id", None), "name": getattr(ocr, "card_name", None),
                    "passcode": getattr(ocr, "card_passcode", None),
                    "raw": (getattr(ocr, "raw_text", "") or "")[:200]}
    steps["corrections"] = confusion_check(
        " ".join(str(v) for v in (getattr(ocr, "set_id", None), getattr(ocr, "card_passcode", None),
                                  getattr(ocr, "raw_text", None)) if v), manager)

    match = report.get("match_result") or {}
    identity = match.get("identity") or {}
    art_hits = report.get("art_matches_top_k") or []
    art_ids, art_scores = [], {}
    for hit in art_hits:
        card = ygo_service.lookup_card_by_id_or_image(int(hit["image_id"])) if hit.get("image_id") is not None else None
        if card is not None:
            art_ids.append(card.id)
            art_scores.setdefault(card.id, round(float(hit.get("score", 0.0)), 3))
    verified_scores = {int(k): v for k, v in (identity.get("scores") or {}).items()}
    methods = [
        {"method": "OCR (name, set code, passcode) + catalog", "top": _top(match.get("ocr_candidates") or []),
         "confident": bool(match.get("ocr_auto_accept")), "ms": None},
        {"method": "Art index (embedding)", "top": _top(art_ids, art_scores), "confident": None, "ms": None},
        {"method": "Art-verified (chosen)", "top": _top(list(verified_scores), verified_scores),
         "confident": bool(match.get("identity_confident")), "ms": identity.get("ms"),
         "detail": f"score {identity.get('score')}, margin {identity.get('margin')}, rotation {identity.get('rotation')}"
         if identity else "no verdict"},
    ]
    best = (match.get("candidates") or [{}])[0]
    return {
        "card_detected": not report.get("no_card_detected", False),
        "steps": steps,
        "methods": methods,
        "total_ms": round(total_ms, 1),
        "decision": {
            "card_id": best.get("card_id"), "name": best.get("name"), "set_code": best.get("set_code"),
            "card_confident": bool(match.get("identity_confident")), "auto_accept": bool(match.get("auto_accept")),
            "review_reason": match.get("review_reason") or ("no_card" if report.get("no_card_detected") else None),
        },
    }


def confusion_check(text: str, manager: Any) -> List[Dict[str, Any]]:
    """OCR confusion check (#666) of every code/passcode-shaped read, against the scanner catalog."""
    from src.services.scanner import localized, ocr_confusion
    from src.services.ygo_api import ygo_service

    if not text:
        return []
    try:
        catalog = localized.scanner_catalog(ygo_service, getattr(manager._state, "hybrid_catalog", None))
        manager._state.hybrid_catalog = catalog
    except Exception:  # catalog not loaded
        return []
    from src.services.scanner.hybrid import _numeric_zero_alias

    rows = []
    for fix in ocr_confusion.correct_text(text, catalog.prints.__contains__, catalog.cards.__contains__):
        row = fix.as_dict()
        if fix.kind == "code" and fix.status in ("corrected", "ambiguous") and _numeric_zero_alias(fix):
            row["status"] = "numeric_zero"  # handled by the O/0 numeric review (#665)
        rows.append(row)
    return rows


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


LIVE_SIZE = (1280, 720)  # what hands-free capture sends (JPEG q82); same as the CLI's --live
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
    """The live pipeline on every labelled frame at hands-free resolution; failures exported as JSON.

    Same settings as ``python -m tools.scan_bench.bench --methods current --live``.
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
                     "card_confident": bool(r.get("card_confident")), "auto_accept": bool(r.get("auto_accept")),
                     "review_reason": r.get("review_reason"), "identity": r.get("identity"), "error": err,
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
        "references": scan_api._manager().art_index_status().get("items", 0),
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
