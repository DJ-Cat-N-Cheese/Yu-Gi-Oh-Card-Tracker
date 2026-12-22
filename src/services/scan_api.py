"""Identify a card from one photo for the scan API (#575).

Uses the recognition of the scan page (``scan_core``), but leaves the card on
the table and the list of the scan session alone.

* One picture is read at a time, for the scan page and the API together.
* Pixel dimensions are read from the image header before anything is decoded,
  so a small file that expands to a huge image (decompression bomb) is refused
  without allocating it.
* The photo is decoded in memory and never stored. Only the ranked
  candidates are kept, in memory, for :data:`SCAN_TTL_SECONDS` so a follow-up
  ``commit`` can refer to them; they are lost on restart.
* Where cards cannot be recognised, :func:`status` says why and
  :func:`identify` raises :class:`ScannerUnavailable`.
"""

from __future__ import annotations

import io
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from src.services.scan_core import CoreUnavailable, PictureFailed
from src.services.scanner import missing_modules

MAX_PIXELS = 40_000_000  # ~ a 48 MP phone photo downscaled; larger images are rejected
MIN_SIDE = 64
WORK_MAX_SIDE = 2400  # big photos are downscaled before scanning (speed, same accuracy)
SCAN_TTL_SECONDS = 30 * 60
MAX_KEPT_SCANS = 200


class ScannerUnavailable(RuntimeError):
    """Cards cannot be recognised on this computer now."""


class ScannerBusy(RuntimeError):
    """This photo was not read; another try may help."""


class InvalidImage(ValueError):
    """The upload is not a decodable image of acceptable size."""


class ImageTooLarge(ValueError):
    """The image header declares more than :data:`MAX_PIXELS` pixels (413)."""


_scans: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_scans_lock = threading.Lock()


def _core() -> Any:
    """The recognition of the scan session: there is only one, with one text reader."""
    from src.services.scanning import scan_session

    return scan_session.core


def status() -> Dict[str, Any]:
    """Whether photo scanning works on this install, and why not. Starts nothing."""
    missing = missing_modules()
    if missing:
        return {"available": False, "missing": missing,
                "message": f"Photo scanning needs {', '.join(missing)}; install the requirements and restart OpenYuGi."}
    state = _core().status()
    return {"available": state["status"] != "unavailable", "missing": [], "message": state["message"] or "Scanner ready",
            "state": state["status"], "reader": state["reader"]}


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


def _decode(data: bytes, rotation: int) -> Any:
    """The picture upright, in the order of colours the core expects, and not larger than it needs."""
    import numpy as np
    from PIL import Image, ImageOps

    check_dimensions(data)  # never decode before the header says the size is acceptable
    try:
        with Image.open(io.BytesIO(data)) as image:
            upright = ImageOps.exif_transpose(image).convert("RGB")
    except Exception:
        raise InvalidImage("The file is not a readable JPEG, PNG or WebP image") from None
    if rotation:
        upright = upright.rotate(-rotation, expand=True)  # Pillow turns the other way round
    upright.thumbnail((WORK_MAX_SIDE, WORK_MAX_SIDE))
    return np.asarray(upright)[:, :, ::-1].copy()


def _candidates(seen: Any, card: Any, most: int) -> List[Dict[str, Any]]:
    """The printings it can be, the most likely first; only the one when everything about the printing is certain."""
    if card is None:
        return []
    code = seen.set_code.value if seen.set_code.state == "certain" else None
    rows = list(card.card_sets or ())
    known = {(row.set_code, row.set_rarity, row.image_id): row.variant_id for row in rows}
    likely = seen.proposal
    picks = [(likely.set_code, likely.rarity, likely.image_id)] if likely and likely.exists and likely.rarity else []
    rarities = [value for value in (seen.rarity.value, *seen.rarity.options) if value]
    if code:  # of the card's language, which the English rows may not have
        picks += [(code, rarity, seen.image_id) for rarity in rarities]
    if not seen.ready:
        codes = [code] if code else [value for value in (seen.set_code.value, *seen.set_code.options) if value]
        first = [row for value in codes for row in rows if row.set_code == value]
        picks += [(row.set_code, row.set_rarity, row.image_id or seen.image_id) for row in (first if code else first + rows)]
    picks = list(dict.fromkeys(picks))[:1 if seen.ready else max(1, min(most, 20))]
    why = _why(seen)
    confirmed = "artwork" in seen.evidence or "set_code" in seen.evidence
    return [{
        "rank": rank, "card_id": card.id, "name": card.name, "set_code": set_code, "rarity": rarity, "image_id": image_id,
        "variant_id": seen.variant_id if seen.ready else known.get((set_code, rarity, image_id)),
        "language": _certain(seen.language), "first_edition": _certain(seen.first_edition), "confidence": 1.0 if confirmed else 0.5,
        "why": why + ([f"set code read on the photo: {code}"] if set_code == code else []),
    } for rank, (set_code, rarity, image_id) in enumerate(picks, start=1)]


def _certain(part: Any) -> Any:
    return part.value if part.state == "certain" else None


def _why(seen: Any) -> List[str]:
    reasons = [f"card name read on the photo: {seen.name}"] if "name" in seen.evidence else []
    if "artwork" in seen.evidence:
        reasons.append("artwork matches")
    if len(reasons) + ("set_code" in seen.evidence) < 2:
        reasons.append("neither the artwork nor the set code confirmed the name")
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
    """Identify the card in ``data`` (blocking: call off the event loop)."""
    state = status()
    if not state["available"]:
        raise ScannerUnavailable(state["message"])
    started = time.monotonic()
    pixels = _decode(data, rotation)
    try:
        seen, card = _core().identify(pixels)
    except CoreUnavailable as error:
        raise ScannerUnavailable(str(error)) from error
    except PictureFailed as error:
        raise (ScannerBusy if error.again else InvalidImage)(str(error)) from error
    candidates = _candidates(seen, card, max_candidates)
    scan_id = uuid.uuid4().hex[:16]
    response = {
        "scan_id": scan_id,
        "card_detected": seen.card_id is not None,
        "best": candidates[0] if candidates else None,
        "candidates": candidates,
        # Everything about the printing is certain. Otherwise ``open_questions`` names what a person has to say.
        "auto_accept": seen.ready,
        "ambiguous": bool(candidates) and not seen.ready,
        "review_reason": seen.reason if candidates or seen.reason else "no_match",
        "open_questions": list(seen.open),
        "read_code": seen.read_code,
        "language": _certain(seen.language),
        "first_edition": _certain(seen.first_edition),
        "seconds": round(time.monotonic() - started, 2),
        "photo_stored": False,
        "expires_in_seconds": SCAN_TTL_SECONDS,
    }
    _remember({"scan_id": scan_id, "created": time.time(), "candidates": candidates,
               "language": response["language"], "first_edition": response["first_edition"],
               "commit_lock": threading.Lock(), "committed": None})
    return response
