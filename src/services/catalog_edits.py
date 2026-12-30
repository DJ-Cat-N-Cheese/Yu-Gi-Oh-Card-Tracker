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
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, Iterator, List, Mapping, Optional, Set, Tuple, TypeVar

from src.core.audit import audit
from src.core.file_locks import lock_for
from src.services import catalog_overlay
from src.services.catalog_base import json_items
from src.services.catalog_overlay import EDITABLE_VARIANT_FIELDS, _set_field
from src.services.catalog_sets import name_key
from src.services.offload import io_bound
from src.services.sources import iso, now, parse_iso, read_or_put_aside, write_json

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


class NotNoted(EditRefused):
    """The change was not made, because there would be no way back."""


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


def _built_on(mine: Mapping[str, Any], later_rules: List[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    """The first later rule that stands on ``mine``, so that ``mine`` cannot go alone."""
    if mine["op"] != "edit":
        return next((later for later in later_rules if _prefixes([mine]) & _prefixes([later])), None)
    prefix, renamed = mine["prefix"], mine["data"].get("name", mine["name"])
    names = {name_key(mine["name"]), name_key(renamed)}
    for later in later_rules:
        if prefix not in _prefixes([later]):
            continue
        if later["op"] == "rename":
            if later["old"] == prefix:
                prefix = later["new"]  # the same set under its new code
        elif later["op"] == "delete":
            return later
        elif mine.get("id") and later.get("id") == mine["id"] or name_key(later["name"]) in names:
            if name_key(renamed) != name_key(mine["name"]) or set(mine["data"]) & set(later["data"]) - {"name"}:
                return later
            names.add(name_key(later["data"].get("name", later["name"])))
    return None


def _naming(rules: List[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """The rules that say something about the printings: a day or a picture does not."""
    return [rule for rule in rules if rule["op"] != "edit" or "name" in rule["data"]]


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


def _taken_back_since(title: str) -> str:
    return f"{title} was taken back since, so this change cannot be taken back any more"


def _in_sight(entry: Optional[Mapping[str, Any]]) -> Dict[Tuple[str, ...], Any]:
    """The single own changes that the page of the card shows."""
    return _parts({**entry, "variants": _in_force(entry)} if entry else None)


def _code(part: Any) -> str:
    """The code of the printing that this own change is about, if it is about one."""
    if not isinstance(part, Mapping):
        return ""
    return str((part.get("data") or {}).get("set_code") or (part.get("match") or {}).get("set_code") or "")


def _entry(parts: Mapping[Tuple[str, ...], Any]) -> Dict[str, Any]:
    entry: Dict[str, Any] = {}
    for key, value in parts.items():
        if len(key) == 2:
            entry.setdefault(key[0], {})[key[1]] = value
        else:
            entry[key[0]] = value
    return entry


def _changed(record: Mapping[str, Any]) -> Set[Tuple[str, Tuple[str, ...]]]:
    """The single own changes (:func:`_parts`) that this change made different, by card."""
    found = set()
    for cid, noted in record["after"].items():
        before, after = _parts(record["before"][cid]), _parts(noted)
        found |= {(cid, key) for key in {*before, *after} if before.get(key) != after.get(key)}
    return found


def _reverted(cards: Mapping[str, Any], record: Mapping[str, Any]) -> Tuple[Entries, Set[str]]:
    """The entries without the change, and the cards where something newer stands in the way. What was removed since
    stays removed, and what the change did not touch stays as it is now."""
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
        self._looked: Set[str] = set()  # languages whose deleted own cards were looked for since the start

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
            found.pop(record["id"], None)  # so that they are in the order of this file
            found[record["id"]] = {**record, "undone": undone}
        return found

    def _keep(self, records: List[Dict[str, Any]]) -> None:
        """Note those that have a line of their own (:func:`_is_listed`) and are not kept yet."""
        with lock_for(self.sets_path):
            kept = self._set_records()
            have = {r["id"] for r in kept}
            new = [{**r, "rules": [[], _own_rules(r)] if r["rules"] else None} for r in records if r["id"] not in have and _is_listed(r)]
            if new:
                write_json(self.sets_path, [*kept, *new], compact=True)

    def _replace(self, record_id: str, *by: Dict[str, Any]) -> None:
        with lock_for(self.sets_path):
            kept = self._set_records()
            write_json(self.sets_path, [*(r for r in kept if r["id"] != record_id), *by], compact=True)

    async def change(self, language: str, summary: str, work: Callable[[], Awaitable[T]]) -> Tuple[T, Optional[str]]:
        """Do ``work`` and note how to take it back. The name of the change is None if nothing changed. If that cannot
        be noted, the change is taken back at once and :class:`NotNoted` says so."""
        service = self.service
        await self.updates.answers.resume()
        async with service._catalog_write(language):
            await service.load_card_database(language)  # may still write to the overlay itself
            before = copy.deepcopy(await io_bound(service.overlay.language, language))
            record = None
            if not service._set_registry:
                await io_bound(service._load_set_registry)
            # A change can put a set into the list, which no Undo takes out again.
            sets = copy.deepcopy((service._set_registry, service._sets_cache))
            try:
                result = await work()
            finally:  # also what was done before an error can be taken back
                record = await io_bound(self._record_of, language, summary, before)
                if record:
                    try:
                        await io_bound(self._note, record)
                    except OSError as exc:
                        logger.error("A change of the card database is taken back, because it could not be noted: %s", exc)
                        await self._not_made(record, before, sets, exc)
        return result, record["id"] if record else None

    async def _not_made(self, record: Mapping[str, Any], before: Mapping[str, Any], sets: Tuple[Any, Any], why: OSError) -> None:
        """Take back a change that could not be noted, and say with :class:`NotNoted` what stands now."""
        look = "Look whether the disk is full or the data folder cannot be written"
        try:
            await self._put_back(record, f"Not made: {record['summary']}")
            await io_bound(self._sets_as_before, *sets)
        except Exception as exc:  # whatever it is, the person has to know
            logger.error("The change could not be taken back either (%s): %s", record["summary"], exc, exc_info=exc)
            now_ = self.service.overlay.language(record["language"])
            if any((now_.get(part) or None) != (before.get(part) or None) for part in ("cards", "set_rules")):
                raise NotNoted("The change is saved, but Undo cannot take it back: the way back could not be written down, "
                               f"and taking the change back failed too. {look}, then change it back by hand.") from exc
            raise NotNoted("The change was taken out of your own changes, but the card database could not be written "
                           f"and may still show it. {look}, then look at the card.") from exc
        raise NotNoted(f"Nothing was changed, because the way to take it back could not be written down. {look}.") from why

    def _sets_as_before(self, registry: Any, cache: Any) -> None:
        service = self.service
        if (service._set_registry, service._sets_cache) == (registry, cache):
            return
        service._set_registry, service._sets_cache = registry, cache
        if registry:
            service._refresh_set_views()
        else:
            service._save_sets_file(dict(cache))

    def _record_of(self, language: str, summary: str, before: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        after = self.service.overlay.language(language)
        old, new = before.get("cards") or {}, after.get("cards") or {}
        rules_before, rules_after = before.get("set_rules") or [], after.get("set_rules") or []
        touched = {cid for cid in set(old) | set(new) if old.get(cid) != new.get(cid)}
        if rules_before != rules_after:
            touched |= _of_sets(new, _prefixes(rules_after[len(rules_before):]))
        elif not touched:
            return None
        return copy.deepcopy({
            "id": f"ce-{uuid.uuid4().hex}", "at": iso(now()), "n": time.time_ns(), "language": language, "summary": summary,
            "undone": None, "rules": None if rules_before == rules_after else [[], rules_after[len(rules_before):]],
            "before": {cid: old.get(cid) for cid in sorted(touched)}, "after": {cid: new.get(cid) for cid in sorted(touched)}})

    def _note(self, record: Dict[str, Any]) -> None:
        with lock_for(self.path):
            listed = [*self._records(), record]
            if any(_is_listed(r) for r in [record, *listed[:-KEEP]]):
                self._keep(listed)  # before anything is dropped
            try:
                write_json(self.path, listed[-KEEP:])
            except OSError:
                if _is_listed(record):
                    self._replace(record["id"])
                raise

    async def undo(self, edit_id: str) -> Dict[str, Any]:
        record = await io_bound(self._find, edit_id)
        service, language = self.service, record["language"]
        async with service._catalog_write(language):
            record = await io_bound(self._find, edit_id)
            if record["undone"]:
                raise AlreadyUndone("This change is taken back already")
            await service.load_card_database(language)
            if await io_bound(self._check, record):
                await self._put_back(record, f"Undo: {record['summary']}")
            if _own_rules(record):
                await io_bound(self._close_overtaken, record)
            await io_bound(self._mark, edit_id)
        return {"id": edit_id, "summary": record["summary"]}

    async def _put_back(self, record: Mapping[str, Any], summary: str) -> None:
        service, language = self.service, record["language"]
        await io_bound(lambda: service.overlay.update(language, lambda doc: self._restore(doc, record), summary=summary))
        cards = await service._reload_view(language)
        self._own_printings_as_noted(cards, record, service.overlay.language(language).get("cards") or {})
        await service.save_card_database(cards, language)
        if record["rules"]:
            await io_bound(service._refresh_set_views)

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

    def _close_overtaken(self, record: Mapping[str, Any]) -> None:
        """A later change of a card that removed what this change of a set had made can no longer be taken back: it
        would bring back the set as it was before this undo."""
        cards = self.service.overlay.language(record["language"]).get("cards") or {}
        mine = _changed(record)
        for later in self._newer(record):
            if not _own_rules(later) and any(key not in _parts(cards.get(cid)) and _parts(later["before"][cid]).get(key) is not None
                                             for cid, key in mine & _changed(later)):
                self._mark(later["id"], overtaken=_title(_own_rules(record)[0]))

    def _mark(self, edit_id: str, **note: str) -> None:
        note = note or {"undone": iso(now())}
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
                    write_json(path, [{**r, **note} if r["id"] == edit_id else r for r in listed], compact=compact)

    def _newer(self, record: Mapping[str, Any]) -> List[Dict[str, Any]]:
        """The changes made after this one that still stand, oldest first."""
        def made(one: Mapping[str, Any]) -> Tuple[int, int]:
            at = parse_iso(one["at"])
            return int(at.timestamp()) if at else 0, one.get("n", 0)

        everything = sorted(self._all().values(), key=made)
        at = next(at for at, one in enumerate(everything) if one["id"] == record["id"])
        return [one for one in everything[at + 1:] if not one["undone"] and one["language"] == record["language"]]

    def _check_newer(self, record: Mapping[str, Any], cards: Mapping[str, Any], entries: Mapping[str, Any]) -> None:
        """A later change of the same value, printing or own card stands on this one, also if it looks the same now. And
        no printing comes back into a set that was changed since it was removed.

        The changes of single cards have no Undo on a page. So for a change of a set they stand in the way only as long
        as what they made is there, which the page of the card gives up."""
        mine, of_set = _changed(record), bool(_own_rules(record))
        back = [(cid, key, op) for cid, entry in entries.items() for key, op in _parts(entry).items()
                if key[0] == "variants" and _parts(cards.get(cid)).get(key) != op]
        for later in self._newer(record):
            own = _own_rules(later) if later["rules"] else []
            for cid, key, op in back:
                if _is_of(op, _naming(own)) and all(op != _parts(part.get(cid)).get(key) for part in (later["before"], later["after"])):
                    raise EditRefused(f"{_title(own[0])} was changed since; undo that first")
            both = mine & _changed(later)
            if of_set and not own:
                both = {(cid, key) for cid, key in both if key in _in_sight(cards.get(cid))}
                if both:
                    cid, key = min(both, key=lambda one: (int(one[0]), one[1]))
                    raise self._on_page(cid, _in_sight(cards.get(cid))[key], record["language"])
            if later.get("overtaken"):  # its removal stays; only what would bring the printing back is refused
                if both & {(cid, key) for cid, key, _ in back}:
                    raise EditRefused(_taken_back_since(later["overtaken"]))
                continue
            if both:
                what = _title(own[0]) if own else self._name(min((cid for cid, _ in both), key=int), record["language"])
                raise EditRefused(f"{what} was changed since; undo that first")

    def _on_page(self, cid: str, part: Any, language: str) -> EditRefused:
        """A change of one card stands in the way of a change of a set: where it is given up."""
        card = self.service.overlay.language(language).get("cards", {}).get(cid) or {}
        code = _code(part)
        what = f"{self._name(cid, language)} was changed since{f': {code}' if code else ''}. "
        way = "Remove that printing" if card.get("card") else "Take that change back"
        return EditRefused(f"{what}{way} on the card's page first{'' if card.get('card') else ' (My changes)'}")

    def _check(self, record: Mapping[str, Any]) -> bool:
        """Whether something is left to do: not if a stop of the app came between the undo and its note."""
        service = self.service
        doc = service.overlay.language(record["language"])
        cards, rules = doc.get("cards") or {}, doc.get("set_rules") or []
        before, after = record["before"], record["after"]

        if record.get("overtaken"):
            raise EditRefused(_taken_back_since(record["overtaken"]))
        own = _own_rules(record)
        entries, clashes = _reverted(cards, record)
        if own:
            here = [rule for rule in own if rule in rules]
            if not here and all(cards.get(cid) == entry for cid, entry in entries.items()):
                return False
            if len(here) != len(own):
                raise EditRefused(f"{_title(own[0])} was changed since; undo that first")
            # Changes of other sets since then do not matter.
            last = max(at for at, rule in enumerate(rules) if rule in own)
            for mine in own:
                later = _built_on(mine, rules[last + 1:])
                if later:
                    raise EditRefused(f"{_title(later)} was changed since; undo that first")
            self._check_newer(record, cards, entries)
            named = _naming(own)
            for cid, entry in cards.items():  # an own printing that came into the set later, or was changed again
                noted = [_parts(part.get(cid)) for part in (before, after)]
                for vid, op in _in_force(entry).items():
                    if _is_of(op, named) and all(op != parts.get(("variants", vid)) for parts in noted):
                        raise self._on_page(cid, op, record["language"])
            for cid, key in sorted(_changed(record), key=lambda one: (int(one[0]), one[1])):
                current = _in_sight(cards.get(cid))
                if cid in clashes and key in current and current[key] not in (_parts(before[cid]).get(key), _parts(after[cid]).get(key)):
                    raise self._on_page(cid, current[key], record["language"])
        else:
            self._check_newer(record, cards, entries)
            if all(_parts(cards.get(cid)).get(key) == _parts(before[cid]).get(key) for cid, key in _changed(record)):
                return False
            for cid, key in _changed(record):
                current = _parts(cards.get(cid))
                if current.get(key) not in (_parts(before[cid]).get(key), _parts(after[cid]).get(key)):
                    clashes.add(cid)
                # An own card goes only with everything that was made of it since.
                if key == ("card",) and not (before[cid] or {}).get("card") and set(current) - set(_parts(after[cid])):
                    clashes.add(cid)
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
        for cid, entry in _reverted(cards, record)[0].items():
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
        except (OSError, ValueError) as exc:
            logger.warning("The changes by hand cannot be read: %s", exc)
            return {}
        missing = [rule for rule in rules if _key(rule) not in ways and (language, _key(rule)) not in self._unfindable]
        if missing:
            skipped: List[str] = []
            try:
                found = self._from_history(language, missing, skipped)
                self._keep(found)  # only what is kept can be taken back
            except (OSError, ValueError) as exc:
                logger.warning("The changes of sets cannot be read from the history: %s", exc)
                return ways
            ways.update({_key(rule): r["id"] for r in found for rule in _own_rules(r)})
            if not skipped:
                self._unfindable.update((language, _key(rule)) for rule in missing if _key(rule) not in ways)
        return ways

    def _deleted_cards(self, language: str, there: Set[str]) -> List[Dict[str, Any]]:
        """A line for each own card that was deleted and can be brought back."""
        try:
            known = self._all()
        except (OSError, ValueError) as exc:
            logger.warning("The deleted own cards cannot be read: %s", exc)
            return []
        if language not in self._looked:
            try:
                known.update({r["id"]: r for r in self._look_for_deleted(language, known)})
            except (OSError, ValueError) as exc:
                logger.warning("The deleted own cards cannot be read from the history: %s", exc)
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

    def _look_for_deleted(self, language: str, known: Mapping[str, Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """Own cards that an older version deleted, from the history: all of it once, then what came since the last look.
        It may have been at work again meanwhile."""
        mark = f"scanned-{language}"
        started, skipped = iso(now()), []  # type: str, List[str]
        since = parse_iso(known[mark]["at"]) if mark in known else None
        deleted = [(cid, parse_iso(r["at"])) for r in known.values() if r["language"] == language for cid in _deleted_own(r)]
        found = [r for r in self._deleted_from_history(language, since, skipped)
                 if not any(cid in r["before"] and abs((at - parse_iso(r["at"])).total_seconds()) <= 5 for cid, at in deleted)]
        self._keep(found)
        if not skipped:  # else it is read again after the next start
            self._replace(mark, {"id": mark, "scan": True, "at": started, "language": language, "summary": "", "undone": started,
                                 "rules": None, "before": {}, "after": {}})
        self._looked.add(language)
        return found

    @staticmethod
    def _history(language: str, skipped: List[str]) -> Iterator[Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]]:
        """What the history says about the own changes, newest first. What cannot be read is left out and noted."""
        for entry in audit.iter_entries(unreadable=skipped):
            if entry.get("entity_type") != "catalog_overlay" or entry.get("entity_id") != language:
                continue
            try:
                before, after = _told(entry)
            except (AttributeError, OSError, ValueError) as exc:
                logger.warning("The history entry %s of the changes by hand cannot be read: %s", entry.get("id"), exc)
                skipped.append(str(entry.get("id")))
                continue
            yield entry, before, after

    def _deleted_from_history(self, language: str, since: Any, skipped: List[str]) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        seen: Set[str] = set()  # the newest removal of a card says whether it was deleted or its making taken back
        for entry, before, after in self._history(language, skipped):
            if since and parse_iso(entry["timestamp"]) < since:
                break
            for place, old in before.items():
                cid = place[len("cards/"):]
                if place.startswith("cards/") and cid not in seen and (old or {}).get("card") and not after.get(place):
                    seen.add(cid)
                    if str(entry.get("summary")).startswith("Deleted card "):
                        found.append({"id": f"ch-{entry['id']}", "at": entry["timestamp"], "language": language, "summary": entry["summary"],
                                      "undone": None, "rules": None, "before": {cid: old}, "after": {cid: None}})
        return found

    def _from_history(self, language: str, rules: List[Mapping[str, Any]], skipped: List[str]) -> List[Dict[str, Any]]:
        """The changes that added these set rules, as far as the history still tells them."""
        wanted = {_key(rule) for rule in rules}
        cards = self.service.overlay.language(language).get("cards") or {}
        later: Set[str] = set()  # cards whose own entries were changed after the entry that is looked at
        found: List[Dict[str, Any]] = []
        for entry, before, after in self._history(language, skipped):
            if not wanted:
                break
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


