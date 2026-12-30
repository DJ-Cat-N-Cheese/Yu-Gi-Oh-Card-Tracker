"""Scanning while a product is open: every recognised card is saved at once.

One operation (``operations.py``) adds the copy to the collection and assigns it to product and pack, and has
its own undo. There is no collected commit at the end. The same ``source_ref`` never records twice: not after
a retry, a crash, or from a second device. After an undo the scan counts as taken out and is asked about.

A card that does not clearly belong to one product is not saved; the answer says what to ask. A card nobody
has identified keeps its place in the pack (:meth:`OpeningScanner.hold`) until it is decided in Review.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Callable, ContextManager, Dict, List, Literal, Optional, Sequence, Set, Tuple

from src.core.models import ApiCard, Collection, CollectionEntry, CollectionVariant, language_key, meant_first
from src.core.stack_cost import take_copies
from src.core.stack_origin import stack_key
from src.services.collection_editor import CollectionEditor, remove_entry
from src.services.collection_merges import CollectionMerges, Leg
from src.services.ledger.model import Hold, ItemRef, Pull
from src.services.ledger.service import Amount, ConflictError, Draft, NotFoundError
from src.services.operations import Done, Operations, Parts, operations
from src.services.sealed.matching import TICKED
from src.services.sealed.openings import AssignResult, Assignment, OpeningService, StateChanged, _card_of, opening_service
from src.services.sealed.yugioh import CardInput, code_language, corrected_to, in_language, same_language
from src.services.stack_history import as_named_now, certain_copies, changes_since, moment_of, own_copies_only, printing_now, renames, without_undone

NAMES = ("scan card", "correct scan")
TICK = "tick contents"
TAKEN_OUT = "take out scan"
TRIES = 5
Steps = List[Dict[str, Any]]
Locks = Sequence[Callable[[], ContextManager[Any]]]  # of the stores that follow, taken before the collection


@dataclass
class ScanSaved:
    """``operation_id`` None: nothing was saved, ``result`` says why."""

    result: AssignResult
    operation_id: Optional[str] = None
    replayed: bool = False


@dataclass
class Copy:
    """Where one scanned card lies in a collection."""

    card_id: int
    variant_id: str
    condition: str
    language: str
    first_edition: bool
    storage: Optional[str]
    position: Optional[str]


class _Changed(Exception):
    """The scan was saved, corrected or moved between looking for it and the locks."""


class _NotSaved(Exception):
    def __init__(self, row: Dict[str, Any]) -> None:
        super().__init__(row["status"])
        self.row = row


@dataclass
class Place:
    """Where the copy goes."""

    collection: str
    storage: Optional[str] = None
    position: Optional[str] = None
    scanned_at: Optional[str] = None  # ISO time
    follow: Steps = field(default_factory=list)  # other stores to bring in step, see ``Operations.add_store``
    undo_follow: Steps = field(default_factory=list)
    locks: Locks = ()  # of those stores, taken before the collection
    check: Callable[[], None] = lambda: None  # under every lock: raises if the card is another one by now


def taken_out(rows: Sequence[Dict[str, Any]]) -> Set[str]:
    """The scans whose card was taken out again and did not come back. ``rows``: ``Operations.list()``, newest first."""
    last: Dict[str, str] = {}
    for row in rows:
        ref = row["result"].get("source_ref")
        if ref and row["name"] in (*NAMES, TAKEN_OUT) and row["state"] == "done" and not row["undone"]:
            last.setdefault(ref, row["name"])
    return {ref for ref, name in last.items() if name == TAKEN_OUT}


def request_of(source_ref: str) -> str:
    return "scan:" + hashlib.sha256(source_ref.encode("utf-8")).hexdigest()[:32]


class OpeningScanner:
    def __init__(self, service: Operations, openings: OpeningService) -> None:
        self.operations, self.openings = service, openings

    @property
    def ledger(self) -> Any:
        return self.openings.ledger

    # ------------------------------------------------------------------ saving
    def record(self, given: Assignment, place: Place, *, ordinary: bool = False, preferred_id: Optional[str] = None,
               by: Literal["owner", "agent"] = "owner") -> ScanSaved:
        """Save one card. Without a choice in ``given`` only a clear fit is saved. ``ordinary``: the owner says it
        belongs to no opened product; then it is only added to the collection."""
        if not given.source_ref:
            raise ValueError("source_ref is needed, so that no scan is counted twice")
        if ordinary and (given.opening_id or given.order_lot_id):
            raise ValueError("an ordinary card belongs to no opened product and no order")
        language = _checked(given.card)
        ref = given.source_ref

        def ordinary_card(draft: Draft) -> Dict[str, Any]:
            earlier = next((p for p in draft.pulls().values() if p.source_ref == ref), None)
            if earlier is not None:
                return {"rows": [{"status": "already_assigned", "source_ref": ref, "pull_id": earlier.id, "warnings": []}]}
            self.openings._drop(draft, {ref})
            return {"rows": [{"status": "ordinary", "source_ref": ref, "warnings": []}]}

        change = ordinary_card if ordinary else self.openings.recording([given], preferred_id, by)

        def prepare(collection: Collection) -> Parts:
            place.check()
            self.ledger.book()  # catches up with the file
            draft = Draft(self.ledger)
            [row] = change(draft)["rows"]  # looked at first: the collection only changes if the card is recorded
            if row["status"] not in (("ordinary",) if ordinary else ("assigned", "from_order")):
                raise _NotSaved(row)
            copy = _add(collection, given.card, language, place)
            return Parts({"source_ref": ref, "copy": vars(copy)}, _summary(given.card, row["status"]),
                         self._ledger("scan card", change, given.card) if draft.changes else None,
                         list(place.follow), list(place.undo_follow), history=("opening", "create"))

        key, last = request_of(ref), self._last(ref)
        if last is not None and last["name"] == TAKEN_OUT:
            if not (last["result"].get("answer_undone") or ordinary or given.opening_id or given.order_lot_id):  # a late retry must not bring it back
                row = {"status": "needs_choice", "source_ref": ref, "warnings": ["You took this card out before."]}
                return ScanSaved(self._result(row, given, preferred_id))
            key += f":{last['id']}"
        try:
            done = self.operations.run("scan card", prepare, collection=place.collection, request_id=key, of_card=True, locks=place.locks)
        except _NotSaved as exc:
            return ScanSaved(self._result(exc.row, given, preferred_id))
        self.openings.target.used()
        if done.replayed and any(h.source_ref == ref for h in self.ledger.records("hold", Hold).values()):
            self.openings.drop_holds([ref])  # taken out, kept a place, and then the first was undone
        [row] = done.result.get("rows") or [{"status": "ordinary", "source_ref": ref, "warnings": []}]
        return ScanSaved(self._result(row, given, preferred_id), done.operation_id, done.replayed)

    def _ledger(self, name: str, change: Callable[[Draft], Dict[str, Any]], card: CardInput) -> Callable[[str], Any]:
        return lambda key: self.ledger.run(name, change, summary=f"Scanned {card.name or card.set_code}", request_id=key,
                                           entity="opening", action="create")

    def _result(self, row: Dict[str, Any], given: Assignment, preferred_id: Optional[str]) -> AssignResult:
        pull = self.ledger.records("pull", Pull).get(row.get("pull_id") or "")
        out = AssignResult(row["status"], row["source_ref"], row.get("pull_id"), pull.opening_id if pull else row.get("opening_id"),
                           pull.unit if pull else None, warnings=row["warnings"], twin_id=row.get("twin_id"))
        if row["status"] in ("needs_choice", "ordinary"):
            [out.suggestion] = self.openings.suggest([(given.card, given.source_ref)], preferred_id=preferred_id)
        return out

    # ------------------------------------------------------------------ cards that nobody has to scan
    def tick(self, opening_id: str, slots: Optional[Dict[str, int]], place: Place, *, condition: str, language: Optional[str], first_edition: bool,
             request_id: Optional[str] = None) -> Done:
        """Tick cards off the list of fixed contents, and put each copy into the collection, as one operation. Cards that
        were scanned or ticked off already are on the list as recorded, so none is added twice. ``language`` None: that of
        the opened product, else the one the set code names, else English."""
        call = uuid.uuid4().hex[:12]

        def copy_of(item: ItemRef, number: int, opened: Optional[str]) -> Tuple[ItemRef, str]:
            info = item.info
            if not info.get("set_code") or not info.get("variant_id"):
                raise ConflictError(f"the list of contents does not say which printing of {item.label or item.key} it is; choose it there first")
            one = CardInput(card_id=info["card_id"], variant_id=info["variant_id"], name=item.label.removesuffix(info["set_code"]).strip(),
                            set_code=info["set_code"], rarity=info.get("rarity") or "", image_id=info.get("image_id"), condition=condition,
                            first_edition=first_edition)
            one = in_language(one, language or opened or code_language(one.set_code) or "EN")
            return one.item(), f"{TICKED}{call}:{number}"

        change = self.openings.ticking(opening_id, slots, copy_of)

        def prepare(collection: Collection) -> Parts:
            self.ledger.book()  # catches up with the file
            draft = Draft(self.ledger)
            ids = change(draft)["pull_ids"]
            if not ids:
                raise StateChanged("all of these cards are recorded already")
            copies, pulls = {}, draft.pulls()
            for pull_id in ids:
                one = _card_of(pulls[pull_id])
                copies[pulls[pull_id].source_ref] = {**vars(_add(collection, one, _checked(one), place)), "label": f"{one.name} ({one.set_code})"}
            summary = f"Ticked off {len(ids)} {'card' if len(ids) == 1 else 'cards'} of {self.openings.name_of(opening_id)}"
            return Parts({"id": opening_id, "copies": copies}, summary, lambda key: self.ledger.run(
                TICK, change, summary=summary, request_id=key, entity="opening", action="create"), history=("opening", "create"))

        return self.operations.run(TICK, prepare, collection=place.collection, request_id=request_id,
                                   payload=[opening_id, slots, place.collection, place.storage, condition, language, first_edition])

    # ------------------------------------------------------------------ corrections
    def correct(self, name: str, card: CardInput, *, value: Optional[Amount] = None, market_value: bool = False,
                request_id: Optional[str] = None, follow: Steps = (), undo_follow: Steps = (), locks: Locks = ()) -> Tuple[Dict[str, Any], str, bool]:
        """The scan was read wrong: another printing, in the collection and in the opened product together.
        ``name``: pull id or source_ref. Raises :class:`NotFoundError` if this service did not save the card."""
        payload = [name, card, value, market_value]
        again = self.operations.answered("correct scan", payload, request_id)
        if again is not None:
            return again.result, again.operation_id, True
        return self._with_found(name, lambda pull, saved: self._correct(name, pull, saved, card, value, market_value, payload, request_id, follow, undo_follow, locks))

    def _with_found(self, name: str, work: Callable[[Optional[Pull], Dict[str, Any]], Done]) -> Tuple[Dict[str, Any], str, bool]:
        """Look for the scan and work with it. If it is another one under the locks, look again."""
        for _ in range(TRIES):
            try:
                done = work(*self._find(name))
                return done.result, done.operation_id, done.replayed
            except _Changed:
                continue
        raise ConflictError("this card is being changed at the moment; try again")

    def _still(self, name: str, pull: Optional[Pull], saved: Dict[str, Any]) -> None:
        """Under the locks: what is about to be changed is what was found."""
        self.ledger.book()  # catches up with the file
        now, last = self._find(name)
        if last["id"] != saved["id"] or now != pull or self._file(last) != self._file(saved):
            raise _Changed

    def _correct(self, name: str, pull: Optional[Pull], saved: Dict[str, Any], card: CardInput, value: Optional[Amount], market_value: bool,
                 payload: Any, request_id: Optional[str], follow: Steps, undo_follow: Steps, locks: Locks) -> Done:
        def prepare(collection: Collection) -> Parts:
            self._still(name, pull, saved)
            taken, why = self._remove(collection, pull, saved)
            entry, scanned_at = taken or (saved["result"]["copy"], None)
            # What is not said stays as the copy is now, not as it was scanned.
            right = corrected_to(card, entry["language"], pull.item.info.get("set_code") if pull else None)
            given = right.model_copy(update={"condition": card.condition or entry["condition"],
                                            "first_edition": entry["first_edition"] if card.first_edition is None else card.first_edition})
            change = self.openings.correcting(pull.id, given, value, market_value) if pull else None
            if taken:
                copy = vars(_add(collection, given, str(given.language), Place("", entry["storage"], entry["position"], scanned_at)))
            else:  # nothing in the collection belongs to this scan any more
                copy = {**entry, "card_id": given.card_id, "variant_id": given.variant_id, "gone": True}
            return Parts({"source_ref": saved["result"]["source_ref"], "copy": copy, **why},
                         f"Corrected a scanned card to {given.name or given.set_code}",
                         self._ledger("correct scan", change, card) if change else None, list(follow), list(undo_follow),
                         history=("opening", "create"))

        return self.operations.run("correct scan", prepare, collection=self._file(saved), request_id=request_id,
                                   payload=payload, locks=locks)

    def check_take_out(self, names: Sequence[str]) -> None:
        """Raises unless every one of these cards can be taken out of both the collection and its product."""
        collections: Dict[str, Collection] = {}
        for name in names:
            pull, saved = self._find(name)
            file = self._file(saved)
            if file not in collections:
                collections[file] = self.operations.store.load_collection(file)  # nothing of it is written
            self._take_whole(collections[file], pull, saved)

    def _take_whole(self, collection: Collection, pull: Optional[Pull], saved: Dict[str, Any]) -> None:
        taken, why = self._remove(collection, pull, saved)
        if taken is None:
            raise ConflictError(why["warnings"][0])

    def take_out(self, name: str, *, request_id: Optional[str] = None, follow: Steps = (), undo_follow: Steps = (), locks: Locks = (),
                 whole: bool = False, sure: bool = False) -> Tuple[Dict[str, Any], str, bool]:
        """This card should not have been saved, for example because it was scanned twice: it leaves the collection
        and its pack, also after it was corrected or moved to another pack. ``whole``: only the answer about it is
        taken back, so the next answer saves it again. Refused if its copy is not found. ``sure``: also refused if the
        collection has such cards and nobody can say which one it is; else only its product changes, with a warning."""
        again = self.operations.answered(TAKEN_OUT, name, request_id)
        if again is not None:
            return again.result, again.operation_id, True
        return self._with_found(name, lambda pull, saved: self._take_out(name, pull, saved, request_id, follow, undo_follow, locks, whole, sure))

    def _take_out(self, name: str, pull: Optional[Pull], saved: Dict[str, Any], request_id: Optional[str], follow: Steps, undo_follow: Steps,
                  locks: Locks, whole: bool, sure: bool) -> Done:
        change = self.openings.releasing([pull.id], undone=whole) if pull else None

        def prepare(collection: Collection) -> Parts:
            self._still(name, pull, saved)
            taken, why = self._remove(collection, pull, saved, sure)
            if whole and taken is None:
                raise ConflictError(why["warnings"][0])
            return Parts({"source_ref": saved["result"]["source_ref"], **({"answer_undone": True} if whole else {}), **why}, f"Took out: {saved['summary']}",
                         (lambda key: self.ledger.run(TAKEN_OUT, change, summary="Took a scanned card out", request_id=key,
                                                      entity="opening", action="delete")) if change else None,
                         list(follow), list(undo_follow), history=("opening", "delete"))

        return self.operations.run(TAKEN_OUT, prepare, collection=self._file(saved), request_id=request_id, payload=name, locks=locks)

    def _remove(self, collection: Collection, pull: Optional[Pull],
                saved: Dict[str, Any], sure: bool = False) -> Tuple[Optional[Tuple[Dict[str, Any], Optional[str]]], Dict[str, List[str]]]:
        """Take the scanned copy out of the collection: from where it was saved, or where a recorded move put it. If
        it cannot be told from another copy of the same card, neither is touched. Without it, only the opened product changes, and the answer says so."""
        lot = self.ledger.book().lots.get(pull.id) if pull else None
        if lot is not None and lot.used:
            return None, {"warnings": ["This copy was sold or given away already, so your collection stays as it is."]}
        now = self._where(saved)
        taken = _take(collection, now) if now else None
        if taken is not None:
            return taken, {}
        if pull is None or sure and not saved["result"]["copy"].get("gone") and _stacks(collection, saved["result"]["copy"]):
            raise ConflictError(f"{saved['summary']}: it is not clear any more where this copy is. Nothing was changed; "
                                "if you still have it, correct it on its card page")
        return None, {"warnings": ["It is not clear any more where this copy is, so your collection stays as it is. If you still have it, "
                                   "correct it on its card page."]}

    def _where(self, saved: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The stack the scanned copy certainly lies in now. ``None``: gone, or nobody can tell it from others."""
        copy, rows = saved["result"]["copy"], self.operations.list(limit=1_000_000)
        if copy.get("gone"):
            return None
        put = (copy["condition"], copy["language"], copy["first_edition"], copy["storage"], copy["position"])
        now, way = self._file(saved), self._way(saved)
        if way[-1].names.now() != now:
            return None  # the history does not say how it came there
        files = {saved["collection"], now, *(name for leg in way for name in leg.names.every())}
        renamed = renames(rows, files)  # the catalog was corrected since
        printing = printing_now((copy["card_id"], copy["variant_id"]), moment_of(saved["at"]), renamed)
        changes = as_named_now(without_undone(changes_since(files, saved["at"]), rows), renamed)
        there = self._along(way, {put: 1}, printing, changes, own_copies_only(rows))
        return {**copy, "variant_id": printing[1], **dict(zip(("condition", "language", "first_edition", "storage", "position"), next(iter(there))))} if there else None

    @staticmethod
    def _along(way: List[Leg], there: Dict[Any, int], printing: Tuple[int, str], changes: List[Any], others: Set[Any]) -> Dict[Any, int]:
        """Where the copies lie now that went through these collections. Only what happened to a collection while it had
        that name counts: another one can have had it before or after."""
        for leg, after in zip(way, [*way[1:], None]):
            meant = [one for one in changes if leg.since <= (at := moment_of(one["timestamp"])) and (after is None or at < after.since)
                     and one["entity_id"] == leg.names.at(at)]
            there = certain_copies(there, printing, meant, others)
            if after is None:
                break
            merged: Dict[Any, int] = {}
            for (condition, language, first_edition, storage, position), count in there.items():
                def key(place: Optional[str]) -> str:
                    return stack_key(*printing, {"condition": condition, "language": language, "first_edition": first_edition,
                                                 "storage_location": place, "storage_position": position})
                into, end = leg.moved.get(key(storage)), f"|{position or ''}"
                start = key(None).removesuffix(end)  # a merge only changes the storage, which stands between the two
                if into is not None and into.startswith(start) and into.endswith(end):
                    put = (condition, language, first_edition, into[len(start):-len(end)] or None, position)
                    merged[put] = merged.get(put, 0) + count
            there = merged
        return there

    def saved_by_scan(self, name: str) -> bool:
        """Whether this card of an opened product was put into the collection by its scan."""
        try:
            return self._find(name)[0] is not None
        except NotFoundError:
            return False

    def _find(self, name: str) -> Tuple[Optional[Pull], Dict[str, Any]]:
        pulls = self.ledger.records("pull", Pull)
        pull = pulls.get(name) or next((p for p in pulls.values() if p.source_ref == name), None)
        ref = pull.source_ref if pull else name
        saved = self._last(ref) if ref else None
        if saved is None or saved["name"] == TAKEN_OUT:
            raise NotFoundError(f"no scanned card {name} was saved")
        return pull, saved

    def _last(self, source_ref: str) -> Optional[Dict[str, Any]]:
        """The latest operation in force that saved, corrected or took out this scan, or ticked this card off."""
        for row in self.operations.list(limit=1_000_000):
            if row["undone"] or row["state"] != "done" or row["name"] not in (*NAMES, TICK, TAKEN_OUT):
                continue
            if row["result"].get("source_ref") == source_ref:
                return row
            copy = (row["result"].get("copies") or {}).get(source_ref)
            if copy is not None:  # one of several in this operation
                return {**row, "summary": f"Ticked off {copy['label']}", "result": {"source_ref": source_ref, "copy": copy}}
        return None

    def _file(self, saved: Dict[str, Any]) -> str:
        try:
            return self.operations.where_now(saved, None)
        except ConflictError:
            way = self._way(saved)
            now = way[-1].names.now()
            if len(way) == 1 or now not in self.operations.store.list_collections():
                raise
            return now

    def _way(self, saved: Dict[str, Any]) -> List[Leg]:
        """The collections this scan went through since it was saved: they were merged, and the old ones deleted."""
        return CollectionMerges(self.operations.store).way(saved["collection"], saved["at"])


