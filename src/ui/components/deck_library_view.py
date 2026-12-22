"""Deck Library & Nested Folder Explorer UI component (Item #15 / #563).

Provides:
- Pure-Python ``DeckLibraryController`` and XSS-safe formatting helpers for fast,
  deterministic unit testing without NiceGUI runtime overhead.
- ``DeckLibraryView`` NiceGUI component rendering a collapsible nested folder tree,
  visual deck cards grid, compact list view, bulk selection bar, and non-blocking
  ``run.io_bound`` mutations powered by ``DeckLibraryService``.
"""

from __future__ import annotations

import html
import logging
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set, Tuple

from nicegui import run, ui

from src.core.persistence import MAX_DECK_FOLDER_DEPTH, persistence
from src.services.deck_library import (
    DeckLibraryService,
    DeckSummary,
    FolderNode,
    deck_library_service as default_deck_library_service,
)
from src.services.image_manager import image_manager

logger = logging.getLogger(__name__)

HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

FOLDER_COLOR_PALETTE: List[Tuple[str, str]] = [
    ("#cba6f7", "Amethyst"),
    ("#89b4fa", "Sapphire"),
    ("#6fcf7c", "Emerald"),
    ("#e8b34d", "Gold"),
    ("#f38ba8", "Crimson"),
    ("#74c7ec", "Cyan"),
    ("#f9e2af", "Sun"),
    ("#fab387", "Amber"),
]

LIBRARY_SORT_OPTIONS: Dict[str, str] = {
    "favorites_updated": "Favorites & Recent",
    "name_asc": "Name (A–Z)",
    "updated": "Recently Updated",
    "ownership": "Most Owned %",
    "main_size": "Main Deck Size",
}


def escape_text(value: Any) -> str:
    """Escape arbitrary user-provided text for safe HTML interpolation."""
    return html.escape(str(value if value is not None else ""), quote=True)


def sanitize_folder_color(color: Optional[str]) -> str:
    """Allow only strict #RGB or #RRGGBB hex colors to prevent CSS injection."""
    raw = str(color or "").strip()
    if HEX_COLOR_RE.match(raw):
        return raw.lower()
    return ""


