"""Loads the Cardmarket page of every printing that has a link, one after the other, when a person asks for it.

A printing with a price of the last :data:`FRESH_DAYS` days is left alone. If the site refuses programs, the job ends
and says so; nothing tries to get around that. The next run then goes on after the last page tried. A page that is gone
or has no price is named, and the job goes on.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from datetime import date, timedelta
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from src.core.utils import generate_variant_id
from src.services import price_import, public_file
from src.services.jobs import JobKind, JobRun, jobs
from src.services.pricing_service import pricing_service
from src.services.sources import write_json
from src.services.ygo_api import ygo_service

KIND = "price_pages"
FRESH_DAYS = 5
PAUSE_SECONDS = (2.0, 4.0)
MAX_FAILED = 200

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


def _path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(pricing_service.history.path)), "cardmarket_pages.json")


def report() -> Dict[str, Any]:
    """Of the last run: ``last``, the page it tried last if it did not come to the end, and ``failed`` with the reasons."""
    try:
        with open(_path(), encoding="utf-8") as file:
            kept = json.load(file)
        return {"last": kept["last"], "failed": list(kept["failed"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"last": None, "failed": []}


def _keep(last: Optional[Sequence[str]], failed: List[Dict[str, str]]) -> None:
    os.makedirs(os.path.dirname(_path()), exist_ok=True)
    write_json(_path(), {"last": last, "failed": failed})


def _work(job: JobRun) -> Iterator[None]:
    cards = asyncio.run(ygo_service.load_card_database("en"))
    pages, kept = linked(cards), report()
    if job.position is None:  # a new run, not one that goes on after a restart: it begins after the last page tried
        job.position, kept["failed"] = {"after": kept["last"], "done": 0}, []
    after = job.position["after"]
    first = next((at for at, page in enumerate(pages) if after is None or list(page[:2]) > list(after)), 0)
    pages = pages[first:] + pages[:first]
    job.total, job.done = len(pages), min(job.position["done"], len(pages))
    for card_id, variant_id, address in pages[job.done:]:
        asked = not _is_fresh(card_id, variant_id)
        if asked:
            problem = None
            try:
                price_import.save_page(asyncio.run(public_file.fetch(address)).content, card_id, variant_id)
                job.counts["loaded"] += 1
            except public_file.NotFetched as error:
                if error.refused:
                    _keep([card_id, variant_id], kept["failed"])
                    raise RuntimeError(str(error)) from None
                problem = str(error)
            except price_import.Refused as error:
                problem = str(error)
            if problem:  # a link that is dead says nothing about the next one
                job.counts["failed"] += 1
                if len(kept["failed"]) < MAX_FAILED:
                    kept["failed"].append({**_names(cards, card_id, variant_id), "reason": problem})
        else:
            job.counts["fresh"] += 1
        job.done += 1
        job.position = {"after": after, "done": job.done}
        _keep([card_id, variant_id] if job.done < job.total else None, kept["failed"])
        yield
        if asked and job.done < job.total:
            time.sleep(random.uniform(*PAUSE_SECONDS))


def _names(cards: List[Any], card_id: str, variant_id: str) -> Dict[str, str]:
    card = next((card for card in cards if str(card.id) == card_id), None)
    one = next((one for one in (card.card_sets or [] if card else []) if one.variant_id == variant_id), None)
    return {"name": card.name if card else card_id, "set_code": one.set_code if one else "", "rarity": (one.set_rarity or "") if one else ""}


jobs.register(JobKind(KIND, "Cardmarket pages", _work))
