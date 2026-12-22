"""Private, explicitly armed field recordings. No upload route or static media mounts."""
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import logging
import math
import os
from pathlib import Path
import stat
import threading
import time
import uuid

from src.services.scanner.field_preview import preview

logger = logging.getLogger(__name__)

MAX_SECONDS = 1800
MAX_SESSION = 2 << 30
MAX_TOTAL = 4 << 30
MIN_FREE = 1 << 30
CHUNK = 256 << 10
MAX_PICTURE = 3 << 20  # a full picture of the scan page has often more than 0.7 MB
# One writer orders JPEGs, video, results and the final seal. The browser
# waits for each video write. Camera capture never waits on the filesystem.
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="field-writer")
_slots = threading.BoundedSemaphore(24)
_pending = {}
_lock = threading.Lock()


def _numbers(source, names):
    return {k: v for k in names if isinstance((v := source.get(k)), (float, int))
            and abs(v) < 1e15 and math.isfinite(v)}


def _private(path):
    info = path.lstat()
    if not (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700):
        raise OSError("Private directory required")
    return info.st_dev, info.st_ino


def _write(directory, name, data, *, append=False):
    mode = os.O_APPEND if append else os.O_EXCL
    fd = os.open(directory / name, os.O_CREAT | os.O_WRONLY | mode | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'ab') as stream:
        stream.write(data)


def _line(event, **fields):
    return (json.dumps({"event": event, "timestamp": time.time(), **fields}, allow_nan=False) + '\n').encode()


def _jpeg_size(data):
    from PIL import Image

    if len(data) > MAX_PICTURE or not data.endswith(b'\xff\xd9'):
        raise ValueError("Invalid attempt")
    with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
        if max(image.size) > 1920:  # also 4:3
            raise ValueError("Attempt too large")
        image.load()
        return image.size