def format_relative_time(timestamp: float, now: Optional[float] = None) -> str:
    """Return a concise human-readable relative timestamp."""
    if not timestamp or timestamp <= 0:
        return "—"
    current = time.time() if now is None else now
    delta = max(0.0, current - float(timestamp))
    if delta < 60:
        return "Just now"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    days = int(delta // 86400)
    if days < 30:
        return f"{days}d ago"
    months = days // 30
    if months < 12:
        return f"{months}mo ago"
    return f"{days // 365}y ago"


def flatten_folder_tree(
    nodes: Sequence[FolderNode],
    include_main: bool = True,
) -> List[FolderNode]:
    """Flatten a hierarchical folder tree in depth-first order."""
    result: List[FolderNode] = []

    def _visit(node: FolderNode) -> None:
        if node.path != "main" or include_main:
            result.append(node)
        for child in node.children:
            _visit(child)

    for root in nodes:
        _visit(root)
    return result


def build_folder_color_map(nodes: Sequence[FolderNode]) -> Dict[str, str]:
    """Build a mapping of folder path -> validated hex color."""
    colors: Dict[str, str] = {}
    for node in flatten_folder_tree(nodes, include_main=True):
        safe = sanitize_folder_color(node.color)
        if safe:
            colors[node.path] = safe
    return colors


def parse_deck_key(key: str) -> Tuple[str, str]:
    """Split a deck summary key ``'<folder>/<filename>'`` into ``(folder, filename)``."""
    raw = str(key or "").strip()
    if "/" not in raw:
        return "main", raw
    folder, filename = raw.rsplit("/", 1)
    return folder or "main", filename


def deck_monogram(name: str) -> str:
    """Return up to 2 uppercase initials for an uncached deck cover banner."""
    cleaned = re.sub(r"[^A-Za-z0-9\s]", " ", str(name or "")).strip()
    parts = [p for p in cleaned.split() if p]
    if not parts:
        return "DK"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


class DeckLibraryController:
    """Pure-Python state & mutation controller for the Deck Library view."""

    def __init__(self, service: Optional[DeckLibraryService] = None):
        self.service: DeckLibraryService = service or default_deck_library_service
        self.active_scope: str = "all"  # 'all' | 'favorites' | 'main' | '<folder_path>'
        self.include_subfolders: bool = True
        self.search_query: str = ""
        self.active_tag: Optional[str] = None
        self.sort_by: str = "favorites_updated"
        self.view_mode: str = "grid"  # 'grid' | 'list'
        self.sidebar_open: bool = True
        self.expanded_folders: Set[str] = set()
        self._expanded_initialized: bool = False
        self.selected_keys: Set[str] = set()

        self.folder_tree: List[FolderNode] = []
        self.decks: List[DeckSummary] = []
        self.total_decks_count: int = 0
        self.favorites_count: int = 0
        self.main_count: int = 0
        self.folder_color_map: Dict[str, str] = {}
        self.details_problem: Optional[str] = None

    def active_target_folder(self) -> str:
        """Return the concrete folder path where new/imported decks should land."""
        if self.active_scope in ("all", "favorites", ""):
            return "main"
        return self.active_scope

    def set_scope(self, scope: str) -> None:
        self.active_scope = str(scope or "all").strip() or "all"
        if self.active_scope not in ("all", "favorites", "main"):
            parts = self.active_scope.split("/")
            for idx in range(len(parts)):
                self.expanded_folders.add("/".join(parts[: idx + 1]))

    def set_search(self, query: str) -> None:
        self.search_query = str(query or "")

    def set_tag_filter(self, tag: Optional[str]) -> None:
        cleaned = str(tag or "").strip()
        self.active_tag = cleaned if cleaned else None

    def set_sort(self, sort_by: str) -> None:
        if sort_by in LIBRARY_SORT_OPTIONS:
            self.sort_by = sort_by

    def set_view_mode(self, mode: str) -> None:
        if mode in ("grid", "list"):
            self.view_mode = mode

    def set_include_subfolders(self, include: bool) -> None:
        self.include_subfolders = bool(include)

    def toggle_folder_expanded(self, path: str) -> bool:
        if path in self.expanded_folders:
            self.expanded_folders.remove(path)
            return False
        self.expanded_folders.add(path)
        return True

    def toggle_select(self, key: str, selected: Optional[bool] = None) -> bool:
        if selected is None:
            if key in self.selected_keys:
                self.selected_keys.remove(key)
                return False
            self.selected_keys.add(key)
            return True
        if selected:
            self.selected_keys.add(key)
            return True
        self.selected_keys.discard(key)
        return False

    def select_all_visible(self) -> int:
        for d in self.decks:
            self.selected_keys.add(d.key)
        return len(self.selected_keys)

    def clear_selection(self) -> None:
        self.selected_keys.clear()

    def selected_items(self) -> List[Tuple[str, str]]:
        return [parse_deck_key(k) for k in sorted(self.selected_keys)]

    def refresh(
        self,
        owned_map: Optional[Dict[int, int]] = None,
        alt_art_map: Optional[Dict[int, int]] = None,
    ) -> List[DeckSummary]:
        """Synchronously refresh folder tree, summary counts, and filtered deck list."""
        tree = self.service.get_folder_tree()
        self.folder_tree = tree
        self.folder_color_map = build_folder_color_map(tree)

        flat_folders = flatten_folder_tree(tree, include_main=True)
        valid_folder_paths = {n.path for n in flat_folders}

        if not self._expanded_initialized:
            for node in tree:
                if node.path != "main" and node.children:
                    self.expanded_folders.add(node.path)
            self._expanded_initialized = True

        # If active folder was deleted externally, fall back cleanly to 'all'
        if self.active_scope not in ("all", "favorites", "main") and self.active_scope not in valid_folder_paths:
            self.active_scope = "all"

        # Compute global smart-view counts in one indexed pass
        all_entries = self.service.list_deck_entries(
            folder=None,
            include_subfolders=True,
            favorites_only=False,
            search_query="",
            tag=None,
            sort_by="favorites_updated",
            owned_map=owned_map,
            alt_art_map=alt_art_map,
        )
        self.total_decks_count = len(all_entries)
        self.favorites_count = sum(1 for e in all_entries if e.favorite)
        self.main_count = sum(1 for e in all_entries if e.folder == "main")

        # Determine folder/favorites filter for the current view
        folder_arg: Optional[str] = None
        fav_only = False
        if self.active_scope == "favorites":
            fav_only = True
        elif self.active_scope != "all":
            folder_arg = self.active_scope

        service_sort = "size" if self.sort_by == "main_size" else self.sort_by
        filtered = self.service.list_deck_entries(
            folder=folder_arg,
            include_subfolders=self.include_subfolders,
            favorites_only=fav_only,
            search_query=self.search_query,
            tag=self.active_tag,
            sort_by=service_sort,
            owned_map=owned_map,
            alt_art_map=alt_art_map,
        )
        if self.sort_by == "main_size":
            filtered.sort(key=lambda e: (-e.main_count, -e.total_count, e.display_name.lower()))

        self.decks = filtered
        self.details_problem = self.service.details_problem()

        # Prune any selected keys that no longer exist on disk
        live_all_keys = {e.key for e in all_entries}
        self.selected_keys.intersection_update(live_all_keys)
        return self.decks

    # ------------------------------------------------------------------
    # Folder & Deck Mutations
    # ------------------------------------------------------------------

    def create_folder(
        self,
        name: str,
        parent_folder: Optional[str] = None,
        color: str = "",
        description: str = "",
    ) -> str:
        leaf = str(name or "").strip().strip("/")
        if not leaf:
            raise ValueError("Folder name cannot be empty.")
        parent = str(parent_folder or "").strip().strip("/")
        if parent and parent.lower() != "main":
            full_path = f"{parent}/{leaf}"
        else:
            full_path = leaf
        safe_color = sanitize_folder_color(color)
        created = self.service.create_folder(full_path, color=safe_color, description=description)
        if parent and parent.lower() != "main":
            self.expanded_folders.add(parent)
        self.set_scope(created)
        return created

    def rename_folder(self, old_path: str, new_name_or_path: str) -> str:
        clean_old = self.service.persistence.normalize_deck_group(old_path)
        raw_new = str(new_name_or_path or "").strip().strip("/")
        if not raw_new:
            raise ValueError("New folder name cannot be empty.")
        if "/" in raw_new:
            target_path = raw_new
        elif "/" in clean_old:
            parent = clean_old.rsplit("/", 1)[0]
            target_path = f"{parent}/{raw_new}"
        else:
            target_path = raw_new

        renamed = self.service.rename_folder(clean_old, target_path)
        if self.active_scope == clean_old:
            self.active_scope = renamed
        elif self.active_scope.startswith(clean_old + "/"):
            self.active_scope = renamed + self.active_scope[len(clean_old):]
        # Remap expanded folders
        updated_expanded: Set[str] = set()
        for p in self.expanded_folders:
            if p == clean_old:
                updated_expanded.add(renamed)
            elif p.startswith(clean_old + "/"):
                updated_expanded.add(renamed + p[len(clean_old):])
            else:
                updated_expanded.add(p)
        self.expanded_folders = updated_expanded
        return renamed

    def recolor_folder(self, path: str, color: str) -> Dict[str, str]:
        safe_color = sanitize_folder_color(color)
        return self.service.set_folder_style(path, color=safe_color)

    def delete_folder(self, path: str, mode: str = "move_to_main",
                      errors: Optional[List[Dict[str, str]]] = None) -> List[Tuple[str, str, str]]:
        clean_path = self.service.persistence.normalize_deck_group(path)
        moved = self.service.delete_folder(clean_path, mode=mode, errors=errors)
        if self.active_scope == clean_path or self.active_scope.startswith(clean_path + "/"):
            self.active_scope = "main" if mode == "move_to_main" else "all"
        self.expanded_folders = {
            p for p in self.expanded_folders if p != clean_path and not p.startswith(clean_path + "/")
        }
        return moved

    def toggle_favorite(self, folder: str, filename: str) -> bool:
        return self.service.toggle_favorite(filename, folder=folder)

    def duplicate_deck(
        self,
        folder: str,
        filename: str,
        new_name: Optional[str] = None,
        target_folder: Optional[str] = None,
    ) -> str:
        return self.service.duplicate_deck(
            filename,
            new_filename=new_name,
            folder=folder,
            target_folder=target_folder,
        )

    def rename_deck(self, folder: str, old_filename: str, new_name: str) -> str:
        return self.service.rename_deck(old_filename, new_name, folder=folder)

    def move_deck(self, source_folder: str, filename: str, destination_folder: str) -> None:
        self.service.move_deck(filename, source_folder, destination_folder)

    def bulk_move_selected(self, destination_folder: str) -> Dict[str, Any]:
        items = self.selected_items()
        if not items:
            return {"moved": [], "errors": []}
        result = self.service.bulk_move_decks(items, destination_folder)
        if result["moved"]:
            self.clear_selection()
        return result

    def bulk_delete_selected(self) -> Dict[str, Any]:
        items = self.selected_items()
        if not items:
            return {"deleted": [], "errors": []}
        result = self.service.bulk_delete_decks(items)
        if result["deleted"]:
            self.clear_selection()
        return result

    def update_deck_metadata(
        self,
        folder: str,
        filename: str,
        tags: Sequence[str],
        cover_card_id: Optional[int],
        notes: str,
        format_label: Optional[str] = None,
    ) -> None:
        self.service.set_tags(filename, tags, folder=folder)
        self.service.set_cover_card(filename, cover_card_id, folder=folder)
        self.service.set_notes(filename, notes, folder=folder, format_label=format_label)


class DeckLibraryView:
    """NiceGUI Deck Library & Folder Explorer mounted inside `/decks`."""

    def __init__(
        self,
        controller: Optional[DeckLibraryController] = None,
        on_open_deck: Optional[Callable[[str, str], Awaitable[None]]] = None,
        on_create_deck_in_folder: Optional[Callable[[str], Any]] = None,
        on_import_ydk_in_folder: Optional[Callable[[str], Any]] = None,
        on_playtest_deck: Optional[Callable[[str, str], Any]] = None,
        on_before_deck_mutation: Optional[Callable[..., Awaitable[None]]] = None,
        on_deck_mutated: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None,
        get_owned_map: Optional[Callable[[], Optional[Dict[int, int]]]] = None,
        get_alt_art_map: Optional[Callable[[], Dict[int, int]]] = None,
        get_api_card_map: Optional[Callable[[], Dict[int, Any]]] = None,
    ):
        self.controller = controller or DeckLibraryController(default_deck_library_service)
        self.on_open_deck = on_open_deck
        self.on_create_deck_in_folder = on_create_deck_in_folder
        self.on_import_ydk_in_folder = on_import_ydk_in_folder
        self.on_playtest_deck = on_playtest_deck
        self.on_before_deck_mutation = on_before_deck_mutation
        self.on_deck_mutated = on_deck_mutated
        self.get_owned_map = get_owned_map
        self.get_alt_art_map = get_alt_art_map
        self.get_api_card_map = get_api_card_map

        self._mounted = False
        self._workspace_el = None
        self._sidebar_container = None

    def _current_owned_map(self) -> Optional[Dict[int, int]]:
        return self.get_owned_map() if self.get_owned_map else None

    def _current_alt_art_map(self) -> Dict[int, int]:
        return self.get_alt_art_map() if self.get_alt_art_map else {}

    def _current_api_card_map(self) -> Dict[int, Any]:
        return self.get_api_card_map() if self.get_api_card_map else {}

    async def refresh_data(self) -> None:
        """Reload folder tree & deck entries off the event loop and refresh UI."""
        owned_map = self._current_owned_map()
        alt_art_map = self._current_alt_art_map()
        await run.io_bound(self.controller.refresh, owned_map, alt_art_map)
        self.refresh_ui()

    def refresh_ui(self) -> None:
        if not self._mounted:
            return
        self._sync_sidebar_layout()
        self._render_sidebar.refresh()
        self._render_details_problem.refresh()
        self._render_toolbar_chips.refresh()
        self._render_bulk_bar.refresh()
        self._render_deck_list.refresh()

    def _sync_sidebar_layout(self) -> None:
        if self._workspace_el is not None:
            if self.controller.sidebar_open:
                self._workspace_el.classes(remove="oy-dl-sidebar-collapsed")
            else:
                self._workspace_el.classes(add="oy-dl-sidebar-collapsed")
        if self._sidebar_container is not None:
            self._sidebar_container.set_visibility(self.controller.sidebar_open)

    def _toggle_sidebar(self) -> None:
        self.controller.sidebar_open = not self.controller.sidebar_open
        self._sync_sidebar_layout()

    def build(self) -> None:
        """Mount the Deck Library workspace."""
        self._mounted = True
        with ui.column().classes("w-full gap-3 min-w-0"):
            # Top Library Toolbar
            with ui.element("div").classes("oy-dl-toolbar"):
                ui.button(
                    icon="folder_open",
                    on_click=self._toggle_sidebar,
                ).props("flat dense round color=white aria-label='Toggle folders sidebar'").tooltip(
                    "Show / hide folder sidebar"
                )

                async def on_search_change(e):
                    self.controller.set_search(e.value or "")
                    await self.refresh_data()

                ui.input(
                    placeholder="Search decks, folders, tags, notes…",
                    value=self.controller.search_query,
                    on_change=on_search_change,
                ).props("debounce=120 clearable dense outlined dark").classes(
                    "flex-grow min-w-[180px]"
                )

                async def on_sort_change(e):
                    if e.value:
                        self.controller.set_sort(e.value)
                        await self.refresh_data()

                ui.select(
                    LIBRARY_SORT_OPTIONS,
                    value=self.controller.sort_by,
                    label="Sort",
                    on_change=on_sort_change,
                ).props("dense outlined dark options-dense").classes("w-[175px]")

                with ui.row().classes("items-center gap-1"):
                    def set_mode(mode: str) -> None:
                        self.controller.set_view_mode(mode)
                        self._render_deck_list.refresh()
                        self._render_toolbar_chips.refresh()

                    ui.button(
                        icon="grid_view",
                        on_click=lambda: set_mode("grid"),
                    ).props("flat dense round color=white aria-label='Grid view'").tooltip("Grid View")
                    ui.button(
                        icon="view_list",
                        on_click=lambda: set_mode("list"),
                    ).props("flat dense round color=white aria-label='List view'").tooltip("Compact List View")

                def _create_deck() -> None:
                    if self.on_create_deck_in_folder:
                        self.on_create_deck_in_folder(self.controller.active_target_folder())

                def _import_ydk() -> None:
                    if self.on_import_ydk_in_folder:
                        self.on_import_ydk_in_folder(self.controller.active_target_folder())

                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.button(
                        "New Deck",
                        icon="add",
                        on_click=_create_deck,
                    ).props("dense no-caps color=secondary")
                    ui.button(
                        "Import .ydk",
                        icon="upload_file",
                        on_click=_import_ydk,
                    ).props("dense outline no-caps color=white")

            self._render_details_problem()
            self._render_toolbar_chips()
            self._render_bulk_bar()

            # Main 2-column workspace: Collapsible Folder Tree + Deck Cards/List
            self._workspace_el = ui.element("div").classes("oy-dl-workspace")
            with self._workspace_el:
                self._sidebar_container = ui.element("aside").classes("oy-dl-sidebar")
                with self._sidebar_container:
                    self._render_sidebar()

                with ui.column().classes("w-full min-w-0 gap-3"):
                    self._render_deck_list()

            self._sync_sidebar_layout()

    @ui.refreshable
    def _render_details_problem(self) -> None:
        if not self.controller.details_problem:
            return
        with ui.row().classes("w-full items-center gap-2 q-pa-sm rounded-lg bg-red-10 no-wrap").props(
            'data-testid="deck-details-problem" role="alert"'
        ):
            ui.icon("warning")
            ui.label(self.controller.details_problem).classes("text-sm")

    @ui.refreshable
    def _render_toolbar_chips(self) -> None:
        scope = self.controller.active_scope
        is_user_folder = scope not in ("all", "favorites", "main")
        has_tag = bool(self.controller.active_tag)
        if not is_user_folder and not has_tag:
            return

        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 px-1"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                if is_user_folder:
                    color = self.controller.folder_color_map.get(scope, "#cba6f7")
                    with ui.element("div").classes("oy-deck-folder-pill"):
                        ui.element("span").classes("oy-dl-folder-dot").style(f"background: {color};")
                        ui.label(scope).classes("truncate")

                    async def toggle_sub(e):
                        self.controller.set_include_subfolders(bool(e.value))
                        await self.refresh_data()

                    ui.switch(
                        "Include subfolders",
                        value=self.controller.include_subfolders,
                        on_change=toggle_sub,
                    ).props("dense").classes("text-xs text-white")

                if has_tag:
                    async def clear_tag():
                        self.controller.set_tag_filter(None)
                        await self.refresh_data()

                    with ui.row().classes("items-center gap-1 oy-deck-tag-pill"):
                        ui.label(f"Tag: {self.controller.active_tag}")
                        ui.button(icon="close", on_click=clear_tag).props(
                            "flat dense round size=xs color=white aria-label='Clear tag filter'"
                        )

            ui.label(
                f"{len(self.controller.decks)} deck{'s' if len(self.controller.decks) != 1 else ''} · "
                f"{'Grid' if self.controller.view_mode == 'grid' else 'List'} view"
            ).classes("text-xs oy-text-muted")

    @ui.refreshable
    def _render_bulk_bar(self) -> None:
        count = len(self.controller.selected_keys)
        if count <= 0:
            return

        with ui.element("div").classes("oy-dl-bulk-bar"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.icon("check_circle", size="sm").classes("oy-text-accent")
                ui.label(f"{count} selected").classes("text-sm font-bold text-white")
                ui.button(
                    "Select All Visible",
                    on_click=self._handle_select_all_visible,
                ).props("flat dense no-caps size=sm color=white")

            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.button(
                    "Move to Folder",
                    icon="drive_file_move",
                    on_click=self._open_bulk_move_dialog,
                ).props("dense no-caps color=secondary")
                ui.button(
                    "Delete Selected",
                    icon="delete",
                    on_click=self._open_bulk_delete_dialog,
                ).props("dense no-caps color=negative")
                ui.button(
                    "Clear Selection",
                    on_click=self._handle_clear_selection,
                ).props("flat dense no-caps color=white")

    def _handle_select_all_visible(self) -> None:
        self.controller.select_all_visible()
        self._render_bulk_bar.refresh()
        self._render_deck_list.refresh()

    def _handle_clear_selection(self) -> None:
        self.controller.clear_selection()
        self._render_bulk_bar.refresh()
        self._render_deck_list.refresh()

    @ui.refreshable
    def _render_sidebar(self) -> None:
        ctrl = self.controller

        async def pick_scope(scope: str) -> None:
            ctrl.set_scope(scope)
            await self.refresh_data()

        # Smart Views
        ui.label("VIEWS").classes("oy-navlabel px-1 mb-1")
        smart_views = [
            ("all", "All Decks", "layers", ctrl.total_decks_count, "#cba6f7"),
            ("favorites", "Favorites", "star", ctrl.favorites_count, "#e8b34d"),
            ("main", "Main (Root)", "home", ctrl.main_count, "#89b4fa"),
        ]
        for scope_key, label, icon_name, cnt, icon_color in smart_views:
            active_cls = "oy-dl-folder-active" if ctrl.active_scope == scope_key else ""
            with ui.element("div").classes(f"oy-dl-folder-row {active_cls}").on(
                "click", lambda _e, s=scope_key: pick_scope(s)
            ):
                ui.icon(icon_name, size="18px").style(f"color: {icon_color}; flex: none;")
                ui.label(label).classes("text-sm font-medium truncate flex-grow")
                ui.label(str(cnt)).classes("oy-dl-count-badge")

        ui.separator().classes("my-2")

        # User Folders Header
        with ui.row().classes("w-full items-center justify-between px-1 mb-1"):
            ui.label("FOLDERS").classes("oy-navlabel")
            ui.button(
                "+ New",
                on_click=lambda: self._open_new_folder_dialog(
                    default_parent=ctrl.active_scope
                    if ctrl.active_scope not in ("all", "favorites", "main")
                    else None
                ),
            ).props("flat dense no-caps size=sm color=secondary")

        user_roots = [n for n in ctrl.folder_tree if n.path != "main"]
        if not user_roots:
            with ui.column().classes("w-full px-2 py-3 gap-1 text-center"):
                ui.label("No folders yet").classes("text-xs oy-text-muted")
                ui.label("Group decks by format, archetype, or event.").classes("text-[11px] oy-text-faint")
        else:
            for root_node in user_roots:
                self._render_folder_node(root_node)

    def _render_folder_node(self, node: FolderNode) -> None:
        ctrl = self.controller
        is_active = ctrl.active_scope == node.path
        has_children = bool(node.children)
        is_expanded = node.path in ctrl.expanded_folders
        dot_color = sanitize_folder_color(node.color) or "#cba6f7"
        indent_px = 8 + node.depth * 14

        async def select_folder(_e=None) -> None:
            ctrl.set_scope(node.path)
            await self.refresh_data()

        def toggle_expand() -> None:
            ctrl.toggle_folder_expanded(node.path)
            self._render_sidebar.refresh()

        active_cls = "oy-dl-folder-active" if is_active else ""
        with ui.element("div").classes(f"oy-dl-folder-row {active_cls}").style(
            f"padding-left: {indent_px}px;"
        ):
            if has_children:
                chev = "expand_more" if is_expanded else "chevron_right"
                ui.button(icon=chev, on_click=toggle_expand).props(
                    "flat dense round size=xs color=white aria-label='Toggle subfolder'"
                ).style("min-width: 22px; min-height: 22px; padding: 0;")
            else:
                ui.element("span").style("width: 22px; flex: none;")

            with ui.row().classes("items-center gap-2 flex-grow min-w-0 flex-nowrap").on(
                "click", select_folder
            ):
                ui.element("span").classes("oy-dl-folder-dot").style(f"background: {dot_color};")
                lbl = ui.label(node.name).classes("text-sm truncate flex-grow")
                if node.description:
                    with lbl:
                        ui.tooltip(f"{node.path} — {node.description}")

            ui.label(str(node.total_count)).classes("oy-dl-count-badge")

            with ui.button(icon="more_horiz").props(
                "flat dense round size=xs color=white aria-label='Folder actions'"
            ).style("min-width: 24px; min-height: 24px;"):
                with ui.menu():
                    if node.depth + 1 < MAX_DECK_FOLDER_DEPTH:
                        ui.menu_item(
                            "New Subfolder",
                            on_click=lambda p=node.path: self._open_new_folder_dialog(default_parent=p),
                        )
                    ui.menu_item(
                        "Rename Folder",
                        on_click=lambda n=node: self._open_rename_folder_dialog(n),
                    )
                    ui.menu_item(
                        "Change Color",
                        on_click=lambda n=node: self._open_recolor_folder_dialog(n),
                    )
                    ui.separator()
                    ui.menu_item(
                        "Delete Folder…",
                        on_click=lambda n=node: self._open_delete_folder_dialog(n),
                    ).classes("text-red-400")

        if has_children and is_expanded:
            for child in node.children:
                self._render_folder_node(child)

    @ui.refreshable
    def _render_deck_list(self) -> None:
        ctrl = self.controller
        decks = ctrl.decks
        has_collection = self._current_owned_map() is not None

        if not decks:
            with ui.column().classes("oy-empty-state w-full"):
                ui.icon("style", size="lg").classes("oy-text-faint")
                if ctrl.total_decks_count == 0:
                    ui.label("Your Deck Library is Empty").classes("text-base font-semibold text-white")
                    ui.label(
                        "Create your first deck or import a .ydk file to organize decks across nested folders."
                    ).classes("text-xs oy-text-muted max-w-md")
                    with ui.row().classes("gap-2 mt-2"):
                        ui.button(
                            "Create Deck",
                            icon="add",
                            on_click=lambda: self.on_create_deck_in_folder
                            and self.on_create_deck_in_folder(ctrl.active_target_folder()),
                        ).props("dense no-caps color=secondary")
                        ui.button(
                            "Import .ydk",
                            icon="upload_file",
                            on_click=lambda: self.on_import_ydk_in_folder
                            and self.on_import_ydk_in_folder(ctrl.active_target_folder()),
                        ).props("dense outline no-caps color=white")
                else:
                    ui.label("No Matching Decks").classes("text-base font-semibold text-white")
                    ui.label(
                        "Try clearing your search or tag filter, or pick another folder in the sidebar."
                    ).classes("text-xs oy-text-muted max-w-md")
                    async def reset_filters() -> None:
                        ctrl.set_search("")
                        ctrl.set_tag_filter(None)
                        ctrl.set_scope("all")
                        await self.refresh_data()

                    ui.button("Show All Decks", on_click=reset_filters).props(
                        "dense no-caps color=secondary"
                    )
            return

        if ctrl.view_mode == "list":
            with ui.column().classes("w-full gap-2 min-w-0"):
                for summary in decks:
                    self._render_deck_row(summary, has_collection=has_collection)
        else:
            with ui.element("div").classes("oy-dl-grid"):
                for summary in decks:
                    self._render_deck_card(summary, has_collection=has_collection)

    def _cover_image_url(self, summary: DeckSummary) -> Optional[str]:
        cid = summary.cover_card_id
        if cid is None:
            return None
        if image_manager.image_exists(cid):
            return f"/images/{cid}.jpg"
        return None

    def _render_deck_card(self, summary: DeckSummary, has_collection: bool) -> None:
        ctrl = self.controller
        is_selected = summary.key in ctrl.selected_keys
        folder_color = ctrl.folder_color_map.get(summary.folder, "#cba6f7")
        cover_url = self._cover_image_url(summary)
        selected_cls = "oy-deck-selected" if is_selected else ""

        async def open_editor(_e=None) -> None:
            if self.on_open_deck:
                await self.on_open_deck(summary.folder, summary.filename)

        async def toggle_fav() -> None:
            await run.io_bound(ctrl.toggle_favorite, summary.folder, summary.filename)
            await self.refresh_data()

        def on_check(e) -> None:
            ctrl.toggle_select(summary.key, bool(e.value))
            self._render_bulk_bar.refresh()
            self._render_deck_list.refresh()

        with ui.element("div").classes(f"oy-deck-lib-card {selected_cls}"):
            # Cover Artwork Header
            cover_style = ""
            if not cover_url:
                cover_style = (
                    f"background: radial-gradient(circle at 82% 18%, {folder_color}38, "
                    "rgba(19,17,31,.96) 68%), #13111f;"
                )
            with ui.element("div").classes("oy-deck-cover").style(cover_style):
                if cover_url:
                    ui.image(cover_url).classes("oy-deck-cover-img").on("click", open_editor)
                else:
                    with ui.column().classes(
                        "w-full h-full items-center justify-center gap-1 select-none"
                    ).on("click", open_editor):
                        ui.label(deck_monogram(summary.display_name)).classes(
                            "text-2xl font-extrabold tracking-widest opacity-40 text-white"
                        )
                ui.element("div").classes("oy-deck-cover-scrim")

                # Top-left bulk select checkbox
                with ui.element("div").classes("absolute top-2 left-2 z-10"):
                    ui.checkbox(value=is_selected, on_change=on_check).props(
                        "dense dark color=secondary aria-label='Select deck'"
                    )

                # Top-right favorite star
                with ui.element("div").classes("absolute top-1.5 right-1.5 z-10"):
                    star_icon = "star" if summary.favorite else "star_border"
                    star_color = "amber" if summary.favorite else "white"
                    ui.button(icon=star_icon, on_click=toggle_fav).props(
                        f"flat dense round size=sm color={star_color} aria-label='Toggle favorite'"
                    ).tooltip("Remove from Favorites" if summary.favorite else "Add to Favorites")

                # Bottom-left folder pill
                with ui.element("div").classes(
                    "absolute bottom-2 left-2 right-2 z-10 flex items-center justify-between gap-2 pointer-events-none"
                ):
                    with ui.element("div").classes("oy-deck-folder-pill"):
                        ui.element("span").classes("oy-dl-folder-dot").style(f"background: {folder_color};")
                        folder_label = "Main" if summary.folder == "main" else summary.folder
                        ui.label(folder_label).classes("truncate")
                    if summary.format_label:
                        ui.label(summary.format_label).classes(
                            "text-[10px] font-bold px-2 py-0.5 rounded-full bg-black/70 text-purple-200 border border-purple-400/30 shrink-0"
                        )

            # Card Body
            with ui.column().classes("p-3 gap-2 flex-grow justify-between min-w-0"):
                with ui.column().classes("w-full gap-1.5 min-w-0"):
                    title_lbl = ui.label(summary.display_name).classes(
                        "text-sm font-bold text-white truncate cursor-pointer hover:text-purple-300 w-full"
                    ).on("click", open_editor)
                    with title_lbl:
                        ui.tooltip(summary.display_name)

                    # Counts & updated time
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-nowrap"):
                        ui.label(
                            f"{summary.main_count} / {summary.extra_count} / {summary.side_count}"
                        ).classes("oy-deck-mes-chip").tooltip("Main / Extra / Side card counts")
                        ui.label(format_relative_time(summary.updated_at)).classes(
                            "text-[11px] oy-text-muted shrink-0"
                        )

                    # Ownership progress bar (when reference collection is active)
                    if has_collection:
                        pct = max(0.0, min(100.0, float(summary.ownership_pct)))
                        bar_color = (
                            "var(--oy-green)"
                            if pct >= 100.0
                            else ("var(--oy-blue)" if pct >= 60.0 else "var(--oy-gold)")
                        )
                        with ui.column().classes("w-full gap-1 mt-0.5"):
                            with ui.row().classes("w-full items-center justify-between text-[11px]"):
                                ui.label("Owned").classes("oy-text-muted")
                                ui.label(
                                    f"{pct:.0f}% ({summary.owned_count}/{summary.total_count})"
                                ).classes("oy-mono font-semibold text-white")
                            with ui.element("div").classes("oy-own-bar-track"):
                                ui.element("div").classes("oy-own-bar-fill").style(
                                    f"width: {pct:.1f}%; background: {bar_color};"
                                )

                    # Tags row
                    if summary.tags:
                        with ui.row().classes("w-full items-center gap-1 flex-wrap mt-0.5"):
                            for tag in summary.tags[:3]:
                                async def filter_by_tag(_e=None, t=tag) -> None:
                                    ctrl.set_tag_filter(t)
                                    await self.refresh_data()

                                ui.label(tag).classes("oy-deck-tag-pill").on("click", filter_by_tag)
                            if len(summary.tags) > 3:
                                ui.label(f"+{len(summary.tags) - 3}").classes(
                                    "text-[10px] oy-text-faint px-1"
                                )

                # 1-Click Action Row
                with ui.row().classes(
                    "w-full items-center justify-between gap-1.5 pt-2 border-t border-white/10 flex-nowrap"
                ):
                    ui.button("Edit", icon="edit", on_click=open_editor).props(
                        "dense no-caps size=sm color=secondary"
                    ).classes("flex-grow")
                    ui.button(
                        "Playtest",
                        icon="sports_esports",
                        on_click=lambda s=summary: self.on_playtest_deck
                        and self.on_playtest_deck(s.folder, s.display_name),
                    ).props("dense outline no-caps size=sm color=white")
                    self._render_deck_overflow_menu(summary)

    def _render_deck_row(self, summary: DeckSummary, has_collection: bool) -> None:
        ctrl = self.controller
        is_selected = summary.key in ctrl.selected_keys
        folder_color = ctrl.folder_color_map.get(summary.folder, "#cba6f7")
        cover_url = self._cover_image_url(summary)
        selected_cls = "oy-deck-selected" if is_selected else ""

        async def open_editor(_e=None) -> None:
            if self.on_open_deck:
                await self.on_open_deck(summary.folder, summary.filename)

        async def toggle_fav() -> None:
            await run.io_bound(ctrl.toggle_favorite, summary.folder, summary.filename)
            await self.refresh_data()

        def on_check(e) -> None:
            ctrl.toggle_select(summary.key, bool(e.value))
            self._render_bulk_bar.refresh()
            self._render_deck_list.refresh()

        with ui.element("div").classes(f"oy-deck-lib-row {selected_cls}"):
            ui.checkbox(value=is_selected, on_change=on_check).props(
                "dense dark color=secondary aria-label='Select deck'"
            )
            star_icon = "star" if summary.favorite else "star_border"
            star_color = "amber" if summary.favorite else "white"
            ui.button(icon=star_icon, on_click=toggle_fav).props(
                f"flat dense round size=sm color={star_color} aria-label='Toggle favorite'"
            )

            # Mini cover thumb
            with ui.element("div").classes(
                "w-9 h-12 rounded overflow-hidden shrink-0 border border-white/10 cursor-pointer flex items-center justify-center"
            ).style(f"background: {folder_color}22;").on("click", open_editor):
                if cover_url:
                    ui.image(cover_url).classes("w-full h-full object-cover")
                else:
                    ui.label(deck_monogram(summary.display_name)).classes(
                        "text-xs font-bold text-white/60"
                    )

            # Name + tags
            with ui.column().classes("flex-grow min-w-0 gap-0.5 cursor-pointer").on("click", open_editor):
                ui.label(summary.display_name).classes("text-sm font-bold text-white truncate")
                if summary.tags:
                    with ui.row().classes("gap-1 flex-wrap"):
                        for tag in summary.tags[:3]:
                            ui.label(tag).classes("text-[10px] oy-text-blue")

            # Folder pill
            with ui.element("div").classes("oy-deck-folder-pill oy-dl-row-hide-sm shrink-0"):
                ui.element("span").classes("oy-dl-folder-dot").style(f"background: {folder_color};")
                ui.label("Main" if summary.folder == "main" else summary.folder).classes(
                    "truncate max-w-[140px]"
                )

            # M/E/S
            ui.label(
                f"{summary.main_count}/{summary.extra_count}/{summary.side_count}"
            ).classes("oy-deck-mes-chip shrink-0")

            # Ownership %
            if has_collection:
                pct = max(0.0, min(100.0, float(summary.ownership_pct)))
                pct_cls = (
                    "oy-text-green" if pct >= 100.0 else ("oy-text-blue" if pct >= 60.0 else "oy-text-gold")
                )
                ui.label(f"{pct:.0f}%").classes(
                    f"oy-mono text-xs font-bold shrink-0 w-10 text-right oy-dl-row-hide-sm {pct_cls}"
                )

            ui.label(format_relative_time(summary.updated_at)).classes(
                "text-[11px] oy-text-muted shrink-0 w-14 text-right oy-dl-row-hide-sm"
            )

            with ui.row().classes("items-center gap-1 shrink-0 flex-nowrap"):
                ui.button("Edit", on_click=open_editor).props("dense no-caps size=sm color=secondary")
                ui.button(
                    icon="sports_esports",
                    on_click=lambda s=summary: self.on_playtest_deck
                    and self.on_playtest_deck(s.folder, s.display_name),
                ).props("flat dense round size=sm color=white aria-label='Playtest'").tooltip("Playtest")
                self._render_deck_overflow_menu(summary)

    def _render_deck_overflow_menu(self, summary: DeckSummary) -> None:
        with ui.button(icon="more_horiz").props(
            "flat dense round size=sm color=white aria-label='Deck actions'"
        ):
            with ui.menu():
                ui.menu_item(
                    "Duplicate / Clone",
                    on_click=lambda s=summary: self._handle_duplicate_deck(s),
                )
                ui.menu_item(
                    "Rename Deck…",
                    on_click=lambda s=summary: self._open_rename_deck_dialog(s),
                )
                ui.menu_item(
                    "Move to Folder…",
                    on_click=lambda s=summary: self._open_move_deck_dialog(s),
                )
                ui.menu_item(
                    "Edit Tags / Cover / Notes…",
                    on_click=lambda s=summary: self._open_edit_metadata_dialog(s),
                )
                ui.menu_item(
                    "Export .ydk",
                    on_click=lambda s=summary: self._handle_export_ydk(s),
                )
                ui.separator()
                ui.menu_item(
                    "Delete Deck…",
                    on_click=lambda s=summary: self._open_delete_deck_dialog(s),
                ).classes("text-red-400")

    # ------------------------------------------------------------------
    # Action Handlers & Dialogs
    # ------------------------------------------------------------------

    async def _notify_before_mutation(
        self,
        affected_keys: Optional[Set[str]] = None,
        is_delete: bool = False,
        affected_folder: Optional[str] = None,
    ) -> None:
        if self.on_before_deck_mutation:
            if affected_folder is not None:
                await self.on_before_deck_mutation(
                    affected_keys,
                    is_delete,
                    affected_folder=affected_folder,
                )
            else:
                await self.on_before_deck_mutation(affected_keys, is_delete)

    async def _notify_mutated(self, event: str, payload: Dict[str, Any]) -> None:
        if self.on_deck_mutated:
            await self.on_deck_mutated(event, payload)

    async def _handle_duplicate_deck(self, summary: DeckSummary) -> None:
        try:
            await self._notify_before_mutation({summary.key}, False)
            created = await run.io_bound(
                self.controller.duplicate_deck,
                summary.folder,
                summary.filename,
            )
            await self._notify_mutated("duplicate_deck", {"folder": summary.folder, "filename": created})
            await self.refresh_data()
            ui.notify(f"Cloned deck as {created[:-4] if created.lower().endswith('.ydk') else created}.", type="positive")
        except Exception as exc:
            logger.error("Failed to duplicate deck %s: %s", summary.key, exc)
            ui.notify(f"Failed to duplicate deck: {exc}", type="negative")

    async def _handle_export_ydk(self, summary: DeckSummary) -> None:
        try:
            await self._notify_before_mutation({summary.key}, False)
            deck = await run.io_bound(persistence.load_deck, summary.filename, summary.folder)
            lines = ["#created by OpenYugi", "#main"]
            lines.extend(str(cid) for cid in deck.main)
            lines.append("#extra")
            lines.extend(str(cid) for cid in deck.extra)
            lines.append("!side")
            lines.extend(str(cid) for cid in deck.side)
            content = "\n".join(lines)
            ui.download(content.encode("utf-8"), summary.filename)
        except Exception as exc:
            logger.error("Failed to export deck %s: %s", summary.key, exc)
            ui.notify(f"Failed to export deck: {exc}", type="negative")

    def _open_new_folder_dialog(self, default_parent: Optional[str] = None) -> None:
        flat = flatten_folder_tree(self.controller.folder_tree, include_main=False)
        parent_options: Dict[str, str] = {"": "(Root Level)"}
        for node in flat:
            if node.depth + 1 < MAX_DECK_FOLDER_DEPTH:
                parent_options[node.path] = node.path

        initial_parent = default_parent if default_parent in parent_options else ""
        selected_color = {"value": FOLDER_COLOR_PALETTE[0][0]}

        with ui.dialog() as d, ui.card().classes("w-[440px] max-w-[95vw] p-4 gap-3"):
            ui.label("New Folder").classes("text-h6 text-white")
            name_input = ui.input("Folder Name", placeholder="e.g. Meta, TCG 2026, Rogue").props(
                "autofocus dense outlined dark"
            ).classes("w-full")
            parent_select = ui.select(
                parent_options,
                value=initial_parent,
                label="Parent Folder",
            ).props("dense outlined dark").classes("w-full")
            desc_input = ui.input("Description (optional)", placeholder="Short note").props(
                "dense outlined dark"
            ).classes("w-full")

            ui.label("Folder Color").classes("text-xs oy-text-muted")
            swatch_row = ui.row().classes("items-center gap-2 flex-wrap")

            def render_swatches() -> None:
                swatch_row.clear()
                with swatch_row:
                    for hex_code, label in FOLDER_COLOR_PALETTE:
                        active = "oy-dl-swatch-active" if selected_color["value"] == hex_code else ""
                        el = ui.element("div").classes(f"oy-dl-swatch {active}").style(
                            f"background: {hex_code};"
                        ).on("click", lambda _e, c=hex_code: _pick(c))
                        with el:
                            ui.tooltip(label)

            def _pick(hex_code: str) -> None:
                selected_color["value"] = hex_code
                render_swatches()

            render_swatches()

            async def create() -> None:
                try:
                    created = await run.io_bound(
                        self.controller.create_folder,
                        name_input.value or "",
                        parent_select.value or None,
                        selected_color["value"],
                        desc_input.value or "",
                    )
                    await self._notify_mutated("create_folder", {"folder": created})
                    await self.refresh_data()
                    d.close()
                    ui.notify(f"Created folder '{created}'.", type="positive")
                except Exception as exc:
                    ui.notify(f"Could not create folder: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Create Folder", on_click=create).props("no-caps color=secondary")
        d.open()

    def _open_rename_folder_dialog(self, node: FolderNode) -> None:
        with ui.dialog() as d, ui.card().classes("w-[420px] max-w-[95vw] p-4 gap-3"):
            ui.label("Rename Folder").classes("text-h6 text-white")
            ui.label(f"Current path: {node.path}").classes("text-xs oy-text-muted")
            name_input = ui.input("New Folder Name", value=node.name).props(
                "autofocus dense outlined dark"
            ).classes("w-full")

            async def rename() -> None:
                try:
                    await self._notify_before_mutation(None, False)
                    renamed = await run.io_bound(
                        self.controller.rename_folder,
                        node.path,
                        name_input.value or "",
                    )
                    await self._notify_mutated(
                        "rename_folder",
                        {"old_folder": node.path, "new_folder": renamed},
                    )
                    await self.refresh_data()
                    d.close()
                    ui.notify(f"Renamed folder to '{renamed}'.", type="positive")
                except Exception as exc:
                    ui.notify(f"Could not rename folder: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Rename", on_click=rename).props("no-caps color=secondary")
        d.open()

    def _open_recolor_folder_dialog(self, node: FolderNode) -> None:
        selected_color = {"value": sanitize_folder_color(node.color) or FOLDER_COLOR_PALETTE[0][0]}
        with ui.dialog() as d, ui.card().classes("w-[380px] max-w-[95vw] p-4 gap-3"):
            ui.label(f"Folder Color — {node.name}").classes("text-h6 text-white")
            swatch_row = ui.row().classes("items-center gap-2 flex-wrap")

            def render_swatches() -> None:
                swatch_row.clear()
                with swatch_row:
                    for hex_code, label in FOLDER_COLOR_PALETTE:
                        active = "oy-dl-swatch-active" if selected_color["value"] == hex_code else ""
                        el = ui.element("div").classes(f"oy-dl-swatch {active}").style(
                            f"background: {hex_code};"
                        ).on("click", lambda _e, c=hex_code: _pick(c))
                        with el:
                            ui.tooltip(label)

            def _pick(hex_code: str) -> None:
                selected_color["value"] = hex_code
                render_swatches()

            render_swatches()

            async def save_color() -> None:
                try:
                    await run.io_bound(
                        self.controller.recolor_folder,
                        node.path,
                        selected_color["value"],
                    )
                    await self.refresh_data()
                    d.close()
                    ui.notify("Updated folder color.", type="positive")
                except Exception as exc:
                    ui.notify(f"Failed to update color: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Save Color", on_click=save_color).props("no-caps color=secondary")
        d.open()

    def _open_delete_folder_dialog(self, node: FolderNode) -> None:
        with ui.dialog() as d, ui.card().classes("w-[460px] max-w-[95vw] p-4 gap-3"):
            ui.label(f"Delete Folder '{node.path}'?").classes("text-h6 text-white")
            ui.label(
                f"This folder subtree contains {node.total_count} deck"
                f"{'s' if node.total_count != 1 else ''}. Choose what to do with them:"
            ).classes("text-sm oy-text-body")
            mode_radio = ui.radio(
                {
                    "move_to_main": "Move decks to Main (safe — keeps all decks)",
                    "delete_contents": "Delete folder and all decks inside permanently",
                },
                value="move_to_main",
            ).props("dark")

            async def confirm_delete() -> None:
                mode = mode_radio.value or "move_to_main"
                try:
                    await self._notify_before_mutation(
                        None,
                        mode == "delete_contents",
                        affected_folder=node.path,
                    )
                    errors: List[Dict[str, str]] = []
                    moved = await run.io_bound(self.controller.delete_folder, node.path, mode, errors)
                    await self._notify_mutated(
                        "delete_folder",
                        {"folder": node.path, "mode": mode, "moved": moved},
                    )
                    await self.refresh_data()
                    d.close()
                    left = await run.io_bound(self.controller.service.files_left, node.path)
                    if errors:
                        stayed = ", ".join(f"{e['folder']}/{e['filename']} ({e['error']})" for e in errors[:5])
                        ui.notify(f"{len(errors)} deck{'s' if len(errors) != 1 else ''} could not be "
                                  f"{'moved' if mode == 'move_to_main' else 'deleted'}: {stayed}", type="negative")
                    elif left is None:
                        ui.notify(f"Deleted folder '{node.path}'.", type="positive")
                    else:
                        ui.notify(f"Folder '{node.path}' stays: {len(left)} other file{'s are' if len(left) != 1 else ' is'} "
                                  f"in it. Only its decks were {'moved' if mode == 'move_to_main' else 'deleted'}.",
                                  type="warning")
                except Exception as exc:
                    ui.notify(f"Failed to delete folder: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Delete Folder", on_click=confirm_delete).props("no-caps color=negative")
        d.open()

    def _open_rename_deck_dialog(self, summary: DeckSummary) -> None:
        with ui.dialog() as d, ui.card().classes("w-[420px] max-w-[95vw] p-4 gap-3"):
            ui.label("Rename Deck").classes("text-h6 text-white")
            name_input = ui.input("New Deck Name", value=summary.display_name).props(
                "autofocus dense outlined dark"
            ).classes("w-full")

            async def rename() -> None:
                new_name = (name_input.value or "").strip()
                if not new_name:
                    ui.notify("Enter a deck name.", type="warning")
                    return
                try:
                    await self._notify_before_mutation({summary.key}, False)
                    renamed = await run.io_bound(
                        self.controller.rename_deck,
                        summary.folder,
                        summary.filename,
                        new_name,
                    )
                    await self._notify_mutated(
                        "rename_deck",
                        {
                            "folder": summary.folder,
                            "old_filename": summary.filename,
                            "new_filename": renamed,
                        },
                    )
                    await self.refresh_data()
                    d.close()
                    ui.notify(f"Renamed deck to '{new_name}'.", type="positive")
                except Exception as exc:
                    ui.notify(f"Could not rename deck: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Rename", on_click=rename).props("no-caps color=secondary")
        d.open()

    def _folder_picker_options(self) -> Dict[str, str]:
        flat = flatten_folder_tree(self.controller.folder_tree, include_main=True)
        opts: Dict[str, str] = {}
        for node in flat:
            opts[node.path] = "Main (Root)" if node.path == "main" else node.path
        if "main" not in opts:
            opts["main"] = "Main (Root)"
        return opts

    def _open_move_deck_dialog(self, summary: DeckSummary) -> None:
        opts = {k: v for k, v in self._folder_picker_options().items() if k != summary.folder}
        if not opts:
            ui.notify("Create another folder first to move this deck.", type="warning")
            return
        with ui.dialog() as d, ui.card().classes("w-[420px] max-w-[95vw] p-4 gap-3"):
            ui.label(f"Move '{summary.display_name}'").classes("text-h6 text-white")
            dest_select = ui.select(
                opts,
                value=next(iter(opts.keys())),
                label="Destination Folder",
            ).props("dense outlined dark").classes("w-full")

            async def move() -> None:
                dst = dest_select.value
                if not dst:
                    return
                try:
                    await self._notify_before_mutation({summary.key}, False)
                    await run.io_bound(
                        self.controller.move_deck,
                        summary.folder,
                        summary.filename,
                        dst,
                    )
                    await self._notify_mutated(
                        "move_deck",
                        {
                            "old_folder": summary.folder,
                            "new_folder": dst,
                            "filename": summary.filename,
                        },
                    )
                    await self.refresh_data()
                    d.close()
                    ui.notify(f"Moved deck to '{dst}'.", type="positive")
                except Exception as exc:
                    ui.notify(f"Could not move deck: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Move", on_click=move).props("no-caps color=secondary")
        d.open()

    def _open_delete_deck_dialog(self, summary: DeckSummary) -> None:
        with ui.dialog() as d, ui.card().classes("w-[420px] max-w-[95vw] p-4 gap-3"):
            ui.label(f"Delete '{summary.display_name}'?").classes("text-h6 text-white")
            ui.label("This permanently deletes the .ydk deck file.").classes("text-sm oy-text-body")

            async def confirm() -> None:
                try:
                    await self._notify_before_mutation({summary.key}, True)
                    await run.io_bound(
                        self.controller.service.bulk_delete_decks,
                        [(summary.folder, summary.filename)],
                    )
                    self.controller.selected_keys.discard(summary.key)
                    await self._notify_mutated(
                        "delete_decks",
                        {"deleted": [(summary.folder, summary.filename)]},
                    )
                    await self.refresh_data()
                    d.close()
                    ui.notify(f"Deleted '{summary.display_name}'.", type="positive")
                except Exception as exc:
                    ui.notify(f"Could not delete deck: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Delete", on_click=confirm).props("no-caps color=negative")
        d.open()

    def _open_bulk_move_dialog(self) -> None:
        count = len(self.controller.selected_keys)
        if count == 0:
            return
        opts = self._folder_picker_options()
        with ui.dialog() as d, ui.card().classes("w-[420px] max-w-[95vw] p-4 gap-3"):
            ui.label(f"Move {count} Selected Deck{'s' if count != 1 else ''}").classes("text-h6 text-white")
            dest_select = ui.select(
                opts,
                value=next(iter(opts.keys())),
                label="Destination Folder",
            ).props("dense outlined dark").classes("w-full")

            async def confirm() -> None:
                dst = dest_select.value
                if not dst:
                    return
                try:
                    affected = set(self.controller.selected_keys)
                    source_items = list(self.controller.selected_items())
                    await self._notify_before_mutation(affected, False)
                    res = await run.io_bound(self.controller.bulk_move_selected, dst)
                    await self._notify_mutated(
                        "bulk_move",
                        {"destination": dst, "source_items": source_items, "result": res},
                    )
                    await self.refresh_data()
                    d.close()
                    moved_n = len(res.get("moved") or [])
                    err_n = len(res.get("errors") or [])
                    if err_n:
                        ui.notify(f"Moved {moved_n} deck(s); {err_n} skipped.", type="warning")
                    else:
                        ui.notify(f"Moved {moved_n} deck(s) to '{dst}'.", type="positive")
                except Exception as exc:
                    ui.notify(f"Bulk move failed: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Move Selected", on_click=confirm).props("no-caps color=secondary")
        d.open()

    def _open_bulk_delete_dialog(self) -> None:
        count = len(self.controller.selected_keys)
        if count == 0:
            return
        with ui.dialog() as d, ui.card().classes("w-[420px] max-w-[95vw] p-4 gap-3"):
            ui.label(f"Delete {count} Selected Deck{'s' if count != 1 else ''}?").classes("text-h6 text-white")
            ui.label("Selected .ydk files will be permanently deleted.").classes("text-sm oy-text-body")

            async def confirm() -> None:
                try:
                    affected = set(self.controller.selected_keys)
                    await self._notify_before_mutation(affected, True)
                    res = await run.io_bound(self.controller.bulk_delete_selected)
                    await self._notify_mutated("delete_decks", {"deleted": res.get("deleted") or []})
                    await self.refresh_data()
                    d.close()
                    del_n = len(res.get("deleted") or [])
                    ui.notify(f"Deleted {del_n} deck(s).", type="positive")
                except Exception as exc:
                    ui.notify(f"Bulk delete failed: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Delete Selected", on_click=confirm).props("no-caps color=negative")
        d.open()

    def _open_edit_metadata_dialog(self, summary: DeckSummary) -> None:
        api_map = self._current_api_card_map()
        cover_options: Dict[str, str] = {"": "Auto (First Extra / Main Card)"}
        for cid in summary.card_ids_sample:
            card = api_map.get(cid)
            label = f"{card.name} ({cid})" if card else f"Card #{cid}"
            cover_options[str(cid)] = label
        if summary.cover_card_id is not None and str(summary.cover_card_id) not in cover_options:
            cid = summary.cover_card_id
            card = api_map.get(cid)
            cover_options[str(cid)] = f"{card.name} ({cid})" if card else f"Card #{cid}"

        initial_cover = str(summary.cover_card_id) if summary.cover_card_id is not None else ""

        with ui.dialog() as d, ui.card().classes("w-[480px] max-w-[95vw] p-4 gap-3"):
            ui.label(f"Edit Details — {summary.display_name}").classes("text-h6 text-white")
            tags_input = ui.input(
                "Tags (comma-separated)",
                value=", ".join(summary.tags),
                placeholder="e.g. Meta, Combo, Regional",
            ).props("dense outlined dark").classes("w-full")
            format_input = ui.input(
                "Format Label",
                value=summary.format_label,
                placeholder="e.g. TCG, OCG, Edison, Genesys",
            ).props("dense outlined dark").classes("w-full")
            cover_select = ui.select(
                cover_options,
                value=initial_cover,
                label="Cover Card Artwork",
            ).props("dense outlined dark").classes("w-full")
            notes_input = ui.textarea(
                "Deck Notes",
                value=summary.notes,
                placeholder="Matchup notes, side-deck plan, combo lines…",
            ).props("dense outlined dark rows=3").classes("w-full")

            async def save() -> None:
                raw_tags = [t.strip() for t in (tags_input.value or "").split(",") if t.strip()]
                cover_val = int(cover_select.value) if cover_select.value else None
                try:
                    await run.io_bound(
                        self.controller.update_deck_metadata,
                        summary.folder,
                        summary.filename,
                        raw_tags,
                        cover_val,
                        notes_input.value or "",
                        format_input.value or "",
                    )
                    await self.refresh_data()
                    d.close()
                    ui.notify("Updated deck details.", type="positive")
                except Exception as exc:
                    ui.notify(f"Failed to update details: {exc}", type="negative")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=d.close).props("flat no-caps color=white")
                ui.button("Save Details", on_click=save).props("no-caps color=secondary")
        d.open()
