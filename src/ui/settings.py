import asyncio

from nicegui import app, run, ui

from src.core.config import config_manager
from src.services.api_key_service import SCOPES, ApiKeyRecord, ApiKeyStoreUnavailable, api_key_service
from src.services.async_utils import io_bound
from src.services.auth_service import AUTH_REVISION_KEY, auth_service
from src.services.sample_generator import generate_sample_collection
from src.services.ygo_api import ygo_service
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


def copy_input_script(element_id: int) -> str:
    """JavaScript that copies a ui.input's value and returns whether it worked.

    ``navigator.clipboard`` only exists in secure contexts (HTTPS or localhost);
    over plain HTTP on a LAN address fall back to selecting the field and
    ``document.execCommand('copy')``. The field stays selected either way so the
    user can copy manually if both fail.
    """
    return f"""
const element = getHtmlElement({element_id});
const input = element && (element.tagName === 'INPUT' ? element : element.querySelector('input'));
if (!input) return false;
input.focus();
input.select();
if (navigator.clipboard && window.isSecureContext) {{
  try {{ await navigator.clipboard.writeText(input.value); return true; }} catch (error) {{}}
}}
try {{ return document.execCommand('copy'); }} catch (error) {{ return false; }}
"""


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
                key_field = ui.input('API key', value=key).props('outlined readonly').classes('w-full font-mono')

                async def copy_key() -> None:
                    try:
                        copied = await ui.run_javascript(copy_input_script(key_field.id), timeout=5)
                    except TimeoutError:
                        copied = False
                    if copied:
                        ui.notify('API key copied to clipboard.', type='positive')
                    else:
                        ui.notify(
                            'Could not copy automatically. The key is selected: copy it with Ctrl+C / Cmd+C.',
                            type='warning',
                        )

                def close() -> None:
                    dialog.close()
                    dialog.delete()

                with ui.row().classes('w-full justify-end q-mt-md'):
                    ui.button('Copy', icon='content_copy', on_click=copy_key).props('flat')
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
