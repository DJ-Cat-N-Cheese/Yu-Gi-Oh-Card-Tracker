"""Identify a card from one photo for the scan API (#575).

Runs the existing scanner cascade (card gate and orientation, art index,
ROI OCR, database matching) from :mod:`src.services.scanner.manager` on a
single uploaded image, without going through the Scan page's queue, so API
scans never mix with a live scan session.

* One scan runs at a time: API scans and the Scan page share the manager's
  ``inference_lock`` (the OCR and vision models and the art index are shared);
  others wait up to :data:`QUEUE_TIMEOUT` seconds.
* Pixel dimensions are read from the image header before anything is decoded,
  so a small file that expands to a huge image (decompression bomb) is refused
  without allocating it; decoding happens inside the lock, one image at a time.
* The photo is decoded in memory and never stored. Only the ranked
  candidates are kept, in memory, for :data:`SCAN_TTL_SECONDS` so a follow-up
  ``commit`` can refer to them; they are lost on restart.
* When the scanner's optional ML dependencies are missing, :func:`status`
  says so and :func:`identify` raises :class:`ScannerUnavailable`.
"""

from __future__ import annotations

import copy
import io
import os
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Dict, List, Optional

# Defence in depth for OpenCV's own decoder (only effective if cv2 is not imported yet).
os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", str(40_000_000))

from src.services.scanner import SCANNER_AVAILABLE, missing_modules

MAX_PIXELS = 40_000_000  # ~ a 48 MP phone photo downscaled; larger images are rejected
MIN_SIDE = 64
WORK_MAX_SIDE = 2400  # big photos are downscaled before scanning (speed, same accuracy)
QUEUE_TIMEOUT = 60.0
SCAN_TTL_SECONDS = 30 * 60
MAX_KEPT_SCANS = 200


class ScannerUnavailable(RuntimeError):
    """The scanner's optional dependencies are not installed."""


class ScannerBusy(RuntimeError):
    """Another scan held the scanner longer than the queue timeout."""


class InvalidImage(ValueError):
    """The upload is not a decodable image of acceptable size."""


class ImageTooLarge(ValueError):
    """The image header declares more than :data:`MAX_PIXELS` pixels (413)."""


STRONG_ART_SCORE = 0.75  # art similarity at or above this is reported as "artwork matches"


_scans: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_scans_lock = threading.Lock()


def _missing_modules() -> List[str]:
    return missing_modules()  # finds the modules without importing them (#613)


def status() -> Dict[str, Any]:
    """Whether photo scanning works on this install, and why not.

    Never loads the models: they load on the first scan and unload when idle (#613).
    """
    if SCANNER_AVAILABLE:
        manager = _manager()
        error = getattr(manager, "scanner_load_error", None)
        if error:
            return {"available": False, "missing": [],
                    "message": f"The scanner dependencies are installed but failed to load ({error}); "
                               "reinstall them and restart OpenYuGi."}
        result: Dict[str, Any] = {"available": True, "missing": [], "message": "Scanner ready",
                                  "models_loaded": getattr(manager, "loaded_scanner", None) is not None}
        if callable(getattr(manager, "art_index_status", None)):
            result["art_index"] = manager.art_index_status()
        return result
    missing = _missing_modules()
    return {
        "available": False,
        "missing": missing,
        "message": "Photo scanning needs the optional scanner dependencies "
                   f"({', '.join(missing) or 'see requirements'}); install them and restart OpenYuGi.",
    }


def _manager():
    from src.services.scanner.manager import scanner_manager

    return scanner_manager


def check_dimensions(data: bytes) -> tuple:
    """``(width, height)`` from the image header, without decoding the pixels.

    Raises :class:`ImageTooLarge` over :data:`MAX_PIXELS` (a decompression bomb is
    a few KB on the wire) and :class:`InvalidImage` for unreadable or tiny images.
    """
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as img:  # lazy: reads the header only
            width, height = img.size
    except Image.DecompressionBombError:
        raise ImageTooLarge(f"Image has more than {MAX_PIXELS // 1_000_000} megapixels") from None
    except Exception:
        raise InvalidImage("The file is not a readable JPEG, PNG or WebP image") from None
    if width * height > MAX_PIXELS:
        raise ImageTooLarge(f"Image has more than {MAX_PIXELS // 1_000_000} megapixels "
                            f"({width}x{height}); send a smaller photo")
    if min(width, height) < MIN_SIDE:
        raise InvalidImage(f"Image is smaller than {MIN_SIDE} pixels on a side")
    return width, height