class Recording:
    """One cross-process lease, independent of the ephemeral preview."""

    def __init__(self):
        self.id = uuid.uuid4().hex
        self.error = None
        self.closed = False
        self.started = False
        self.size = self.chunks = self.attempts = 0
        self.inflight = 0
        self._fd = None

    def open(self):
        import fcntl

        if not preview.enabled():
            raise OSError("Field recording disabled")
        root = preview.directory / 'recordings'
        root.mkdir(mode=0o700, exist_ok=True)
        _private(root)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            used = sum(p.lstat().st_size for p in root.glob('*/*') if not p.parent.is_symlink())
            self.limit = min(MAX_SESSION, MAX_TOTAL - used)
            self.directory = root / self.id
            self.directory.mkdir(mode=0o700)
            self.identity = _private(self.directory)
            self.deadline = time.monotonic() + MAX_SECONDS
            if self.limit < 1 << 20:
                raise OSError("Storage limit")
            self._event('opened', version=1, session=self.id)
        except Exception:
            os.close(fd)
            raise
        self._fd = fd

    def _check(self, amount):
        if not preview.enabled() or _private(self.directory) != self.identity:
            raise OSError("Private directory unavailable")
        fs = os.statvfs(self.directory)
        if self.size + amount > self.limit or fs.f_bavail * fs.f_frsize < MIN_FREE + amount:
            raise OSError("Storage limit")
        self.size += amount

    def _event(self, event, **fields):
        data = _line(event, **fields)
        self._check(len(data))
        _write(self.directory, 'events.jsonl', data, append=True)

    def start(self, info, rotation):
        self.browser_start = info.get("browser_ms")
        self.extension = info["container"]
        if self.extension not in ("webm", "mp4"):
            raise ValueError("Unsupported recording")
        self._event("start", rotation=rotation, container=self.extension,
                    **_numbers(info, ("width", "height", "source_fps", "browser_ms", "epoch_ms")))
        self.started = True

    def append(self, chunk, rotation):
        if self.closed or self.error or not self.started or chunk.get('sequence') != self.chunks:
            raise ValueError("Unexpected video sequence")
        encoded = chunk['data']
        if not isinstance(encoded, str) or not 0 < len(encoded) <= (CHUNK+2)//3*4:
            raise ValueError("Invalid video chunk")
        data = base64.b64decode(encoded, validate=True)
        if len(data) > CHUNK:
            raise ValueError("Video chunk too large")
        if not self.chunks:
            valid = data.startswith(b'\x1aE\xdf\xa3') if self.extension == "webm" else data[4:8] == b"ftyp"
            if not valid:
                raise ValueError("Missing video header")
        self._check(len(data))
        _write(self.directory, 'camera.partial', data, append=bool(self.chunks))
        self._event("chunk", sequence=self.chunks, rotation=rotation, bytes=len(data),
                    **_numbers(chunk, ("browser_ms", "epoch_ms", "timecode_ms", "hidden", "width", "height",
                                      "source_fps", "measured_fps", "frames", "buffered_bytes", "gap_ms")))
        self.chunks += 1

    def close(self, reason):
        if self.closed:
            return False
        self.closed = True
        try:
            if self.error or self.inflight or not self.chunks:
                reason = self.error or ("pending_attempt" if self.inflight else "no_video")
            complete = reason in ("stop", "duration", "camera_stop", "track_ended")
            if complete:
                try:
                    self._check(0)
                    os.replace(self.directory / 'camera.partial', self.directory / f'camera.{self.extension}')
                except OSError:
                    self.error = "finalize_error"
                    self._event("end", reason=self.error, complete=False)
                    raise
            self._event("end", reason=reason, chunks=self.chunks, attempts=self.attempts,
                        complete=complete, bytes=self.size)
            return complete
        finally:
            os.close(self._fd)
            self._fd = None

    def owns_capture(self, metrics, *, previous=False):
        key, clock = ("previous_session", "previous_ms") if previous else ("recording_session", "browser_ms")
        stamp = metrics.get(clock)
        return (metrics.get(key) == self.id and isinstance(stamp, (int, float))
                and self.browser_start is not None and self.browser_start <= stamp < self.browser_start + MAX_SECONDS * 1000)

    def begin(self, options, trigger, metrics=None, force=False):
        if not self.started or self.closed or self.error or time.monotonic() >= self.deadline:
            return None
        with _lock:
            for stale, session in list(_pending.items()):
                if time.monotonic() > session.deadline + 900:
                    _pending.pop(stale)
            if len(_pending) >= 512:
                self.error = "pending_limit"
                return None
            key = uuid.uuid4().hex
            options['field_attempt'] = key
            _pending[key] = self
            self.inflight += 1
        return dict(attempt_id=key, trigger=str(trigger)[:48], force=force,
                    rotation=options.get('rotation', 0), gate_started=time.time(),
                    **_numbers(metrics or {}, ("browser_ms", "previous_ms", "epoch_ms", "absent_ms",
                                               "hidden", "motion_mad", "stable_ticks", "mean_edge",
                                               "boosted", "gap_ms", "max_gap_ms", "raw_motion", "attempt_gap_ms")))

    def finish(self, attempt, content, previous, decision, request_id, options):
        if not attempt:
            return
        try:
            accepted = bool(decision.accepted if decision is not None else request_id)
            reason = (decision.reason if decision is not None else
                      ("manual" if accepted else "queue_full" if options.get("gate_reason") == "manual"
                       else "capture_unavailable"))
            if not accepted:
                with _lock:
                    _pending.pop(attempt["attempt_id"], None)
            attempt.update(request_id=request_id, accepted=accepted, reason=reason,
                           queue_full=reason == "queue_full", gate_reason=options.get("gate_reason"),
                           gate_finished=time.time())
            attempt.setdefault("absent_ms", None)
            if decision is not None:
                attempt.update(_numbers(vars(decision), ("sharpness", "native_sharpness", "luminance",
                                                        "detail", "ncc", "distance", "since_last_s")))
            self._schedule(self._save_attempt, attempt, content, previous)
        except Exception:
            self.error = "attempt_error"
        finally:
            self.inflight -= 1

    def _schedule(self, fn, *args):
        if not _slots.acquire(False):
            self.error = "writer_backpressure"
            return

        def write():
            try:
                fn(*args)
            except Exception:
                self.error = "storage_error"
                logger.warning("Field recording could not save %s", fn.__name__)
            finally:
                _slots.release()
        try:
            _writer.submit(write)
        except RuntimeError:
            _slots.release()
            self.error = "writer_closed"

    def _save_attempt(self, attempt, content, previous):
        if self.closed:
            return
        self._check(len(content) + len(previous or b""))
        key = attempt["attempt_id"]
        attempt["previous"] = None
        if not previous:
            attempt.pop("previous_ms", None)
        for label, data in (("primary", content), ("previous", previous)):
            if data:
                try:
                    attempt[label + "_size"] = _jpeg_size(data)
                except ValueError as error:  # the recording goes on without this picture
                    attempt["left_out"] = str(error)
                    continue
                attempt[label] = f'{key}-{label}.jpg'
                _write(self.directory, attempt[label], data)
        attempt["timestamp"] = attempt["gate_started"]
        self._event("attempt", **attempt)
        self.attempts += 1


def record_result(options, result=None, failure=None):
    """Match only the originating scan, even if it completes after Stop."""
    key = (options or {}).get("field_attempt")
    if not key:
        return
    with _lock:
        session = _pending.pop(key, None)
    if session:
        fields = {k: getattr(result, k, None) for k in (
            "card_id", "name", "set_code", "rarity", "image_id", "variant_id", "auto_accept",
            "review_reason", "language", "edition", "first_edition", "overall_confidence")}
        proof = getattr(result, "catalog_evidence", None)
        if proof:
            fields["catalog_evidence"] = {k: proof[k] for k in (
                "code_source", "rarity_source", "lower_card_excluded", "distinct_placement", "inliers") if k in proof}
        finish = (getattr(result, "hybrid", None) or {}).get("finish")
        if finish:
            # Keep visual observations separate from the catalog result. A surface
            # without a code has no printing-specific shortlist until manual review.
            surface = finish.get("surface") or finish
            fields["finish"] = dict(card_id=finish.get("card_id"), set_code=finish.get("set_code"),
                                    signals=surface.get("signals", []), reason=surface.get("reason"),
                                    suggested=finish.get("suggested", []) if finish.get("set_code") else [])
        request = options.get("field_request")
        session._schedule(lambda: session._event("result", attempt_id=key, request_id=request, failure=failure, **fields))
