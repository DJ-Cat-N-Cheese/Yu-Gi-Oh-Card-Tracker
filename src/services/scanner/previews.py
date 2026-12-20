"""Small, page-owned handoff between the scanner worker and review queue."""
import logging
import threading
import uuid
from weakref import WeakValueDictionary


class CapturePreviews:
    # Only the owning scan page keeps the cache alive. The shared worker can
    # deliver to a page by ID without putting image bytes on its result queue.
    _pages = WeakValueDictionary()
    _lock = threading.Lock()

    def __init__(self):
        self.page_id = uuid.uuid4().hex
        self._pending = {}
        with self._lock:
            self._pages[self.page_id] = self

    def close(self):
        with self._lock:
            self._pages.pop(self.page_id, None)
            self._pending.clear()

    @classmethod
    def active(cls, page_id):
        with cls._lock:
            return page_id in cls._pages

    @classmethod
    def deliver(cls, page_id, frame):
        """Encode the rotated primary camera frame, never the detected warp."""
        with cls._lock:
            page = cls._pages.get(page_id)
        if page is None:
            return None
        try:
            import cv2
            h, w = frame.shape[:2]
            scale = min(1, 960 / max(h, w))
            if scale < 1:
                frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            for quality in (84, 55):
                ok, data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
                if ok and data.nbytes <= 256 * 1024:
                    key = uuid.uuid4().hex
                    with cls._lock:
                        if len(page._pending) >= 16:
                            page._pending.pop(next(iter(page._pending)))
                        page._pending[key] = data.tobytes()
                    return key
        except Exception:
            logging.getLogger(__name__).warning("Could not encode review preview", exc_info=True)
        return None

    def take(self, key):
        with self._lock:
            return self._pending.pop(key, None)