def _decode(data: bytes):
    import cv2
    import numpy as np

    check_dimensions(data)  # never decode before the header says the size is acceptable
    buf = np.frombuffer(data, dtype=np.uint8)
    frame = cv2.imdecode(buf, cv2.IMREAD_COLOR) if buf.size else None
    if frame is None:
        raise InvalidImage("The file is not a readable JPEG, PNG or WebP image")
    height, width = frame.shape[:2]
    if height * width > MAX_PIXELS:
        raise InvalidImage(f"Image has more than {MAX_PIXELS // 1_000_000} megapixels")
    if min(height, width) < MIN_SIDE:
        raise InvalidImage(f"Image is smaller than {MIN_SIDE} pixels on a side")
    scale = WORK_MAX_SIDE / max(height, width)
    if scale < 1:
        frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return frame


def _with_border(frame):
    """A photo cropped right to the card edges has no background for the card gate: add one."""
    import cv2

    pad = max(24, int(max(frame.shape[:2]) * 0.12))
    return cv2.copyMakeBorder(frame, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(40, 40, 40))


def _rotate(frame, rotation: int):
    if rotation not in (90, 180, 270):
        return frame
    import cv2

    codes = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    return cv2.rotate(frame, codes[rotation]) if rotation in codes else frame


def _run_pipeline(manager, frame) -> Dict[str, Any]:
    # A private view of the shared manager: same models and art index, but never
    # paused by the Scan page, no debug panel updates and no debug images on disk.
    worker = copy.copy(manager)
    worker.paused = False
    worker.debug_state = None
    worker.save_debug_images = False
    options = {"tracks": ["easyocr"], "art_match_yolo": True, "save_debug_images": False,
               "save_raw_scan": False, "ranked_api": True}
    return worker._process_scan(frame, options)  # models and art index are shared with the manager


def _why(candidate: Dict[str, Any], report: Dict[str, Any]) -> List[str]:
    reasons: List[str] = []
    ocr = report.get("best_ocr")
    if ocr is not None:
        if ocr.card_name and ocr.card_name.lower() == str(candidate.get("name", "")).lower():
            if getattr(ocr, "card_name_fuzzy", False):
                alternatives = list(getattr(ocr, "card_name_alternatives", None) or [])
                reasons.append(f"fuzzy name: read approximately as {ocr.card_name}"
                               + (f" (also close: {', '.join(alternatives)})" if alternatives else ""))
            else:
                reasons.append(f"card name read on the photo: {ocr.card_name}")
        if ocr.set_id and ocr.set_id.upper() == str(candidate.get("set_code", "")).upper():
            reasons.append(f"set code read on the photo: {ocr.set_id}")
        elif ocr.set_id:
            reasons.append(f"set code read as {ocr.set_id} (differs)")
        if ocr.card_passcode and str(ocr.card_passcode).lstrip("0") == str(candidate.get("card_id")):
            reasons.append("passcode read on the photo")
    art = report.get("art_match_yolo") or {}
    if art.get("image_id") and art.get("image_id") == candidate.get("image_id"):
        score = float(art.get("score", 0))
        label = "artwork matches" if score >= STRONG_ART_SCORE else "weak art similarity"
        reasons.append(f"{label} ({art.get('method', 'embedding')}, score {score:.2f})")
    if not reasons:
        reasons.append("weak match: neither the name, set code nor artwork was confirmed")
    return reasons


def _remember(entry: Dict[str, Any]) -> None:
    now = time.time()
    with _scans_lock:
        for scan_id in [k for k, v in _scans.items() if now - v["created"] > SCAN_TTL_SECONDS]:
            _scans.pop(scan_id, None)
        _scans[entry["scan_id"]] = entry
        while len(_scans) > MAX_KEPT_SCANS:
            _scans.popitem(last=False)


def get_scan(scan_id: str) -> Optional[Dict[str, Any]]:
    with _scans_lock:
        entry = _scans.get(scan_id)
        if entry and time.time() - entry["created"] > SCAN_TTL_SECONDS:
            _scans.pop(scan_id, None)
            return None
        return entry


