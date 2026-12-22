"""Saving the scan session: cards into the collection and out of the list, as one operation or not at all.

The one place that knows the service for combined operations (``src/services/operations.py``, ledger lane). Until
that is part of the app, saving is refused; two separate writes instead of it could save a card twice after a crash.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import logging
import os
import time
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Optional

from src.core.audit_snapshots import _entry_key
from src.core.models import ApiCard, Collection
from src.core.utils import generate_variant_id
from src.services.collection_editor import CollectionEditor
from src.services.scan_session import ScanItem, ScanSession, SessionError, write_private

logger = logging.getLogger(__name__)

STORE = "scan_session"
NAME = "Save scanned cards"
PICTURES_AT_ONCE = 20  # then the session is written once
HIDE_AGAIN_SECONDS = 60.0


def _module(name: str) -> Any:
    return importlib.import_module(name) if importlib.util.find_spec(name) else None


def scan_id_of(item_id: str, operation_id: str) -> str:
    """The same when one save is repeated, so that a picture is stored once."""
    return hashlib.sha256(f"{item_id}|{operation_id}".encode()).hexdigest()[:32]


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
        session.being_saved = self.being_saved
        session.store_pictures = self.store_pictures

    # ------------------------------------------------------------------ the services
    def operations(self) -> Any:
        """The service, with this session registered as one of its stores. ``None``: not part of the app yet."""
        if self._operations is None:
            module = _module("src.services.operations")
            self._operations = module.operations if module else None
        if self._operations is not None and self._registered is not self._operations:
            self._operations.add_store(STORE, self.follow)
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
        by now, nothing is saved. A card that became ready meanwhile waits for the next save."""
        operations = self.operations()
        if operations is None:
            raise SessionError("saving_not_ready", "Saving scanned cards is not part of this version yet. The cards stay in the list.", status=503)

        parts = importlib.import_module(type(operations).__module__).Parts

        def prepare(collection: Collection) -> Any:
            items = self.session.ready()  # here, under every lock: a card that was saved meanwhile is not in it
            if not items:
                raise SessionError("nothing_to_save", "There is no card to save.")
            if seen is not None:
                items = [item for item in items if seen.get(item.id) == item.revision]
                other = sorted(seen.keys() - {item.id for item in items})
                if other:
                    raise SessionError("session_changed", f"{len(other)} of these cards changed meanwhile. Look at the list again; nothing was saved.",
                                       current={"item_ids": other})
            self._add(collection, items)
            summary = f"Saved {len(items)} scanned card{'' if len(items) == 1 else 's'}"
            return parts(summary=summary, result={"cards": len(items), "collection": filename},
                               follow=[{"store": STORE, "data": {"item_ids": [item.id for item in items], "collection": filename}}],
                               undo_follow=[{"store": STORE, "data": {"items": [item.model_dump(mode="json") for item in items]}}])

        return operations.run(NAME, prepare, collection=filename, subject=f"scan_session#{uuid.uuid4().hex}", request_id=request_id,
                              payload={"collection": filename, "cards": sorted(seen.items()) if seen is not None else None}, uses_ledger=False, locks=[lambda: self.session.lock])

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
        if data.get("undoes"):
            self.session.mark_unsaved([ScanItem.model_validate(item) for item in data["items"]], data["undoes"])
        else:
            self.session.mark_saved(data["item_ids"], data["operation_id"], data["collection"])

    def store_pictures(self) -> bool:
        """The next few pictures that are due. Repeated after a crash, each is still stored once (``scan_id_of``)."""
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
        items = self.session.pictures_due()[:PICTURES_AT_ONCE]
        if items:
            self.session.pictures_stored({item.id: self._store_pictures(item) for item in items}, items)
        return bool(items)

    def _hide(self, operation_id: str, item_ids: List[str]) -> None:
        """The cards may be corrected before they are saved again, so their scans are hidden: kept for good and out of
        the bin, which only a person fills."""
        scans = self._scans()
        if scans is not None:
            scans.hide([scan_id_of(item_id, operation_id) for item_id in item_ids])

    def _store_pictures(self, item: ScanItem) -> Optional[str]:
        """Returns what a person should know if it failed. The card is saved; its picture must not undo that."""
        settings, scans = self.session.state.settings, self._scans()
        filename, scan_id = item.collection or "", scan_id_of(item.id, item.operation_id or "")
        path = self.session.picture_path(item.id, card=True)
        try:
            if settings.keep_card_pictures and scans is not None and os.path.exists(path):
                with open(path, "rb") as file:
                    scans.add(file.read(), item.card_id, {
                        "variant_id": item.variant_id, "set_code": item.set_code, "rarity": item.rarity, "language": item.language,
                        "first_edition": item.first_edition, "image_id": item.image_id,
                    }, {"file": filename, "key": stack_key(item)}, item.created_at, scan_id=scan_id)
            if settings.keep_camera_pictures and os.path.exists(self.session.picture_path(item.id)):
                with open(self.session.picture_path(item.id), "rb") as file:
                    write_private(os.path.join(self.raw_folder, f"{item.card_id}-{scan_id[:12]}.jpg"), file.read())
        except Exception as error:
            logger.warning("The picture of a saved card was not stored (%s)", type(error).__name__)
            return "The picture of this card could not be stored."
        return None


def _variant_of(item: ScanItem) -> str:
    return item.variant_id or generate_variant_id(item.card_id, item.set_code, item.rarity, item.image_id)


def stack_key(item: ScanItem) -> str:
    """The key of the stack the card was added to, as the history and the kept scans know it."""
    return _entry_key(item.card_id, _variant_of(item), {
        "condition": item.condition, "language": item.language, "first_edition": bool(item.first_edition),
        "storage_location": item.storage, "storage_position": item.position})


def _entry(collection: Collection, item: ScanItem) -> Any:
    variant_id = _variant_of(item)
    return next((entry for card in collection.cards if card.card_id == item.card_id for variant in card.variants
                 if variant.variant_id == variant_id for entry in variant.entries
                 if (entry.condition, entry.language, entry.first_edition, entry.storage_location, entry.storage_position)
                 == (item.condition, item.language, bool(item.first_edition), item.storage, item.position)), None)
