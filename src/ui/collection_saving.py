"""What every page that edits a collection shares: saving, switching, undo.

A page knows one *current* collection and the file it was loaded from. Handlers
take both at the start (``editing()``), because the user can switch to another
collection while a handler waits for something, and pass them on to
``record`` and ``schedule_collection_save``.
"""

from __future__ import annotations

import logging
import os
from contextlib import nullcontext
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from nicegui import ui

from src.core.audit import io_bound
from src.core.models import Collection
from src.core.persistence import persistence, sanitize_collection_filename
from src.core.save_merge import SaveConflictError
from src.services.collection_autosave import CollectionAutosave
from src.services.undo_service import log_records, record_change
from src.ui.save_conflict import create_collection_from_ui, error_text, undo_collection_from_ui

logger = logging.getLogger(__name__)


class CollectionSaving:
    """Mixin for pages with a selected collection file and ``pending_log``."""

    save_task = None
    _autosave: Optional[CollectionAutosave] = None
    _save_client: Any = None
    _loaded_file: Optional[str] = None  # file of the current collection
    _load_id = 0

    # -- the page provides ------------------------------------------------------
    def _selected_file(self) -> Optional[str]:
        raise NotImplementedError

    def _select_file(self, filename: Optional[str]) -> None:
        raise NotImplementedError

    def _get_collection(self) -> Optional[Collection]:
        raise NotImplementedError

    def _set_collection(self, collection: Optional[Collection]) -> None:
        raise NotImplementedError

    async def _write_collection(self, collection: Collection, filename: str) -> None:
        raise NotImplementedError

    # -- current collection -----------------------------------------------------
    def editing(self) -> Optional[Tuple[Collection, str]]:
        """The current collection with its file name, or ``None`` (none selected, or loading)."""
        collection, filename = self._get_collection(), self._selected_file()
        return (collection, filename) if collection is not None and filename else None

    def show_collection(self, collection: Optional[Collection], filename: Optional[str]) -> None:
        self._set_collection(collection)
        self._loaded_file = filename if collection is not None else None

    def begin_load(self) -> int:
        """Start a load; an older load that is still running is then outdated."""
        self._load_id += 1
        return self._load_id

    def load_is_current(self, load_id: int) -> bool:
        return load_id == self._load_id

    # -- saving -------------------------------------------------------------------
    @property
    def autosave(self) -> CollectionAutosave:
        if self._autosave is None:
            self._autosave = CollectionAutosave(self._write_in_page, self._save_failed, self._save_recovered)
        return self._autosave

    async def _write_in_page(self, collection: Collection, filename: str) -> None:
        # The page context lets a conflict dialog open; the save itself never needs it.
        with self._save_client if self._save_client is not None else nullcontext():
            await self._write_collection(collection, filename)
        logger.info("Saved %s", filename)

    def _save_failed(self, filename: str, error: Exception) -> None:
        if isinstance(error, SaveConflictError):
            return  # the dialog explains it
        self.tell(f"Not saved yet ({filename}): {error_text(error)}. Your change is kept and tried again "
                  "automatically.", 'negative')

    def _save_recovered(self, filename: str) -> None:
        self.tell(f"Saved now ({filename}).", 'positive')

    def tell(self, message: str, kind: str) -> None:
        """A toast, if the page still exists."""
        try:
            with self._save_client if self._save_client is not None else nullcontext():
                ui.notify(message, type=kind)
        except Exception:  # closed tab
            logger.info("Not shown (page closed): %s", message)

    def _remember_client(self) -> None:
        try:
            self._save_client = ui.context.client
        except RuntimeError:
            pass

    def schedule_collection_save(self, collection: Collection, filename: str) -> None:
        self._remember_client()
        self.save_task = self.autosave.schedule(collection, filename)

    async def save_collection_now(self, collection: Collection, filename: str) -> bool:
        """Save right away; on a failure the user is told and the edit stays pending."""
        self._remember_client()
        self.autosave.mark_unsaved(collection, filename)
        return await self.flush_pending_save()

    async def flush_pending_save(self) -> bool:
        """Save edits that are still waiting; ``False`` if one could not be saved."""
        self.save_task = None
        try:
            await self.autosave.flush()
        except Exception:
            return False
        return True

    def record(self, collection: Collection, filename: str, card_ids: Iterable[int],
               change: Callable[[], Any], description: str) -> List[Dict[str, Any]]:
        """Run ``change()`` on ``collection`` and log what it did for Undo (written
        once the collection is saved). Returns the changes; empty if there were none."""
        _, records = record_change(collection, card_ids, change)
        log_records(self.pending_log, filename, records, description)
        return records

    # -- switching ----------------------------------------------------------------
    async def switch_collection(self, filename: Optional[str]) -> bool:
        """Make ``filename`` the selected file, after saving edits of the old one.

        ``False`` (and nothing changed) if they could not be saved. The page then
        loads the new file; until it is loaded there is no current collection, so
        no edit can go to the wrong one.
        """
        if not await self.flush_pending_save():
            self.tell('The last change is not saved yet, so the collection was not switched. '
                      'Resolve it and try again.', 'warning')
            return False
        self._select_file(filename)
        self.show_collection(None, None)
        return True

    async def save_before_load(self) -> bool:
        """Save waiting edits before the page reloads. If that fails, the page keeps
        the collection it has, under its own file name."""
        if await self.flush_pending_save():
            return True
        if self._loaded_file and self._get_collection() is not None:
            self._select_file(self._loaded_file)
        self.tell('The last change is not saved yet, so nothing was reloaded.', 'warning')
        return False

    # -- new collection -----------------------------------------------------------
    async def create_collection(self, name: str) -> Optional[str]:
        """Create an empty collection; returns its file name, or ``None`` after telling why not."""
        self._remember_client()
        name = (name or '').strip()
        if not name:
            self.tell('Please enter a name.', 'warning')
            return None
        if not name.endswith(('.json', '.yaml', '.yml')):
            name += '.json'
        try:
            filename = sanitize_collection_filename(name)
            await create_collection_from_ui(Collection(name=os.path.splitext(filename)[0], cards=[]), filename)
        except FileExistsError:
            self.tell(f'Collection "{name}" already exists.', 'negative')
            return None
        except Exception as error:
            logger.error("Error creating collection: %s", error)
            self.tell(f"Error creating collection: {error_text(error)}", 'negative')
            return None
        self.tell(f'Collection "{filename}" created.', 'positive')
        return filename

    # -- undo -----------------------------------------------------------------------
    async def undo_last(self, manager: Any) -> Optional[Dict[str, Any]]:
        """Undo the last saved change of the selected file and tell the user.

        Returns the change if it was undone; the page then shows its new current
        collection.
        """
        if getattr(self, 'undoing', False):
            return None
        filename = self._selected_file()
        if not filename or self._get_collection() is None:
            return None
        self.undoing = True
        try:
            self._remember_client()
            if not await self.flush_pending_save():
                self.tell('Resolve the unsaved change first; nothing was undone.', 'warning')
                return None
            try:
                undone = await undo_collection_from_ui(filename, manager)
            except Exception as error:
                logger.error("Undo failed: %s", error)
                self.tell(f"Undo failed: {error_text(error)}", 'negative')
                return None
            if not undone:
                self.tell('Nothing to undo.', 'warning')
                return None
            change, collection = undone
            if self._selected_file() == filename:
                if self.autosave.pending:  # edited while undoing: bring both together on disk
                    if await self.flush_pending_save():
                        collection = await io_bound(persistence.load_collection, filename)
                    else:
                        return change
                self.show_collection(collection, filename)
            label = change.get('description') if change.get('type') == 'batch' else change.get('action')
            self.tell(f"Undid: {label}", 'positive')
            return change
        finally:
            self.undoing = False
