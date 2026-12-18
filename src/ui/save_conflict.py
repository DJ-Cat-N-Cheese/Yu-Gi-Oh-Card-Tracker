"""UI saves of collections that merge or ask instead of overwriting (#585).

``PersistenceManager.save_collection`` merges changes made elsewhere since the
page loaded the collection (for example a card added through the API). If both
sides changed the same thing, it raises :class:`SaveConflictError` and writes
nothing; this helper then asks the user to reload the page or overwrite.
"""

from __future__ import annotations

import logging
from typing import Optional

from nicegui import ui

from src.core.audit import io_bound
from src.core.models import Collection
from src.core.persistence import persistence
from src.core.save_merge import SaveConflictError
from src.services.pending_changelog import PendingChangelog

logger = logging.getLogger(__name__)


async def save_collection_from_ui(collection: Collection, filename: str,
                                  changelog: Optional[PendingChangelog] = None) -> None:
    """Save from a page; on a conflict ask the user (reload or overwrite), then re-raise.

    ``changelog`` holds the page's undo entries for changes not saved yet: they
    are written only after the save succeeded and kept back if it fails (#600).
    """
    entries = changelog.take(filename) if changelog is not None else []
    try:
        await io_bound(persistence.save_collection, collection, filename)
    except SaveConflictError as exc:
        logger.warning(str(exc))
        if changelog is not None:
            changelog.restore(entries)
        try:
            _ask(collection, filename, exc, changelog)
        except RuntimeError:  # no page context (background task); the caller reports the error
            pass
        raise
    except BaseException:
        if changelog is not None:
            changelog.restore(entries)
        raise
    if changelog is not None:
        changelog.commit(entries)


def _ask(collection: Collection, filename: str, exc: SaveConflictError,
         changelog: Optional[PendingChangelog] = None) -> None:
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
                await io_bound(persistence.save_collection, collection, filename, force=True)
            except Exception as error:  # pragma: no cover - surfaced to the user
                if changelog is not None:
                    changelog.restore(entries)
                ui.notify(f'Save failed: {error}', type='negative')
                return
            if changelog is not None:
                changelog.commit(entries)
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
