"""Settings card for the reviewed catalog update (#632); replaces the "Update card database" buttons."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from nicegui import ui

from src.services import catalog_update
from src.services.async_utils import io_bound

PAGE_ROWS = 15
CATEGORY_LABELS = {
    "new_card": "New cards", "new_printing": "New printings", "rename": "Renames", "text": "Card texts",
}


def _label(key: str) -> str:
    return CATEGORY_LABELS.get(key) or f'Field: {key.split(":", 1)[-1].upper() if key.endswith(("atk", "def")) else key.split(":", 1)[-1]}'


def _short(value: Any, limit: int = 60) -> str:
    text = "—" if value is None or value == "" else str(value)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _row(item: Dict[str, Any]) -> Dict[str, Any]:
    what = item.get("field") or ""
    if item["category"] == "new_printing":
        what = item.get("set_code") or ""
    elif item["category"] == "new_card":
        what = f'{item.get("printings", 0)} printings'
    return {
        "id": item["id"], "lang": item["language"], "card": f'{item["name"]} ({item["card_id"]})',
        "what": what, "rarity": item.get("rarity_name") or "", "safe": catalog_update.is_safe(item),
        "current": _short(item.get("current")), "proposed": _short(item.get("proposed")),
        "ygoprodeck": _short(item.get("ygoprodeck")), "flag": item.get("suspicious") or item.get("review") or "",
    }


COLUMNS = [
    {"name": "lang", "label": "Lang", "field": "lang", "align": "left"},
    {"name": "card", "label": "Card", "field": "card", "align": "left"},
    {"name": "what", "label": "What", "field": "what", "align": "left"},
    {"name": "rarity", "label": "Rarity", "field": "rarity", "align": "left"},
    {"name": "current", "label": "Catalog", "field": "current", "align": "left"},
    {"name": "proposed", "label": "Proposed (Yugipedia)", "field": "proposed", "align": "left"},
    {"name": "ygoprodeck", "label": "YGOPRODeck", "field": "ygoprodeck", "align": "left"},
    {"name": "flag", "label": "Check", "field": "flag", "align": "left"},
]
for _column in COLUMNS:
    _column["sortable"] = True

# Filter chips: solid colours that read on the dark theme (#637); the active one in the primary colour.
CHIP_ON = 'dense no-caps unelevated color=primary text-color=white'
CHIP_OFF = 'dense no-caps unelevated color=blue-grey-8 text-color=white'


def catalog_update_card(raw_refresh=None) -> None:
    """``raw_refresh``: optional coroutine function for the advanced raw refresh button."""
    job = catalog_update.update_job
    with ui.card().classes('w-full q-pa-lg'):
        ui.label('Card database update').classes('text-h6')
        ui.label(
            'Compares the catalog with Yugipedia (preferred for names and stats) and YGOPRODeck (ids, images, '
            'new printings) and lists what would change. Nothing changes until you apply items; applied items '
            'are local catalog edits, kept across updates; "Undo last apply" reverts them. Your own edits are never '
            'overwritten. New cards only when Yugipedia lists them as released (TCG). Downloads are cached: a '
            'check again uses the cache unless "Download again" is ticked.'
        ).classes('text-caption text-grey-5 q-mb-md')

        _duplicates_block()

        state: Dict[str, Any] = {"report": job.report(), "category": None, "language": None, "flagged": False,
                                 "rarity": None}

        with ui.row().classes('w-full items-center gap-3'):
            refresh_box = ui.checkbox('Download again', value=False)
            check_button = ui.button('Check for updates (dry run)', icon='fact_check')
        status = ui.label('').classes('text-caption').props('role=status aria-live=polite')

        @ui.refreshable
        def report_view() -> None:
            report: Optional[Dict[str, Any]] = state["report"]
            if not report:
                ui.label('No report yet: run a check.').classes('text-caption text-grey-5')
                return
            ui.label(
                f'Report of {report.get("created_at", "")[:16].replace("T", " ")} UTC · languages '
                f'{", ".join(report.get("languages") or [])} · Yugipedia cards {report.get("yugipedia_cards", 0)} · '
                f'{report.get("preselected", 0)} preselected, {report.get("review", 0)} where the sources disagree, '
                f'{report.get("suspicious", 0)} suspicious'
            ).classes('text-body2 q-mt-sm')
            if report.get("note"):
                ui.label(report["note"]).classes('text-caption text-warning')
            ui.label(
                f'Not proposed: {report.get("conflicts", 0)} YGOPRODeck changes Yugipedia does not confirm · '
                f'{report.get("local_disagrees", 0)} local edits Yugipedia disagrees with (kept) · '
                f'{report.get("unreleased_skipped", 0)} unreleased cards skipped'
            ).classes('text-caption text-grey-5')
            counts = report.get("counts") or {}
            with ui.row().classes('gap-2 q-my-sm'):
                ui.button(f'All ({sum(counts.values())})', on_click=lambda: pick(None)).props(
                    CHIP_ON if state["category"] is None else CHIP_OFF)
                for key, count in counts.items():
                    ui.button(f'{_label(key)} ({count})', on_click=lambda k=key: pick(k)).props(
                        CHIP_ON if state["category"] == key else CHIP_OFF)
            with ui.row().classes('items-center gap-3'):
                ui.select({None: 'All languages', **{lang: lang for lang in report.get("languages") or []}},
                          value=state["language"], label='Language',
                          on_change=lambda e: (state.update(language=e.value), report_view.refresh())).classes('w-40')
                rarities = sorted({i.get("rarity_name") for i in report.get("items") or [] if i.get("rarity_name")})
                ui.select({None: 'All rarities', **{r: r for r in rarities}}, value=state["rarity"], label='Rarity',
                          on_change=lambda e: (state.update(rarity=e.value), report_view.refresh())).classes('w-56')
                ui.checkbox('Only flagged (check first)', value=state["flagged"],
                            on_change=lambda e: (state.update(flagged=e.value), report_view.refresh()))
            items = [i for i in report.get("items") or []
                     if (state["category"] is None or i["category"] == state["category"]
                         or i["category"] == "field" and f'field:{i["field"]}' == state["category"])
                     and (state["language"] is None or i["language"] == state["language"])
                     and (not state["flagged"] or not i.get("selected"))
                     and (state["rarity"] is None or i.get("rarity_name") == state["rarity"])]
            table = ui.table(columns=COLUMNS, rows=[_row(i) for i in items[:2000]], row_key="id",
                             selection="multiple", pagination=PAGE_ROWS).props('dense flat wrap-cells').classes('w-full')
            table.selected = [r for r, i in zip(table.rows, items) if i.get("selected")][:2000]
            ui.label(
                f'Safe {report.get("safe", 0)} · Needs review {report.get("needs_review", 0)} · '
                f'Not importable (unknown rarity) {report.get("not_importable", 0)}. Safe: known rarity, confirmed '
                f'by Yugipedia, released, sources agree; a value changed since the check is skipped when applying.'
            ).classes('text-body2').props('data-testid=update-safe-counts')
            if report.get("language_note"):
                ui.label(report["language_note"]).classes('text-caption text-grey-5')
            with ui.row().classes('items-center gap-3 q-mt-sm'):
                safe_ids = [i["id"] for i in items if catalog_update.is_safe(i)]

                def select_safe() -> None:
                    # Every safe item of the current filter, on all pages (the table shows at most 2000 rows).
                    table.selected = [r for r in table.rows if r["safe"]]
                    table.update()
                    state["safe_ids"] = safe_ids
                    safe_note.set_text(f'{len(safe_ids)} safe items selected (all pages).')

                def selection_changed(_event) -> None:
                    if state.get("safe_ids") is not None and \
                            {r["id"] for r in table.selected} != {r["id"] for r in table.rows if r["safe"]}:
                        state["safe_ids"] = None
                        safe_note.set_text('')

                table.on('selection', selection_changed)
                state["safe_ids"] = None

                ui.button('Select only safe', icon='verified', on_click=select_safe).props('outline color=positive')
                ui.button('Apply selected', icon='done_all',
                          on_click=lambda: apply_ids(state["safe_ids"] if state.get("safe_ids") is not None
                                                     else [r["id"] for r in table.selected],
                                                     safe_only=state.get("safe_ids") is not None)
                          ).props('color=primary')
                if any(not a.get("undone") for a in job.applied()):
                    ui.button('Undo last apply', icon='undo', on_click=undo_last).props('outline color=warning')
                ui.label(f'{len(items)} items; preselected: not flagged. Flagged rows need a look first.').classes(
                    'text-caption text-grey-5')
                safe_note = ui.label('').classes('text-caption text-positive')
            _detail('YGOPRODeck changes Yugipedia does not confirm (not proposed)', report.get("conflict_items"),
                    lambda c: f'{c["language"]} · {c.get("name") or c["card_id"]} · {c["field"]}: catalog '
                              f'{_short(c.get("current"))}, YGOPRODeck {_short(c.get("ygoprodeck"))}, Yugipedia '
                              f'{_short(c.get("yugipedia"))}')
            _detail('Local edits Yugipedia disagrees with (kept; forget them in the DB Editor)',
                    report.get("local_disagree_items"),
                    lambda c: f'{c["language"]} · {c["name"]} · {c["field"]}: local {_short(c.get("local"))}, '
                              f'Yugipedia {_short(c.get("yugipedia"))}')
            _detail('Not importable: unknown rarity', report.get("not_importable_items"),
                    lambda c: f'{c["language"]} · {c["name"]} · {c["set_code"]}: rarity {c["rarity"]!r}')
            _detail('Unreleased cards (skipped)', report.get("unreleased_items"),
                    lambda c: f'{c["language"]} · {c["name"]} ({c["card_id"]}): {c["reason"]}')

        def pick(category: Optional[str]) -> None:
            state["category"] = category
            report_view.refresh()

        async def apply_ids(ids: List[str], safe_only: bool = False) -> None:
            if not ids:
                ui.notify('Nothing selected.', type='warning')
                return
            try:
                result = await job.apply(ids=ids, safe_only=safe_only)
            except Exception as error:
                ui.notify(f'Apply failed: {error}', type='negative')
                return
            state["report"] = await io_bound(job.report)
            ui.notify(f'Applied: {result["fields"]} field(s), {result["cards"]} card(s), {result["printings"]} '
                      f'printing(s). "Undo last apply" reverts it.', type='positive')
            report_view.refresh()

        async def undo_last() -> None:
            try:
                result = await job.undo()
            except Exception as error:
                ui.notify(f'Undo failed: {error}', type='negative')
                return
            kept = f' ({len(result["kept"])} card(s) changed since then were left alone)' if result["kept"] else ''
            ui.notify(f'Undone: {result["reverted"]} card(s) restored{kept}. Run a check to list them again.',
                      type='positive')
            report_view.refresh()

        report_view()

        async def check() -> None:
            if job.running:
                ui.notify('A check is already running.', type='warning')
                return
            check_button.set_enabled(False)
            status.set_text('Fetching Yugipedia and YGOPRODeck (cached) and comparing…')
            try:
                state["report"] = await job.check(refresh=bool(refresh_box.value))
                ui.notify('Check finished.', type='positive')
            except Exception as error:  # network errors are reported; nothing changed
                ui.notify(f'Check failed: {error}', type='negative')
            finally:
                status.set_text('')
                check_button.set_enabled(True)
                report_view.refresh()

        check_button.on_click(check)

        if raw_refresh is not None:
            with ui.expansion('Advanced: raw refresh (not reviewed)', icon='warning').classes('w-full q-mt-md'):
                ui.label(
                    'Replaces the catalog with YGOPRODeck\'s download without review: names, stats and texts '
                    'are taken as they are (local edits are re-applied). Prefer the check above.'
                ).classes('text-caption text-warning')
                with ui.dialog() as confirm, ui.card():
                    ui.label('Raw refresh without review? Upstream names, stats and texts overwrite the catalog.')

                    async def go() -> None:
                        confirm.close()
                        await raw_refresh()

                    with ui.row().classes('justify-end w-full'):
                        ui.button('Cancel', on_click=confirm.close).props('flat')
                        ui.button('Raw refresh', on_click=go).props('color=negative')
                ui.button('Raw refresh this language', icon='cloud_download', on_click=confirm.open).props(
                    'outline color=negative')


def _detail(title: str, rows: Optional[List[Dict[str, Any]]], fmt) -> None:
    if not rows:
        return
    with ui.expansion(f'{title} ({len(rows)})').classes('w-full'):
        for row in rows[:100]:
            ui.label(fmt(row)).classes('text-caption')
        if len(rows) > 100:
            ui.label('… more in GET /api/v1/db/update/items').classes('text-caption text-grey-5')


def _duplicates_block() -> None:
    """#641: passcodes listed twice must be merged before the update can change them."""
    from src.services.ygo_api import ygo_service

    @ui.refreshable
    def block() -> None:
        dups = {lang: ids for lang, ids in ygo_service.duplicate_passcodes.items() if ids}
        if not dups:
            return
        with ui.column().classes('w-full q-pa-sm rounded-borders bg-orange-10 q-mb-md'):
            ui.label('Duplicate passcodes: ' + ', '.join(f'{lang} {len(ids)}' for lang, ids in dups.items())
                     + '. These cards are skipped by the update and cannot be edited until they are merged into one '
                     'card each (every printing and artwork kept, your local edits still apply; undoable).'
                     ).classes('text-body2 text-white')
            with ui.row().classes('gap-2'):
                for lang in dups:
                    ui.button(f'Merge duplicates ({lang})', icon='merge', on_click=lambda l=lang: merge(l)).props(
                        'dense unelevated color=white text-color=black')

    async def merge(language: str) -> None:
        try:
            result = await ygo_service.merge_duplicate_passcodes(language)
        except Exception as error:
            ui.notify(f'Merge failed: {error}', type='negative')
            return
        ui.notify(f'Merged {result["merged"]} passcode(s). Undo: POST /api/v1/db/duplicates/undo.', type='positive')
        block.refresh()

    block()
