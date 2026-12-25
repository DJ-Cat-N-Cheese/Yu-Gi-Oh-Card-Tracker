"""Scanned cards go to the opened product they came from: into its pack and into the collection, one by one.

The worker of the scan session calls :meth:`OpeningFiler.step`. A ready card with one clear fit is saved at once, as one
operation with its own undo (``scan_into_opening.py``). A card that could belong to several products becomes a question
of the session, like any other. A card that fits none stays in the list and is saved with the others. A card nobody
has recognised keeps its place in the pack. Cards are looked at in the order in which they were scanned, because that
is how packs fill up.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from src.core import live
from src.core.actor_context import Actor, acting_as
from src.core.utils import generate_variant_id
from src.services.ledger.model import Hold, Pull, Transaction
from src.services.preferences import Target
from src.services.printing_moves import NAMES, chosen_now
from src.services.scan_into_opening import StorageMissing
from src.services.scan_saving import saving_error
from src.services.scan_session import NO_PRODUCT, STORE, ScanItem, ScanSession, SessionError, summary_of
from src.services.sealed.matching import TICKED, Suggestion
from src.services.sealed.openings import Assignment
from src.services.sealed.yugioh import CardInput

logger = logging.getLogger(__name__)
AGAIN_SECONDS = 2.0
SCANNED = ("camera", "copy")  # cards of the older pages were scanned long before


@dataclass(frozen=True)
class InProduct:
    """Where a scanned card is recorded now."""

    opening_id: str
    name: str
    pack: int
    pull_id: str


@dataclass(frozen=True)
class StillClosed:
    """Marked as sealed, but cards of this list could come out of it."""

    product_id: str
    name: str
    language: Optional[str]
    lot_id: str
    item_ids: Tuple[str, ...]


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def card_of(item: ScanItem, **changes: Any) -> CardInput:
    now = item.model_copy(update=changes)
    return CardInput(card_id=now.card_id, variant_id=now.variant_id or generate_variant_id(now.card_id, now.set_code, now.rarity, now.image_id),
                     name=now.name or "", set_code=now.set_code, rarity=now.rarity or "", image_id=now.image_id, language=now.language,
                     condition=now.condition, first_edition=bool(now.first_edition))


def follow_rename(session: ScanSession, old: str, new: str) -> None:
    """The collection that was chosen for scans stays chosen under its new name. A deleted one stays named, so that the page asks."""
    now = session.state.settings
    if now.collection == old:
        session.update_settings({"collection": new, "before_merge": now.before_merge, "by_itself": now.by_itself, "kept_for": now.kept_for})
        session.renamed_from = old
    elif now.before_merge == old:
        session.update_settings({"before_merge": new})


def follow_merge(session: ScanSession, merged: str, sources: Mapping[str, Mapping[str, str]], undone: bool) -> None:
    """New cards go to the merged collection, like the page does, and with Undo to the one before again. ``sources``: for
    each old one its storages that have another name in the merged one; the cards that wait are for the same place."""
    now = session.state.settings
    if undone and now.collection == merged and now.before_merge in sources:
        storages = {new: old for old, new in sources[now.before_merge].items()}
        session.update_settings({"collection": now.before_merge, "by_itself": now.by_itself, "kept_for": now.kept_for})
        session.renamed_from = merged
    elif not undone and now.collection in sources:
        storages = dict(sources[now.collection])
        session.update_settings({"collection": merged, "before_merge": now.collection, "by_itself": now.by_itself, "kept_for": now.kept_for})
    else:
        return
    if storages:
        session.rename_storages("", storages, is_target=True)  # cards that are saved already lie in the old one


class OpeningFiler:
    """``scanner``: :class:`src.services.scan_into_opening.OpeningScanner`. ``where``: where the cards of now go."""

    def __init__(self, session: ScanSession, scanner: Any, where: Callable[[], Target]) -> None:
        self.session, self.scanner, self.where = session, scanner, where
        self._looked: Dict[str, Tuple[int, Any]] = {}  # card -> what was known when it fitted nowhere, or its place was kept
        self._no_storage: Dict[str, Tuple[Any, ...]] = {}  # card -> what was known when its storage was not there; it waits for another one
        self._closed: Dict[str, List[Any]] = {}  # card -> products it could come from that are still marked as sealed
        self._ticked = (-1, 0)  # entries in the ledger, cards ticked off
        self._again_at = 0.0
        session.file_cards = self.step
        session.to_be_filed = self.waiting
        session.is_undone = self._is_undone
        session.take_back = self.take_back

    @property
    def openings(self) -> Any:
        return self.scanner.openings

    @property
    def ledger(self) -> Any:
        return self.scanner.ledger

    # ------------------------------------------------------------------ what there is
    def _running(self) -> Dict[str, Transaction]:
        return {tx.id: tx for tx in self.ledger.records("tx", Transaction).values()
                if tx.type == "open" and not tx.open.finished and tx.open.plan.get("product_type") != "case"}

    def _sealed(self) -> bool:
        return any(lot.item.kind == "sealed" and lot.on_hand > 0 for lot in self.ledger.book().lots.values())

    def _situation(self) -> Any:
        """Changes when a card that fitted nowhere has to be looked at again. ``None``: there is nothing a card could belong to."""
        running, settings = self._running(), self.session.state.settings
        if not running and not self._sealed():
            return None
        return (tuple(sorted(running)), self._ticks(), self.openings.scanning_into(), tuple(settings.not_from), self.where().collection)

    def _ticks(self) -> int:
        """How many cards were ticked off. One that was scanned before can be among them."""
        written = len(self.ledger.journal.operations)
        if self._ticked[0] != written:
            self._ticked = written, sum(1 for pull in self.ledger.records("pull", Pull).values() if (pull.source_ref or "").startswith(TICKED))
        return self._ticked[1]

    def _order(self, situation: Any) -> List[ScanItem]:
        """Cards that still have to be looked at. The rest waits for one that is still being read."""
        out = []
        for item in sorted(self.session.state.items.values(), key=lambda item: item.order):
            if item.state == "reading":
                break
            if item.source in SCANNED and self._looked.get(item.id) != (item.revision, situation) and not self._lacks_storage(item, situation) and (
                    item.state == "ready" or item.state == "needs_review" and item.question != "product"):
                out.append(item)
        return out

    def _lacks_storage(self, item: ScanItem, situation: Any) -> bool:
        """Its storage was deleted. The page asks for another one; Undo of the deletion changes the collection."""
        return item.id in self._no_storage and self._no_storage[item.id] == self._storage_known(item, situation)

    def _storage_known(self, item: ScanItem, situation: Any) -> Tuple[Any, ...]:
        try:
            file = os.stat(os.path.join(self.scanner.operations.store.data_dir, situation[-1]))
        except OSError:
            return item.revision, situation
        return item.revision, situation, file.st_mtime_ns, file.st_size

    def waiting(self) -> Set[str]:
        """Ready cards whose product is not decided yet. They must not be saved as cards from nowhere. As long as it is
        open where cards go, that is all of them."""
        try:
            situation = self._situation()
        except Exception:  # the ledger cannot be read; saving into the collection still works, and the page says what is damaged
            return set()
        if situation is None:
            return set()
        return {item.id for item in self.session.state.items.values()
                if item.state == "ready" and item.source in SCANNED and self._looked.get(item.id) != (item.revision, situation)
                and not self._lacks_storage(item, situation)}

    def places(self) -> Dict[str, InProduct]:
        """Every scan that is recorded in a product, by its id."""
        running = self.ledger.records("tx", Transaction)
        return {pull.source_ref: InProduct(pull.opening_id, running[pull.opening_id].open.plan.get("product_name") or "", pull.unit, pull.id)
                for pull in self.ledger.records("pull", Pull).values() if pull.source_ref and pull.opening_id in running}

    def still_closed(self) -> List[StillClosed]:
        declined, found = set(self.session.state.settings.not_from), {}
        for item_id, products in list(self._closed.items()):  # the worker adds to it meanwhile
            item = self.session.state.items.get(item_id)
            if item is None or item.state != "ready" or item.product:
                continue
            for one in products:
                if one.product_id not in declined:
                    found.setdefault((one.product_id, one.language), (one, []))[1].append(item_id)
        return [StillClosed(one.product_id, one.name, one.language, one.lot_id, tuple(ids)) for one, ids in found.values()]

    def suggestion(self, item: ScanItem) -> Suggestion:
        """Where this card could come from. A product that was opened after the card was scanned is not among them."""
        [found] = self.openings.suggest([(card_of(item), item.id)])
        declined, running = set(self.session.state.settings.not_from), self._running()
        found.candidates = [one for one in found.candidates if one.opening_id not in declined and one.opening_id in running
                            and _moment(running[one.opening_id].created_at) <= _moment(item.created_at)]
        return found

    # ------------------------------------------------------------------ one card after the other
    def step(self) -> bool:
        """The next card. ``False``: there is nothing to do."""
        if time.monotonic() < self._again_at:
            return False
        try:
            if self._free_place():
                return True
            situation = self._situation()
            if situation is None or not situation[-1]:
                return False
            items = self._order(situation)
            if not items:
                return False
            for gone in self._looked.keys() - self.session.state.items.keys():
                self._looked.pop(gone, None)
                self._closed.pop(gone, None)
                self._no_storage.pop(gone, None)
            with acting_as(Actor("system", "Scanner", source="scan")):
                changed = self._look(items[0], situation)
            if len(items) == 1 or changed:
                live.publish("scan", "products.changed", {})
            return True
        except SessionError:  # the card was changed while it was looked at
            return True
        except Exception as error:
            logger.warning("Scanned cards are not put to their product yet, trying again (%s)", type(error).__name__)
            self._again_at = time.monotonic() + AGAIN_SECONDS
            return False

    def _look(self, item: ScanItem, situation: Any) -> bool:
        seen = (item.revision, situation)
        if item.state == "needs_review":
            if situation[0]:
                self.openings.hold(item.id, reason=item.question or "")
            self._looked[item.id] = seen
            return False
        if item.product == NO_PRODUCT:
            self._looked[item.id] = seen
            return False
        if not item.product and not item.product_order:
            found = self.suggestion(item)
            self._closed[item.id] = list(found.closed)
            fits = {one.opening_id for one in found.candidates}
            if found.ticked and not fits and not found.orders:
                self.session.ask_product(item, f"It is ticked off in {found.ticked}, so your collection has it already. Discard this scan, "
                                               "or say \"Not from a product\" if it is one more copy.")
                return True
            if found.decision == "auto" and found.opening_id not in fits or not fits and not found.orders and found.decision != "assigned":
                self._looked[item.id] = seen  # it is from no opened product, and is saved with the others
                return False
            if not situation[0] and found.decision == "from_order":
                self._looked[item.id] = seen  # an order alone does not take cards out of the list
                return False
            if found.decision == "choose":
                self.session.ask_product(item, found.note)
                return True
        try:
            saved = self._save(item, situation[-1])
        except StorageMissing:
            self._no_storage[item.id] = self._storage_known(item, situation)
            return False
        except ValueError as error:  # also a conflict: the pack is full
            if self.where().collection != situation[-1]:  # it was renamed at this moment; the card goes there with the next step
                return True
            self.session.ask_product(item, str(error)[:1].upper() + str(error)[1:])
            return True
        if saved.operation_id is None:
            self.session.ask_product(item, " ".join(saved.result.warnings))
        elif self.session.item(item.id).state != "saved":  # it was saved under this id before, and is not to be saved again
            self.session.mark_saved([item.id], saved.operation_id, situation[-1], item.device, filed=True)
        return True

    def _save(self, item: ScanItem, filename: str) -> Any:
        from src.services.scan_into_opening import Place

        def check() -> None:
            now = self.session.state.items.get(item.id)
            if now is None or now.revision != item.revision or now.state != "ready" or self.where().collection != filename:
                raise SessionError("item_changed", "This card was changed meanwhile.")

        place = Place(filename, item.storage, item.position, item.created_at, locks=[lambda: self.session.lock], check=check,
                      follow=[{"store": STORE, "data": {"item_ids": [item.id], "collection": filename, "device": item.device, "filed": True}}],
                      undo_follow=[{"store": STORE, "data": {"items": [item.model_dump(mode="json")], "filed": True}}])
        given = Assignment(card=card_of(item), source_ref=item.id, opening_id=item.product, pack=item.product_pack if item.product else None,
                           order_lot_id=item.product_order)
        return self.scanner.record(given, place)

    def _free_place(self) -> bool:
        """A place that was kept for a card which turned out to be none, or to be from somewhere else."""
        items, gone = self.session.state.items, set(self.session.state.gone)
        free = [hold.source_ref for hold in self.ledger.records("hold", Hold).values()
                if (item := items.get(hold.source_ref)) is None and hold.source_ref in gone
                or item is not None and (item.state in ("saved", "removed") or item.product == NO_PRODUCT)]
        if free:
            self.openings.drop_holds(free)
        return bool(free)

    # ------------------------------------------------------------------ what a person says
    def say(self, seen: Mapping[str, int], opening_id: Optional[str], *, pack: Optional[int] = None, order_lot_id: Optional[str] = None) -> Optional[str]:
        """These cards are from this product and pack, or with ``None`` from none. Returns the operation, if they are saved already."""
        items = [self.session.item(item_id) for item_id in seen]
        if opening_id is not None and opening_id not in self._running():
            raise SessionError("opening_finished", "This product is not open any more.", field="opening_id")
        filed = [item for item in items if item.state == "saved" and item.filed]
        if not filed:
            self.session.say_product(seen, opening_id or NO_PRODUCT, pack, order_lot_id)
            return None
        if len(filed) < len(items):
            raise SessionError("not_together", "Some of these cards are saved already and some are not. Change them one after the other.")
        self._refuse_changed(items, seen)
        ids = [item.id for item in items]
        if opening_id is None:
            done = self.openings.release([i for i in ids if i in self.places()], order_lot_id=order_lot_id)
        else:
            recorded = self.places()
            if any(i not in recorded for i in ids):
                done, _ = self.openings.assign([Assignment(card=card_of(item), source_ref=item.id, opening_id=opening_id, pack=pack) for item in items
                                                if item.id not in recorded])
                if any(i in recorded for i in ids):
                    done = self.openings.move([i for i in ids if i in recorded], opening_id, pack=pack)
            else:
                done = self.openings.move(ids, opening_id, pack=pack)
        if done.operation_id:
            self._note(summary_of("Moved", items), done.operation_id, ids)
        return done.operation_id

    def _note(self, summary: str, operation_id: str, item_ids: Sequence[str]) -> None:
        """For Undo on this page. The change is saved by now, so a full disk must not make it look refused."""
        try:
            self.session.note_operation(summary, operation_id, item_ids)
        except OSError as error:
            logger.warning("A change is saved, but not in the undo list of the scan page (%s)", type(error).__name__)

    @staticmethod
    def _refuse_changed(items: Sequence[ScanItem], seen: Mapping[str, int]) -> None:
        changed = [item for item in items if seen[item.id] != item.revision]
        if changed:
            raise SessionError("item_changed", "This card was changed meanwhile. Look again." if len(items) == 1 else "Some of these cards were changed meanwhile. Look again.",
                               current={"items": [{"id": item.id, "revision": item.revision} for item in changed]})

    def _filed(self, item_id: str, revision: int) -> ScanItem:
        item = self.session.item(item_id)
        if item.state != "saved" or not item.filed:
            raise SessionError("not_filed", "This card is not saved with a product.")
        self._refuse_changed([item], {item_id: revision})
        return item

    def correct(self, item_id: str, revision: int, changes: Dict[str, Any]) -> Tuple[ScanItem, str]:
        """The scan was read wrong: another printing in the collection and in the pack together."""
        item = self._filed(item_id, revision)
        changes = {name: value for name, value in changes.items() if getattr(item, name) != value}
        if changes.keys() & {"storage", "position"}:
            raise SessionError("saved_already", "This card is in the collection already. Move it there.", field="storage")
        if not changes:
            return item, ""
        self.session.refuse_contradiction(item, changes.get("card_id", item.card_id), changes.get("set_code", item.set_code), changes.get("language", item.language))
        if not changes.keys().isdisjoint(NAMES):
            changes["corrected"] = chosen_now(item.corrected)
        before = {name: getattr(item, name) for name in (*changes, *(NAMES if "corrected" in changes else ()))}
        # The copy may have another condition by now. What nobody changed here stays as it is there.
        said = card_of(item, **changes).model_copy(update={name: None for name in ("condition", "first_edition", "language") if name not in changes})
        _, operation_id, _ = self.scanner.correct(item.id, said, follow=self._change(item, changes), undo_follow=self._change(item, before), locks=[lambda: self.session.lock])
        self._note(summary_of("Changed", [item]), operation_id, [item.id])
        return self.session.item(item_id), operation_id

    def take_out(self, item_id: str, revision: int) -> str:
        """It should not have been saved, for example because it was scanned twice: out of the collection and its pack."""
        item = self._filed(item_id, revision)
        _, operation_id, _ = self.scanner.take_out(item.id, follow=self._change(item, {"state": "removed"}), undo_follow=self._change(item, {"state": "saved"}), sure=True,
                                                    locks=[lambda: self.session.lock])
        self._note(summary_of("Removed", [item]), operation_id, [item.id])
        return operation_id

    def take_back(self, items: Sequence[ScanItem], step: str) -> None:
        """Undo of an answer: its cards leave the collection and their packs, and the questions stand again. All of them
        can be taken out, or none is."""
        place = 1
        try:
            self.scanner.check_take_out([item.id for item in items])
            for place, item in enumerate(items, 1):
                back = {"item_ids": [item.id], "take_back": item.operation_id, "step": step if place == len(items) else None}
                again = item.model_dump(mode="json", exclude={"id", "order", "revision", "created_at", "changed_at"})
                self.scanner.take_out(item.id, whole=True, follow=[{"store": STORE, "data": back}], undo_follow=self._change(item, again), locks=[lambda: self.session.lock])
        except Exception as error:
            refused = saving_error(error)
            if place > 1:  # somebody changed it between the look and the work
                raise SessionError("cannot_undo", f"{place - 1} of {len(items)} cards are out of the collection again, the others are still in it. Try again.") from error
            if refused is error and isinstance(error, ValueError):
                raise SessionError("cannot_undo", f"{str(error)[:1].upper()}{str(error)[1:]}") from error
            raise refused from error

    @staticmethod
    def _change(item: ScanItem, fields: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"store": STORE, "data": {"item_ids": [item.id], "fields": fields}}]

    def _is_undone(self, operation_id: str) -> bool:
        return operation_id in self.ledger.journal.undone or operation_id in self.scanner.operations._undone
