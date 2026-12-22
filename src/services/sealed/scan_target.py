"""Which opened product the owner is scanning into, remembered for all their devices.

A small file next to the journal. It is a choice, not a record: losing it costs one tap. It
ends when the owner clears it, when the product is finished, or after twelve hours without
a card, so that a forgotten choice does not claim cards days later.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Optional

from src.core.file_locks import lock_for

logger = logging.getLogger(__name__)
KEEP_SECONDS = 12 * 3600
TOUCH_SECONDS = 300


class ScanTarget:
    def __init__(self, journal_path: str) -> None:
        self.path = os.path.join(os.path.dirname(journal_path), "scan_target.json")

    def _read(self) -> Optional[dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if time.time() - data["used_at"] < KEEP_SECONDS and data["opening_id"] else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("The remembered product to scan into cannot be read; it has to be chosen again")
            return None

    def get(self) -> Optional[str]:
        data = self._read()
        return data["opening_id"] if data else None

    def set(self, opening_id: Optional[str]) -> None:
        with lock_for(self.path):
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            partial = f"{self.path}.{os.getpid()}.tmp"
            with open(partial, "w", encoding="utf-8") as handle:
                json.dump({"opening_id": opening_id, "used_at": time.time()}, handle)
            os.replace(partial, self.path)

    def used(self) -> None:
        """A card was assigned: the session goes on."""
        data = self._read()
        if data and time.time() - data["used_at"] > TOUCH_SECONDS:
            try:
                self.set(data["opening_id"])
            except OSError as error:  # the card itself is saved; losing this costs one tap
                logger.warning("It is not noted that the product to scan into is still in use (%s)", type(error).__name__)
