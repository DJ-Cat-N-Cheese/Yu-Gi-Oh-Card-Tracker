"""Optional camera readers. Run only on a scanner worker, never on a UI callback."""
import atexit
import base64
import http.client
import json
import logging
import os
from pathlib import Path
import selectors
import re
import subprocess
import sys
import threading
import time


logger = logging.getLogger(__name__)


def _jpeg(frame, longest, quality):
    import cv2
    scale = min(1., longest / max(frame.shape[:2]))
    if scale < 1:
        frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ok, image = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("Invalid camera frame")
    return base64.b64encode(image)


class VisionReader:
    """One reusable macOS process, with a deadline covering both pipe directions."""
    def __init__(self, accurate=False):
        self.accurate = accurate
        self._process = None
        self._image_errors = 0
        self._retry = 0.
        self._lock = threading.Lock()
        self._warming = threading.Lock()
        self.warm_deadline = 0.
        self.status = "idle" if sys.platform == "darwin" else "unsupported"

    def warm(self):
        if (sys.platform != "darwin" or self.status == "ready" or time.monotonic() < self._retry
                or not self._warming.acquire(False)):
            return
        self.warm_deadline = time.monotonic() + (210 if self.accurate else 20)
        self.status = "warming"

        def run():
            try:
                # A blank image can bypass recognition and leave the language
                # model cold until the first real scan's much shorter deadline.
                import cv2
                import numpy as np
                probe = np.full((960, 640, 3), 235, dtype="uint8")
                for y in (90, 690):
                    cv2.putText(probe, "CARD READER TEST", (45, y), cv2.FONT_HERSHEY_SIMPLEX,
                                1.7, (15, 15, 15), 3, cv2.LINE_AA)
                self.read(probe, cold=True)
            except Exception:
                self.status = "unavailable"
                self._retry = time.monotonic() + 60
                logger.warning("Vision probe unavailable", exc_info=True)
            finally:
                self._warming.release()
        threading.Thread(target=run, daemon=True, name="vision-warm").start()


    def close(self):
        child, self._process = self._process, None
        if child:
            child.kill()
            child.wait(timeout=1)
            child.stdin.close()
            child.stdout.close()

    def _exchange(self, image):
        cold = not self._process
        if cold:
            helper = Path(__file__).with_name("vision_reader")
            command = [str(helper)] if helper.is_file() else ["/usr/bin/swift", str(helper.with_suffix(".swift"))]
            if self.accurate:
                command.append("--accurate")
            self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0)
        child = self._process
        end = time.monotonic() + ((210 if self.accurate else 20) if cold else 1.5)
        buf = memoryview(image + b"\n")
        response = bytearray()
        with selectors.DefaultSelector() as selector:
            for stream, mode in ((child.stdin, selectors.EVENT_WRITE), (child.stdout, selectors.EVENT_READ)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, mode)
                while True:
                    if not selector.select(max(0, end - time.monotonic())):
                        raise TimeoutError
                    if mode == selectors.EVENT_WRITE:
                        buf = buf[os.write(stream.fileno(), buf):]
                        if not buf:
                            break
                    else:
                        chunk = os.read(stream.fileno(), 65536)
                        if not chunk or len(response) > 131072:
                            raise ValueError("Invalid Vision response")
                        response.extend(chunk)
                        if response.endswith(b"\n"):
                            return json.loads(response)
                selector.unregister(stream)

    def read(self, frame, cold=False):
        if sys.platform != "darwin":
            return None
        if not cold and self.status != "ready":
            self.warm()
            return None
        with self._lock:
            if time.monotonic() < self._retry or (not cold and self.status != "ready"):
                return None
            try:
                zones = self._exchange(_jpeg(frame, 1920, 96))
                # The Swift protocol returns [] for an individual recognition
                # error. Keep the warm process for the next frame and avoid
                # treating this failed read as independent verification.
                if zones == [] and not cold:
                    self._image_errors += 1
                    if self._image_errors >= 3:
                        raise ValueError("Repeated Vision image errors")
                    logger.warning("Vision %s could not read this frame", "accurate" if self.accurate else "fast")
                    return None
                if len(zones) != 2 or not all(isinstance(z, list) and all(isinstance(s, str) for s in z)
                                               for z in zones):
                    raise ValueError("Invalid Vision zones")
                if cold and not any(zones):
                    raise ValueError("Vision warmup did not recognize the text probe")
                self._image_errors = 0
                self.status = "ready"
                return zones
            except (OSError, ValueError, TypeError) as exc:
                logger.warning("Apple Vision %s unavailable (%s)", "accurate" if self.accurate else "fast",
                               type(exc).__name__)
                self.status = "unavailable"
                self.close()
                self._retry = time.monotonic() + 60
                return None


