"""The scan session, its questions and its saving, connected to the services of this installation."""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from src.core import config_manager
from src.core import persistence as storage
from src.core.config import config_manager as app_settings
from src.core.persistence import persistence
from src.core.utils import generate_variant_id
from src.services import background, lab_camera, preferences
from src.services.async_utils import io_bound
from src.services.operations import operations
from src.services.review_desk import ReviewDesk
from src.services.review_queue import ReviewQueueService
from src.services.scan_core import ScanCore
from src.services.scan_filing import OpeningFiler, follow_merge, follow_rename
from src.services.scan_into_opening import opening_scanner
from src.services.scan_saving import ScanSaver
from src.services.scan_session import ScanSession
from src.services.second_look import SecondLook
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _older_queue() -> ReviewQueueService:
    """Read for its open questions and their evidence. Its file stays as it is."""
    return ReviewQueueService(os.path.join(storage.DATA_DIR, "review_queue.json"), auto_save=False)


def _older_choices() -> Dict[str, Any]:
    config = config_manager.load_config()
    shown = config.get("scan_overlay_duration")
    return {**persistence.load_ui_state(), "result_ms": shown if shown != 1000 else None,  # 1000: nobody chose it
            "rotation": config.get("rotation"), "save_warped_scan": config.get("save_warped_scan")}


scan_session = ScanSession(os.path.join(storage.DATA_DIR, "scans"), os.path.join(storage.DATA_DIR, "scan_frames"), core=ScanCore(ygo_service),
                           old_queue=_older_queue, old_settings=_older_choices)


second_look = SecondLook(os.path.join(storage.DATA_DIR, "models", "second_look"), scan_session.core.take_help)
scan_session.core.wants_help = lambda: second_look.helps
scan_session.core.on_question = second_look.offer
scan_session.second_look_switched = second_look.switch


def where_cards_go() -> preferences.Target:
    return preferences.where_cards_go(scan_session.chosen_collection())


def _collection_renamed(old: str, new: str) -> None:
    """Cards go on to the collection that somebody chose for them. A deleted one stays named, so that the page asks."""
    follow_rename(scan_session, old, new)


def _merged(merged: str, sources: Dict[str, Dict[str, str]], undone: bool) -> None:
    follow_merge(scan_session, merged, sources, undone)


def _storages_renamed(file: str, renamed: Dict[str, Optional[str]]) -> None:
    """Cards that wait go to the storage under its new name. If it was deleted, the page asks."""
    now = {old: new for old, new in renamed.items() if new}
    if now:
        scan_session.rename_storages(file, now, is_target=where_cards_go().collection == file)


STORAGES = "chosen_storage"


def storage_deleted(file: str, name: str, moved_to: Optional[str]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """For an operation that deletes a storage: what was to go there goes where its cards went, and with Undo exactly that
    comes back. Ask before it is deleted."""
    def step(old: Optional[str], new: Optional[str], only: Optional[Dict[str, List[str]]]) -> Dict[str, Any]:
        return {"store": STORAGES, "data": {"file": file, "from": old, "to": new, "only": only, "choices": choices}}

    choices = preferences.in_storage(file, name)
    if not moved_to:  # only the decks do not keep its name
        return [], [step(None, name, {"scans": [], "choices": [part for part in choices if part == "decks"]})]
    scans = scan_session.in_storage(file, name, moved_to, where_cards_go().collection == file)
    return [step(name, moved_to, None)], [step(moved_to, name, {**scans, "choices": choices, "moved": preferences.moved_into(file, name)})]


def _storage_follows(data: Dict[str, Any]) -> None:
    file, old, new, only = data["file"], data["from"], data["to"], data["only"]
    if only and old:  # the storage its cards went to, or the collection, may have another name by now
        file, old = preferences.moved_storage(data["undoes"]) or (file, old)
    if not only or only["scans"] or only.get("steps"):
        scan_session.rename_storages(file, {old: new}, is_target=where_cards_go().collection == file, only=only)
    preferences.storages_renamed(file, {old: new}, only and only["choices"], only and only.get("moved", ()))
    if not only:
        if "decks" in data.get("choices", ()):  # forgotten if this comes late, because the disk was full
            preferences.storages_renamed(file, {None: new}, ["decks"], ())
        preferences.note_moved(data["operation_id"], file, new)


operations.add_store(STORAGES, _storage_follows, lock=lambda: scan_session.lock)
persistence.rename_listeners.append(_collection_renamed)
persistence.storage_listeners.append(_storages_renamed)
persistence.merge_listeners.append(_merged)
storage.locks_before_moving.append(lambda: scan_session.lock)
scan_session.open_collection = lambda: preferences.where_cards_go().collection
scan_session.opens_product = lambda: opening_scanner.openings.scanning_into()
scan_session.was_read = lab_camera.finish_capture
review_desk = ReviewDesk(scan_session, lambda: dict(ygo_service._cards_cache), _older_queue)
scan_saver = ScanSaver(scan_session, raw_folder=os.path.join(storage.DATA_DIR, "scans", "raw_images"))


opening_filer = OpeningFiler(scan_session, opening_scanner, where_cards_go)


async def add_new_printings(session: Any = None, service: Any = None) -> None:
    """Printings that a person chose and the catalog does not have, once their cards are saved. They are marked as known
    only from a scan. What fails is tried again after the next save and at the next start. Runs in the server's loop,
    because the catalog is written from there."""
    session, service = session or scan_session, service or ygo_service
    languages = list(dict.fromkeys((app_settings.get_language().lower(), "en")))
    for printing in list(session.state.new_printings):
        try:
            name = await service.get_set_name_by_code(printing.set_code) or "Unknown Set"
            for language in languages:
                try:
                    await service.add_card_variant(
                        printing.card_id, name, printing.set_code, printing.rarity, image_id=printing.image_id, language=language, origin="scan",
                        variant_id=generate_variant_id(printing.card_id, printing.set_code, printing.rarity, printing.image_id))
                    break
                except ValueError:  # this catalog does not have the card
                    if language == languages[-1]:
                        raise
        except Exception as error:
            logger.warning("A printing from a scan is not in the catalog yet (%s)", type(error).__name__)
        else:
            await io_bound(session.printing_added, printing)


async def _start() -> None:
    await io_bound(scan_session.start)
    await io_bound(second_look.switch, scan_session.state.settings.second_look, download=False)
    if scan_session.state.new_printings:
        await add_new_printings()


def _stop() -> None:
    second_look.stop()
    scan_session.stop()


background.register("scan session", _start, _stop)
scan_saver.operations()  # registers the session, so that a save cut off by a crash can be finished at the next start
