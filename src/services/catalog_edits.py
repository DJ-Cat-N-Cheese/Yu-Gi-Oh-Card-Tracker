"""What somebody changes in the card database by hand, and the way back of each change.

A change lives in the overlay (``catalog_overlay``), so what its entries were before is all that an undo needs.
``edits.json`` in the catalog store keeps the last changes. An undo takes back a change completely or not at all: if one
of its cards was changed again, or copies of a printing it added are in a collection, it is refused with the reason.

A change of a set and the deletion of an own card stay in the list of own changes, so their way back is kept for good,
in ``set_edits.json``. For one that an older version forgot, it is read from the history. Only what a later change did to the same set, the same own
printing or the same value stands in its way; what else came later stays.
"""

from __future__ import annotations

import copy
import json
import logging
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Set, Tuple, TypeVar

from src.core.audit import audit
from src.core.file_locks import lock_for
from src.services import catalog_overlay
from src.services.catalog_base import json_items
from src.services.catalog_overlay import EDITABLE_VARIANT_FIELDS, _set_field
from src.services.catalog_sets import name_key
from src.services.offload import io_bound
from src.services.sources import iso, now, read_or_put_aside, write_json

logger = logging.getLogger(__name__)
T = TypeVar("T")
KEEP = 50
Entries = Dict[str, Optional[Dict[str, Any]]]
# How the history names what added a set rule. Anything else that added one (a replaced file) is not taken back from it.
SET_SUMMARIES = {"rename": "Renamed set prefix ", "delete": "Deleted set ", "edit": "Corrected the set "}


class EditRefused(ValueError):
    """The change cannot be taken back; nothing was changed."""


class AlreadyUndone(EditRefused):
    pass


def _prefixes(rules: List[Mapping[str, Any]]) -> Set[str]:
    return {str(rule[name]) for rule in rules for name in ("old", "new", "prefix") if rule.get(name)}


