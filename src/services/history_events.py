"""The history as a person tells it: "26 cards added", "Bought from a shop", "Prices updated".

The log (``src/core/audit.py``) has one line per changed record. Everything written under one correlation
id is one event here. The events are kept in memory and only what was appended to the log since is read,
so a page costs the same whether the log has a hundred lines or a hundred thousand. Nothing is written.
"""

from __future__ import annotations

import logging
import os
import threading
from array import array
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

import orjson

from src.core.audit import AuditLog, audit
from src.services.history_lines import KINDS as CHANGES, Line, joined, lines_between, lines_of_old, number as _number

logger = logging.getLogger(__name__)

# One word per event; the first that fits. The page writes its title and picture from it.
KINDS = ("undo", "opened", "bought", "sold", "collection", "added", "removed", "moved", "edited",
         "storage", "deck", "money", "banlist", "update", "settings", "other")
FILTERS = ("added", "removed", "moved", "changed", "bought", "sold", "opened", "banlists", "decks", "updates")
HIDDEN = ("updates", "decks", "settings", "other")  # what the events are that are not about cards
PICTURES = 8
CARDS_KEPT = 500

_UPDATES = {"catalog", "catalog_set", "catalog_sets", "catalog_overlay", "card", "price", "banlist"}
_SETTINGS = {"settings", "api_key", "backup"}
_OPENINGS = {"start opening", "finish opening", "close pack", "reopen pack", "assign cards", "tick contents", "take packs",
             "return packs", "unpack case", "change opening", "release cards", "move cards", "correct card"}
# As printing_correction.py, catalog_repair.py and scan_into_opening.py name them.
_CORRECTIONS = {"correct printing", "Catalog repair", "correct scan"}
_BESIDE = {"keep a place", "free a place"}  # what the ledger notes about a scanned card until it is decided
_Card = Tuple[int, Optional[int]]
_DeckCards = Tuple[array, array]  # Main and Extra Deck


@dataclass(slots=True)
class Event:
    id: str
    at: str
    until: str
    source: str
    via: str
    actor: str
    key: bool  # done with an API key
    entries: int = 0
    kinds: Set[str] = field(default_factory=set)
    collections: Set[str] = field(default_factory=set)
    changed: Set[str] = field(default_factory=set)  # collections whose cards it changed and that are not taken back
    storages: List[str] = field(default_factory=list)
    storage_gone: str = ""  # its name
    collection_gone: bool = False  # one was deleted
    summaries: List[str] = field(default_factory=list)
    operation: Optional[str] = None
    added: int = 0
    removed: int = 0
    moved: int = 0
    altered: int = 0  # copies with another condition, edition, language or printing
    cards: Dict[_Card, List[Any]] = field(default_factory=dict)  # (card, picture) -> [name, copies added, removed, moved, changed]
    lines_at: List[Tuple[str, int]] = field(default_factory=list)  # month file and place in it of the entries with its cards
    more_cards: int = 0
    decks: List[str] = field(default_factory=list)
    deck_cards: Dict[str, "_DeckCards"] = field(default_factory=dict)  # as they were after the event
    folders: List[str] = field(default_factory=list)  # of decks
    ledger_ids: List[str] = field(default_factory=list)
    restore_ids: List[str] = field(default_factory=list)
    suggestion: str = ""  # for a deck, that was applied or dismissed
    by_hand: bool = False  # it changed the own changes of the card database
    fetched: bool = False  # and was an update or a repair of the catalog
    names: Set[str] = field(default_factory=set)  # of what was done in the ledger
    deals: List[Dict[str, Any]] = field(default_factory=list)  # the purchase or sale itself, as the ledger has it
    product: str = ""  # the sealed product that was opened
    undone: bool = False
    corrected: bool = False  # other printings were written down for the same copies, or that was taken back
    ban_cards: int = 0  # on the ban lists that changed
    undid_cards: bool = False  # an undo of something about cards
    beside: bool = True  # nothing but what followed by itself from other events: only the log shows it

    @property
    def kind(self) -> str:
        return next((kind for kind in KINDS if kind in self.kinds), "other")

    @property
    def about_cards(self) -> bool:
        """What a player looks for here: cards that came, went, moved or changed, and ban lists."""
        return bool(self.added or self.removed or self.moved or self.altered or self.undid_cards
                    or not self.kinds.isdisjoint(("bought", "sold", "opened", "banlist")))

    @property
    def hidden_as(self) -> str:
        return next((name for name, kind in (("decks", "deck"), ("updates", "update"), ("settings", "settings")) if kind in self.kinds), "other")

    def fits(self, wanted: Optional[str], collection: Optional[str]) -> bool:
        if self.beside:
            return False
        if collection and self.collections and collection not in self.collections and "collection" not in self.kinds:
            return False
        if wanted is None:
            return True
        if wanted in ("decks", "updates", "banlists"):
            return wanted[:-1] in self.kinds
        if wanted == "changed":
            return self.altered > 0
        if wanted in ("added", "removed", "moved"):
            return getattr(self, wanted) > 0
        return wanted in self.kinds


