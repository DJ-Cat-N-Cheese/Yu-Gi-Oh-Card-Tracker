"""Private JPEG evidence adjacent to one review queue, never a public media route."""

from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import re
import stat
import tempfile

MAX_FRAME_BYTES = 1024 * 1024


def _valid_jpeg(data: bytes) -> bool:
    if not data or len(data) > MAX_FRAME_BYTES or not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        return False
    from PIL import Image
    try:
        with Image.open(BytesIO(data), formats=["JPEG"]) as image:
            if max(image.size) > 1920:
                return False
            image.load()
        return True
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


class ReviewFrames:
    """Only trusted queue configuration determines the folder. Never use stored paths."""

    def __init__(self, storage_path):
        self.directory = Path(os.path.abspath(storage_path) + ".frames")

    def _path(self, item_id: str, *, create=False) -> Path:
        if not re.fullmatch(r"[a-f0-9]{12}", item_id):
            raise ValueError("Invalid review ID")
        directory = self.directory
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_reparse_tag", 0):
            raise PermissionError("Unsafe review directory")
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise PermissionError("Review directory must be private")
        return directory / (item_id + ".jpg")

    def write(self, item_id: str, data: bytes) -> None:
        if not _valid_jpeg(data):
            raise ValueError("Invalid review frame")
        target = self._path(item_id, create=True)
        fd, tmp = tempfile.mkstemp(dir=self.directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # Publish atomically and never replace evidence for a reused ID.
            os.link(tmp, target)
        finally:
            os.unlink(tmp)

    def read(self, item_id: str) -> bytes | None:
        try:
            path = self._path(item_id)
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode) or getattr(before, "st_reparse_tag", 0):
                return None
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(path, flags), "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not os.path.samestat(before, info) or info.st_nlink != 1
                        or info.st_size > MAX_FRAME_BYTES or (os.name == "posix"
                        and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
                    return None
                data = stream.read(MAX_FRAME_BYTES + 1)
            return data if _valid_jpeg(data) else None
        except (OSError, ValueError):
            return None

    def delete(self, item_id: str) -> bool:
        try:
            path = self._path(item_id)
            if not stat.S_ISREG(path.lstat().st_mode):
                raise PermissionError("Unsafe review frame")
            path.unlink()
            return True
        except FileNotFoundError:
            return False
