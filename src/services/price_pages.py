"""Loads the Cardmarket page of every printing that has a link, one after the other, when a person asks for it.

A printing with a price of the last :data:`FRESH_DAYS` days is left alone. If the site refuses programs, the job ends
and says so; nothing tries to get around that.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import date, timedelta
from typing import Any, Iterator, List, Tuple

from src.core.utils import generate_variant_id
from src.services import price_import, public_file
from src.services.jobs import JobKind, JobRun, jobs
from src.services.pricing_service import pricing_service
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)

KIND = "price_pages"
FRESH_DAYS = 5
PAUSE_SECONDS = (2.0, 4.0)
FAILURES_IN_A_ROW = 5

Page = Tuple[str, str, str]  # card id, variant id, address


def linked(cards: List[Any]) -> List[Page]:
    """In a fixed order, so that a run can go on after its last one."""
    found = []
    for card in cards:
        for one in card.card_sets or []:
            address = price_import.cardmarket_link(one.cardmarket_url)
            if address:
                variant = one.variant_id or generate_variant_id(card.id, one.set_code, one.set_rarity, one.image_id, one.set_name)
                found.append((str(card.id), variant, address))
    return sorted(found)


def _is_fresh(card_id: str, variant_id: str) -> bool:
    days = ((pricing_service.daily_pricing.get(card_id) or {}).get(variant_id) or {}).get("cardmarket") or {}
    return bool(days) and max(days) >= (date.today() - timedelta(days=FRESH_DAYS)).isoformat()


def _work(job: JobRun) -> Iterator[None]:
    pages = linked(asyncio.run(ygo_service.load_card_database("en")))
    job.total, failures = len(pages), 0
    left = [page for page in pages if job.position is None or list(page[:2]) > list(job.position)]
    job.done = len(pages) - len(left)
    for card_id, variant_id, address in left:
        asked = not _is_fresh(card_id, variant_id)
        if asked:
            try:
                page = asyncio.run(public_file.fetch(address))
                price_import.save_page(page.content, card_id, variant_id)
                job.counts["loaded"] += 1
                failures = 0
            except public_file.NotFetched as error:
                if error.refused:
                    raise RuntimeError(str(error)) from None
                problem = str(error)
            except price_import.Refused as error:
                problem = str(error)
            else:
                problem = ""
            if problem:
                logger.warning("The Cardmarket page of %s could not be used: %s", variant_id, problem)
                job.counts["failed"] += 1
                failures += 1
                if failures >= FAILURES_IN_A_ROW:
                    raise RuntimeError(f"{FAILURES_IN_A_ROW} pages in a row could not be used. {problem}")
        else:
            job.counts["fresh"] += 1
        job.done += 1
        job.position = [card_id, variant_id]
        yield
        if asked and job.done < job.total:
            time.sleep(random.uniform(*PAUSE_SECONDS))


jobs.register(JobKind(KIND, "Cardmarket pages", _work))
