"""What somebody changes in the card database by hand, and the way back of each change.

A change lives in the overlay (``catalog_overlay``), so what its entries were before is all that an undo needs.
``edits.json`` in the catalog store keeps the last changes. An undo takes back a change completely or not at all: if one
of its cards was changed again, or copies of a printing it added are in a collection, it is refused with the reason.
"""

from __future__ import annotations

import copy
import logging
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Set, Tuple, TypeVar

from src.core.file_locks import lock_for
from src.services import catalog_overlay
from src.services.catalog_base import json_items
from src.services.catalog_overlay import EDITABLE_VARIANT_FIELDS, _set_field
from src.services.offload import io_bound
from src.services.printing_follow import PrintingFollow
from src.services.printing_moves import Move
from src.services.sources import iso, now, read_original, write_json

logger = logging.getLogger(__name__)
T = TypeVar("T")
KEEP = 50
Entries = Dict[str, Optional[Dict[str, Any]]]


class EditRefused(ValueError):
    """The change cannot be taken back; nothing was changed."""


class AlreadyUndone(EditRefused):
    pass


def _prefixes(rules: List[Mapping[str, Any]]) -> Set[str]:
    return {str(rule[name]) for rule in rules for name in ("old", "new", "prefix") if rule.get(name)}


def _of_sets(cards: Mapping[str, Any], prefixes: Set[str]) -> Set[str]:
    """Cards whose own entries name a printing of these sets."""
    def codes(entry: Mapping[str, Any]) -> Set[str]:
        ops = (entry.get("variants") or {}).values()
        return {str(part.get("set_code") or "").split("-", 1)[0] for op in ops for part in (op.get("data") or {}, op.get("match") or {})}

    return {cid for cid, entry in cards.items() if codes(entry) & prefixes}


def _added(entry: Optional[Mapping[str, Any]]) -> Set[str]:
    return {vid for vid, op in ((entry or {}).get("variants") or {}).items() if op.get("op") == "add"}


