import asyncio
import os
import tempfile

from nicegui import app, run, ui

from src.core.config import config_manager
from src.services.api_key_service import SCOPES, ApiKeyRecord, ApiKeyStoreUnavailable, api_key_service
from src.services.async_utils import io_bound
from src.ui.components.copy_field import copy_field
from src.services.auth_service import AUTH_REVISION_KEY, auth_service
from src.services.sample_generator import generate_sample_collection
from src.services.ygo_api import ygo_service
from src.services import backup_service
from src.services.legacy_history import convert_legacy_history
from src.ui.theme import page_header


def settings_page() -> None:
    """Render application preferences, account security, and data tools."""
    page_header(
        'Configuration',
        'Global preferences, credentials, and local database management.',
    ).classes('q-mb-md')

    with ui.grid(columns=1).classes('w-full gap-4 lg:grid-cols-2'):
        with ui.card().classes('w-full q-pa-lg'):
            ui.label('Application').classes('text-h6')
            ui.label('Display language and page sizes').classes('text-caption text-grey-5 q-mb-md')
            language = ui.select(
                ['en', 'de', 'fr', 'it', 'pt'],
                label='Language',
                value=config_manager.get_language(),
            ).props('outlined').classes('w-full')
            deck_page_size = ui.number(
                'Cards Per Page (Deck Builder)',
                value=config_manager.get_deck_builder_page_size(),
                min=1,
                max=100,
            ).props('outlined').classes('w-full')
            bulk_page_size = ui.number(
                'Cards Per Page (Bulk Add)',
                value=config_manager.get_bulk_add_page_size(),
                min=1,
                max=100,
            ).props('outlined').classes('w-full')

            async def save_application_settings() -> None:
                try:
                    deck_size = int(deck_page_size.value)
                    bulk_size = int(bulk_page_size.value)
                    if not 1 <= deck_size <= 100 or not 1 <= bulk_size <= 100:
                        raise ValueError('Page sizes must be between 1 and 100.')

                    await run.io_bound(
                        config_manager.set_application_settings,
                        language.value,
                        deck_size,
                        bulk_size,
                    )
                    ui.notify('Application settings saved.', type='positive')
                except (TypeError, ValueError) as error:
                    ui.notify(str(error), type='negative')

            ui.button(
                'Save application settings',
                icon='save',
                on_click=save_application_settings,
            ).props('color=secondary').classes('w-full q-mt-md')

        with ui.card().classes('w-full q-pa-lg'):
            ui.label('Account security').classes('text-h6')
            ui.label('Changing either credential requires your current password.').classes(
                'text-caption text-grey-5 q-mb-md'
            )
            account_username = ui.input(
                'Username', value=config_manager.get_auth_username()
            ).props('outlined autocomplete=username maxlength=64').classes('w-full')
            current_password = ui.input(
                'Current password', password=True, password_toggle_button=True
            ).props('outlined autocomplete=current-password').classes('w-full')
            new_password = ui.input(
                'New password', password=True, password_toggle_button=True
            ).props('outlined autocomplete=new-password hint="Leave blank to keep current password"').classes('w-full')
            confirm_password = ui.input(
                'Confirm new password', password=True, password_toggle_button=True
            ).props('outlined autocomplete=new-password').classes('w-full')

            async def save_credentials() -> None:
                try:
                    await run.io_bound(
                        auth_service.update_credentials,
                        current_password.value,
                        account_username.value,
                        new_password.value,
                        confirm_password.value,
                    )
                except ValueError as error:
                    ui.notify(str(error), type='negative')
                    return

                app.storage.user[AUTH_REVISION_KEY] = auth_service.revision()
                current_password.set_value('')
                new_password.set_value('')
                confirm_password.set_value('')
                account_username.set_value(config_manager.get_auth_username())
                ui.notify('Credentials updated. Other sessions have been signed out.', type='positive')

            ui.button('Save credentials', icon='lock', on_click=save_credentials).props(
                'color=secondary'
            ).classes('w-full q-mt-md')

    api_keys_card()
    backup_card()

    with ui.card().classes('w-full q-pa-lg q-mt-md'):
        ui.label('Data management').classes('text-h6')
        ui.label('Refresh card metadata and cached imagery. Large downloads can take a while.').classes(
            'text-caption text-grey-5 q-mb-md'
        )

        async def run_action(message, action, success_message):
            notification = ui.notification(message, type='info', spinner=True, timeout=None)
            try:
                result = await action()
                ui.notify(success_message(result), type='positive')
            except Exception as error:  # external service errors are surfaced to the user
                ui.notify(f'Operation failed: {error}', type='negative')
            finally:
                notification.dismiss()

        async def run_progress_action(title, description, action, success_message):
            progress_dialog = ui.dialog().props('persistent')
            with progress_dialog, ui.card().classes('w-96'):
                ui.label(title).classes('text-h6')
                ui.label(description).classes('text-sm text-grey')
                # NiceGUI otherwise renders its raw 0.0–1.0 value in the bar.
                # Keep a single, readable percentage status for the user instead.
                progress_bar = ui.linear_progress(0, show_value=False).classes('w-full q-my-md')
                status_label = ui.label('0%').props('role=status aria-live=polite')

            def update_progress(value):
                progress = max(0.0, min(1.0, float(value)))
                progress_bar.set_value(progress)
                status_label.set_text(f'{int(progress * 100)}%')

            progress_dialog.open()
            # Let NiceGUI flush the newly opened dialog before the action starts.
            # This matters when an action spends time preparing its first request.
            await asyncio.sleep(0)
            try:
                result = await action(update_progress)
                update_progress(1.0)
                ui.notify(success_message(result), type='positive')
            except Exception as error:  # external service errors are surfaced to the user
                ui.notify(f'Operation failed: {error}', type='negative')
            finally:
                progress_dialog.close()

        async def update_db():
            async def update(progress_callback):
                progress_callback(0.0)
                count = await ygo_service.fetch_card_database(config_manager.get_language())
                progress_callback(1.0)
                return count

            await run_progress_action(
                'Updating Card Database',
                'Fetching the latest card metadata...',
                update,
                lambda count: f'Database updated. {count} cards loaded.',
            )

        async def update_all_dbs():
            async def update(progress_callback):
                total = 0
                languages = ['en', 'de', 'fr', 'it', 'pt']
                progress_callback(0.0)
                for index, language_code in enumerate(languages, start=1):
                    total += await ygo_service.fetch_card_database(language_code)
                    progress_callback(index / len(languages))
                return total

            await run_progress_action(
                'Updating All Language Databases',
                'Fetching card metadata for every supported language...',
                update,
                lambda count: f'All databases updated ({count} cards).',
            )

        async def download_set_info():
            await run_progress_action(
                'Downloading Set Info & Images',
                'Updating global set statistics and downloading pack art...',
                lambda progress_callback: ygo_service.download_set_statistics_and_images(
                    progress_callback=progress_callback
                ),
                lambda _: 'Set information and images downloaded.',
            )

        async def download_yugipedia_images():
            await run_progress_action(
                'Downloading Set Images (Yugipedia)',
                'Searching for and downloading high-quality set images...',
                lambda progress_callback: ygo_service.download_set_images_from_yugipedia(
                    progress_callback=progress_callback
                ),
                lambda _: 'Yugipedia set images downloaded.',
            )

        async def download_low_resolution_images():
            await run_progress_action(
                'Downloading All Low-Resolution Images',
                'This may take a while...',
                lambda progress_callback: ygo_service.download_all_images(
                    progress_callback=progress_callback,
                    language=config_manager.get_language(),
                ),
                lambda _: 'All low resolution images downloaded.',
            )

        async def download_high_resolution_images():
            await run_progress_action(
                'Downloading All High-Resolution Images',
                'This may take a while and use significant disk space...',
                lambda progress_callback: ygo_service.download_all_images_high_res(
                    progress_callback=progress_callback,
                    language=config_manager.get_language(),
                ),
                lambda _: 'All high resolution images downloaded.',
            )

        async def generate_sample():
            await run_action(
                'Generating sample collection...',
                generate_sample_collection,
                lambda filename: f'Sample collection created: {filename}',
            )

        with ui.grid(columns=1).classes('w-full gap-3 sm:grid-cols-2 lg:grid-cols-3'):
            ui.button('Update card database', icon='cloud_download', on_click=update_db).classes('w-full')
            ui.button('Update all languages', icon='cloud_sync', on_click=update_all_dbs).classes('w-full')
            ui.button('Download set info & images', icon='photo_library', on_click=download_set_info).classes('w-full')
            ui.button('Download Yugipedia set images', icon='image', on_click=download_yugipedia_images).classes('w-full')
            ui.button('Download low-res card images', icon='download', on_click=download_low_resolution_images).classes('w-full')
            ui.button('Download high-res card images', icon='high_quality', on_click=download_high_resolution_images).classes('w-full')
            ui.button('Generate sample collection', icon='playlist_add', on_click=generate_sample).props(
                'color=positive'
            ).classes('w-full')


