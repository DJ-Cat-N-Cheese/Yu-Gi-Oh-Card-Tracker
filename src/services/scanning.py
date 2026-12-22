"""The scan session, its questions and its saving, connected to the services of this installation."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any, Dict

from src.core import config_manager
from src.core import persistence as storage
from src.core.persistence import persistence
from src.services.review_desk import ReviewDesk
from src.services.review_queue import ReviewQueueService
from src.services.scan_core import ScanCore
from src.services.scan_saving import ScanSaver
from src.services.scan_session import ScanSession
from src.services.ygo_api import ygo_service


# Set to True in the change that removes the older scan and review pages. Before that the same card would
# wait on both pages and could be saved from both.
OLDER_PAGES_ARE_GONE = False


@lru_cache(maxsize=1)
def _older_queue() -> ReviewQueueService:
    """Read for its open questions and their evidence. Its file stays as it is."""
    return ReviewQueueService(os.path.join(storage.DATA_DIR, "review_queue.json"), auto_save=False)


def _older_choices() -> Dict[str, Any]:
    config = config_manager.load_config()
    return {**persistence.load_ui_state(), "rotation": config.get("rotation"), "save_warped_scan": config.get("save_warped_scan")}


scan_session = ScanSession(os.path.join(storage.DATA_DIR, "scans"), os.path.join(storage.DATA_DIR, "scan_frames"), core=ScanCore(ygo_service),
                           old_queue=_older_queue, old_settings=_older_choices, take_over=OLDER_PAGES_ARE_GONE)
review_desk = ReviewDesk(scan_session, lambda: dict(ygo_service._cards_cache), _older_queue)
scan_saver = ScanSaver(scan_session, raw_folder=os.path.join(storage.DATA_DIR, "scans", "raw_images"))
scan_saver.operations()  # registers the session, so that a save cut off by a crash can be finished at the next start
