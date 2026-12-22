from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlencode

from nicegui import app, ui

from src.core.audit import audit
from src.services.auth_service import AUTH_REVISION_KEY, AUTH_SESSION_KEY
from src.services.search_service import search_service
from src.ui.save_conflict import unsaved_edits_banner
from src.ui.theme import apply_theme

NAV_ITEMS: List[Tuple[str, str]] = [
    ('Dashboard', '/'),
    ('Collection', '/collection'),
    ('Storage', '/storage'),
    ('Browse Sets', '/sets'),
    ('Deck Builder', '/decks'),
    ('Playtest Board', '/playtest'),
    ('Bulk Add', '/bulk_add'),
    ('Scan Cards', '/scan'),
    ('Import Tools', '/import'),
    ('Purchases', '/purchases'),
    ('Edit Card DB', '/db_editor'),
    ('History', '/history'),
]

PALETTE_ROUTES: List[Tuple[str, str, str]] = [
    ('Dashboard', '/', 'Overview & collection metrics'),
    ('Collection', '/collection', 'Browse, filter, and manage owned cards'),
    ('Storage', '/storage', 'Binders, boxes, and slot layouts'),
    ('Browse Sets', '/sets', 'Explore sets and completion progress'),
    ('Deck Builder', '/decks', 'Build decks, test hands, and pull-lists'),
    ('Playtest Board', '/playtest', 'Manual 2-deck tabletop sandbox (Master Rule 5)'),
    ('Bulk Add', '/bulk_add', 'Rapidly add cards to collections'),
    ('Scan Cards', '/scan', 'Camera card recognition'),
    ('Import Tools', '/import', 'CSV, YDK, and collection imports'),
    ('Purchases', '/purchases', 'Orders, spend totals and cost basis'),
    ('Edit Card DB', '/db_editor', 'Inspect and edit local card database'),
    ('History', '/history', 'Audit log of every change: who, when, before and after'),
    ('Configuration', '/settings', 'App settings, language, and preferences'),
]

# Global Cmd+K / Ctrl+K shortcut listener with strict guard against typing inside inputs.
COMMAND_PALETTE_SHORTCUT_JS = """
<script>
(function() {
  if (window.__oyCmdPaletteBound) return;
  window.__oyCmdPaletteBound = true;
  document.addEventListener('keydown', function(e) {
    var active = document.activeElement;
    var tag = active && active.tagName ? active.tagName.toUpperCase() : '';
    var isEditable = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (active && active.isContentEditable);
    if (isEditable) return;
    if ((e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K')) {
      e.preventDefault();
      var trigger = document.getElementById('oy-cmd-palette-trigger');
      if (trigger) trigger.click();
    }
  });
})();
</script>
"""


def filter_command_palette_routes(
    query: str,
    routes: Sequence[Tuple[str, str, str]] = PALETTE_ROUTES,
) -> List[Tuple[str, str, str]]:
    """Filter command-palette navigation routes by label, path, or description."""
    q = (query or '').strip().lower()
    if not q:
        return list(routes)
    return [
        entry
        for entry in routes
        if q in entry[0].lower() or q in entry[1].lower() or q in entry[2].lower()
    ]


def search_command_palette_cards(
    query: str,
    limit: int = 6,
    service=None,
) -> List[Dict[str, str]]:
    """Non-blocking in-memory card lookup for the global command palette."""
    q = (query or '').strip()
    if len(q) < 2:
        return []
    active_service = service if service is not None else search_service
    cards_by_id = getattr(active_service, '_cards_by_id', None) or {}
    if not cards_by_id:
        return []

    scores = active_service.search_card_scores(q, include_description=False)
    if not scores:
        return []

    ranked_ids = sorted(
        scores.keys(),
        key=lambda cid: (-scores[cid], cards_by_id[cid].name.lower()),
    )[: max(1, limit)]

    results: List[Dict[str, str]] = []
    for cid in ranked_ids:
        card = cards_by_id.get(cid)
        if not card:
            continue
        results.append({
            'id': str(card.id),
            'name': card.name,
            'type': card.type or '',
            'collection_url': f"/collection?{urlencode({'search': card.name})}",
            'deck_url': '/decks',
        })
    return results