def identify(data: bytes, *, rotation: int = 0, max_candidates: int = 5) -> Dict[str, Any]:
    """Identify the card in ``data`` (blocking: call off the event loop).

    Needs the card database loaded (``ygo_service.load_card_database``).
    """
    if not SCANNER_AVAILABLE:
        raise ScannerUnavailable(status()["message"])
    check_dimensions(data)  # cheap header check before waiting for the scanner
    manager = _manager()
    if manager.scanner is None:
        raise ScannerUnavailable(status()["message"])
    lock = manager.inference_lock
    if not lock.acquire(timeout=QUEUE_TIMEOUT):
        raise ScannerBusy("The scanner is busy with other scans; try again shortly")
    started = time.monotonic()
    try:
        frame = _rotate(_decode(data), rotation)  # one decoded photo in memory at a time
        report = _run_pipeline(manager, frame)
        padded = False
        if report.get("no_card_detected") or not (report.get("match_result") or {}).get("candidates"):
            retry = _run_pipeline(manager, _with_border(frame))
            if not retry.get("no_card_detected") and (retry.get("match_result") or {}).get("candidates"):
                report, padded = retry, True
    finally:
        lock.release()

    from src.services.scanner.models import OCRResult

    scan_id = uuid.uuid4().hex[:16]
    match = report.get("match_result") or {}
    result = None
    if not report.get("no_card_detected") and match:
        result = manager._build_scan_result_from_match(
            ocr_res=report.get("best_ocr") or OCRResult(engine="none", raw_text="", language="EN"),
            match_res=match,
            visual_rarity=report.get("visual_rarity", "Common"),
            first_edition=report.get("first_edition", False),
            exit_tier=int(report.get("exit_tier", 1)),
            orientation_angle=int(report.get("orientation_angle", 0)),
            edition_analysis=report.get("edition_analysis"),
            language_analysis=report.get("language_analysis"),
        )
    language = result.language if result else "EN"
    first_edition = bool(result.first_edition) if result else False
    candidates = []
    for rank, cand in enumerate((match.get("candidates") or [])[:max(1, min(max_candidates, 20))], start=1):
        candidates.append({
            "rank": rank,
            "card_id": cand.get("card_id"),
            "name": cand.get("name"),
            "set_code": cand.get("set_code"),
            "rarity": cand.get("rarity"),
            "image_id": cand.get("image_id"),
            "variant_id": cand.get("variant_id"),
            "language": language,
            "first_edition": first_edition,
            "score": float(cand.get("score", 0.0)),
            # Card-identity confidence; printing certainty is given by "ambiguous".
            "confidence": round(min(1.0, float(cand.get("score", 0.0)) / 100.0), 3),
            "why": _why(cand, report),
        })
    ocr = report.get("best_ocr")
    response = {
        "scan_id": scan_id,
        "card_detected": not report.get("no_card_detected", False),
        "best": candidates[0] if candidates else None,
        "candidates": candidates,
        "overall_confidence": float(result.overall_confidence) if result else 0.0,
        "auto_accept": bool(result.auto_accept) if result else False,
        # Card identity confirmed by the artwork (#626); False means "not sure which card".
        "card_confident": bool(match.get("identity_confident")),
        "identity": match.get("identity"),
        "ambiguous": bool(result.ambiguity_flag) if result else False,
        "review_reason": (result.review_reason if result else report.get("review_reason")) or (
            None if candidates else "no_match"),
        "language": language,
        "language_confidence": float(result.language_confidence) if result else 0.0,
        "first_edition": first_edition,
        "edition_confidence": float(result.edition_confidence) if result else 0.0,
        "orientation_angle": int(report.get("orientation_angle", 0)),
        "added_border": padded,
        "ocr": {"card_name": getattr(ocr, "card_name", None), "set_code": getattr(ocr, "set_id", None),
                "card_name_fuzzy": bool(getattr(ocr, "card_name_fuzzy", False)),
                "card_name_alternatives": list(getattr(ocr, "card_name_alternatives", None) or [])} if ocr else None,
        "seconds": round(time.monotonic() - started, 2),
        "photo_stored": False,
        "expires_in_seconds": SCAN_TTL_SECONDS,
    }
    if callable(getattr(manager, "art_index_status", None)):
        state = manager.art_index_status()  # why "why" may lack art evidence (#616 R1-05)
        response["art_index"] = {"ready": state["ready"], "building": state["building"]}
    _remember({"scan_id": scan_id, "created": time.time(), "candidates": candidates,
               "language": language, "first_edition": first_edition,
               "commit_lock": threading.Lock(), "committed": None})
    return response
