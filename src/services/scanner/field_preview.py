"""Opt-in development preview. No HTTP routes and no collection dependencies."""
import base64
import io
import json
import os
from pathlib import Path
import stat
import threading
import time

MAX_SECONDS = 60 * 60


class FieldPreview:
    """One lease for the scanner process. A stale page cannot write or purge a new lease."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.latest = directory / "latest.json"
        self._lock = threading.Lock()
        self._owner = None
        self._deadline = 0.0
        self._fd = None
        self._expiry = None

    def enabled(self):
        if os.name != 'posix':
            return False
        try:
            info = self.directory.lstat()
        except OSError:
            return False
        return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o700)

    def _claim(self):
        """Hold an advisory lock across scanner processes, including during cleanup."""
        import fcntl

        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._purge(fd)
            return fd
        except BlockingIOError:
            os.close(fd)
            return None
        except Exception:
            os.close(fd)
            raise

    def _purge(self, fd):
        for name in (self.latest.name, '.pending'):
            try:
                os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass

    def prepare(self):
        """After a hard crash a frame may remain until the next scan page opens."""
        with self._lock:
            if not self.enabled():
                return False
            if self._owner is None:
                fd = self._claim()
                if fd is not None:
                    os.close(fd)
            return True

    def start(self, owner):
        with self._lock:
            if owner is None or not self.enabled():
                return False
            if self._owner is not None:
                if time.monotonic() < self._deadline:
                    return False
                self._release()
            self._fd = self._claim()
            if self._fd is None:
                return False
            self._owner = owner
            self._deadline = time.monotonic() + MAX_SECONDS
            self._expiry = threading.Timer(MAX_SECONDS, self.stop, args=(owner,))
            self._expiry.daemon = True
            self._expiry.start()
            return True

    def _release(self):
        self._expiry.cancel()
        self._owner = None
        try:
            self._purge(self._fd)
        finally:
            os.close(self._fd)
            self._fd = None

    def stop(self, owner):
        with self._lock:
            if owner is not None and self._owner is owner:
                self._release()

    def pause(self, owner):
        """Remove a stale frame while retaining the original, non-renewable lease."""
        with self._lock:
            if owner is None or self._owner is not owner:
                return False
            if time.monotonic() >= self._deadline or not self.enabled():
                self._release()
                return False
            self._purge(self._fd)
            return True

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
                if image.width > 1920 or image.height > 1080 or not raw.endswith(b'\xff\xd9'):
                    return False
                image.load()
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            return False

        with self._lock:
            if self._owner is not owner or not self.enabled():
                return False
            if time.monotonic() >= self._deadline:
                self._release()
                return False
            fd = os.open('.pending', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=self._fd)
            try:
                with os.fdopen(fd, 'w') as f:
                    json.dump(dict(jpeg=jpeg, rotation=rotation, captured_at=time.time()), f)
                os.replace('.pending', self.latest.name, src_dir_fd=self._fd, dst_dir_fd=self._fd)
            except OSError:
                self._release()
                raise
            return True


preview = FieldPreview(Path.home() / '.openyugi-field-preview')