def _build_command_palette():
    """Mount a lightweight Cmd/Ctrl+K quick navigation and card search dialog."""
    ui.add_body_html(COMMAND_PALETTE_SHORTCUT_JS)

    palette_state = {'query': ''}

    with ui.dialog().props('position=top') as palette_dialog, ui.card().classes(
        'w-[560px] max-w-[95vw] mt-12 p-4 flex flex-col gap-3'
    ):
        with ui.row().classes('w-full items-center justify-between gap-2'):
            with ui.row().classes('items-center gap-2'):
                ui.label('⌘K').classes('oy-kbd')
                ui.label('Quick Jump & Card Search').classes('text-sm font-semibold text-white')
            ui.button(icon='close', on_click=palette_dialog.close).props(
                'flat round dense color=white aria-label="Close quick jump"'
            )

        def on_query_change(e):
            palette_state['query'] = e.value or ''
            render_results()

        search_input = ui.input(
            placeholder='Jump to page or search cards…',
            value='',
            on_change=on_query_change,
        ).props('autofocus clearable dense outlined dark debounce=120').classes('w-full')

        results_container = ui.column().classes('w-full gap-2 max-h-[60vh] overflow-y-auto')

        def render_results():
            results_container.clear()
            q = palette_state['query']
            matched_routes = filter_command_palette_routes(q)
            matched_cards = search_command_palette_cards(q, limit=6)

            with results_container:
                if not matched_routes and not matched_cards:
                    with ui.column().classes('oy-empty-state w-full py-6'):
                        ui.icon('search_off', size='md').classes('oy-text-faint')
                        ui.label(f'No pages or cards match "{q.strip()}"').classes('text-sm font-semibold text-white')
                        ui.label('Try a page name (Deck Builder, Storage) or card name.').classes('text-xs oy-text-muted')
                    return

                if matched_routes:
                    ui.label('PAGES').classes('oy-navlabel mt-1')
                    for label, target, desc in matched_routes:
                        def _go(t=target):
                            palette_dialog.close()
                            ui.navigate.to(t)

                        with ui.button(on_click=_go).props('flat no-caps align=left').classes(
                            'w-full justify-between px-3 py-2 rounded-lg hover:bg-white/5 text-left'
                        ):
                            with ui.row().classes('w-full items-center justify-between gap-2'):
                                with ui.column().classes('gap-0 min-w-0'):
                                    ui.label(label).classes('text-sm font-semibold text-white')
                                    ui.label(desc).classes('text-xs oy-text-muted')
                                ui.label(target).classes('oy-mono text-xs oy-text-faint shrink-0')

                if matched_cards:
                    ui.label('CARDS (LOCAL CACHE)').classes('oy-navlabel mt-2')
                    for item in matched_cards:
                        with ui.row().classes(
                            'w-full items-center justify-between gap-2 px-3 py-2 rounded-lg bg-white/[.03] border border-white/10'
                        ):
                            with ui.column().classes('gap-0 min-w-0 flex-grow'):
                                ui.label(item['name']).classes('text-sm font-semibold text-white truncate')
                                ui.label(item['type']).classes('text-xs oy-text-muted truncate')
                            with ui.row().classes('gap-1 shrink-0'):
                                ui.button(
                                    'Collection',
                                    on_click=lambda u=item['collection_url']: (palette_dialog.close(), ui.navigate.to(u)),
                                ).props('flat dense no-caps size=sm color=secondary')
                                ui.button(
                                    'Decks',
                                    on_click=lambda u=item['deck_url']: (palette_dialog.close(), ui.navigate.to(u)),
                                ).props('flat dense no-caps size=sm color=accent')

        def open_palette():
            palette_state['query'] = ''
            search_input.value = ''
            render_results()
            palette_dialog.open()

        render_results()

    return palette_dialog, open_palette