def _own_rules(record: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The set rules that this change added."""
    before, after = record["rules"] or ([], [])
    return after[len(before):]


def _of_sets(cards: Mapping[str, Any], prefixes: Set[str]) -> Set[str]:
    """Cards whose own entries name a printing of these sets."""
    def codes(entry: Mapping[str, Any]) -> Set[str]:
        ops = (entry.get("variants") or {}).values()
        return {str(part.get("set_code") or "").split("-", 1)[0] for op in ops for part in (op.get("data") or {}, op.get("match") or {})}

    return {cid for cid, entry in cards.items() if codes(entry) & prefixes}


def _deleted_own(record: Mapping[str, Any]) -> Entries:
    """The own cards that this change deleted, as they were. A change of a set has its own line."""
    if record["rules"] and _own_rules(record):
        return {}
    return {cid: entry for cid, entry in record["before"].items() if (entry or {}).get("card") and record["after"].get(cid) is None}


def _is_listed(record: Mapping[str, Any]) -> bool:
    """Whether the list of own changes offers it as a line of its own, however old it is."""
    return bool(record["rules"] and _own_rules(record) or _deleted_own(record) or record.get("scan"))


def _told(entry: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """What a history entry says was there before and after it, all of it."""
    stats = (entry.get("metadata") or {}).get("stats") or {}
    full = audit.load_blob(entry) if stats.get("truncated") else entry
    return full.get("before") or {}, full.get("after") or {}


def _added(entry: Optional[Mapping[str, Any]]) -> Set[str]:
    return {vid for vid, op in ((entry or {}).get("variants") or {}).items() if op.get("op") == "add"}


def _key(rule: Mapping[str, Any]) -> str:
    return json.dumps(rule, sort_keys=True)


def _title(rule: Mapping[str, Any]) -> str:
    """What the list of own changes calls the line of this rule."""
    if rule["op"] == "edit":
        return rule["data"].get("name") or rule["name"]
    return rule.get("old") or rule["prefix"]


def _contradicts(mine: Mapping[str, Any], later: Mapping[str, Any]) -> bool:
    """Whether the later rule stands on the earlier one, so that the earlier one cannot go alone."""
    if not _prefixes([mine]) & _prefixes([later]):
        return False
    if mine["op"] != "edit":
        return True
    if later["op"] != "edit":
        return later["op"] == "delete"  # a new code does not touch a name, a day or a picture
    renamed = mine["data"].get("name", mine["name"])
    if name_key(later["name"]) not in {name_key(mine["name"]), name_key(renamed)}:
        return False  # another set with this code
    return name_key(renamed) != name_key(mine["name"]) or bool(set(mine["data"]) & set(later["data"]) - {"name"})


def _is_of(op: Mapping[str, Any], rules: List[Mapping[str, Any]]) -> bool:
    """Whether an own printing belongs to a set of these rules."""
    parts = (op.get("data") or {}, op.get("match") or {})
    codes = {str(part.get("set_code") or "").split("-", 1)[0] for part in parts}
    name = parts[0].get("set_name") or parts[1].get("set_name")
    return any(codes & _prefixes([rule]) and (rule["op"] != "edit" or name is None
               or name_key(name) in {name_key(rule["name"]), name_key(rule["data"].get("name", rule["name"]))}) for rule in rules)


def _parts(entry: Optional[Mapping[str, Any]]) -> Dict[Tuple[str, ...], Any]:
    """The single own changes of one card: each value, each printing, the own card, the deletion."""
    found: Dict[Tuple[str, ...], Any] = {}
    for name, value in (entry or {}).items():
        if name in ("fields", "variants"):
            found.update({(name, key): item for key, item in value.items()})
        else:
            found[(name,)] = value
    return found


def _entry(parts: Mapping[Tuple[str, ...], Any]) -> Dict[str, Any]:
    entry: Dict[str, Any] = {}
    for key, value in parts.items():
        if len(key) == 2:
            entry.setdefault(key[0], {})[key[1]] = value
        else:
            entry[key[0]] = value
    return entry


def _reverted(cards: Mapping[str, Any], record: Mapping[str, Any]) -> Tuple[Entries, Set[str]]:
    """The entries of a change of a set without it, and the cards where something newer stands in the way. What was
    removed since stays removed, and what the change did not touch stays as it is now."""
    entries, clashes = {}, set()
    for cid, noted in record["after"].items():
        before, after, current = _parts(record["before"][cid]), _parts(noted), _parts(cards.get(cid))
        result = dict(current)
        for key in set(before) | set(after):
            if before.get(key) == after.get(key) or current.get(key) == before.get(key):
                continue
            if current.get(key) == after.get(key):
                result[key] = before.get(key)
                if result[key] is None:
                    del result[key]
            elif key in current:
                clashes.add(cid)
        entries[cid] = _entry(result) or None
    return entries, clashes


class CatalogEdits:
    def __init__(self, updates: Any) -> None:
        self.updates = updates
        self._unfindable: Set[Tuple[str, str]] = set()  # set rules that the history does not explain

    @property
    def service(self) -> Any:
        return self.updates.service

    @property
    def path(self) -> str:
        return self.updates.store.path("edits")

    @property
    def sets_path(self) -> str:
        return self.updates.store.path("set_edits")

    def _records(self) -> List[Dict[str, Any]]:
        return read_or_put_aside(self.path)

    def _set_records(self) -> List[Dict[str, Any]]:
        return read_or_put_aside(self.sets_path)

    def _all(self) -> Dict[str, Dict[str, Any]]:
        try:
            found = {r["id"]: r for r in self._set_records()}
        except OSError as exc:  # the newest changes can still be taken back
            logger.warning("The older changes of sets cannot be read: %s", exc)
            found = {}
        for record in self._records():  # an older version marks an undo only here
            undone = record["undone"] or (found.get(record["id"]) or {}).get("undone")
            found[record["id"]] = {**record, "undone": undone}
        return found

    def _keep(self, records: List[Dict[str, Any]]) -> None:
        """Note those that have a line of their own (:func:`_is_listed`) and are not kept yet."""
        try:
            with lock_for(self.sets_path):
                kept = self._set_records()
                have = {r["id"] for r in kept}
                new = [{**r, "rules": [[], _own_rules(r)] if r["rules"] else None} for r in records if r["id"] not in have and _is_listed(r)]
                if new:
                    write_json(self.sets_path, [*kept, *new], compact=True)
        except OSError as exc:
            logger.error("A change cannot be kept for later: %s", exc)

    async def change(self, language: str, summary: str, work: Callable[[], Awaitable[T]]) -> Tuple[T, Optional[str]]:
        """Do ``work`` and note how to take it back. The name of the change is None if nothing changed."""
        service = self.service
        await self.updates.answers.resume()
        async with service._catalog_write(language):
            await service.load_card_database(language)  # may still write to the overlay itself
            before = copy.deepcopy(await io_bound(service.overlay.language, language))
            try:
                result = await work()
            finally:  # also what was done before an error can be taken back
                try:
                    record = await io_bound(self._note, language, summary, before)
                except OSError as exc:  # the change itself is saved
                    logger.error("A change of the card database cannot be undone, because it could not be noted: %s", exc)
                    record = None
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
                  "rules": None if rules_before == rules_after else [[], rules_after[len(rules_before):]],
                  "before": {cid: old.get(cid) for cid in sorted(touched)}, "after": {cid: new.get(cid) for cid in sorted(touched)}}
        with lock_for(self.path):
            listed = [*self._records(), copy.deepcopy(record)]
            if any(_is_listed(r) for r in [record, *listed[:-KEEP]]):
                self._keep(listed)  # before anything is dropped
            write_json(self.path, listed[-KEEP:])
        return record["id"]

    async def undo(self, edit_id: str) -> Dict[str, Any]:
        record = await io_bound(self._find, edit_id)
        service, language = self.service, record["language"]
        async with service._catalog_write(language):
            record = await io_bound(self._find, edit_id)
            if record["undone"]:
                raise AlreadyUndone("This change is taken back already")
            await service.load_card_database(language)
            if await io_bound(self._check, record):
                await io_bound(lambda: service.overlay.update(language, lambda doc: self._restore(doc, record),
                                                              summary=f"Undo: {record['summary']}"))
                cards = await service._reload_view(language)
                self._own_printings_as_noted(cards, record, service.overlay.language(language).get("cards") or {})
                await service.save_card_database(cards, language)
                if record["rules"]:
                    await io_bound(service._refresh_set_views)
            await io_bound(self._mark, edit_id)
        return {"id": edit_id, "summary": record["summary"]}

    @staticmethod
    def _own_printings_as_noted(cards: List[Any], record: Mapping[str, Any], entries: Mapping[str, Any]) -> None:
        """Older versions also wrote own printings into the base file, whose copy would show the undone change."""
        for card in cards:
            ops = (entries.get(str(card.id)) or {}).get("variants") or {} if str(card.id) in record["before"] else {}
            for printing in card.card_sets:
                op = ops.get(printing.variant_id) or {}
                if op.get("op") == "add":
                    for key in EDITABLE_VARIANT_FIELDS:
                        if key in op["data"]:
                            _set_field(printing, key, op["data"][key])

    def _find(self, edit_id: str) -> Dict[str, Any]:
        found = self._all().get(edit_id)
        if found is None:
            raise LookupError("This change is not known any more")
        return found

    def _mark(self, edit_id: str) -> None:
        for path, records, compact in ((self.path, self._records, False), (self.sets_path, self._set_records, True)):
            with lock_for(path):
                try:
                    listed = records()
                except OSError as exc:
                    if not compact:
                        raise
                    logger.warning("The older changes of sets cannot be read: %s", exc)
                    continue
                if any(r["id"] == edit_id for r in listed):
                    write_json(path, [{**r, "undone": iso(now())} if r["id"] == edit_id else r for r in listed], compact=compact)

    def _check(self, record: Mapping[str, Any]) -> bool:
        """Whether something is left to do: not if a stop of the app came between the undo and its note."""
        service = self.service
        doc = service.overlay.language(record["language"])
        cards, rules = doc.get("cards") or {}, doc.get("set_rules") or []
        before, after = record["before"], record["after"]

        own = _own_rules(record)
        if own:
            entries, clashes = _reverted(cards, record)
            here = [rule for rule in own if rule in rules]
            if not here and all(cards.get(cid) == entry for cid, entry in entries.items()):
                return False
            if len(here) != len(own):
                raise EditRefused(f"{_title(own[0])} was changed since; undo that first")
            # Changes of other sets since then do not matter.
            last = max(at for at, rule in enumerate(rules) if rule in own)
            for later in reversed(rules[last + 1:]):
                if any(_contradicts(mine, later) for mine in own):
                    raise EditRefused(f"{_title(later)} was changed since; undo that first")
            for cid, entry in cards.items():  # an own printing that came into the set later, or was changed again
                noted = [_parts(part.get(cid)) for part in (before, after)]
                if any(_is_of(op, own) and all(op != parts.get(("variants", vid)) for parts in noted)
                       for vid, op in (entry.get("variants") or {}).items()):
                    clashes.add(cid)
        else:
            if all(cards.get(cid) == entry for cid, entry in before.items()):
                return False
            clashes = {cid for cid, entry in after.items() if cards.get(cid) != entry}
        if clashes:
            raise EditRefused(f"{self._name(min(clashes, key=int), record['language'])} was changed since; undo that first")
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
        for cid, entry in (_reverted(cards, record)[0] if _own_rules(record) else record["before"]).items():
            if entry is None:
                cards.pop(cid, None)
            else:
                cards[cid] = copy.deepcopy(entry)
        if _own_rules(record):
            doc["set_rules"] = [rule for rule in doc.get("set_rules") or [] if rule not in _own_rules(record)]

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
            items += self._deleted_cards(language, set(doc.get("cards") or {}))
            ways = self._ways_back(language, doc.get("set_rules") or [])
            # A removal that has ended, the printing being out by now, is no change any more.
            items = [line for line in items if line["is_own"] or line["deleted"] or line["fields"] or line["added"] + line["edited"] + line["removed"]]
            sets = [{"set": rule.get("old") or rule.get("prefix"), "renamed_to": rule.get("new"), "name": rule.get("name"), "corrected": rule.get("data"), "at": rule.get("at"),
                     "undo_id": ways.get(_key(rule))}
                    for rule in doc.get("set_rules") or []]
            return {"cards": sorted(items, key=lambda line: (line["name"].casefold(), line["card_id"])), "sets": sets}

        return await io_bound(read)

    def _ways_back(self, language: str, rules: List[Mapping[str, Any]]) -> Dict[str, str]:
        """For each set rule that can be taken back (:func:`_key`), the change that added it."""
        try:
            ways = {_key(rule): r["id"] for r in self._all().values() if not r["undone"] and r["language"] == language
                    for rule in (_own_rules(r) if r["rules"] else [])}
            missing = [rule for rule in rules if _key(rule) not in ways and (language, _key(rule)) not in self._unfindable]
            if missing:
                found = self._from_history(language, missing)
                self._keep(found)
                ways.update({_key(rule): r["id"] for r in found for rule in _own_rules(r)})
                self._unfindable.update((language, _key(rule)) for rule in missing if _key(rule) not in ways)
        except (OSError, ValueError) as exc:
            logger.warning("The changes by hand cannot be read: %s", exc)
            return {}
        return ways

    def _deleted_cards(self, language: str, there: Set[str]) -> List[Dict[str, Any]]:
        """A line for each own card that was deleted and can be brought back. The history is read for those of older
        versions, once."""
        try:
            known = self._all()
            if f"scanned-{language}" not in known:
                found = self._deleted_from_history(language)
                self._keep([*found, {"id": f"scanned-{language}", "scan": True, "at": iso(now()), "language": language, "summary": "",
                                     "undone": iso(now()), "rules": None, "before": {}, "after": {}}])
                known.update({r["id"]: r for r in found})
        except (OSError, ValueError) as exc:
            logger.warning("The deleted own cards cannot be read: %s", exc)
            return []
        lines: Dict[str, Dict[str, Any]] = {}
        for record in sorted(known.values(), key=lambda r: r["at"], reverse=True):
            if record["undone"] or record["language"] != language:
                continue
            for cid, entry in _deleted_own(record).items():
                if cid not in there and cid not in lines:
                    images = entry["card"].get("card_images") or []
                    lines[cid] = {"card_id": int(cid), "name": entry["card"].get("name") or f"Card {cid}", "image_id": images[0]["id"] if images else None,
                                  "is_own": True, "deleted": True, "fields": [], "added": 0, "edited": 0, "removed": 0, "undo_id": record["id"]}
        return list(lines.values())

    def _deleted_from_history(self, language: str) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        seen: Set[str] = set()  # the newest removal of a card says whether it was deleted or its making taken back
        for entry in audit.iter_entries():
            if entry.get("entity_type") != "catalog_overlay" or entry.get("entity_id") != language:
                continue
            before, after = _told(entry)
            for place, old in before.items():
                cid = place[len("cards/"):]
                if place.startswith("cards/") and cid not in seen and (old or {}).get("card") and not after.get(place):
                    seen.add(cid)
                    if str(entry.get("summary")).startswith("Deleted card "):
                        found.append({"id": f"ch-{entry['id']}", "at": entry["timestamp"], "language": language, "summary": entry["summary"],
                                      "undone": None, "rules": None, "before": {cid: old}, "after": {cid: None}})
        return found

    def _from_history(self, language: str, rules: List[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """The changes that added these set rules, as far as the history still tells them."""
        wanted = {_key(rule) for rule in rules}
        cards = self.service.overlay.language(language).get("cards") or {}
        later: Set[str] = set()  # cards whose own entries were changed after the entry that is looked at
        found: List[Dict[str, Any]] = []
        for entry in audit.iter_entries():
            if not wanted:
                break
            if entry.get("entity_type") != "catalog_overlay" or entry.get("entity_id") != language:
                continue
            try:
                before, after = _told(entry)
            except (AttributeError, OSError, ValueError) as exc:
                logger.warning("The history of the changes by hand cannot be read: %s", exc)
                break  # what came before cannot be judged without it
            touched = {place[len("cards/"):] for place in {*before, *after} if place.startswith("cards/")}
            old, new = before.get("set_rules") or [], after.get("set_rules") or []
            own = new[len(old):] if new[:len(old)] == old else []
            if len(own) == 1 and _key(own[0]) in wanted and str(entry.get("summary")).startswith(SET_SUMMARIES[own[0]["op"]]):
                same = {cid: cards[cid] for cid in _of_sets(cards, _prefixes(own)) - touched - later}
                found.append({"id": f"ch-{entry['id']}", "at": entry["timestamp"], "language": language, "summary": entry["summary"],
                              "undone": None, "rules": [[], own],
                              "before": {**same, **{cid: before.get(f"cards/{cid}") for cid in touched}},
                              "after": {**same, **{cid: after.get(f"cards/{cid}") for cid in touched}}})
                wanted.remove(_key(own[0]))
            later |= touched
        return found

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


