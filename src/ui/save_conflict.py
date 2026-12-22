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
from typing import Any, Callable, Dict, List, Optional, Tuple

from nicegui import ui

from src.core.audit import io_bound
from src.core.audit_snapshots import collection_snapshot
from src.core.changelog_manager import changelog_manager
from src.core.models import Collection
from src.core.persistence import persistence
from src.core.save_merge import SaveConflictError
from src.services import collection_autosave, unsaved_edits
from src.services.pending_changelog import PendingChangelog
from src.services.undo_service import UndoService, save_and_log

logger = logging.getLogger(__name__)


async def save_collection_from_ui(collection: Collection, filename: str,
                                  changelog: Optional[PendingChangelog] = None,
                                  after_save: Optional[Callable[[], Any]] = None,
                                  log_as: Optional[Tuple[Any, str]] = None) -> List[int]:
    """Save from a page; on a conflict ask the user (reload or overwrite), then re-raise.

    ``changelog`` holds the page's undo entries for changes not saved yet: they
    are written only after the save succeeded and kept back if it fails (#600).
    ``log_as`` (changelog manager, description) is for a caller that prepared one
    big change in one go (import, scan) and can simply repeat it: the change is
    logged as one entry, and a conflict offers no "Overwrite with mine", which
    would save the cards behind the caller's back. In both cases the entries say
    what the save did to the file. Returns their ids.
    ``after_save`` runs once the collection is saved (also after "Overwrite with
    mine").

    What is written is the collection as it is when this is called: edits made
    while the file is being written stay unsaved edits for the next save.
    """
    entries = changelog.take(filename) if changelog is not None else []
    try:
        ids = await _save_frozen(collection, filename, changelog.manager if changelog is not None else None, entries,
                                 log_as)
    except SaveConflictError as exc:
        logger.warning(str(exc))
        if changelog is not None:
            changelog.restore(entries)
        try:
            _ask(collection, filename, exc, changelog, after_save, can_overwrite=log_as is None)
        except Exception:  # no page to show it on (background task, closed tab); the caller reports the error
            logger.info('No page to show the conflict of %s on', filename)
        raise
    except BaseException:
        if changelog is not None:
            changelog.restore(entries)
        raise
    if after_save is not None:
        after_save()
    return ids


async def _save_frozen(collection: Collection, filename: str, manager: Any = None,
                       entries: Optional[List[Any]] = None, log_as: Optional[Tuple[Any, str]] = None,
                       **options: Any) -> List[int]:
    """Save a copy taken now, with its log entries, then tell the live collection what is on disk."""
    content = collection.model_dump()
    copy = collection.working_copy()
    ids: List[int] = []
    if log_as is not None:
        manager, description = log_as
        ids = await io_bound(save_and_log, persistence, manager, copy, filename, description=description, **options)
    elif manager is not None:
        ids = await io_bound(save_and_log, persistence, manager, copy, filename, entries=entries, **options)
    else:
        await io_bound(persistence.save_collection, copy, filename, **options)
    if copy._base_path is None:
        return ids  # nothing known about the file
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
    return ids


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
         after_save: Optional[Callable[[], Any]] = None, can_overwrite: bool = True) -> None:
    can_overwrite = can_overwrite and not exc.gone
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
            if can_overwrite:
                ui.label('Overwrite with mine: the cards and details listed here are saved exactly as this page has '
                         'them, all copies of the card included; changes to anything else are kept. '
                         'Reload: discard your unsaved changes and show the current state.'
                         ).classes('text-sm q-mt-sm')
            else:
                ui.label('You can cancel and do it again on the current state.').classes('text-sm q-mt-sm')

        async def overwrite() -> None:
            dialog.close()
            entries = changelog.take(filename) if changelog is not None else []
            try:
                await _save_frozen(collection, filename, changelog.manager if changelog is not None else None, entries,
                                   force=True, confirmed=exc)
            except SaveConflictError as again:  # changed once more since the question: ask about that state
                if changelog is not None:
                    changelog.restore(entries)
                _ask(collection, filename, again, changelog, after_save)
                return
            except Exception as error:  # pragma: no cover - surfaced to the user
                if changelog is not None:
                    changelog.restore(entries)
                ui.notify(f'Save failed: {error}', type='negative')
                return
            collection_autosave.decided(collection)
            if after_save is not None:
                after_save()
            ui.notify('Saved: your version won on the conflicts, other changes were kept.', type='positive')
            ui.navigate.reload()  # show the merged state and close any open edit dialog

        def reload() -> None:
            collection_autosave.decided(collection)  # dropped by the user: do not keep them for the next start
            ui.navigate.reload()

        def cancel() -> None:
            dialog.close()
            ui.notify('Your changes are not saved. Reload or save again to resolve the conflict.',
                      type='warning', timeout=8000)

        with ui.row().classes('w-full justify-end q-mt-md gap-2'):
            ui.button('Cancel', on_click=cancel).props('flat color=white')
            if can_overwrite:
                ui.button('Overwrite with mine', on_click=overwrite).props('outline color=negative')
            ui.button('Reload', icon='refresh', on_click=reload).props('color=primary')
    dialog.open()