class CatalogEdits:
    def __init__(self, updates: Any) -> None:
        self.updates = updates

    @property
    def service(self) -> Any:
        return self.updates.service

    @property
    def path(self) -> str:
        return self.updates.store.path("edits")

    def _records(self) -> List[Dict[str, Any]]:
        return read_original(self.path, list) or []

    async def change(self, language: str, summary: str, work: Callable[[], Awaitable[T]]) -> Tuple[T, Optional[str]]:
        """Do ``work`` and note how to take it back. The name of the change is None if nothing changed."""
        service = self.service
        await self.updates.answers.resume()
        async with service._catalog_write(language):
            cards = await service.load_card_database(language)  # may still write to the overlay itself
            named = _names(cards)
            before = copy.deepcopy(await io_bound(service.overlay.language, language))
            try:
                result = await work()
            finally:  # also what was done before an error can be taken back
                try:
                    record = await io_bound(self._note, language, summary, before)
                except OSError as exc:  # the change itself is saved
                    logger.error("A change of the card database cannot be undone, because it could not be noted: %s", exc)
                    record = None
                await self._followed(language, named, record or uuid.uuid4().hex)
        return result, record

    def _note(self, language: str, summary: str, before: Mapping[str, Any]) -> Optional[str]:
        after = self.service.overlay.language(language)
        old, new = before.get("cards") or {}, after.get("cards") or {}
        rules_before, rules_after = before.get("set_rules") or [], after.get("set_rules") or []
        touched = {cid for cid in set(old) | set(new) if old.get(cid) != new.get(cid)}
        if rules_before != rules_after:
            touched |= _of_sets(new, _prefixes(rules_after[len(rules_before):]))
        elif not touched:
            return None
        record = {"id": f"ce-{uuid.uuid4().hex}", "at": iso(now()), "language": language, "summary": summary, "undone": None,
                  "rules": None if rules_before == rules_after else [rules_before, rules_after],
                  "before": {cid: old.get(cid) for cid in sorted(touched)}, "after": {cid: new.get(cid) for cid in sorted(touched)}}
        with lock_for(self.path):
            write_json(self.path, [*self._records(), copy.deepcopy(record)][-KEEP:])
        return record["id"]

    async def _followed(self, language: str, before: Mapping[Tuple[int, str], Tuple[str, str, Optional[int]]], name: str) -> None:
        """Copies, waiting scans and the other records take the set code and rarity that a printing has now (#687)."""
        cards = await self.service.load_card_database(language)
        after = _names(cards)
        moves = [Move(key[0], key[1], key[1], now_[0], now_[1], was[0], was[1], old_image=was[2], new_image=now_[2])
                 for key, was in before.items() if (now_ := after.get(key)) and now_[:2] != was[:2]]
        if not moves:
            return
        moved = {(move.card_id, move.old_id) for move in moves}
        kept = [variant_id for card_id, variant_id in after if (card_id, variant_id) not in moved]
        try:
            await io_bound(PrintingFollow(self.updates.repair).apply, moves, kept, name)
        except Exception:  # noqa: BLE001 - the change of the card database is saved; the copies still belong to their printings
            logger.exception("The copies did not follow a correction in the card catalog")

    async def undo(self, edit_id: str) -> Dict[str, Any]:
        record = await io_bound(self._find, edit_id)
        service, language = self.service, record["language"]
        async with service._catalog_write(language):
            record = await io_bound(self._find, edit_id)
            if record["undone"]:
                raise AlreadyUndone("This change is taken back already")
            await service.load_card_database(language)
            named = _names(await service.load_card_database(language))
            if await io_bound(self._check, record):
                await io_bound(lambda: service.overlay.update(language, lambda doc: self._restore(doc, record),
                                                              summary=f"Undo: {record['summary']}"))
                cards = await service._reload_view(language)
                self._own_printings_as_noted(cards, record)
                await service.save_card_database(cards, language)
                if record["rules"]:
                    await io_bound(service._refresh_set_views)
                await self._followed(language, named, f"{edit_id}-undo")
            await io_bound(self._mark, edit_id)
        return {"id": edit_id, "summary": record["summary"]}

    @staticmethod
    def _own_printings_as_noted(cards: List[Any], record: Mapping[str, Any]) -> None:
        """Older versions also wrote own printings into the base file, whose copy would show the undone change."""
        for card in cards:
            ops = (record["before"].get(str(card.id)) or {}).get("variants") or {}
            for printing in card.card_sets:
                op = ops.get(printing.variant_id) or {}
                if op.get("op") == "add":
                    for key in EDITABLE_VARIANT_FIELDS:
                        if key in op["data"]:
                            _set_field(printing, key, op["data"][key])

    def _find(self, edit_id: str) -> Dict[str, Any]:
        found = next((r for r in self._records() if r["id"] == edit_id), None)
        if found is None:
            raise LookupError("This change is not known any more")
        return found

    def _mark(self, edit_id: str) -> None:
        with lock_for(self.path):
            write_json(self.path, [{**r, "undone": iso(now())} if r["id"] == edit_id else r for r in self._records()])

    def _check(self, record: Mapping[str, Any]) -> bool:
        """Whether something is left to do: not if a stop of the app came between the undo and its note."""
        service = self.service
        doc = service.overlay.language(record["language"])
        cards, rules = doc.get("cards") or {}, doc.get("set_rules") or []
        before, after = record["before"], record["after"]

        def is_as(entries: Entries, which: int) -> bool:
            return all(cards.get(cid) == entry for cid, entry in entries.items()) and (not record["rules"] or rules == record["rules"][which])

        if is_as(before, 0):
            return False
        since = {cid for cid, entry in after.items() if cards.get(cid) != entry}
        if record["rules"]:
            if rules != record["rules"][1]:
                raise EditRefused("a set was changed since; undo that first")
            since |= _of_sets(cards, _prefixes(rules[len(record["rules"][0]):])) - set(after)
        if since:
            raise EditRefused(f"{self._name(min(since, key=int), record['language'])} was changed since; undo that first")
        gone = [(int(cid), {"variant_id": vid, **(entry["variants"][vid].get("data") or {})})
                for cid, entry in after.items() for vid in _added(entry) - _added(before[cid])]
        owned = self.updates.printings_in_collections() if gone else None
        if owned and any(owned.loses(cid, printing, *self._others(cid, {p["variant_id"] for _, p in gone}, record["language"])) for cid, printing in gone):
            raise EditRefused("a collection has copies of a printing that this change added")
        return True

    def _others(self, card_id: int, gone: Set[str], language: str) -> Tuple[List[Dict[str, Any]], Optional[int]]:
        """The printings of a card that stay, and its first artwork."""
        card = self.service.get_card_index(language).get(card_id)
        if card is None:
            return [], None
        return ([{"variant_id": s.variant_id, "set_code": s.set_code, "set_rarity": s.set_rarity} for s in card.card_sets if s.variant_id not in gone],
                card.card_images[0].id if card.card_images else None)

    def _name(self, cid: str, language: str) -> str:
        card = self.service.get_card_index(language).get(int(cid))
        return card.name if card else f"Card {cid}"

    @staticmethod
    def _restore(doc: Dict[str, Any], record: Mapping[str, Any]) -> None:
        cards = doc.setdefault("cards", {})
        for cid, entry in record["before"].items():
            if entry is None:
                cards.pop(cid, None)
            else:
                cards[cid] = copy.deepcopy(entry)
        if record["rules"]:
            doc["set_rules"] = copy.deepcopy(record["rules"][0])

    async def own(self, language: str) -> Dict[str, Any]:
        """Everything that is different from the sources because of a change by hand: one line per card and per set."""
        service = self.service
        await service.load_card_database(language)

        def read() -> Dict[str, Any]:
            doc = service.overlay.language(language)
            index = service.get_card_index(language)
            entries = {int(cid): entry for cid, entry in (doc.get("cards") or {}).items()}
            names = self._names_of_deleted({cid for cid in entries if cid not in index}, language)
            items = [self._line(cid, entry, index.get(cid), names.get(cid)) for cid, entry in entries.items()]
            sets = [{"set": rule.get("old") or rule.get("prefix"), "renamed_to": rule.get("new"), "name": rule.get("name"), "corrected": rule.get("data"), "at": rule.get("at")}
                    for rule in doc.get("set_rules") or []]
            return {"cards": sorted(items, key=lambda line: (line["name"].casefold(), line["card_id"])), "sets": sets}

        return await io_bound(read)

    def _names_of_deleted(self, ids: Set[int], language: str) -> Dict[int, str]:
        """The base file still has them. It is read in parts, and only if a card was deleted."""
        names: Dict[int, str] = {}
        try:
            if ids:
                with open(self.service._get_db_file(language), "rb") as stream:
                    names = {raw["id"]: raw["name"] for raw in json_items(stream) if raw.get("id") in ids and raw.get("name")}
        except (OSError, ValueError) as exc:
            logger.warning("The names of deleted cards cannot be read: %s", exc)
        return names

    @staticmethod
    def _line(card_id: int, entry: Mapping[str, Any], card: Any, old_name: Optional[str] = None) -> Dict[str, Any]:
        ops = [op.get("op") for op in _in_force(entry).values()]
        own = entry.get("card")
        return {"card_id": card_id, "name": card.name if card else (own or {}).get("name") or old_name or f"Card {card_id}",
                "image_id": card.card_images[0].id if card and card.card_images else None, "is_own": own is not None,
                "deleted": bool(entry.get("deleted")) or card is None, "fields": sorted(entry.get("fields") or {}),
                "added": ops.count("add"), "edited": ops.count("edit"), "removed": ops.count("delete")}


