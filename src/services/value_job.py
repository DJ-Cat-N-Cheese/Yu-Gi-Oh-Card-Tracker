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
        refs += [CardRef(card.card_id, v.set_code, v.rarity, v.image_id, v.variant_id) for card in collection.cards for v in card.variants]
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
            return (not self._built(self.signature()) or not self.totals.written_today()
                    or self._state().get("collections") != self.totals.stamps())
        except Unreadable:
            return True  # the run fails with the reason, which the status then shows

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
        signature, stamps = await io_bound(self.signature), await io_bound(self.totals.stamps)
        result: Dict[str, Any] = {}
        if not await io_bound(self._built, signature):
            progress("values of all cards")
            cards = await self.catalog().load_card_database("en")
            owned = await stoppable(collection_refs, self.totals.persistence())
            names = await io_bound(self.catalog().source_set_names)
            sets = await self._sets()
            result = await stoppable(partial(self.book.build, registry=sets), cards, signature, owned, names)
        progress("value of the collections")
        await self.catalog().load_card_database("en")  # to know which printing each copy is
        totals = await stoppable(partial(self.totals.record, card=self.catalog().get_card))
        # Last: after a stop anywhere before this, the next start does it all again.
        await io_bound(write_json, self.state_path, {"signature": signature, "collections": stamps})
        return {**result, "totals": totals}

    def jobs(self) -> List[Job]:
        return [Job("values", "Values of cards and collections", None, timedelta(days=1), self.run, self.due)]
