"""Settings card for the card image sync (#621); replaces the old "Download all images" buttons."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from nicegui import ui

from src.services import image_sync

DETAIL_ROWS = 50


def _count_rows(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    images, printings = report["images"], report["printings"]
    return [
        {"what": "YGOPRODeck", "images": images["by_source"]["ygoprodeck"], "printings": printings["by_source"]["ygoprodeck"]},
        {"what": "YGOResources (Konami art version)", "images": images["by_source"]["ygoresources"],
         "printings": printings["by_source"]["ygoresources"]},
        {"what": "Yugipedia", "images": images["by_source"]["yugipedia"], "printings": printings["by_source"]["yugipedia"]},
        {"what": "Ambiguous", "images": images["ambiguous"], "printings": printings["ambiguous"]},
        {"what": "Not looked up yet", "images": images["pending"], "printings": printings["pending"]},
        {"what": "Wrong art (Konami lists another)", "images": "", "printings": printings.get("art_mismatch", 0)},
        {"what": "Art not verifiable (alternate id)", "images": "", "printings": printings.get("unverified", 0)},
        {"what": "No Konami row (rarity/set code)", "images": "", "printings": printings.get("unmatched", 0)},
        {"what": "Would replace (sync's own older file)", "images": images.get("replace", 0), "printings": ""},
        {"what": "Local only", "images": images["local_only"] + images["local_only_unreferenced"],
         "printings": printings["local_only"]},
        {"what": "Missing", "images": images["missing"], "printings": printings["missing"]},
    ]


def _detail_list(title: str, items: List[Dict[str, Any]], icon: str) -> None:
    if not items:
        return
    with ui.expansion(f'{title} ({len(items)}{"+" if len(items) >= image_sync.MAX_LIST else ""})', icon=icon).classes('w-full'):
        for item in items[:DETAIL_ROWS]:
            printing = (item.get("printings") or [{}])[0]
            name = item.get("name") or ", ".join(item.get("files") or [])
            where = f' · {printing.get("set_code")} {printing.get("rarity")}' if printing.get("set_code") else ''
            ui.label(f'{item.get("image_id", "")} {name}{where}').classes('text-body2')
            detail = item.get("reason") or ''
            if item.get("candidates"):
                detail += ': ' + ', '.join(item["candidates"][:4])
            if detail:
                ui.label(detail).classes('text-caption text-grey-5 q-mb-xs')
        if len(items) > DETAIL_ROWS:
            ui.label(f'… and more: see GET /api/v1/images/sync for the full report').classes('text-caption')


def image_sync_card() -> None:
    with ui.card().classes('w-full q-pa-lg q-mt-md'):
        ui.label('Card images').classes('text-h6')
        ui.label(
            'Finds the right image for every printing: YGOPRODeck by image id (alternate artworks included); '
            'for printing-specific art versions the art from the official Konami card database with its picture '
            'from YGOResources, else Yugipedia. Only missing or broken files are downloaded; existing images are '
            'never deleted or replaced. Start with a check (dry run). The Konami database is asked slowly '
            '(one card every few seconds) and remembered, so the first check can take a while.'
        ).classes('text-caption text-grey-5 q-mb-md')

        state: Dict[str, Any] = {"report": image_sync.sync_job.last_report}

        with ui.row().classes('w-full items-center gap-3'):
            high_res = ui.checkbox('Also large images (detail view)', value=True)
            check_button = ui.button('Check images (dry run)', icon='fact_check')
            sync_button = ui.button('Download missing images', icon='download').props('color=secondary')
            cancel_button = ui.button('Stop', icon='stop').props('flat color=negative')
            cancel_button.set_visibility(False)
        status = ui.label('').classes('text-caption').props('role=status aria-live=polite')

        @ui.refreshable
        def report_view() -> None:
            report: Optional[Dict[str, Any]] = state["report"]
            if not report:
                ui.label('No report yet.').classes('text-caption text-grey-5')
                return
            images, download = report["images"], report["download"]
            kind = 'Dry run' if report.get("dry_run") else 'Sync'
            ui.label(
                f'{kind}: {report["catalog"]["image_ids"]} image ids, {report["catalog"]["printings"]} printings '
                f'({", ".join(report["catalog"]["languages"])}). {images["present_files"]} files present, '
                f'{images["files_to_fetch"]} to fetch.'
            ).classes('text-body2 q-mt-sm')
            if not report.get("dry_run"):
                ui.label(
                    f'Downloaded {download["downloaded"]} (YGOPRODeck {download["by_source"]["ygoprodeck"]}, '
                    f'YGOResources {download["by_source"]["ygoresources"]}, '
                    f'Yugipedia {download["by_source"]["yugipedia"]}), failed {download["failed"]}'
                    + (' — stopped early' if download.get("stopped_early") else '')
                ).classes('text-body2')
            columns = [
                {"name": "what", "label": "Source", "field": "what", "align": "left"},
                {"name": "images", "label": "Image ids", "field": "images"},
                {"name": "printings", "label": "Printings", "field": "printings"},
            ]
            ui.table(columns=columns, rows=_count_rows(report), row_key="what").props('dense flat').classes('q-my-sm')
            reasons = report["printings"].get("missing_reasons") or {}
            for reason, count in reasons.items():
                ui.label(f'Missing printings: {count} — {reason}').classes('text-caption text-grey-5')
            _detail_list('Missing', report.get("missing") or [], 'help_outline')
            _detail_list('Ambiguous (several possible artworks)', report.get("ambiguous") or [], 'call_split')
            _detail_list('Not looked up yet (run the check again)', report.get("pending") or [], 'schedule')
            _detail_list('Printings showing the wrong art', [
                {**m, "printings": [m]} for m in report.get("printings_art_mismatch") or []], 'report')
            _detail_list('Printings without a Konami row', [
                {**m, "printings": [m], "reason": "Konami rarities: " + ", ".join(m.get("konami_rarities") or ["none"])}
                for m in report.get("printings_unmatched") or []], 'help')
            _detail_list('Local only (kept, no source)', report.get("local_only") or [], 'folder')
            _detail_list('Failed downloads', [{"name": f["file"], "reason": f["error"]} for f in report.get("failed") or []], 'error')
            if report.get("konami_blocked"):
                ui.label(f'Konami card database: {report["konami_blocked"]}; try again later.').classes(
                    'text-caption text-warning')
            ui.label('Images: YGOPRODeck, YGOResources, Yugipedia; art versions: Konami card database. '
                     'Card artwork © Konami.').classes('text-caption text-grey-6 q-mt-sm')

        report_view()

        def set_running(running: bool) -> None:
            check_button.set_enabled(not running)
            sync_button.set_enabled(not running)
            cancel_button.set_visibility(running)

        async def run(dry_run: bool) -> None:
            if image_sync.sync_job.running:
                ui.notify('An image sync is already running.', type='warning')
                return
            set_running(True)
            status.set_text('Checking the catalog…' if dry_run else 'Downloading…')

            def progress(info: Dict[str, Any]) -> None:
                status.set_text(f'{info.get("done")} / {info.get("total")} files · {info.get("file")}')

            try:
                state["report"] = await image_sync.sync_job.run(
                    image_sync.SyncOptions(dry_run=dry_run, high_res=bool(high_res.value)), progress=progress)
                status.set_text('')
                ui.notify('Image check finished.' if dry_run else 'Image sync finished.', type='positive')
            except Exception as error:  # network errors are reported, nothing is deleted
                status.set_text('')
                ui.notify(f'Image sync failed: {error}', type='negative')
            finally:
                set_running(False)
                report_view.refresh()

        def stop() -> None:
            if image_sync.sync_job.cancel():
                status.set_text('Stopping after the current file…')

        check_button.on_click(lambda: run(True))
        sync_button.on_click(lambda: run(False))
        cancel_button.on_click(stop)
