"""History page: browse and filter the append-only audit log."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from nicegui import run, ui

from src.core.audit import SOURCES, _normalize_bound, audit
from src.ui.theme import page_header

# Suggestions only: the select also accepts any other entity type.
ENTITY_TYPES = [
    "collection", "storage", "deck", "deck_folder", "card", "catalog", "catalog_set", "catalog_overlay",
    "price", "banlist", "settings", "api_key", "backup", "purchase",
]
ACTIONS = ["create", "update", "delete", "rename", "move", "import", "undo", "bulk_update"]
PAGE_SIZE = 50
FILTER_KEYS = ("entity_type", "entity_id", "actor", "source", "action", "since", "until", "q")


def build_query(filters: Mapping[str, Any], offset: int = 0, limit: int = PAGE_SIZE) -> Dict[str, Any]:
    """Map page filter values onto ``audit.query`` keyword arguments (blank → unset)."""
    def clean(key: str) -> Optional[str]:
        value = filters.get(key)
        if value is None:
            return None
        value = str(value).strip()
        return value or None

    return {
        "entity_type": clean("entity_type"),
        "entity_id": clean("entity_id"),
        "actor": clean("actor"),
        "source": clean("source"),
        "action": clean("action"),
        "since": clean("since"),
        "until": clean("until"),
        "text": clean("q"),
        "limit": limit,
        "offset": max(0, offset),
    }


def validate_initial_filters(initial: Optional[Mapping[str, Any]]) -> Tuple[Dict[str, Any], List[str]]:
    """Keep the URL filters that are valid; describe the ones that were dropped."""
    filters: Dict[str, Any] = {key: (initial or {}).get(key) for key in FILTER_KEYS}
    problems: List[str] = []
    source = filters.get("source")
    if source and source not in SOURCES:
        problems.append(f"unknown source '{source}'")
        filters["source"] = None
    for key, end in (("since", False), ("until", True)):
        value = filters.get(key)
        if value:
            try:
                _normalize_bound(str(value), end=end)
            except ValueError:
                problems.append(f"invalid date '{value}' for {key}")
                filters[key] = None
    return filters, problems


def format_timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return str(value)
    return parsed.strftime("%Y-%m-%d %H:%M:%S UTC")


def _actor_label(entry: Mapping[str, Any]) -> str:
    actor = entry.get("actor") or {}
    label = str(actor.get("name") or "unknown")
    if actor.get("kind") == "api_key":
        label += " (API key)"
    return label


def render_entry(entry: Dict[str, Any], on_related: Callable[[str], Any]) -> None:
    """One collapsed history entry; its details are built when first opened."""
    title = (
        f"{format_timestamp(entry.get('timestamp', ''))} · {entry.get('action')} · "
        f"{entry.get('entity_type')} {entry.get('entity_id')}"
    )
    with ui.expansion().classes("w-full oy-card").props(
        f'dense data-testid="history-entry" data-entry-id="{entry.get("id")}"'
    ) as expansion:
        with expansion.add_slot("header"):
            with ui.column().classes("gap-0 w-full"):
                ui.label(title).classes("text-sm font-medium")
                with ui.row().classes("gap-2 items-center"):
                    ui.badge(entry.get("source") or "?", color="grey-8").props('data-testid="history-source"')
                    if entry.get("via") and entry.get("via") != entry.get("source"):
                        ui.label(f"via {entry['via']}").classes("text-xs oy-text-muted")
                    ui.label(_actor_label(entry)).classes("text-xs oy-text-muted")
                    if entry.get("operation"):
                        ui.label(entry["operation"]).classes("text-xs oy-text-muted")
                if entry.get("summary"):
                    ui.label(entry["summary"]).classes("text-xs")
        # The before/after blocks are built on first open: highlighted JSON is
        # hundreds of DOM nodes per entry, and most entries are never opened.
        body = ui.column().classes("w-full gap-2")
        expansion.on_value_change(lambda e, entry=entry, body=body: fill_entry_details(entry, body, on_related) if e.value else None)

def fill_entry_details(entry: Dict[str, Any], body: Any, on_related: Callable[[str], Any]) -> None:
    if body.default_slot.children:
        return
    with body:
        details = {
            k: entry.get(k)
            for k in ("id", "correlation_id", "reason", "metadata")
            if entry.get(k) is not None
        }
        if details:
            ui.code(json.dumps(details, indent=2, ensure_ascii=False), language="json").classes("w-full")
        # One column on phones, before | after side by side from md up.
        with ui.element("div").classes("grid grid-cols-1 md:grid-cols-2 w-full gap-2"):
            with ui.column().classes("gap-1 min-w-0"):
                ui.label("Before").classes("oy-navlabel")
                ui.code(json.dumps(entry.get("before"), indent=2, ensure_ascii=False), language="json").classes(
                    "w-full max-h-80 overflow-auto"
                )
            with ui.column().classes("gap-1 min-w-0"):
                ui.label("After").classes("oy-navlabel")
                ui.code(json.dumps(entry.get("after"), indent=2, ensure_ascii=False), language="json").classes(
                    "w-full max-h-80 overflow-auto"
                )
        if (entry.get("metadata") or {}).get("blob"):
            ui.link("Full change (JSON)", f"/api/v1/history/{entry.get('id')}/full", new_tab=True).props(
                'data-testid="history-full-diff"'
            )
        if entry.get("correlation_id"):
            ui.button(
                "Show related changes",
                on_click=lambda cid=entry["correlation_id"]: on_related(cid),
            ).props("flat dense no-caps")


def history_page(initial_filters: Optional[Mapping[str, Any]] = None) -> None:
    page_header(
        "History",
        "Every change to collections, decks, storage, the card database, prices and settings. "
        "Entries are never edited or deleted; an undo is recorded as a new entry.",
    ).classes("q-mb-md")

    filters, problems = validate_initial_filters(initial_filters)
    state = {"offset": 0}
    if problems:
        with ui.card().classes("w-full q-pa-sm q-mb-sm bg-amber-10").props('data-testid="history-url-warning"'):
            ui.label("Ignored filters from the address: " + "; ".join(problems) + ".").classes("text-sm")
    health_banner = ui.column().classes("w-full gap-0")
    storage_label = ui.label("").classes("oy-sub text-xs").props('data-testid="history-storage"')

    with ui.card().classes("w-full q-pa-md"):
        with ui.row().classes("w-full items-end gap-3 flex-wrap"):
            ui.select(ENTITY_TYPES, label="Entity type", clearable=True, new_value_mode="add-unique").props(
                'outlined dense data-testid="history-filter-entity-type"'
            ).classes("min-w-[150px]").bind_value(filters, "entity_type")
            ui.input("Entity id (prefix)").props(
                'outlined dense clearable data-testid="history-filter-entity-id"'
            ).classes("min-w-[180px]").bind_value(filters, "entity_id")
            ui.input("Actor").props('outlined dense clearable data-testid="history-filter-actor"').classes(
                "min-w-[130px]"
            ).bind_value(filters, "actor")
            ui.select(list(SOURCES), label="Source", clearable=True).props(
                'outlined dense data-testid="history-filter-source"'
            ).classes("min-w-[120px]").bind_value(filters, "source")
            ui.select(ACTIONS, label="Action", clearable=True, new_value_mode="add-unique").props(
                'outlined dense data-testid="history-filter-action"'
            ).classes("min-w-[130px]").bind_value(filters, "action")
            ui.input("From").props(
                'outlined dense clearable type=date stack-label data-testid="history-filter-since"'
            ).classes("min-w-[150px]").bind_value(filters, "since")
            ui.input("To").props(
                'outlined dense clearable type=date stack-label data-testid="history-filter-until"'
            ).classes("min-w-[150px]").bind_value(filters, "until")
            search = ui.input("Search text").props(
                'outlined dense clearable data-testid="history-filter-text"'
            ).classes("min-w-[200px] grow").bind_value(filters, "q")
            search.on("keydown.enter", lambda: apply_filters())
            ui.button("Apply", icon="filter_alt", on_click=lambda: apply_filters()).props(
                'unelevated data-testid="history-apply"'
            )
            ui.button("Reset", icon="restart_alt", on_click=lambda: reset_filters()).props(
                'flat color=grey-4 data-testid="history-reset"'
            )

    status = ui.label("").classes("oy-sub q-mt-md").props('data-testid="history-status"')
    results = ui.column().classes("w-full gap-2 q-mt-sm")
    with ui.row().classes("w-full items-center justify-end gap-2 q-mt-sm"):
        prev_button = ui.button("Newer", icon="chevron_left", on_click=lambda: change_page(-1)).props(
            'flat color=grey-4 data-testid="history-prev"'
        )
        next_button = ui.button("Older", icon="chevron_right", on_click=lambda: change_page(1)).props(
            'flat color=grey-4 data-testid="history-next"'
        )

    async def load() -> None:
        try:
            page = await run.io_bound(audit.query, **build_query(filters, state["offset"]))
        except ValueError as exc:
            ui.notify(f"Invalid filter: {exc}", type="negative")
            return
        if page is None:  # app shutting down
            return
        render(page)
        render_health(await run.io_bound(audit.status))

    def render_health(health: Optional[Dict[str, Any]]) -> None:
        health_banner.clear()
        usage = (health or {}).get("storage") or {}
        if usage:
            storage_label.set_text(
                f"History storage: {_format_bytes(usage.get('total_bytes', 0))} "
                f"(log {_format_bytes(usage.get('log_bytes', 0))}, "
                f"{usage.get('blob_files', 0)} full-change files {_format_bytes(usage.get('blob_bytes', 0))})"
            )
        if not health or health.get("healthy"):
            return
        with health_banner:
            with ui.card().classes("w-full q-pa-sm bg-red-10").props('data-testid="history-health-warning"'):
                ui.label(
                    f"{health['pending']} history entries could not be written yet and are waiting to be "
                    f"retried (last error: {health.get('last_error') or 'unknown'}). "
                    "Your changes were saved; the entries will appear once writing works again."
                ).classes("text-sm")

    def render(page: Dict[str, Any]) -> None:
        results.clear()
        total = page["total"]
        start = page["offset"] + 1 if page["items"] else 0
        end = page["offset"] + len(page["items"])
        if not page["items"]:
            status.set_text("No history entries match these filters.")
        elif total is None:
            status.set_text(f"{start}–{end} of many entries")
        else:
            status.set_text(f"{start}–{end} of {total} entries")
        prev_button.set_enabled(page["offset"] > 0)
        next_button.set_enabled(page["has_more"])
        with results:
            for entry in page["items"]:
                render_entry(entry, show_related)

    async def show_related(correlation_id: str) -> None:
        for key in FILTER_KEYS:
            filters[key] = None
        filters["q"] = correlation_id
        await apply_filters()

    async def apply_filters() -> None:
        state["offset"] = 0
        await load()

    async def reset_filters() -> None:
        for key in FILTER_KEYS:
            filters[key] = None
        await apply_filters()

    async def change_page(direction: int) -> None:
        state["offset"] = max(0, state["offset"] + direction * PAGE_SIZE)
        await load()

    ui.timer(0.05, load, once=True)


def _format_bytes(size: Any) -> str:
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"
