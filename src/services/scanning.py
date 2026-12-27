"""The scan session, its questions and its saving, connected to the services of this installation."""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from src.core import config_manager, user_scope
from src.core import persistence as storage
from src.core.config import config_manager as app_settings
from src.core.persistence import persistence
from src.core.utils import generate_variant_id
from src.services import background, lab_camera, preferences
from src.services.async_utils import io_bound
from src.services.operations import for_every_account, operations  # noqa: F401
from src.services.review_desk import ReviewDesk
from src.services.review_queue import ReviewQueueService
from src.services.scan_core import ScanCore
from src.services.scan_filing import OpeningFiler, follow_merge, follow_rename
from src.services.scan_into_opening import opening_scanner
from src.services.scan_lending import ScannerPool, stop_engine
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


# Multi-user: one engine for the server, lent to one account at a time; a scan session per account, in its own
# folder (src/services/scan_lending.py, docs/MultiUser.md).
scanner_pool = ScannerPool(ScanCore(ygo_service))
second_look = SecondLook(os.path.join(storage.DATA_DIR, "models", "second_look"), scanner_pool.core.take_help)
scanner_pool.core.wants_help = lambda: second_look.helps  # the second look is the server's, for whoever holds the engine
scanner_pool.core.on_question = second_look.offer


def _session_for(root: str) -> ScanSession:
    """An account's scan session, with its review desk, its saving and its filing into opened products."""
    owner = root == user_scope.DATA_ROOT
    folder = storage.DATA_DIR if owner else root  # the taken-over account keeps data/, as before
    session = ScanSession(os.path.join(folder, "scans"), os.path.join(folder, "scan_frames"),
                          core=scanner_pool.lent("owner" if owner else os.path.basename(root)),
                          old_queue=_older_queue if owner else (lambda: None), old_settings=_older_choices if owner else dict)
    session.second_look_switched = second_look.switch
    session.open_collection = lambda: preferences.where_cards_go().collection
    session.opens_product = lambda: opening_scanner.openings.scanning_into()
    session.was_read = lab_camera.finish_capture
    session.review_desk = ReviewDesk(session, lambda: dict(ygo_service._cards_cache), _older_queue if owner else (lambda: None))
    session.scan_saver = ScanSaver(session, operations=operations.for_root(root), raw_folder=os.path.join(folder, "scans", "raw_images"))
    session.opening_filer = OpeningFiler(session, opening_scanner, where_cards_go)
    session.scan_saver.operations()  # registers the session, so that a save cut off by a crash is finished at the next start
    return session


scan_session = user_scope.UserScoped(_session_for)
review_desk = user_scope.UserScoped(lambda root: scan_session.for_root(root).review_desk)
scan_saver = user_scope.UserScoped(lambda root: scan_session.for_root(root).scan_saver)
opening_filer = user_scope.UserScoped(lambda root: scan_session.for_root(root).opening_filer)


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


for_every_account(lambda ops: ops.add_store(STORAGES, _storage_follows, lock=lambda: scan_session.lock))
persistence.rename_listeners.append(_collection_renamed)
persistence.storage_listeners.append(_storages_renamed)
persistence.merge_listeners.append(_merged)
storage.locks_before_moving.append(lambda: scan_session.lock)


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


def _start_every_session() -> None:
    """Each account goes on with what the last run left undone; a session without work starts no worker."""
    from src.services.users import each_account

    for _user_id in each_account():
        scan_session.start()


async def _start() -> None:
    await io_bound(_start_every_session)
    await io_bound(second_look.switch, scan_session.state.settings.second_look, download=False)
    if scan_session.state.new_printings:
        await add_new_printings()


def _stop() -> None:
    second_look.stop()
    for session in user_scope.instances_of(scan_session).values():
        session.stop()
    stop_engine(scanner_pool)


background.register("scan session", _start, _stop)
