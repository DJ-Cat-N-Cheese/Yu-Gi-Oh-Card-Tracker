"""UI saves of collections that merge or ask instead of overwriting (#585).

``PersistenceManager.save_collection`` merges changes made elsewhere since the
page loaded the collection (for example a card added through the API). If both
sides changed the same thing, it raises :class:`SaveConflictError` and writes
nothing; this helper then asks the user to reload the page or overwrite.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Callable, Dict, Optional, Tuple

from nicegui import ui

from src.core.audit import io_bound
from src.core.audit_snapshots import collection_snapshot
from src.core.models import Collection
from src.core.persistence import persistence
from src.core.save_merge import SaveConflictError
from src.services.pending_changelog import PendingChangelog
from src.services.undo_service import UndoService

logger = logging.getLogger(__name__)


async def save_collection_from_ui(collection: Collection, filename: str,
                                  changelog: Optional[PendingChangelog] = None,
                                  after_save: Optional[Callable[[], Any]] = None) -> None:
    """Save from a page; on a conflict ask the user (reload or overwrite), then re-raise.

    ``changelog`` holds the page's undo entries for changes not saved yet: they
    are written only after the save succeeded and kept back if it fails (#600).
    ``after_save`` runs once the collection is saved (also after "Overwrite with
    mine").

    What is written is the collection as it is when this is called: edits made
    while the file is being written stay unsaved edits for the next save.
    """
    entries = changelog.take(filename) if changelog is not None else []
    try:
        await _save_frozen(collection, filename)
    except SaveConflictError as exc:
        logger.warning(str(exc))
        if changelog is not None:
            changelog.restore(entries)
        try:
            _ask(collection, filename, exc, changelog, after_save)
        except Exception:  # no page to show it on (background task, closed tab); the caller reports the error
            logger.info('No page to show the conflict of %s on', filename)
        raise
    except BaseException:
        if changelog is not None:
            changelog.restore(entries)
        raise
    if changelog is not None:
        changelog.commit(entries)
    if after_save is not None:
        after_save()


async def _save_frozen(collection: Collection, filename: str, **options: Any) -> None:
    """Save a copy taken now, then tell the live collection what is on disk."""
    content = collection.model_dump()
    copy = collection.working_copy()
    await io_bound(persistence.save_collection, copy, filename, **options)
    if copy._base_path is None:
        return  # nothing known about the file
    if collection.model_dump() == content:
        if copy.model_dump() != content:  # changes made elsewhere were merged in
            for name in type(collection).model_fields:
                setattr(collection, name, getattr(copy, name))
        collection.adopt_base(copy)
    else:
        # Edited while saving. Based on what was handed over, the next save sees
        # exactly these later edits as ours and everything else as made elsewhere.
        collection.adopt_base(copy)
        collection._base_snapshot = collection_snapshot(Collection(**content))


async def create_collection_from_ui(collection: Collection, filename: str) -> None:
    """Write a new collection file; ``FileExistsError`` if the name is taken by now."""
    await io_bound(persistence.create_collection, collection, filename)


async def undo_collection_from_ui(filename: str, manager: Any) -> Optional[Tuple[Dict[str, Any], Collection]]:
    """Undo the last logged change of a file; the page saves its waiting edits first.

    Returns ``(change, collection now on disk)``, or ``None`` if there is nothing
    to undo. On an exception neither the file nor the changelog was changed, so
    Undo can be retried (#600).
    """
    return await io_bound(UndoService.undo_last, persistence, manager, filename)


def _ask(collection: Collection, filename: str, exc: SaveConflictError,
         changelog: Optional[PendingChangelog] = None,
         after_save: Optional[Callable[[], Any]] = None) -> None:
    with ui.dialog().props('persistent') as dialog, ui.card().classes('w-[540px]'):
        if exc.gone:
            ui.label('Collection renamed or deleted elsewhere').classes('text-h6')
            ui.label(
                f'{filename} was renamed or deleted since this page loaded it (for example through the API). '
                'Your change was not saved, so the old file is not recreated. Reload to continue.'
            ).classes('text-sm')
        else:
            ui.label('Collection changed elsewhere').classes('text-h6')
            ui.label(
                f'{filename} was changed since this page loaded it (for example through the API), '
                'and some of your changes conflict with it. Nothing was saved yet. Conflicts:'
            ).classes('text-sm')
            with ui.column().classes('gap-0 q-mt-sm'):
                for line in exc.conflicts[:8]:
                    ui.label(f'• {line}').classes('text-xs')
                if len(exc.conflicts) > 8:
                    ui.label(f'… and {len(exc.conflicts) - 8} more').classes('text-xs')
            ui.label('Overwrite with mine: your version wins on these conflicts only; every other change '
                     'made elsewhere is kept. Reload: discard your unsaved changes and show the current state.'
                     ).classes('text-sm q-mt-sm')

        async def overwrite() -> None:
            dialog.close()
            entries = changelog.take(filename) if changelog is not None else []
            try:
                await _save_frozen(collection, filename, force=True)
            except Exception as error:  # pragma: no cover - surfaced to the user
                if changelog is not None:
                    changelog.restore(entries)
                ui.notify(f'Save failed: {error}', type='negative')
                return
            if changelog is not None:
                changelog.commit(entries)
            if after_save is not None:
                after_save()
            ui.notify('Saved: your version won on the conflicts, other changes were kept.', type='positive')
            ui.navigate.reload()  # show the merged state and close any open edit dialog

        def cancel() -> None:
            dialog.close()
            ui.notify('Your changes are not saved. Reload or save again to resolve the conflict.',
                      type='warning', timeout=8000)

        with ui.row().classes('w-full justify-end q-mt-md gap-2'):
            ui.button('Cancel', on_click=cancel).props('flat color=white')
            if not exc.gone:
                ui.button('Overwrite with mine', on_click=overwrite).props('outline color=negative')
            ui.button('Reload', icon='refresh', on_click=ui.navigate.reload).props('color=primary')
    dialog.open()


def ask_deck_reload(exc: SaveConflictError) -> None:
    """A deck save was refused (file renamed or deleted elsewhere, or both sides
    removed the same copies): say so and offer a reload; nothing was written."""
    with ui.dialog().props('persistent') as dialog, ui.card().classes('w-[540px]'):
        if exc.gone:
            ui.label('Deck renamed or deleted elsewhere').classes('text-h6')
            text = (f'{exc.target} was renamed, moved or deleted since this page loaded it (for example through '
                    'the API). Your change was not saved, so the old file is not recreated. Reload to continue.')
        else:
            ui.label('Deck changed elsewhere').classes('text-h6')
            text = (f'{exc.target} was changed since this page loaded it and the changes conflict: '
                    + '; '.join(exc.conflicts[:5]) + '. Nothing was saved. Reload to continue.')
        ui.label(text).classes('text-sm')

        def cancel() -> None:
            dialog.close()
            ui.notify('Your deck changes are not saved.', type='warning', timeout=8000)

        with ui.row().classes('w-full justify-end q-mt-md gap-2'):
            ui.button('Cancel', on_click=cancel).props('flat color=white')
            ui.button('Reload', icon='refresh', on_click=ui.navigate.reload).props('color=primary')
    dialog.open()


_ABSOLUTE_PATH = re.compile(r"(?:[A-Za-z]:)?[\\/](?:[^\s'\"\\/]+[\\/])+([^\s'\"\\/]+)")


def error_text(exc: BaseException) -> str:
    """A short error for a toast: never an absolute path (log the details instead)."""
    if isinstance(exc, OSError):
        name = os.path.basename(exc.filename) if getattr(exc, "filename", None) else ""
        reason = exc.strerror or type(exc).__name__
        return f"{reason} ({name})" if name else reason
    return _ABSOLUTE_PATH.sub(lambda m: m.group(1), str(exc))