class VisionPair:
    """Keep live recognition available during the first accurate Vision model load."""
    def __init__(self):
        self._active = threading.local()
        self.fast = VisionReader()
        self.accurate = VisionReader(accurate=True)

    def warm(self):
        self.fast.warm()
        self.accurate.warm()

    @property
    def status(self):
        return self.accurate.status

    @property
    def holding_placements(self):
        # A single shared deadline, not another cold-start wait per card.
        return self.status == "warming" and time.monotonic() < self.accurate.warm_deadline

    @property
    def used_fast(self):
        return getattr(self._active, "fast", False)

    @property
    def detail(self):
        if self.accurate.status == "ready":
            return "Apple Vision accurate"
        fallback = "Apple Vision fast" if self.fast.status == "ready" else "Conventional OCR"
        status = "warming (1–3 min)" if self.status == "warming" else self.status
        return f"{fallback} · accurate Vision {status} · verified catalog prints may auto-add"

    def read(self, frame):
        self.warm()
        self._active.fast = False
        if self.accurate.status == "ready":
            zones = self.accurate.read(frame)
            if zones is not None:
                return zones
        self._active.fast = True
        return self.fast.read(frame)

    def close(self):
        self.fast.close()
        self.accurate.close()


vision = VisionPair()
atexit.register(vision.close)


class LocalModel:
    """One bounded request at a time. Back off when the optional service is down."""
    def __init__(self):
        self._lock = threading.Lock()
        self.status = "idle"
        self._retry = 0.

    def read(self, frame, names):
        if time.monotonic() < self._retry or not self._lock.acquire(False):
            return None
        result = []

        def run():
            try:
                result.append(_request(frame, names))
            except Exception:
                result.append(None)
            finally:
                self._lock.release()

        self.status = "reading"
        thread = threading.Thread(target=run, daemon=True, name="local-card-reader")
        thread.start()
        thread.join(timeout=6)
        if not result or not result[0]:
            self._retry = time.monotonic() + 30
            self.status = "unavailable"
            return None
        self.status = "ready"
        return result[0]


qwen = LocalModel()
qwen_read = qwen.read


def _request(frame, names):
    """No proxies, redirects, filesystem or tools. Parse only literal fields and a shortlist letter."""
    options = dict(zip("ABC", names))
    prompt = ("Read the printed title and set code. Choose the matching option or X. "
              "Return only JSON with title, code, letter. Use ? for unreadable fields.\n"
              + "\n".join(f"{letter} {name}" for letter, name in options.items()))
    photo = _jpeg(frame, 896, 92).decode("ascii")
    payload = {"model": "Qwen3-VL-2B-Instruct", "temperature": 0, "max_tokens": 64, "cache_prompt": False,
               "messages": [{"role": "user", "content": [
                   {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + photo}},
                   {"type": "text", "text": prompt}]}]}
    payload["response_format"] = {"type": "json_schema", "json_schema": {
        "name": "Card", "strict": True,
        "schema": {"type": "object", "properties": {
            "title": {"type": "string"}, "code": {"type": "string"},
            "letter": {"enum": list(options) + ["X"]}},
            "required": ["title", "code", "letter"], "additionalProperties": False}}}
    conn = http.client.HTTPConnection("127.0.0.1", 18093, timeout=6)
    try:
        conn.request("POST", "/v1/chat/completions", json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return None
        result = json.loads(response.read(65536))
        content = result["choices"][0]["message"]["content"]
        if not isinstance(content, str) or len(content) > 200:
            return None
        fields = json.loads(content)
        if (not isinstance(fields, dict) or set(fields) != {"title", "code", "letter"}
                or not all(isinstance(value, str) for value in fields.values())
                or fields["letter"] not in [*options, "X"]):
            return None
        code = fields["code"].strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{2,6}-[A-Z]{1,3}[0-9]{2,4}", code):
            code = "?"
        return fields["title"].strip(), code, options.get(fields["letter"])
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError):
        return None
    finally:
        conn.close()