def create_layout(content_function):
    """Wrap a protected page in the standard navigation and header."""
    apply_theme()

    try:
        current_path = ui.context.client.page.path
    except (AttributeError, RuntimeError):
        current_path = ''

    def logout() -> None:
        app.storage.user.pop(AUTH_SESSION_KEY, None)
        app.storage.user.pop(AUTH_REVISION_KEY, None)
        ui.navigate.to('/login')

    _, open_palette = _build_command_palette()

    def nav_row(text: str, target: str | None = None, on_click=None, active: bool = False):
        row = ui.element('div').classes('oy-navrow w-full' + (' active' if active else '')).props(
            'role="button" tabindex="0"'
        )
        if on_click is None and target is not None:
            on_click = lambda target=target: ui.navigate.to(target)  # noqa: E731
        if on_click is not None:
            row.on('click', on_click)
            row.on('keydown.enter.prevent', on_click)
            row.on('keydown.space.prevent', on_click)
        with row:
            if active:
                ui.element('span').classes('oy-dot')
            ui.label(text)
        return row

    # value=None lets Quasar decide by width: pinned open on desktop (show-if-above),
    # closed on phones so the overlay drawer does not cover every page on load.
    with ui.left_drawer(value=None, bordered=False).props(
        'breakpoint=1023 :width="234" show-if-above'
    ) as left_drawer:
        with ui.column().classes('h-full w-full gap-5 px-2 py-5'):
            ui.label('OpenYuGi').classes('oy-logo px-3')

            with ui.button(on_click=open_palette).props(
                'id="oy-cmd-palette-trigger" outline dense no-caps aria-label="Open Quick Jump Command Palette"'
            ).classes('w-full justify-between px-3 py-1.5 rounded-lg border-white/15 text-xs oy-text-muted'):
                with ui.row().classes('w-full items-center justify-between gap-2'):
                    with ui.row().classes('items-center gap-1.5'):
                        ui.icon('search', size='xs')
                        ui.label('Quick Jump')
                    ui.label('⌘K').classes('oy-kbd')

            with ui.column().classes('w-full gap-0.5'):
                ui.label('NAVIGATION').classes('oy-navlabel mb-1')
                for text, target in NAV_ITEMS:
                    nav_row(text, target, active=current_path == target)

            with ui.column().classes('w-full gap-0.5 mt-auto pt-4 border-t border-white/10'):
                ui.label('SETTINGS').classes('oy-navlabel mb-1')
                nav_row('Configuration', '/settings', active=current_path == '/settings')
                nav_row('Log out', on_click=logout)

    # Floating drawer toggle for small screens (no top bar on desktop)
    ui.button(icon='menu', on_click=left_drawer.toggle).props(
        'flat round aria-label="Toggle navigation drawer"'
    ).classes('lg:hidden fixed top-2 left-2 z-50 bg-black/40 text-white min-w-[44px] min-h-[44px]')

    # pt-16 on phones keeps page titles clear of the floating menu button.
    with ui.column().classes('w-full items-start px-4 pt-16 pb-5 lg:px-8 lg:py-7'):
        _history_health_banner()
        unsaved_edits_banner()
        content_function()


def _history_health_banner() -> None:
    """Warn on every page while history entries are waiting to be written."""
    try:
        health = audit.status()
    except Exception:  # pragma: no cover - never block a page on this
        return
    if health.get('healthy', True):
        return
    with ui.row().classes('w-full items-center gap-2 q-pa-sm rounded-lg bg-red-10').props(
        'data-testid="history-health-banner" role="alert"'
    ):
        ui.icon('warning')
        ui.label(
            f"{health['pending']} history entries are waiting to be written. Changes are saved; "
            'see History for details.'
        ).classes('text-sm')
        ui.link('Open History', '/history').classes('text-sm')
