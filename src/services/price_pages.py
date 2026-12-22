"""Loads the Cardmarket page of every printing that has a link, one after the other, when a person asks for it.

A printing with a price of the last :data:`FRESH_DAYS` days is left alone. If the site refuses programs, the job ends
and says so; nothing tries to get around that. The next run then goes on after the last page tried. A page that is gone
or has no price does not end it. What became of each page is kept until the next run.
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
MAX_NAMED = 200  # of each result
RESULTS = ("failed", "loaded", "fresh")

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


def _last_price(card_id: str, variant_id: str) -> Optional[str]:
    """The day of the last price, if it is still fresh."""
    variant_id = pricing_service.history.printing(card_id, variant_id)
    days = ((pricing_service.daily_pricing.get(card_id) or {}).get(variant_id) or {}).get("cardmarket") or {}
    last = max(days, default="")
    return last if last >= (date.today() - timedelta(days=FRESH_DAYS)).isoformat() else None


def _path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(pricing_service.history.path)), "cardmarket_pages.json")


def report() -> Dict[str, Any]:
    """Of the last run: ``last``, the page it tried last if it did not come to the end, and for each of :data:`RESULTS`
    how many pages (``count``) and the first of them by name with the reason (``pages``)."""
    try:
        with open(_path(), encoding="utf-8") as file:
            kept = json.load(file)
        return {"last": kept["last"], **{result: {"count": int(kept[result]["count"]), "pages": list(kept[result]["pages"])} for result in RESULTS}}
    except (OSError, ValueError, KeyError, TypeError):
        return {"last": None, **_nothing()}


def _nothing() -> Dict[str, Any]:
    return {result: {"count": 0, "pages": []} for result in RESULTS}


def _keep(last: Optional[Sequence[str]], kept: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(_path()), exist_ok=True)
    write_json(_path(), {**kept, "last": last})


def _work(job: JobRun) -> Iterator[None]:
    cards = asyncio.run(ygo_service.load_card_database("en"))
    pages, kept = linked(cards), report()
    if job.position is None:  # a new run, not one that goes on after a restart: it begins after the last page tried
        job.position = {"after": kept["last"], "done": 0}
        kept.update(_nothing())
    after = job.position["after"]
    first = next((at for at, page in enumerate(pages) if after is None or list(page[:2]) > list(after)), 0)
    pages = pages[first:] + pages[:first]
    job.total, job.done = len(pages), min(job.position["done"], len(pages))
    by_id = {str(card.id): card for card in cards}

    def say(page: Page, result: str, reason: str) -> None:
        job.counts[result] += 1
        kept[result]["count"] += 1
        if len(kept[result]["pages"]) < MAX_NAMED:
            kept[result]["pages"].append({**_names(by_id.get(page[0]), page[0], page[1]), "reason": reason})

    for page in pages[job.done:]:
        card_id, variant_id, address = page
        day = _last_price(card_id, variant_id)
        asked = day is None
        if day is not None:
            say(page, "fresh", f"Last price {day}")
        else:
            try:
                new = price_import.save_page(asyncio.run(public_file.fetch(address)).content, card_id, variant_id)
                say(page, "loaded", f"{new} new {'price' if new == 1 else 'prices'}" if new else "Nothing new")
            except public_file.NotFetched as error:
                say(page, "failed", str(error))  # a link that is dead says nothing about the next one
                if error.refused:
                    _keep([card_id, variant_id], kept)
                    raise RuntimeError(str(error)) from None
            except price_import.Refused as error:
                say(page, "failed", str(error))
        job.done += 1
        job.position = {"after": after, "done": job.done}
        if asked or job.done == job.total or job.done % 100 == 0:  # those that are fresh follow each other fast
            _keep([card_id, variant_id] if job.done < job.total else None, kept)
        yield
        if asked and job.done < job.total:
            time.sleep(random.uniform(*PAUSE_SECONDS))


def _names(card: Any, card_id: str, variant_id: str) -> Dict[str, str]:
    one = next((one for one in (card.card_sets or [] if card else []) if one.variant_id == variant_id), None)
    return {"name": card.name if card else card_id, "set_code": one.set_code if one else "", "rarity": (one.set_rarity or "") if one else ""}


jobs.register(JobKind(KIND, "Cardmarket pages", _work))
