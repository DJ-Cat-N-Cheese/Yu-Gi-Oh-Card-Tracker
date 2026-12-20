from collections import deque
import logging
import re
import threading
import queue
import time
import base64
import asyncio
import os
import uuid
import shutil
import tempfile
from typing import Optional, Dict, Any, List, Tuple, Union, Callable

try:
    import numpy as np
except ImportError:
    np = None

from src.services.scanner import SCANNER_AVAILABLE
from src.services.scanner import lazy_module

cv2 = lazy_module("cv2")  # imported on first use (#613); None when not installed

from src.services.scanner.previews import CapturePreviews
from src.services.scanner.field_recording import record_result
from src.services.scanner.title_review import read_title
from src.services.scanner import hybrid
from src.services.scanner.finish_evidence import catalog_rows, concrete_rarity, finish_review
from src.services.scanner.models import (
    ScanRequest, ScanResult, ScanDebugReport, OCRResult, ScanStep, ScanEvent,
    CandidatePrinting, FallbackSuggestion, require_individual_confirmation,
)
from src.services.scanner.fallback import FallbackRecognizer, DisabledFallbackRecognizer
try:
    from src.services.scanner.rarity_classifier import (
        RARITY_TIERS,
        constrain_with_db_rarities,
    )
except ImportError:
    RARITY_TIERS = ("Common", "Rare", "Super Rare", "Ultra Rare", "Secret Rare", "Textured Holo")
    constrain_with_db_rarities = None

from src.services.scanner import art_index as art_store
import sys as _sys

# The pipeline imports torch, EasyOCR, DocTR and ultralytics: never at app start (#613).
# ScannerManager.scanner imports it on the first scan. A pipeline that is already
# imported (or stubbed by a test) is used as is.
_preloaded_pipeline = _sys.modules.get("src.services.scanner.pipeline")
CardScanner = getattr(_preloaded_pipeline, "CardScanner", None) if SCANNER_AVAILABLE else None

# Unload the models after this many seconds without a scan (0 keeps them loaded).
try:
    IDLE_UNLOAD_SECONDS = max(0.0, float(os.environ.get("OPENYUGI_SCANNER_IDLE_UNLOAD_SECONDS", "600") or 0))
except ValueError:
    IDLE_UNLOAD_SECONDS = 600.0
LEGACY_ART_CACHES = ("art_index_yolo.npz", "art_index_yolo.pkl")
# An art-embedding hit alone (no name, set code or passcode agreeing) proposes a card only
# at or above this cosine similarity. Calibrated on the reference images (#616 R1-01):
# degraded copies of indexed cards score >= 0.72; non-card photos score <= 0.45.
# Weaker art hits (>= art_threshold) still support a card proposed by OCR.
ART_ONLY_MIN_SCORE = 0.60
ART_INDEX_RECHECK_SECONDS = 600.0  # how often a scan looks for new or changed images


def _card_scanner_class():
    global CardScanner
    if CardScanner is None and SCANNER_AVAILABLE:
        from src.services.scanner.pipeline import CardScanner as _cls
        CardScanner = _cls
    return CardScanner


def _passcode_int(value: Any) -> Optional[int]:
    """An OCR passcode as the card id (8 digits, leading zeros allowed), else None."""
    digits = re.sub(r"\D", "", str(value or ""))
    return int(digits) if 6 <= len(digits) <= 9 and int(digits) > 0 else None


PASSCODE_MAX_EDITS = 2  # OCR misreads 1-2 digits; another card within 2 edits by chance: ~0.03 %


def passcode_agrees(passcode: Optional[int], card_id: Optional[int]) -> bool:
    """The printed passcode (OCR, up to PASSCODE_MAX_EDITS digit errors) names ``card_id``."""
    if passcode is None or card_id is None:
        return False
    a, b = f"{passcode:08d}", f"{int(card_id):08d}"
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] <= PASSCODE_MAX_EDITS


class _SharedScannerState:
    """Models and art index shared by the manager and its per-scan copies (``copy.copy``)."""

    def __init__(self):
        self.scanner: Any = None
        self.load_lock = threading.Lock()
        self.load_error: Optional[str] = None
        self.last_used = time.monotonic()
        self.reaper: Optional[threading.Thread] = None
        self.art_index: Optional[art_store.ArtIndex] = None
        self.art_lock = threading.Lock()
        self.art_build_thread: Optional[threading.Thread] = None
        self.art_file_count = 0
        self.verified_placement = None
        self.art_progress: Tuple[int, int] = (0, 0)
        self.art_checked_at = float("-inf")  # never checked
        self.verifier: Any = None  # ArtVerifier bound to ``scanner`` (#626)

from src.services.ygo_api import ygo_service
from src.services.image_manager import image_manager
from src.core.utils import (
    normalize_set_code,
    normalize_set_code_format_safe,
    normalize_card_name,
    extract_language_code,
)
from nicegui import run

logger = logging.getLogger(__name__)


def parse_image_id_from_filename(filename: Optional[str]) -> Optional[int]:
    """
    Safely parses a numeric card/image ID from an image filename.
    Handles standard ('12345.jpg') as well as suffixed ('12345_high.jpg',
    '12345_cropped.jpg') filenames without raising ValueError.
    """
    if not filename:
        return None
    stem = os.path.splitext(os.path.basename(filename))[0]
    m = re.match(r'^(\d+)(?:_.*)?$', stem)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _align_burst_frame(primary, extra):
    """Correct small contour jitter before interpreting pixel changes as foil."""
    if cv2 is None or primary.shape != extra.shape:
        return None
    h, w = primary.shape[:2]
    # Compare interior artwork, excluding the common card frame. Search only
    # small translations since both images were independently rectified.
    if (h, w) != (875, 600):
        return None
    anchor = cv2.cvtColor(primary, cv2.COLOR_BGR2GRAY)
    other = cv2.cvtColor(extra, cv2.COLOR_BGR2GRAY)
    # Median across nine tiles tolerates a localized reflection without
    # allowing one common logo or a shared border to identify the card.
    tiles = []
    for row in (190, 310, 430):
        for col in (120, 240, 360):
            tile = anchor[row:row + 120, col:col + 120]
            if tile.std() < 8:
                continue
            search = other[row - 12:row + 132, col - 12:col + 132]
            tiles.append(cv2.matchTemplate(search, tile, cv2.TM_CCOEFF_NORMED))
    if len(tiles) < 5:
        return None
    _, peak, _, (x, y) = cv2.minMaxLoc(np.median(tiles, axis=0))
    if peak < 0.90 or x in (0, 24) or y in (0, 24):
        return None
    shift = np.float32([[1, 0, 12 - x], [0, 1, 12 - y]])
    return cv2.warpAffine(extra, shift, (w, h), borderMode=cv2.BORDER_REPLICATE)


class ScanAborted(Exception):
    pass


class _PageQueue(queue.Queue):
    """Preserve FIFO per camera page without blocking on other pages."""

    def get_for_page(self, page_id):
        if not page_id:
            return self.get_nowait()
        with self.mutex:
            for index, item in enumerate(self.queue):
                owner = item.get("preview_page") if isinstance(item, dict) else item.preview_page
                if owner and owner != page_id and CapturePreviews.active(owner):
                    continue
                # An unowned task or a deleted page can be drained on reopen.
                del self.queue[index]
                self.not_full.notify()
                return item
        raise queue.Empty


