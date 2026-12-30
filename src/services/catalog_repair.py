"""Corrects faults that are already in the card databases, the local edits and the collections (docs/Catalog.md).

It runs at the end of every catalog update. :mod:`catalog_faults` decides; here the decisions are applied:

1. **Look** at all collections and local edits. A correction that would join stacks with different details becomes a
   question, and so do very many corrections of owned printings at once.
2. **Card databases and local edits**, one language after the other: the corrected code or rarity, one spelling per
   rarity, no text where a rarity belongs, no rarity that two sources contradict and nothing uses, no doubled printings. A printing that is owned gets the id it has in the
   collection, and is added if a list has it: so the collections need no change for that.
3. **Collections**, each as one operation with its own journal (``operations.py``). Purchases, sales and openings of a
   corrected printing change in the same operation; import drafts, scans and prices follow (``printing_moves.py``).

Every file is replaced as a whole and is valid with the old and with the new state of the others, so it can stop
anywhere; the next run does the rest. The result depends only on the files and the lists, not on time or device: two
devices with a shared folder write the same. What a repair changes is noted in ``data/catalog/repairs/<id>/``: of the card
databases the cards it touches, as they were and as they are then; of the own changes a copy; of a collection what is
different from the file as it is then. Undo puts that back; what was changed since is taken back piece by piece. An undone or refused correction is
never made again.
"""

from __future__ import annotations

import copy
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zlib
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Callable, Container, Dict, FrozenSet, Iterable, Iterator, List, Mapping, Optional, Set, Tuple

from src.core import rarities
from src.core.audit import audit
from src.core.file_locks import lock_for
from src.core.models import ApiCard, Collection
from src.core.persistence import PersistenceManager, exclusive_files, moving_files, persistence
from src.core.stack_cost import entry_cost
from src.core.utils import generate_variant_id
from src.services import catalog_base, catalog_faults, catalog_migration, catalog_overlay
from src.services.catalog_base import Packed
from src.services.catalog_by_hand import TYPED_SET, ByHand, printing
from src.services.catalog_faults import ASK, FINE, FIX, Lists, Target, Verdict, entry_id, printing_id
from src.services.catalog_printings import card_key
from src.services.collection_editor import CollectionEditor
from src.services.ledger.journal import JournalError
from src.services.ledger.service import ConflictError
from src.services.offload import Check, io_bound, stoppable, to_the_end, without_collector
from src.services.printing_moves import Move, Moves, drafts_lock, files_back, files_follow, ledger_changes, ledger_entry, scans_by
from src.services.sources import SourceError, iso, now, read_json, read_original, write_atomic, write_json

logger = logging.getLogger(__name__)

RULES = 5  # raise it when the rules change, so that everything is looked at again
KEEP_REPAIRS = 10  # with copies of the files; the first one stays for good
ASK_AT_MOST = 500  # cards per run that Yugipedia is asked about, ten per request
OWNED_AT_MOST = 25  # corrections of owned printings and of names of owned cards in one run; with more the owner is asked once
BACKED_AT_MOST = 100  # the same for what all three sources back, and for texts and types
WRONG_AT_MOST = 200  # printings of a card database that go as wrong in one run; with more the lists are wrong
LEFT_AT_MOST = 50  # cards that are left alone; with more of them something is wrong with the repair itself
NAME = "Catalog repair"
STORE = "catalog_repair"
RawCard = Dict[str, Any]
Key = Tuple[int, str, str]  # card, set code, rarity as they are written now
READ = {"G", "F", "I", "S", "P", "E"}  # letters that the older scanner put into codes; any other form was typed or misread
CORRECTED = "corrected"  # decision: an entry by hand that was corrected without a question; entered again, it stays
# Folders of the data folder that are read or rebuilt by the catalog itself, or are only a record of the past.
NOT_REFERENCES = {"db", "catalog", "catalog_update", "sources", "collections", "changelogs", "audit", "decks", "images",
                  "backups", "operations", "sets", "banlists", "flags", "image_cache", "img",
                  "ledger"}
_ID = re.compile(rb"\b(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b")
NOT_COUNTED = {"id", "missing", "confirmed"}  # inner ids and additions: nothing that people see as a correction
BUSY = "The catalog is being checked at the moment. Try again in a few minutes"
CHANGED = "its copies were changed since, so look at it again"
ALIKE = "these copies look exactly like ones you kept, so they cannot be told apart; give them another storage position, then answer again"
UNTIL = "The undo works until one of the corrected cards is changed"


class RepairRefused(RuntimeError):
    """The repair, or its undo, was not applied to this file and changed nothing in it."""


class TooManyRefused(RepairRefused):
    """So many cards cannot be corrected that the repair itself must be wrong: nothing is written in any language."""


@dataclass
class Use:
    """A printing in collections and local edits."""

    name: str = ""
    languages: Set[str] = field(default_factory=set)
    copies: int = 0
    ids: Set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Home:
    """The card to which a printing belongs that is stored with another one."""

    card_id: int
    name: str
    image: Optional[int]
    change: str  # the id of this correction
    always: bool = False  # the owner agreed to join stacks


@dataclass
class Findings:
    corrections: Dict[Key, Target]
    verdicts: Dict[Key, Verdict]
    always: Set[Key]  # the owner agreed to join stacks
    used: Set[str]  # ids that other files refer to, as they will be
    only_linked: Set[str]  # of those the ones that nothing but a stated product names; it follows by the name of the printing
    alone: Set[str]  # of those the ones that may not be joined: other collections have them too
    questions: List[Dict[str, Any]]
    owned: Dict[int, Dict[Tuple[str, str, Optional[int]], str]]  # per card the printings as they will be, with their id
    owned_ids: Set[str]
    collections: Dict[str, List[Dict[str, Any]]]  # per file what changes
    decided: Mapping[str, Any]
    missing: Dict[int, List[RawCard]]  # owned, on a list
    moved: Set[Key] = field(default_factory=set)  # printings whose copies are corrected; their files follow with the collection
    movers: Dict[Tuple[int, str], Set[str]] = field(default_factory=lambda: defaultdict(set))  # old id: the collections with it
    right: Dict[Tuple[int, str, str, str], Key] = field(default_factory=dict)  # see :func:`correct_collection`
    stacks: Dict[Tuple[int, str], Set[Target]] = field(default_factory=lambda: defaultdict(set))  # id: what stacks with it are called
    left: Mapping[int, "Refusal"] = field(default_factory=dict)  # cards that stay as they are everywhere
    refused: Dict[int, "Refusal"] = field(default_factory=dict)  # further ones, found in the collections
    imported: Mapping[Tuple[str, int, str], List[Any]] = field(default_factory=dict)  # language, card, field: local values nobody typed
    by_hand: ByHand = field(default_factory=ByHand)
    homes: Dict[Key, Home] = field(default_factory=dict)  # copies that go to another card
    waits: Set[int] = field(default_factory=set)  # cards whose names and other values stay for now
    renamed: Set[int] = field(default_factory=set)  # cards that get the name of another card
    spoken: Dict[Tuple[Key, str], List["Said"]] = field(default_factory=dict)  # answers about some stacks of a printing
    answered: Dict[Key, "Said"] = field(default_factory=dict)  # answers about all of them; they are in ``corrections`` too
    heeded: Dict[str, Mapping[str, Any]] = field(default_factory=dict)  # these answers as they are stored; each counts for one run
    notes: Dict[str, Tuple[Mapping[str, Any], Mapping[str, Any]]] = field(default_factory=dict)  # decisions, before and now
    slips: Set[str] = field(default_factory=set)  # corrections that all three sources agree on; if somebody enters such a printing again, it stays


# A stack as somebody saw it: collection, inner id, storage, position; condition, edition, number, date, scan.
Stack = Tuple[Any, ...]


@dataclass(frozen=True)
class Said:
    """An answer about copies, for the stacks that the person saw and for no others."""

    change: str
    target: Target
    language: str
    seen: "Counter[Stack]"


def stack_of(filename: str, variant: Any, entry: Any) -> Stack:
    return (filename, variant.variant_id, entry.storage_location or "", entry.storage_position or "", entry.condition, entry.first_edition,
            entry.quantity, entry.purchase_date or "", entry.scanned_at or "")


def _stacks(collections: Mapping[str, Collection]) -> Dict[Tuple[Key, str], "Counter[Stack]"]:
    found: Dict[Tuple[Key, str], Counter[Stack]] = defaultdict(Counter)
    for filename, collection in collections.items():
        for card in collection.cards:
            for variant in card.variants:
                for entry in variant.entries:
                    found[(card.card_id, variant.set_code, variant.rarity), entry.language][stack_of(filename, variant, entry)] += 1
    return found


def _copies(stacks: "Counter[Stack]") -> int:
    return sum(stack[6] * count for stack, count in stacks.items())


def _still(seen: Iterable[Iterable[Any]], rest: "Counter[Stack]") -> List[Stack]:
    """Which of the seen stacks are there, taken out of ``rest``. One that was only moved to another place counts."""
    found, gone = [], []
    for stack in map(tuple, seen):
        (found if rest[stack] else gone).append(stack)
        rest[stack] -= bool(rest[stack])
    for stack in gone:
        moved = next((other for other in sorted(rest) if rest[other] and (other[0], *other[4:]) == (stack[0], *stack[4:])), None)
        if moved:
            found.append(moved)
            rest[moved] -= 1
    return found


def _is_open(question: Mapping[str, Any], decided: Mapping[str, Any]) -> bool:
    """Without an answer, or with one that was carried out before the question came again."""
    decision = decided.get(question["id"])
    return decision is None or bool(decision.get("done"))


def _of(refused: Mapping[int, "Refusal"]) -> str:
    """The first of them, for a message."""
    card_id, refusal = next(iter(refused.items()))
    return f"Card {card_id}: {refusal.reason}"


@dataclass(frozen=True)
class Refusal:
    """Why one card cannot be corrected, in words for the owner. The others are, and this one becomes a question."""

    name: str
    reason: str
    set_code: str = ""
    rarity: str = ""
    wanted: Optional[Target] = None  # what the correction would have made of this printing


def _unexpected(failed: Dict[int, Refusal], card_id: int, name: Optional[str], error: Exception, code: Optional[str] = None,
                rarity: Optional[str] = None) -> None:
    """Note the card, so that the others go on without it. With too many the mistake is not in the cards."""
    logger.error("Card %s could not be looked at for the correction: %r", card_id, error, exc_info=None if failed else error)
    failed[card_id] = Refusal(name or "", f"an unexpected error came up ({type(error).__name__})", code or "", rarity or "")
    if len(failed) > LEFT_AT_MOST:
        raise TooManyRefused(f"More than {LEFT_AT_MOST} cards could not be corrected. {_of(failed)}")


def _same(rarity: Optional[str]) -> str:
    found = rarities.find(rarity)
    return (found.name if found else rarity or "").lower()