SCOPE_DESCRIPTIONS = {
    'read': 'read: GET only',
    'write': 'write: read + change collections',
    'admin': 'admin: write + delete collections, catalog, backup, settings, keys',
}
EXPIRY_OPTIONS = {0: 'Never', 30: '30 days', 90: '90 days', 365: '1 year'}
KEY_TABLE_HEADINGS = ('Name', 'Prefix', 'Scope', 'Status', '', 'Created', 'Last used', 'Expires')


def _short_timestamp(value: str | None) -> str:
    return value.replace('T', ' ')[:16] if value else '—'


async def load_api_keys() -> list[ApiKeyRecord]:
    """Read the key store off the event loop (AGENTS.md: no blocking I/O in the UI)."""
    return await io_bound(api_key_service.list_keys)


def api_keys_card() -> None:
    """Create, list and revoke API keys for scripts, agents and the MCP server."""
    with ui.card().classes('w-full q-pa-lg q-mt-md'):
        ui.label('API keys').classes('text-h6')
        with ui.row().classes('items-baseline gap-1 q-mb-md text-caption text-grey-5'):
            ui.label(
                'Let scripts and agents call the /api/v1 API with "Authorization: Bearer <key>". '
                'A key is shown only once, right after you create it.'
            )
            ui.link('API docs', '/api/docs', new_tab=True).classes('text-secondary')

        with ui.row().classes('w-full items-start gap-3'):
            key_name = ui.input('Key name', placeholder='e.g. mac-agent').props(
                'outlined maxlength=64'
            ).classes('grow min-w-[12rem]')
            key_scope = ui.select(
                {scope: SCOPE_DESCRIPTIONS[scope] for scope in SCOPES}, label='Scope', value='read'
            ).props('outlined').classes('min-w-[16rem]')
            key_expiry = ui.select(EXPIRY_OPTIONS, label='Expires', value=0).props('outlined').classes('min-w-[8rem]')
            create_button = ui.button('Create key', icon='key').props('color=secondary').classes('self-center')

        state: dict[str, list[ApiKeyRecord] | None] = {'records': None}

        @ui.refreshable
        def key_table() -> None:
            records = state['records']
            if records is None:
                ui.label('Loading API keys…').classes('text-grey-5 q-mt-md')
                return
            if not records:
                ui.label('No API keys yet.').classes('text-grey-5 q-mt-md')
                return
            with ui.element('div').classes('w-full overflow-x-auto q-mt-md'):
                with ui.grid().classes('w-full gap-x-4 gap-y-2 items-center text-sm min-w-[48rem]').style(
                    'grid-template-columns: minmax(8rem, 2fr) max-content max-content max-content max-content '
                    'repeat(3, minmax(6.5rem, 1fr))'
                ):
                    for heading in KEY_TABLE_HEADINGS:
                        ui.label(heading).classes('text-caption text-grey-5 uppercase')
                    for record in sorted(records, key=lambda item: item.created_at, reverse=True):
                        ui.label(record.name).classes('break-all')
                        ui.label(f'{record.prefix}_…').classes('font-mono')
                        ui.label(record.scope)
                        status = record.status
                        ui.badge(status, color={'active': 'positive', 'expired': 'warning'}.get(status, 'grey'))
                        if status == 'revoked':
                            ui.label('')
                        else:
                            ui.button(
                                'Revoke',
                                icon='block',
                                on_click=lambda _, key_id=record.id, name=record.name: confirm_revoke(key_id, name),
                            ).props('flat dense color=negative')
                        ui.label(_short_timestamp(record.created_at))
                        ui.label(_short_timestamp(record.last_used_at))
                        ui.label(_short_timestamp(record.expires_at) if record.expires_at else 'Never')

        async def reload_keys() -> None:
            try:
                state['records'] = await load_api_keys()
            except OSError as error:
                ui.notify(f'Could not load API keys: {type(error).__name__}', type='negative')
                state['records'] = []
            key_table.refresh()

        def confirm_revoke(key_id: str, name: str) -> None:
            with ui.dialog() as dialog, ui.card().classes('q-pa-lg'):
                ui.label(f'Revoke API key "{name}"?').classes('text-h6')
                ui.label('Requests using this key will be rejected immediately. This cannot be undone.').classes(
                    'text-sm text-grey-5'
                )

                async def revoke() -> None:
                    try:
                        await io_bound(api_key_service.revoke_key, key_id)
                    except KeyError:
                        ui.notify('API key not found.', type='negative')
                    except ApiKeyStoreUnavailable as error:
                        ui.notify(str(error), type='negative')
                    else:
                        ui.notify(f'API key "{name}" revoked.', type='positive')
                    dialog.close()
                    await reload_keys()

                with ui.row().classes('w-full justify-end q-mt-md'):
                    ui.button('Cancel', on_click=dialog.close).props('flat')
                    ui.button('Revoke', icon='block', on_click=revoke).props('color=negative')
            dialog.on('hide', dialog.delete)
            dialog.open()

        def show_created_key(name: str, key: str) -> None:
            with ui.dialog().props('persistent') as dialog, ui.card().classes('q-pa-lg w-full max-w-xl'):
                ui.label(f'API key "{name}" created').classes('text-h6')
                ui.label('Copy it now. It will not be shown again.').classes('text-sm text-warning q-mb-sm')
                copy_field('API key', key, copied_message='API key copied to clipboard.')

                def close() -> None:
                    dialog.close()
                    dialog.delete()

                with ui.row().classes('w-full justify-end q-mt-md'):
                    ui.button('Done', icon='check', on_click=close).props('color=secondary')
            dialog.open()

        async def create_key() -> None:
            expiry = int(key_expiry.value or 0)
            try:
                created = await io_bound(api_key_service.create_key, key_name.value, key_scope.value, expiry or None)
            except (ValueError, ApiKeyStoreUnavailable) as error:
                ui.notify(str(error), type='negative')
                return
            key_name.set_value('')
            await reload_keys()
            show_created_key(created.record.name, created.key)

        create_button.on_click(create_key)
        key_table()
        ui.timer(0, reload_keys, once=True)