def _names(cards: List[Any]) -> Dict[Tuple[int, str], Tuple[str, str, Optional[int]]]:
    """What every printing is called, by card and id."""
    return {(card.id, printing.variant_id): (printing.set_code, printing.set_rarity, printing.image_id)
            for card in cards for printing in card.card_sets if printing.variant_id}


def _in_force(entry: Mapping[str, Any]) -> Dict[str, Any]:
    """The printings changed by hand, without removals that have ended (:func:`catalog_overlay.is_hiding`)."""
    return {vid: op for vid, op in (entry.get("variants") or {}).items() if op["op"] != "delete" or catalog_overlay.is_hiding(op)}


def edited_parts(entry: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """What of one card was changed by hand, for its form."""
    entry = entry or {}
    entry = {**entry, "variants": _in_force(entry)}
    return {"is_own": entry.get("card") is not None, "fields": sorted(entry.get("fields") or {}),
            "printings": {vid: op["op"] for vid, op in (entry.get("variants") or {}).items()},
            "removed": [{"variant_id": vid, "set_code": (op.get("match") or {}).get("set_code") or "",
                         "set_rarity": (op.get("match") or {}).get("set_rarity") or ""}
                        for vid, op in (entry.get("variants") or {}).items() if op["op"] == "delete"]}