def _digest(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as handle:
            found = hashlib.sha256()
            for part in iter(lambda: handle.read(1 << 20), b""):
                found.update(part)
            return found.hexdigest()
    except FileNotFoundError:
        return None


def _without_junk(queue: Any) -> Any:
    """The review queue without the candidates whose rarity is none."""
    items = queue.get("items") if isinstance(queue, dict) else None
    if not isinstance(items, list):
        return queue
    return {**queue, "items": [{**item, "candidates": [c for c in item.get("candidates") or [] if not rarities.is_junk(c.get("rarity"))]}
                               if isinstance(item, dict) else item for item in items]}


def totals(what: Any) -> Tuple[int, float]:
    """Copies and their cost, of a collection or of one of its cards."""
    entries = [e for c in getattr(what, "cards", [what]) for v in c.variants for e in v.entries]
    return sum(e.quantity for e in entries), round(sum(entry_cost(e).total for e in entries), 2)


def correct_collection(collection: Collection, corrections: Mapping[Key, Target], always: Set[Key], alone: Set[str],
                       decided: Mapping[str, Any], right: Mapping[Tuple[int, str, str, str], Key] = MappingProxyType({}),
                       left: Container[int] = (), failed: Optional[Dict[int, Refusal]] = None,
                       homes: Mapping[Key, Home] = MappingProxyType({}),
                       spoken: Mapping[Tuple[Key, str], List[Said]] = MappingProxyType({}),
                       answered: Mapping[Key, Said] = MappingProxyType({}), filename: str = "") -> Tuple[List[Dict[str, Any]], Set[Key], List[Move]]:
    """Apply the corrections to a loaded collection. Returns what was done, the keys that could not be done, and the
    printings that have another id now. ``right``: card, inner id, code and rarity of stacks that have the right name
    already, but share the inner id of a corrected one; they get the new id with it, because their purchases do. ``left``: cards that
    stay as they are. ``failed`` takes the cards with an unexpected error; the collection is of no use then. ``homes``:
    printings that go to another card. ``spoken`` and ``answered``: what the owner said about some or all
    stacks of a printing; a stack that was added or changed since stays as it is."""
    moves: Dict[Tuple[int, str], Move] = {}
    done: List[Dict[str, Any]] = []
    held: Set[Key] = set()

    def correct(card: Any) -> None:
        for variant in list(card.variants):
            key = (card.card_id, variant.set_code, variant.rarity)
            target, said = corrections.get(key), answered.get(key)
            if said and any(count > said.seen[stack] for stack, count in Counter(stack_of(filename, variant, e) for e in variant.entries).items()):
                continue
            if target is None and (card.card_id, variant.variant_id, *key[1:]) in right:
                key, target = right[card.card_id, variant.variant_id, *key[1:]], key[1:]
            if target is None:
                continue
            was, copies, new_id = (variant.set_code, variant.rarity), variant.total_quantity, generate_variant_id(card.card_id, *target, variant.image_id)
            move = Move(card.card_id, variant.variant_id, new_id, *target, *was)
            if CollectionEditor.correct_printing(collection, card.card_id, variant.variant_id, new_id, *target,
                                                 join="always" if key in always else "equal"):
                done.append({"id": said.change if said else printing_id(*key), "kind": "owned", "card_id": card.card_id, "name": card.name,
                             "from": list(was), "to": list(target), "copies": copies})
                moves[card.card_id, move.old_id] = move
            else:
                held.add(key)
        for variant in list(card.variants) if spoken else ():
            for language in sorted({e.language for e in variant.entries}):
                key = (card.card_id, variant.set_code, variant.rarity)
                for said in spoken.get((key, language), ()):
                    here = [(e, stack_of(filename, variant, e)) for e in variant.entries if e.language == language]
                    there = Counter(stack for _, stack in here)
                    moving = [e for e, stack in here if there[stack] <= said.seen[stack]]
                    if not moving:
                        continue
                    new_id = variant.variant_id if said.target == key[1:] else generate_variant_id(card.card_id, *said.target, variant.image_id)
                    copies = CollectionEditor.correct_stacks(collection, card.card_id, variant.variant_id, moving, new_id, *said.target, said.language)
                    was, now = ({"set_code": code, "rarity": rarity, "language": spoken_in} for code, rarity, spoken_in in (
                        (*key[1:], language), (*said.target, said.language)))
                    done.append({"id": said.change, "kind": "owned", "card_id": card.card_id, "name": card.name, "copies": copies, "from": was, "to": now})
        groups: Dict[Tuple[Any, ...], List[Any]] = defaultdict(list)
        for variant in card.variants:
            if variant.set_code:
                groups[(variant.set_code, variant.rarity, variant.image_id)].append(variant)
        for (code, rarity, image), same in groups.items():
            change_id = entry_id("join", card.card_id, code, rarity, image)
            if len(same) < 2 or change_id in decided:
                continue
            rule = generate_variant_id(card.card_id, code, rarity, image)
            keep = min((v.variant_id for v in same), key=lambda i: (i != rule, i))
            for variant in same:
                if variant.variant_id == keep or variant.variant_id in alone:
                    continue
                copies, old_id = variant.total_quantity, variant.variant_id
                if CollectionEditor.correct_printing(collection, card.card_id, variant.variant_id, keep, code, rarity, join="equal"):
                    done.append({"id": change_id, "kind": "joined", "card_id": card.card_id, "name": card.name,
                                 "from": [code, rarity], "to": [code, rarity], "copies": copies})
                    moves[card.card_id, old_id] = Move(card.card_id, old_id, keep, code, rarity, code, rarity)

    for card in collection.cards:
        if card.card_id in left:
            continue
        try:
            correct(card)
        except Exception as exc:
            if failed is None:
                raise
            _unexpected(failed, card.card_id, card.name, exc)
    for card in list(collection.cards) if homes else ():
        for variant in list(card.variants):
            key = (card.card_id, variant.set_code, variant.rarity)
            home = homes.get(key)
            if home is None or card.card_id in left:
                continue
            old_id, copies, old_image = variant.variant_id, variant.total_quantity, variant.image_id
            new_id = CollectionEditor.move_to_card(
                collection, card.card_id, old_id, home.card_id, home.name, generate_variant_id(home.card_id, *key[1:], home.image),
                home.image, join="always" if home.always else "equal")
            if new_id:
                done.append({"id": home.change, "kind": "owned", "card_id": home.card_id, "name": home.name, "from": {"card": card.card_id},
                             "to": {"card": home.card_id}, "copies": copies, "reason": f"{variant.set_code} and the name belong to this card"})
                moves[card.card_id, old_id] = Move(card.card_id, old_id, new_id, *key[1:], *key[1:], to_card=home.card_id,
                                                   old_image=old_image, new_image=home.image)
            else:
                held.add(key)
    return done, held, list(moves.values())


class LanguageRepair:
    """One language: a new base and new local edits from the present ones. Pure; :meth:`check` compares the result."""

    def __init__(self, language: str, base: Packed, view: Packed, overlay: Optional[Mapping[str, Any]], found: Findings,
                 lists: Lists, upstream: Mapping[int, RawCard], records: Mapping[int, Mapping[str, Any]], check: Check):
        self.language, self.base, self.view, self.found, self.lists = language, base, view, found, lists
        self.upstream, self.records, self.stop = upstream, records, check
        self.old_overlay = overlay or {}
        self.overlay = {**self.old_overlay, "cards": dict(self.old_overlay.get("cards") or {})}
        self.changes: List[Dict[str, Any]] = []
        self.dropped: Set[str] = set()  # ids of wrong printings whose right one is there already
        self.pages: List[Dict[str, Any]] = []  # typed Cardmarket pages that yield to the one of the right printing
        self.fields: Dict[int, Dict[str, Any]] = {}  # values that take the place of a removed local edit
        self.new_base = Packed()
        self.names: Dict[Tuple[int, str, str], str] = {}
        self.wrong: Set[Tuple[int, str, str]] = set()  # printings of the base whose rarity two sources contradict
        self.failed: Dict[int, Refusal] = {}  # an unexpected error with this card, so the others go on without it

    def change(self, kind: str, change_id: str, card: Mapping[str, Any], before: Any, after: Any, reason: str) -> bool:
        if change_id in self.found.decided and self.found.decided[change_id].get("decision") != "applied":
            return False
        self.changes.append({"id": change_id, "kind": kind, "card_id": card["id"], "name": card.get("name"),
                             "from": before, "to": after, "reason": reason})
        return True

    def run(self) -> "LanguageRepair":
        self._rename_rarities()
        self._find_wrong()
        for cid, entry in list(self.overlay["cards"].items()):
            card = self.view.get(int(cid))
            if card is not None and not entry.get("deleted") and int(cid) not in self.found.left:
                try:
                    new = self._edits(card, copy.deepcopy(dict(entry)))
                except Exception as exc:
                    _unexpected(self.failed, int(cid), card.get("name"), exc)
                    continue
                if new != entry:
                    self.overlay["cards"][cid] = new
        doubled = {i for i, n in Counter(self.base.ids).items() if n > 1}
        for number, card in enumerate(self.base):
            if number % 500 == 0:
                self.stop()
            if card["id"] not in doubled and card["id"] not in self.found.left and card["id"] not in self.failed:
                try:
                    card = self._card(card)
                except Exception as exc:
                    _unexpected(self.failed, card["id"], card.get("name"), exc)
            self.new_base.append(card)
        self.overlay["cards"] = {cid: e for cid, e in self.overlay["cards"].items()
                                 if e or cid in (self.old_overlay.get("cards") or {}) and e == self.old_overlay["cards"][cid]}
        return self

    def _rename_rarities(self) -> None:
        """Other spellings in the base, set by set: their lists are read once."""
        odd = {(prefix, s["set_code"].strip().upper(), card["id"], s["set_rarity"])
               for card in self.base for s in card.get("card_sets") or [] if (s.get("set_code") or "").strip() and s.get("set_rarity")
               and s["set_rarity"] not in rarities.BY_NAME and rarities.find(s["set_rarity"])
               for prefix in [catalog_faults.prefix_of(s["set_code"].strip().upper())]}
        for _, code, card_id, rarity in sorted(odd):
            name = catalog_faults.right_name(rarity, *self.lists.rarities(card_id, code))
            if name:
                self.names[(card_id, code, rarity)] = name

    def _find_wrong(self) -> None:
        """Rarities of the base that are a slip of one source, set by set: their lists are read once."""
        rows: Dict[str, Dict[Tuple[int, str], Set[str]]] = defaultdict(lambda: defaultdict(set))
        for card in self.base:
            for s in card.get("card_sets") or []:
                code = (s.get("set_code") or "").strip().upper()
                if code and s.get("set_rarity"):
                    rows[catalog_faults.prefix_of(code)][card["id"], code].add(s["set_rarity"])
        for prefix in sorted(rows):
            self.stop()
            for (card_id, code), names in rows[prefix].items():
                # The code keeps a printing: a right one that is there already.
                if len(names) > 1 and {_same(r) for r in self.lists.possible(card_id, code)} & {_same(r) for r in names}:
                    self.wrong |= {(card_id, code, name) for name in names if self.lists.is_wrong(card_id, code, name)}
        if len(self.wrong) > WRONG_AT_MOST:
            logger.warning("%s: %d printings look wrong; none of them is taken out", self.language, len(self.wrong))
            self.wrong = set()

    # local edits ---------------------------------------------------------------

    def _edits(self, card: RawCard, entry: Dict[str, Any]) -> Dict[str, Any]:
        cid = card["id"]
        upstream = self.upstream.get(cid)
        for name, mine, theirs, reason, change_id in list(new_values(self.language, cid, entry, upstream, self.records.get(cid), self.found)):
            if cid not in self.found.waits and self.change("value", change_id, card, {name: mine}, {name: theirs}, reason):
                del entry["fields"][name]
                self.fields.setdefault(cid, {})[name] = theirs
        if "fields" in entry and not entry["fields"]:
            del entry["fields"]
        own = entry.get("card")
        if own is not None and upstream and cid in self.base and all(
                own.get(k) in (None, "", []) and upstream.get(k) in (None, "", []) or own.get(k) == upstream.get(k)
                for k in catalog_overlay.EDITABLE_CARD_FIELDS):
            if self.change("card", entry_id("card", cid), card, "local copy", "official card", "nothing differs from the official card"):
                del entry["card"]
                self.fields.setdefault(cid, {}).update({k: upstream.get(k) for k in catalog_overlay.EDITABLE_CARD_FIELDS if k in upstream})
        if entry.get("variants"):
            entry["variants"] = self._added(card, entry["variants"])
            if not entry["variants"]:
                del entry["variants"]
        return entry

    def _added(self, card: RawCard, ops: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        cid, first = card["id"], _first_image(card)

        def at(data: Mapping[str, Any]) -> Tuple[Any, ...]:
            return data.get("set_code") or "", data.get("set_rarity"), data.get("card_image_id") or first

        # Listed ones, and added ones that stay as they are, also if they come later.
        there = {at(s) for s in card.get("card_sets") or [] if (ops.get(s.get("variant_id")) or {}).get("op") != "add"} | {
            at(op["data"]) for op in ops.values() if op["op"] == "add" and op.get("data")
            and (cid, op["data"].get("set_code"), op["data"].get("set_rarity")) not in self.found.corrections}
        out: Dict[str, Any] = {}
        pages: List[Tuple[Tuple[Any, ...], Key, str]] = []
        for vid, op in ops.items():
            data = op.get("data") or {}
            if op["op"] != "add" or not data.get("set_code"):
                out[vid] = dict(op)
                continue
            key = (cid, data["set_code"], data["set_rarity"])
            image = data.get("card_image_id") or first
            target, verdict = self.found.corrections.get(key), self.found.verdicts.get(key, Verdict(FINE))
            new_id, op = vid, dict(op)
            said = self.found.answered.get(key)
            if target and self.change("edit", said.change if said else printing_id(*key), card, list(key[1:]), list(target), verdict.reason):
                data = {k: v for k, v in data.items() if k not in ("set_rarity_code", "variant_id")}
                data.update(set_code=target[0], set_rarity=target[1])
                op.update(data=data, origin="repair")
                op.pop("confirmed", None)
                # Without copies, but bought or in an import: it is still found under its id.
                new_id = vid if vid in self.found.used else generate_variant_id(cid, *target, data.get("card_image_id"))
            elif op.get("origin") == "scan" and not op.get("confirmed") and verdict.topic == "listed" and self.change(
                    "confirmed", entry_id("confirmed", *key), card, list(key[1:]), list(key[1:]), "a scan, now on the list of this set"):
                op["confirmed"] = True
            elif rarities.is_junk(data["set_rarity"]) and vid not in self.found.used and not self._in_use(
                    cid, data["set_code"].strip().upper(), data["set_rarity"], vid) and self._has_real(card, ops, data["set_code"]) and self.change(
                    "junk", entry_id("junk", *key, vid), card, list(key[1:]), None, "no rarity, and the real one is known"):
                continue
            elif cid in self.found.renamed - self.found.waits and vid not in self.found.used and printing(*key) not in self.found.by_hand.printings \
                    and self._of_another(cid, data["set_code"].strip().upper()) and not self._in_use(cid, data["set_code"].strip().upper(), data["set_rarity"], vid) \
                    and self.change("wrong", entry_id("wrong", *key, vid), card, list(key[1:]), None, "the code belongs to the card whose name this one had"):
                continue
            place = (data["set_code"], data["set_rarity"], image)
            is_free = vid not in self.found.used or vid in self.found.only_linked - self.found.owned_ids
            if target and is_free and (place in there or place in {at(o["data"]) for o in out.values() if o["op"] == "add"}):
                if data.get("cardmarket_url"):
                    pages.append((place, key, data["cardmarket_url"]))
                self.dropped.add(vid)
                continue  # the catalog has the right one already
            mine = self._owned_id(cid, *place, first)
            taken = {s.get("variant_id") for s in card.get("card_sets") or []} | set(ops) | set(out)
            if mine and mine != new_id and mine not in taken and new_id not in self.found.owned_ids | self.found.used:
                if new_id != vid or self._align(card, vid, mine, place):
                    new_id = mine
            out[new_id if new_id not in out else vid] = op
        for place, key, page in pages:
            self._give_page(card, out, place, key, page, at)
        return self._without_doubles(card, out, first)

    def _give_page(self, card: RawCard, out: Dict[str, Any], place: Tuple[Any, ...], wrong: Key, page: str,
                   at: Callable[[Mapping[str, Any]], Tuple[Any, ...]]) -> None:
        """The page somebody typed in for a wrong printing goes to the right one, which is there already. If that has
        another page, it keeps it, and the history names the one that is not used."""
        added = next((op for op in out.values() if op["op"] == "add" and at(op["data"]) == place), None)
        listed = next((s for s in card.get("card_sets") or [] if at(s) == place and (out.get(s.get("variant_id")) or {}).get("op") != "add"), {})
        has = (added["data"] if added else listed).get("cardmarket_url")
        if has or not (added or listed):
            if has != page:
                self.pages.append({"card_id": card["id"], "from": list(wrong[1:]), "to": list(place[:2]), "kept": has, "not_used": page})
        elif added:
            added["data"] = {**added["data"], "cardmarket_url": page}
        elif listed["variant_id"] in out:
            op = out[listed["variant_id"]]
            out[listed["variant_id"]] = {**op, "data": {**(op.get("data") or {}), "cardmarket_url": page}}
        else:
            vid, mine = listed["variant_id"], self._owned_id(card["id"], *place, _first_image(card))
            if mine and mine not in out and vid not in self.found.owned_ids | self.found.used:
                vid = mine  # as in :meth:`_own_ids`, which leaves edited ones alone
            out[vid] = {"op": "edit", "match": {k: listed.get(k) for k in ("set_code", "set_rarity", "card_image_id")}, "data": {"cardmarket_url": page}}

    def _without_doubles(self, card: RawCard, ops: Dict[str, Any], first: Optional[int]) -> Dict[str, Any]:
        """Printings that somebody or an older version added and that the card has a second time, mostly because a source has
        them by now. The one that is owned stays; one that a purchase or another file names stays in any case."""
        def place(s: Mapping[str, Any]) -> Tuple[Any, ...]:
            return (s.get("set_code") or "").strip().upper(), _same(s.get("set_rarity")), s.get("card_image_id") or first

        # The view leaves a listed printing out while a local one covers it.
        there = {place(s): s.get("variant_id") for s in (self.base.get(card["id"]) or {}).get("card_sets") or []
                 if s.get("variant_id") not in self.old_ops(card["id"])}
        in_use = self.found.owned_ids | self.found.used
        out = dict(ops)
        for vid in sorted(ops, key=lambda v: (v in in_use, v)):  # what nothing uses goes first
            data = ops[vid].get("data") or {}
            if ops[vid]["op"] != "add" or not data.get("set_code") or data.get("cardmarket_url") or vid in self.found.used:
                continue
            same = place(data)
            twins = [other for other, op in out.items() if other != vid and op["op"] == "add" and place(op["data"]) == same]
            # An owned one goes only if the source's can take over its id.
            if (same in there and (vid not in in_use or there[same] not in in_use) or twins and vid not in in_use) and self.change(
                    "double", entry_id("double", card["id"], *same, vid), card, [data["set_code"], data["set_rarity"]],
                    [data["set_code"], data["set_rarity"]], "the same printing twice"):
                del out[vid]
        return out

    def old_ops(self, card_id: int) -> Mapping[str, Any]:
        return ((self.old_overlay.get("cards") or {}).get(str(card_id)) or {}).get("variants") or {}

    @staticmethod
    def _has_real(card: RawCard, ops: Mapping[str, Mapping[str, Any]], set_code: str) -> bool:
        rows = [*(card.get("card_sets") or []), *(op.get("data") or {} for op in ops.values() if op["op"] == "add")]
        return any((s.get("set_code") or "").upper() == set_code.strip().upper() and rarities.find(s.get("set_rarity")) for s in rows)

    def _owned_id(self, card_id: int, code: str, rarity: str, image: Optional[int], first: Optional[int]) -> Optional[str]:
        owned = self.found.owned.get(card_id)
        if not owned:
            return None
        return owned.get((code.upper(), _same(rarity), image)) or (owned.get((code.upper(), _same(rarity), None)) if image == first else None)

    def _align(self, card: RawCard, old: str, new: str, place: Tuple[Any, ...]) -> bool:
        return self.change("id", entry_id("id", card["id"], old, new), card, [*place[:2], old], [*place[:2], new],
                           "the id this printing has in the collections")

    # base ----------------------------------------------------------------------

    def _card(self, card: RawCard) -> RawCard:
        cid = card["id"]
        sets = card.get("card_sets") or []
        new = {**card, **self.fields.get(cid, {})}
        view = self.view.get(cid)
        if view is None or (self.overlay["cards"].get(str(cid)) or {}).get("deleted"):
            return card
        first = _first_image(card) or _first_image(view)
        edits = (self.overlay["cards"].get(str(cid)) or {}).get("variants") or {}
        added = [o["data"] for o in edits.values() if o["op"] == "add"]
        real = {(s.get("set_code") or "").upper() for s in [*sets, *added] if rarities.find(s.get("set_rarity"))}
        kept: List[RawCard] = []
        places: Dict[Tuple[Any, ...], int] = {}
        for s in sets:
            code, vid = (s.get("set_code") or "").strip().upper(), s.get("variant_id")
            here = [s.get("set_code"), s.get("set_rarity")]
            if vid not in edits:
                name = self.names.get((cid, code, s.get("set_rarity") or ""))
                if name and self.change("spelling", entry_id("spelling", cid, *here), card, here, [here[0], name], "one name per rarity"):
                    s = {k: v for k, v in s.items() if k != "set_rarity_code"} | {"set_rarity": name}
                elif rarities.is_junk(here[1]) and (code in real or self._of_another(cid, code)) and not self._in_use(cid, code, here[1], vid) and self.change(
                        "junk", entry_id("junk", cid, *here, vid), card, here, None, "no rarity, and the real one is known" if code in real else "no rarity, and the code belongs to another card"):
                    continue
                elif (cid, code, here[1]) in self.wrong and printing(cid, code, here[1]) not in self.found.by_hand.printings and not self._in_use(cid, code, here[1], vid) and self.change(
                        "wrong", entry_id("wrong", cid, *here, vid), card, here, None, "two sources list only another rarity"):
                    continue
            place = (code, _same(s.get("set_rarity")), s.get("card_image_id") or first, "" if code else s.get("set_name"))
            twin = places.get(place)
            if twin is not None and vid not in edits and kept[twin].get("variant_id") not in edits:
                other = kept[twin]
                both = {vid, other.get("variant_id")} & (self.found.owned_ids | self.found.used)
                if len(both) < 2 and self.change("double", entry_id("double", cid, *here, vid, other.get("variant_id")), card, here,
                                                 here, "the same printing twice"):
                    if vid in both:
                        kept[twin] = {**other, "variant_id": vid}
                    continue
            places.setdefault(place, len(kept))
            kept.append(s)
        self._own_ids(card, view, first, kept, edits, places)
        if kept != sets:
            new["card_sets"] = kept
        return new if new != card else card

    def _of_another(self, cid: int, code: str) -> bool:
        """Whether the lists have this code with another card."""
        return ((self.lists.of(catalog_faults.prefix_of(code)).get(code) or {}).get("card_id") or cid) != cid

    def _in_use(self, cid: int, code: str, rarity: str, vid: Optional[str]) -> bool:
        """Owned, or named by a purchase, a scan or a question of Review: it stays until nothing uses it."""
        return vid in self.found.used or any(k[:2] == (code, rarity.lower()) for k in self.found.owned.get(cid) or ())

    def _own_ids(self, card: RawCard, view: RawCard, first: Optional[int], kept: List[RawCard], edits: Mapping[str, Any],
                 places: Mapping[Tuple[Any, ...], int]) -> None:
        cid = card["id"]
        if cid not in self.found.owned:
            return
        taken = {s.get("variant_id") for s in kept} | set(edits)
        for n, s in enumerate(kept):
            vid, code = s.get("variant_id"), (s.get("set_code") or "").strip()
            if vid in edits or vid in self.found.owned_ids or vid in self.found.used or not code:
                continue
            mine = self._owned_id(cid, code, s.get("set_rarity") or "", s.get("card_image_id") or first, first)
            if mine and mine not in taken and self._align(card, vid, mine, (code, s.get("set_rarity"))):
                kept[n] = {**s, "variant_id": mine}
                taken.add(mine)
        shown = {(code, rarity) for code, rarity, *_ in places} | {
            ((o["data"].get("set_code") or "").upper(), _same(o["data"].get("set_rarity"))) for o in edits.values() if o["op"] == "add"}
        shown |= {((s.get("set_code") or "").upper(), _same(s.get("set_rarity"))) for s in view.get("card_sets") or []
                  if s.get("variant_id") in edits}
        for s in self.found.missing.get(cid) or ():
            place = (s["set_code"], _same(s["set_rarity"]))
            if place not in shown and s["variant_id"] not in taken and self.change(
                    "missing", entry_id("missing", cid, *place), card, None, [s["set_code"], s["set_rarity"]],
                    "owned, and on the list of this set"):
                pictures = {i["id"] for i in card.get("card_images") or []}
                kept.append({**s, "card_image_id": s["card_image_id"] if s["card_image_id"] in pictures else first})
                taken.add(s["variant_id"])
                shown.add(place)

    # check -----------------------------------------------------------------------

    def _wanted(self, key: Key) -> Optional[Target]:
        name = self.names.get(key)
        return self.found.corrections.get(key) or ((key[1], name) if name else None)

    def check(self, before: List[RawCard], after: List[RawCard], ids: Tuple[List[int], List[int]]) -> Dict[int, Refusal]:
        """A second look that shares nothing with the steps above: only what is on the list of changes may differ.
        Returns the cards for which that is not so."""
        if ids[0] != ids[1] or self.new_base.ids != self.base.ids:
            raise RepairRefused("the repair would drop, add or reorder cards")
        allowed: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
        for change in self.changes:
            allowed[change["card_id"]].append(change)
        now_, refused = {card["id"]: card for card in after}, {}
        for old in before:
            new = now_[old["id"]]
            reason = self._wrong(old, new, allowed[old["id"]])
            if reason:
                rows = old.get("card_sets") or []
                changed = [s for s in rows if s not in (new.get("card_sets") or [])]
                shown = [(s.get("set_code") or "", s.get("set_rarity") or "") for s in changed or rows[:1]]
                wanted = {place: target for place in shown if (target := self._wanted((old["id"], *place)))} or {
                    key[1:]: target for key, target in self.found.corrections.items() if key[0] == old["id"]}
                place, target = next(iter(wanted.items()), (shown[0] if shown else ("", ""), None))
                refused[old["id"]] = Refusal(old.get("name") or "", reason, *place, target)
        return refused

    def _wrong(self, old: RawCard, new: RawCard, mine: List[Dict[str, Any]]) -> Optional[str]:
        """What the repair would do to this card without having it on its list."""
        values = {name for c in mine if c["kind"] in ("value", "card") for name in (
            c["to"] if c["kind"] == "value" else catalog_overlay.EDITABLE_CARD_FIELDS)}
        if any(old.get(k) != new.get(k) for k in {*old, *new} - {"card_sets", "card_prices"} - values):
            return "the correction would also change other values"
        moved = {(c["from"][0], _same(c["from"][1])): (c["to"][0], _same(c["to"][1])) for c in mine if c["kind"] in ("edit", "spelling")}
        junk = {(c["from"][0], _same(c["from"][1])) for c in mine if c["kind"] in ("junk", "wrong")}
        extra = {(c["to"][0], _same(c["to"][1])) for c in mine if c["kind"] == "missing"}
        had = {(s.get("set_code"), _same(s.get("set_rarity"))) for s in old.get("card_sets") or []}
        has = {(s.get("set_code"), _same(s.get("set_rarity"))) for s in new.get("card_sets") or []}
        # A corrected code or a junk rarity can still be there from another entry.
        if {moved.get(p, p) for p in had - junk} - has or has - {moved.get(p, p) for p in had} - had - extra:
            return "the correction would also change other printings"
        pictures = [{s.get("card_image_id") for s in card.get("card_sets") or []} | {None} for card in (old, new)]
        if pictures[1] - pictures[0] - {i["id"] for i in new.get("card_images") or []} or (pictures[0] - pictures[1] and not mine):
            return "the correction would also change artworks"
        kept_ids = {s.get("variant_id") for s in new.get("card_sets") or []}
        lost = {s.get("variant_id") for s in old.get("card_sets") or []} & (self.found.owned_ids | self.found.used) - kept_ids - self.dropped
        if lost:
            return "the correction would remove a printing that is in use"
        return None


def _pattern(key: Key, language: str, mismatch: Tuple[str, List[Target]], options: List[Dict[str, Any]], is_chosen: bool) -> Tuple[str, str]:
    """The topic of a copy whose code and language do not match, and the reason. If the evidence points one way, that answer
    comes first and many can be given at once: a new copy starts as English, so English says little, unless somebody
    chose it (``is_chosen``); another language was read or chosen, and says more than a code that many sets had for all."""
    said, words = mismatch[0], catalog_faults.LANGUAGES
    if language == "EN" and catalog_faults.letters(key[1]) and not is_chosen and options[-1]["language"] == said:
        options.insert(0, options.pop())
        return f"other_language:{said}", f"The code says {words[said]}. English is only what a new copy starts with"
    if language != "EN" and said == "EN" and [one["language"] for one in options].count(language) == 1:
        return f"other_code:{language}", f"{words[language]} cards have a code of their own in these sets"
    return "language", f"{key[1]} is a code for {words[said]}, but the copy is {words[language]}. Look at the card"


def new_values(language: str, card_id: int, entry: Mapping[str, Any], upstream: Optional[Mapping[str, Any]],
               record: Optional[Mapping[str, Any]], found: Findings) -> Iterator[Tuple[str, Any, Any, str, str]]:
    """Local values of a card that are certainly wrong: name of the value, the present and the right one, why, and the id
    of this correction."""
    for name, mine in (entry.get("fields") or {}).items() if upstream else ():
        verdict = catalog_faults.judge_field(name, mine, upstream, record, language, mine in found.imported.get((language, card_id, name), ()),
                                             (language, card_id, name) in found.by_hand.fields)
        if verdict.state == FIX:
            theirs = upstream.get(name)
            yield name, mine, theirs, verdict.reason, entry_id("field", language, card_id, name, mine, theirs)


def _says(lists: Lists, card_id: int, set_code: str) -> str:
    """What each source has for a code, for the owner."""
    item = lists.item(card_id, set_code) or {"rarities": {}}
    names = sorted({*item["rarities"], *(item.get("shop") or {}).get(catalog_faults.SHOP, ())}, key=rarities.order)
    return "; ".join(f"{title}: {', '.join(n for n in names if source in catalog_faults.sources_of(item, n)) or 'not listed'}"
                     for source, title in catalog_faults.VOICES.items())


def _packed(overlay: Mapping[str, Any], cards: Mapping[str, Any], unlisted: List[str]) -> bytes:
    """JSON, card by card: one call for everything would hold up the pages."""
    def text(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    parts = [",".join(f"{text(number)}:{text(pair)}" for number, pair in group.items()) for group in (overlay, cards)]
    return f'{{"overlay":{{{parts[0]}}},"cards":{{{parts[1]}}},"unlisted":{text(unlisted)}}}'.encode("utf-8")


def _first_image(card: Mapping[str, Any]) -> Optional[int]:
    images = card.get("card_images") or []
    return images[0]["id"] if images else None


class CatalogRepair:
    def __init__(self, updates: Any, collections: Optional[PersistenceManager] = None, operations: Any = None,
                 data_dir: str = "data"):
        self.updates, self.data_dir = updates, data_dir
        self.collections = collections or persistence
        self._operations = operations
        self._going_back = False  # all collections of a repair are being undone
        self._busy = threading.Lock()  # one repair, answer or undo at a time

    @property
    def store(self) -> Any:
        return self.updates.store

    @property
    def service(self) -> Any:
        return self.updates.service

    @property
    def operations(self) -> Any:
        if self._operations is None:
            from src.services.operations import operations

            self._operations = operations
        self._operations.add_store(STORE, self._follow, self._followers, self._may_undo)
        return self._operations

    @contextmanager
    def _followers(self) -> Iterator[None]:
        """Import drafts and scans follow while the collection is held, so their locks come before it: ``file_locks.py``."""
        with drafts_lock(self.data_dir), moving_files():
            yield

    def _may_undo(self, operation: Mapping[str, Any]) -> None:
        """Collections with the same printing share its purchases: one of them alone cannot go back."""
        if self._going_back:
            return
        reason, others = self.operations.changed_since(operation["id"]), self._together([operation])[1:]
        if reason:  # also a price or a date, which would be lost
            raise ConflictError(f"{UNTIL}; {reason}", operation["id"])
        if others:
            raise ConflictError(f"{others[0]['collection']} has the same cards, and they share their purchases; undo the whole "
                                "catalog repair instead", others[0]["id"])

    def _together(self, parts: List[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
        """These operations and all that share purchases with one of them, also from a repair that was interrupted."""
        def linked(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
            return any({p["from"] for p in a["result"]["printings"] if b["collection"] in p.get("also", ())}
                       & {p["from"] for p in b["result"]["printings"]} for a, b in ((one, other), (other, one)))

        found = list(parts)
        rest = [o for o in self.operations.list(limit=1_000_000) if (o["result"] or {}).get("printings") and not o["undone"]
                and not o["undoes"] and o["id"] not in {p["id"] for p in parts}]
        for one in found:  # grows meanwhile
            more = [o for o in rest if linked(one, o)] if one["result"].get("printings") else []
            found += more
            rest = [o for o in rest if o not in more]
        return found

    def _follow(self, data: Mapping[str, Any]) -> None:
        """The last step of a collection's operation: imports, scans and prices follow. If it was undone, they go back,
        and those corrections stay undone."""
        undone = data.get("undoes")
        kept_at = os.path.join(os.path.dirname(self._record_path(data["repair"])), scans_by(undone or data["operation_id"])) \
            if data.get("repair") else None
        if undone:
            self._undone(data["ids"])
            if kept_at:
                files_back(self.data_dir, kept_at)
        elif kept_at:
            files_follow(self.data_dir, Moves.load(data["moves"]), kept_at)

    # look ------------------------------------------------------------------------

    def _path(self, *parts: str) -> str:
        return os.path.join(self.store.directory, *parts)

    def state(self) -> Dict[str, Any]:
        return read_json(self._path("repair.json")) or {}

    def _stamp(self, languages: Iterable[str]) -> Dict[str, Optional[str]]:
        """Differs when a list, a card database, a local edit, a collection or a decision has changed."""
        files = [self._path("state.json"), self._path("lists.json"), self._path("review.json"), self.service.overlay.path,
                 *map(self.service._get_db_file, sorted(languages)),
                 *(os.path.join(self.collections.data_dir, f) for f in sorted(self.collections.list_collections()))]
        return {"rules": str(RULES), **{path: _digest(path) for path in files}}

    def _references(self, only_linked: Optional[Set[str]] = None) -> Set[str]:
        """Printing ids in prices, purchases, sealed products, drafts and open scans. What Review only proposed counts too,
        but for a text that is no rarity: nobody can choose it. ``only_linked`` gets those that only a stated product names."""
        found: Set[str] = set()
        linked: Set[str] = set()
        links = os.path.join(self.data_dir, "prices", "recorded_links.json")
        for folder, folders, files in os.walk(self.data_dir):
            if folder == self.data_dir:
                folders[:] = [f for f in folders if f not in NOT_REFERENCES]
            for name in files:
                if folder == self.data_dir and name == "review_queue.json":
                    found.update(m.decode() for m in _ID.findall(json.dumps(_without_junk(read_json(os.path.join(folder, name)))).encode()))
                elif os.path.join(folder, name) == links:
                    stated = (read_json(links) or {}).get("links")  # not those that were taken back
                    linked.update(m.decode() for m in _ID.findall(json.dumps(stated).encode()))
                elif name.endswith((".json", ".jsonl")) and name != "image_sources.json" and not name.startswith("."):
                    with open(os.path.join(folder, name), "rb") as handle:
                        tail = b""
                        for part in iter(lambda: handle.read(1 << 20), b""):
                            found.update(m.decode() for m in _ID.findall(tail + part))
                            tail = part[-64:]
        ledger = self.operations.ledger
        try:
            ledger.operations(1)  # reads what is new; the file itself also names what is not true any more
        except JournalError as exc:
            raise RepairRefused(f"the purchases cannot be read, so they could not follow: {exc}") from exc
        for record in list(ledger.journal.records.values()):
            found.update(m.decode() for m in _ID.findall(json.dumps(record).encode()))
        if only_linked is not None:
            only_linked |= linked - found
        return found | linked

    @staticmethod
    def _later(known: Mapping[str, Any], decided: Mapping[str, Any]) -> Set[str]:
        def what(decision: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
            return {k: v for k, v in (decision or {}).items() if k not in ("at", "carried")}

        # Only noted after a stop how far it got: it is not a new one.
        return {key for key, value in decided.items() if value.get("decision") == "applied" and known.get(key) != value
                and not ("carried" in value and what(known.get(key)) == what(value))}

    def _look(self, left: Mapping[int, Refusal], without: FrozenSet[str], known: Optional[Mapping[str, Any]],
              upstream: Mapping[str, Mapping[int, RawCard]], records: Mapping[int, Any], check: Check) -> Findings:
        """``left``: these cards are not corrected. ``without``: decisions that do not count yet, nor any later than ``known``."""
        lists = Lists(self.store)
        decided = self.store.review()["decided"]
        without = without | (self._later(known, decided) if known is not None else set())
        corrected_at = {key: value.get("at") for key, value in decided.items() if value.get("decision") in (CORRECTED, "applied")}
        decided = {key: value for key, value in decided.items() if key not in without and value.get("decision") != CORRECTED}
        loaded = {f: self.collections.load_collection(f) for f in sorted(self.collections.list_collections())}
        uses: Dict[Key, Use] = defaultdict(Use)
        for collection in loaded.values():
            for card in collection.cards:
                for variant in card.variants:
                    use = uses[(card.card_id, variant.set_code, variant.rarity)]
                    use.name = card.name
                    use.languages |= {e.language for e in variant.entries}
                    use.copies += variant.total_quantity
                    use.ids.add(variant.variant_id)
        by_hand = ByHand().read(self.operations.changelog, loaded, self.operations.list(limit=1_000_000))
        imported, came = self._imported(by_hand)
        for lang_doc in self.service._strict_overlay()["languages"].values():
            for cid, entry in (lang_doc.get("cards") or {}).items():
                for vid, op in (entry.get("variants") or {}).items():
                    data = op.get("data") or {}
                    if op["op"] == "add" and data.get("set_code"):
                        use = uses[(int(cid), data["set_code"], data["set_rarity"])]
                        use.name = use.name or (entry.get("card") or {}).get("name") or ""
                        use.ids.add(vid)
                        key = (int(cid), data["set_code"], data["set_rarity"])
                        if not op.get("origin") and (key not in came or data.get("set_name") == TYPED_SET):
                            by_hand.entered([printing(*key)])
        only_linked: Set[str] = set()
        used, places, files = self._references(only_linked), defaultdict(set), Counter()
        for key, use in uses.items():
            for vid in use.ids:
                places[key[0], vid].add(key)
        for collection in loaded.values():
            files.update({v.variant_id for card in collection.cards for v in card.variants})
        alone = {vid for vid in used if files[vid] > 1}
        found = Findings({}, {}, set(), used, only_linked, alone, [], defaultdict(dict), set(), {}, decided, defaultdict(list), left=left, imported=imported, by_hand=by_hand)
        reasons: Dict[Key, Tuple[str, Tuple[Target, ...], str]] = {}
        failed: Dict[int, Refusal] = {}
        for key in sorted(uses, key=lambda k: (catalog_faults.prefix_of(k[1].upper()), k)):
            check()
            use = uses[key]
            try:
                verdict = catalog_faults.judge(lists, *key, use.languages or catalog_faults.language_of(key[1]))
            except Exception as exc:
                if key[0] not in left:
                    _unexpected(failed, key[0], use.name, exc, *key[1:])
                verdict = Verdict(FINE)
            asks = ""  # why a certain correction needs the owner's word all the same
            mine, place = printing(*key), printing_id(*key)
            if by_hand.insists(mine, corrected_at.get(place)):
                found.verdicts[key] = Verdict(FINE)
                continue
            is_sure = verdict.state == FIX and catalog_faults.all_against(lists, *key, verdict.targets[0])
            if mine in by_hand.printings and verdict.topic in ("stock", "secret", "rarity", "code"):
                if is_sure:
                    verdict = replace(verdict, reason="entered by hand, but no source has it, and all three have only this")
                asks = "you entered this yourself" if verdict.state == FIX and not is_sure else ""
                verdict = verdict if asks or is_sure or verdict.topic == "code" else Verdict(FINE)
            elif verdict.state == FIX and verdict.topic == "code" and not is_sure and catalog_faults.letters(key[1]) not in READ:
                asks = "this code is on no list, and nobody can say whether you typed it"
            if is_sure:
                found.slips.add(place)
            if asks:
                verdict = replace(verdict, state=ASK, topic="by_hand", reason=f"{asks}; {verdict.targets[0][0]} at {_says(lists, key[0], verdict.targets[0][0])}")
            if verdict == Verdict(FINE) and lists.rarities(key[0], key[1].upper())[0]:  # not "stock": the list has another word
                verdict = Verdict(FINE, "listed")
            found.verdicts[key] = verdict
            if key[0] in left:
                continue
            decision = decided.get(place)
            if decision:
                if decision.get("decision") == "applied" and decision.get("to") and tuple(decision["to"]) != key[1:]:
                    found.corrections[key] = tuple(decision["to"])
                    found.always.add(key)
            elif verdict.state == FIX and any(vid in used and len(places[key[0], vid]) > 1 for vid in use.ids):
                reasons[key] = ("used", verdict.targets, "purchases or other files refer to it, and two codes have the same inner id")
            elif verdict.state == FIX:
                found.corrections[key] = verdict.targets[0]
            elif verdict.state == ASK and not verdict.topic.startswith("version:") and (use.copies or use.ids & used):  # what nobody owns needs no answer
                reasons[key] = (verdict.topic, verdict.targets, verdict.reason)
        if failed:  # the next look is without them
            found.refused = failed
            return found
        copies: Dict[int, int] = Counter()
        for collection in loaded.values():
            for card in collection.cards:
                copies[card.card_id] += sum(v.total_quantity for v in card.variants)
        values = self._owned_values(upstream, records, found, copies)
        asked = self._find_homes(loaded, found, lists, upstream, records, copies)
        self._heed(loaded, found, uses, reasons, used)
        chosen = {*found.corrections, *found.homes}
        many = self._too_many(found, uses, values)
        while True:
            after, held, moves = {}, set(), []
            found.right = {(key[0], vid, *target): key for key, target in found.corrections.items() for vid in uses[key].ids if vid in used}
            for filename, collection in loaded.items():
                check()
                after[filename] = collection.working_copy()
                done, not_done, moved = correct_collection(after[filename], found.corrections, found.always, alone, decided, found.right, left, failed, found.homes, found.spoken, found.answered, filename)
                moves += [(filename, move) for move in moved]
                found.collections[filename] = done
                held |= not_done
            if failed:
                found.refused = failed
                return found
            if not held:
                break
            for key in held:
                if home := found.homes.pop(key, None):
                    asked.append(self._ask_home(home.change, "stacks", key, uses[key], [key[1:]], "the copies belong to another card "
                                                f"({home.card_id}) and have the same place there, with another price or date"))
                    found.waits |= {key[0], home.card_id}
                    continue
                reasons[key] = ("stacks", (found.corrections.pop(key),), "the right printing is in the same place, with another price or date")
        for collection in loaded.values():
            for card in collection.cards:
                for variant in card.variants:
                    found.stacks[card.card_id, variant.variant_id].add((variant.set_code or "", variant.rarity or ""))
        found.refused = self._refused_owned(loaded, after, moves, found)
        for filename, move in moves:
            found.movers[move.card_id, move.old_id].add(filename)
            found.moved.add((move.card_id, move.old_code, move.old_rarity))
        found.used = used - {m.old_id for _, m in moves} | {m.new_id for _, m in moves if m.old_id in used}  # they follow
        for collection in after.values():
            for card in collection.cards:
                for variant in card.variants:
                    self._own(found, lists, card, variant)
        for key, (topic, targets, reason) in sorted(reasons.items()):
            found.questions.append({
                "id": printing_id(*key), "topic": topic, "card_id": key[0], "name": uses[key].name, "language": None, "field": None,
                "current": {"set_code": key[1], "rarity": key[2]}, "proposed": None, "copies": uses[key].copies, "reason": reason,
                "options": [{"set_code": code, "rarity": rarity} for code, rarity in targets]})
        found.questions += many + asked + self._about_copies(after, found, lists, {*reasons, *chosen})
        for card_id, refusal in sorted(left.items()):
            change_id = entry_id("left", card_id)
            if change_id not in decided:
                found.questions.append({
                    "id": change_id, "topic": "left", "card_id": card_id, "name": refusal.name, "language": None, "field": None,
                    "current": {"set_code": refusal.set_code, "rarity": refusal.rarity}, "proposed": None, "copies": copies[card_id],
                    "reason": refusal.reason, "options": [],
                    "wanted": {"set_code": refusal.wanted[0], "rarity": refusal.wanted[1]} if refusal.wanted else None})
        return found

    @staticmethod
    def _allowed(found: Findings, change_id: str) -> bool:
        return change_id not in found.decided or found.decided[change_id].get("decision") == "applied"

    def _new_values(self, upstream: Mapping[str, Mapping[int, RawCard]], records: Mapping[int, Any], found: Findings) -> Iterator[Tuple[str, int, Tuple[Any, ...]]]:
        """Every local value that is going to be corrected: language, card and what :func:`new_values` says."""
        overlay = self.service._strict_overlay()["languages"]
        for language, theirs in upstream.items():
            for cid, entry in ((overlay.get(language) or {}).get("cards") or {}).items():
                number = int(cid)
                if number not in found.left and not entry.get("deleted"):
                    for value in new_values(language, number, entry, theirs.get(number), records.get(number), found):
                        if self._allowed(found, value[-1]):
                            yield language, number, value

    def _owned_values(self, upstream: Mapping[str, Mapping[int, RawCard]], records: Mapping[int, Any], found: Findings,
                      copies: Mapping[int, int]) -> Dict[Tuple[int, str], Tuple[Any, Any]]:
        """Names and other values of owned cards that are going to be corrected, once for all languages."""
        values: Dict[Tuple[int, str], Tuple[Any, Any]] = {}
        for _, number, (name, mine, theirs, *_) in self._new_values(upstream, records, found):
            if copies.get(number) and not (name == "name" and card_key(mine) == card_key(theirs)):
                values.setdefault((number, name), (mine, theirs))
        return values

    def _find_homes(self, loaded: Mapping[str, Collection], found: Findings, lists: Lists, upstream: Mapping[str, Mapping[int, RawCard]],
                    records: Mapping[int, Any], copies: Mapping[int, int]) -> List[Dict[str, Any]]:
        """Copies that are stored with another card than the one that their set code and their name say; they go there. That is
        so where two cards had each other's names. If a card would get the name of another one while the copies do not
        say clearly where they belong, it keeps its name until the owner has answered: returns these questions."""
        if "en" not in upstream:
            return []
        names, images, new_names = {}, {}, {}  # type: Dict[int, str], Dict[int, Optional[int]], Dict[int, Tuple[str, str]]
        for _, number, (name, mine, theirs, *_) in self._new_values({"en": upstream["en"]}, records, found):
            if name == "name" and card_key(mine) != card_key(theirs):
                new_names[number] = (mine, theirs)
        for shown in self._view("en"):
            names[shown.id] = shown.name
            images[shown.id] = shown.card_images[0].id if shown.card_images else None
        stated: Dict[str, Set[int]] = defaultdict(set)
        for number, name in names.items():
            stated[card_key(new_names[number][1] if number in new_names else name)].add(number)
        found.renamed = set(new_names)
        elsewhere = self._named_by_number() if any(copies.get(number) for number in new_names) else set()
        questions: Dict[int, Dict[str, Any]] = {}
        for collection in loaded.values():
            for card in collection.cards:
                number, is_new = card.card_id, card.card_id in new_names
                official = new_names[number][1] if is_new else names.get(number)
                if number in found.left or official is None or not (is_new or card_key(card.name) != card_key(official)):
                    continue
                unclear = is_new and number in elsewhere
                for variant in card.variants:
                    key = (number, variant.set_code, variant.rarity)
                    code = (variant.set_code or "").strip().upper()
                    owner = (lists.of(catalog_faults.prefix_of(code)).get(code) or {}).get("card_id") if "-" in code else None
                    others = stated.get(card_key(card.name), set()) - {number}
                    if owner == number and not others:
                        continue
                    change = entry_id("moved", *key, owner)
                    if not self._allowed(found, change):  # answered or taken back: neither the copies nor the name
                        found.waits |= {number} if is_new else set()
                        continue
                    if owner and others == {owner} and owner not in found.left \
                            and variant.rarity in lists.rarities(owner, code)[0] and (is_new or number not in elsewhere):
                        found.homes[key] = Home(owner, new_names[owner][1] if owner in new_names else names[owner], images[owner], change,
                                                change in found.decided)
                    else:
                        unclear = True
                if unclear and is_new:
                    mine, theirs = new_names[number]
                    change = entry_id("renamed", number, mine, theirs)
                    if (found.decided.get(change) or {}).get("decision") == "applied":
                        continue
                    found.waits.add(number)
                    if change not in found.decided:
                        questions[number] = {
                            "id": change, "topic": "name", "card_id": number, "name": card.name, "language": None, "field": "name", "current": mine,
                            "proposed": theirs, "copies": copies[number], "options": [],
                            "reason": "Your copies would become another card, and their set code or a deck does not say clearly which card they are"}
        while stay := [key for key, home in found.homes.items() if {key[0], home.card_id} & found.waits]:
            for key in stay:  # the names stay as they are, and so do the copies
                del found.homes[key]
                found.waits |= {key[0]} if key[0] in new_names else set()
        return list(questions.values())

    @staticmethod
    def _heed(loaded: Mapping[str, Collection], found: Findings, uses: Mapping[Key, Use], reasons: Mapping[Key, Any], used: Set[str]) -> None:
        """The answers about copies (:meth:`_about_copies`). Each counts once, and only for the stacks that the person saw."""
        stacks = _stacks(loaded)
        for change, decision in sorted(found.decided.items()):
            if decision.get("decision") != "applied" or "about" not in decision or decision.get("done"):
                continue
            found.heeded[change] = decision
            *place, language = decision["about"]
            key: Key = (place[0], place[1], place[2])
            now_ = stacks.get((key, language)) or Counter()
            seen = Counter(tuple(stack) for stack in decision["stacks"] if stack[0] not in decision.get("carried", ()))
            seen = Counter({stack: now_[stack] for stack, count in seen.items() if 0 < now_[stack] <= count})
            if not seen or key[0] in found.left or key in found.corrections or key in found.homes or key in reasons:
                continue
            said = Said(change, (decision["to"][0], decision["to"][1]), decision.get("language") or language, seen)
            if seen == now_ and uses[key].languages == {language} and said.language == language:  # purchases and scans follow
                found.corrections[key], found.answered[key] = said.target, said
                found.always.add(key)
            elif not {stack[1] for (where, _), here in stacks.items() if where == key for stack in here} & used:  # as :meth:`_about_copies` asks
                found.spoken.setdefault((key, language), []).append(said)

    @staticmethod
    def _about_copies(after: Mapping[str, Collection], found: Findings, lists: Lists, others: Container[Key]) -> List[Dict[str, Any]]:
        """Copies in a language that their set code is not for, and codes of old sets that no list has. Nobody but the owner
        can see what is right. ``after``: the collections as they will be; ``others``: printings that wait for something else."""
        kept: Dict[Tuple[Key, str], List[str]] = defaultdict(list)
        for change, decision in sorted(found.decided.items()):
            if decision.get("decision") in ("dismissed", "undone") and "about" in decision:
                *place, language = decision["about"]
                kept[(place[0], place[1], place[2]), language].append(change)
        stacks, names = _stacks(after), {card.card_id: card.name for collection in after.values() for card in collection.cards}
        spoken, ids = defaultdict(set), defaultdict(set)  # type: Dict[Key, Set[str]], Dict[Key, Set[str]]
        for (key, language), now_ in stacks.items():
            spoken[key].add(language)
            ids[key] |= {stack[1] for stack in now_}
        questions = []
        for key, language in sorted({*stacks, *kept}, key=str):
            rest = Counter(stacks.get((key, language)) or {})
            for change in kept[key, language]:
                decision = found.decided[change]
                still = [list(s) for s in [*_still((s for s in decision["stacks"] if s[0] in after), rest), *(s for s in decision["stacks"] if s[0] not in after)]]
                if sorted(still, key=str) != sorted(decision["stacks"], key=str):  # what is gone is not kept if it comes again
                    found.notes[change] = decision, {**decision, "stacks": still}
            rest = +rest
            if not rest or key[0] in found.left or key in others:
                continue
            verdict = found.verdicts.get(key, Verdict(FINE))
            is_version = verdict.topic.startswith("version:")
            mismatch = (language, list(verdict.targets)) if is_version else catalog_faults.language_mismatch(lists, *key, language)
            if mismatch is None:
                continue
            is_all, is_named = spoken[key] == {language} and rest == stacks[key, language], bool(ids[key] & found.used)
            # A part of the copies, or their language alone, is nothing that a purchase could follow here.
            options: List[Dict[str, Any]] = [{"set_code": code, "rarity": rarity, "language": language} for code, rarity in mismatch[1] if is_all or not is_named]
            options += [{"set_code": key[1], "rarity": key[2], "language": mismatch[0]}] if not is_named and not is_version else []
            if options:
                topic, reason = (verdict.topic, verdict.reason) if is_version else _pattern(
                    key, language, mismatch, options, (key[0], key[1].upper(), language) in found.by_hand.languages)
                seen = [list(stack) for stack in sorted(rest.elements())]
                # The id names what the person sees, so an answer never counts for something else.
                number = entry_id("copies", *key, language, topic, json.dumps([seen, options], sort_keys=True))
                while number in kept[key, language]:  # equal copies beside the kept ones are another question
                    number = entry_id("copies", number)
                alike = any(count < stacks[key, language][stack] for stack, count in rest.items())
                questions.append({
                    **({"alike": True} if alike else {}), "id": number, "topic": topic,
                    "suggested": topic != "language" and not is_version, "card_id": key[0], "name": names[key[0]], "language": None, "field": None,
                    "current": {"set_code": key[1], "rarity": key[2], "language": language}, "proposed": None, "copies": _copies(rest), "options": options,
                    "reason": reason, "about": [*key, language], "stacks": seen})
        return questions

    def _named_by_number(self) -> Set[int]:
        """Cards that decks and pictures of scans name by nothing but their number: they could not follow."""
        found: Set[int] = set()
        for folder, ending in (("decks", ".ydk"), (os.path.join("scans", "cards"), ".json")):
            for where, _, files in os.walk(os.path.join(self.data_dir, folder)):
                for name in files:
                    if name.endswith((ending, ".json")):
                        with open(os.path.join(where, name), encoding="utf-8", errors="replace") as handle:
                            text = handle.read()
                        found |= set(map(int, re.findall(r"^\s*(\d{1,9})\s*$" if name.endswith(".ydk") else r'"card_id":\s*(\d+)', text, re.M)))
        return found

    @staticmethod
    def _ask_home(change: str, topic: str, key: Key, use: Use, options: Iterable[Target], reason: str) -> Dict[str, Any]:
        return {"id": change, "topic": topic, "card_id": key[0], "name": use.name, "language": None, "field": None,
                "current": {"set_code": key[1], "rarity": key[2]}, "proposed": None, "copies": use.copies, "reason": reason,
                "options": [{"set_code": code, "rarity": rarity} for code, rarity in options]}

    def _too_many(self, found: Findings, uses: Mapping[Key, Use], values: Mapping[Tuple[int, str], Tuple[Any, Any]]) -> List[Dict[str, Any]]:
        """More corrections of what is owned than a normal run has wait for one answer: something may be wrong with a source.
        ``values``: names and other values of owned cards. Other spellings of the same rarity do not count, and neither
        does what the owner chose. What all three sources back, and texts or types of a card, are no sign of one damaged
        source; they have a limit of their own."""
        all_chosen = sorted(key for key, use in uses.items() if use.copies and key not in found.always and (
            key in found.homes or key in found.corrections and found.verdicts[key].topic != "spelling"))
        gone = {number for number, *_ in found.homes} - {key[0] for key, use in uses.items() if use.copies and key not in found.homes}
        all_waiting = sorted(place for place in values if place[0] not in found.waits | gone)  # of cards that keep copies
        questions: List[Dict[str, Any]] = []
        for is_backed, at_most in ((False, OWNED_AT_MOST), (True, BACKED_AT_MOST)):
            chosen = [key for key in all_chosen if (key not in found.homes and printing_id(*key) in found.slips) == is_backed]
            waiting = [place for place in all_waiting if (place[1] != "name") == is_backed]
            if len(chosen) + len(waiting) > at_most:
                questions += self._hold(found, uses, values, chosen, waiting)
        return questions

    @staticmethod
    def _hold(found: Findings, uses: Mapping[Key, Use], values: Mapping[Tuple[int, str], Tuple[Any, Any]], chosen: List[Key],
              waiting: List[Tuple[int, str]]) -> List[Dict[str, Any]]:
        """These wait for one answer, unless it is given."""
        change_id = entry_id("many", *(printing_id(*key) for key in chosen), *(f"{number}/{name}/{values[number, name]}" for number, name in waiting))
        decision = (found.decided.get(change_id) or {}).get("decision")
        if decision == "applied":
            return []
        examples = [f"{uses[key].name} {key[1]} {key[2]} → {' '.join(found.corrections.get(key) or (f'card {found.homes[key].card_id}',))}" for key in chosen[:3]]
        examples += [f"{name} of card {number}" for number, name in waiting[:3 - len(examples)]]
        copies = sum(uses[key].copies for key in chosen)
        found.waits |= {number for number, _ in waiting} | {number for key in chosen if key in found.homes for number in (key[0], found.homes[key].card_id)}
        for key in chosen:
            found.corrections.pop(key, None)
            found.homes.pop(key, None)
        return [] if decision else [{
            "id": change_id, "topic": "many", "card_id": (chosen or waiting)[0][0], "name": f"{len(chosen) + len(waiting)} corrections", "language": None,
            "field": None, "current": {"set_code": "", "rarity": ""}, "proposed": None, "copies": copies, "options": [],
            "reason": f"Far more than usual, for example: {'; '.join(examples)}"}]

    def _imported(self, by_hand: ByHand) -> Tuple[Dict[Tuple[str, int, str], List[Any]], Set[Key]]:
        """Local values and printings that were in the database before local edits were kept apart, and that nobody typed as
        far as the history says: an earlier import wrote them."""
        folder = os.path.dirname(self.service._get_db_file("en"))
        values: Dict[Tuple[str, int, str], List[Any]] = defaultdict(list)
        printings: Set[Key] = set()
        for language in self.service.database_languages():
            items = (catalog_migration.read_report(catalog_migration.report_path(folder, language)) or {}).get("items") or {}
            for row in items.get("field_edits") or []:  # a card that was listed twice has two rows
                for name, value in (row.get("fields") or {}).items():
                    values[language, row["card_id"], name].append(value.get("local"))
            printings |= {(row["card_id"], row.get("set_code"), row.get("set_rarity")) for row in items.get("variant_adds") or []}
        return {place: found for place, found in values.items() if place not in by_hand.fields}, printings

    def _refused_owned(self, loaded: Mapping[str, Collection], after: Mapping[str, Collection], moves: List[Tuple[str, Move]],
                       found: Findings) -> Dict[int, Refusal]:
        """Cards whose copies would change in number or cost, or whose purchases could not follow. One that is left
        alone already is not named again: then the write refuses the whole collection."""
        refused: Dict[int, Refusal] = {}

        def refuse(card_id: int, name: str, reason: str) -> None:
            of = next((key for key in found.corrections if key[0] == card_id), (card_id, "", ""))
            refused[card_id] = Refusal(name, reason, *of[1:], found.corrections.get(of))

        for filename, collection in loaded.items():
            now_ = {card.card_id: card for card in after[filename].cards}
            joined = {frozenset((move.card_id, move.to_card)) for name, move in moves if name == filename and move.to_card}
            for old in collection.cards:
                group = {old.card_id}.union(*(pair for pair in joined if old.card_id in pair))
                sums = [tuple(map(sum, zip((0, 0), *(totals(c) for c in cards if c.card_id in group)))) for cards in (collection.cards, now_.values())]
                if sums[0][0] != sums[1][0] or round(sums[0][1] - sums[1][1], 2):
                    refuse(old.card_id, old.name, "the number or cost of the copies would change")
            mine = [move.beside(found.stacks.get((move.card_id, move.old_id), ())) for name, move in moves if name == filename]
            try:
                ledger_changes(self.operations.ledger, Moves(mine))
            except ValueError:
                names = {card.card_id: card.name for card in collection.cards}
                for card_id in sorted({move.card_id for move in mine}):
                    try:
                        ledger_changes(self.operations.ledger, Moves(move for move in mine if move.card_id == card_id))
                    except ValueError as exc:
                        refuse(card_id, names.get(card_id, ""), f"its purchases cannot follow: {exc}")
        return {card_id: refusal for card_id, refusal in refused.items() if card_id not in found.left}

    @staticmethod
    def _own(found: Findings, lists: Lists, card: Any, variant: Any) -> None:
        found.owned_ids.add(variant.variant_id)
        code = (variant.set_code or "").strip().upper()
        if not code:
            return
        place = (code, _same(variant.rarity), variant.image_id)
        mine = found.owned[card.card_id]
        mine[place] = min(filter(None, (mine.get(place), variant.variant_id)))
        if variant.rarity in lists.rarities(card.card_id, code)[0]:
            sets = lists.of(catalog_faults.prefix_of(code))[code]["rarities"][variant.rarity]["sets"]
            found.missing[card.card_id].append({"variant_id": variant.variant_id, "set_name": sets[0], "set_code": code,
                                                "set_rarity": variant.rarity, "card_image_id": variant.image_id})

    # run -------------------------------------------------------------------------

    async def run(self, languages: Iterable[str], progress: Callable[[str], None] = lambda _: None,
                  without: Iterable[str] = (), again: bool = False) -> Dict[str, Any]:
        """Look at everything and correct what is certain. Does nothing if nothing changed since the last time, unless ``again``.
        ``without``: decisions that do not count yet; one that is made from now on waits as well, so that its own
        correction can be undone by itself."""
        if damage := await io_bound(self.service.overlay.damage):
            # A correction can change own changes too, so it waits; the update itself goes on with their good copy.
            logger.info("Existing entries are checked later: %s in overlay.json", damage)
            return {"corrected": 0, "questions": len(self.open_groups(await io_bound(self.state)))}
        known = await io_bound(lambda: self.store.review()["decided"])
        languages = [lang for lang in languages if await io_bound(self.service._is_migrated, lang)]
        if not self._busy.acquire(blocking=False):
            raise RepairRefused(BUSY)
        try:
            with without_collector():
                return await self._run(languages, progress, without=without, known=known, again=again)
        finally:
            self._busy.release()

    async def _run(self, languages: List[str], progress: Callable[[str], None] = lambda _: None,
                   begun: Optional[Callable[[str], None]] = None, without: Iterable[str] = (),
                   known: Optional[Mapping[str, Any]] = None, again: bool = False) -> Dict[str, Any]:
        """``begun`` hears the id of the correction before its first write. ``without``: decisions that do not count yet.
        ``known``: the decisions at the start; a correction that was chosen later does not count either."""
        await io_bound(self._settle_all)
        await io_bound(self._none_open)
        state = await io_bound(self.state)
        stamp = await io_bound(self._stamp, languages)
        if state.get("stamp") == stamp and not again:
            return {"corrected": 0, "questions": len(self.open_groups(state))}
        progress("checking existing entries")
        upstream = {lang: await io_bound(self._upstream, lang) for lang in languages}
        records, all_asked = await self._ask(languages, upstream)
        found = await self._prepare(languages, upstream, records, frozenset(without), known)
        waits = bool(without) or known is not None and bool(self._later(known, await io_bound(lambda: self.store.review()["decided"])))
        record = {"id": str(uuid.uuid4()), "at": iso(now()), "order": time.time_ns(), "state": "started", "files": {}, "changes": [],
                  "languages": [], "slips": sorted(found.slips), "answers": sorted(found.heeded), "moved": sorted(found.moved, key=str)}
        problems: List[str] = []
        if begun:
            await io_bound(begun, record["id"])
        async with self.updates.whole(RepairRefused):
            await self._apply(languages, progress, found, upstream, records, all_asked, record, problems, state,
                              None if waits else stamp)
        if problems:
            raise RepairRefused("; ".join(problems))
        done = {"corrected": self.count(record["changes"]), "questions": len({q["topic"] for q in found.questions})}
        return {**done, "repair": record["id"]} if record["changes"] else done

    async def _prepare(self, languages: List[str], upstream: Mapping[str, Mapping[int, RawCard]], records: Mapping[int, Any],
                       without: FrozenSet[str], known: Optional[Mapping[str, Any]]) -> Findings:
        """Everything is tried once before anything is written. A card that cannot be corrected is left alone in every
        file, so that it does not hold up the others."""
        left: Dict[int, Refusal] = {}
        while True:
            found = await stoppable(self._look, dict(left), without, known, upstream, records)
            refused = dict(found.refused)
            for language in languages if not refused else ():
                try:
                    async with self.service._catalog_write(language):
                        current = await io_bound(self.updates._now, language)
                    refused.update(await stoppable(self._try, language, current, found, upstream[language], records))
                except TooManyRefused:
                    raise
                except (RepairRefused, catalog_base.CatalogGuardError, catalog_overlay.OverlayError) as exc:
                    logger.info("%s: %s", language, exc)  # not about single cards: the correction says so when it comes to it
            if not refused:
                return found
            left.update(refused)
            for card_id, refusal in refused.items():
                logger.warning("Card %s is left as it is: %s", card_id, refusal.reason)
            if len(left) > LEFT_AT_MOST:
                raise TooManyRefused(f"{len(left)} cards could not be corrected. {_of(left)}")

    def _try(self, language: str, current: Any, found: Findings, upstream: Mapping[int, RawCard], records: Mapping[int, Any],
             check: Check) -> Dict[int, Refusal]:
        return self._plan(language, current, found, upstream, records, check)[-1]

    async def _apply(self, languages: List[str], progress: Callable[[str], None], found: Findings,
                     upstream: Mapping[str, Mapping[int, RawCard]], records: Mapping[int, Any], all_asked: bool,
                     record: Dict[str, Any], problems: List[str], state: Dict[str, Any],
                     stamp: Dict[str, Optional[str]]) -> None:
        with audit.batch(NAME, reason="Wrong entries corrected as the lists of the sets show them"), self._settled(record):
            for language in languages:
                progress(f"correcting ({language})")
                try:
                    await self._language(language, found, upstream[language], records, record)
                except (RepairRefused, catalog_base.CatalogGuardError, catalog_overlay.OverlayError) as exc:
                    problems.append(f"{language}: {exc}")
            if not problems:  # otherwise a copy could point to a printing the catalog does not show yet
                # Those that only get another inner id (``right``) first: after a stop the wrong name still leads here.
                for filename, changes in sorted(found.collections.items(), key=lambda one: any(c["from"] != c["to"] for c in one[1])):
                    if changes:
                        progress(f"correcting the collection {filename}")
                        try:
                            await to_the_end(self._collection, filename, found, record)
                        except (ValueError, RuntimeError) as exc:
                            problems.append(f"{filename}: {exc}")
        if problems:
            await io_bound(self._settle, record)
        else:
            await to_the_end(self._links_follow, record)
        await to_the_end(self._finish, record, found.questions, state, stamp if all_asked and not problems else None,
                        {**({} if problems else {i: (d, {**d, "done": True}) for i, d in found.heeded.items()}), **found.notes})

    @contextmanager
    def _settled(self, record: Dict[str, Any]) -> Iterator[None]:
        """If the repair ends early, its record says what really happened."""
        try:
            yield
        except BaseException:
            self._settle(record)
            raise

    def _settle(self, record: Dict[str, Any]) -> None:
        """Each part is noted before it is written. This keeps the parts that are really there, so that a write that
        failed or a crash never leaves a repair in the list that did not happen. A part that began counts as done."""
        gone = {language for language in record["languages"] if not self._language_done(record, language)}
        done = {o["collection"] for o in self.operations.list(limit=1_000_000) if (o.get("result") or {}).get("repair") == record["id"]}
        files = {c["collection"] for c in record["changes"] if c.get("collection")} - done
        record["languages"] = [language for language in record["languages"] if language not in gone]
        record["changes"] = [c for c in record["changes"] if c.get("language") not in gone and c.get("collection") not in files]
        folder = os.path.dirname(self._record_path(record["id"]))
        known = self.store.review()["decided"] if done else {}
        # An answer that was carried out in one collection still counts for the others, but not once more for this one.
        self.decide({i: {**known[i], "carried": sorted({*known[i].get("carried", ()), *done})} for i in record.get("answers") or ()
                     if (known.get(i) or {}).get("decision") == "applied" and not known[i].get("done")})
        if record["languages"] or done:
            try:
                for language in record["languages"]:
                    self._complete(record, language)
                self._links_follow(record)
                record["state"] = "done"
            except (OSError, catalog_overlay.OverlayError) as exc:  # the disk is full, for example; tried again before anything else is corrected
                logger.error("A correction that was interrupted could not be finished yet: %s", exc)
            for path, file in record["files"].items():
                file["after"] = file["after"] or _digest(path)
            self._save(record)
        elif os.path.isdir(folder):
            shutil.rmtree(folder)

    def _links_path(self, record: Mapping[str, Any]) -> str:
        return os.path.join(os.path.dirname(self._record_path(record["id"])), "moved-links.json")

    def _links_follow(self, record: Mapping[str, Any]) -> None:
        """A product that somebody stated also follows a corrected printing without copies. Those with copies follow with
        their collection (:meth:`_follow`), or not at all if that one could not be corrected."""
        with_copies = {tuple(key) for key in record.get("moved") or ()}
        moves = {Move(c["card_id"], "", "", *c["to"], *c["from"]) for c in record["changes"] if c.get("language")
                 and c["kind"] in ("edit", "spelling") and (c["card_id"], *c["from"]) not in with_copies}
        files_follow(self.data_dir, Moves(moves), self._links_path(record), links_only=True)

    def _language_done(self, record: Mapping[str, Any], language: str) -> bool:
        try:
            pairs = self._pairs(record, language)
        except FileNotFoundError:
            return False
        mine = (self.service._strict_overlay()["languages"].get(language) or {}).get("cards") or {}
        if any(old != new and mine.get(cid) == new for cid, (old, new) in pairs["overlay"].items()):
            return True
        cards = {cid: new for cid, (old, new) in pairs["cards"].items() if _without_prices(old) != _without_prices(new)}
        with open(self.service._get_db_file(language), "rb") as handle:
            return any(str(card["id"]) in cards and _without_prices(card) == _without_prices(cards[str(card["id"])])
                       for card in catalog_base.json_items(handle))

    def _complete(self, record: Dict[str, Any], language: str) -> None:
        """The local edits are written before the cards. After a stop between the two, a value that left the local edits would
        still be the wrong one in the cards, and no later look could find it. So the cards get their part now."""
        service, path = self.service, self.service._get_db_file(language)
        with service.overlay.lock(), lock_for(path):
            pairs = self._pairs(record, language)
            mine = (service._strict_overlay()["languages"].get(language) or {}).get("cards") or {}
            due = {cid: states for cid, states in pairs["cards"].items() if cid not in pairs["overlay"] or mine.get(cid) == pairs["overlay"][cid][1]}
            if not due:
                return
            before, after = [], []
            result = service._read_db_file(language)
            for at, card in enumerate(result):
                new = _with_new(card, *due[str(card["id"])]) if str(card["id"]) in due else card
                if new != card:
                    before.append(card)
                    after.append(new)
                    result[at] = new
            if after:
                service._save_json_file(path, result)
                if path in record["files"]:
                    record["files"][path]["after"] = _digest(path)
                service._audit_catalog(language, before, after)
                service._cards_cache.pop(language, None)

    def mend(self) -> None:
        """Before anything builds on the card databases: finish a correction that a stop interrupted."""
        if any(r["state"] == "started" or r.get("going_back") for r in self._records()):
            if self._busy.acquire(blocking=False):  # else one is running, and it began with that
                try:
                    self._settle_all()
                finally:
                    self._busy.release()
                self._none_open()

    def _none_open(self) -> None:
        if any(r["state"] == "started" for r in self._records()):
            raise RepairRefused("An earlier correction was interrupted and could not be finished yet. It is tried again with the next check")

    def _settle_all(self) -> None:
        """After a crash. Only while no repair runs."""
        for record in self._records():
            if record.pop("going_back", None):
                try:
                    self._undo_collections(record)
                except RepairRefused as exc:  # the owner sees it at the next undo
                    logger.error("The undo of a repair could not be finished: %s", exc)
                self._save(record)
            if record["state"] == "started":
                self._settle(record)
                if record["changes"] and record["state"] == "done":
                    self._note_slips(record)
                    write_json(self._path("repair.json"), {**self.state(), "stamp": None, "last": self._listed(record)})

    @staticmethod
    def count(changes: Iterable[Mapping[str, Any]]) -> int:
        """Corrected entries as people count them: once for all languages and copies, without inner ids and additions."""
        return len({c["id"] for c in changes if c["kind"] not in NOT_COUNTED})

    def _finish(self, record: Dict[str, Any], questions: List[Dict[str, Any]], state: Dict[str, Any],
                stamp: Optional[Dict[str, Optional[str]]], notes: Mapping[str, Tuple[Mapping[str, Any], Mapping[str, Any]]] = MappingProxyType({})) -> None:
        last = state.get("last")
        with lock_for(self.store.path("review")):  # one that somebody took back meanwhile stays taken back
            decided = self.store.review()["decided"]
            if notes := {i: now_ for i, (was, now_) in notes.items() if decided.get(i) == was}:
                self.decide(notes)
        self._note_slips(record)
        if record["changes"]:
            record["state"] = "done"
            self._save(record)
            self._shrink(record)
            if self.count(record["changes"]):
                last = self._listed(record)
            self._drop_old()
        shown = {q["id"]: q for q in questions}
        if stamp:  # what was there at the start and what was written: an edit made meanwhile is looked at next time
            stamp = {**stamp, **{path: file["after"] for path, file in record["files"].items()}}
        write_json(self._path("repair.json"), {
            "stamp": stamp, "last": last, "questions": list(shown.values())})

    def _drop_old(self) -> None:
        """Only the last corrections keep their copies of the files, the first one and those that an answer made."""
        try:
            held = self.updates.answers.held()
        except OSError as exc:  # then nothing is removed
            logger.warning("The answers cannot be read, so no copies of old corrections are removed: %s", exc)
            return
        for old in self._records()[KEEP_REPAIRS:-1]:
            if old["id"] not in held:
                shutil.rmtree(os.path.dirname(self._record_path(old["id"])))

    def _note_slips(self, record: Mapping[str, Any]) -> None:
        """If somebody enters one of these again, it stays."""
        done = {c["id"] for c in record["changes"]} & set(record.get("slips") or ())
        if done:
            self.decide({change: {"decision": CORRECTED} for change in done})

    @staticmethod
    def _listed(record: Mapping[str, Any]) -> Dict[str, Any]:
        kinds = Counter(kind for kind, _ in {(c["kind"], c["id"]) for c in record["changes"]})
        return {"id": record["id"], "at": record["at"], "corrected": CatalogRepair.count(record["changes"]), "kinds": dict(kinds),
                "copies": sum(c["copies"] for c in record["changes"] if c["kind"] == "owned"), "undone": record["state"] == "undone",
                "kept": len(record.get("kept") or ())}

    def _upstream(self, language: str) -> Dict[int, RawCard]:
        """The downloaded values of the cards with local values."""
        from src.services.ygo_api import _serialize_cards, parse_cards_data

        cards = (self.service._strict_overlay()["languages"].get(language) or {}).get("cards") or {}
        wanted = {int(cid) for cid, e in cards.items() if e.get("fields") or e.get("card")}
        if not wanted:
            return {}
        rows = self.updates.client.store.read(f"ygoprodeck_{language}", parse=lambda body: [
            c for c in catalog_base.json_items(body) if c.get("id") in wanted]) or []
        return {c["id"]: c for c in _serialize_cards(parse_cards_data(rows))}

    async def _ask(self, languages: List[str], upstream: Mapping[str, Mapping[int, RawCard]]) -> Tuple[Dict[int, Any], bool]:
        """Yugipedia's word on cards with local values. An answer is kept as long as the values are the same."""
        from src.services import yugipedia_sets

        def stamps() -> Tuple[Dict[str, Any], Dict[str, str]]:
            wanted: Dict[str, str] = {}
            overlay = self.service._strict_overlay()["languages"]
            for language in languages:
                for cid, entry in ((overlay.get(language) or {}).get("cards") or {}).items():
                    theirs = upstream[language].get(int(cid)) or {}
                    apart = {k: [v, theirs[k]] for k, v in (entry.get("fields") or {}).items() if k in theirs and theirs[k] != v}
                    if apart:
                        wanted[cid] = entry_id(wanted.get(cid), language, sorted(apart.items()))
            return read_json(self._path("asked.json")) or {}, wanted

        known, wanted = await io_bound(stamps)
        known = {cid: known[cid] for cid in wanted if (known.get(cid) or {}).get("for") == wanted[cid]}
        ids = [int(cid) for cid in wanted if cid not in known]
        complete = len(ids) <= ASK_AT_MOST
        if ids:
            try:
                for start in range(0, len(ids[:ASK_AT_MOST]), 50):
                    part = ids[start:start + 50]
                    answers = await yugipedia_sets.cards(self.updates.client, part)
                    known.update({str(i): {"for": wanted[str(i)], "card": answers.get(i)} for i in part})
                    await io_bound(write_json, self._path("asked.json"), known, True)
            except SourceError as exc:
                logger.info("Some local values are compared later: %s", exc)
                complete = False
        return {int(cid): item["card"] for cid, item in known.items() if item["card"]}, complete

    async def _language(self, language: str, found: Findings, upstream: Mapping[int, RawCard], records: Mapping[int, Any],
                        record: Dict[str, Any]) -> None:
        service = self.service
        async with service._catalog_write(language):
            current = await io_bound(self.updates._now, language)
            plan, view, before, after, refused = await stoppable(self._plan, language, current, found, upstream, records)
            if refused:  # something changed since it was tried
                raise RepairRefused(_of(refused))
            if plan.changes:
                try:
                    await to_the_end(self._write, language, current, plan, before, after, set(found.owned_ids), record)
                finally:
                    # Whatever was written: show what is on the disk now.
                    if language in service._cards_cache:
                        await io_bound(lambda: service._publish_view(language, self._view(language)))
    def _view(self, language: str) -> List[ApiCard]:
        doc = self.service._strict_overlay()["languages"].get(language)
        return self.service._view_of(self.service._read_db_file(language), doc)[0]

    def _plan(self, language: str, current: Any, found: Findings, upstream: Mapping[int, RawCard], records: Mapping[int, Any],
              check: Check) -> Tuple[LanguageRepair, Any, List[RawCard], List[RawCard], Dict[int, Refusal]]:
        """The last one: cards for which it cannot be done. Raises if one is among them that is left alone already."""
        plan = LanguageRepair(language, current.base, current.view, current.overlay, found, Lists(self.store), upstream, records, check).run()
        if plan.failed:
            return plan, None, [], [], plan.failed
        if not plan.changes and plan.overlay == plan.old_overlay:
            return plan, None, [], [], {}
        preferred = {s["variant_id"] for c in current.view for s in c.get("card_sets") or [] if s.get("variant_id")}
        view, stats = self.service._view_of(plan.new_base, plan.overlay, preferred | found.owned_ids)
        # An edit of a card that is left alone could not be applied before either.
        failed = {cid: Refusal((plan.view.get(cid) or {}).get("name") or "", "your changes to it could not be applied")
                  for cid in stats.get("error_cards", ()) if cid not in found.left}
        check()
        from src.services.catalog_updates import _Shown

        before, after = catalog_base.changed_cards(_Shown(current.view), view)
        refused = {**plan.check(before, after, (list(current.view.ids), [card.id for card in view])), **failed}
        again = {cid: refusal for cid, refusal in refused.items() if cid in found.left}
        if again:
            raise RepairRefused(_of(again))
        if len(refused) > LEFT_AT_MOST:
            raise TooManyRefused(f"{len(refused)} cards could not be corrected. {_of(refused)}")
        return plan, view, before, after, refused

    # write -------------------------------------------------------------------------

    def _record_path(self, repair_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f-]{36}", repair_id):
            raise LookupError("No such repair")
        return self._path("repairs", repair_id, "record.json")

    def _pairs_path(self, repair_id: str, language: str) -> str:
        """Local edits and cards of one language before and after."""
        return os.path.join(os.path.dirname(self._record_path(repair_id)), f"pairs-{language}.json.gz")

    def _save(self, record: Mapping[str, Any]) -> None:
        write_json(self._record_path(record["id"]), record, compact=True)

    def _keep(self, record: Dict[str, Any], path: str) -> None:
        """A checked copy of a file before it is changed."""
        target = os.path.join(os.path.dirname(self._record_path(record["id"])), f"before-{os.path.basename(path)}.gz")
        digest = _digest(path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(path, "rb") as source, gzip.open(f"{target}.part", "wb", compresslevel=6) as packed:
            shutil.copyfileobj(source, packed, 1 << 20)
        with gzip.open(f"{target}.part", "rb") as packed:
            found = hashlib.sha256()
            for part in iter(lambda: packed.read(1 << 20), b""):
                found.update(part)
        if found.hexdigest() != digest:
            raise RepairRefused("the copy before the repair could not be verified")
        os.replace(f"{target}.part", target)
        record["files"][path] = {"before": digest, "after": None, "copy": target}

    def _write(self, language: str, current: Any, plan: LanguageRepair, before: List[RawCard], after: List[RawCard],
               found_ids: Set[str], record: Dict[str, Any]) -> None:
        service, path = self.service, self.service._get_db_file(language)
        overlay_path = service.overlay.path
        with service.overlay.lock(), lock_for(path):
            if self.updates._stamp(language) != current.stamp:
                raise RepairRefused("the card database changed while the repair was prepared; it runs again later")
            old_cards, new_cards = plan.old_overlay.get("cards") or {}, plan.overlay["cards"]
            edits = {cid: [old_cards.get(cid), new_cards.get(cid)] for cid in {*old_cards, *new_cards}
                     if old_cards.get(cid) != new_cards.get(cid)}
            cards = {str(old["id"]): [old, new] for old, new in zip(plan.base, plan.new_base) if old != new}
            if edits and overlay_path not in record["files"]:
                self._keep(record, overlay_path)
            if cards:  # no copy: the pairs below have the cards that change, as they were
                record["files"][path] = {"before": _digest(path), "after": None}
            record["changes"] += [{**c, "language": language} for c in plan.changes]
            record["languages"].append(language)
            # Printings a collection had before the catalog did: undo takes them out of the catalog again.
            unlisted = sorted(found_ids - {s.get("variant_id") for c in current.view for s in c.get("card_sets") or []})
            write_atomic(self._pairs_path(record["id"], language), gzip.compress(_packed(edits, cards, unlisted), 6))
            self._save(record)
            if edits:
                doc = service.overlay.load()
                doc["languages"][language]["cards"] = new_cards
                service.overlay.save(doc, summary=f"{NAME}: {len(edits)} cards in local edits ({language})", updated_at=doc["updated_at"])
                record["files"][overlay_path]["after"] = _digest(overlay_path)
            if cards:
                service._save_json_file(path, plan.new_base.document())
                record["files"][path]["after"] = _digest(path)
            service.overlay.unsaved.pop(language, None)
            service._audit_catalog(language, before, after)
            for page in plan.pages:
                audit.record("catalog", "repair", "update", metadata={**page, "language": language},
                             summary=f"{' '.join(page['to'])} keeps its Cardmarket page; the one typed in for {' '.join(page['from'])} is not used: {page['not_used']}")
            self._save(record)

    def _collection(self, filename: str, found: Findings, record: Dict[str, Any]) -> None:
        from src.services.operations import Parts

        path = os.path.join(self.collections.data_dir, filename)
        with self.collections.collection_lock(filename):
            self._keep(record, path)
            self._save(record)

        def prepare(collection: Optional[Collection]) -> Parts:
            before = totals(collection)
            done, _, moved = correct_collection(collection, found.corrections, found.always, found.alone, found.decided,
                                                found.right, found.left, None, found.homes, found.spoken, found.answered, filename)
            moves = Moves(m.beside(found.stacks.get((m.card_id, m.old_id), ())) for m in moved)
            if totals(collection) != before:
                raise RepairRefused(f"copies or cost of {filename} would change")
            # Noted before the write; :meth:`_settle` takes it out again if the write does not happen.
            record["changes"] = [c for c in record["changes"] if c.get("collection") != filename]
            record["changes"] += [{**c, "collection": filename} for c in done]
            try:
                entries = ledger_changes(self.operations.ledger, moves)
            except (JournalError, ValueError) as exc:
                raise RepairRefused(f"the purchases cannot follow: {exc}") from exc
            self._save(record)
            printings = []
            for move in moved:
                also = sorted(found.movers[move.card_id, move.old_id] - {filename})
                printings.append({"card_id": move.card_id, "from": move.old_id, "to": move.new_id,
                                  **({"to_card": move.to_card} if move.to_card else {}), **({"also": also} if also else {})})
            return Parts({"repair": record["id"], "printings": printings},
                         f"{NAME}: {len(done)} printings corrected",
                         ledger_entry(self.operations.ledger, entries, NAME) if entries else None,
                         follow=[{"store": STORE, "data": {"repair": record["id"], "moves": moves.dump()}}],
                         undo_follow=[{"store": STORE, "data": {"repair": record["id"], "ids": sorted({c["id"] for c in done})}}])

        self.operations.run(NAME, prepare, collection=filename, locks=[self._followers])
        record["files"][path]["after"] = _digest(path)
        self._save(record)

    # questions ---------------------------------------------------------------------

    def _undone(self, changes: Iterable[str]) -> None:
        """They are not made again. An answer about copies stays with the stacks it was about."""
        known = self.store.review()["decided"]
        self.decide({i: {**{k: v for k, v in (known.get(i) or {}).items() if k in ("about", "stacks")}, "decision": "undone"} for i in changes})

    def decide(self, decisions: Mapping[str, Mapping[str, Any]]) -> None:
        self.store.record_decisions(decisions, iso(now()))

    @staticmethod
    def groups(state: Mapping[str, Any]) -> List[Dict[str, Any]]:
        """One question per kind of fault, the one with the most copies first, and last the quiet ones."""
        found: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for question in state.get("questions") or ():
            found[question["topic"]].append(question)
        return sorted(({"topic": topic, "title": catalog_faults.title_of(topic), "copies": sum(q["copies"] for q in entries),
                        "quiet": catalog_faults.is_quiet(topic),
                        "entries": sorted(entries, key=lambda q: (-q["copies"], q["name"], q["id"]))} for topic, entries in found.items()),
                      key=lambda g: (g["quiet"], -g["copies"], g["topic"]))

    def open_groups(self, state: Mapping[str, Any]) -> List[Dict[str, Any]]:
        """Without what is decided already and waits for the next check."""
        decided = self.store.review()["decided"]
        return self.groups({"questions": [q for q in state.get("questions") or () if _is_open(q, decided)]})

    def status(self) -> Dict[str, Any]:
        state = self.state()
        return {"last": state.get("last"), "groups": self.open_groups(state)}

    def chosen(self, answers: Iterable[Mapping[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """What the answers decide, what they cannot, and the questions that are decided. ``fix`` or ``keep`` a whole
        topic or single entries; an entry with several options needs a ``choice``."""
        questions = [q for group in self.open_groups(self.state()) for q in group["entries"]]  # with a suggestion the first option needs no choice
        decided = self.store.review()["decided"]
        decisions: Dict[str, Dict[str, Any]] = {}
        skipped = []
        for answer in answers:
            ids = set(answer.get("ids") or ())
            skipped += [{"id": i, "reason": CHANGED} for i in sorted(ids - {q["id"] for q in questions} - decided.keys())]
            for question in questions:
                if question["topic"] != answer["topic"] or ids and question["id"] not in ids:
                    continue
                options, choice = question["options"], answer.get("choice")
                if answer["decision"] == "keep":
                    decisions[question["id"]] = {"decision": "dismissed"}
                elif question.get("alike"):
                    skipped.append({"id": question["id"], "reason": ALIKE})
                elif question["field"] or question["topic"] == "many":
                    decisions[question["id"]] = {"decision": "applied"}
                elif choice is None and (len(options) == 1 or question.get("suggested")) or choice is not None and 0 <= choice < len(options):
                    chosen = options[choice or 0]
                    decisions[question["id"]] = {"decision": "applied", "to": [chosen["set_code"], chosen["rarity"]],
                                                 **({"language": chosen["language"]} if chosen.get("language") else {})}
                else:
                    skipped.append({"id": question["id"], "reason": "choose one of the options"})
                if question["id"] in decisions and "about" in question:
                    decisions[question["id"]].update(about=question["about"], stacks=question["stacks"])
        return decisions, skipped, [q for q in questions if q["id"] in decisions]

    async def carry_out(self, decisions: Mapping[str, Mapping[str, Any]], begun: Optional[Callable[[str], None]] = None,
                        again: bool = False, without: Iterable[str] = ()) -> Dict[str, Any]:
        """Save the decisions and correct what they are about, as a correction of its own: whatever else waits is done
        before it, so that an undo of this one takes back nothing else. ``waiting``: the next check corrects it.
        ``again``: an earlier try may have saved the decisions. ``without``: other answers that still wait."""
        waiting = set(without)
        if not any(d["decision"] == "applied" for d in decisions.values()):
            await io_bound(self.decide, decisions)
            return {"corrected": 0, "waiting": False}
        try:
            if not self._busy.acquire(blocking=False):
                raise RepairRefused("the catalog is being checked at the moment")
            try:
                with without_collector():
                    languages = [lang for lang in self.service.database_languages() if await io_bound(self.service._is_migrated, lang)]
                    await self._run(languages, without={*waiting, *(decisions if again else ())})
                    skipped = [] if again else await io_bound(self._changed_since, decisions)
                    decisions = {i: d for i, d in decisions.items() if i not in skipped}
                    await io_bound(self.decide, decisions)
                    return {"corrected": (await self._run(languages, begun=begun, without=waiting))["corrected"] if decisions else 0, "waiting": False,
                            "skipped": [{"id": i, "reason": CHANGED} for i in skipped]}
            finally:
                self._busy.release()
        except Exception as exc:
            await io_bound(self.decide, decisions)  # the answer counts in any case
            if not isinstance(exc, RepairRefused):
                raise
            logger.info("The answers are saved and applied with the next check: %s", exc)
            return {"corrected": 0, "waiting": True}

    def _changed_since(self, decisions: Mapping[str, Mapping[str, Any]]) -> List[str]:
        """Answers about copies of which not one is as the person saw it, or that a purchase names together with others.
        Right after a look at everything."""
        now_: Dict[str, Set[Stack]] = defaultdict(set)
        for question in self.state().get("questions") or ():
            if "about" in question:
                now_[json.dumps(question["about"])] |= set(map(tuple, question["stacks"]))
        used: Optional[Set[str]] = None
        found = []
        for change, decision in decisions.items():
            if "about" not in decision or decision["decision"] != "applied":
                continue
            there, seen = now_[json.dumps(decision["about"])], set(map(tuple, decision["stacks"]))
            if there != seen and there & seen:
                used = self._references() if used is None else used
            if not there & seen or there != seen and {stack[1] for stack in there} & (used or set()):
                found.append(change)
        return found

    async def answer(self, answers: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
        """:meth:`chosen` and :meth:`carry_out` in one; without a way back (:class:`CatalogAnswers` has it)."""
        decisions, skipped, questions = await io_bound(self.chosen, answers)
        done = await self.carry_out(decisions) if decisions else {"corrected": 0, "waiting": False}
        skipped += done.pop("skipped", [])
        return {**done, "answered": len({q["id"] for q in questions} - {one["id"] for one in skipped}), "skipped": skipped}

    def ask_again(self, questions: Iterable[Mapping[str, Any]]) -> None:
        """After an answer was taken back. The next run looks at everything again."""
        path = self._path("repair.json")
        with lock_for(path):
            state = self.state()
            there = {q["id"]: q for q in [*(state.get("questions") or ()), *questions]}
            write_json(path, {**state, "questions": list(there.values()), "stamp": None})

    # undo --------------------------------------------------------------------------

    def repairs(self) -> List[Dict[str, Any]]:
        """Newest first. One that only took over inner ids or added printings corrected nothing and is not shown."""
        if any(r["state"] == "started" or r.get("going_back") for r in self._records()) and self._busy.acquire(blocking=False):
            try:
                self._settle_all()
            finally:
                self._busy.release()
        return [self._listed(r) for r in self._records() if r["state"] != "started" and self.count(r["changes"])]

    def _records(self) -> List[Dict[str, Any]]:
        """Newest first. A record that cannot be read is an error: it is the way back, and nothing may be tidied up then."""
        folder = self._path("repairs")
        found = [read_original(os.path.join(folder, name, "record.json")) for name in (os.listdir(folder) if os.path.isdir(folder) else ())]
        return sorted(filter(None, found), key=lambda r: r["order"], reverse=True)

    def _pairs(self, record: Mapping[str, Any], language: str) -> Dict[str, Dict[str, List[Any]]]:
        with gzip.open(self._pairs_path(record["id"], language), "rb") as handle:
            return json.loads(handle.read())

    def detail(self, repair_id: str) -> Dict[str, Any]:
        """One repair with everything people can see of it: without inner ids, once for all languages."""
        record, seen = self.record(repair_id), {}
        for change in record["changes"]:
            if change["kind"] != "id":
                seen.setdefault((change["kind"], change["id"], change.get("collection")), {**change, "before": change["from"], "after": change["to"]})
        mine = {card.card_id for name in self.collections.list_collections() for card in self.collections.load_collection(name).cards}

        def place(change: Mapping[str, Any]) -> Tuple[Any, ...]:
            """What concerns the owner first; a local copy without any difference last."""
            return change["kind"] != "owned", change["card_id"] not in mine, change["kind"] == "card", change["kind"], change["name"] or ""

        return {**self._listed(record), "changes": sorted(seen.values(), key=place)}

    def record(self, repair_id: str) -> Dict[str, Any]:
        record = read_original(self._record_path(repair_id))
        if record is None:
            raise LookupError("No such repair")
        return record

    async def undo(self, repair_id: str) -> Dict[str, Any]:
        """Everything as before the repair. What was changed since stays and is listed in ``kept``."""
        if not self._busy.acquire(blocking=False):
            raise RepairRefused(BUSY)
        try:
            with without_collector():
                async with self.updates.whole(RepairRefused):
                    return await self._undo(repair_id)
        finally:
            self._busy.release()

    async def _undo(self, repair_id: str) -> Dict[str, Any]:
        await io_bound(self._settle_all)
        await io_bound(self._none_open)
        record = await io_bound(self.record, repair_id)
        if record["state"] == "undone":
            raise RepairRefused("This repair is already undone")
        kept: List[Dict[str, Any]] = []
        stayed: Set[str] = set()
        with audit.batch(f"Undo {NAME.lower()}", reason=f"Repair of {record['at']}"):
            record["going_back"] = True  # after a crash the next run finishes the collections
            await io_bound(self._save, record)
            kept += await to_the_end(self._undo_collections, record)
            del record["going_back"]
            for language in record["languages"]:
                async with self.service._catalog_write(language):
                    more, cards = await to_the_end(self._undo_language, language, record)
                    kept, stayed = kept + more, stayed | cards
                    if language in self.service._cards_cache:
                        await io_bound(lambda: self.service._publish_view(language, self._view(language)))
            await to_the_end(files_back, self.data_dir, self._links_path(record), stayed)
        record["state"], record["kept"] = "done" if kept else "undone", kept  # what stayed can be tried again
        await io_bound(self._save, record)
        state = await io_bound(self.state)
        if (state.get("last") or {}).get("id") == repair_id:
            state["last"] = self._listed(record)
        await io_bound(write_json, self._path("repair.json"), {**state, "stamp": None})
        return {"id": repair_id, "kept": kept}

    def _shrink(self, record: Dict[str, Any]) -> None:
        """A collection that is still as the correction left it is its own copy, but for the lines that were changed."""
        folder = os.path.abspath(self.collections.data_dir)
        for path, file in record["files"].items():
            if os.path.abspath(os.path.dirname(path)) != folder or "copy" not in file or file.get("delta"):
                continue
            try:
                with self.collections.collection_lock(os.path.basename(path)):
                    with open(path, "rb") as handle:
                        now_ = handle.read()
                    if hashlib.sha256(now_).hexdigest() != file["after"]:
                        continue
                    old, target = file["copy"], f"{file['copy'][:-len('.gz')]}.delta.gz"
                    before = self._restore(record, path)
                    write_atomic(target, gzip.compress(json.dumps(_delta(before, now_), separators=(",", ":")).encode(), 6))
                    record["files"][path] = {**file, "copy": target, "delta": True}
                    if self._restore(record, path, now_) != before:
                        raise RepairRefused("the copy before the repair could not be verified")
                    self._save(record)
                    os.remove(old)
            except (OSError, RepairRefused) as exc:  # the whole copy stays
                record["files"][path] = file
                logger.warning("The copy of %s stays as large as it is: %s", os.path.basename(path), exc)

    def _restore(self, record: Mapping[str, Any], path: str, after: Optional[bytes] = None) -> bytes:
        """The file as it was before the repair. ``after``: as the repair left it, which a small copy builds on."""
        kept = record["files"][path]
        try:
            with gzip.open(kept["copy"], "rb") as handle:
                body = handle.read()
            if kept.get("delta"):
                body = _patched(after or b"", json.loads(body))
        except (ValueError, TypeError, EOFError, zlib.error):
            body = None
        if body is None or hashlib.sha256(body).hexdigest() != kept["before"]:
            raise RepairRefused(f"the copy of {os.path.basename(path)} is damaged")
        return body

    def _undo_collections(self, record: Mapping[str, Any]) -> List[Dict[str, Any]]:
        self.operations.recover()  # an undo that was interrupted is finished first
        parts = [o for o in self.operations.list(limit=1_000_000) if (o.get("result") or {}).get("repair") == record["id"]
                 and not o["undoes"]]
        # Collections can share purchases, so all of them go back or none; also if an undo stopped after the first one.
        parts = [o for o in self._together(parts) if not o["undone"]]
        try:
            reasons = {o["id"]: self.operations.changed_since(o["id"]) for o in parts}
        except JournalError as exc:
            return [{"what": o["collection"], "reason": f"the purchases cannot be read: {exc}"} for o in parts]
        if any(reasons.values()):
            return [{"what": o["collection"], "reason": f"{UNTIL}; {reasons[o['id']]}" if reasons[o["id"]] else
                     "stays as it is, together with the others"} for o in parts]
        self._going_back = True
        try:
            return self._undo_parts(record, parts)
        finally:
            self._going_back = False

    def _undo_parts(self, record: Mapping[str, Any], parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        from src.services.undo_service import _values, stack_rows

        def stacks(collection: Collection) -> Dict[str, Any]:
            return {key: _values(row) for key, row in stack_rows(collection).items()}

        kept = []
        for operation in parts:
            filename = operation["collection"]
            path = os.path.join(self.collections.data_dir, filename)
            mine = record
            if operation["result"]["repair"] != record["id"]:
                mine = read_original(self._record_path(operation["result"]["repair"])) or {"files": {}}
            untouched = _digest(path) == (mine["files"].get(path) or {"after": ""})["after"]
            after = None
            if untouched:
                with open(path, "rb") as handle:
                    after = handle.read()
            try:
                self.operations.undo(operation["id"])
            except (ValueError, RuntimeError, LookupError) as exc:
                kept.append({"what": filename, "reason": str(exc)})
                continue
            if untouched:  # the content is the same again; also the order and layout of the file
                body = self._restore(mine, path, after)
                with self.collections.collection_lock(filename):
                    now_ = self.collections.load_collection(filename)
                    write_atomic(f"{path}.check", body)
                    try:
                        old = Collection(**json.loads(body)) if filename.endswith(".json") else None
                        if old is not None and stacks(old) == stacks(now_) and old.storage_definitions == now_.storage_definitions:
                            os.replace(f"{path}.check", path)
                    finally:
                        if os.path.exists(f"{path}.check"):
                            os.remove(f"{path}.check")
        return kept

    def _undo_language(self, language: str, record: Mapping[str, Any]) -> Tuple[List[Dict[str, Any]], Set[str]]:
        """What stays and why, and the numbers of these cards."""
        from src.services.ygo_api import _serialize_cards

        service, path, overlay_path = self.service, self.service._get_db_file(language), self.service.overlay.path
        pairs = self._pairs(record, language)
        edits, cards = pairs["overlay"], pairs["cards"]
        collections = [os.path.join(self.collections.data_dir, name) for name in self.collections.list_collections()]
        # Nobody can start to use a printing between the look at what is used and the write.
        with exclusive_files(*collections), service.overlay.lock(), lock_for(path):
            shown = self._view(language)
            before = _serialize_cards(shown)
            needed = {number: things - set(pairs.get("unlisted") or ()) for number, things in self._still_needed(shown).items()}
            kept, stay = [], set()  # type: List[Dict[str, Any]], Set[str]
            while True:  # until nothing that a collection uses would go
                doc, result, changed, reverted, kept, back = self._taken_back(language, path, edits, cards, stay)
                view, stats = service._view_of(copy.deepcopy(result), doc["languages"][language])
                if stats.get("errors"):
                    raise RepairRefused("local edits could not be applied to the earlier data")
                there = self._still_needed(view)
                missed = {str(cid) for cid in needed if needed[cid] - there.get(cid, set())} - stay
                if not missed:
                    break
                stay |= missed
            # The next run must not bring back what is taken away now. A collection's part notes that itself.
            self._undone(c["id"] for c in record["changes"] if c.get("language") == language and str(c["card_id"]) in back)
            if changed:
                service.overlay.save(doc, summary=f"Undo {NAME.lower()} ({language})")
                files = record["files"].get(overlay_path)
                body = self._restore(record, overlay_path) if files else b""
                old_doc = json.loads(body) if body else {}
                if old_doc.get("languages") == service.overlay.load()["languages"]:
                    write_atomic(overlay_path, body)
                    write_atomic(service.overlay.last_good_path, body)
            if reverted:
                service._save_json_file(path, result)
            service.overlay.unsaved.pop(language, None)
            service._audit_catalog(language, before, _serialize_cards(self._view(language)))
        return kept, {*edits, *cards} - back

    def _still_needed(self, view: Iterable[ApiCard]) -> Dict[int, Set[Any]]:
        """Of the shown printings and pictures those that a collection uses, per card."""
        used, pictures = set(), set()  # type: Set[str], Set[int]
        for name in self.collections.list_collections():
            for card in self.collections.load_collection(name).cards:
                used |= {v.variant_id for v in card.variants}
                pictures |= {v.image_id for v in card.variants}
        found = {card.id: {s.variant_id for s in card.card_sets if s.variant_id in used}
                 | {i.id for i in card.card_images if i.id in pictures} for card in view}
        return {number: things for number, things in found.items() if things}

    def _taken_back(self, language: str, path: str, edits: Mapping[str, List[Any]], cards: Mapping[str, List[Any]],
                    stay: Set[str]) -> Tuple[Any, ...]:
        """Local edits and base as before the repair, but for the cards in ``stay``; what else stays and why; and the
        cards that are as before now."""
        service = self.service
        kept: List[Dict[str, Any]] = [{"what": f"card {cid} ({language})", "reason": "a collection uses it"} for cid in sorted(stay)]
        doc, base = service._strict_overlay(), service._read_db_file(language)
        mine = doc["languages"].setdefault(language, catalog_overlay.empty_language())["cards"]
        since = {cid for cid, states in edits.items() if mine.get(cid) not in states} - stay
        since |= {str(card["id"]) for card in base if str(card["id"]) in cards
                  and _without_prices(card) not in [_without_prices(c) for c in cards[str(card["id"])]]} - stay
        kept += [{"what": f"card {cid} ({language})", "reason": "changed since"} for cid in sorted(since)]
        back = {*edits, *cards} - stay - since
        changed = reverted = False
        for cid in back & edits.keys():
            old = edits[cid][0]
            if mine.get(cid) == old:
                continue
            changed = True
            if old is None:
                mine.pop(cid)
            else:
                mine[cid] = old
        result = []
        for card in base:
            old, new = cards[str(card["id"])] if str(card["id"]) in back & cards.keys() else (None, None)
            if old is None or _without_prices(card) == _without_prices(old):
                result.append(card)
                continue
            prices = {s.get("variant_id"): s.get("set_price") for s in card.get("card_sets") or []}
            result.append(old if card == new else {**old, "card_prices": card.get("card_prices"), "card_sets": [
                {**s, "set_price": prices.get(s.get("variant_id"), s.get("set_price"))} for s in old.get("card_sets") or []]})
            reverted = True
        return doc, result, changed, reverted, kept, back


def _pieces(data: bytes) -> Iterator[bytes]:
    """``data`` cut where its own content says so, so that equal parts are found wherever they moved."""
    lines = re.findall(rb"[^\n}]*[\n}]|[^\n}]+$", data)
    start = 0
    for at in range(len(lines)):
        if zlib.crc32(b"".join(lines[max(at - 2, 0):at + 1])) % 8 == 0:
            yield b"".join(lines[start:at + 1])
            start = at + 1
    if start < len(lines):
        yield b"".join(lines[start:])


def _delta(before: bytes, after: bytes) -> List[Any]:
    """``before`` told by ``after``: ``[offset, length]`` of a part of it, or the text that it does not have."""
    known: Dict[bytes, int] = {}
    offset = 0
    for piece in _pieces(after):
        known.setdefault(piece, offset)
        offset += len(piece)
    found: List[Any] = []
    for piece in _pieces(before):
        at = known.get(piece)
        if at is None:
            text = piece.decode("latin-1")
            if found and isinstance(found[-1], str):
                found[-1] += text
            else:
                found.append(text)
        elif found and isinstance(found[-1], list) and sum(found[-1]) == at:
            found[-1][1] += len(piece)
        else:
            found.append([at, len(piece)])
    return found


def _patched(after: bytes, delta: List[Any]) -> bytes:
    return b"".join(part.encode("latin-1") if isinstance(part, str) else after[part[0]:part[0] + part[1]] for part in delta)


def _with_new(card: RawCard, old: RawCard, new: RawCard) -> RawCard:
    """The card with what a repair made of it, but for what is another value since; prices stay."""
    out = {**card, **{name: value for name, value in new.items() if name not in ("card_sets", "card_prices") and card.get(name) == old.get(name)}}
    if _without_prices({"card_sets": card.get("card_sets")}) == _without_prices({"card_sets": old.get("card_sets")}):
        prices = {s.get("variant_id"): s["set_price"] for s in card.get("card_sets") or [] if "set_price" in s}
        out["card_sets"] = [{**s, "set_price": prices[s["variant_id"]]} if s.get("variant_id") in prices else s for s in new.get("card_sets") or []]
    return out


def _without_prices(card: Mapping[str, Any]) -> Dict[str, Any]:
    return {**{k: v for k, v in card.items() if k != "card_prices"},
            "card_sets": [{k: v for k, v in s.items() if k != "set_price"} for s in card.get("card_sets") or []]}