class ScannerManager:
    def __init__(self):
        self.running = False
        self._shared = _SharedScannerState()  # the models load on the first scan (#613)

        # Queues
        self.scan_queue: List[ScanRequest] = []
        self.queue_lock = threading.Lock()
        self._decisions = deque(maxlen=50)
        self.max_queue_size: int = 128
        # One scan at a time on the shared OCR/vision models and art index: taken by the
        # Scan page worker and by the scan API (src/services/scan_api.py).
        self.inference_lock = threading.Lock()

        self.lookup_queue = _PageQueue() # Best result -> DB Lookup
        self.result_queue = _PageQueue() # Finished results (ScanResult) -> UI
        self.notification_queue = queue.Queue() # Notifications -> UI

        self.thread: Optional[threading.Thread] = None
        self.instance_id = str(uuid.uuid4())[:6]
        logger.info(f"ScannerManager initialized with ID: {self.instance_id}")

        # State
        self.is_processing = False
        self.paused = True  # Default to paused (Stopped)
        self.status_message = "Stopped"

        # Debug JPEG disk churn is disabled by default; opt-in via options or flag
        self.save_debug_images: bool = False

        # Strictly async & optional Tier 3 fallback recognizer (disabled by default)
        self.fallback_recognizer: FallbackRecognizer = DisabledFallbackRecognizer()

        # Debug State (using Model)
        self.debug_state = ScanDebugReport() if SCANNER_AVAILABLE else None

        # Event System
        self.listeners: List[Callable[[ScanEvent], None]] = []
        self.listeners_lock = threading.Lock()

        self.debug_dir = "debug/scans"
        self.images_dir = "data/images"
        self.queue_dir = "scans/queue"
        self.temp_dir = "data/scans/temp"
        os.makedirs(self.debug_dir, exist_ok=True)
        os.makedirs(self.queue_dir, exist_ok=True)
        os.makedirs(self.temp_dir, exist_ok=True)

    # --- Models: loaded on first use, unloaded when idle (#613) ---------------------

    @property
    def _state(self) -> _SharedScannerState:
        """State shared with per-scan copies (``copy.copy`` keeps the reference)."""
        state = self.__dict__.get("_shared")
        if state is None:  # built with __new__ (tests)
            state = self.__dict__["_shared"] = _SharedScannerState()
        return state

    @property
    def scanner(self) -> Any:
        """The OCR/vision pipeline; imports and builds it on first use."""
        shared = self._state
        shared.last_used = time.monotonic()
        if shared.scanner is None and SCANNER_AVAILABLE and shared.load_error is None:
            self._load_scanner()
        return shared.scanner

    @scanner.setter
    def scanner(self, value: Any) -> None:
        self._state.scanner = value

    @property
    def loaded_scanner(self) -> Any:
        """The pipeline if it is loaded, without loading it."""
        return self._state.scanner

    @property
    def scanner_load_error(self) -> Optional[str]:
        return self._state.load_error

    def _load_scanner(self) -> None:
        shared = self._state
        with shared.load_lock:
            if shared.scanner is not None or shared.load_error is not None:
                return
            started = time.monotonic()
            try:
                cls = _card_scanner_class()
                shared.scanner = cls() if cls is not None else None
            except Exception as e:  # e.g. torch present but broken: report instead of crashing every scan
                shared.load_error = f"{type(e).__name__}: {e}"
                logger.error(f"Scanner pipeline failed to load: {shared.load_error}")
                return
            logger.info(f"Scanner pipeline loaded in {time.monotonic() - started:.1f}s")
            if self.debug_state is not None and shared.scanner is not None:
                self.debug_state.device = getattr(shared.scanner, "device", "cpu")
            if IDLE_UNLOAD_SECONDS > 0 and (shared.reaper is None or not shared.reaper.is_alive()):
                shared.reaper = threading.Thread(target=self._unload_when_idle, name="scanner-idle-unload",
                                                 daemon=True)
                shared.reaper.start()

    def _unload_when_idle(self) -> None:
        shared = self._state
        while shared.scanner is not None:
            time.sleep(min(30.0, max(1.0, IDLE_UNLOAD_SECONDS / 4)))
            if time.monotonic() - shared.last_used >= IDLE_UNLOAD_SECONDS:
                self.release_models()

    def release_models(self) -> bool:
        """Drops the loaded models (they load again on the next scan). ``False`` while busy."""
        shared = self._state
        building = shared.art_build_thread is not None and shared.art_build_thread.is_alive()
        if shared.scanner is None or building or self.is_processing:
            return False
        if not self.inference_lock.acquire(blocking=False):
            return False
        try:
            shared.scanner = None
            shared.verifier = None
        finally:
            self.inference_lock.release()
        import gc

        gc.collect()
        torch = _sys.modules.get("torch")
        for backend in ("cuda", "mps"):
            try:
                module = getattr(torch, backend, None)
                if module is not None and getattr(module, "is_available", lambda: False)():
                    module.empty_cache()
            except Exception:
                pass
        try:  # glibc keeps freed arenas: hand them back to the OS
            import ctypes

            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass
        logger.info("Scanner models unloaded after being idle")
        return True

    def register_listener(self, callback: Callable[["ScanEvent"], None]):
        """Registers a callback for scanner events."""
        with self.listeners_lock:
            if callback not in self.listeners:
                self.listeners.append(callback)

    def unregister_listener(self, callback: Callable[["ScanEvent"], None]):
        with self.listeners_lock:
            if callback in self.listeners:
                self.listeners.remove(callback)

    def _emit(self, event_type: str, data: Dict[str, Any] = {}):
        """Emits an event to all listeners."""
        if not SCANNER_AVAILABLE: return

        # Include current snapshot
        snapshot = self.debug_state.model_copy() if self.debug_state else None
        if snapshot is not None:
            with self.queue_lock:
                snapshot.queue_len = len(self.scan_queue)

        event = ScanEvent(type=event_type, data=data, snapshot=snapshot)

        with self.listeners_lock:
            for listener in self.listeners:
                try:
                    listener(event)
                except Exception as e:
                    logger.error(f"Error in event listener: {e}")

    def start(self):
        if not SCANNER_AVAILABLE:
            logger.error("Scanner dependencies missing. Cannot start.")
            return

        if self.thread and self.thread.is_alive():
            if not self.running:
                logger.warning("Scanner worker is still shutting down; refusing to start a duplicate thread")
            return

        self.running = True
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.thread.start()
        logger.info(f"Scanner started (Client-Side Mode)")
        self._emit("status_update", {"status": "Started"})

    def stop(self):
        if not self.running and not (self.thread and self.thread.is_alive()):
            return

        self.running = False
        if self.thread:
            self.thread.join(timeout=2.0)
            if self.thread.is_alive():
                logger.warning("Scanner worker did not stop within 2 seconds; retaining thread reference")
            else:
                self.thread = None
        logger.info("Scanner stopped")
        self._emit("status_update", {"status": "Stopped"})

    def submit_frame_bytes(
        self,
        image_bytes: bytes,
        options: Dict[str, Any],
        label: str = "Hands-Free Scan",
        filename: Optional[str] = None,
    ) -> Optional[str]:
        """
        Fast in-memory scan submission (zero disk writes to scans/queue/).
        Preferred for continuous hands-free scanning to eliminate disk churn.
        """
        if not image_bytes:
            logger.warning("submit_frame_bytes called with empty image_bytes")
            return None

        if not filename:
            filename = f"hf_{int(time.time())}_{uuid.uuid4().hex[:6]}.jpg"

        request = ScanRequest(
            id=str(uuid.uuid4())[:8],
            timestamp=time.time(),
            filepath=None,
            options=dict(options or {}),
            type=label,
            filename=filename,
            image_bytes=bytes(image_bytes),
        )

        if request.options.get("field_attempt"):
            request.options["field_request"] = request.id
        dropped_queue_len: Optional[int] = None
        max_q = getattr(self, "max_queue_size", 128)
        with self.queue_lock:
            if max_q and max_q > 0 and len(self.scan_queue) >= max_q:
                dropped_queue_len = len(self.scan_queue)
            else:
                self.scan_queue.append(request)

        if dropped_queue_len is not None:
            logger.warning(f"Scanner queue full ({dropped_queue_len}/{max_q}); dropping in-memory frame {filename}")
            self.notification_queue.put(("warning", "Scanner queue full — slow down slightly to let recognition catch up."))
            self._emit("queue_full", {"queue_len": dropped_queue_len, "max_queue_size": max_q})
            return None

        self._log_debug(f"Scan Queued (In-Memory): {label}")
        self._emit("scan_queued", {"filename": filename, "in_memory": True})
        return request.id

    def submit_frame_burst(
        self,
        frames_bytes: List[bytes],
        options: Dict[str, Any],
        label: str = "Hands-Free Burst",
        filename: Optional[str] = None,
    ) -> Optional[str]:
        """
        Multi-frame in-memory burst submission (typically 3-5 frames) enabling
        temporal specular rarity classification, glare-suppressed edition
        detection, and temporal-median alt-art discrimination with zero disk churn.
        Single-frame ``submit_frame_bytes`` / ``submit_scan`` remain 100% compatible.
        """
        valid_frames = [bytes(fb) for fb in (frames_bytes or []) if fb]
        if not valid_frames:
            logger.warning("submit_frame_burst called with empty frames_bytes")
            return None

        if not filename:
            filename = f"burst_{int(time.time())}_{uuid.uuid4().hex[:6]}.jpg"

        primary_frame = valid_frames[len(valid_frames) // 2]
        request = ScanRequest(
            id=str(uuid.uuid4())[:8],
            timestamp=time.time(),
            filepath=None,
            options=dict(options or {}),
            type=label,
            filename=filename,
            image_bytes=primary_frame,
            frames_bytes=valid_frames,
        )

        if request.options.get("field_attempt"):
            request.options["field_request"] = request.id
        dropped_queue_len: Optional[int] = None
        max_q = getattr(self, "max_queue_size", 128)
        with self.queue_lock:
            if max_q and max_q > 0 and len(self.scan_queue) >= max_q:
                dropped_queue_len = len(self.scan_queue)
            else:
                self.scan_queue.append(request)

        if dropped_queue_len is not None:
            logger.warning(f"Scanner queue full ({dropped_queue_len}/{max_q}); dropping burst {filename}")
            self.notification_queue.put(("warning", "Scanner queue full — slow down slightly to let recognition catch up."))
            self._emit("queue_full", {"queue_len": dropped_queue_len, "max_queue_size": max_q})
            return None

        self._log_debug(f"Burst Queued (In-Memory, {len(valid_frames)}f): {label}")
        self._emit("scan_queued", {"filename": filename, "in_memory": True, "frame_count": len(valid_frames)})
        return request.id

    def _decode_task_frame(self, task: ScanRequest) -> Any:
        """Decodes a ScanRequest primary frame from in-memory bytes or legacy disk filepath."""
        if cv2 is None:
            return None
        if task.image_bytes is not None:
            if np is None:
                return None
            buf = np.frombuffer(task.image_bytes, dtype=np.uint8)
            if buf.size == 0:
                return None
            return cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if task.filepath:
            return cv2.imread(task.filepath)
        return None

    def _decode_task_frames(self, task: ScanRequest) -> List[Any]:
        """Decodes all frames in a multi-frame burst, or [primary_frame] for single-frame tasks."""
        if task.frames_bytes and cv2 is not None and np is not None:
            decoded: List[Any] = []
            for fb in task.frames_bytes:
                if not fb:
                    continue
                buf = np.frombuffer(fb, dtype=np.uint8)
                if buf.size == 0:
                    continue
                img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
                if img is not None:
                    decoded.append(img)
            if decoded:
                return decoded
        primary = self._decode_task_frame(task)
        return [primary] if primary is not None else []

    def submit_scan(self, image_data: bytes, options: Dict[str, Any], label: str = "Manual Scan", filename: str = None):
        """Submits a scan task to the queue."""
        if not filename:
             filename = f"scan_{int(time.time())}_{uuid.uuid4().hex[:6]}.jpg"

        filepath = os.path.join(self.queue_dir, filename)

        # Save file to disk
        try:
            with open(filepath, "wb") as f:
                f.write(image_data)
        except Exception as e:
            logger.error(f"Failed to write scan file {filepath}: {e}")
            self.notification_queue.put(("negative", f"Failed to save scan: {e}"))
            return

        if SCANNER_AVAILABLE:
            request = ScanRequest(
                id=str(uuid.uuid4())[:8],
                timestamp=time.time(),
                filepath=filepath,
                options=options,
                type=label,
                filename=filename
            )

            with self.queue_lock:
                self.scan_queue.append(request)

            self._log_debug(f"Scan Queued: {label}")
            self._emit("scan_queued", {"filename": filename})

    def pause(self):
        self.paused = True
        if self.debug_state: self.debug_state.paused = True
        self._log_debug("Scanner Paused")
        self._emit("status_update", {"paused": True})

    def resume(self):
        self.paused = False
        if self.debug_state: self.debug_state.paused = False
        self._log_debug("Scanner Resumed")
        self._emit("status_update", {"paused": False})

    def toggle_pause(self):
        if self.paused:
            self.resume()
        else:
            self.pause()

    def is_paused(self) -> bool:
        return self.paused

    def is_idle(self) -> bool:
        """Check if the scanner has no pending work."""
        with self.queue_lock:
            scan_empty = len(self.scan_queue) == 0
        return (scan_empty and 
                self.lookup_queue.empty() and 
                self.result_queue.empty() and
                not self.is_processing)

    def capture_capacity(self):
        """Actual shared camera backlog, without serializing image requests."""
        with self.queue_lock:
            return len(self.scan_queue), self.max_queue_size

    def get_queue_snapshot(self) -> List[Dict[str, Any]]:
        with self.queue_lock:
            if SCANNER_AVAILABLE:
                return [req.model_dump() for req in self.scan_queue]
            return []

    def remove_scan_request(self, request_id: str):
        with self.queue_lock:
            # A bypassing manual scan or a completed job may have moved
            # every row since the UI last rendered the queue.
            index = next((i for i, task in enumerate(self.scan_queue) if task.id == request_id), None)
            if index is None or (index == 0 and self.is_processing):
                return False
            removed = self.scan_queue.pop(index)
            remaining = len(self.scan_queue)
        # _emit takes the queue lock to snapshot the backlog. The user
        # can remove a waiting placement during a long model warmup.
        if removed.filepath and os.path.exists(removed.filepath):
            try:
                os.remove(removed.filepath)
            except OSError:
                pass
        record_result(removed.options, failure="removed")
        self._log_debug(f"Removed item {removed.id} from queue")
        self._emit("status_update", {"queue_len": remaining})
        return True

    def get_debug_snapshot(self) -> Dict[str, Any]:
        with self.queue_lock:
            if self.debug_state:
                self.debug_state.queue_len = len(self.scan_queue)
                return self.debug_state.model_dump()
            return {}

    def _log_debug(self, message: str):
        if not self.debug_state: return
        timestamp = time.strftime("%H:%M:%S")
        entry = f"[{timestamp}] {message}"
        # Prepend log, keep last 20
        self.debug_state.logs.insert(0, entry)
        if len(self.debug_state.logs) > 20:
             self.debug_state.logs = self.debug_state.logs[:20]

    def get_status(self) -> str:
        return self.status_message

    def get_latest_result(self, page_id=None) -> Optional[Dict[str, Any]]:
        # Returns dict for UI consumption
        try:
            res = self.result_queue.get_for_page(page_id) if page_id else self.result_queue.get_nowait()
            result = res.model_dump() if hasattr(res, "model_dump") else res
            if page_id and getattr(res, "preview_page", None) not in (None, page_id):
                # Never auto-add a recovered result using a different session.
                require_individual_confirmation(result, "recovered_scan")
                result["from_placement"] = False
            return result
        except queue.Empty:
            return None

    def get_latest_notification(self) -> Optional[Tuple[str, str]]:
        try:
            return self.notification_queue.get_nowait()
        except queue.Empty:
            return None

    def set_fallback_recognizer(self, recognizer: Optional[FallbackRecognizer]) -> None:
        """Registers an optional async Tier 3 FallbackRecognizer (or resets to disabled)."""
        self.fallback_recognizer = recognizer if recognizer is not None else DisabledFallbackRecognizer()

    # --- Art index: on disk, memory-mapped per search (#613) -------------------------

    @property
    def art_index(self) -> Optional[art_store.ArtIndex]:
        """The loaded on-disk art index, or ``None`` (see :meth:`ensure_art_index`)."""
        return self._state.art_index

    @art_index.setter
    def art_index(self, value: Optional[art_store.ArtIndex]) -> None:
        self._state.art_index = value or None

    def art_index_status(self) -> Dict[str, Any]:
        shared = self._state
        building = shared.art_build_thread is not None and shared.art_build_thread.is_alive()
        done, total = shared.art_progress
        items = len(shared.art_index or ())
        return {"ready": bool(shared.art_index), "items": items,
                "partial": items < shared.art_file_count, "files": shared.art_file_count,
                "building": building, "progress": {"done": done, "total": total}}

    def _art_building(self) -> bool:
        thread = self._state.art_build_thread
        return thread is not None and thread.is_alive()

    def ensure_art_index(self) -> Optional[art_store.ArtIndex]:
        """The art index, opened from disk. Starts a background build when there is none, and
        an incremental update at most every ART_INDEX_RECHECK_SECONDS (new or changed images)."""
        shared = self._state
        now = time.monotonic()
        if not shared.art_index and not self._art_building():
            with shared.art_lock:
                if not shared.art_index:
                    shared.art_index = art_store.ArtIndex.open(self.debug_dir)
        if not self._art_building() and (not shared.art_index or now - shared.art_checked_at >= ART_INDEX_RECHECK_SECONDS):
            shared.art_checked_at = now
            self.rebuild_art_index(force=False)  # cheap when nothing changed: compares names and mtimes
        return shared.art_index

    def _drop_broken_art_index(self, index: art_store.ArtIndex, error: Exception) -> None:
        """A vector file changed under an open index: forget it and rebuild (#616 R1-02)."""
        shared = self._state
        logger.error(f"Art index {index.vectors_path} is unreadable ({error}); rebuilding it")
        with shared.art_lock:
            if shared.art_index is index:
                shared.art_index = None
        shared.art_checked_at = float("-inf")
        self.rebuild_art_index(force=False)

    def search_art_index(self, query_vec: Any, top_k: int = 5) -> List[Dict[str, Any]]:
        """
        Cosine-similarity nearest-neighbor search over the on-disk art index.
        Returns up to top_k matches sorted by descending cosine similarity.
        """
        index = self._state.art_index
        if query_vec is None or not index:
            return []
        try:
            hits = index.search(query_vec, max(1, top_k))
        except (OSError, ValueError) as e:
            self._drop_broken_art_index(index, e)
            return []
        top_matches: List[Dict[str, Any]] = []
        for score, fname in hits:
            top_matches.append({
                "filename": fname,
                "image_id": parse_image_id_from_filename(fname),
                "score": float(score),
                "image_url": f"/images/{fname}",
                "method": "embedding",
            })
        if top_matches:
            # Standard and high-res files of the same art are not rivals.
            best = top_matches[0]
            rival = next((m for m in top_matches if m["image_id"] != best["image_id"]), None)
            gap = best["score"] - rival["score"] if rival else 0.0
            best["art_margin"] = gap
            best["suggestion_only"] = best["score"] < 0.90 or gap < 0.06
        return top_matches

    def _save_debug_image(self, image, prefix="img") -> Optional[str]:
        if image is None or cv2 is None:
            return None
        filename = f"{prefix}_{uuid.uuid4().hex[:8]}.jpg"
        path = os.path.join(self.debug_dir, filename)
        cv2.imwrite(path, image, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        return f"/debug/scans/{filename}"

    def rebuild_art_index(self, force=False):
        """Builds the art index in a background thread (one at a time)."""
        if not SCANNER_AVAILABLE and self._state.scanner is None:
            return
        shared = self._state
        with shared.art_lock:
            if shared.art_build_thread is not None and shared.art_build_thread.is_alive():
                return
            shared.art_build_thread = threading.Thread(target=self._build_art_index, args=(force,),
                                                       name="art-index-build", daemon=True)
            shared.art_build_thread.start()

    def _prepare_art_reference_image(self, img: Any, filename: str) -> Any:
        """
        Normalizes full-card reference images (aspect ratio 1.4 < h/w < 1.6) to
        the scanner's roi_art crop so art-index embeddings match Tier 1A queries.
        Pre-cropped images (*_cropped.*) and non-full-card images are preserved as-is.
        """
        if img is None or "_cropped" in filename.lower():
            return img
        if not hasattr(img, "shape") or len(img.shape) < 2:
            return img
        h_ref, w_ref = img.shape[:2]
        if w_ref <= 0 or h_ref <= 0:
            return img
        aspect = h_ref / float(w_ref)
        if not (1.4 < aspect < 1.6):
            return img

        target_w = getattr(self.scanner, "width", 600)
        target_h = getattr(self.scanner, "height", 875)
        roi_art = getattr(self.scanner, "roi_art", (50, 110, 500, 490))
        if not (isinstance(target_w, int) and isinstance(target_h, int) and isinstance(roi_art, tuple) and len(roi_art) == 4):
            return img

        x, y, rw, rh = roi_art
        if cv2 is not None:
            try:
                resized = cv2.resize(img, (target_w, target_h))
                if hasattr(resized, "shape") and len(resized.shape) >= 2 and resized.shape[0] >= y + rh and resized.shape[1] >= x + rw:
                    crop = resized[y:y + rh, x:x + rw]
                    if getattr(crop, "size", 0) > 0:
                        return crop
            except Exception:
                pass

        # Fallback proportional crop without cv2.resize
        x0 = int(round(w_ref * (x / float(target_w))))
        y0 = int(round(h_ref * (y / float(target_h))))
        x1 = int(round(w_ref * ((x + rw) / float(target_w))))
        y1 = int(round(h_ref * ((y + rh) / float(target_h))))
        crop = img[y0:y1, x0:x1]
        return crop if getattr(crop, "size", 0) > 0 else img

    @staticmethod
    def _mtime_ns(path: str) -> Optional[int]:
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return None

    def _build_art_index(self, force=False):
        """Builds or updates the on-disk art index from the images directory.

        Without ``force`` the update is incremental (#616 R1-03): vectors of files whose name
        and mtime are unchanged are copied from the current index; only new or changed images
        are run through the model, and removed images are dropped. ``force`` re-extracts all.
        """
        shared = self._state
        img_dir = self.images_dir
        existing = None if force else art_store.ArtIndex.open(self.debug_dir)
        for legacy in LEGACY_ART_CACHES:  # in-RAM caches of the old format: never loaded (#613)
            if os.path.exists(os.path.join(self.debug_dir, legacy)):
                logger.info(f"Ignoring legacy art index cache {legacy}; building {art_store.META_NAME}")
        if not os.path.exists(img_dir):
            if existing:
                shared.art_index = existing
            else:
                logger.error(f"Image directory not found: {img_dir}")
            return
        try:
            files = sorted(f for f in os.listdir(img_dir) if f.lower().endswith(('.jpg', '.png', '.jpeg')))
        except OSError as e:
            logger.error(f"Could not list {img_dir}: {e}")
            if existing:
                shared.art_index = existing
            return
        shared.art_file_count = len(files)
        mtimes = {f: self._mtime_ns(os.path.join(img_dir, f)) for f in files}

        reusable: set = set()
        if existing:
            known = existing.mtimes()
            reusable = {f for f in files if f in known and (known[f] is None or known[f] == mtimes[f])}
            if len(reusable) == len(files) == len(existing):
                shared.art_index = existing
                logger.info(f"Loaded Art Index: {len(existing)} items (up to date)")
                return
            shared.art_index = existing  # keep matching with it while the update runs
            logger.info(f"Updating Art Index: {len(files) - len(reusable)} new or changed, "
                        f"{len(existing) - len(reusable)} removed")

        scanner = self.scanner
        if not scanner:
            return
        if cv2 is None:
            logger.error("CV2 is not available. Skipping Art Index.")
            return

        todo = len(files) - len(reusable)
        logger.info(f"Building Art Index (YOLO) from {img_dir}: {todo} of {len(files)} images to extract...")
        started = time.monotonic()
        shared.art_progress = (0, todo)
        writer = art_store.ArtIndexWriter(self.debug_dir, model="yolo26l-cls.pt")
        failures = done = 0
        try:
            for f in files:
                if f in reusable:
                    writer.add(f, existing.vector(f), mtime_ns=mtimes[f])
                    continue
                done += 1
                shared.art_progress = (done - 1, todo)
                try:
                    img = cv2.imread(os.path.join(img_dir, f))
                    if img is None:
                        logger.warning(f"Failed to read image: {f}")
                        continue
                    # Align embedding domain with Tier 1A roi_art query crop (R1-01)
                    art_input = self._prepare_art_reference_image(img, f)
                    del img
                    if not writer.add(f, scanner.extract_yolo_features(art_input), mtime_ns=mtimes[f]):
                        failures += 1
                        if failures <= 5:
                            logger.warning(f"Feature extraction failed for {f}")
                except Exception as e:
                    logger.error(f"Error indexing {f}: {e}")
                if done % 500 == 0:
                    logger.info(f"Indexed {done}/{todo} images...")
            shared.art_progress = (todo, todo)
            index = writer.commit()
        except BaseException:
            writer.abort()
            raise
        if index is None:
            logger.error("Art Index is empty: no image produced a feature vector")
            return
        shared.art_index = index
        for legacy in LEGACY_ART_CACHES:
            try:
                os.remove(os.path.join(self.debug_dir, legacy))
            except OSError:
                pass
        logger.info(f"Art Index complete: {len(index)} items, {done} extracted in "
                    f"{time.monotonic() - started:.0f}s ({failures} without features)")

    def _next_ready_request(self):
        """Hold live bursts during Vision warmup without occupying the inference lock."""
        with self.queue_lock:
            for index, request in enumerate(self.scan_queue):
                if (request.options.get("wait_for_vision") and hybrid.vision.holding_placements
                        and time.time() - request.timestamp < 210):
                    continue
                # Manual work may bypass the waiting burst. Preserve FIFO
                # within each group and the worker's existing front removal.
                if index:
                    self.scan_queue.insert(0, self.scan_queue.pop(index))
                return request
        return None

    def _worker(self):
        logger.info(f"Scanner worker thread started (Manager ID: {self.instance_id})")
        while self.running:
            try:
                # 1. Check Paused
                if self.paused:
                    if self.status_message != "Paused":
                        self.status_message = "Paused"
                        self._emit("status_update", {"status": "Paused"})
                    time.sleep(0.1)
                    continue

                # 2. Peek Queue
                task = self._next_ready_request()
                if not task:
                    status = "Waiting for accurate Vision" if self.capture_capacity()[0] else "Idle"
                    if self.status_message != status:
                        self.status_message = status
                        self._emit("status_update", {"status": status})
                    time.sleep(0.1)
                    continue

                filename = task.filename
                filepath = task.filepath
                has_memory_bytes = task.image_bytes is not None

                # Check if input source exists (in-memory bytes or on-disk file)
                if not has_memory_bytes and (not filepath or not os.path.exists(filepath)):
                     logger.error(f"File not found: {filepath}")
                     with self.queue_lock:
                         if self.scan_queue and self.scan_queue[0] == task:
                             self.scan_queue.pop(0)
                     self._emit("status_update", {})
                     continue

                # A stale UI callback may have removed the selected request
                # after peeking. Claim it atomically before decoding.
                with self.queue_lock:
                    if not self.scan_queue or self.scan_queue[0] is not task:
                        continue
                    self.is_processing = True
                self.status_message = f"Processing: {filename}"
                logger.info(f"Starting scan for: {filename}")
                self._log_debug(f"Started: {filename}")
                self._emit("scan_started", {"filename": filename})

                try:
                    # Load Image(s) (in-memory burst/single fast path or disk fallback)
                    decoded_frames = self._decode_task_frames(task)

                    # Apply Rotation (if requested) - BEFORE any processing
                    rotation = task.options.get("rotation", 0)
                    if decoded_frames and rotation in [90, 180, 270]:
                        try:
                            rot_code = (
                                cv2.ROTATE_90_CLOCKWISE if rotation == 90
                                else cv2.ROTATE_180 if rotation == 180
                                else cv2.ROTATE_90_COUNTERCLOCKWISE
                            )
                            decoded_frames = [cv2.rotate(f, rot_code) for f in decoded_frames]
                            logger.info(f"Applied {rotation}° rotation to {len(decoded_frames)} scan frame(s).")
                        except Exception as rot_err:
                            logger.error(f"Failed to rotate image: {rot_err}")

                    primary_idx = len(decoded_frames) // 2 if decoded_frames else 0
                    frame = decoded_frames[primary_idx] if decoded_frames else None
                    extra_frames = [f for i, f in enumerate(decoded_frames) if i != primary_idx]

                    if frame is not None:
                        save_debug = bool(task.options.get("save_debug_images", self.save_debug_images))
                        cap_url = self._save_debug_image(frame, "manual_cap") if save_debug else None

                        # Reset previous results to avoid confusion
                        for i in range(1, 3): # 1 to 2 (EasyOCR, DocTR)
                            setattr(self.debug_state, f"t{i}_full", None)
                            setattr(self.debug_state, f"t{i}_crop", None)

                        self.debug_state.warped_image_url = None
                        self.debug_state.roi_viz_url = None
                        self.debug_state.match_candidates = [] # Reset candidates
                        self.debug_state.no_card_detected = False
                        self.debug_state.review_reason = None
                        self.debug_state.exit_tier = 0
                        self.debug_state.orientation_angle = 0

                        self.debug_state.captured_image_url = cap_url
                        self.debug_state.preprocessing = task.options.get("preprocessing", "classic")
                        self.debug_state.active_tracks = task.options.get("tracks", [])

                        self._emit("step_complete", {"step": "init"})

                        # Define status updater
                        def update_step(step_name):
                            self.debug_state.current_step = step_name
                            self.status_message = f"Processing: {filename} ({step_name})"
                            self._emit("step_complete", {"step": step_name})

                        # Run Tiered Pipeline (including off-loop O(1) matching in worker thread)
                        with self.inference_lock:
                            started = time.perf_counter()
                            wait_ms = max(0, round((time.time() - task.timestamp) * 1000))
                            report = self._process_scan(
                                frame,
                                task.options,
                                status_cb=update_step,
                                extra_frames=extra_frames,
                            )

                        self._record_decision(task, report, started, wait_ms)

                        # Merge report into debug state
                        logger.info(f"Scan Report Merged: {list(report.keys())}")

                        for key, value in report.items():
                             if hasattr(self.debug_state, key):
                                 setattr(self.debug_state, key, value)

                        # Handle Tier 0 explicit non-card rejection immediately
                        if report.get("no_card_detected"):
                            no_card_res = ScanResult(
                                name="No Card Detected",
                                no_card_detected=True,
                                auto_accept=False,
                                review_reason="no_card_detected",
                                exit_tier=0,
                                orientation_angle=int(report.get("orientation_angle", 0)),
                            )
                            no_card_res.preview_page = task.options.get("preview_page")
                            record_result(task.options, no_card_res)
                            self.result_queue.put(no_card_res)
                            self._emit("result_ready", {"set_code": None, "ambiguous": False, "no_card_detected": True})
                        else:
                            best_res = report.get("best_ocr") or self._pick_best_result(report)
                            art_match = report.get('art_match_yolo')
                            match_res = report.get('match_result')

                            if best_res or art_match or match_res:
                                if not best_res:
                                    best_res = OCRResult(engine="none", raw_text="", language="EN")

                                preview_key = CapturePreviews.deliver(task.options.get("preview_page"), frame)
                                warped = report.get('warped_image_data')
                                ambiguity_threshold = task.options.get("ambiguity_threshold", 10.0)
                                art_threshold = task.options.get("art_match_threshold", 0.42)

                                # Handle Raw Image Saving (Copy to temp or write from memory if enabled)
                                temp_raw_path = None
                                if task.options.get("save_raw_scan", True):
                                    try:
                                        temp_raw_filename = f"raw_{os.path.basename(filename)}"
                                        temp_raw_path = os.path.join(self.temp_dir, temp_raw_filename)
                                        if filepath and os.path.exists(filepath):
                                            shutil.copy2(filepath, temp_raw_path)
                                        elif task.image_bytes is not None:
                                            with open(temp_raw_path, "wb") as raw_f:
                                                raw_f.write(task.image_bytes)
                                    except Exception as e:
                                        logger.error(f"Failed to save raw image to temp: {e}")

                                if match_res is not None:
                                    # Off-loop matching already completed in background worker thread!
                                    result = self._build_scan_result_from_match(
                                        ocr_res=best_res,
                                        match_res=match_res,
                                        visual_rarity=report.get('visual_rarity', 'Common'),
                                        first_edition=report.get('first_edition', False),
                                        warped_url=report.get("warped_image_url"),
                                        raw_path=temp_raw_path,
                                        exit_tier=int(report.get("exit_tier", 1)),
                                        orientation_angle=int(report.get("orientation_angle", 0)),
                                        edition_analysis=report.get("edition_analysis"),
                                        language_analysis=report.get("language_analysis"),
                                        frame_count=int(report.get("frame_count", 1)),
                                    )
                                    result.preview_key = preview_key
                                    result.preview_page = task.options.get("preview_page")
                                    result.placement_index = task.options.get("placement_index")
                                    result.retry_review_id = task.options.get("retry_review_id")
                                    result.uploaded = task.type == "Image Upload"
                                    result.from_placement = bool(task.options.get("hands_free"))
                                    if self.debug_state:
                                        self.debug_state.match_candidates = result.candidates
                                        self.debug_state.review_reason = result.review_reason
                                        self._emit("step_complete", {"step": "matched"})

                                    needs_tier3 = (
                                        not isinstance(self.fallback_recognizer, DisabledFallbackRecognizer)
                                        and not result.auto_accept
                                        and not match_res.get("title_review")
                                        and not match_res.get("hybrid")
                                        and result.review_reason != "ambiguous_rarity"
                                    )
                                    if needs_tier3:
                                        self.lookup_queue.put({
                                            "precomputed_result": result,
                                            "field_attempt": task.options.get("field_attempt"),
                                            "field_request": task.id,
                                            "placement_index": result.placement_index,
                                            "retry_review_id": result.retry_review_id,
                                            "preview_page": task.options.get("preview_page"),
                                            "hands_free": task.options.get("hands_free"),
                                            "preview_key": preview_key,
                                            "warped_image": warped,
                                            "ocr_result": best_res.model_dump(),
                                        })
                                    else:
                                        record_result(task.options, result)
                                        self.result_queue.put(result)
                                        self._emit("result_ready", {
                                            "set_code": result.set_code,
                                            "ambiguous": result.ambiguity_flag,
                                            "auto_accept": result.auto_accept,
                                            "review_reason": result.review_reason,
                                        })
                                else:
                                    # Fallback path if DB cache was not yet loaded in worker thread
                                    lookup_data = {
                                        "field_attempt": task.options.get("field_attempt"),
                                        "field_request": task.id,
                                        "placement_index": task.options.get("placement_index"),
                                        "retry_review_id": task.options.get("retry_review_id"),
                                        "preview_page": task.options.get("preview_page"),
                                        "hands_free": task.options.get("hands_free"),
                                        "ocr_result": best_res.model_dump(),
                                        "art_match": art_match,
                                        "visual_rarity": report.get('visual_rarity', 'Common'),
                                        "first_edition": report.get('first_edition', False),
                                        "warped_image": warped,
                                        "warped_image_url": report.get("warped_image_url"),
                                        "raw_image_path": temp_raw_path,
                                        "capture_review": report.get("capture_review"),
                                        "incomplete_index": report.get("incomplete_index"),
                                        "hybrid_pending": report.get("hybrid_pending"),
                                        "hybrid_abstain": report.get("hybrid_abstain"),
                                        "preview_key": preview_key,
                                        "uploaded": task.type == "Image Upload",
                                        "threshold": ambiguity_threshold,
                                        "art_threshold": art_threshold,
                                        "sharpness": report.get("sharpness"),
                                        "exit_tier": int(report.get("exit_tier", 1)),
                                        "orientation_angle": int(report.get("orientation_angle", 0)),
                                        "rarity_analysis": report.get("rarity_analysis"),
                                        "edition_analysis": report.get("edition_analysis"),
                                        "language_analysis": report.get("language_analysis"),
                                        "warped_frames": report.get("warped_frames"),
                                        "frame_count": int(report.get("frame_count", 1)),
                                    }
                                    self.lookup_queue.put(lookup_data)

                        logger.info(f"Finished scan for: {filename}")
                        self._log_debug(f"Finished: {filename}")

                        # Remove from queue and release/delete input ON SUCCESS (or clean fail)
                        with self.queue_lock:
                             if self.scan_queue and self.scan_queue[0].id == task.id:
                                 self.scan_queue.pop(0)

                        task.image_bytes = None
                        task.frames_bytes = None
                        if filepath:
                            try:
                                os.remove(filepath)
                            except OSError:
                                pass

                        self._emit("scan_finished", {"success": True})

                    else:
                        self._log_debug(f"Frame read failed for {filepath or filename}")
                        record_result(task.options, failure="decode")
                        # Remove bad item
                        with self.queue_lock:
                             if self.scan_queue and self.scan_queue[0].id == task.id:
                                 self.scan_queue.pop(0)
                        task.image_bytes = None
                        task.frames_bytes = None
                        self._emit("scan_finished", {"success": False, "error": "Frame read failed"})

                except ScanAborted:
                    logger.info(f"Scan aborted for: {filename}")
                    self._log_debug(f"Aborted: {filename}")
                    self.status_message = "Paused"
                    self._emit("status_update", {"status": "Paused"})
                    # Do NOT remove from queue.
                    # Do NOT delete file.

                except Exception as e:
                    logger.error(f"Task Execution Error: {e}", exc_info=True)
                    self._log_debug(f"Error: {str(e)}")
                    record_result(task.options, failure="recognition")
                    # On error, remove to prevent infinite loop and release memory
                    with self.queue_lock:
                        if self.scan_queue and self.scan_queue[0].id == task.id:
                            self.scan_queue.pop(0)
                    task.image_bytes = None
                    task.frames_bytes = None
                    self._emit("scan_finished", {"success": False, "error": str(e)})

            except Exception as e:
                logger.error(f"Worker Loop Fatal Error: {e}", exc_info=True)
                self.status_message = "Error"
                self._emit("error", {"message": str(e)})
                time.sleep(1.0) # Prevent tight loop on crash
            finally:
                if self.debug_state: self.debug_state.current_step = "Idle"
                if self.is_processing and not self.paused:
                    # Queue the final state before is_idle() can report completion,
                    # allowing page consumers to render it before cancelling timers.
                    self.status_message = "Idle"
                    self._emit("status_update", {"status": "Idle"})
                self.is_processing = False

    def recent_decisions(self):
        with self.queue_lock:
            return list(reversed(self._decisions))[:12]

    def _record_decision(self, task, report, started, wait_ms):
        """Bounded worker diagnostics. No images, paths or recognized text."""
        match = report.get("match_result") or {}
        if task.options.get("hands_free"):
            logger.info("Hands-free recognition gate=%s decision=%s work_ms=%d wait_ms=%d",
                        task.options.get("gate_reason"),
                        "auto" if match.get("auto_accept") else match.get("review_reason") or "review",
                        round((time.perf_counter() - started) * 1000), wait_ms)
        with self.queue_lock:
            self._decisions.append({
                "request": task.id, "gate": task.options.get("gate_reason", "manual"),
                "wait_ms": wait_ms, "work_ms": round((time.perf_counter() - started) * 1000),
                "outline": report.get("outline"), "frames": report.get("frame_count", 0),
                "art": bool(match.get("identity_confident")), "strip": bool(report.get("strip_code")),
                "decision": "auto" if match.get("auto_accept") else
                            match.get("review_reason") or report.get("review_reason") or "review",
            })

    def _process_scan(self, frame, options, status_cb=None, extra_frames=None):
        """Keep accepted camera placements reviewable even if recognition fails."""
        gate = options.get("gate_reason")
        dim = gate in ("dim_review", "dim_possible_copy") or options.get("dim_hint")
        dim_reason = "dim_possible_copy" if gate in ("possible_copy", "dim_possible_copy") else "dim_review"
        retain = options.get("hands_free") or dim
        try:
            report = self._recognize(frame, options, status_cb, extra_frames)
        except ScanAborted:
            raise
        except Exception as exc:
            if not retain:
                raise
            logger.warning("Camera recognition failed (%s), keeping placement for review", type(exc).__name__)
            report = {"capture_review": "capture_error"}
        self._review_classic_finish(report, frame, ranked_api=options.get("ranked_api"))
        if not retain:
            return report
        match = report.get("match_result")
        pending = match is None and (report.get("best_ocr") or report.get("art_match_yolo"))
        if report.get("no_card_detected") or (not match and not pending):
            reason = report.get("capture_review") or (dim_reason if dim else "unrecognized_capture")
            report.update(no_card_detected=False, capture_review=reason, match_result={})
            hybrid.require_review(report)
            report["match_result"]["hybrid"]["signals"] = ["Camera frame"]
        elif dim or gate == "same_card_again" or (
                gate == "possible_copy" and not report.get("distinct_placement")):
            reason = dim_reason if dim else gate
            report["capture_review"] = reason
            if (match or {}).get("hybrid"):
                match.update(auto_accept=False, ambiguity=True, review_reason=reason)
            else:
                # The same manual-only constraints must survive deferred DB lookup.
                hybrid.require_review(report)
        if report.get("capture_review"):
            report["review_reason"] = report["capture_review"]
        return report

    @staticmethod
    def _review_classic_finish(report, frame, *, ranked_api=False):
        """Check the final identity against all exact printings, even beyond the candidate cap."""
        match = report.get("match_result") or {}
        if match.get("hybrid") or match.get("hybrid_verified") or match.get("title_review") or not match.get("candidates"):
            return
        top = match["candidates"][0]
        cid, code = top.get("card_id"), (top.get("set_code") or "").strip().upper()
        if not cid or not code:
            return
        rows = catalog_rows(ygo_service._cards_cache, cid, code)
        if len(rows) <= 1 and concrete_rarity(top.get("rarity")) and not match.get("unverified_print"):
            return
        read = report.get("best_ocr")
        seen = {value.strip().upper() for value in (getattr(read, "set_id", None), report.get("strip_code"))
                if value}
        supported = (seen == {code} and not match.get("conflicting_evidence") and not getattr(read, "conflicting_reads", False)
                     and match.get("review_reason") not in {"ocr_disagrees", "conflicting_evidence", "not_sure"})
        reason = report.get("capture_review") or match.get("review_reason") or "ambiguous_variant"
        if ranked_api:
            # The API requires selectable ranks and never puts a scan into
            # the interactive review queue. Preserve its candidate list.
            match.update(auto_accept=False, ambiguity=True, rarity_auto_accept=False, review_reason=reason)
            return
        review = dict(auto_accept=False, ambiguity=True, review_reason=reason, candidates=[],
                      hybrid=dict(signals=["Conventional OCR"], frames=report.get("frame_count", 1),
                                  choices=[], codes=sorted(seen), conflict=bool(seen and not supported)),
                      suggestion=dict(card_id=cid, name=top["name"], set_code=code if supported and rows else None))
        if supported and rows:
            finish_review(review, rows, frame, image_manager.images_dir)
        report["match_result"] = review

    def _read_camera_pair(self, frame, prior, evidence):
        """Use only the selected reader with already-installed weights."""
        from src.services.scanner.camera_read import aligned_identity, read
        try:
            scanner = self.scanner
            scanner.get_doctr(local_only=True)
            current = read(scanner, frame, evidence.catalog)
            previous = read(scanner, prior, evidence.catalog) if prior is not None else None
            evidence.add_camera_pair(current, previous)
            zones, codes = current
            if len(zones[0]) > 1 or (previous and len(previous[0][0]) > 1):
                # A prior stack blocks verification but cannot nominate a
                # foreground identity. Only the current rows can do that.
                evidence.signals["Competing headings"] = {
                    cid for key in zones[0] for cid in evidence.catalog.title_ids(key)
                }
                return True
            if (not evidence.supported_ids() and len(codes) == 1 and len(evidence.codes) == 1
                    and not evidence.print_conflict):
                cid = aligned_identity(frame, image_manager.images_dir, evidence.catalog,
                                       zones[0][0], next(iter(codes)))
                if cid is not None:
                    evidence.signals["Partial title and local artwork"] = {cid}
                    evidence.scores[cid] += 100
            supported = evidence.supported_ids()
            fuzzy_only = (len(supported) == 1 and
                          {key for key, ids in evidence.signals.items() if ids} == {"similar title"})
            if (prior is None and len(zones[1]) == 1
                    and (not supported or (fuzzy_only and not evidence.codes.difference(zones[1])))):
                from src.services.scanner.camera_read import identity_from_strip
                cid = identity_from_strip(frame, evidence.catalog, zones[1][0], image_manager.images_dir)
                if cid is not None and cid not in supported:
                    evidence.signals["Print fragment and local artwork"] = {cid}
                    evidence.scores[cid] += 100
            if not evidence.supported_ids() and not evidence.codes and not evidence._prior_codes:
                from src.services.scanner.camera_read import recover_heading
                cid = recover_heading(scanner, frame, evidence.catalog, zones[0][0], image_manager.images_dir)
                if cid is not None:
                    evidence.signals["Partial title and local artwork"] = {cid}
                    evidence.scores[cid] += 100
            if prior is not None and not evidence.supported_ids():
                from src.services.scanner.camera_read import recover_pair_identity
                recovery = recover_pair_identity(scanner, frame, evidence.catalog, image_manager.images_dir)
                if recovery:
                    cid, signal, *locales = recovery
                    if locales:
                        evidence.title_languages.update(locales[0])
                        evidence.headings.add(cid)
                    evidence.signals[signal] = {cid}
                    evidence.scores[cid] += 100
                    evidence.allow_auto = False
                    evidence.print_supported = False
            return True
        except Exception as exc:
            evidence.allow_auto = False
            logger.debug("Local camera strip unavailable (%s)", type(exc).__name__)
            return False

    def _recognize(self, frame, options, status_cb=None, extra_frames=None):
        classic_frames = extra_frames

        def classic():
            return self._classic_scan(frame, options, status_cb, classic_frames)

        def fallback():
            report = classic()
            hybrid.require_review(report)
            return report

        if self.paused:
            raise ScanAborted()
        if not options.get("hybrid_scan"):
            return classic()
        camera_reader = (options.get("hands_free") and options.get("camera_title_review")
                         and (options.get("tracks") or [None])[0] == "doctr")
        # A prior can belong to a different placement. Keep even the
        # conventional error path primary-only until both checks pass.
        if camera_reader:
            classic_frames = None
        if not self._has_loaded_db_cache():
            return fallback()
        if status_cb:
            status_cb("Hybrid · Reading camera evidence")
        cache_miss = False
        try:
            # Accurate Vision handles dim text natively. Preserve highlights
            # first and reserve contrast expansion for an unresolved read.
            zones = hybrid.vision.read(frame)
            enhanced = hybrid.enhance(frame)
            from src.services.scanner import localized
            catalog = localized.scanner_catalog(ygo_service, getattr(self._state, "hybrid_catalog", None))
            self._state.hybrid_catalog = catalog
            evidence = hybrid.Evidence(catalog, zones or ([], []))
            evidence.allow_auto = zones is not None and not hybrid.vision.used_fast
            if zones is not None:
                # The live camera is already upright. A second exposure can
                # expose small print even when the native title is legible.
                live = options.get("hands_free")
                retry_frame = None
                if live and not evidence.codes and enhanced is not frame:
                    retry_frame = enhanced
                elif not live and not evidence.supported_ids():
                    retry_frame = cv2.rotate(enhanced, cv2.ROTATE_180)
                if retry_frame is not None:
                    retry = hybrid.vision.read(retry_frame)
                    evidence.allow_auto = False
                    if retry:
                        evidence.add_frame(retry, same_photo=True)
                        if evidence.supported_ids():
                            enhanced = retry_frame
            prior = extra_frames[0] if extra_frames and hybrid.same_placement(frame, extra_frames[0]) else None
            if camera_reader and prior is not None:
                from src.services.scanner.camera_read import independent
                if len(extra_frames) != 1 or not independent(frame, prior):
                    prior = None
                else:
                    classic_frames = extra_frames
            camera_pair = camera_reader and prior is not None
            rejected_prior = camera_reader and bool(extra_frames) and prior is None
            if rejected_prior:
                evidence.allow_auto = False
            # A clear sole native exposure normally skips the local reader.
            # Never reinterpret a discarded companion as a clean single shot.
            accurate_primary = evidence.allow_auto
            single = (camera_reader and prior is None and
                      (rejected_prior or zones is None or hybrid.vision.used_fast
                       or not evidence.codes or not evidence.supported_ids()))
            extra = None
            if zones is not None and prior is not None:
                # Even a completely unreadable primary can have a sharp,
                # aligned predecessor. It can supply identity, never a print.
                extra = hybrid.vision.read(extra_frames[0])
                if extra:
                    evidence.add_frame(extra)
                if hybrid.vision.used_fast or not extra:
                    evidence.allow_auto = False
                    accurate_primary = False
            if camera_pair or single:
                cache_miss = not self._read_camera_pair(frame, prior, evidence)
                competing = evidence.signals.get("Competing headings")
                if competing is not None:
                    # An exposed row can win even an exact native title vote.
                    # Never inherit a printing from another card in the stack.
                    from src.services.scanner.camera_read import aligned_headings
                    report = {"match_result": {}, "frame_count": evidence.frames}
                    hybrid.require_review(report, abstain=True)
                    match = report["match_result"]
                    detail = match["hybrid"]
                    detail.update(signals=["Competing headings"], conflict=True, frames=evidence.frames)
                    matches = aligned_headings(frame, catalog, image_manager.images_dir, competing)
                    if len(matches) == 1:
                        cid = matches.pop()
                        match["suggestion"].update(card_id=cid, name=catalog.cards[cid])
                        detail["signals"].append("Foreground artwork")
                    elif options.get("hybrid_qwen"):
                        hybrid.model_review(report, evidence, frame, prior, self.scanner, image_manager.images_dir)
                    return report
                if camera_pair and not cache_miss and evidence.primary_passcodes:
                    from src.services.scanner.camera_read import foreground_print
                    foreground = foreground_print(self.scanner, frame, prior, evidence, image_manager.images_dir)
                    if foreground:
                        cid, code = foreground
                        report = {"match_result": {}, "frame_count": evidence.frames}
                        hybrid.require_review(report, abstain=True)
                        match = report["match_result"]
                        match["suggestion"].update(card_id=cid, name=catalog.cards[cid], set_code=code)
                        match["hybrid"].update(
                            signals=["Conflicting serial", "Foreground artwork, serial and code on both frames"],
                            codes=sorted({code} | evidence._prior_codes), conflict=True, frames=evidence.frames)
                        return report
        except Exception as exc:
            logger.warning("Hybrid camera reader unavailable (%s)", type(exc).__name__)
            return fallback()
        if self.paused:
            raise ScanAborted()
        if not cache_miss and zones is None and not options.get("hybrid_qwen") and not evidence.supported_ids():
            return fallback()
        # Live provisional identity saves an expensive conventional pass.
        supported = evidence.supported_ids()
        live_identity = (options.get("hands_free") and len(supported) == 1
                         and (not evidence.print_conflict or
                              (camera_pair and bool(evidence._review_numeric_code(next(iter(supported)))))))
        # A stray digit for a different card need not force classic recognition
        # when both the heading and serial independently identify this card.
        ranked_live = (camera_reader and accurate_primary and not single and not options.get("dim_hint")
                       and options.get("gate_reason") == "new_card"
                       and evidence.print_rank.resolve(evidence, evidence.print_rank.owner).get("ranked_print_auto"))
        # An eligible live print needs the same independent verification as
        # a queued one. Only skip it for provisional review suggestions.
        verify = (live_identity and evidence.pair_verified
                  and len(evidence.codes) == 1 and not options.get("dim_hint")
                  and options.get("gate_reason") == "new_card")
        if options.get("hands_free") and not options.get("hybrid_thorough") and not verify:
            evidence.allow_auto = False
        fast = (evidence.corroborated() or live_identity or ranked_live) and not options.get("hybrid_thorough") and not verify
        # Do not let a missing local checkpoint trigger a conventional download.
        if fast or cache_miss:
            report = {"steps": [], "exit_tier": 0, "frame_count": evidence.frames}
            if options.get("gate_reason") == "possible_copy":
                report["capture_review"] = "possible_copy"
        else:
            report = classic()
        if self.paused:
            raise ScanAborted()
        match = report.get("match_result") or {}
        if (options.get("hybrid_qwen") and not camera_reader and not fast
                and not evidence.corroborated() and not match.get("identity_confident")):
            if status_cb:
                status_cb("Hybrid · Local Qwen review")
            for candidate in (match.get("candidates") or [])[:3]:
                cid = candidate.get("card_id")
                if cid in catalog.cards:
                    evidence.scores.setdefault(cid, 25)
            evidence.ask_model(enhanced)
        from src.services.scanner import catalog_print
        edition_veto = (camera_reader and not evidence.needs_local_review()
                        and catalog_print.edition_conflict(zones, extra))
        if edition_veto:
            evidence.allow_auto = False
        evidence.fuse(report, frame=frame, images_dir=image_manager.images_dir)
        ranked = (report.get("match_result") or {}).get("hybrid", {})
        if ranked:
            cid = report["match_result"].get("suggestion", {}).get("card_id")
            edition = catalog_print.review_edition(evidence, zones, extra, cid)
            if edition:
                ranked["edition"] = edition
        verify_rank = ranked_live and fast and ranked.get("ranked_print_auto")
        if (single or camera_pair or verify_rank) and not cache_miss:
            try:
                if edition_veto:
                    return report
                if verify_rank:
                    frames = (frame, prior) if camera_pair else (frame,)
                    catalog_print.verify_ranked(report, evidence, frames, zones, self.scanner, image_manager.images_dir)
                    if not camera_pair or report["match_result"].get("hybrid_verified"):
                        return report
                if evidence.needs_local_review():
                    localized.review(report, evidence, frame, self.scanner, image_manager.images_dir)
                elif single:
                    catalog_print.read_single(report, evidence, frame, self.scanner, image_manager.images_dir)
                elif not options.get("dim_hint") and options.get("gate_reason") in ("new_card", "possible_copy"):
                    catalog_print.verify(report, evidence, (frame, prior), self.scanner, image_manager.images_dir,
                                         options=options, state=self._state)
                from src.services.scanner import line_review
                line_review.review(report, evidence, frame, prior, self.scanner, image_manager.images_dir)
                if options.get("hybrid_qwen"):
                    hybrid.model_review(report, evidence, frame, prior, self.scanner, image_manager.images_dir)
                catalog_print.prefill_review(report, evidence)
                if camera_pair:
                    from src.services.scanner.finish_evidence import compare_finish
                    compare_finish(report.get("match_result") or {}, frame, prior, image_manager.images_dir)
            except Exception as exc:
                logger.debug("Catalog print unavailable (%s)", type(exc).__name__)
        return report

    def _classic_scan(self, frame, options, status_cb=None, extra_frames=None) -> Dict[str, Any]:
        """
        Runs the tiered recognition cascade on the frame (or multi-frame burst):
          Tier 0: Fast card gate + 4-way upright orientation (rejects non-cards).
          Tier 1: Vectorized Art NN + single-pass targeted ROI OCR + multi-frame rarity/edition/lang + O(1) DB match.
          Tier 2: CLAHE + multi-crop / secondary OCR + ORB verification (only on low confidence).
        """
        if not self.scanner:
            return {}

        def check_pause():
            if self.paused:
                raise ScanAborted()

        def set_step(msg):
            if status_cb:
                status_cb(msg)

        check_pause()

        save_debug = bool(options.get("save_debug_images", self.save_debug_images))
        ambiguity_threshold = options.get("ambiguity_threshold", 10.0)
        art_threshold = options.get("art_match_threshold", 0.42)

        report: Dict[str, Any] = {
            "steps": [],
            "no_card_detected": False,
            "exit_tier": 0,
            "orientation_angle": 0,
            "sharpness": None,
            "review_reason": None,
        }
        for i in range(1, 3):
            report[f"t{i}_full"] = None
            report[f"t{i}_crop"] = None

        # --- TIER 0: Fast Gate & 4-Way Upright Orientation ---
        set_step("Tier 0: Card Gate & Orientation")
        prep_method = options.get("preprocessing", "classic")
        allow_fallback_crop = bool(options.get("allow_fallback_crop", False))

        warped, t0_meta = self.scanner.detect_and_orient_card(
            frame,
            prep_method=prep_method,
            allow_fallback_crop=allow_fallback_crop,
        )
        check_pause()

        report["outline"] = t0_meta.get("reason") or prep_method
        report["orientation_angle"] = int(t0_meta.get("orientation_angle", 0))
        if options.get("gate_reason") == "possible_copy":
            report["capture_review"] = "possible_copy"
        elif report["outline"] == "stack_outline":
            report["capture_review"] = "stack_outline"
        raw_sharpness = t0_meta.get("sharpness")
        report["sharpness"] = float(raw_sharpness) if raw_sharpness is not None else None

        if warped is None or t0_meta.get("no_card_detected"):
            reason = t0_meta.get("reason") or f"{prep_method}_no_card_contour"
            report["steps"].append(ScanStep(name="Tier 0: Card Gate", status="FAIL", details=reason))
            report["no_card_detected"] = True
            report["exit_tier"] = 0
            report["review_reason"] = "no_card_detected"
            self._recover_camera_title(frame, options, report)
            return report

        sharp_str = f"{report['sharpness']:.1f}" if report["sharpness"] is not None else "n/a"
        report["steps"].append(
            ScanStep(
                name="Tier 0: Card Gate",
                status="SUCCESS",
                details=f"angle={report['orientation_angle']} sharpness={sharp_str}",
            )
        )

        # Build multi-frame warped burst (up to 5 frames) for temporal rarity/edition/alt-art
        warped_frames: List[Any] = [warped]
        if extra_frames:
            for extra_f in list(extra_frames)[:4]:
                try:
                    w_extra, extra_meta = self.scanner.detect_and_orient_card(
                        extra_f,
                        prep_method=prep_method,
                        allow_fallback_crop=allow_fallback_crop,
                    )
                    # Recovered outlines are review-only. They must never supply
                    # evidence to an otherwise auto-eligible primary capture.
                    if isinstance(extra_meta, dict) and (
                        extra_meta.get("no_card_detected") or extra_meta.get("reason") == "stack_outline"
                    ):
                        continue
                    if w_extra is not None:
                        aligned = _align_burst_frame(warped, w_extra)
                        if aligned is not None:
                            warped_frames.append(aligned)
                except Exception:
                    pass
        report["warped_frames"] = warped_frames
        report["frame_count"] = len(warped_frames)

        if save_debug:
            url = self._save_debug_image(warped, "warped")
            report["warped_image_url"] = url
            if self.debug_state:
                self.debug_state.warped_image_url = url

            roi_viz = self.scanner.debug_draw_rois(warped)
            url_roi = self._save_debug_image(roi_viz, "roi_viz")
            report["roi_viz_url"] = url_roi
            if self.debug_state:
                self.debug_state.roi_viz_url = url_roi

        check_pause()

        # --- TIER 1: Fast Path (Vectorized Art NN + Targeted ROI OCR + O(1) Lookup) ---
        tracks = options.get("tracks", ["easyocr"])
        primary_engine = tracks[0] if tracks else "easyocr"
        secondary_engine = tracks[1] if len(tracks) > 1 else ("doctr" if primary_engine == "easyocr" else "easyocr")

        # 1A. Vectorized Art NN (on art crop when available)
        if options.get("art_match_yolo", False) and self.scanner:
            check_pause()
            set_step("Tier 1: Vectorized Art NN")
            if not self.ensure_art_index():
                state = self.art_index_status()
                details = (f"Art index is being built ({state['progress']['done']}/{state['progress']['total']} images)"
                           if state["building"] else "Index empty (no images found)")
                report["steps"].append(ScanStep(name="Art Match", status="SKIP", details=details))
            else:
                index_state = self.art_index_status()
                if index_state["building"] or index_state.get("partial"):
                    report["incomplete_index"] = True
                art_crop = self.scanner.get_roi_crop(warped, "art")
                art_input = art_crop if art_crop is not None and getattr(art_crop, "size", 0) > 0 else warped
                feat = self.scanner.extract_yolo_features(art_input)
                if feat is not None:
                    top_matches = self.search_art_index(feat, top_k=5)
                    if top_matches:
                        report["art_match_yolo"] = top_matches[0]
                        report["art_matches_top_k"] = top_matches
                        if self.debug_state:
                            self.debug_state.art_match_yolo = top_matches[0]
                else:
                    report["steps"].append(ScanStep(name="Art Match", status="FAIL", details="Feature extraction failed"))

        # 1B. Targeted ROI OCR (single pass) or optional legacy dual full-frame mode
        ocr_results: List[OCRResult] = []
        if options.get("legacy_dual_full_ocr", False):
            track_config = [
                ("easyocr", "Track 1: EasyOCR", "t1"),
                ("doctr", "Track 2: DocTR", "t2"),
            ]
            for engine_key, label_base, field_prefix in track_config:
                if engine_key in tracks:
                    try:
                        check_pause()
                        set_step(f"{label_base} (Full)")
                        res_full = self.scanner.ocr_scan(frame, engine=engine_key, scope='full')
                        report[f"{field_prefix}_full"] = res_full
                        ocr_results.append(res_full)
                        if self.debug_state:
                            setattr(self.debug_state, f"{field_prefix}_full", res_full)

                        check_pause()
                        set_step(f"{label_base} (Crop)")
                        res_crop = self.scanner.ocr_scan(warped, engine=engine_key, scope='crop')
                        report[f"{field_prefix}_crop"] = res_crop
                        ocr_results.append(res_crop)
                        if self.debug_state:
                            setattr(self.debug_state, f"{field_prefix}_crop", res_crop)
                    except ScanAborted:
                        raise
                    except Exception as e:
                        logger.error(f"{label_base} Failed: {e}")
                        report["steps"].append(ScanStep(name=label_base, status="FAIL", details=str(e)))
        else:
            check_pause()
            set_step(f"Tier 1: ROI OCR ({primary_engine})")
            try:
                t1_ocr = self.scanner.ocr_scan_rois(warped, engine=primary_engine, enhance_clahe=False)
                field_key = "t1_crop" if primary_engine == "easyocr" else "t2_crop"
                report[field_key] = t1_ocr
                ocr_results.append(t1_ocr)
                if self.debug_state:
                    setattr(self.debug_state, field_key, t1_ocr)
            except ScanAborted:
                raise
            except Exception as e:
                logger.error(f"Tier 1 ROI OCR ({primary_engine}) failed: {e}")
                report["steps"].append(ScanStep(name="Tier 1: ROI OCR", status="FAIL", details=str(e)))

        # Visual traits (Multi-frame rarity, dedicated roi_1st_ed edition, real language)
        check_pause()
        set_step("Tier 1: Visual Features")
        available_texts = [r.raw_text for r in ocr_results if r and r.raw_text]
        roi_ed_texts = [r.roi_1st_ed_text for r in ocr_results if r and getattr(r, "roi_1st_ed_text", None)]
        roi_desc_texts = [r.roi_desc_text for r in ocr_results if r and getattr(r, "roi_desc_text", None)]
        roi_ed_joined = " ".join(roi_ed_texts).strip()
        roi_desc_joined = " ".join(roi_desc_texts).strip()

        rarity_analysis: Optional[Dict[str, Any]] = None
        if hasattr(self.scanner, "analyze_rarity"):
            try:
                cand_ra = self.scanner.analyze_rarity(warped_frames)
                if isinstance(cand_ra, dict) and "tier_probs" in cand_ra:
                    rarity_analysis = cand_ra
            except Exception as e:
                logger.debug(f"Multi-frame rarity analysis skipped: {e}")

        report["rarity_analysis"] = rarity_analysis
        if rarity_analysis and rarity_analysis.get("visual_tier"):
            conf_pct = int(round(float(rarity_analysis.get("rarity_confidence", 0.0)) * 100))
            report["visual_rarity"] = f"{rarity_analysis['visual_tier']} ({conf_pct}%)"
        else:
            report["visual_rarity"] = self.scanner.detect_rarity_visual(warped)

        edition_analysis: Optional[Dict[str, Any]] = None
        if hasattr(self.scanner, "detect_edition_detailed"):
            try:
                cand_ed = self.scanner.detect_edition_detailed(warped_frames, roi_1st_ed_text=roi_ed_joined)
                if isinstance(cand_ed, dict) and "edition" in cand_ed:
                    edition_analysis = cand_ed
            except Exception as e:
                logger.debug(f"Detailed edition detection skipped: {e}")

        report["edition_analysis"] = edition_analysis
        if edition_analysis is not None:
            report["first_edition"] = bool(edition_analysis.get("first_edition", False))
        else:
            report["first_edition"] = self.scanner.detect_first_edition(available_texts)

        report["card_type"] = next((r.card_type for r in ocr_results if r and r.card_type), None)
        report["warped_image_data"] = warped

        if self.debug_state:
            self.debug_state.visual_rarity = report["visual_rarity"]
            self.debug_state.first_edition = report["first_edition"]
            self.debug_state.card_type = report["card_type"]

        best_ocr = self._pick_best_ocr_from_list(ocr_results) or self._pick_best_result(report)
        language_analysis: Optional[Dict[str, Any]] = None
        if hasattr(self.scanner, "detect_language_detailed"):
            try:
                det_lang = self.scanner.detect_language_detailed(
                    warped,
                    best_ocr.set_id if best_ocr else None,
                    roi_1st_ed_text=roi_ed_joined,
                    desc_text=roi_desc_joined,
                )
                if isinstance(det_lang, tuple) and len(det_lang) == 3 and isinstance(det_lang[0], str):
                    lang_code, lang_conf, lang_src = det_lang
                    language_analysis = {
                        "language": lang_code,
                        "confidence": float(lang_conf),
                        "source": str(lang_src),
                    }
                    if best_ocr is not None:
                        best_ocr.language = lang_code
            except Exception as e:
                logger.debug(f"Detailed language detection skipped: {e}")
        report["language_analysis"] = language_analysis
        report["best_ocr"] = best_ocr
        report["exit_tier"] = 1

        def match_current_read():
            return self.find_best_match_sync(
                best_ocr or OCRResult(engine="none", raw_text="", language="EN"),
                report.get("art_match_yolo"),
                threshold=ambiguity_threshold, art_threshold=art_threshold,
                visual_rarity=report["visual_rarity"], sharpness=report["sharpness"],
                rarity_analysis=rarity_analysis, edition_analysis=edition_analysis,
                language_analysis=language_analysis, warped_frames=warped_frames,
            )

        checked_paths = set()

        def match_with_geometry():
            match = match_current_read()
            if match.get("auto_accept") or match.get("review_reason") == "ambiguous_rarity":
                return match
            # Verify local artwork before paying for another OCR pass. Retry
            # after Tier 2 only when OCR has found additional references.
            paths = []
            for cand in match.get("candidates", [])[:5]:
                image_id = cand.get("image_id") or cand["card_id"]
                for suffix in ("", "_high", "_cropped"):
                    path = os.path.join(self.images_dir, f"{image_id}{suffix}.jpg")
                    if os.path.isfile(path):
                        paths.append(path)
                        break
            if not set(paths).difference(checked_paths):
                return match
            checked_paths.update(paths)
            path, count = self.scanner.match_artwork(warped, sorted(checked_paths))
            if not path or count <= 10:
                return match
            filename = os.path.basename(path)
            score = min(1.0, count / 35.0)
            prior = report.get("art_match_yolo") or {}
            if prior.get("suggestion_only"):
                prior = {}
            if score < max(art_threshold, prior.get("score", 0.0)):
                return match
            image_id = parse_image_id_from_filename(filename)
            if prior.get("score", 0.0) >= art_threshold and prior.get("image_id") not in (None, image_id):
                # Do not let a second method erase a contradicting art read.
                report["art_match_yolo"] = dict(prior, conflicting_art=True)
            else:
                report["art_match_yolo"] = {
                    "filename": filename, "image_id": image_id, "score": score,
                    "method": "orb", "image_url": f"/images/{filename}",
                }
            return match_current_read()

        match_res = None
        if self._has_loaded_db_cache():
            match_res = match_with_geometry()
            report["match_result"] = match_res

        # Check if Tier 1 resolved cleanly (auto_accept OR high-confidence constrained multi-rarity)
        tier1_resolved = False
        if match_res is not None:
            if match_res.get("auto_accept"):
                tier1_resolved = True
            elif (
                match_res.get("review_reason") == "ambiguous_rarity"
                and match_res.get("set_code_confidence", 0.0) >= 0.70
            ):
                tier1_resolved = True

        # --- TIER 2: High-Accuracy Verification (Only on unresolved / low-conf / blur / tie) ---
        enable_tier2 = bool(options.get("enable_tier2", True)) and not options.get("legacy_dual_full_ocr", False)
        if enable_tier2 and not tier1_resolved:
            check_pause()
            set_step("Tier 2: CLAHE & Multi-Crop Verification")
            report["exit_tier"] = 2

            t2_results = self.scanner.ocr_scan_tier2(
                warped,
                primary_engine=primary_engine,
                secondary_engine=secondary_engine if secondary_engine in tracks else None,
            )
            for idx, r in enumerate(t2_results):
                ocr_results.append(r)
                if r.engine == "doctr" and report.get("t2_crop") is None:
                    report["t2_crop"] = r
                    if self.debug_state:
                        self.debug_state.t2_crop = r
                elif idx == 0 and report.get("t1_full") is None:
                    report["t1_full"] = r
                    if self.debug_state:
                        self.debug_state.t1_full = r

            # Update texts/first_ed/card_type with Tier 2 findings
            available_texts = [r.raw_text for r in ocr_results if r and r.raw_text]
            roi_ed_texts = [r.roi_1st_ed_text for r in ocr_results if r and getattr(r, "roi_1st_ed_text", None)]
            roi_desc_texts = [r.roi_desc_text for r in ocr_results if r and getattr(r, "roi_desc_text", None)]
            roi_ed_joined = " ".join(roi_ed_texts).strip()
            roi_desc_joined = " ".join(roi_desc_texts).strip()
            if hasattr(self.scanner, "detect_edition_detailed"):
                try:
                    cand_ed = self.scanner.detect_edition_detailed(warped_frames, roi_1st_ed_text=roi_ed_joined)
                    if isinstance(cand_ed, dict) and "edition" in cand_ed:
                        edition_analysis = cand_ed
                        report["edition_analysis"] = edition_analysis
                        report["first_edition"] = bool(edition_analysis.get("first_edition", False))
                    else:
                        report["first_edition"] = self.scanner.detect_first_edition(available_texts)
                except Exception:
                    report["first_edition"] = self.scanner.detect_first_edition(available_texts)
            else:
                report["first_edition"] = self.scanner.detect_first_edition(available_texts)
            if not report.get('card_type'):
                report['card_type'] = next((r.card_type for r in ocr_results if r and r.card_type), None)

            best_ocr = self._pick_best_ocr_from_list(ocr_results) or best_ocr
            if hasattr(self.scanner, "detect_language_detailed"):
                try:
                    det_lang = self.scanner.detect_language_detailed(
                        warped,
                        best_ocr.set_id if best_ocr else None,
                        roi_1st_ed_text=roi_ed_joined,
                        desc_text=roi_desc_joined,
                    )
                    if isinstance(det_lang, tuple) and len(det_lang) == 3 and isinstance(det_lang[0], str):
                        lang_code, lang_conf, lang_src = det_lang
                        language_analysis = {
                            "language": lang_code,
                            "confidence": float(lang_conf),
                            "source": str(lang_src),
                        }
                        report["language_analysis"] = language_analysis
                        if best_ocr is not None:
                            best_ocr.language = lang_code
                except Exception:
                    pass
            report["best_ocr"] = best_ocr

            if self._has_loaded_db_cache():
                report["match_result"] = match_with_geometry()

        # Every match (tier 1 or tier 2) is confirmed by its artwork before it is trusted (#626)
        final_match = report.get("match_result")
        if final_match is not None:
            check_pause()
            set_step("Art verification")
            self._verify_identity(warped, final_match, report)
            self._apply_capture_review(final_match, report.get("capture_review"), report.get("incomplete_index"))
            if not final_match.get("auto_accept"):
                self._review_print_strip(warped, final_match, report, primary_engine)

        if not final_match or not final_match.get("identity_confident"):
            self._recover_camera_title(frame, options, report)
        return report

    def _recover_camera_title(self, frame, options, report):
        """Use raw upright camera pixels only on unresolved live scans."""
        if not options.get("camera_title_review") or not self._has_loaded_db_cache():
            return
        engine = (options.get("tracks") or ["easyocr"])[0]
        try:
            title = read_title(self.scanner, frame, engine, ygo_service._cards_cache)
        except Exception as exc:
            logger.warning("Camera title reading unavailable: %s", exc)
            return
        if not title:
            return
        candidates = (report.get("match_result") or {}).get("candidates") or []
        if candidates and candidates[0].get("card_id") == title["card_id"]:
            return  # Keep existing review options for the same identity.
        reason = "possible_copy" if report.get("capture_review") == "possible_copy" else "camera_title"
        report.update(no_card_detected=False, review_reason=reason, match_result={
            "title_review": title, "auto_accept": False, "ambiguity": True,
            "review_reason": reason, "candidates": [],
        })
        report["steps"].append(ScanStep(name="Camera title", status="SUCCESS", details="Review identity only"))

    @staticmethod
    def _apply_capture_review(match, reason, incomplete_index=False):
        if incomplete_index and match and not match.get("identity_confident"):
            reason = reason or "partial_index"
        if reason and match is not None:
            match.update(auto_accept=False, ambiguity=True, review_reason=reason)

    def _review_print_strip(self, warped, match, report, engine):
        """Reorder existing review options only within a verified identity."""
        candidates = match.get("candidates") or []
        if not candidates or not match.get("identity_confident"):
            return
        cid = candidates[0]["card_id"]
        card = ygo_service.lookup_card_by_id_or_image(cid)
        pendulum = "pendulum" in str(getattr(card, "type", "")).lower()
        try:
            code = self.scanner.read_print_strip(warped, pendulum, engine)
        except Exception as exc:
            logger.debug("Optional printing read unavailable: %s", exc)
            return
        if not isinstance(code, str):
            return
        report["strip_code"] = code
        preferred = [c for c in candidates if c.get("card_id") == cid and c.get("set_code") == code]
        if preferred:
            match["candidates"] = preferred + [c for c in candidates if c not in preferred]
            report["steps"].append(ScanStep(name="Print strip", status="SUCCESS", details=f"{code} · review only"))

    # ------------------------------------------------------------------ art verification (#626)
    def art_verifier(self):
        """The shared :class:`ArtVerifier` for the loaded scanner (None without models)."""
        from src.services.scanner.verify import ArtVerifier

        shared = self._state
        scanner = self.scanner
        if scanner is None:
            return None
        if shared.verifier is None or shared.verifier.owner is not scanner:
            # References live where the image manager stores (and fetches) them
            v = ArtVerifier(scanner.extract_yolo_features, images_dir=image_manager.images_dir)
            v.owner = scanner
            shared.verifier = v
        return shared.verifier

    def _identity_candidates(self, match_res: Dict[str, Any], art_hits: List[Dict[str, Any]]) -> List[Tuple[int, List]]:
        """Candidate cards from OCR matching (first) and the art index, with every artwork."""
        ids: List[int] = []
        for cand in (match_res.get("candidates") or [])[:8]:
            cid = cand.get("card_id")
            if cid is not None and cid not in ids:
                ids.append(int(cid))
        for hit in art_hits or []:
            iid = hit.get("image_id")
            card = ygo_service.lookup_card_by_id_or_image(int(iid)) if iid is not None else None
            if card is not None and card.id not in ids:
                ids.append(card.id)
        out = []
        for cid in ids[:10]:
            card = ygo_service.lookup_card_by_id_or_image(cid)
            images = [(img.id, img.image_url_small or img.image_url) for img in (getattr(card, "card_images", None) or [])]
            out.append((cid, images or [(cid, None)]))
        return out

    def _verify_identity(self, warped: Any, match_res: Dict[str, Any], report: Dict[str, Any]) -> None:
        """Confirm the card's identity by its artwork; otherwise mark the scan "not sure".

        Sets ``match_res["identity"]`` (the verdict) and, when the art confirms a card
        other than the OCR's first candidate, moves that card's printings to the front.
        A scan whose identity is not confirmed is never auto-accepted.
        """
        started = time.perf_counter()
        match_res["ocr_candidates"] = [c.get("card_id") for c in (match_res.get("candidates") or [])]
        match_res["ocr_auto_accept"] = bool(match_res.get("auto_accept"))
        verifier = self.art_verifier() if warped is not None else None
        cands = self._identity_candidates(match_res, report.get("art_matches_top_k") or [])
        if verifier is None or not cands:
            verdict = None
        else:
            try:
                verdict = verifier.verify(warped, cands)
            except Exception as e:
                logger.warning("Art verification failed: %s", e)
                verdict = None
        match_res["identity"] = verdict.as_dict() if verdict else None
        if match_res["identity"] is not None:
            # Independent signals for the decision (and the lab): OCR's first card, art index's first card
            match_res["identity"]["ocr_top"] = next((c for c in match_res["ocr_candidates"] if c is not None), None)
            hits = report.get("art_matches_top_k") or []
            art_card = (ygo_service.lookup_card_by_id_or_image(int(hits[0]["image_id"]))
                        if hits and hits[0].get("image_id") is not None else None)
            match_res["identity"]["art_top"] = art_card.id if art_card is not None else None
            passcode = _passcode_int(getattr(report.get("best_ocr"), "card_passcode", None))
            match_res["identity"]["passcode"] = passcode
            # Two independent signals agree: the printed passcode (OCR) names the same card the
            # artwork matches best. Calibrated on 14,485 references: no wrong answer had it (#626 R1-01).
            if (verdict is not None and not verdict.confident and passcode_agrees(passcode, verdict.card_id)
                    and verdict.score >= verifier.min_score):
                verdict.confident = True
                match_res["identity"]["confident"] = True
                match_res["identity"]["agreement"] = "art+passcode"
            match_res["identity"]["ms"] = round((time.perf_counter() - started) * 1000, 1)
        report["identity"] = match_res["identity"]
        if self.debug_state:
            self.debug_state.identity = match_res["identity"]
        if verdict is None or not verdict.confident:
            match_res["identity_confident"] = False
            match_res["auto_accept"] = False
            match_res["ambiguity"] = True
            match_res["review_reason"] = "not_sure"
            return
        match_res["identity_confident"] = True
        candidates = list(match_res.get("candidates") or [])
        mine = [c for c in candidates if c.get("card_id") == verdict.card_id]
        if not mine:
            # Art-only identity: build printing candidates from the catalog for the verified card
            card = ygo_service.lookup_card_by_id_or_image(verdict.card_id)
            mine = self._printing_candidates(card, verdict) if card is not None else []
            match_res["auto_accept"] = False
            match_res["review_reason"] = "printing_unread"
        elif candidates and candidates[0].get("card_id") != verdict.card_id:
            match_res["auto_accept"] = False
            match_res["review_reason"] = "ocr_disagrees"
        match_res["candidates"] = mine + [c for c in candidates if c.get("card_id") != verdict.card_id]
        match_res["card_confidence"] = max(float(match_res.get("card_confidence", 0.0)), verdict.score)
        if not match_res.get("auto_accept") and match_res.get("review_reason") == "low_confidence":
            # Identity is settled by the art; only the printing (set code) decides auto-accept.
            sc = float(match_res.get("set_code_confidence", 0.0))
            raw = float(getattr(report.get("best_ocr"), "set_id_conf", 0.0) or 0.0)
            if (raw >= 70 and sc >= 0.70 and not match_res.get("ambiguous_printing")
                    and match_res.get("rarity_auto_accept", False)):
                match_res["auto_accept"] = True
                match_res["ambiguity"] = False
                match_res["review_reason"] = None

    @staticmethod
    def _printing_candidates(card: Any, verdict: Any) -> List[Dict[str, Any]]:
        out = []
        for s in (getattr(card, "card_sets", None) or [])[:10]:
            out.append({
                "card_id": card.id, "name": card.name, "set_code": s.set_code, "set_name": s.set_name,
                "rarity": s.set_rarity, "image_id": getattr(s, "image_id", None) or verdict.image_id,
                "variant_id": getattr(s, "variant_id", None), "score": round(verdict.score * 100, 1),
                "method": "art_verified",
            })
        if not out:
            out.append({"card_id": card.id, "name": card.name, "set_code": None, "rarity": None,
                        "image_id": verdict.image_id, "score": round(verdict.score * 100, 1), "method": "art_verified"})
        return out

    def _has_loaded_db_cache(self) -> bool:
        cache = getattr(ygo_service, "_cards_cache", None)
        return isinstance(cache, dict) and bool(cache)

    def _pick_best_ocr_from_list(self, results: List[OCRResult]) -> Optional[OCRResult]:
        """Merges/selects the strongest OCR result across Tier 1 & Tier 2 passes."""
        valid = [r for r in results if r is not None]
        if not valid:
            return None

        # Rank by set_id presence + confidence, passcode presence, card_name presence
        def _rank(r: OCRResult) -> Tuple[int, float, int, int]:
            return (
                1 if r.set_id else 0,
                float(r.set_id_conf or 0.0),
                1 if r.card_passcode else 0,
                1 if r.card_name else 0,
            )

        ranked = sorted(valid, key=_rank, reverse=True)
        best = ranked[0].model_copy()

        # Different crops of the same pixels are correlated. Never turn
        # incompatible reads into a synthetic high-confidence printing.
        codes = {r.set_id.strip().upper() for r in valid if r.set_id}
        ids = {r.card_passcode for r in valid if r.card_passcode}
        names = {normalize_card_name(r.card_name) for r in valid if r.card_name and not r.card_name_fuzzy}
        best.conflicting_reads = any(r.conflicting_reads for r in valid) or any(
            len(values) > 1 for values in (codes, ids, names)
        )

        # Enrich missing fields (passcode, card_name, card_type) from corroborating passes
        for other in ranked[1:]:
            if not best.card_passcode and other.card_passcode:
                best.card_passcode = other.card_passcode
            if not best.card_name and other.card_name:
                best.card_name = other.card_name
                best.card_name_fuzzy = other.card_name_fuzzy
                best.card_name_alternatives = list(other.card_name_alternatives)
            if not best.card_type and other.card_type:
                best.card_type = other.card_type
            if not best.atk and other.atk:
                best.atk = other.atk
            if not best.def_val and other.def_val:
                best.def_val = other.def_val

        return best

    def _pick_best_result(self, report):
        """Heuristic to pick the best result from all zones."""
        candidates = []
        for i in range(1, 3): # 1 to 2
            for scope in ["full", "crop"]:
                key = f"t{i}_{scope}"
                res = report.get(key)
                if res and (res.set_id or res.card_passcode or res.card_name):
                    candidates.append(res)

        if not candidates:
            return None
        return self._pick_best_ocr_from_list(candidates)

    def _build_scan_result_from_match(
        self,
        ocr_res: OCRResult,
        match_res: Optional[Dict[str, Any]],
        visual_rarity: str = "Common",
        first_edition: bool = False,
        warped_url: Optional[str] = None,
        raw_path: Optional[str] = None,
        exit_tier: int = 1,
        orientation_angle: int = 0,
        edition_analysis: Optional[Dict[str, Any]] = None,
        language_analysis: Optional[Dict[str, Any]] = None,
        frame_count: int = 1,
    ) -> ScanResult:
        if (match_res or {}).get("hybrid"):
            first = match_res["hybrid"].get("edition") == "1st Edition"
            return ScanResult(**match_res["suggestion"], hybrid=match_res["hybrid"],
                              ambiguity_flag=True, review_reason=match_res["review_reason"],
                              rarity_candidates=match_res.get("rarity_candidates", []),
                              language=match_res["hybrid"].get("localized", {}).get("language", "Unknown"),
                              edition="1st Edition" if first else "Unknown", first_edition=first,
                              edition_confidence=.95 if first else 0., visual_rarity="Unknown",
                              exit_tier=exit_tier, frame_count=frame_count)
        title = (match_res or {}).get("title_review")
        if title:
            # Discard all printing evidence from the unrelated or missing warp.
            return ScanResult(**title, ambiguity_flag=True, review_reason=match_res["review_reason"],
                              language="Unknown", edition="Unknown", visual_rarity="Unknown",
                              exit_tier=exit_tier, frame_count=frame_count, title_only=True)
        result = ScanResult()
        result.language = ocr_res.language
        result.ocr_conf = ocr_res.set_id_conf
        result.visual_rarity = visual_rarity
        result.first_edition = first_edition
        result.edition = "1st Edition" if first_edition else "Unlimited"
        result.raw_ocr = [ocr_res]
        result.raw_image_path = raw_path
        result.exit_tier = exit_tier
        result.orientation_angle = orientation_angle
        result.frame_count = max(1, int(frame_count))

        if isinstance(edition_analysis, dict):
            result.edition = str(edition_analysis.get("edition", result.edition))
            result.first_edition = bool(edition_analysis.get("first_edition", first_edition))
            result.edition_confidence = float(edition_analysis.get("confidence", 0.0))

        if isinstance(language_analysis, dict):
            result.language = str(language_analysis.get("language", result.language))
            result.language_confidence = float(language_analysis.get("confidence", 0.0))
            result.language_source = str(language_analysis.get("source", "default"))

        if warped_url:
            filename = os.path.basename(warped_url)
            result.scan_image_path = os.path.join(self.debug_dir, filename)

        if match_res:
            result.ambiguity_flag = bool(match_res.get('ambiguity', False))
            result.candidates = match_res.get('candidates', [])
            result.card_confidence = float(match_res.get('card_confidence', 0.0))
            result.set_code_confidence = float(match_res.get('set_code_confidence', 0.0))
            result.rarity_confidence = float(match_res.get('rarity_confidence', 0.0))
            result.rarity_margin = float(match_res.get('rarity_margin', 0.0))
            result.rarity_auto_accept = bool(match_res.get('rarity_auto_accept', False))
            result.art_confidence = float(match_res.get('art_confidence', 0.0))
            result.alt_art_confidence = float(match_res.get('alt_art_confidence', 0.0))
            result.alt_art_candidates = list(match_res.get('alt_art_candidates', []))
            result.overall_confidence = float(match_res.get('overall_confidence', 0.0))
            result.auto_accept = bool(match_res.get('auto_accept', False))
            result.hybrid_verified = bool(match_res.get("hybrid_verified"))
            result.catalog_evidence = match_res.get("catalog_evidence")
            if result.catalog_evidence:
                result.visual_rarity = "Unknown"
                result.first_edition = match_res.get("edition") == "1st Edition"
            result.review_reason = match_res.get('review_reason')
            result.rarity_candidates = list(match_res.get('rarity_candidates', []))
            if match_res.get("edition"):
                result.edition = str(match_res["edition"])
            if "edition_confidence" in match_res:
                result.edition_confidence = float(match_res["edition_confidence"])
            if match_res.get("language"):
                result.language = str(match_res["language"])
            if "language_confidence" in match_res:
                result.language_confidence = float(match_res["language_confidence"])
            if match_res.get("language_source"):
                result.language_source = str(match_res["language_source"])
            if "frame_count" in match_res:
                result.frame_count = max(1, int(match_res["frame_count"]))

            if result.candidates:
                best = result.candidates[0]
                result.name = best.get('name') or "Unknown Card"
                result.card_id = best.get('card_id')
                result.set_code = best.get('set_code')
                result.rarity = best.get('rarity', 'Unknown')
                result.match_score = int(best.get('score', 0))
                result.image_id = best.get('image_id')
                result.variant_id = best.get('variant_id')

                # Populate cached local image_path non-blockingly on the worker fast path (R1-05)
                for candidate_img_id in (result.image_id, result.card_id):
                    if candidate_img_id is None:
                        continue
                    for hi in (True, False):
                        if image_manager.image_exists(candidate_img_id, high_res=hi):
                            result.image_path = image_manager.get_local_path(candidate_img_id, high_res=hi)
                            break
                    if result.image_path:
                        break

        if not result.set_code and ocr_res.set_id:
            result.set_code = ocr_res.set_id

        return result

    async def invoke_fallback_recognizer(
        self,
        result: ScanResult,
        warped_image: Any = None,
        ocr_res: Optional[OCRResult] = None,
    ) -> Optional[FallbackSuggestion]:
        """
        Strictly async & optional Tier 3 fallback invocation.
        Never auto-accepts; only enriches unresolved review items with a suggestion.
        """
        if isinstance(self.fallback_recognizer, DisabledFallbackRecognizer):
            return None

        warped_jpeg = b""
        if warped_image is not None and cv2 is not None:
            try:
                ok, buf = cv2.imencode(".jpg", warped_image, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
                if ok:
                    warped_jpeg = bytes(buf.tobytes())
            except Exception as e:
                logger.debug(f"Could not encode warped image for Tier 3 fallback: {e}")

        candidate_models = [
            CandidatePrinting(
                card_id=c["card_id"],
                name=c["name"],
                set_code=c["set_code"],
                rarity=c.get("rarity", "Unknown"),
                image_id=c.get("image_id"),
                variant_id=c.get("variant_id"),
                score=float(c.get("score", 0.0)),
            )
            for c in result.candidates[:5]
            if c.get("card_id") is not None and c.get("name") and c.get("set_code")
        ]

        roi_hints: Dict[str, str] = {}
        if ocr_res is not None:
            if ocr_res.set_id:
                roi_hints["set_id"] = ocr_res.set_id
            if ocr_res.card_passcode:
                roi_hints["passcode"] = ocr_res.card_passcode
            if ocr_res.card_name:
                roi_hints["name"] = ocr_res.card_name

        try:
            suggestion = await self.fallback_recognizer.identify(
                warped_jpeg=warped_jpeg,
                candidates=candidate_models,
                roi_hints=roi_hints,
            )
            if suggestion is not None:
                result.fallback_suggestion = suggestion.model_dump()
                result.exit_tier = 3
                # Tier 3 suggestions are advisory only; never auto-accept and always require review (R1-02)
                result.auto_accept = False
                result.ambiguity_flag = True
                return suggestion
        except Exception as e:
            logger.error(f"Tier 3 FallbackRecognizer ({getattr(self.fallback_recognizer, 'name', 'unknown')}) failed: {e}")

        return None

    async def process_pending_lookups(self, page_id=None):
        """
        Lightweight async consumer for any queued lookups or Tier 3 fallback enrichment.
        Heavy matching is offloaded off the UI event loop via asyncio.to_thread / worker thread.
        """
        data = None
        delivered = False
        try:
            try:
                data = self.lookup_queue.get_for_page(page_id) if page_id else self.lookup_queue.get_nowait()
            except queue.Empty:
                return

            logger.info("Starting matching process...")
            start_time = time.time()

            # Fast path: precomputed result only awaiting optional async Tier 3 enrichment
            precomputed = data.get("precomputed_result")
            if isinstance(precomputed, ScanResult):
                ocr_dict = data.get("ocr_result")
                ocr_res = OCRResult(**ocr_dict) if isinstance(ocr_dict, dict) else None
                await self.invoke_fallback_recognizer(
                    precomputed,
                    warped_image=data.get("warped_image"),
                    ocr_res=ocr_res,
                )
                record_result(data, precomputed)
                self.result_queue.put(precomputed)
                delivered = True
                self._emit("result_ready", {
                    "set_code": precomputed.set_code,
                    "ambiguous": precomputed.ambiguity_flag,
                    "auto_accept": precomputed.auto_accept,
                    "review_reason": precomputed.review_reason,
                })
                return

            ocr_res = OCRResult(**data.get('ocr_result'))
            art_match = data.get('art_match')
            warped = data.pop('warped_image', None)
            threshold = data.get('threshold', 10.0)
            art_threshold = data.get('art_threshold', 0.42)
            warped_url = data.get('warped_image_url')
            raw_path = data.get('raw_image_path')

            match_res = await self.find_best_match(
                ocr_res,
                art_match,
                threshold,
                art_threshold,
                visual_rarity=data.get('visual_rarity', 'Common'),
                sharpness=data.get('sharpness'),
                rarity_analysis=data.get('rarity_analysis'),
                edition_analysis=data.get('edition_analysis'),
                language_analysis=data.get('language_analysis'),
                warped_frames=data.get('warped_frames'),
            )

            self._apply_capture_review(match_res, data.get("capture_review"), data.get("incomplete_index"))
            if data.get("hybrid_pending"):
                data["match_result"] = match_res
                hybrid.require_review(data, abstain=data.get("hybrid_abstain"))
                match_res = data["match_result"]
            else:
                pending = dict(match_result=match_res, best_ocr=ocr_res, capture_review=data.get("capture_review"))
                await asyncio.to_thread(self._review_classic_finish, pending, warped)
                match_res = pending["match_result"]
            result = self._build_scan_result_from_match(
                ocr_res=ocr_res,
                match_res=match_res,
                visual_rarity=data.get('visual_rarity', 'Common'),
                first_edition=data.get('first_edition', False),
                warped_url=warped_url,
                raw_path=raw_path,
                exit_tier=int(data.get('exit_tier', 1)),
                orientation_angle=int(data.get('orientation_angle', 0)),
                edition_analysis=data.get('edition_analysis'),
                language_analysis=data.get('language_analysis'),
                frame_count=int(data.get('frame_count', 1)),
            )

            result.preview_key = data.get("preview_key")
            result.preview_page = data.get("preview_page")
            result.placement_index = data.get("placement_index")
            result.retry_review_id = data.get("retry_review_id")
            result.uploaded = bool(data.get("uploaded"))
            result.from_placement = bool(data.get("hands_free"))

            # Resolve image path asynchronously if candidate has image_id
            if result.candidates and result.candidates[0].get('image_id') and result.card_id is not None:
                best = result.candidates[0]
                api_card = ygo_service.get_card(result.card_id)
                if api_card and getattr(api_card, 'card_images', None):
                    img = next((i for i in api_card.card_images if i.id == best['image_id']), None)
                    if img:
                        path = await image_manager.ensure_image(result.card_id, img.image_url, high_res=True)
                        result.image_path = path

            # Optional async Tier 3 enrichment on unresolved scans (never blocks capture)
            if (
                not isinstance(self.fallback_recognizer, DisabledFallbackRecognizer)
                and not result.auto_accept
                and not result.hybrid
                and result.review_reason != "ambiguous_rarity"
            ):
                await self.invoke_fallback_recognizer(result, warped_image=warped, ocr_res=ocr_res)

            if self.debug_state:
                self.debug_state.match_candidates = result.candidates
                self.debug_state.review_reason = result.review_reason
                self._emit("step_complete", {"step": "matched"})

            logger.info(f"Matching finished in {time.time() - start_time:.3f}s. Ambiguity: {result.ambiguity_flag}")

            record_result(data, result)
            self.result_queue.put(result)
            delivered = True
            self._emit("result_ready", {
                "set_code": result.set_code,
                "ambiguous": result.ambiguity_flag,
                "auto_accept": result.auto_accept,
                "review_reason": result.review_reason,
            })

        except Exception as e:
            if data and data.get("hands_free") and not delivered:
                logger.warning("Camera lookup failed (%s), keeping placement for review", type(e).__name__)
                fallback = {"capture_review": "capture_error", "match_result": {}}
                hybrid.require_review(fallback)
                result = self._build_scan_result_from_match(None, fallback["match_result"])
                result.preview_key = data.get("preview_key")
                result.preview_page = data.get("preview_page")
                result.placement_index = data.get("placement_index")
                result.retry_review_id = data.get("retry_review_id")
                result.from_placement = True
                record_result(data, result)
                self.result_queue.put(result)
                self._emit("result_ready", {"review_reason": result.review_reason, "auto_accept": False})
            else:
                record_result(data, failure="lookup")
                logger.error(f"Error in process_pending_lookups: {e}", exc_info=True)

    def _score_set_code_match(self, ocr_code: Optional[str], db_code: Optional[str]) -> float:
        if not ocr_code or not db_code:
            return 0.0

        ocr_upper = ocr_code.strip().upper()
        db_upper = db_code.strip().upper()

        # 1. Exact Match
        if ocr_upper == db_upper:
            return 80.0

        # 2. Format-Safe Normalized Match (Cross-Region within same format class)
        # Matches EEN-DE041 to EEN-EN041 (both 2-letter) and SRL-G021 to SRL-E021 (both 1-letter),
        # while NEVER colliding LOB-EN001 (2-letter) with LOB-E001 (1-letter) or LOB-001 (0-letter).
        try:
            if normalize_set_code_format_safe(ocr_upper) == normalize_set_code_format_safe(db_upper):
                return 69.0
        except Exception:
            pass

        return 0.0

    def find_best_match_sync(
        self,
        ocr_res: 'OCRResult',
        art_match: Optional[Dict[str, Any]],
        threshold: float = 10.0,
        art_threshold: float = 0.42,
        visual_rarity: str = "Common",
        sharpness: Optional[float] = None,
        language: str = "en",
        cards_override: Optional[List[Any]] = None,
        rarity_analysis: Optional[Dict[str, Any]] = None,
        edition_analysis: Optional[Dict[str, Any]] = None,
        language_analysis: Optional[Dict[str, Any]] = None,
        alt_art_analysis: Optional[Dict[str, Any]] = None,
        warped_frames: Optional[List[Any]] = None,
        art_only_threshold: float = ART_ONLY_MIN_SCORE,
    ) -> Dict[str, Any]:
        """
        O(1)-indexed synchronous matching algorithm with calibrated per-field
        confidence scores and a strict multi-rarity guard. Safe to execute in
        background worker threads (off the NiceGUI UI event loop).
        """
        def norm(s: Optional[str]) -> str:
            if not s:
                return ""
            loaded = self.loaded_scanner
            if loaded is not None and hasattr(loaded, "_normalize_card_name"):
                return loaded._normalize_card_name(s)
            return normalize_card_name(s)

        ocr_norm_name = norm(ocr_res.card_name)
        name_fuzzy = bool(getattr(ocr_res, "card_name_fuzzy", False))
        name_alternatives = list(getattr(ocr_res, "card_name_alternatives", None) or [])

        # Art Match ID & Score Check (handles _high/_cropped filenames safely)
        art_id: Optional[int] = None
        art_score: float = 0.0
        art_can_propose = False  # art alone may add a candidate only when strong (R1-01)
        if art_match and art_match.get('filename'):
            raw_score = float(art_match.get('score', 0.0))
            if raw_score >= art_threshold:
                art_score = raw_score
                art_id = art_match.get('image_id')
                if art_id is None:
                    art_id = parse_image_id_from_filename(art_match['filename'])
                art_can_propose = raw_score >= max(art_threshold, art_only_threshold)
            else:
                logger.info(f"Art Match Discarded: Score {raw_score:.3f} < Threshold {art_threshold}")

        # Passcode Match Check
        passcode_id: Optional[int] = None
        if ocr_res.card_passcode:
            try:
                passcode_id = int(ocr_res.card_passcode)
            except ValueError:
                pass

        # 0. O(1) Candidate Gathering via ygo_service precomputed indexes
        potential_cards_by_id: Dict[int, Any] = {}
        use_indexes = cards_override is None and self._has_loaded_db_cache()

        if use_indexes:
            if ocr_res.set_id:
                for card, _variant in ygo_service.lookup_by_exact_set_code(ocr_res.set_id, language=language):
                    potential_cards_by_id.setdefault(card.id, card)
                for card, _variant in ygo_service.lookup_by_format_safe_set_code(ocr_res.set_id, language=language):
                    potential_cards_by_id.setdefault(card.id, card)

            if passcode_id is not None:
                p_card = ygo_service.lookup_by_passcode(ocr_res.card_passcode, language=language)
                if p_card is not None:
                    potential_cards_by_id.setdefault(p_card.id, p_card)

            if ocr_res.card_name:
                n_card = ygo_service.lookup_by_normalized_name(ocr_res.card_name, language=language)
                if n_card is not None:
                    potential_cards_by_id.setdefault(n_card.id, n_card)

            if art_id is not None and art_can_propose:
                a_card = ygo_service.lookup_card_by_id_or_image(art_id, language=language)
                if a_card is not None:
                    potential_cards_by_id.setdefault(a_card.id, a_card)

            potential_cards = list(potential_cards_by_id.values())
        else:
            # Fallback for unit tests that inject mock cards via cards_override
            cards = cards_override or []
            potential_cards = []
            for card in cards:
                is_candidate = False
                if ocr_res.set_id and card.card_sets:
                    if any(self._score_set_code_match(ocr_res.set_id, s.set_code) > 0 for s in card.card_sets):
                        is_candidate = True
                if not is_candidate and ocr_norm_name:
                    if norm(card.name) == ocr_norm_name:
                        is_candidate = True
                if not is_candidate and art_id is not None and art_can_propose:
                    if card.id == art_id:
                        is_candidate = True
                    elif getattr(card, 'card_images', None) and any(img.id == art_id for img in card.card_images):
                        is_candidate = True
                    elif card.card_sets and any(s.image_id == art_id for s in card.card_sets):
                        is_candidate = True
                if not is_candidate and passcode_id is not None:
                    if card.id == passcode_id:
                        is_candidate = True
                if is_candidate:
                    potential_cards.append(card)

        # 1. Score Candidate Variants
        scored_variants: List[Dict[str, Any]] = []

        for card in potential_cards:
            if not card.card_sets:
                continue

            has_exact_match = False
            if ocr_res.set_id:
                ocr_upper = ocr_res.set_id.strip().upper()
                has_exact_match = any(v.set_code.strip().upper() == ocr_upper for v in card.card_sets if v.set_code)

            for variant in card.card_sets:
                score = 0.0

                # A. Set Code (80 exact / 69 format-safe cross-region)
                set_score = self._score_set_code_match(ocr_res.set_id, variant.set_code)
                if set_score > 0:
                    score += set_score
                    score += (ocr_res.set_id_conf / 100.0) * 10.0

                # B. Name (50 exact / 25 partial)
                card_norm_name = norm(card.name)
                name_matched = False
                if ocr_norm_name and card_norm_name == ocr_norm_name:
                    # An approximate (fuzzy) name read counts less than an exact one (#575).
                    score += 35.0 if name_fuzzy else 50.0
                    name_matched = True
                elif ocr_norm_name and ocr_norm_name in card_norm_name:
                    score += 25.0

                # C. Art Match (40 exact variant art / 35 card-level art)
                art_matched_variant = False
                art_matched_card = False
                if art_id is not None:
                    if variant.image_id == art_id:
                        score += 40.0
                        art_matched_variant = True
                    elif (getattr(card, 'card_images', None) and any(img.id == art_id for img in card.card_images)) or card.id == art_id:
                        score += 35.0
                        art_matched_card = True

                # C2. Card Type Bonus (+10)
                if ocr_res.card_type and card.type:
                    ocr_type = ocr_res.card_type.upper()
                    db_type = card.type.upper()
                    if ("SPELL" in ocr_type and "SPELL" in db_type) or ("TRAP" in ocr_type and "TRAP" in db_type):
                        score += 10.0

                # D. Stats (+15 each)
                if ocr_res.atk:
                    try:
                        val = str(card.atk) if card.atk is not None else "?"
                        if val == ocr_res.atk:
                            score += 15.0
                    except Exception:
                        pass

                if ocr_res.def_val:
                    try:
                        val = str(card.def_) if card.def_ is not None else "?"
                        if val == ocr_res.def_val:
                            score += 15.0
                    except Exception:
                        pass

                # E. Passcode Match (+45)
                passcode_matched = bool(passcode_id is not None and card.id == passcode_id)
                if passcode_matched:
                    score += 45.0

                if score > 30.0:
                    candidate_entry = {
                        "score": score,
                        "card_id": card.id,
                        "name": card.name,
                        "set_code": variant.set_code,
                        "rarity": variant.set_rarity,
                        "image_id": variant.image_id,
                        "variant_id": variant.variant_id,
                        "_set_score": set_score,
                        "_name_matched": name_matched,
                        "_passcode_matched": passcode_matched,
                        "_art_supported": art_matched_variant or art_matched_card,
                    }
                    scored_variants.append(candidate_entry)

                    # Virtual Candidate Injection for non-English scans matching EN DB variant (format-safe!)
                    should_inject_virtual = False
                    if ocr_res.set_id and ocr_res.set_id != variant.set_code and not has_exact_match:
                        scanned_lang = extract_language_code(ocr_res.set_id)
                        if scanned_lang != 'EN':
                            if normalize_set_code_format_safe(ocr_res.set_id) == normalize_set_code_format_safe(variant.set_code):
                                if extract_language_code(variant.set_code) == 'EN':
                                    should_inject_virtual = True

                    if should_inject_virtual:
                        virtual_entry = candidate_entry.copy()
                        virtual_entry["set_code"] = ocr_res.set_id
                        virtual_entry["score"] = score + 12.0
                        virtual_entry["variant_id"] = None
                        virtual_entry["_virtual"] = True
                        scored_variants.append(virtual_entry)

        scored_variants.sort(key=lambda x: x['score'], reverse=True)

        if not scored_variants:
            return {
                "ambiguity": False,
                "candidates": [],
                "card_confidence": 0.0,
                "set_code_confidence": 0.0,
                "rarity_confidence": 0.0,
                "art_confidence": 0.0,
                "overall_confidence": 0.0,
                "auto_accept": False,
                "review_reason": "no_match",
                "rarity_candidates": [],
            }

        # 2. Calibrated Per-Field Confidence & Multi-Rarity / Ambiguity Guard
        top = scored_variants[0]
        same_code_variants = [
            v for v in scored_variants
            if v['set_code'] == top['set_code']
            and v['card_id'] == top['card_id']
        ]

        distinct_rarities = sorted({v['rarity'] for v in same_code_variants if v.get('rarity')})
        distinct_image_ids = {v['image_id'] for v in same_code_variants if v.get('image_id') is not None}

        # Per-field confidences in [0.0, 1.0]
        ocr_conf_norm = min(1.0, max(0.0, float(ocr_res.set_id_conf or 0.0) / 100.0))
        if top["_set_score"] >= 80.0:
            set_code_confidence = min(1.0, 0.55 + 0.45 * ocr_conf_norm)
        elif top["_set_score"] >= 69.0:
            set_code_confidence = min(0.92, 0.45 + 0.45 * ocr_conf_norm)
        else:
            set_code_confidence = 0.0

        card_signals = 0.0
        if top["_set_score"] > 0:
            card_signals += 0.55 * set_code_confidence
        if top["_name_matched"]:
            card_signals += 0.35
        if top["_passcode_matched"]:
            card_signals += 0.45
        art_confirmed = top["_art_supported"] and not (art_match or {}).get("suggestion_only")
        if art_confirmed:
            card_signals += 0.35 * min(1.0, art_score)
        card_confidence = min(1.0, card_signals)

        if art_confirmed:
            art_confidence = min(1.0, max(0.0, art_score))
        elif len(distinct_image_ids) <= 1:
            art_confidence = 1.0
        else:
            art_confidence = 0.0

        ambiguous = False
        review_reason: Optional[str] = None
        rarity_candidates: List[str] = list(distinct_rarities)
        rarity_margin: float = 1.0 if len(distinct_rarities) <= 1 else 0.0
        rarity_auto_accept: bool = len(distinct_rarities) <= 1
        frame_count: int = int(
            (rarity_analysis or {}).get("frame_count", len(warped_frames) if warped_frames else 1)
        )

        # Guard A: Multi-Rarity Guard — DB-constrained visual narrowing, NEVER silently guesses!
        confirmed_rarity: Optional[str] = None
        if len(distinct_rarities) > 1:
            if (
                isinstance(rarity_analysis, dict)
                and isinstance(rarity_analysis.get("tier_probs"), dict)
                and constrain_with_db_rarities is not None
                and np is not None
            ):
                probs_vec = np.array(
                    [float(rarity_analysis["tier_probs"].get(t, 1.0 / len(RARITY_TIERS))) for t in RARITY_TIERS],
                    dtype=np.float64,
                )
                constrained = constrain_with_db_rarities(
                    probs_vec,
                    distinct_rarities,
                    frame_count=frame_count,
                )
                rarity_candidates = list(constrained.get("rarity_candidates", distinct_rarities))
                rarity_confidence = float(constrained.get("rarity_confidence", 0.0))
                rarity_margin = float(constrained.get("rarity_margin", 0.0))
                rarity_auto_accept = bool(constrained.get("rarity_auto_accept", False))
                if rarity_analysis.get("temporal_support") is False:
                    rarity_auto_accept = False

                if rarity_auto_accept and constrained.get("pred_rarity"):
                    winning_rarity = constrained["pred_rarity"]
                    confirmed_rarity = winning_rarity
                    # Promote the visually confirmed rarity variant to top-1
                    for idx, cand in enumerate(scored_variants):
                        if (
                            cand["card_id"] == top["card_id"]
                            and cand["set_code"] == top["set_code"]
                            and cand["rarity"] == winning_rarity
                        ):
                            if idx != 0:
                                scored_variants.insert(0, scored_variants.pop(idx))
                                top = scored_variants[0]
                            break
                else:
                    ambiguous = True
                    review_reason = "ambiguous_rarity"
            else:
                ambiguous = True
                rarity_confidence = 0.0
                rarity_margin = 0.0
                rarity_auto_accept = False
                review_reason = "ambiguous_rarity"
        else:
            rarity_confidence = 1.0
            rarity_margin = 1.0
            rarity_auto_accept = True
            confirmed_rarity = top.get("rarity")

        # Guard B: Constrained Alt-Art (image_id) Discrimination
        alt_art_confidence: float = 0.0
        alt_art_candidates: List[Dict[str, Any]] = []
        top_card = next((c for c in potential_cards if getattr(c, "id", None) == top["card_id"]), None)
        card_image_ids = [
            img.id for img in (getattr(top_card, "card_images", None) or []) if getattr(img, "id", None) is not None
        ]
        has_multiple_artworks = len(distinct_image_ids) > 1 or len(set(card_image_ids)) > 1

        effective_alt_art: Optional[Dict[str, Any]] = alt_art_analysis if isinstance(alt_art_analysis, dict) else None
        if (
            effective_alt_art is None
            and has_multiple_artworks
            and warped_frames
            and self.scanner is not None
            and hasattr(self.scanner, "match_alt_art_constrained")
        ):
            ref_paths_by_id: Dict[int, str] = {}
            candidate_img_ids = sorted(set(card_image_ids) | {i for i in distinct_image_ids if i is not None})
            for iid in candidate_img_ids:
                for suffix in ("_cropped", "", "_high"):
                    p = os.path.join("data", "images", f"{iid}{suffix}.jpg")
                    if os.path.exists(p):
                        ref_paths_by_id[int(iid)] = p
                        break
            if len(ref_paths_by_id) >= 2:
                try:
                    cand_aa = self.scanner.match_alt_art_constrained(warped_frames, ref_paths_by_id)
                    if isinstance(cand_aa, dict) and cand_aa.get("alt_art_candidates"):
                        effective_alt_art = cand_aa
                except Exception as e:
                    logger.debug(f"Constrained alt-art check skipped: {e}")

        if isinstance(effective_alt_art, dict) and effective_alt_art.get("alt_art_candidates"):
            alt_art_confidence = float(effective_alt_art.get("alt_art_confidence", 0.0))
            alt_art_candidates = list(effective_alt_art.get("alt_art_candidates", []))
            if effective_alt_art.get("accepted") and effective_alt_art.get("best_image_id") is not None:
                best_img_id = int(effective_alt_art["best_image_id"])
                art_confidence = max(art_confidence, alt_art_confidence)
                promoted = False
                for idx, cand in enumerate(scored_variants):
                    rarity_matches = confirmed_rarity is None or cand.get("rarity") == confirmed_rarity
                    if (
                        cand["card_id"] == top["card_id"]
                        and cand["set_code"] == top["set_code"]
                        and cand.get("image_id") == best_img_id
                        and rarity_matches
                    ):
                        if idx != 0:
                            scored_variants.insert(0, scored_variants.pop(idx))
                            top = scored_variants[0]
                        promoted = True
                        break
                if not promoted:
                    if top.get("image_id") is None:
                        top["image_id"] = best_img_id
                    elif confirmed_rarity is not None and top.get("image_id") != best_img_id:
                        # No DB variant matches both confirmed_rarity and best_img_id -> never overwrite rarity
                        ambiguous = True
                        if review_reason is None:
                            review_reason = "ambiguous_art"
            else:
                ambiguous = True
                if review_reason is None:
                    review_reason = "ambiguous_art"
        elif len(distinct_image_ids) > 1 and (not art_confirmed or art_id != top.get("image_id")):
            ambiguous = True
            if review_reason is None:
                review_reason = "ambiguous_art"

        # Compare distinct printings, even when several rarity rows hide the runner-up.
        rival = next((v for v in scored_variants if
                      (v["card_id"], v["set_code"]) != (top["card_id"], top["set_code"])), None)
        if rival and top["score"] - rival["score"] < threshold:
            ambiguous = True
            review_reason = review_reason or "close_candidates"

        conflict = (
            ocr_res.conflicting_reads
            or (art_match and art_match.get("conflicting_art"))
            or (passcode_id is not None and passcode_id != top["card_id"])
            or (ocr_norm_name and not name_fuzzy and not top["_name_matched"])
            or (art_id is not None and not top["_art_supported"])
        )
        if conflict:
            ambiguous = True
            review_reason = review_reason or "conflicting_evidence"

        if top.get("_virtual") or not concrete_rarity(top.get("rarity")):
            ambiguous = True
            review_reason = review_reason or "unverified_print"

        # Guard C2: a fuzzy name read is never enough on its own. Another real card name
        # within the fuzzy threshold, or no artwork confirmation, routes to review (#575).
        if name_fuzzy and (name_alternatives or not art_confirmed):
            ambiguous = True
            if review_reason is None:
                review_reason = "fuzzy_name"

        # Guard D: Blur floor (includes sharpness == 0.0 for flat/fully blurred frames, R1-04)
        is_blurry = sharpness is not None and sharpness < 45.0
        if is_blurry and review_reason is None:
            review_reason = "blur"

        # Guard E: Edition & Language Uncertainty Routing (never silently guess!)
        edition_label = "Unlimited"
        edition_conf = 0.0
        if isinstance(edition_analysis, dict):
            edition_label = str(edition_analysis.get("edition", "Unlimited"))
            edition_conf = float(edition_analysis.get("confidence", 0.0))
            if edition_analysis.get("accepted") is False:
                ambiguous = True
                if review_reason is None:
                    review_reason = "uncertain_edition"

        lang_label = ocr_res.language
        lang_conf = 0.0
        lang_src = "default"
        if isinstance(language_analysis, dict):
            lang_label = str(language_analysis.get("language", ocr_res.language))
            lang_conf = float(language_analysis.get("confidence", 0.0))
            lang_src = str(language_analysis.get("source", "default"))
            if lang_src == "fallback_uncertain":
                ambiguous = True
                if review_reason is None:
                    review_reason = "uncertain_language"

        overall_confidence = round(
            0.40 * card_confidence
            + 0.35 * set_code_confidence
            + 0.15 * rarity_confidence
            + 0.10 * art_confidence,
            4,
        )

        rarity_gate_ok = rarity_auto_accept and (rarity_confidence >= 0.95 or len(distinct_rarities) <= 1)
        auto_accept = (
            not ambiguous
            and not is_blurry
            and overall_confidence >= 0.80
            and card_confidence >= 0.75
            and ocr_conf_norm >= 0.70
            and set_code_confidence >= 0.70
            and rarity_gate_ok
        )
        if not auto_accept:
            if review_reason is None:
                review_reason = "low_confidence"
            # Gate legacy UI consumers (src/ui/scan.py) that route on ambiguity_flag (R1-02)
            ambiguous = True

        # Strip internal scoring keys before returning public candidates
        clean_candidates = [
            {k: v for k, v in cand.items() if not k.startswith("_")}
            for cand in scored_variants[:10]
        ]

        return {
            "ambiguity": ambiguous,
            "candidates": clean_candidates,
            "conflicting_evidence": bool(conflict),
            "unverified_print": bool(top.get("_virtual")),
            "card_confidence": round(card_confidence, 4),
            "set_code_confidence": round(set_code_confidence, 4),
            "rarity_confidence": round(rarity_confidence, 4),
            "rarity_margin": round(rarity_margin, 4),
            "rarity_auto_accept": rarity_auto_accept,
            "art_confidence": round(art_confidence, 4),
            "alt_art_confidence": round(alt_art_confidence, 4),
            "alt_art_candidates": alt_art_candidates,
            "overall_confidence": overall_confidence,
            "auto_accept": auto_accept,
            "review_reason": review_reason,
            "rarity_candidates": rarity_candidates,
            "edition": edition_label,
            "edition_confidence": round(edition_conf, 4),
            "language": lang_label,
            "language_confidence": round(lang_conf, 4),
            "language_source": lang_src,
            "frame_count": frame_count,
        }

    async def find_best_match(
        self,
        ocr_res: 'OCRResult',
        art_match: Optional[Dict[str, Any]],
        threshold: float = 10.0,
        art_threshold: float = 0.42,
        visual_rarity: str = "Common",
        sharpness: Optional[float] = None,
        language: str = "en",
        rarity_analysis: Optional[Dict[str, Any]] = None,
        edition_analysis: Optional[Dict[str, Any]] = None,
        language_analysis: Optional[Dict[str, Any]] = None,
        alt_art_analysis: Optional[Dict[str, Any]] = None,
        warped_frames: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        """
        Async wrapper around find_best_match_sync: ensures the DB is loaded and
        offloads matching off the NiceGUI UI event loop.
        """
        cards_override = None
        if not self._has_loaded_db_cache():
            loaded_cards = await ygo_service.load_card_database(language)
            if not self._has_loaded_db_cache():
                cards_override = loaded_cards

        return await asyncio.to_thread(
            self.find_best_match_sync,
            ocr_res,
            art_match,
            threshold,
            art_threshold,
            visual_rarity,
            sharpness,
            language,
            cards_override,
            rarity_analysis,
            edition_analysis,
            language_analysis,
            alt_art_analysis,
            warped_frames,
        )

# Singleton instantiation logic
# To avoid multiple instances during reload, we might need a more complex strategy if this wasn't enough.
# However, module-level variables are usually reset on reload.
# The issue is typically that the *importing* module holds a reference to the old module's variable.
# Since we fixed the importing side to use `scanner_service.scanner_manager`, we are good.
scanner_manager = ScannerManager()