# --------------------------------------------------------------------------- one copy in a collection


class StorageMissing(ConflictError):
    """The card was to go into a storage that was deleted."""


def _checked(card: CardInput) -> str:
    """The language of the copy. What nobody knows is not guessed: the card has to be decided first."""
    language = code_language(card.set_code) or same_language(card.language)
    if language is None or card.first_edition is None:
        raise ValueError(f"{'the language' if language is None else 'the edition'} of the card is not known; decide it first")
    return language


def _summary(card: CardInput, status: str) -> str:
    name = f"{card.name or card.card_id} ({card.set_code})"
    return f"Scanned {name}" + {"assigned": " from an opened product", "from_order": ", which was ordered"}.get(status, "")


def _add(collection: Collection, card: CardInput, language: str, place: Place) -> Copy:
    if place.storage and place.storage not in {s.name for s in collection.storage_definitions}:
        raise StorageMissing(f"this collection has no storage called {place.storage}")
    copy = Copy(card.card_id, card.variant_id, card.condition or "Near Mint", language, bool(card.first_edition),
                place.storage or None, (place.position or "").strip() or None)
    CollectionEditor.apply_change(
        collection, ApiCard(id=card.card_id, name=card.name or "Unknown Card", type="", frameType="", desc=""), card.set_code,
        card.rarity, language, 1, copy.condition, copy.first_edition, image_id=card.image_id, variant_id=card.variant_id,
        mode="ADD", storage_location=copy.storage, storage_position=copy.position)
    entry = next(e for _v, e in _stacks(collection, vars(copy)) if (e.storage_location, e.storage_position) == (copy.storage, copy.position))
    copy = replace(copy, language=entry.language)  # it can have gone onto a stack that spells the language the other way
    if place.scanned_at:
        entry.scanned_at = max(entry.scanned_at or "", place.scanned_at)
    return copy


