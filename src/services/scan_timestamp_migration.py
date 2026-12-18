"""One-time move of scanner timestamps out of ``purchase_date`` (#573 R1-06).

Before #573 the Scan page stored ``datetime.now().isoformat()`` in
``CollectionEntry.purchase_date``. Only values in exactly that shape
(``YYYY-MM-DDTHH:MM:SS.ffffff``, no time zone) are provably scanner-written; they
move to ``scanned_at``. Other date-times are left alone and listed in the log.
Idempotent (a moved value is no longer in ``purchase_date``) and audited.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

from src.core.audit import audit

logger = logging.getLogger(__name__)

SCANNER_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}$")


def migrate_collection(collection: Any) -> Dict[str, Any]:
    """Move scanner timestamps in place. Returns ``{"moved": n, "left": [values]}``."""
    moved, left = 0, []
    for card in collection.cards:
        for variant in card.variants:
            for entry in variant.entries:
                value = entry.purchase_date
                if not value or "T" not in value:
                    continue
                if SCANNER_TIMESTAMP.match(value):
                    if not entry.scanned_at or entry.scanned_at < value:
                        entry.scanned_at = value
                    entry.purchase_date = None
                    moved += 1
                else:
                    left.append(f"{card.card_id}/{variant.variant_id}: {value}")
    return {"moved": moved, "left": left}


def migrate_all(persistence: Any) -> Dict[str, Dict[str, Any]]:
    report: Dict[str, Dict[str, Any]] = {}
    for filename in persistence.list_collections():
        try:
            with persistence.collection_lock(filename):
                collection = persistence.load_collection(filename)
                result = migrate_collection(collection)
                if result["moved"]:
                    with audit.batch("Move scanner timestamps from purchase date to scan time", source="system"):
                        persistence.save_collection(collection, filename)
        except Exception as exc:  # never block startup
            logger.warning("Scanner timestamp migration skipped %s: %s", filename, exc)
            continue
        if result["moved"] or result["left"]:
            report[filename] = result
            if result["left"]:
                logger.info("Left %d date-time purchase date(s) in %s that are not scanner timestamps: %s",
                            len(result["left"]), filename, result["left"][:20])
    return report
