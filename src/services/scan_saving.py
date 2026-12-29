"""Saving the scan session: cards into the collection and out of the list, as one operation or not at all.

The one place that knows the service for combined operations (``src/services/operations.py``, ledger lane). Until
that is part of the app, saving is refused; two separate writes instead of it could save a card twice after a crash.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import io
import logging
import os
import time
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from src.core.audit_snapshots import _entry_key, entry_rows
from src.core.models import ApiCard, Collection, language_key
from src.core.utils import generate_variant_id
from src.services.collection_editor import CollectionEditor
from src.services.scan_session import STORE, PictureKept, ScanItem, ScanSession, SessionError, acting_device, write_private

logger = logging.getLogger(__name__)

NAME = "Save scanned cards"
PICTURES_AT_ONCE = 20  # then the session is written once
HIDE_AGAIN_SECONDS = 60.0
AGAIN_SECONDS, MOST_AGAIN_SECONDS = 5.0, 900.0  # the pause before a picture is tried again: doubled every time
NEVER = (0, 0.0)  # tries, and when the next one may be


def _module(name: str) -> Any:
    return importlib.import_module(name) if importlib.util.find_spec(name) else None


def scan_id_of(item_id: str, saved_as: str) -> str:
    """The same when one save is repeated or made again after an undo, so that a picture is stored once."""
    return hashlib.sha256(f"{item_id}|{saved_as}".encode()).hexdigest()[:32]


def saving_error(error: Exception) -> Exception:
    """An error of the operations service as a refusal for people; anything else as it is."""
    kinds = {kind.__name__ for kind in type(error).__mro__}  # by name: importing the classes needs the service
    if "OperationPending" in kinds:
        return SessionError("operation_pending", str(error), status=503)
    if "ConflictError" in kinds:
        return SessionError("conflict", str(error))
    return error


class ScanSaver:
    """``operations`` and ``card_scans`` are the services of those names; both are looked up when needed."""

    def __init__(self, session: ScanSession, operations: Any = None, card_scans: Any = None, raw_folder: Optional[str] = None) -> None:
        self.session = session
        self._operations, self._card_scans = operations, card_scans
        self.raw_folder = raw_folder or os.path.join("data", "scans", "raw_images")
        self._registered: Any = None
        self._hide_after = 0.0
        self._again: Dict[str, Tuple[int, float]] = {}  # pictures that could not be stored, by card
        session.being_saved = self.being_saved
        session.store_pictures = self.store_pictures

    # ------------------------------------------------------------------ the services
    def operations(self) -> Any:
        """The service, with this session registered as one of its stores. ``None``: not part of the app yet."""
        if self._operations is None:
            module = _module("src.services.operations")
            self._operations = module.operations if module else None
        if self._operations is not None and self._registered is not self._operations:
            self._operations.add_store(STORE, self.follow, lock=lambda: self.session.lock)
            self._registered = self._operations
        return self._operations

    def _scans(self) -> Any:
        if self._card_scans is None:
            module = _module("src.services.card_scans")
            self._card_scans = module.card_scans if module else None
        return self._card_scans

    def available(self) -> bool:
        return self.operations() is not None

    def being_saved(self) -> Iterable[str]:
        operations = self.operations()
        if operations is None:
            return ()
        return [item_id for record in operations.pending() for step in record.get("follow", ()) if step["store"] == STORE
                for item_id in (*step["data"].get("item_ids", ()), *(item["id"] for item in step["data"].get("items", ())))]

    # ------------------------------------------------------------------ saving
    def save(self, filename: str, *, seen: Optional[Mapping[str, int]] = None, request_id: Optional[str] = None) -> Any:
        """Every ready card, or exactly those of ``seen``: the revision that was shown, by card. If one of them is another
        by now, nothing is saved. A card that became ready meanwhile waits for the next save.
        If the collection is renamed or merged at this moment, the cards go along with the ones that come next."""
        operations = self.operations()
        if operations is None:
            raise SessionError("saving_not_ready", "Saving scanned cards is not part of this version yet. The cards stay in the list.", status=503)

        parts = importlib.import_module(type(operations).__module__).Parts

        subject, payload = f"scan_session#{uuid.uuid4().hex}", {"collection": filename, "cards": sorted(seen.items()) if seen is not None else None}

        def prepare(collection: Collection) -> Any:
            if self.session.state.settings.before_merge == filename:
                raise _Moved
            items = self.session.ready()  # here, under every lock: a card that was saved meanwhile is not in it
            if seen and all(self.session.is_saved(item_id) for item_id in seen):
                raise SessionError("already_saved", "These cards were saved already, for example on another device.")
            if not items:
                raise SessionError("nothing_to_save", "There is no card to save.")
            if seen is not None:
                items = [item for item in items if seen.get(item.id) == item.revision]
                other = sorted(seen.keys() - {item.id for item in items})
                if other:
                    raise SessionError("session_changed", f"{len(other)} of these cards changed meanwhile. Look at the list again; nothing was saved.",
                                       current={"item_ids": other})
            if self.session.to_be_filed().intersection(item.id for item in items):
                raise SessionError("still_sorting", "These cards are being put to the product you are opening. Try again in a moment.")
            self._add(collection, items)
            summary = f"Saved {len(items)} scanned card{'' if len(items) == 1 else 's'}"
            return parts(summary=summary, result={"cards": len(items), "collection": filename},
                               follow=[{"store": STORE, "data": {"item_ids": [item.id for item in items], "collection": filename, "device": acting_device.get()}}],
                               undo_follow=[{"store": STORE, "data": {"items": [item.model_dump(mode="json") for item in items]}}])

        while True:
            try:
                return operations.run(NAME, prepare, collection=filename, subject=subject, request_id=request_id, payload=payload, uses_ledger=False,
                                      locks=[lambda: self.session.lock])
            except (_Moved, ValueError):
                now = self.session.state.settings
                is_gone = self.session.renamed_from == filename and not os.path.exists(os.path.join(operations.store.data_dir, filename))
                if not now.collection or not (is_gone or now.before_merge == filename):
                    raise
                filename = now.collection

    @staticmethod
    def _add(collection: Collection, items: List[ScanItem]) -> None:
        known = {storage.name for storage in collection.storage_definitions}
        missing = sorted({item.storage for item in items if item.storage and item.storage not in known})
        if missing:
            raise SessionError("storage_missing", f"This collection has no storage called {', '.join(missing)}.", field="storage",
                               current={"storages": missing})
        for item in items:
            card = ApiCard(id=item.card_id, name=item.name or "", type="", frameType="", desc="")
            CollectionEditor.apply_change(
                collection, card, item.set_code, item.rarity, item.language, 1, item.condition, bool(item.first_edition), image_id=item.image_id,
                variant_id=item.variant_id, mode="ADD", storage_location=item.storage, storage_position=item.position)
            entry = _entry(collection, item)
            if entry is not None:
                entry.scanned_at = max(entry.scanned_at or "", item.created_at)

    # ------------------------------------------------------------------ what follows a save or its undo
    def follow(self, data: Dict[str, Any]) -> None:
        """Called by the operations service, also again after a crash. The pictures follow later, by the worker: other
        requests must not wait for them."""
        if "take_back" in data:
            self.session.taken_back(data["item_ids"][0], data["take_back"], data["step"])
        elif "fields" in data:
            self.session.follow_operation(data["item_ids"], data["fields"], data.get("undoes"), data.get("stay", ()))
        elif data.get("undoes"):
            self.session.mark_unsaved([ScanItem.model_validate(item) for item in data["items"]], data["undoes"], filed=data.get("filed", False))
        else:
            self.session.mark_saved(data["item_ids"], data["operation_id"], data["collection"], data.get("device"), **({"filed": True} if data.get("filed") else {}))

    def store_pictures(self) -> bool:
        """The next few pictures that are due. Repeated after a crash, each is still stored once (``scan_id_of``). One that
        could not be stored stays due and is tried again, less and less often; after a restart at once."""
        hidden = next(iter(self.session.state.hide_scans.items()), None)
        if hidden and time.monotonic() >= self._hide_after:
            try:
                self._hide(*hidden)
            except Exception as error:
                logger.warning("The scans of an undone save are not hidden yet (%s)", type(error).__name__)
                self._hide_after = time.monotonic() + HIDE_AGAIN_SECONDS
            else:
                self.session.scans_hidden(hidden[0])
                return True
        now, still_to_hide = time.monotonic(), self.session.state.hide_scans
        items = [item for item in self.session.pictures_due() if self._again.get(item.id, NEVER)[1] <= now
                 and item.id not in still_to_hide.get(item.saved_as or "", ())][:PICTURES_AT_ONCE]
        if items:
            stacks: _Stacks = {}
            self.session.pictures_stored({item.id: self._store_pictures(item, stacks) for item in items}, items)
        return bool(items)

    def _hide(self, saved_as: str, item_ids: List[str]) -> None:
        """The cards may be corrected before they are saved again, so their scans are hidden: kept for good and out of
        the bin, which only a person fills."""
        scans = self._scans()
        if scans is not None:
            scans.hide([scan_id_of(item_id, saved_as) for item_id in item_ids])

    def _store_pictures(self, item: ScanItem, stacks: "_Stacks") -> PictureKept:
        """The card is saved; whatever happens to its picture must not undo that."""
        settings, scans = self.session.state.settings, self._scans()
        kept = PictureKept()
        try:
            # A scan shows one physical card. One more copy was never in front of the camera.
            if item.source != "copy":
                if settings.keep_card_pictures and scans is not None:
                    kept = self._keep_scan(scans, item, stacks)
                if settings.keep_camera_pictures:
                    self._keep_camera_picture(item)
        except FileNotFoundError:
            if item.source == "camera":  # cards of the older pages came without one
                kept = PictureKept(problem="The picture of this card is not there any more.")
        except _Unreadable:
            kept = PictureKept(problem="The picture of this card cannot be read.")
        except Exception as error:
            tries = self._again.get(item.id, NEVER)[0]
            self._again[item.id] = (tries + 1, time.monotonic() + min(AGAIN_SECONDS * 2 ** tries, MOST_AGAIN_SECONDS))
            logger.warning("The picture of a saved card was not stored, trying again later (%s)", type(error).__name__)
            return PictureKept(problem="The picture of this card could not be stored yet. It is tried again.", again=True)
        self._again.pop(item.id, None)
        return kept

    def _keep_scan(self, scans: Any, item: ScanItem, stacks: "_Stacks") -> PictureKept:
        scan_id, filename = scan_id_of(item.id, item.saved_as or ""), item.collection or ""
        printing = {"variant_id": item.variant_id, "set_code": item.set_code, "rarity": item.rarity, "language": item.language,
                    "first_edition": item.first_edition, "image_id": item.image_id}
        try:
            known = scans.get(scan_id)
        except KeyError:
            known = None
        if known is None:
            with open(self.session.picture_path(item.id, card=True), "rb") as file:
                picture = file.read()
            try:
                known = scans.add(picture, item.card_id, printing, {"file": filename, "key": stack_key(item)}, item.created_at, scan_id=scan_id)
            except Exception:
                if not _is_picture(picture):
                    raise _Unreadable from None
                raise
        if known["deleted_at"] is not None or known["link"] and not known["hidden"]:  # a person binned it, or all is done
            return PictureKept()
        # Moved since the save, or saved again after an undo and maybe corrected. First what it shows and where that is, then it is visible.
        key = self._place(item, stacks)
        if known["hidden"]:  # it may be another card now, and then no copy of it fits the old printing
            scans.assign(scan_id, item.card_id, printing)
        if key:
            scans.link(scan_id, filename, key, other_printing=True)
        elif known["hidden"]:
            scans.link(scan_id, None)  # which of several equal copies it is would be a guess
        if known["hidden"]:
            scans.bring_back(scan_id, only_hidden=True)
        return PictureKept(note=None if key else "Its picture is kept without a link to a copy: the card was moved or sold since.")

    def _place(self, item: ScanItem, stacks: "_Stacks") -> Optional[str]:
        """The stack this card is in now, if that can be told: where it was saved to, or the only one of its printing that
        has a card scanned since and is not the place of another card. ``stacks``: what this step has read already, by
        file. Reading a large collection takes long, and ``link`` looks again whether the stack is there."""
        name = item.collection or ""
        if name not in stacks:
            try:
                rows = entry_rows(self.operations().store.load_collection(name).cards)
            except FileNotFoundError:
                rows = {}
            stacks[name] = {key: row for key, row in rows.items() if row["quantity"] > 0}
        there = stacks[name]
        if stack_key(item) in there:
            return stack_key(item)
        place = ("card_id", "variant_id", "condition", "first_edition", "storage_location", "storage_position")
        mine = (item.card_id, _variant_of(item), item.condition, bool(item.first_edition), item.storage, item.position)
        spelled = [key for key, row in there.items() if tuple(row.get(part) for part in place) == mine
                   and language_key(row.get("language")) == language_key(item.language)]
        if len(spelled) == 1:  # it went onto a stack that spells the language the other way
            return spelled[0]
        parts = ("card_id", "variant_id", "condition", "first_edition")
        own = dict(zip(parts, (item.card_id, _variant_of(item), item.condition, bool(item.first_edition))))
        others = {stack_key(other) for other in list(self.session.state.items.values())
                  if other.state == "saved" and other.id != item.id and other.collection == item.collection}
        found = [key for key, row in there.items() if (row.get("scanned_at") or "") >= item.created_at
                 and language_key(row.get("language")) == language_key(item.language)
                 and all(row.get(part) == value for part, value in own.items())]
        return found[0] if len(found) == 1 and found[0] not in others else None

    def _keep_camera_picture(self, item: ScanItem) -> None:
        path = os.path.join(self.raw_folder, f"{item.card_id}-{scan_id_of(item.id, item.saved_as or '')[:12]}.jpg")
        if not os.path.exists(path):
            with open(self.session.picture_path(item.id), "rb") as file:
                write_private(path, file.read())


_Stacks = Dict[str, Dict[str, Dict[str, Any]]]  # file -> stack key -> its row


class _Unreadable(ValueError):
    pass


class _Moved(Exception):
    """The collection was merged between the press and its lock."""


def _is_picture(data: bytes) -> bool:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except MemoryError:
        raise
    except Exception:  # Pillow has many ways to say no
        return False
    return True


def _variant_of(item: ScanItem) -> str:
    return item.variant_id or generate_variant_id(item.card_id, item.set_code, item.rarity, item.image_id)


def stack_key(item: ScanItem) -> str:
    """The key of the stack the card was added to, as the history and the kept scans know it."""
    return _entry_key(item.card_id, _variant_of(item), {
        "condition": item.condition, "language": item.language, "first_edition": bool(item.first_edition),
        "storage_location": item.storage, "storage_position": item.position})


def _entry(collection: Collection, item: ScanItem) -> Any:
    """The stack that ``apply_change`` put the card on."""
    variant_id = _variant_of(item)
    variant = next((variant for card in collection.cards if card.card_id == item.card_id for variant in card.variants
                    if variant.variant_id == variant_id), None)
    return None if variant is None else CollectionEditor._find_entry(
        variant, item.condition, item.language, bool(item.first_edition), item.storage, item.position)
