"""UI saves of collections that merge or ask instead of overwriting (#585).

``PersistenceManager.save_collection`` merges changes made elsewhere since the
page loaded the collection (for example a card added through the API). If both
sides changed the same thing, it raises :class:`SaveConflictError` and writes
nothing; this helper then asks the user to reload the page or overwrite.
"""

from __future__ import annotations

import logging

from nicegui import ui

from src.core.audit import io_bound
from src.core.models import Collection
from src.core.persistence import persistence
from src.core.save_merge import SaveConflictError

logger = logging.getLogger(__name__)


async def save_collection_from_ui(collection: Collection, filename: str) -> None:
    """Save from a page; on a conflict ask the user (reload or overwrite), then re-raise."""
    try:
        await io_bound(persistence.save_collection, collection, filename)
    except SaveConflictError as exc:
        logger.warning(str(exc))
        try:
            _ask(collection, filename, exc)
        except RuntimeError:  # no page context (background task); the caller reports the error
            pass
        raise


def _ask(collection: Collection, filename: str, exc: SaveConflictError) -> None:
    with ui.dialog() as dialog, ui.card().classes('w-[520px]'):
        ui.label('Collection changed elsewhere').classes('text-h6')
        ui.label(
            f'{filename} was changed since this page loaded it (for example through the API), '
            'and your change conflicts with that change. Your change was not saved.'
        ).classes('text-sm')
        with ui.column().classes('gap-0 q-mt-sm'):
            for line in exc.conflicts[:5]:
                ui.label(f'• {line}').classes('text-xs text-grey-5')
            if len(exc.conflicts) > 5:
                ui.label(f'… and {len(exc.conflicts) - 5} more').classes('text-xs text-grey-5')
        ui.label('Reload to see the current state (your unsaved change is discarded), '
                 'or overwrite the other change with your version.').classes('text-sm q-mt-sm')

        async def overwrite() -> None:
            dialog.close()
            try:
                await io_bound(persistence.save_collection, collection, filename, force=True)
                ui.notify('Saved your version over the other change.', type='warning')
            except Exception as error:  # pragma: no cover - surfaced to the user
                ui.notify(f'Save failed: {error}', type='negative')

        with ui.row().classes('w-full justify-end q-mt-md gap-2'):
            ui.button('Cancel', on_click=dialog.close).props('flat')
            ui.button('Overwrite with mine', on_click=overwrite).props('flat color=negative')
            ui.button('Reload', icon='refresh', on_click=ui.navigate.reload).props('color=primary')
    dialog.open()
