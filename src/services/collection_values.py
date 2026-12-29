"""One total per collection and day: ``data/prices/collection_totals.json``.

Written after the daily prices. A past day is never calculated again: it shows what the collection held and was worth
on that day, with the rule that was used then. Days on which the app did not run are missing and stay missing. So
everything a screen may want to say about a day later has to be stored on that day; see :func:`total`.

    {"schema_version": 2, "collections": {"Main.json": {"2026-12-22": {...}}}, "closed": [
        {"name": "Old.json", "closed_at": "...", "days": {...}}]}        # money in cents, EUR

``closed``: totals of deleted collections. They never mix with a later collection of the same name.
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from datetime import date
from typing import Any, Callable, Container, Dict, List, Mapping, Optional

from src.core.audit import audit
from src.core.file_locks import lock_across_processes
from src.core.persistence import PersistenceManager
from src.services import price_rule
from src.services.market_values import OTHER_LANGUAGE, CardRef, PriceBook
from src.services.offload import Check, never
from src.services.shown_price import as_in_catalog
from src.services.sources import Unreadable, iso, now, read_original, write_json

logger = logging.getLogger(__name__)

EXACT = "exact"  # in ``kinds``: the value has no mark


def total(book: PriceBook, collection: Any, day: str, card: Callable[[int], Any] = lambda card_id: None) -> Dict[str, Any]:
    """Copies, value, range, and how the value came about. A copy without a price counts as unpriced, never as 0 euro.
    One with only a cheapest offer does too, and its offer stands apart; :func:`with_offers` puts them together.
    ``card``: the card in the catalog. Each copy counts as the printing of the catalog that it is, as in Money.

    ``kinds``: copies and value by mark (``market_values.MARKS``, or exact); a copy with two marks is in both.
    ``states``: copies and value by state (normal, medium, low, converted, offer_only, none); each copy once."""
    rows, borrowed, own = [], [], []  # ``borrowed``: the copy has another code than the printing that answers for it
    for held in collection.cards:
        known = card(held.card_id)
        for variant in held.variants:
            if variant.total_quantity > 0:
                written = CardRef(held.card_id, variant.set_code, variant.rarity, variant.image_id, variant.variant_id)
                ref = as_in_catalog(known, written)
                own.append(book.own_price(written, ref, day))
                rows.append((ref, variant.total_quantity))
                borrowed.append(ref.set_code.strip().upper() != variant.set_code.strip().upper())
    found: Dict[str, Any] = {name: 0 for name in ("copies", "value", "low", "high", "unpriced_copies", "unpriced_offers",
                                                  "uncertain_copies", "uncertain_value")}
    kinds: Dict[str, Dict[str, int]] = defaultdict(lambda: {"copies": 0, "value": 0})
    states: Dict[str, Dict[str, int]] = defaultdict(lambda: {"copies": 0, "value": 0})
    dates: List[str] = []
    rate = None

    def cents(price: float) -> int:
        return max(1, round(price * 100))

    for (_, copies), other_code, stated, value in zip(rows, borrowed, own, book.values([ref for ref, _ in rows], day)):
        value = stated or value
        price = value.price
        found["copies"] += copies
        states[price.state]["copies"] += copies
        if price.value is None:
            found["unpriced_copies"] += copies
            found["unpriced_offers"] += cents(price.lowest_offer) * copies if price.lowest_offer else 0
            continue
        amount = cents(price.value) * copies
        found["value"] += amount
        found["low"] += cents(price.low or price.value) * copies
        found["high"] += cents(price.high or price.value) * copies
        states[price.state]["value"] += amount
        marks = dict.fromkeys((*value.marks, OTHER_LANGUAGE) if other_code else value.marks)
        for kind in marks or (EXACT,):
            kinds[kind]["copies"] += copies
            kinds[kind]["value"] += amount
        if price.confidence == price_rule.LOW:
            found["uncertain_copies"] += copies
            found["uncertain_value"] += amount
        rate = rate or value.rate
        if value.price_date:
            dates.append(value.price_date)
    return {**found, "printings": len(rows), "kinds": dict(kinds), "states": dict(states), "price_date": max(dates, default=None),
            "oldest_price_date": min(dates, default=None), "usd_per_eur": rate, "rule_version": price_rule.RULE}


def open_versions(book: PriceBook, collection: Any, card: Callable[[int], Any]) -> List[Dict[str, Any]]:
    """The copies of today whose version at Cardmarket is not proven. They count with the cheapest one, and the upper end
    of the range of the whole collection is made of them, so it says less than which they are."""
    found = book.current()
    if not found:
        return []
    columns = found["printings"]
    unproven = {key for key, value, confirmed in zip(zip(columns["card_id"], columns["set_code"], columns["rarity"]), columns["value"], columns["confirmed"])
                if value is not None and not confirmed}
    copies: Dict[Any, Dict[str, Any]] = {}
    for held in collection.cards:
        known = card(held.card_id)
        for variant in held.variants:
            written = CardRef(held.card_id, variant.set_code, variant.rarity, variant.image_id, variant.variant_id)
            ref = as_in_catalog(known, written)
            if variant.total_quantity > 0 and ref.printing in unproven and not book.own_price(written, ref):
                line = copies.setdefault(ref.printing, {"card_id": held.card_id, "name": held.name, "set_code": ref.set_code, "rarity": ref.rarity, "copies": 0})
                line["copies"] += variant.total_quantity
    return sorted(copies.values(), key=lambda line: (line["name"], line["set_code"], line["rarity"]))


def with_offers(stored: Mapping[str, Any]) -> Dict[str, Any]:
    """A day as it is shown: a copy with only a cheapest offer counts with it, as an uncertain one, like in every list.

    The file keeps the offers apart. So this holds for the days before it was decided too, and no step comes into the chart."""
    offers, states = stored["unpriced_offers"], stored["states"]
    copies = states.get("offer_only", {"copies": 0})["copies"]
    return {**stored, **{name: stored[name] + offers for name in ("value", "low", "high", "uncertain_value")},
            "unpriced_copies": stored["unpriced_copies"] - copies, "uncertain_copies": stored["uncertain_copies"] + copies,
            "states": {**states, **({"offer_only": {"copies": copies, "value": offers}} if copies else {})}}


class CollectionTotals:
    def __init__(self, book: PriceBook, persistence: Callable[[], PersistenceManager], today: Callable[[], date] = date.today):
        self.book, self.persistence, self.today = book, persistence, today

    @property
    def path(self) -> str:
        return os.path.join(self.book.archive.directory, "collection_totals.json")

    def _document(self) -> Dict[str, Any]:
        """Raises ``Unreadable`` instead of answering with nothing: the next write would make that true."""
        return {"schema_version": 2, "currency": "EUR", "collections": {}, "closed": [], **(read_original(self.path) or {})}

    def _all(self) -> Dict[str, Dict[str, Dict[str, Any]]]:
        return self._document()["collections"]

    def close(self, name: str, change: Optional[str] = None) -> None:
        """The collection was deleted. Its totals stay, but no longer under its name."""
        with lock_across_processes(self.path):  # the values job may run in a child process
            document = self._document()
            if _close(document, name, change):
                write_json(self.path, document)

    def reopen(self, name: str, now: Optional[str] = None, change: Optional[str] = None) -> None:
        """A deleted collection was brought back, and its history with it. ``now``: its name from now on; ``change``:
        the deletion, for of the same name there can have been several."""
        with lock_across_processes(self.path):  # the values job may run in a child process
            document = self._document()
            all_closed = [one for one in reversed(document["closed"]) if one["name"] == name]
            closed = next((one for one in all_closed if change and one.get("change") == change), None) or next(
                (one for one in all_closed if not one.get("change")), None)
            if closed and (now or name) not in document["collections"]:
                document["closed"].remove(closed)
                document["collections"][now or name] = closed["days"]
                write_json(self.path, document)

    def rename(self, old: str, new: str) -> None:
        """The history follows a renamed collection. What is left under the new name belonged to another one."""
        with lock_across_processes(self.path):  # the values job may run in a child process
            document = self._document()
            stored = document["collections"]
            if old != new and old in stored:
                _close(document, new)
                stored[new] = stored.pop(old)
                write_json(self.path, document)

    def history(self, collection: str) -> Dict[str, Dict[str, Any]]:
        return self._all().get(collection) or {}

    def written_today(self) -> bool:
        day, stored = self.today().isoformat(), self._all()
        return all(day in stored.get(name, {}) for name in self.persistence().list_collections())

    def stamps(self) -> Dict[str, str]:
        """Changes with every change of a collection, so that the day's total can be brought up to date."""
        manager = self.persistence()
        return {name: str(self.book.changed_at(os.path.join(manager.data_dir, name))) for name in manager.list_collections()}

    def record(self, check: Check = never, card: Callable[[int], Any] = lambda card_id: None) -> Dict[str, Any]:
        """Write today's totals (again, if they are there: the last run of a day counts)."""
        day, manager, totals, failed = self.today().isoformat(), self.persistence(), {}, []
        self._all()  # raises before the work if the file cannot be read
        for name in manager.list_collections():
            check()
            try:
                totals[name] = total(self.book, manager.load_collection(name), day, card)
            except Unreadable:  # the stated links: without them every total would be wrong
                raise
            except Exception as exc:  # one unreadable collection must not cost the others their day
                logger.warning("No total for collection %s: %s", name, exc)
                failed.append(name)
        check()
        with lock_across_processes(self.path):  # the values job may run in a child process
            document, names = self._document(), set(manager.list_collections())
            stored = document["collections"]
            totals = {name: value for name, value in totals.items() if name in names}  # not deleted or renamed meanwhile
            before = {name: stored.get(name, {}).get(day) for name in totals}
            for name, value in totals.items():
                stored.setdefault(name, {})[day] = value
            if totals and before != totals:
                write_json(self.path, {**document, "schema_version": 2})
                audit.record("price", "collection_totals", "update", before={day: before}, after={day: totals},
                             summary=f"Recorded the value of {len(totals)} collection(s) on {day}")
        return {"day": day, "collections": len(totals), "failed": failed}


def _close(document: Dict[str, Any], name: str, change: Optional[str] = None) -> bool:
    days = document["collections"].pop(name, None)
    if days:
        document["closed"].append({"name": name, "closed_at": iso(now()), "days": days, **({"change": change} if change else {})})
    return days is not None


def close_missing(document: Dict[str, Any], names: Container[str]) -> None:
    """After a restore: the history of a collection that is not there any more must not go to a later one of its name."""
    for name in [name for name in document["collections"] if name not in names]:
        _close(document, name)


def join(here: Mapping[str, Any], other: Mapping[str, Any]) -> Dict[str, Any]:
    """``here`` with the days and closed histories that only ``other`` has; for restoring a backup."""
    collections = {name: dict(days) for name, days in (here.get("collections") or {}).items()}
    for name, days in (other.get("collections") or {}).items():
        collections[name] = {**days, **collections.get(name, {})}
    closed = list(here.get("closed") or [])
    closed += [entry for entry in other.get("closed") or [] if entry not in closed]
    return {**other, **here, "collections": collections, "closed": closed}