def _rows(side: Any) -> Dict[str, Mapping[str, Any]]:
    cards = side.get("cards") if isinstance(side, Mapping) else None
    return {key: row for key, row in cards.items() if isinstance(row, Mapping)} if isinstance(cards, Mapping) else {}


def _deal(record: Mapping[str, Any]) -> Dict[str, Any]:
    lines = [line for line in record.get("lines") or [] if isinstance(line, Mapping)]
    amounts = [line.get("amount") for line in lines]
    sign = -1 if record.get("type") == "sell" else 1  # what a sale cost is taken from what it brought in
    extras = sign * sum(_number(extra.get("amount")) for extra in record.get("extras") or [] if isinstance(extra, Mapping))
    return {"with": str(record.get("counterparty") or record.get("platform") or ""), "currency": str(record.get("currency") or "EUR"),
            "copies": sum(_number(line.get("quantity")) for line in lines if line.get("item")),
            "total": None if None in amounts else sum(_number(amount) for amount in amounts) + extras}


class Page(NamedTuple):
    events: List[Event]
    more: bool
    hidden: Dict[str, int]  # events between these that were left out, see HIDDEN


class HistoryEvents:
    def __init__(self, log: AuditLog = audit) -> None:
        self.log = log
        self._lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self._read: Dict[str, Tuple[int, int]] = {}  # month file -> (file id, bytes read)
        self._events: List[Event] = []  # oldest first
        self._by_id: Dict[str, Event] = {}
        self._ledger: Dict[str, str] = {}  # operation of the ledger -> event
        self._products: Dict[str, str] = {}  # opening -> name of its product
        self._deck_cards: Dict[str, _DeckCards] = {}  # by deck, as last seen
        self._deleted: Dict[str, str] = {}  # what brings a deck back -> event
        self._sorted = True

    # ------------------------------------------------------------------ reading the log
    def _refresh(self) -> None:
        files = list(reversed(self.log._month_files()))
        if any(path not in files for path in self._read):
            self._reset()  # another data folder, or files were taken away
        for path in files:
            info = os.stat(path)
            file_id, done = self._read.get(path, (info.st_ino, 0))
            if file_id != info.st_ino or info.st_size < done:
                self._reset()  # replaced, for example by restoring a backup
                return self._refresh()
            if info.st_size > done:
                self._read[path] = (info.st_ino, self._read_on(path, done))
        if not self._sorted:
            self._events.sort(key=_place)
            self._sorted = True

    def _read_on(self, path: str, offset: int) -> int:
        with open(path, "rb") as handle:
            handle.seek(offset)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break  # still being written
                start, offset = offset, offset + len(raw)
                if not raw.strip():
                    continue
                try:
                    self._add(orjson.loads(raw), (path, start))
                except (ValueError, TypeError, AttributeError, KeyError):
                    logger.warning("History: a line of %s cannot be shown as an event", os.path.basename(path))
        return offset

    def _add(self, entry: Dict[str, Any], place: Tuple[str, int]) -> None:
        # The import of old changelogs puts a whole file under one id; each of its lines is an event of its own.
        old = entry.get("source") == "legacy"
        event_id = str((None if old else entry.get("correlation_id")) or entry["id"])
        at = str(entry.get("timestamp") or "")
        event = self._by_id.get(event_id)
        if event is None:
            actor = entry.get("actor") or {}
            event = Event(event_id, at, at, str(entry.get("source") or "system"), str(entry.get("via") or entry.get("source") or "system"),
                          str(actor.get("name") or ""), actor.get("kind") == "api_key")
            self._by_id[event_id] = event
            if self._events and _place(event) < _place(self._events[-1]):
                self._sorted = False
            self._events.append(event)
        event.until = max(event.until, at)
        event.entries += 1
        event.operation = event.operation or entry.get("operation")
        summary = entry.get("summary")
        if summary and str(summary).startswith(("Undone: ", "Done again: ")) and summary not in event.summaries:
            event.summaries.insert(0, str(summary))  # what was undone says more than what that did
        elif summary and len(event.summaries) < 3 and summary not in event.summaries:
            # What was done to a deck or a folder says more than that its notes or its style followed.
            first = str(entry.get("entity_type") or "").startswith("deck") and not str(summary).startswith("Updated ")
            behind = bool(event.summaries) and event.summaries[0].startswith("Updated ")
            suggested = (entry.get("metadata") or {}).get("suggestion") is not None  # says more than that the deck was saved
            event.summaries.insert(0 if suggested or (first and behind) else len(event.summaries), str(summary))
        self._describe(event, entry, place)

    def _describe(self, event: Event, entry: Dict[str, Any], place: Tuple[str, int]) -> None:
        what, action, item = str(entry.get("entity_type") or ""), entry.get("action"), str(entry.get("entity_id") or "")
        metadata = entry.get("metadata") or {}
        if not metadata.get("by_itself") and (metadata.get("ledger") or {}).get("name") not in _BESIDE:
            event.beside = False
        if action == "undo":
            event.kinds.add("undo")
            undone = entry.get("before") or {}
            if what != "collection":
                for one in undone.get("stand_again") or ():  # an undo was taken back: what that had undone stands again
                    if one in self._by_id:
                        self._by_id[one].undone = False
                self._mark_undone(event, undone.get("operation_id"), undone.get("correlation_id"), *(undone.get("undone_again") or ()), *(self._deleted.get(one) for one in undone.get("restore_ids") or ()))
            elif not metadata.get("part"):
                self._mark_undone(event, undone.get("operation_id"))
                self._cards_undone(event, undone.get("correlation_id"), item)
        if what == "collection":
            renamed = metadata.get("renamed_from")
            if action == "rename" and renamed and renamed != item:
                for one in self._events:  # what was done under the old name belongs to this collection
                    for files in (one.collections, one.changed):
                        if renamed in files:
                            files.remove(renamed)
                            files.add(item)
            event.collections.add(str(metadata.get("renamed_to") or item))
            if action in ("create", "delete", "rename"):
                event.kinds.add("collection")
                event.collection_gone |= action == "delete"
            if action != "undo":  # what the undo did to the cards has a line of its own
                self._count(event, entry, place)
                if action not in ("create", "delete", "rename") and (event.added or event.removed or event.moved or "edited" in event.kinds):
                    event.changed.add(item)
        elif what in ("storage", "storage_image"):
            event.collections.add(item.partition("/")[0])
            event.kinds.add("storage")
            if what == "storage" and action == "delete":
                event.storage_gone = item.partition("/")[2]
        elif what in ("deck", "deck_folder"):
            event.kinds.add("deck")
            new = (entry.get("after") or {}).get("deck" if what == "deck" else "folder")
            new = new if isinstance(new, str) else item  # after a move or with another name
            names = event.decks if what == "deck" else event.folders
            if item != new:
                self._deck_cards.update({new + deck[len(item):]: self._deck_cards.pop(deck) for deck in list(self._deck_cards)
                                         if deck == item or (what == "deck_folder" and deck.startswith(item + "/"))})
                if item in names:
                    names.remove(item)
            if new not in names and len(names) < 20:
                names.append(new)
            if what == "deck":
                self._see_cards(event, new, entry)
            if metadata.get("suggestion"):
                event.suggestion = str(metadata["suggestion"])
            if metadata.get("restore_id"):
                event.restore_ids.append(str(metadata["restore_id"]))
                self._deleted[str(metadata["restore_id"])] = event.id
        elif what in _UPDATES:
            event.kinds.add("update")
            event.by_hand = event.by_hand or what == "catalog_overlay"
            event.fetched = event.fetched or what == "catalog"
            if what == "banlist":
                event.kinds.add("banlist")
                sides = (self._full(entry) if (metadata.get("stats") or {}).get("truncated") else None) or entry
                event.ban_cards += len({key for side in ("before", "after") for key in sides.get(side) or () if str(key).startswith("cards/")})
        elif what in _SETTINGS:
            event.kinds.add("settings")
        elif what == "purchase":
            event.kinds.add("bought" if action == "create" else "money")
        elif metadata.get("operation_id"):  # the ledger, whatever it calls the record
            self._of_ledger(event, entry, metadata)

    def _see_cards(self, event: Event, deck: str, entry: Dict[str, Any]) -> None:
        """Remember the cards of a deck, also for the entries that only name it: notes, a move, another name."""
        before, after = entry.get("before") or {}, entry.get("after") or {}
        sections = after if isinstance(after.get("main"), list) else before
        if isinstance(sections.get("main"), list):
            try:
                self._deck_cards[deck] = array("q", sections["main"]), array("q", sections.get("extra") or [])
            except (TypeError, OverflowError):  # no card numbers
                return
        if deck in self._deck_cards and deck in event.decks:
            event.deck_cards[deck] = self._deck_cards[deck]

    def _mark_undone(self, undo: Event, *ids: Any) -> None:
        for one in ids:
            event = self._by_id.get(self._ledger.get(one) or one) if isinstance(one, str) else None
            if event is not None:
                event.undone = True
                undo.undid_cards = undo.undid_cards or event.about_cards
                self._undoes_correction(undo, event)

    def _cards_undone(self, undo: Event, event_id: Any, collection: str) -> None:
        """An event that changed several collections is undone when each of them is."""
        event = self._by_id.get(event_id) if isinstance(event_id, str) else None
        if event is not None:
            event.changed.discard(collection)
            event.undone = not event.changed
            self._undoes_correction(undo, event)

    def _undoes_correction(self, undo: Event, event: Event) -> None:
        """What an undo did stands in the log before the line that says what it undoes: count it again."""
        if not event.corrected or undo.corrected:
            return
        undo.corrected = True
        entries, undo.lines_at = undo.lines_at, []
        undo.added = undo.removed = undo.moved = undo.altered = undo.more_cards = 0
        undo.cards.clear()
        undo.kinds.difference_update(("added", "removed", "moved", "edited"))
        for place in entries:
            self._count(undo, self._entry_at(undo, place), place)

    def _of_ledger(self, event: Event, entry: Dict[str, Any], metadata: Mapping[str, Any]) -> None:
        event.ledger_ids.append(str(metadata["operation_id"]))
        self._ledger[str(metadata["operation_id"])] = event.id
        event.kinds.add("money")
        name = str((metadata.get("ledger") or {}).get("name") or "")
        if metadata.get("undoes") or name == "undo":
            event.kinds.add("undo")
            self._mark_undone(event, metadata.get("undoes"))
            return
        event.names.add(name)
        if name in _OPENINGS:
            event.kinds.add("opened")
        corrects = entry.get("operation") in _CORRECTIONS  # then its purchase or sale is only written again
        for key, record in (entry.get("after") or {}).items():
            if not isinstance(record, Mapping):
                continue
            if record.get("type") == "open":
                self._products[key.partition("/")[2]] = next(
                    (str(line["item"].get("label") or "") for line in record.get("lines") or [] if line.get("item")), "")
            event.product = event.product or self._products.get(key.partition("/")[2]) or self._products.get(str(record.get("opening_id"))) or ""
            if key.startswith("tx/") and not corrects:
                if record.get("type") in ("buy", "sell") and len(event.deals) < 3:
                    event.deals.append(_deal(record))
                event.kinds.update({"buy": {"bought"}, "sell": {"sold"}, "open": {"opened"}}.get(str(record.get("type")), ()))

    def _full(self, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            return self.log.load_blob(entry)
        except (OSError, ValueError):
            logger.warning("History: the complete change of %s cannot be read", entry.get("id"))
            return None

    @staticmethod
    def _entry_at(event: Event, place: Tuple[str, int]) -> Dict[str, Any]:
        with open(place[0], "rb") as handle:
            handle.seek(place[1])
            entry = orjson.loads(handle.readline())
        if event.id not in (entry.get("correlation_id"), entry.get("id")):
            raise ValueError("another entry stands there")  # the log was replaced a moment ago
        return entry

    def _changes(self, entry: Dict[str, Any], corrected: bool) -> Tuple[Dict[str, Mapping[str, Any]], List[Line]]:
        """The stacks an entry of the log is about, and what happened to their copies."""
        before, after = _rows(entry.get("before")), _rows(entry.get("after"))
        if ((entry.get("metadata") or {}).get("stats") or {}).get("truncated"):
            full = self._full(entry) or {}
            before, after = _rows(full.get("before")) or before, _rows(full.get("after")) or after
        if not before and not after:
            return {}, lines_of_old(entry.get("after")) if entry.get("source") == "legacy" else []
        return {**before, **after}, lines_between(before, after, corrected)

    def _count(self, event: Event, entry: Dict[str, Any], place: Tuple[str, int]) -> None:
        event.corrected = event.corrected or entry.get("operation") in _CORRECTIONS
        rows, lines = self._changes(entry, event.corrected)
        if lines:
            event.lines_at.append(place)
        for kind, copies, row, _ in lines:
            if kind == "changed":
                event.altered += copies
            else:
                setattr(event, kind, getattr(event, kind) + copies)
            event.kinds.add("edited" if kind == "changed" else kind)
            if kind in ("added", "moved"):
                where = row.get("storage_location")
                if rows and where and where not in event.storages and len(event.storages) < 6:
                    event.storages.append(str(where))
            self._card(event, row, kind, copies)
        if not lines and rows:  # the same copies with another price, value or date
            event.kinds.add("edited")
            for row in rows.values():
                self._card(event, row, "changed", 0)

    @staticmethod
    def _card(event: Event, row: Mapping[str, Any], kind: str, copies: int) -> None:
        card_id, image_id = row.get("card_id"), row.get("image_id")
        if not isinstance(card_id, int):
            return
        key = (card_id, image_id if isinstance(image_id, int) else None)
        known = event.cards.get(key)
        if known is None:
            if len(event.cards) >= CARDS_KEPT:
                event.more_cards += 1
                return
            known = event.cards[key] = [str(row.get("name") or card_id), 0, 0, 0, 0]
        known[1 + CHANGES.index(kind)] += copies

    # ------------------------------------------------------------------ questions
    def warm(self) -> None:
        """Read the log in the background, so the first page does not wait for it (1.4 s for 100,000 entries)."""
        def read() -> None:
            try:
                self.get("")
            except OSError as exc:
                logger.warning("History: the log could not be read yet: %s", exc)

        threading.Thread(target=read, name="history-events", daemon=True).start()

    def page(self, *, kind: Optional[str] = None, collection: Optional[str] = None, before: Optional[str] = None,
             limit: int = 50, only_cards: bool = False) -> Page:
        """Events from the newest on, and whether there are more. ``before``: the last one of the page before.
        ``only_cards``: without a ``kind``, leave out and count what is not about cards."""
        with self._lock:
            self._refresh()
            end = len(self._events)
            if before is not None:
                last = self._by_id.get(before)
                if last is None:
                    raise KeyError(before)
                end = bisect_left(self._events, _place(last), key=_place)
            found: List[Event] = []
            hidden: Counter = Counter()
            since: Counter = Counter()  # the last one found; they belong to the page of the next one
            for at in range(end - 1, -1, -1):
                event = self._events[at]
                if not event.fits(kind, collection):
                    continue
                if only_cards and kind is None and not event.about_cards:
                    since[event.hidden_as] += 1
                    continue
                if len(found) == limit:
                    return Page(found, True, dict(hidden))
                found.append(event)
                hidden.update(since)
                since.clear()
            return Page(found, False, dict(hidden + since))

    def get(self, event_id: str) -> Optional[Event]:
        with self._lock:
            self._refresh()
            return self._by_id.get(event_id)

    def lines(self, event: Event) -> List[Line]:
        """What happened to its copies, read from the log again. At most ``CARDS_KEPT`` lines of each kind."""
        found: List[Line] = []
        for place in list(event.lines_at):
            try:
                found += self._changes(self._entry_at(event, place), event.corrected)[1]
            except (OSError, ValueError, TypeError, AttributeError):
                logger.warning("History: cards of the event %s cannot be read again", event.id)
        return joined(found, CARDS_KEPT)

    def totals(self, starts: Sequence[str], collection: Optional[str] = None) -> List[Tuple[int, int]]:
        """Copies added and removed from each of ``starts`` (ascending, as in the log) to the next one."""
        out = [[0, 0] for _ in starts]
        with self._lock:
            self._refresh()
            at = len(starts) - 1
            for event in reversed(self._events):
                while at >= 0 and event.at < starts[at]:
                    at -= 1
                if at < 0:
                    break
                if (event.added or event.removed) and (not collection or collection in event.collections):
                    out[at][0] += event.added
                    out[at][1] += event.removed
        return [(added, removed) for added, removed in out]


def _place(event: Event) -> Tuple[str, str]:
    return event.at, event.id


history_events = HistoryEvents()
