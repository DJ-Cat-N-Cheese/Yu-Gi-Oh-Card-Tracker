"""What the start page shows besides the cards (``/api/v1/home``)."""

import asyncio
import logging
import time
from collections import Counter
from datetime import date
from typing import Any, Callable, Dict, List

from fastapi import Query

from src.api import common
from src.api.common import _io_bound, make_router
from src.api.models_home import AddedCopies, HomeMoney, HomeStatus, OwnChangesOpen, RunningOpening, ToClaim, WaitingImport
from src.services import scanning, updates
from src.services.catalog_overlay import OverlayDamaged, OverlayLost
from src.services.import_drafts import service as drafts
from src.services.money_entries import MoneyEntries
from src.services.purchases_service import purchases_service
from src.services.sealed import openings
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)
router = make_router("home")


def _scans_to_check() -> int:
    return scanning.scan_session.counts()["needs_review"]


def _openings() -> List[RunningOpening]:
    found = []
    for view in openings.opening_service.views(running=True):
        progress = view.result.progress
        found.append(RunningOpening(id=view.transaction.id, name=view.transaction.open.plan.get("product_name") or "",
                                    pack=progress.current_unit, packs_closed=progress.units_unopened))
    return found


def _imports() -> List[WaitingImport]:
    return [WaitingImport(id=draft.id, filename=draft.filename, kind=draft.kind, rows=draft.total_rows or len(draft.rows))
            for draft in drafts.import_draft_service.list() if draft.state != "committed"]


def _failed_updates() -> List[str]:
    return [source["title"] for source in updates.update_scheduler.status()["sources"] if source["on"] and source["last_error"]]


def _own_changes() -> OwnChangesOpen:
    overlay = ygo_service.overlay
    try:
        with overlay.lock():  # a decision is told to every page before it is written completely
            overlay.load()
    except OverlayLost as exc:
        return OwnChangesOpen(missing=exc.lost, damaged=False)
    except OverlayDamaged:
        return OwnChangesOpen(missing=0, damaged=True)
    return OwnChangesOpen(missing=0, damaged=False)


def _card_questions() -> Dict[str, int]:
    catalog = updates.catalog_updates
    found = Counter(question["kind"] for question in catalog.questions())
    found.update({group["topic"]: len(group["entries"]) for group in catalog.repair.status()["groups"] if not group["quiet"]})
    return dict(found)


def _to_claim() -> ToClaim:
    found = MoneyEntries(purchases_service).to_claim()
    return ToClaim(copies=found.copies, shops=found.shops, amounts={currency: cents / 100 for currency, cents in found.amounts.items()},
                   without_price=found.without_price)


def _money() -> HomeMoney:
    spent = purchases_service.spend_summary()
    return HomeMoney(orders=spent["orders"], total={currency: sums["total"] for currency, sums in spent["per_currency"].items()},
                     this_month=spent["per_month"].get(date.today().isoformat()[:7], {}))


PARTS: Dict[str, Callable[[], Any]] = {
    "scans_to_check": _scans_to_check, "openings": _openings, "imports": _imports, "failed_updates": _failed_updates,
    "own_changes": _own_changes, "card_questions": _card_questions, "to_claim": _to_claim, "money": _money,
}


@router.get("/home", response_model=HomeStatus)
async def home_status() -> HomeStatus:
    """What waits for a decision, and what was spent. One part that fails does not hide the others."""
    answers = await asyncio.gather(*(_io_bound(read) for read in PARTS.values()), return_exceptions=True)
    failed = [name for name, answer in zip(PARTS, answers) if isinstance(answer, Exception)]
    for name, answer in zip(PARTS, answers):
        if isinstance(answer, Exception):
            logger.error("Home: %s could not be read", name, exc_info=answer)
    return HomeStatus(**{name: None if name in failed else answer for name, answer in zip(PARTS, answers)}, failed=failed)


@router.get("/collections/{filename}/added", response_model=AddedCopies)
async def added_copies(filename: str, days: int = Query(7, ge=1, le=366)) -> AddedCopies:
    """The copies that came into a collection in the last days, scanned, imported or by hand."""
    name = common.safe_collection_filename(filename)
    return AddedCopies(days=days, added=await _io_bound(common.changelog_manager.added_since, name, time.time() - days * 86400))