def unsaved_edits_banner() -> None:
    """On every page: offer edits that were not saved when the app stopped."""
    try:
        kept = unsaved_edits.waiting(persistence)
    except Exception:  # pragma: no cover - never block a page on this
        logger.exception('Cannot look for kept edits')
        return
    for item in kept:
        _kept_edits_row(item['name'], item['collection'], item['interrupted'])


def _kept_edits_row(name: str, filename: Optional[str], interrupted: bool) -> None:
    """One recovery file; ``filename`` is ``None`` if it cannot be read."""
    async def save(**options: Any) -> None:
        dialog.close()
        try:
            await io_bound(unsaved_edits.restore, persistence, changelog_manager, name, **options)
        except SaveConflictError as exc:
            answered = exc  # Python deletes ``exc`` at the end of this block, before the button is clicked
            question.set_text(f'{exc}. Saving anyway keeps the cards and details listed here exactly as in the '
                              'kept edits.' if not exc.gone else f'{exc}. The kept edits cannot be saved.')
            confirm.set_text('Save anyway')
            confirm.set_visibility(not exc.gone)
            state['action'] = lambda: save(**{**options, 'force': True, 'confirmed': answered})
            dialog.open()
            return
        except unsaved_edits.SavedButNotRemovedError as error:
            logger.error('%s', error)
            banner.clear()
            with banner:
                ui.icon('check')
                ui.label(f'{error} Nothing is lost; please delete that file.').classes('text-sm')
            return
        except Exception as error:
            logger.error('Could not save the kept edits of %s: %s', filename, error)
            ui.notify(f'Not saved: {error_text(error)}', type='negative')
            return
        ui.navigate.reload()

    async def discard() -> None:
        try:
            await io_bound(unsaved_edits.discard, persistence, name)
        except OSError as error:
            ui.notify(f'Not discarded: {error_text(error)}', type='negative')
            return
        ui.navigate.reload()

    def ask_discard() -> None:
        question.set_text(f'Discard {f"the kept edits of {filename}" if filename else name}? This cannot be undone.')
        confirm.set_text('Discard')
        confirm.set_visibility(True)
        state['action'] = discard
        dialog.open()

    async def ask_save() -> None:
        if not interrupted:
            await save()
            return
        question.set_text(f'An earlier attempt to save these edits did not finish, so {filename} may contain them '
                          'already. Look there first: saving them again would count added copies twice.')
        confirm.set_text('Save again')
        confirm.set_visibility(True)
        state['action'] = lambda: save(despite_interruption=True)
        dialog.open()

    async def run_action() -> None:
        dialog.close()
        await state['action']()

    state: Dict[str, Any] = {}
    with ui.dialog() as dialog, ui.card().classes('w-[540px]'):
        question = ui.label('').classes('text-sm')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('Cancel', on_click=dialog.close).props('flat color=white')
            confirm = ui.button('', on_click=run_action).props('outline color=negative')
    with ui.row().classes('w-full items-center gap-2 q-pa-sm rounded-lg bg-red-10').props(
        'data-testid="unsaved-edits-banner" role="alert"'
    ) as banner:
        ui.icon('warning')
        if filename is None:
            text = f'The file {name} with edits that were not saved cannot be read, so they cannot be restored.'
        elif interrupted:
            text = f'Edits of {filename} may already be saved: the last attempt did not finish.'
        else:
            text = f'Edits of {filename} were not saved when the app stopped.'
        ui.label(text).classes('text-sm')
        if filename is not None:
            ui.button('Save them now', on_click=ask_save).props('flat dense color=white')
        ui.button('Discard', on_click=ask_discard).props('flat dense color=white')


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