def _stacks(collection: Collection, copy: Dict[str, Any]) -> List[Tuple[CollectionVariant, CollectionEntry]]:
    """The stacks of this very card, wherever they are; the one spelled like the copy first."""
    return meant_first([(v, e) for c in collection.cards if c.card_id == copy["card_id"] for v in c.variants if v.variant_id == copy["variant_id"]
                        for e in v.entries if (e.condition, language_key(e.language), e.first_edition)
                        == (copy["condition"], language_key(copy["language"]), copy["first_edition"])], copy["language"], lambda place: place[1].language)


def _take(collection: Collection, copy: Dict[str, Any]) -> Optional[Tuple[Dict[str, Any], Optional[str]]]:
    """Take one copy out of exactly this stack. ``None``: there is no such stack (any more)."""
    found = next(((v, e) for v, e in _stacks(collection, copy) if e.quantity > 0
                  and (e.storage_location or None, e.storage_position or None) == (copy["storage"], copy["position"])), None)
    if found is None:
        return None
    variant, entry = found
    scanned_at = entry.scanned_at
    take_copies(entry, 1)
    if entry.quantity == 0:
        remove_entry(variant, entry)
        CollectionEditor.drop_empty(collection, copy["card_id"])
    return copy, scanned_at


opening_scanner = OpeningScanner(operations, opening_service)
