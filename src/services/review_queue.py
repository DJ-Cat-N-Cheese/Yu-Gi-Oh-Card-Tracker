"""
Pure-Python, Persistent, Non-Blocking Uncertainty Review Queue Service.

Shared by both the Scanner (`source="scan"`) and Import Tools (`source="import"`).
Zero dependency on NiceGUI, OpenCV, PyTorch, DocTR, or SciPy
so it runs deterministically in lightweight CI and headless tests.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
import weakref
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from pydantic import BaseModel, Field

from src.services.review_frames import ReviewFrames
from src.services.scanner.finish_evidence import catalog_rows, concrete_rarity as _is_concrete_rarity, current_printings

logger = logging.getLogger(__name__)

# Canonical uncertainty reason codes
REASON_AMBIGUOUS_RARITY = "ambiguous_rarity"
REASON_AMBIGUOUS_ART = "ambiguous_art"
REASON_AMBIGUOUS_VARIANT = "ambiguous_variant"
REASON_LOW_CONFIDENCE = "low_confidence"
REASON_UNMATCHED_IMPORT = "unmatched_import"

VALID_REASONS = frozenset({
    REASON_AMBIGUOUS_RARITY,
    REASON_AMBIGUOUS_ART,
    REASON_AMBIGUOUS_VARIANT,
    REASON_LOW_CONFIDENCE,
    REASON_UNMATCHED_IMPORT,
})

VALID_SOURCES = frozenset({"scan", "import"})
VALID_STATUSES = frozenset({"pending", "resolved", "skipped", "discarded"})

REASON_LABELS: Dict[str, str] = {
    REASON_AMBIGUOUS_RARITY: "Rarity",
    REASON_AMBIGUOUS_ART: "Alt-Art",
    REASON_AMBIGUOUS_VARIANT: "Variant",
    REASON_LOW_CONFIDENCE: "Low Confidence",
    REASON_UNMATCHED_IMPORT: "Import",
}


def _atomic_write_json(path: str, payload: Any) -> None:
    """Atomically writes JSON via temp file in same directory + fsync + os.replace."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".review_queue_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _normalize_confidence(value: Any) -> float:
    """Monotonically normalizes confidence values ([0..1] or [0..100]) into [0.0, 1.0]."""
    try:
        val = float(value)
    except (TypeError, ValueError):
        return 0.0
    if val <= 0.0:
        return 0.0
    if val <= 1.0:
        return round(val, 4)
    return round(min(1.0, val / 100.0), 4)


def _normalize_heuristic_score(value: Any, max_score: float = 170.0) -> float:
    """Monotonically normalizes raw scanner heuristic scores (0..170) into [0.0, 1.0]."""
    try:
        val = float(value)
    except (TypeError, ValueError):
        return 0.0
    if val <= 0.0:
        return 0.0
    if val <= 1.0:
        return round(val, 4)
    return round(min(1.0, val / max(1.0, float(max_score))), 4)


def _normalize_rarity(value: Optional[str]) -> str:
    if not value:
        return "Unknown"
    cleaned = str(value).strip()
    return cleaned if cleaned else "Unknown"


def _check_finish_choice(item, override):
    """Validate the entire row together, including alternate artwork and variant IDs."""
    from src.services.ygo_api import ygo_service

    finish = item.raw_metadata["hybrid"].get("finish")
    cid = override["card_id"]
    code = override["set_code"].strip().upper()
    chosen = (cid, override["rarity"], override.get("image_id"), override.get("variant_id"))
    if finish and cid == finish["card_id"] and any(p["set_code"] == code for p in finish["printings"]):
        local = item.raw_metadata["hybrid"].get("localized") or {}
        if (local.get("physical_code") == code and local.get("reference_code") not in (None, code)
                and chosen[2:] == (None, None) and _is_concrete_rarity(override["rarity"])):
            # An English comparison row cannot constrain a corrected foreign finish.
            return
        allowed = {(cid, row["rarity"], row["image_id"], row["variant_id"])
                   for row in current_printings(finish, ygo_service._cards_cache) if row["set_code"] == code}
        # A reported alternative must be an exact live tuple for the same
        # frozen identity, printing and finish. Never mix variant and art IDs.
        if (all(chosen[2:]) and not local
                and any(r[:2] == chosen[:2] and r[2] for r in allowed)
                and not any(r[:3] == chosen[:3] for r in allowed)
                and chosen in catalog_rows(ygo_service._cards_cache, cid, code)):
            return
    else:
        # A manual correction needs an exact local printing for the new identity.
        allowed = catalog_rows(ygo_service._cards_cache, cid, code)
        if not finish and len(allowed) <= 1:
            if chosen[2:] != (None, None) and chosen not in allowed:
                raise ValueError("The chosen variant does not match the physical printing.")
            return
        if not allowed and item.raw_metadata["hybrid"].get("localized") and chosen[2:] == (None, None):
            return
    missing = allowed and not any(_is_concrete_rarity(row[1]) for row in allowed)
    manual = missing and chosen[2:] == (None, None)
    if not _is_concrete_rarity(override["rarity"]) or (chosen not in allowed and not manual):
        raise ValueError("Choose the exact rarity and artwork in Printing for this card and set code.")
    override["set_code"] = code


def _edition_to_first_ed(edition: Optional[str], first_edition: Optional[bool] = None) -> Tuple[str, bool]:
    if first_edition is not None:
        is_first = bool(first_edition)
        if edition:
            return str(edition), is_first
        return ("1st Edition" if is_first else "Unlimited"), is_first
    ed_str = str(edition or "Unlimited").strip() or "Unlimited"
    is_first = "1st" in ed_str.lower() or "first" in ed_str.lower()
    return ed_str, is_first


class ReviewCandidate(BaseModel):
    """A candidate printing offered to resolve an uncertain review item."""

    card_id: Optional[int] = None
    name: str = "Unknown Card"
    set_code: Optional[str] = None
    rarity: str = "Unknown"
    language: str = "EN"
    edition: str = "Unlimited"
    first_edition: bool = False
    variant_id: Optional[str] = None
    image_id: Optional[int] = None
    confidence: float = 0.0
    reason_note: str = ""
    condition: str = "Near Mint"
    storage_location: Optional[str] = None


class ReviewResolution(BaseModel):
    """Explicitly resolved printing record ready to commit to collection/session."""

    item_id: str
    card_id: Optional[int] = None
    name: str = "Unknown Card"
    set_code: Optional[str] = None
    rarity: str = "Unknown"
    language: str = "EN"
    edition: str = "Unlimited"
    first_edition: bool = False
    condition: str = "Near Mint"
    storage_location: Optional[str] = None
    variant_id: Optional[str] = None
    image_id: Optional[int] = None
    quantity: int = 1
    source: str = "scan"
    source_detail: str = ""
    resolved_at: float = Field(default_factory=time.time)
    resolution_mode: str = "candidate"
    committed: bool = False

    def to_collection_payload(self) -> Dict[str, Any]:
        """Returns a dict compatible with ScanPage.on_card_confirmed / CollectionEditor."""
        return {
            "item_id": self.item_id,
            "card_id": self.card_id,
            "name": self.name,
            "set_code": self.set_code,
            "rarity": self.rarity,
            "language": self.language,
            "edition": self.edition,
            "first_edition": self.first_edition,
            "condition": self.condition,
            "storage_location": self.storage_location,
            "variant_id": self.variant_id,
            "image_id": self.image_id,
            "quantity": self.quantity,
            "source": self.source,
            "source_detail": self.source_detail,
        }


