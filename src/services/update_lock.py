"""One updating process per data folder. A second app on the same folder waits instead of fetching twice.

The lock is a small file with its owner and a counter that the owner raises every few seconds. A process that
crashed stops counting: whoever has seen the same count for ``STALE`` seconds of its own time takes over. No
clocks are compared, so a computer that slept, or two machines with different clocks, cause no false alarm.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable, Optional

from src.services.offload import io_bound
from src.services.sources import write_atomic

logger = logging.getLogger(__name__)

BEAT = 20.0
STALE = 180.0


class UpdateLock:
    def __init__(self, path: Callable[[], str], clock: Callable[[], float] = time.monotonic, beat: float = BEAT):
        self._path, self._clock, self._beat = path, clock, beat
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._seen: Optional[tuple] = None  # content of another owner's lock, and since when it is unchanged

    @property
    def path(self) -> str:
        return self._path()

    @property
    def held_by_other(self) -> bool:
        try:
            content = self._read(self.path)
        except OSError:
            return False
        return content is not None and not self._mine(content)

    @staticmethod
    def _read(path: str) -> Optional[str]:
        try:
            with open(path, encoding="utf-8") as handle:
                return handle.read()
        except FileNotFoundError:
            return None

    def _mine(self, content: str) -> bool:
        try:
            return json.loads(content).get("owner") == self.owner
        except (ValueError, AttributeError):
            return False

    def _content(self, count: int) -> str:
        return json.dumps({"owner": self.owner, "count": count})

    def acquire(self) -> bool:
        path = self.path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if self._create(path):
            return True
        content = self._read(path)
        if content is None:
            return False  # released this moment; the next try gets it
        if self._seen is None or self._seen[0] != content:
            self._seen = (content, self._clock())
        if self._clock() - self._seen[1] < STALE:
            return False
        # Move the dead lock away, and make sure that it was still the dead one.
        aside = f"{path}.{uuid.uuid4().hex}"
        try:
            os.rename(path, aside)
        except OSError:
            return False
        if self._read(aside) != content:  # somebody else took over in between
            try:
                os.link(aside, path)
            except OSError:
                pass
            os.remove(aside)
            return False
        os.remove(aside)
        logger.warning("The updating process %s stopped without finishing; taking over", content)
        return self._create(path)

    def _create(self, path: str) -> bool:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return False
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(self._content(0))
        self._seen = None
        return True

    def _count(self, count: int) -> bool:
        """Show that the owner is alive. False when the lock belongs to somebody else now."""
        content = self._read(self.path)
        if content is None or not self._mine(content):
            return False
        write_atomic(self.path, self._content(count).encode("utf-8"))
        return True

    def release(self) -> None:
        content = self._read(self.path)
        if content is not None and self._mine(content):
            os.remove(self.path)

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[bool]:
        """``True`` inside the block if this process may update. The block is cancelled if the lock gets lost."""
        if not await io_bound(self.acquire):
            yield False
            return
        holder, lost = asyncio.current_task(), False

        async def beat() -> None:
            nonlocal lost
            count, last = 0, self._clock()
            while True:
                await asyncio.sleep(self._beat)
                count += 1
                try:
                    alive = await io_bound(self._count, count)
                    last = self._clock() if alive else last
                except OSError as exc:  # a full disk or a network folder that is away for a moment
                    logger.warning("Could not show that this app is updating: %s", exc)
                    alive = self._clock() - last < STALE / 2  # stop well before somebody else takes over
                if not alive:
                    lost = True
                    holder.cancel()
                    return

        beating = asyncio.get_running_loop().create_task(beat())
        try:
            yield True
        except asyncio.CancelledError:
            if lost:
                raise RuntimeError("Another process may have taken over the automatic updates") from None
            raise
        finally:
            beating.cancel()
            await asyncio.gather(beating, return_exceptions=True)
            try:
                await io_bound(self.release)
            except OSError as exc:
                logger.warning("Could not remove %s: %s", self.path, exc)