BACKUP_COUNT_LABELS = {
    'collections': 'Collections', 'collection_quantity': 'Cards (quantity)', 'storage_images': 'Storage photos',
    'decks': 'Decks', 'card_databases': 'Card databases', 'price_files': 'Price files',
    'audit_entries': 'History entries', 'legacy_changelog_lines': 'Legacy changelog lines',
    'card_images': 'Card images', 'files': 'Files',
}


def _counts_table(rows: list[tuple[str, object, object]]) -> None:
    with ui.grid(columns=3).classes('w-full gap-x-4 gap-y-1 text-sm'):
        for cell in ('', 'Backup', 'Now'):
            ui.label(cell).classes('text-grey-5')
        for label, bundle_value, current_value in rows:
            ui.label(label)
            ui.label(str(bundle_value))
            ui.label(str(current_value)).classes('text-grey-5')


def backup_card() -> None:
    """Export the whole instance, restore a bundle, convert legacy changelogs (#572)."""
    with ui.card().classes('w-full q-pa-lg q-mt-md'):
        ui.label('Backup & restore').classes('text-h6')
        ui.label(
            'One file with collections, storage photos, decks, catalog edits, prices and history. '
            'Passwords, API keys and session secrets are never included.'
        ).classes('text-caption text-grey-5 q-mb-md')

        with ui.row().classes('w-full items-center gap-3'):
            include_images = ui.checkbox('Include card images (large)', value=True)

            async def export() -> None:
                problems = await io_bound(backup_service.overlay_migration_problems, 'data')
                if problems:
                    ui.notify('Run the catalog overlay migration first: ' + '; '.join(problems),
                              type='warning', multi_line=True)
                    return
                ui.notify('Preparing the backup; the download starts when it is ready.', type='info')
                ui.download(f'/api/v1/backup/export?images={"true" if include_images.value else "false"}')

            ui.button('Download backup', icon='archive', on_click=export).props('color=secondary')

        ui.separator().classes('q-my-md')
        ui.label('Restore').classes('text-subtitle1')
        ui.label(
            'Choose a backup file to check it first. Nothing changes until you confirm; the current data '
            'is kept as data.pre-restore-<time>. Restart OpenYuGi after restoring.'
        ).classes('text-caption text-grey-5')
        mode = ui.toggle({'replace': 'Replace everything', 'merge': 'Only add missing files'}, value='replace')
        state: dict[str, str | None] = {'path': None}
        plan_area = ui.column().classes('w-full gap-2')

        def clear_upload() -> None:
            if state['path']:
                try:
                    os.remove(state['path'])
                except OSError:
                    pass
            state['path'] = None

        async def show_plan() -> None:
            plan_area.clear()
            if not state['path']:
                return
            try:
                plan = await io_bound(backup_service.plan_restore, state['path'], 'data', mode.value)
            except backup_service.BackupError as error:
                clear_upload()
                with plan_area:
                    ui.label(f'Rejected: {error}').classes('text-negative text-sm break-all')
                return
            with plan_area:
                ui.label(
                    f'Verified {plan["files"]} files (format {plan["format_version"]}, '
                    f'created {_short_timestamp(plan.get("bundle_created_at"))}).'
                ).classes('text-positive text-sm')
                _counts_table([(label, plan['bundle_counts'].get(key, 0), plan['current_counts'].get(key, 0))
                               for key, label in BACKUP_COUNT_LABELS.items()])
                if plan['mode'] == 'replace':
                    summary = (f'Adds {sum(plan["added"].values())}, changes {sum(plan["changed"].values())}, '
                               f'removes {sum(plan["removed"].values())} files; {plan["unchanged"]} unchanged.')
                else:
                    summary = (f'Adds {sum(plan["added"].values())} files; {len(plan["conflicts"])} differing '
                               'files stay as they are.')
                ui.label(summary).classes('text-sm')
                ui.button('Restore now', icon='settings_backup_restore', on_click=restore).props('color=negative')

        async def restore() -> None:
            path = state['path']
            if not path:
                return
            notification = ui.notification('Restoring…', type='info', spinner=True, timeout=None)
            try:
                report = await io_bound(backup_service.restore_bundle, path, 'data', mode.value)
            except backup_service.BackupError as error:
                ui.notify(f'Restore failed, nothing changed: {error}', type='negative', multi_line=True)
                return
            finally:
                notification.dismiss()
                clear_upload()
            plan_area.clear()
            with plan_area:
                legacy = report.get('legacy_history') or {}
                ui.label(
                    f'Restored {report["restored_files"]} files; verified: {"yes" if report["verified"] else "NO"}. '
                    f'Legacy history: {legacy.get("converted", 0)} converted, {legacy.get("invalid", 0)} unreadable. '
                    'Restart OpenYuGi now.'
                ).classes('text-positive text-sm' if report['verified'] else 'text-negative text-sm')

        async def received(event) -> None:
            clear_upload()
            fd, path = tempfile.mkstemp(prefix='openyugi-restore-', suffix='.zip')
            os.close(fd)
            await event.file.save(path)
            state['path'] = path
            upload.reset()
            await show_plan()

        upload = ui.upload(label='Backup file (.zip)', auto_upload=True, max_files=1,
                           on_upload=received).props('accept=.zip flat bordered').classes('w-full max-w-xl')
        mode.on_value_change(show_plan)

        ui.separator().classes('q-my-md')
        ui.label('Legacy history').classes('text-subtitle1')
        ui.label(
            'Copy the old per-collection and per-deck changelogs into History (safe to run again; '
            'the old files stay).'
        ).classes('text-caption text-grey-5')
        legacy_result = ui.label('').classes('text-sm')

        async def import_legacy() -> None:
            report = await io_bound(convert_legacy_history, 'data')
            totals = report['totals']
            legacy_result.text = (
                f'{totals["files"]} files, {totals["lines"]} lines: {totals["converted"]} converted, '
                f'{totals["already_present"]} already in History, {totals["superseded"]} already recorded natively, '
                f'{totals["blank"]} blank, '
                f'{totals["invalid"]} unreadable.' + ('' if report['ok'] else ' Some lines are unaccounted for.')
            )

        ui.button('Import legacy changelogs', icon='history', on_click=import_legacy).props('outline')