class ReviewItem(BaseModel):
    """A single uncertain scan or import item parked in the Review Queue."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    source: str = "scan"
    source_detail: str = ""
    reason: str = REASON_LOW_CONFIDENCE
    reason_detail: str = ""
    status: str = "pending"
    created_at: float = Field(default_factory=time.time)

    # Pre-locked or best-known identity fields
    card_id: Optional[int] = None
    name: str = "Unknown Card"
    set_code: Optional[str] = None
    language: str = "EN"
    edition: str = "Unlimited"
    first_edition: bool = False
    condition: str = "Near Mint"
    storage_location: Optional[str] = None
    quantity: int = 1

    # Confidence & candidate printings
    overall_confidence: float = 0.0
    field_confidences: Dict[str, float] = Field(default_factory=dict)
    rarity_candidates: List[str] = Field(default_factory=list)
    candidates: List[ReviewCandidate] = Field(default_factory=list)

    # Preview crop / thumbnail (in-memory bytes excluded from JSON persistence)
    thumbnail_path: Optional[str] = None
    frame_digest: Optional[str] = None
    frame_save_failed: bool = Field(default=False, exclude=True)
    thumbnail_bytes: Optional[bytes] = Field(default=None, exclude=True)

    # Raw diagnostic/import provenance
    raw_metadata: Dict[str, Any] = Field(default_factory=dict)

    # Populated once resolved
    resolution: Optional[ReviewResolution] = None


class ReviewUndoEntry(BaseModel):
    """Single or batch undo record capturing exact item snapshots and collection deltas."""

    undo_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    action: str
    timestamp: float = Field(default_factory=time.time)
    description: str = ""
    previous_states: List[Dict[str, Any]] = Field(default_factory=list)
    added_resolutions: List[ReviewResolution] = Field(default_factory=list)


class ReviewGroup(BaseModel):
    """Group of similar pending review items for one-action batch resolution."""

    group_key: str
    label: str
    reason: str
    card_id: Optional[int] = None
    set_code: Optional[str] = None
    name: str = "Unknown Card"
    item_ids: List[str] = Field(default_factory=list)
    count: int = 0
    shared_rarities: List[str] = Field(default_factory=list)


class ReviewQueueState(BaseModel):
    """Root persisted schema for data/review_queue.json."""

    version: int = 1
    items: List[ReviewItem] = Field(default_factory=list)
    undo_stack: List[ReviewUndoEntry] = Field(default_factory=list)
    updated_at: float = Field(default_factory=time.time)


_open_queues: "weakref.WeakSet[ReviewQueueService]" = weakref.WeakSet()  # an open page writes its queue from memory


def edit_everywhere(path: str, edit: Callable[[Any], bool], before_write: Callable[[], None] = lambda: None) -> None:
    """Change the saved queue, and the same queue in every open page so that none writes the old state again."""
    for queue in list(_open_queues):
        if os.path.abspath(queue.storage_path) != os.path.abspath(path):
            continue
        with queue._lock:
            document = queue._state.model_dump(mode="json")
            if edit(document):
                pictures = {item.id: item.thumbnail_bytes for item in queue._state.items}
                queue._state = ReviewQueueState.model_validate(document)
                for item in queue._state.items:
                    item.thumbnail_bytes = pictures.get(item.id)
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except FileNotFoundError:
        return
    except ValueError:
        logger.error("%s cannot be read, so its cards keep their old names", path)
        return
    if edit(document):
        before_write()
        _atomic_write_json(path, document)


def has_unresolved_rarity_or_printing(item: Optional[ReviewItem]) -> bool:
    """
    Shared safety guard returning True whenever an item has an unresolved rarity,
    alt-art, or printing ambiguity that MUST NOT be auto-accepted or silently guessed.
    """
    if item is None:
        return True
    if item.raw_metadata.get("hybrid"):
        return True
    if item.reason in {REASON_AMBIGUOUS_RARITY, REASON_AMBIGUOUS_ART, REASON_AMBIGUOUS_VARIANT}:
        return True
    distinct_rarities = {r.strip().lower() for r in item.rarity_candidates if _is_concrete_rarity(r)}
    if len(distinct_rarities) > 1:
        return True
    if not item.candidates:
        return True
    top = item.candidates[0]
    if not _is_concrete_rarity(top.rarity):
        return True
    return False


def classify_review_reason(scan_result: Dict[str, Any]) -> Tuple[str, str]:
    """Determines canonical review reason and human-readable detail from a scanner result."""
    raw_reason = str(scan_result.get("review_reason") or "").strip().lower()
    rarity_candidates = [r for r in (scan_result.get("rarity_candidates") or []) if _is_concrete_rarity(r)]
    distinct_rarities = list(dict.fromkeys(rarity_candidates))
    alt_art_candidates = scan_result.get("alt_art_candidates") or []
    candidates = scan_result.get("candidates") or []

    if scan_result.get("hybrid"):
        prefix = {"possible_copy": "Possible extra copy. ", "stack_outline": "Recovered outline. ",
                  "recovered_scan": "Recovered from a closed scanner page. ",
                  "same_card_again": "Repeated card. Check for an extra copy. ",
                  "dim_review": "Dim or low-contrast frame. ",
                  "dim_possible_copy": "Possible extra copy in low light. ",
                  "unrecognized_capture": "Card not recognized. ",
                  "capture_error": "Recognition failed. "}.get(raw_reason, "")
        if scan_result["hybrid"].get("conflict"):
            prefix += "Evidence disagrees. "
        if scan_result["hybrid"].get("finish") and len(distinct_rarities) > 1:
            return REASON_AMBIGUOUS_RARITY, prefix + "Choose the printing, language and edition individually."
        return REASON_LOW_CONFIDENCE, prefix + "Check the identity and choose the printed variant, language and edition."
    if scan_result.get("title_only"):
        prefix = "Possible extra copy. " if raw_reason == "possible_copy" else ""
        return REASON_LOW_CONFIDENCE, prefix + "Camera title only. Confirm identity, printing and language manually."
    if raw_reason == "partial_index":
        return REASON_LOW_CONFIDENCE, "Art index incomplete. Verify the suggested identity and printing."
    if raw_reason == "possible_copy":
        return REASON_LOW_CONFIDENCE, "Possible extra copy after motion. Confirm a new placement or skip."
    if raw_reason == "stack_outline":
        return REASON_LOW_CONFIDENCE, "Recovered a partial card outline. Check the card and printing."

    if "rarity" in raw_reason or (len(distinct_rarities) > 1 and not scan_result.get("rarity_auto_accept", False)):
        detail = (
            f"Multiple rarities possible ({', '.join(distinct_rarities[:5])})"
            if distinct_rarities
            else "Rarity could not be determined with high confidence"
        )
        return REASON_AMBIGUOUS_RARITY, detail

    if "art" in raw_reason or len(alt_art_candidates) > 1:
        return REASON_AMBIGUOUS_ART, "Multiple artwork printings match this card"

    if "variant" in raw_reason:
        return REASON_AMBIGUOUS_VARIANT, "Multiple set/printing variants closely match"

    if candidates:
        card_ids = {c.get("card_id") for c in candidates if c.get("card_id") is not None}
        set_codes = {c.get("set_code") for c in candidates if c.get("set_code")}
        rarities = {c.get("rarity") for c in candidates if _is_concrete_rarity(c.get("rarity"))}
        if len(card_ids) == 1 and len(set_codes) == 1 and len(rarities) > 1:
            return (
                REASON_AMBIGUOUS_RARITY,
                f"Same set ({next(iter(set_codes))}) with multiple rarities ({', '.join(sorted(rarities)[:5])})",
            )
        if len(card_ids) == 1 and len(set_codes) > 1:
            return REASON_AMBIGUOUS_VARIANT, f"Multiple printings for {candidates[0].get('name', 'card')}"

    if not candidates:
        return REASON_LOW_CONFIDENCE, "No confident match found — use manual search"

    if raw_reason:
        return REASON_LOW_CONFIDENCE, raw_reason.replace("_", " ").capitalize()

    return REASON_LOW_CONFIDENCE, "Low recognition confidence — please verify printing"


def should_route_to_review(scan_result: Optional[Dict[str, Any]]) -> Tuple[bool, str, str]:
    """
    Decides whether a scanner result must be routed to the non-blocking Review Queue.

    Returns:
        (needs_review, reason, reason_detail)
    """
    if not scan_result or scan_result.get("no_card_detected"):
        return False, "", ""

    candidates = scan_result.get("candidates") or []
    ambiguity_flag = bool(scan_result.get("ambiguity_flag", False) or scan_result.get("ambiguity", False))
    has_auto_accept = "auto_accept" in scan_result
    auto_accept = bool(scan_result.get("auto_accept", False))
    review_reason = scan_result.get("review_reason")
    rarity_candidates = [r for r in (scan_result.get("rarity_candidates") or []) if _is_concrete_rarity(r)]
    multi_rarity_uncertain = len(set(rarity_candidates)) > 1 and not bool(scan_result.get("rarity_auto_accept", False))

    if not candidates:
        return True, *classify_review_reason(scan_result)

    if ambiguity_flag or multi_rarity_uncertain or bool(review_reason):
        reason, detail = classify_review_reason(scan_result)
        return True, reason, detail

    if has_auto_accept and not auto_accept:
        reason, detail = classify_review_reason(scan_result)
        return True, reason, detail

    return False, "", ""


def build_candidates_from_scan_result(
    scan_result: Dict[str, Any],
    *,
    default_language: str = "EN",
    default_condition: str = "Near Mint",
    default_storage: Optional[str] = None,
    default_first_ed: bool = False,
) -> List[ReviewCandidate]:
    """Extracts structured ReviewCandidate objects from a ScanResult dict."""
    raw_candidates = list(scan_result.get("candidates") or [])
    edition, first_ed = _edition_to_first_ed(
        scan_result.get("edition"),
        scan_result.get("first_edition") if "first_edition" in scan_result else default_first_ed,
    )
    if default_first_ed:
        first_ed = True
        edition = "1st Edition"
    language = str(scan_result.get("language") or default_language or "EN")

    built: List[ReviewCandidate] = []
    seen_keys = set()

    for c in raw_candidates:
        cid = c.get("card_id")
        set_code = c.get("set_code")
        rarity = _normalize_rarity(c.get("rarity"))
        image_id = c.get("image_id")
        key = (cid, set_code, rarity, image_id, c.get("variant_id"))
        if key in seen_keys:
            continue
        seen_keys.add(key)

        if "confidence" in c and c.get("confidence") is not None:
            conf = _normalize_confidence(c.get("confidence"))
        else:
            conf = _normalize_heuristic_score(c.get("score", 0.0))
        built.append(
            ReviewCandidate(
                card_id=cid,
                name=str(c.get("name") or scan_result.get("name") or "Unknown Card"),
                set_code=set_code,
                rarity=rarity,
                language=str(c.get("language") or language),
                edition=str(c.get("edition") or edition),
                first_edition=bool(c.get("first_edition", first_ed)),
                variant_id=c.get("variant_id"),
                image_id=image_id,
                confidence=conf,
                reason_note=str(c.get("reason_note") or ""),
                condition=str(c.get("condition") or default_condition),
                storage_location=c.get("storage_location", default_storage),
            )
        )

    # Expand rarity_candidates on the top printing if they aren't already represented
    rarity_candidates = [r for r in (scan_result.get("rarity_candidates") or []) if _is_concrete_rarity(r)]
    if rarity_candidates and built:
        top = built[0]
        for r in rarity_candidates:
            if any((c.card_id, c.set_code, c.rarity) == (top.card_id, top.set_code, r) for c in built):
                continue
            if len({c.image_id for c in built}) > 1 or any(c.variant_id for c in built):
                continue
            built.append(
                ReviewCandidate(
                    card_id=top.card_id,
                    name=top.name,
                    set_code=top.set_code,
                    rarity=r,
                    language=top.language,
                    edition=top.edition,
                    first_edition=top.first_edition,
                    variant_id=None,
                    image_id=top.image_id,
                    confidence=round(max(0.0, top.confidence - 0.05), 4),
                    reason_note="Constrained DB rarity option",
                    condition=top.condition,
                    storage_location=top.storage_location,
                )
            )

    return built


class ReviewQueueService:
    """
    Thread-safe, atomically persisted Uncertainty Review Queue.

    Designed for reuse across Scan (`source="scan"`) and Import (`source="import"`).
    """

    def __init__(
        self,
        storage_path: Optional[str] = "data/review_queue.json",
        *,
        auto_save: bool = True,
        max_in_memory_thumbnails: int = 64,
        max_thumbnail_bytes: int = 256 * 1024,
        max_undo_entries: int = 100,
    ) -> None:
        self.storage_path = storage_path
        if storage_path:
            _open_queues.add(self)
        self._frames = ReviewFrames(storage_path) if storage_path else None
        self.auto_save = auto_save
        self.max_in_memory_thumbnails = max(1, int(max_in_memory_thumbnails))
        self.max_thumbnail_bytes = max(1024, int(max_thumbnail_bytes))
        self.max_undo_entries = max(1, int(max_undo_entries))

        self._lock = threading.RLock()
        self._state = ReviewQueueState()
        self._thumb_order: List[str] = []  # FIFO order of item_ids holding in-memory thumbnail_bytes

        if self.storage_path and os.path.exists(self.storage_path):
            self.load()

    # ------------------------------------------------------------------
    # Persistence & Recovery
    # ------------------------------------------------------------------

    def save(self) -> None:
        """Atomically persists queue state to disk."""
        if not self.storage_path:
            return
        with self._lock:
            self._state.updated_at = time.time()
            payload = self._state.model_dump(mode="json")
            _atomic_write_json(self.storage_path, payload)

    def load(self) -> bool:
        """
        Loads queue state from disk.

        Returns True on clean load, False if missing or recovered from corrupt/truncated JSON.
        """
        if not self.storage_path or not os.path.exists(self.storage_path):
            return False
        with self._lock:
            try:
                with open(self.storage_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                self._state = ReviewQueueState.model_validate(raw)
                self._thumb_order.clear()
                return True
            except Exception as exc:
                logger.warning(
                    "ReviewQueueService failed to load %s (%s); recovering cleanly.",
                    self.storage_path,
                    exc,
                )
                # Preserve corrupt file for diagnostics if non-empty
                try:
                    if os.path.getsize(self.storage_path) > 0:
                        backup_path = f"{self.storage_path}.corrupt.{int(time.time())}"
                        os.replace(self.storage_path, backup_path)
                except OSError:
                    pass
                self._state = ReviewQueueState()
                self._thumb_order.clear()
                return False

    def _maybe_save(self) -> None:
        if self.auto_save and self.storage_path:
            self.save()

    # ------------------------------------------------------------------
    # Bounded Thumbnail Memory Management
    # ------------------------------------------------------------------

    def _register_in_memory_thumbnail(self, item: ReviewItem, thumb_bytes: Optional[bytes]) -> None:
        if not thumb_bytes:
            item.thumbnail_bytes = None
            return
        if len(thumb_bytes) > self.max_thumbnail_bytes:
            # Exceeds per-item RAM cap; do not retain raw bytes in RAM
            item.thumbnail_bytes = None
            return
        item.thumbnail_bytes = thumb_bytes
        if item.id in self._thumb_order:
            self._thumb_order.remove(item.id)
        self._thumb_order.append(item.id)
        while len(self._thumb_order) > self.max_in_memory_thumbnails:
            evict_id = self._thumb_order.pop(0)
            evict_item = self._find_item_unlocked(evict_id)
            if evict_item is not None:
                evict_item.thumbnail_bytes = None

    def read_scan_frame(self, item_id: str) -> Optional[bytes]:
        """Run off-loop. A historical catalog or warp path is never camera evidence."""
        with self._lock:
            item = self._find_item_unlocked(item_id)
            if not item or item.source != "scan":
                return None
            if not self._frames or item.frame_save_failed or (not self.auto_save and item.thumbnail_bytes):
                return item.thumbnail_bytes
            digest = item.frame_digest
        data = self._frames.read(item_id)
        if data and (not digest or hashlib.sha256(data).hexdigest() == digest):
            return data
        return None

    def latest_camera_frame(self) -> Optional[str]:
        """Find the most recent pending live placement without decoding the queue."""
        items = self.list_items(source="scan")
        for item in reversed(items):
            if item.source_detail != "upload" and self.read_scan_frame(item.id):
                return item.id
        return None

    def _delete_frame(self, item: ReviewItem) -> bool:
        removed = self._frames.delete(item.id) if self._frames else False
        present = item.thumbnail_bytes is not None
        item.thumbnail_bytes = None
        if item.id in self._thumb_order:
            self._thumb_order.remove(item.id)
        return removed or present

    def delete_scan_frame(self, item_id: str) -> bool:
        """Delete a preview permanently, preserving the queue entry and resolution."""
        with self._lock:
            item = self._find_item_unlocked(item_id)
            return bool(item and item.source == "scan" and self._delete_frame(item))

    def delete_completed_frames(self) -> int:
        with self._lock:
            return sum(self._delete_frame(item) for item in self._state.items
                       if item.source == "scan" and (item.status in {"discarded", "skipped"} or
                           (item.status == "resolved" and item.resolution and item.resolution.committed)))

    def in_memory_thumbnail_count(self) -> int:
        with self._lock:
            return sum(1 for it in self._state.items if it.thumbnail_bytes is not None)

    # ------------------------------------------------------------------
    # Enqueue
    # ------------------------------------------------------------------

    def enqueue(
        self,
        item: Optional[ReviewItem] = None,
        *,
        source: str = "scan",
        source_detail: str = "",
        reason: str = REASON_LOW_CONFIDENCE,
        reason_detail: str = "",
        card_id: Optional[int] = None,
        name: str = "Unknown Card",
        set_code: Optional[str] = None,
        language: str = "EN",
        edition: str = "Unlimited",
        first_edition: Optional[bool] = None,
        condition: str = "Near Mint",
        storage_location: Optional[str] = None,
        quantity: int = 1,
        overall_confidence: float = 0.0,
        field_confidences: Optional[Dict[str, float]] = None,
        rarity_candidates: Optional[List[str]] = None,
        candidates: Optional[Sequence[Union[ReviewCandidate, Dict[str, Any]]]] = None,
        thumbnail_path: Optional[str] = None,
        thumbnail_bytes: Optional[bytes] = None,
        raw_metadata: Optional[Dict[str, Any]] = None,
    ) -> ReviewItem:
        """Non-blocking, thread-safe enqueue of an uncertain item."""
        with self._lock:
            if item is None:
                norm_source = source if source in VALID_SOURCES else "scan"
                norm_reason = reason if reason in VALID_REASONS else REASON_LOW_CONFIDENCE
                ed_str, is_first = _edition_to_first_ed(edition, first_edition)

                parsed_candidates: List[ReviewCandidate] = []
                for c in (candidates or []):
                    if isinstance(c, ReviewCandidate):
                        parsed_candidates.append(c)
                    elif isinstance(c, dict):
                        parsed_candidates.append(ReviewCandidate.model_validate(c))

                if card_id is None and parsed_candidates:
                    card_id = parsed_candidates[0].card_id
                if name == "Unknown Card" and parsed_candidates and parsed_candidates[0].name:
                    name = parsed_candidates[0].name
                if set_code is None and parsed_candidates:
                    set_code = parsed_candidates[0].set_code

                item = ReviewItem(
                    source=norm_source,
                    source_detail=source_detail,
                    reason=norm_reason,
                    reason_detail=reason_detail,
                    card_id=card_id,
                    name=name,
                    set_code=set_code,
                    language=language or "EN",
                    edition=ed_str,
                    first_edition=is_first,
                    condition=condition or "Near Mint",
                    storage_location=storage_location,
                    quantity=max(1, int(quantity)),
                    overall_confidence=_normalize_confidence(overall_confidence),
                    field_confidences={k: _normalize_confidence(v) for k, v in (field_confidences or {}).items()},
                    rarity_candidates=list(rarity_candidates or []),
                    candidates=parsed_candidates,
                    thumbnail_path=thumbnail_path,
                    raw_metadata=dict(raw_metadata or {}),
                )
            else:
                if item.source not in VALID_SOURCES:
                    item.source = "scan"
                if item.reason not in VALID_REASONS:
                    item.reason = REASON_LOW_CONFIDENCE

            self._register_in_memory_thumbnail(item, thumbnail_bytes if thumbnail_bytes is not None else item.thumbnail_bytes)
            save_frame = self._frames and self.auto_save and item.source == "scan" and thumbnail_bytes
            if save_frame:
                item.frame_digest = hashlib.sha256(thumbnail_bytes).hexdigest()
            self._state.items.append(item)
            self._maybe_save()
            if save_frame:
                try:
                    self._frames.write(item.id, thumbnail_bytes)
                except (OSError, ValueError) as exc:
                    # Disk pressure or a damaged JPEG must never lose a review item.
                    logger.warning("Review frame unavailable for %s (%s)", item.id, type(exc).__name__)
                    item.frame_save_failed = True
            return item

    def enqueue_scan_result(
        self,
        scan_result: Dict[str, Any],
        *,
        source_detail: str = "live_scan",
        default_condition: str = "Near Mint",
        default_storage: Optional[str] = None,
        default_language: str = "EN",
        default_first_ed: bool = False,
        thumbnail_bytes: Optional[bytes] = None,
    ) -> ReviewItem:
        """Queue one result of the scanner of earlier versions, whose questions are still taken over."""
        reason, reason_detail = classify_review_reason(scan_result)
        candidates = build_candidates_from_scan_result(
            scan_result,
            default_language=default_language,
            default_condition=default_condition,
            default_storage=default_storage,
            default_first_ed=default_first_ed,
        )
        edition, first_ed = _edition_to_first_ed(
            scan_result.get("edition"),
            scan_result.get("first_edition") if "first_edition" in scan_result else default_first_ed,
        )
        if default_first_ed and not scan_result.get("title_only") and not scan_result.get("hybrid"):
            first_ed = True
            edition = "1st Edition"

        field_confidences = {
            "card": scan_result.get("card_confidence", 0.0),
            "set_code": scan_result.get("set_code_confidence", 0.0),
            "rarity": scan_result.get("rarity_confidence", 0.0),
            "art": scan_result.get("art_confidence", 0.0),
            "edition": scan_result.get("edition_confidence", 0.0),
            "language": scan_result.get("language_confidence", 0.0),
        }

        raw_metadata = {
            "title_only": bool(scan_result.get("title_only")),
            "hybrid": scan_result.get("hybrid"),
            "visual_rarity": scan_result.get("visual_rarity"),
            "rarity_margin": scan_result.get("rarity_margin", 0.0),
            "frame_count": scan_result.get("frame_count", 1),
            "language_source": scan_result.get("language_source"),
            "alt_art_confidence": scan_result.get("alt_art_confidence", 0.0),
            "alt_art_candidates": scan_result.get("alt_art_candidates") or [],
            "fallback_suggestion": scan_result.get("fallback_suggestion"),
            "raw_ocr": scan_result.get("raw_ocr"),
            "scan_image_path": scan_result.get("scan_image_path"),
            "raw_image_path": scan_result.get("raw_image_path"),
        }

        return self.enqueue(
            source="scan",
            source_detail=source_detail,
            reason=reason,
            reason_detail=reason_detail,
            card_id=scan_result.get("card_id"),
            name=str(scan_result.get("name") or "Unknown Card"),
            set_code=scan_result.get("set_code"),
            language=str(scan_result.get("language") or default_language or "EN"),
            edition=edition,
            first_edition=first_ed,
            condition=default_condition,
            storage_location=default_storage,
            quantity=1,
            overall_confidence=scan_result.get("overall_confidence", 0.0),
            field_confidences=field_confidences,
            rarity_candidates=list(scan_result.get("rarity_candidates") or []),
            candidates=candidates,
            thumbnail_bytes=thumbnail_bytes,
            raw_metadata=raw_metadata,
        )

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    @staticmethod
    def can_retry(item: ReviewItem) -> bool:
        """Only unresolved camera suggestions, never completed or user-created rows."""
        if (not item or item.status != "pending" or item.resolution or item.candidates
                or item.source != "scan" or item.source_detail != "hands_free"
                or "first_pass" in item.raw_metadata):
            return False
        detail = item.raw_metadata.get("hybrid") or {}
        finish = detail.get("finish") or {}
        return not detail.get("conflict") and (
            not item.card_id or not item.set_code or item.language == "Unknown"
            or not item.field_confidences.get("edition") or len(finish.get("printings", [])) != 1
        )

    def improve_from_retry(self, item_id: str, result: Dict[str, Any]) -> Optional[ReviewItem]:
        """Fill gaps from one compatible exposure; keep the original frame and user fields."""
        with self._lock:
            item = self._find_item_unlocked(item_id)
            cid = result.get("card_id")
            evidence = result.get("hybrid") or {}
            if (not self.can_retry(item) or result.get("no_card_detected") or not cid
                    or (item.card_id and item.card_id != cid) or evidence.get("conflict")
                    or not result.get("name") or result["name"] == "Unknown Card"):
                return None

            # Never splice a new code, variant or edition into a different printing.
            prior = item.raw_metadata.get("hybrid") or {}
            code = result.get("set_code")
            codes = {c for c in (item.set_code, code) if c}
            codes.update(evidence.get("codes") or [])
            if (item.card_id and not evidence and not result.get("catalog_evidence")
                    and result.get("ambiguity_flag")):
                return None
            if (code and result.get("catalog_evidence") and _is_concrete_rarity(result.get("rarity"))
                    and result.get("image_id") and result.get("variant_id") and not evidence.get("finish")):
                row = {k: result[k] for k in ("set_code", "rarity", "image_id", "variant_id")}
                evidence = dict(evidence, codes=[code], finish=dict(
                    card_id=cid, set_code=code, printings=[row], catalog_prefill=True,
                    signals=["Second pass"], suggested=[], reason="Check the prefilled printing."))
            for data in (prior, evidence):
                finish = data.get("finish") or {}
                if finish.get("card_id", cid) != cid:
                    return None
                codes.update(data.get("codes") or [])
                codes.update(p["set_code"] for p in finish.get("printings", ()))
                codes.update(c for c in (finish.get("set_code"), data.get("ranked_print"),
                                         (data.get("localized") or {}).get("physical_code")) if c)
            if len(codes) > 1 or (item.set_code and code != item.set_code):
                return None
            if prior.get("finish") and evidence.get("finish"):
                def variants(detail):
                    return {(p.get("variant_id"), p.get("image_id"), p.get("rarity"))
                            for p in detail["finish"]["printings"]}
                if variants(prior).isdisjoint(variants(evidence)):
                    return None

            # Preserve the first pass unless the new frame actually fills a gap.
            merged = dict(prior)
            added = not item.card_id or (code and not item.set_code)
            for key, value in evidence.items():
                if value and not prior.get(key):
                    merged[key] = value
                    if key in ("finish", "localized", "codes"):
                        added = True
            if merged:
                merged["signals"] = list(dict.fromkeys([*(prior.get("signals") or ()),
                                                        *(evidence.get("signals") or ()), "Second pass"]))
            else:
                merged = dict(signals=["Second pass"], choices=[], frames=result.get("frame_count", 1),
                              codes=[], conflict=False)
            fresh = ReviewQueueService(storage_path=None).enqueue_scan_result(
                dict(result, hybrid=merged, auto_accept=False, candidates=[]),
                source_detail="hands_free", default_language=item.language)
            changes = dict(card_id=cid, name=item.name if item.card_id else fresh.name,
                           set_code=code, reason=fresh.reason, reason_detail=fresh.reason_detail,
                           overall_confidence=max(item.overall_confidence, fresh.overall_confidence))
            confidence = dict(item.field_confidences)
            for field in ("card", "set_code", "art"):
                confidence[field] = max(confidence.get(field, 0), fresh.field_confidences[field])
            if not item.rarity_candidates and fresh.rarity_candidates:
                changes.update(rarity_candidates=fresh.rarity_candidates)
                confidence["rarity"] = max(confidence.get("rarity", 0), fresh.field_confidences["rarity"])
                added = True
            if (result.get("language") not in (None, "", "Unknown") and
                    (fresh.field_confidences["language"] or evidence.get("localized"))):
                if item.language != "Unknown" and item.language != fresh.language and item.card_id:
                    return None
                if item.language != fresh.language:
                    changes["language"] = fresh.language
                    confidence["language"] = fresh.field_confidences["language"]
                    added = True
            if fresh.field_confidences["edition"] and fresh.edition in ("1st Edition", "Unlimited"):
                if confidence.get("edition") or item.first_edition:
                    if item.first_edition != fresh.first_edition:
                        return None
                else:
                    changes.update(edition=fresh.edition, first_edition=fresh.first_edition)
                    confidence["edition"] = fresh.field_confidences["edition"]
                    added = True
            if not added:
                return None
            changes["field_confidences"] = confidence
            metadata = {**item.raw_metadata, "hybrid": merged, "first_pass": item.raw_metadata,
                        "title_only": not bool(code)}
            updated = item.model_copy(update=dict(changes, raw_metadata=metadata))
            index = self._state.items.index(item)
            self._state.items[index] = updated
            try:
                self._maybe_save()
            except Exception:
                self._state.items[index] = item
                raise
            return updated

    def _find_item_unlocked(self, item_id: str) -> Optional[ReviewItem]:
        for item in self._state.items:
            if item.id == item_id:
                return item
        return None

    def get_item(self, item_id: str) -> Optional[ReviewItem]:
        with self._lock:
            return self._find_item_unlocked(item_id)

    def list_items(
        self,
        *,
        status: Optional[str] = "pending",
        source: Optional[str] = None,
        reason: Optional[str] = None,
        search: str = "",
    ) -> List[ReviewItem]:
        with self._lock:
            q = search.strip().lower()
            out: List[ReviewItem] = []
            for item in self._state.items:
                if status is not None and item.status != status:
                    continue
                if source is not None and item.source != source:
                    continue
                if reason is not None and item.reason != reason:
                    continue
                if q:
                    haystack = " ".join(
                        filter(
                            None,
                            [
                                item.name,
                                item.set_code,
                                item.reason,
                                item.source,
                                item.source_detail,
                                *(c.name for c in item.candidates),
                                *(c.set_code or "" for c in item.candidates),
                                *(c.rarity for c in item.candidates),
                            ],
                        )
                    ).lower()
                    if q not in haystack:
                        continue
                out.append(item)
            return out

    def pending_count(self, source: Optional[str] = None) -> int:
        with self._lock:
            return sum(
                1
                for item in self._state.items
                if item.status == "pending" and (source is None or item.source == source)
            )

    def counts_by_reason(self, source: Optional[str] = None) -> Dict[str, int]:
        with self._lock:
            counts = {r: 0 for r in VALID_REASONS}
            for item in self._state.items:
                if item.status != "pending":
                    continue
                if source is not None and item.source != source:
                    continue
                counts[item.reason] = counts.get(item.reason, 0) + 1
            return counts

    def counts_by_source(self) -> Dict[str, int]:
        with self._lock:
            counts = {"scan": 0, "import": 0}
            for item in self._state.items:
                if item.status != "pending":
                    continue
                counts[item.source] = counts.get(item.source, 0) + 1
            return counts

    def can_undo(self) -> bool:
        with self._lock:
            return len(self._state.undo_stack) > 0

    def last_undo_description(self) -> Optional[str]:
        with self._lock:
            if not self._state.undo_stack:
                return None
            return self._state.undo_stack[-1].description

    # ------------------------------------------------------------------
    # Single-Item Resolution, Skip, Discard
    # ------------------------------------------------------------------

    def _build_resolution_for_item(
        self,
        item: ReviewItem,
        *,
        candidate_index: Optional[int] = None,
        candidate: Optional[ReviewCandidate] = None,
        manual_override: Optional[Dict[str, Any]] = None,
        resolution_mode: str = "candidate",
    ) -> ReviewResolution:
        chosen_cand: Optional[ReviewCandidate] = candidate
        if chosen_cand is None and candidate_index is not None:
            if candidate_index < 0 or candidate_index >= len(item.candidates):
                raise IndexError(f"Candidate index {candidate_index} out of range for item {item.id}")
            chosen_cand = item.candidates[candidate_index]

        override = dict(manual_override or {})

        if item.raw_metadata.get("hybrid"):
            from src.services.scanner.localized import language
            code = (override.get("set_code") or "").strip().upper()
            region = re.search(r"-([A-Z]{2})[0-9]+$", code)
            printed = language(code) or (region.group(1) if region else None)
            override["set_code"] = code
            if (resolution_mode != "manual_override" or not override.get("card_id")
                    or (printed and printed != override.get("language"))
                    or not override.get("set_code") or not _is_concrete_rarity(override.get("rarity"))
                    or not override.get("language") or override["language"] == "Unknown"
                    or override.get("edition") not in ("1st Edition", "Unlimited")
                    or override.get("first_edition") is not (override["edition"] == "1st Edition")):
                raise ValueError("Confirm this card, printing, rarity, language and edition individually.")
            _check_finish_choice(item, override)
        if item.raw_metadata.get("title_only") and (
            not override.get("set_code") or not _is_concrete_rarity(override.get("rarity"))
            or not override.get("language") or override["language"] == "Unknown"
        ):
            raise ValueError("Confirm the printing, rarity and language for this camera title.")

        # Strict guard: never silently guess ambiguous rarity
        if item.reason == REASON_AMBIGUOUS_RARITY:
            explicit_rarity = override.get("rarity")
            cand_rarity = chosen_cand.rarity if chosen_cand is not None else None
            if not _is_concrete_rarity(explicit_rarity) and not _is_concrete_rarity(cand_rarity):
                raise ValueError(
                    f"Item {item.id} has ambiguous_rarity; an explicit candidate or rarity override is required."
                )
            if chosen_cand is None and not _is_concrete_rarity(explicit_rarity):
                raise ValueError(
                    f"Item {item.id} has ambiguous_rarity; refusing to silently guess rarity."
                )

        if chosen_cand is None and not override:
            if not item.candidates:
                raise ValueError(f"Item {item.id} has no candidates and no manual override was provided.")
            chosen_cand = item.candidates[0]

        card_id = override.get("card_id", chosen_cand.card_id if chosen_cand else item.card_id)
        name = str(override.get("name", chosen_cand.name if chosen_cand else item.name) or "Unknown Card")
        set_code = override.get("set_code", chosen_cand.set_code if chosen_cand else item.set_code)
        rarity = _normalize_rarity(override.get("rarity", chosen_cand.rarity if chosen_cand else "Unknown"))
        language = str(override.get("language", chosen_cand.language if chosen_cand else item.language) or "EN")

        raw_ed = override.get("edition", chosen_cand.edition if chosen_cand else item.edition)
        raw_first = (
            override["first_edition"]
            if "first_edition" in override
            else (chosen_cand.first_edition if chosen_cand is not None else item.first_edition)
        )
        edition, first_ed = _edition_to_first_ed(raw_ed, raw_first)

        condition = str(override.get("condition", chosen_cand.condition if chosen_cand else item.condition) or "Near Mint")
        storage_location = override.get(
            "storage_location",
            chosen_cand.storage_location if chosen_cand else item.storage_location,
        )
        variant_id = override.get("variant_id", chosen_cand.variant_id if chosen_cand else None)
        image_id = override.get("image_id", chosen_cand.image_id if chosen_cand else None)
        quantity = max(1, int(override.get("quantity", item.quantity)))

        return ReviewResolution(
            item_id=item.id,
            card_id=card_id,
            name=name,
            set_code=set_code,
            rarity=rarity,
            language=language,
            edition=edition,
            first_edition=first_ed,
            condition=condition,
            storage_location=storage_location,
            variant_id=variant_id,
            image_id=image_id,
            quantity=quantity,
            source=item.source,
            source_detail=item.source_detail,
            resolution_mode=resolution_mode,
            committed=False,
        )

    def _push_undo(self, entry: ReviewUndoEntry) -> None:
        self._state.undo_stack.append(entry)
        if len(self._state.undo_stack) > self.max_undo_entries:
            self._state.undo_stack = self._state.undo_stack[-self.max_undo_entries :]

    def _snapshot_item_state(self, item: ReviewItem) -> Dict[str, Any]:
        return {
            "item_id": item.id,
            "status": item.status,
            "resolution": item.resolution.model_dump(mode="json") if item.resolution else None,
        }

    def resolve_item(
        self,
        item_id: str,
        *,
        candidate_index: Optional[int] = None,
        candidate: Optional[ReviewCandidate] = None,
        manual_override: Optional[Dict[str, Any]] = None,
    ) -> ReviewResolution:
        """Resolves a single pending item and pushes an undo entry."""
        with self._lock:
            item = self._find_item_unlocked(item_id)
            if item is None:
                raise KeyError(f"Review item not found: {item_id}")
            if item.status != "pending":
                raise ValueError(f"Review item {item_id} is not pending (status={item.status})")

            mode = "manual_override" if (manual_override and candidate is None and candidate_index is None) else "candidate"
            resolution = self._build_resolution_for_item(
                item,
                candidate_index=candidate_index,
                candidate=candidate,
                manual_override=manual_override,
                resolution_mode=mode,
            )

            prev = self._snapshot_item_state(item)
            item.status = "resolved"
            item.resolution = resolution

            self._push_undo(
                ReviewUndoEntry(
                    action="resolve",
                    description=f"Resolved {resolution.name} ({resolution.set_code or '???'} · {resolution.rarity})",
                    previous_states=[prev],
                    added_resolutions=[resolution],
                )
            )
            self._maybe_save()
            return resolution

    def skip_item(self, item_id: str) -> ReviewItem:
        """Marks a pending item as skipped with undo support."""
        with self._lock:
            item = self._find_item_unlocked(item_id)
            if item is None:
                raise KeyError(f"Review item not found: {item_id}")
            if item.status != "pending":
                raise ValueError(f"Review item {item_id} is not pending (status={item.status})")

            prev = self._snapshot_item_state(item)
            item.status = "skipped"
            self._push_undo(
                ReviewUndoEntry(
                    action="skip",
                    description=f"Skipped {item.name}",
                    previous_states=[prev],
                    added_resolutions=[],
                )
            )
            self._maybe_save()
            return item

    def discard_item(self, item_id: str) -> ReviewItem:
        """Marks a pending item as discarded with undo support."""
        with self._lock:
            item = self._find_item_unlocked(item_id)
            if item is None:
                raise KeyError(f"Review item not found: {item_id}")
            if item.status != "pending":
                raise ValueError(f"Review item {item_id} is not pending (status={item.status})")

            prev = self._snapshot_item_state(item)
            item.status = "discarded"
            self._push_undo(
                ReviewUndoEntry(
                    action="discard",
                    description=f"Discarded {item.name}",
                    previous_states=[prev],
                    added_resolutions=[],
                )
            )
            self._maybe_save()
            return item

    def undo_last(
        self,
        on_reverse_resolutions: Optional[Callable[[List[ReviewResolution]], Any]] = None,
    ) -> Optional[ReviewUndoEntry]:
        """
        Reverses the last single or batch resolve/skip/discard action.

        If `on_reverse_resolutions` is supplied and the undone entry produced
        collection/session resolutions, invokes it with the exact list of
        `ReviewResolution` objects to reverse.
        """
        with self._lock:
            if not self._state.undo_stack:
                return None
            entry = self._state.undo_stack.pop()
            for snap in entry.previous_states:
                item = self._find_item_unlocked(snap["item_id"])
                if item is None:
                    continue
                item.status = snap["status"]
                item.resolution = (
                    ReviewResolution.model_validate(snap["resolution"])
                    if snap.get("resolution") is not None
                    else None
                )
            self._maybe_save()

        if on_reverse_resolutions is not None and entry.added_resolutions:
            on_reverse_resolutions(list(entry.added_resolutions))
        return entry

    # ------------------------------------------------------------------
    # Batch Grouping & Batch Operations
    # ------------------------------------------------------------------

    def group_similar_items(
        self,
        *,
        group_by: str = "auto",
        source: Optional[str] = None,
    ) -> List[ReviewGroup]:
        """
        Groups pending items so repeated ambiguities (e.g. 12 copies from the same pack)
        can be resolved in one action.

        `group_by`:
          - "auto": groups by (card_id, reason) when card_id is known, else (set_code, reason), else (name, reason)
          - "card_reason": groups by (card_id, reason)
          - "set_reason": groups by (set_code, reason)
        """
        with self._lock:
            buckets: Dict[str, List[ReviewItem]] = {}
            for item in self._state.items:
                if item.status != "pending":
                    continue
                if source is not None and item.source != source:
                    continue

                if group_by == "card_reason":
                    key = f"card:{item.card_id or item.name.lower()}|reason:{item.reason}"
                elif group_by == "set_reason":
                    key = f"set:{(item.set_code or 'UNKNOWN').upper()}|reason:{item.reason}"
                else:
                    if item.card_id is not None:
                        key = f"card:{item.card_id}|set:{(item.set_code or '').upper()}|reason:{item.reason}"
                    elif item.set_code:
                        key = f"set:{item.set_code.upper()}|reason:{item.reason}"
                    else:
                        key = f"name:{item.name.lower()}|reason:{item.reason}"

                buckets.setdefault(key, []).append(item)

            groups: List[ReviewGroup] = []
            for key, items in buckets.items():
                sample = items[0]
                # Collect rarities shared across items in the group
                rarity_sets: List[set] = []
                for it in items:
                    it_rarities = {
                        r for r in it.rarity_candidates if _is_concrete_rarity(r)
                    } | {
                        c.rarity for c in it.candidates if _is_concrete_rarity(c.rarity)
                    }
                    if it_rarities:
                        rarity_sets.append(it_rarities)
                shared_rarities = sorted(set.intersection(*rarity_sets)) if rarity_sets else []

                reason_lbl = REASON_LABELS.get(sample.reason, sample.reason)
                set_part = f" ({sample.set_code})" if sample.set_code else ""
                label = f"{len(items)}x {sample.name}{set_part} · {reason_lbl}"
                groups.append(
                    ReviewGroup(
                        group_key=key,
                        label=label,
                        reason=sample.reason,
                        card_id=sample.card_id,
                        set_code=sample.set_code,
                        name=sample.name,
                        item_ids=[it.id for it in items],
                        count=len(items),
                        shared_rarities=shared_rarities,
                    )
                )

            groups.sort(key=lambda g: (-g.count, g.name.lower(), g.group_key))
            return groups

    def batch_resolve(
        self,
        item_ids: Sequence[str],
        *,
        candidate_index: Optional[int] = None,
        candidate_selector: Optional[Callable[[ReviewItem], Union[ReviewCandidate, Dict[str, Any]]]] = None,
        override: Optional[Dict[str, Any]] = None,
        allow_mixed_sets_for_rarity: bool = False,
    ) -> List[ReviewResolution]:
        """
        Atomically resolves multiple pending items as a single undoable batch.

        Safety invariants:
        - Never silently guesses `ambiguous_rarity`: every `ambiguous_rarity` item must receive
          an explicit concrete rarity (via `override["rarity"]`, `candidate_index`, or `candidate_selector`).
        - If `override` specifies `rarity`, all targeted items must share the same `set_code`
          unless `allow_mixed_sets_for_rarity=True`.
        - All validation runs before mutating any item (atomic all-or-nothing).
        """
        with self._lock:
            unique_ids = list(dict.fromkeys(item_ids))
            if not unique_ids:
                return []

            items: List[ReviewItem] = []
            for iid in unique_ids:
                it = self._find_item_unlocked(iid)
                if it is None:
                    raise KeyError(f"Review item not found: {iid}")
                if it.status != "pending":
                    raise ValueError(f"Review item {iid} is not pending (status={it.status})")
                if it.raw_metadata.get("hybrid"):
                    raise ValueError("Confirm hybrid evidence individually before batch resolution.")
                items.append(it)

            # Same-set guard when applying a batch rarity override
            if override and _is_concrete_rarity(override.get("rarity")) and not allow_mixed_sets_for_rarity:
                distinct_sets = {(it.set_code or "").upper() for it in items if it.set_code}
                if len(distinct_sets) > 1:
                    raise ValueError(
                        f"Refusing to apply a single rarity override across mixed sets: {sorted(distinct_sets)}"
                    )

            # Pre-validate and build all resolutions before mutating state
            planned: List[Tuple[ReviewItem, ReviewResolution]] = []
            for it in items:
                chosen_cand: Optional[ReviewCandidate] = None
                item_override: Dict[str, Any] = dict(override or {})

                if candidate_selector is not None:
                    sel = candidate_selector(it)
                    if isinstance(sel, ReviewCandidate):
                        chosen_cand = sel
                    elif isinstance(sel, dict):
                        item_override.update(sel)
                    else:
                        raise TypeError("candidate_selector must return ReviewCandidate or dict")
                elif candidate_index is not None:
                    if candidate_index < 0 or candidate_index >= len(it.candidates):
                        raise IndexError(f"Candidate index {candidate_index} out of range for item {it.id}")
                    chosen_cand = it.candidates[candidate_index]
                elif it.reason == REASON_AMBIGUOUS_RARITY:
                    # Must have an explicit concrete rarity in override; never fall back to candidates[0]
                    if not _is_concrete_rarity(item_override.get("rarity")):
                        raise ValueError(
                            f"Batch resolve refused: item {it.id} has ambiguous_rarity without explicit rarity selection."
                        )
                    # Try to match a candidate with the explicitly chosen rarity to preserve variant_id/image_id
                    target_rarity = str(item_override["rarity"]).strip().lower()
                    for c in it.candidates:
                        if c.rarity.strip().lower() == target_rarity:
                            chosen_cand = c
                            break

                mode = "batch_override" if (item_override and chosen_cand is None) else "batch_candidate"
                res = self._build_resolution_for_item(
                    it,
                    candidate=chosen_cand,
                    manual_override=item_override or None,
                    resolution_mode=mode,
                )
                planned.append((it, res))

            # Commit all mutations atomically
            prev_states: List[Dict[str, Any]] = []
            resolutions: List[ReviewResolution] = []
            for it, res in planned:
                prev_states.append(self._snapshot_item_state(it))
                it.status = "resolved"
                it.resolution = res
                resolutions.append(res)

            self._push_undo(
                ReviewUndoEntry(
                    action="batch_resolve",
                    description=f"Batch resolved {len(resolutions)} items",
                    previous_states=prev_states,
                    added_resolutions=resolutions,
                )
            )
            self._maybe_save()
            return resolutions

    def batch_accept_above_threshold(
        self,
        min_confidence: float = 0.85,
        *,
        source: Optional[str] = None,
        item_ids: Optional[Sequence[str]] = None,
    ) -> List[ReviewResolution]:
        """
        Accepts top candidates for pending items meeting `min_confidence`.

        STRICTLY EXCLUDES all items with unresolved rarity or printing ambiguity
        (`ambiguous_rarity`, `ambiguous_art`, `ambiguous_variant`, multiple
        `rarity_candidates`, or non-concrete top rarity such as `"Unknown"`).
        Uses calibrated confidence without inflating via raw heuristic scores.
        """
        threshold = _normalize_confidence(min_confidence)
        with self._lock:
            allowed_ids = set(item_ids) if item_ids is not None else None
            eligible_ids: List[str] = []
            for it in self._state.items:
                if it.status != "pending":
                    continue
                if source is not None and it.source != source:
                    continue
                if allowed_ids is not None and it.id not in allowed_ids:
                    continue
                # STRICT SAFETY INVARIANT: never silently accept unresolved rarity/printing
                if has_unresolved_rarity_or_printing(it):
                    continue
                top = it.candidates[0]
                if top.card_id is None or not top.set_code:
                    continue
                effective_conf = (
                    min(top.confidence, it.overall_confidence)
                    if it.overall_confidence > 0.0
                    else top.confidence
                )
                if effective_conf < threshold:
                    continue
                eligible_ids.append(it.id)

            if not eligible_ids:
                return []

            prev_states: List[Dict[str, Any]] = []
            resolutions: List[ReviewResolution] = []
            for iid in eligible_ids:
                it = self._find_item_unlocked(iid)
                assert it is not None
                res = self._build_resolution_for_item(
                    it,
                    candidate_index=0,
                    resolution_mode="batch_threshold",
                )
                prev_states.append(self._snapshot_item_state(it))
                it.status = "resolved"
                it.resolution = res
                resolutions.append(res)

            self._push_undo(
                ReviewUndoEntry(
                    action="batch_resolve",
                    description=f"Auto-accepted {len(resolutions)} items (>={int(round(threshold * 100))}%)",
                    previous_states=prev_states,
                    added_resolutions=resolutions,
                )
            )
            self._maybe_save()
            return resolutions

    def batch_discard(self, item_ids: Sequence[str]) -> List[ReviewItem]:
        """Atomically discards multiple pending items as a single undoable batch."""
        with self._lock:
            unique_ids = list(dict.fromkeys(item_ids))
            if not unique_ids:
                return []

            items: List[ReviewItem] = []
            for iid in unique_ids:
                it = self._find_item_unlocked(iid)
                if it is None:
                    raise KeyError(f"Review item not found: {iid}")
                if it.status != "pending":
                    raise ValueError(f"Review item {iid} is not pending (status={it.status})")
                items.append(it)

            prev_states: List[Dict[str, Any]] = []
            for it in items:
                prev_states.append(self._snapshot_item_state(it))
                it.status = "discarded"

            self._push_undo(
                ReviewUndoEntry(
                    action="batch_discard",
                    description=f"Discarded {len(items)} items",
                    previous_states=prev_states,
                    added_resolutions=[],
                )
            )
            self._maybe_save()
            return items

    # ------------------------------------------------------------------
    # Commit & Housekeeping
    # ------------------------------------------------------------------

    def commit_resolved(self, item_ids: Optional[Sequence[str]] = None) -> List[ReviewResolution]:
        """
        Returns ONLY explicitly resolved, uncommitted items and marks them committed.

        NEVER drops, modifies, or auto-guesses pending items.
        """
        with self._lock:
            allowed = set(item_ids) if item_ids is not None else None
            committed: List[ReviewResolution] = []
            for it in self._state.items:
                if it.status != "resolved" or it.resolution is None:
                    continue
                if it.resolution.committed:
                    continue
                if allowed is not None and it.id not in allowed:
                    continue
                it.resolution.committed = True
                committed.append(it.resolution)
            if committed:
                self._maybe_save()
            return committed

    def purge_completed(self) -> int:
        """Removes committed/skipped/discarded items while preserving all pending items."""
        with self._lock:
            before = len(self._state.items)
            kept: List[ReviewItem] = []
            removed_scans = []
            for it in self._state.items:
                if it.status == "pending" or (it.status == "resolved" and it.resolution and not it.resolution.committed):
                    kept.append(it)
                else:
                    if it.source == "scan":
                        removed_scans.append(it)
                    if it.id in self._thumb_order:
                        self._thumb_order.remove(it.id)
            self._state.items = kept
            removed = before - len(kept)
            if removed > 0:
                self._maybe_save()
                for item in removed_scans:
                    try:
                        self._delete_frame(item)
                    except (OSError, ValueError) as exc:
                        logger.warning("Could not purge review frame (%s)", type(exc).__name__)
            return removed
