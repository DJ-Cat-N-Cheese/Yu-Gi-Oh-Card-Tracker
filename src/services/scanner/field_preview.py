"""Opt-in development preview. No HTTP routes and no collection dependencies."""
import base64
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time

MAX_SECONDS = 600


class FieldPreview:
    """One lease for the scanner process. A stale page cannot write or purge a new lease."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.latest = directory / "latest.json"
        self._lock = threading.Lock()
        self._owner = None
        self._deadline = 0.0

    def enabled(self):
        if os.name != 'posix':
            return False
        try:
            info = self.directory.lstat()
        except OSError:
            return False
        return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o700)

    def start(self, owner):
        with self._lock:
            if owner is None or not self.enabled():
                return False
            if self._owner is not None and time.monotonic() < self._deadline:
                return False
            self.latest.unlink(missing_ok=True)
            self._owner = owner
            self._deadline = time.monotonic() + MAX_SECONDS
            return True

    def stop(self, owner):
        with self._lock:
            if owner is not None and self._owner is owner:
                self._owner = None
                if self.enabled():
                    self.latest.unlink(missing_ok=True)

    def save(self, owner, url, rotation):
        from PIL import Image

        prefix = 'data:image/jpeg;base64,'
        if (owner is None or not isinstance(url, str) or len(url) > 940000
                or not url.startswith(prefix) or rotation not in (0, 90, 180, 270)):
            return False
        jpeg = url[len(prefix):]
        try:
            raw = base64.b64decode(jpeg, validate=True)
            with Image.open(io.BytesIO(raw), formats=['JPEG']) as image:
                if image.width > 1280 or image.height > 720 or not raw.endswith(b'\xff\xd9'):
                    return False
                image.load()
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            return False

        with self._lock:
            if self._owner is not owner or not self.enabled():
                return False
            if time.monotonic() >= self._deadline:
                self._owner = None
                self.latest.unlink(missing_ok=True)
                return False
            with tempfile.NamedTemporaryFile('w', dir=self.directory, delete=False) as f:
                try:
                    json.dump(dict(jpeg=jpeg, rotation=rotation, captured_at=time.time()), f)
                    f.close()
                    os.replace(f.name, self.latest)
                finally:
                    Path(f.name).unlink(missing_ok=True)
            return True


preview = FieldPreview(Path.home() / '.openyugi-field-preview')
