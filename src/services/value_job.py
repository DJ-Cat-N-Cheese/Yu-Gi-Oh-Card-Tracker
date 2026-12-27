"""The job after the downloads: today's values for the whole catalog and the total of every collection.

It asks nobody and starts when a price file, a product list, a recorded price, a collection or the catalog changed, and
once on every new day.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Callable, Dict, List, Optional

from src.services import catalog_sets
from src.services.collection_values import CollectionTotals
from src.services.market_values import CardRef, PriceBook
from src.services.offload import Check, io_bound, never, stoppable
from src.services.sources import Unreadable, read_json, write_json
from src.services.update_scheduler import Job

logger = logging.getLogger(__name__)

PAUSE = timedelta(hours=1)  # an evening of catalog edits must not start it every minute


def collection_refs(persistence: Any, check: Check = never) -> List[CardRef]:
    refs = []
    for name in persistence.list_collections():
        check()
        try:
            collection = persistence.load_collection(name)
        except Exception as exc:  # reported by the totals
            logger.warning("Collection %s cannot be read: %s", name, exc)
            continue
        refs += [CardRef(card.card_id, v.set_code, v.rarity) for card in collection.cards for v in card.variants]
    return refs


class ValueJob:
    def __init__(self, book: PriceBook, totals: CollectionTotals, catalog: Callable[[], Any]):
        """``catalog``: gives the catalog service, asked late because loading it takes time."""
        self.book, self.totals, self.catalog = book, totals, catalog

    @property
    def state_path(self) -> str:
        return os.path.join(self.book.archive.directory, "values_state.json")

    def signature(self) -> str:
        service = self.catalog()
        db = service._get_db_file("en")
        sets = os.path.join(os.path.dirname(db), catalog_sets.FILENAME)
        return self.book.signature([self.book.changed_at(p) for p in (db, service.overlay.path, sets)])

    def due(self, moment: datetime, last: Optional[datetime]) -> bool:
        if last and moment - last < PAUSE:
            return False
        if not self.book.archive.collected("cardmarket") and not self.book.archive.collected("tcgplayer"):
            return False  # nothing collected yet
        lists = (self.book.sources.document_path(name) for name in ("cardmarket_singles", "tcgplayer_products"))
        if not any(map(os.path.exists, (self.book.links_path, self.book.old_links_path))) and not any(map(os.path.exists, lists)):
            return False  # a restored backup: until a product list is there, every total of the day would be 0
        try:
            return (not self._built(self.signature()) or not self._written_today()
                    or self._state().get("collections") != self._stamps())
        except Unreadable:
            return True  # the run fails with the reason, which the status then shows

    # Multi-user: the totals of every account, each in its own context (users.each_account).
    def _written_today(self) -> bool:
        from src.services.users import each_account

        return all(self.totals.written_today() for _ in each_account())

    def _stamps(self) -> Dict[str, Any]:
        from src.services.users import each_account

        from src.core import user_scope

        # The taken-over account under one name, whether the account list exists yet or not.
        return {("owner" if user_id in (None, user_scope.owner_id()) else str(user_id)): self.totals.stamps() for user_id in each_account()}

    def _owned(self) -> List[Any]:
        """The printings owned in any account: values are market data, the same for everybody."""
        from src.services.users import each_account

        found: List[Any] = []
        for _ in each_account():
            found.extend(collection_refs(self.totals.persistence()))
        return found

    def _record_all(self, check: Any = None) -> Dict[str, Any]:
        """The day's totals of every account, told as one: day, collections, and those that failed (another account's
        named by its id, never its collection names mixed with the own)."""
        from src.core import user_scope
        from src.services.users import each_account

        day, collections, failed, accounts = None, 0, [], 0
        for user_id in each_account():
            done = self.totals.record(check) if check else self.totals.record()
            day, collections, accounts = done["day"], collections + done["collections"], accounts + 1
            own = user_id in (None, user_scope.owner_id())
            failed.extend(done["failed"] if own else [f"{user_id}/{name}" for name in done["failed"]])
        return {"day": day, "collections": collections, "failed": failed, "accounts": accounts}

    def _state(self) -> Dict[str, Any]:
        return read_json(self.state_path) or {}

    def _built(self, signature: str) -> bool:
        return (self._state().get("signature") == signature
                and os.path.exists(self.book.current_path) and os.path.exists(self.book.links_path))

    async def _sets(self) -> List[Dict[str, Any]]:
        try:
            return await self.catalog().get_all_sets_info()
        except Exception as exc:  # the values do not need them, and what is known of the products stays
            logger.warning("The list of sets cannot be read: %s", exc)
            return []

    async def run(self, progress: Callable[[str], None] = lambda _: None) -> Dict[str, Any]:
        signature, stamps = await io_bound(self.signature), await io_bound(self._stamps)
        result: Dict[str, Any] = {}
        if not await io_bound(self._built, signature):
            progress("values of all cards")
            cards = await self.catalog().load_card_database("en")
            owned = await io_bound(self._owned)
            names = await io_bound(self.catalog().source_set_names)
            sets = await self._sets()
            result = await stoppable(partial(self.book.build, registry=sets), cards, signature, owned, names)
        progress("value of the collections")
        totals = await stoppable(self._record_all)
        # Last: after a stop anywhere before this, the next start does it all again.
        await io_bound(write_json, self.state_path, {"signature": signature, "collections": stamps})
        return {**result, "totals": totals}

    def jobs(self) -> List[Job]:
        return [Job("values", "Values of cards and collections", None, timedelta(days=1), self.run, self.due)]
