"""Bounded handoff of the rotated full camera frame to its review queue."""
from collections import OrderedDict
import logging
import threading
import uuid
from weakref import WeakValueDictionary

from src.services.review_frames import MAX_FRAME_BYTES


class CapturePreviews:
    # Preserve outstanding results during page reload. Only the original page
    # or the worker's explicit recovered_scan route can claim each key once.
    _pages = WeakValueDictionary()
    _lock = threading.Lock()
    _pending = OrderedDict()
    _max_entries = 160  # default 128 waiting requests plus active and deferred reads
    _max_bytes = 64 * 1024 * 1024
    _size = 0

    def __init__(self):
        self.page_id = uuid.uuid4().hex
        with self._lock:
            self._pages[self.page_id] = self

    def close(self):
        with self._lock:
            self._pages.pop(self.page_id, None)

    @classmethod
    def active(cls, page_id):
        with cls._lock:
            return page_id in cls._pages

    @classmethod
    def deliver(cls, page_id, frame):
        """Encode the rotated primary camera frame, never the detected warp."""
        if not page_id:
            return None
        try:
            import cv2
            h, w = frame.shape[:2]
            scale = min(1, 1920 / max(h, w))
            if scale < 1:
                frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            for quality in (90, 76, 52):
                ok, data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
                if ok and data.nbytes <= MAX_FRAME_BYTES:
                    key = uuid.uuid4().hex
                    payload = data.tobytes()
                    with cls._lock:
                        while cls._pending and (len(cls._pending) >= cls._max_entries
                                                or cls._size + len(payload) > cls._max_bytes):
                            _, (_, evicted) = cls._pending.popitem(last=False)
                            cls._size -= len(evicted)
                        cls._pending[key] = (page_id, payload)
                        cls._size += len(payload)
                    return key
        except Exception:
            logging.getLogger(__name__).warning("Could not encode review preview", exc_info=True)
        return None

    def take(self, key, *, recovered=False):
        cls = type(self)
        with cls._lock:
            entry = cls._pending.get(key)
            if not entry or self.page_id not in cls._pages:
                return None
            owner, payload = entry
            if owner != self.page_id and (not recovered or owner in cls._pages):
                return None
            del cls._pending[key]
            cls._size -= len(payload)
            return payload
