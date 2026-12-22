from nicegui import ui, run
from src.core.audit import audited, in_current_context
from src.core.persistence import persistence
from src.core.changelog_manager import changelog_manager, ChangelogManager
from src.core.models import Deck, Collection
from src.services.ygo_api import ygo_service, ApiCard
from src.services.deck_import_service import fetch_ygoprodeck_deck
from src.core.save_merge import SaveConflictError, rebase_live_deck
from src.ui.save_conflict import ask_deck_reload, error_text
from src.services.pending_changelog import PendingChangelog
from src.services.banlist_service import banlist_service
from src.services.image_manager import image_manager
from src.services.search_service import SearchService, search_service
from src.services.storage import build_deck_pull_list
from src.services.deck_analytics import (
    DeckBreakdown,
    TestHandState,
    analyze_deck,
    draw_next_card,
    draw_test_hand,
    is_hand_trap_card,
    mulligan_test_hand,
    opening_hand_probability,
    resolve_target_zone,
)
from src.core.config import config_manager
from src.ui.collection import build_storage_navigation_url
from src.ui.components.deck_library_view import DeckLibraryController, DeckLibraryView
from src.ui.components.filter_pane import FilterPane
from src.ui.components.single_card_view import SingleCardView
from src.services.deck_library import deck_library_service
from src.ui.theme import page_header
from dataclasses import dataclass
from typing import Any, List, Optional, Dict, Set, Tuple, Union
from urllib.parse import urlencode
import logging
import asyncio
import copy
import inspect
import os
import uuid
import json

logger = logging.getLogger(__name__)


async def _run_io(func, *args, **kwargs):
    """Run blocking filesystem work off NiceGUI's event loop, tolerating sync MagicMock tests."""
    res = run.io_bound(func, *args, **kwargs)
    if inspect.isawaitable(res):
        return await res
    return func(*args, **kwargs)


def build_playtest_navigation_url(
    deck_name: Optional[str] = None,
    deck_group: Optional[str] = None,
) -> str:
    """Build /playtest URL optionally pre-selecting the active deck as Player 1."""
    if not deck_name:
        return "/playtest"
    params = {"p1": deck_name}
    if deck_group:
        params["p1_group"] = deck_group
    return f"/playtest?{urlencode(params)}"

@dataclass
class DeckCardViewModel:
    api_card: ApiCard
    quantity: int
    is_owned: bool # Owned in the reference collection
    owned_quantity: int
    side_quantity: int = 0
    extra_quantity: int = 0
    main_quantity: int = 0

class DeckBuilderPage:
    def __init__(
        self,
        initial_deck: Optional[str] = None,
        initial_group: Optional[str] = None,
        initial_view: Optional[str] = None,
    ):
        ui.add_head_html('<script src="https://cdnjs.cloudflare.com/ajax/libs/Sortable/1.15.0/Sortable.min.js"></script>')
        ui.add_head_html('<style>.sortable-ghost-custom { opacity: 0.5; }</style>')
        ui.add_body_html('''
            <script>
            window.initSortable = function(elementId, groupName, pullMode, putMode) {
                var el = document.getElementById(elementId);
                if (!el) return;
                if (el._sortable) el._sortable.destroy();

                el._sortable = new Sortable(el, {
                    group: {
                        name: groupName,
                        pull: pullMode,
                        put: putMode
                    },
                    animation: 150,
                    ghostClass: 'sortable-ghost-custom',
                    forceFallback: true,
                    fallbackTolerance: 3,
                    onClone: function (evt) {
                         evt.clone.removeAttribute('id');
                    },
                    onEnd: function (evt) {
                        var toIds = Array.from(evt.to.children).map(c => c.getAttribute('data-id')).filter(id => id);
                        var fromIds = Array.from(evt.from.children).map(c => c.getAttribute('data-id')).filter(id => id);
                        var toZone = evt.to.id.replace('deck-', '').replace('gallery-list', 'gallery');
                        var fromZone = evt.from.id.replace('deck-', '').replace('gallery-list', 'gallery');

                        var container = document.getElementById('deck-builder-container');
                        if (container) {
                            container.dispatchEvent(new CustomEvent('deck_change', {
                                detail: {
                                    to_zone: toZone,
                                    to_ids: toIds,
                                    from_zone: fromZone,
                                    from_ids: fromIds,
                                    new_index: evt.newIndex,
                                    old_index: evt.oldIndex
                                },
                                bubbles: true
                            }));
                        }
                    }
                });
            }
            </script>
        ''')

        # Load persisted UI state
        ui_state = persistence.load_ui_state()
        last_deck = ui_state.get('deck_builder_last_deck')
        last_deck_group = ui_state.get('deck_builder_last_deck_group', 'main')
        last_col = ui_state.get('deck_builder_last_collection')

        last_sort_by = ui_state.get('deck_builder_sort_by', 'Name')
        last_sort_desc = ui_state.get('deck_builder_sort_desc', False)
        last_only_owned = ui_state.get('deck_builder_only_owned', False)

        # Default to TCG if no state exists, but respect None (No Banlist) if saved
        if 'deck_builder_last_banlist' in ui_state:
            last_banlist = ui_state['deck_builder_last_banlist']
        else:
            last_banlist = 'TCG'

        self.state = {
            'search_text': '',
            'filter_set': '',
            'filter_rarity': '',
            'filter_attr': '',
            'filter_card_type': ['Monster', 'Spell', 'Trap'],
            'filter_condition': [],
            'filter_monster_race': '',
            'filter_st_race': '',
            'filter_archetype': '',
            'filter_monster_category': [],
            'filter_level': None,
            'filter_atk_min': 0,
            'filter_atk_max': 5000,
            'filter_def_min': 0,
            'filter_def_max': 5000,
            'filter_ownership_min': 0,
            'filter_ownership_max': 100,
            'filter_price_min': 0.0,
            'filter_price_max': 1000.0,
            'filter_owned_lang': '',

            'only_owned': last_only_owned,

            'sort_by': last_sort_by,
            'sort_descending': last_sort_desc,

            'current_deck': None, # Deck object
            'current_deck_name': last_deck, # Initialize from session
            'current_deck_group': last_deck_group,
            'reference_collection': None, # Collection object for ownership check
            'reference_collection_name': last_col, # Track filename
            'reference_storage': None, # None = All, '__UNASSIGNED__' = None location, else specific string

            'available_decks': [],
            'available_deck_groups': [],
            'available_collections': [],

            'available_banlists': [],
            'current_banlist_name': last_banlist,
            'current_banlist_map': {}, # id -> status
            'current_banlist_type': 'classical', # 'classical' or 'genesys'
            'current_banlist_limit': 100, # Max points for Genesys

            'all_api_cards': [], # List[ApiCard]
            'filtered_items': [], # List[ApiCard] for search results

            'page': 1,
            'page_size': (
                raw_ps
                if isinstance((raw_ps := config_manager.get_deck_builder_page_size()), int) and raw_ps > 0
                else 60
            ),
            'extra_loaded_pages': 0,
            'total_pages': 1,

            'active_right_tab': 'zones',  # 'zones' | 'hand' | 'pull'
            'test_hand_state': None,      # Optional[TestHandState]
            'active_workspace': (
                'editor'
                if initial_deck
                else (initial_view if initial_view in ('library', 'editor') else 'library')
            ),

            'loading': False
        }

        self._initial_deck_param: Optional[str] = initial_deck
        self._initial_group_param: Optional[str] = initial_group
        self.library_workspace_container = None
        self.editor_workspace_container = None

        self.single_card_view = SingleCardView()
        self.filter_pane: Optional[FilterPane] = None
        self.api_card_map = {} # ID -> ApiCard
        self.alt_art_map = {} # Alt Art Image ID -> Base Card ID
        self.dragged_item = None

        self.library_view = DeckLibraryView(
            controller=DeckLibraryController(deck_library_service),
            on_open_deck=self.open_deck_from_library,
            on_create_deck_in_folder=lambda folder: self.open_new_deck_dialog(
                target_folder=folder, initial_tab='new'
            ),
            on_import_ydk_in_folder=lambda folder: self.open_new_deck_dialog(
                target_folder=folder, initial_tab='import'
            ),
            on_playtest_deck=lambda folder, name: ui.navigate.to(
                build_playtest_navigation_url(name, folder)
            ),
            on_before_deck_mutation=self._handle_before_library_mutation,
            on_deck_mutated=self._handle_library_mutation_complete,
            get_owned_map=lambda: (
                self._get_filtered_owned_map()
                if self.state.get('reference_collection')
                else None
            ),
            get_alt_art_map=lambda: self.alt_art_map,
            get_api_card_map=lambda: self.api_card_map,
        )

        self.search_results_container = None
        self.deck_area_container = None
        self.zones_panel = None
        self.hand_panel = None
        self.pull_panel = None
        self.empty_deck_banner = None

        self.deck_changelog_manager = ChangelogManager(os.path.join("data", "changelogs", "decks"), entity_type="deck")
        # Undo entries are written only after the change is saved (#600).
        self.pending_log = PendingChangelog(self.deck_changelog_manager)

        # Performance caches & debounced non-blocking save state
        self._owned_map_cache: Dict[int, int] = {}
        self._owned_map_cache_key: Optional[Tuple[Any, ...]] = None
        self._owned_card_obj_cache: Dict[int, Any] = {}
        self._owned_card_obj_key: Optional[Tuple[Any, ...]] = None
        self._gallery_search_service: Optional[SearchService] = None
        self._gallery_search_fingerprint: Optional[Tuple[Any, ...]] = None
        self._save_debounce_task: Optional[asyncio.Task] = None
        self._pending_save_payload: Optional[Tuple[Deck, str, str]] = None
        self._save_debounce_seconds: float = 0.25

    def _changelog_deck_key(self) -> Optional[str]:
        if not self.state.get('current_deck_name'):
            return None
        return self._changelog_key_for(f"{self.state['current_deck_name']}.ydk",
                                       self.state.get('current_deck_group', 'main'))

    @staticmethod
    def _changelog_key_for(filename: str, group: Optional[str]) -> str:
        safe_group = str(group or 'main').replace('/', '__')
        return f"{safe_group}_{filename}"

    def _invalidate_owned_map_cache(self) -> None:
        self._owned_map_cache = {}
        self._owned_map_cache_key = None
        self._owned_card_obj_cache = {}
        self._owned_card_obj_key = None

    def _get_owned_card_obj_map(self) -> Dict[int, Any]:
        ref_col = self.state.get('reference_collection')
        if not ref_col:
            self._owned_card_obj_cache = {}
            self._owned_card_obj_key = None
            return {}
        key = (id(ref_col), len(ref_col.cards))
        if self._owned_card_obj_key == key:
            return self._owned_card_obj_cache
        mapping = {card.card_id: card for card in ref_col.cards}
        self._owned_card_obj_cache = mapping
        self._owned_card_obj_key = key
        return mapping

    def _get_gallery_search_service(self, source: List[ApiCard], lang_code: str) -> SearchService:
        """Return an indexed SearchService without rebuilding or allocating O(N) sets per keystroke."""
        ygo_cache = getattr(ygo_service, '_cards_cache', None) or {}
        if ygo_cache.get(lang_code) is source and source:
            search_service.sync_from_ygo_service(ygo_service, primary_language=lang_code)
            return search_service

        fp = (lang_code, id(source), len(source))
        if self._gallery_search_service is not None and self._gallery_search_fingerprint == fp:
            return self._gallery_search_service

        svc = SearchService()
        svc.build_index(source, primary_language=lang_code)
        self._gallery_search_service = svc
        self._gallery_search_fingerprint = fp
        return svc

    def _resolve_card_id(self, card_id: int) -> int:
        """Resolves an ID to its base card ID if it's a known alternate art."""
        return self.alt_art_map.get(card_id, card_id)

    def _resolve_card(self, card_id: int) -> Optional[ApiCard]:
        """Resolves a card ID (potentially alt art) to its ApiCard object."""
        base_id = self._resolve_card_id(card_id)
        return self.api_card_map.get(base_id)

    def _get_filtered_owned_map(self) -> Dict[int, int]:
        """
        Returns a cached O(1) map of {card_id: quantity} based on the selected reference_storage.
        If reference_storage is None, returns total quantity (All Storage).
        If reference_storage is '__UNASSIGNED__', returns quantity in unassigned storage.
        Otherwise, returns quantity in the specific named storage.
        """
        ref_col = self.state['reference_collection']
        if not ref_col:
            self._owned_map_cache = {}
            self._owned_map_cache_key = None
            return self._owned_map_cache

        target_storage = self.state.get('reference_storage')  # None = All
        cache_key = (id(ref_col), len(ref_col.cards), target_storage)
        if self._owned_map_cache_key == cache_key:
            return self._owned_map_cache

        owned_map: Dict[int, int] = {}
        for c in ref_col.cards:
            count = 0
            if target_storage is None:
                count = c.total_quantity
            else:
                for v in c.variants:
                    for e in v.entries:
                        if target_storage == '__UNASSIGNED__':
                            if e.storage_location is None:
                                count += e.quantity
                        else:
                            if e.storage_location == target_storage:
                                count += e.quantity

            if count > 0:
                owned_map[c.card_id] = count

        self._owned_map_cache = owned_map
        self._owned_map_cache_key = cache_key
        return self._owned_map_cache

    def calculate_hierarchical_usage(self, target_zone: str) -> Dict[int, int]:
        """
        Calculates usage from zones with strictly higher priority (Main > Extra > Side).
        Used for full zone refreshes (e.g., page load) to ensure deterministic coloring.
        """
        deck = self.state['current_deck']
        if not deck: return {}

        base_usage = {}
        zones_order = ['main', 'extra', 'side']

        try:
            target_idx = zones_order.index(target_zone)
        except ValueError:
            return {}

        for i in range(target_idx):
            zone_name = zones_order[i]
            zone_ids = getattr(deck, zone_name, [])
            for cid in zone_ids:
                base_id = self._resolve_card_id(cid)
                base_usage[base_id] = base_usage.get(base_id, 0) + 1

        return base_usage

    def calculate_global_usage(self) -> Dict[int, int]:
        """
        Calculates total usage across ALL zones.
        Used for dynamic surgical updates to treat the new card as the 'last' one.
        """
        deck = self.state['current_deck']
        if not deck: return {}

        usage = {}
        for zone in ['main', 'extra', 'side']:
            for cid in getattr(deck, zone, []):
                # Count by Base ID to match ownership map
                base_id = self._resolve_card_id(cid)
                usage[base_id] = usage.get(base_id, 0) + 1
        return usage

    def calculate_deck_counts(self) -> Dict[int, int]:
        """Calculates total quantities of each card across Main, Extra, and Side decks."""
        deck = self.state['current_deck']
        if not deck: return {}

        counts = {}
        for zone in ['main', 'extra', 'side']:
            for cid in getattr(deck, zone, []):
                counts[cid] = counts.get(cid, 0) + 1
        return counts

    def calculate_genesys_points(self) -> int:
        """Calculates total points for the deck based on Genesys banlist."""
        deck = self.state['current_deck']
        if not deck: return 0
        if self.state['current_banlist_type'] != 'genesys': return 0

        ban_map = self.state['current_banlist_map']
        total = 0

        for zone in ['main', 'extra', 'side']:
            for cid in getattr(deck, zone, []):
                val_str = ban_map.get(str(cid), "0")
                if val_str.isdigit():
                    total += int(val_str)
        return total

    def check_violations(self) -> Dict[str, bool]:
        """
        Checks for banlist violations.
        Returns a dictionary mapping zone/scope to boolean (True if violated).
        Scopes: 'main', 'extra', 'side', 'global'.
        """
        violations = {'main': False, 'extra': False, 'side': False, 'global': False}
        deck = self.state['current_deck']
        if not deck: return violations

        if self.state['current_banlist_type'] == 'genesys':
            # Genesys: Check global point limit
            total_points = self.calculate_genesys_points()
            if total_points > self.state['current_banlist_limit']:
                violations['global'] = True
                violations['main'] = True # Mark Main Deck as per instruction
        else:
            # Classical: Check individual card limits globally
            global_counts = self.calculate_global_usage()
            ban_map = self.state['current_banlist_map']

            violated_cards = set()
            for cid, count in global_counts.items():
                status = ban_map.get(str(cid))
                limit = 3 # Default limit

                if status == "Forbidden" or status == "Banned":
                    limit = 0
                elif status == "Limited":
                    limit = 1
                elif status == "Semi-Limited":
                    limit = 2

                if count > limit:
                    violated_cards.add(cid)

            if violated_cards:
                violations['global'] = True
                # Flag zones containing violated cards
                for zone in ['main', 'extra', 'side']:
                    zone_cards = getattr(deck, zone, [])
                    if any(cid in violated_cards for cid in zone_cards):
                        violations[zone] = True

        return violations

    def calculate_missing_counts(self, deck_counts: Dict[int, int]) -> Dict[int, int]:
        """Compares deck counts against the reference collection and returns the difference."""
        ref_col = self.state['reference_collection']

        # Aggregate deck counts by base ID
        base_deck_counts = {}
        for cid, qty in deck_counts.items():
            base_id = self._resolve_card_id(cid)
            base_deck_counts[base_id] = base_deck_counts.get(base_id, 0) + qty

        # If no collection is selected, return aggregated base counts
        if not ref_col:
            return base_deck_counts

        missing = {}

        # Create a map of owned quantities (Base IDs)
        owned_map = self._get_filtered_owned_map()

        for base_id, required_qty in base_deck_counts.items():
            owned_qty = owned_map.get(base_id, 0)
            if owned_qty < required_qty:
                missing[base_id] = required_qty - owned_qty

        return missing

    def get_export_data(self, mode: str) -> List[Dict]:
        """
        Orchestrates the export data preparation.
        mode: 'full' or 'missing'
        """
        deck_counts = self.calculate_deck_counts()

        if mode == 'missing':
            target_counts = self.calculate_missing_counts(deck_counts)
        else:
            target_counts = deck_counts

        export_list = []
        for cid, qty in target_counts.items():
            card = self._resolve_card(cid)
            name = card.name if card else f"Unknown Card ({cid})"
            export_list.append({
                'id': cid,
                'name': name,
                'quantity': qty
            })

        # Sort by name for nicer output
        export_list.sort(key=lambda x: x['name'])
        return export_list

    def generate_csv_export(self, data: List[Dict]) -> str:
        """Generates a CSV string from the export data."""
        lines = ["Card Name,Quantity"]
        for item in data:
            # Escape quotes in names if necessary
            name = item['name'].replace('"', '""')
            lines.append(f'"{name}",{item["quantity"]}')
        return "\n".join(lines)

    def generate_json_export(self, data: List[Dict]) -> str:
        """Generates a JSON string from the export data."""
        return json.dumps(data, indent=2)

    def generate_cardmarket_export(self, data: List[Dict]) -> str:
        """Generates a Cardmarket-compatible wants list string."""
        lines = []
        for item in data:
            lines.append(f"{item['quantity']} {item['name']}")
        return "\n".join(lines)

    def deck_to_ydk_string(self, deck: Deck) -> str:
        """Generates a .ydk file content string from a Deck object."""
        lines = ["#created by OpenYugi", "#main"]
        for card_id in deck.main:
            lines.append(str(card_id))

        lines.append("#extra")
        for card_id in deck.extra:
            lines.append(str(card_id))

        lines.append("!side")
        for card_id in deck.side:
            lines.append(str(card_id))

        return "\n".join(lines)

    def calculate_missing_deck(self) -> Deck:
        """
        Creates a new Deck object containing only the cards missing from the reference collection,
        preserving their original zones.
        """
        current_deck = self.state['current_deck']
        if not current_deck:
            return Deck(name="Empty")

        owned_map = dict(self._get_filtered_owned_map())

        missing_deck = Deck(name=f"{current_deck.name}_Missing")
        for card_id in current_deck.main:
            if owned_map.get(card_id, 0) > 0:
                owned_map[card_id] -= 1
            else:
                missing_deck.main.append(card_id)

        # Process Extra
        for card_id in current_deck.extra:
            if owned_map.get(card_id, 0) > 0:
                owned_map[card_id] -= 1
            else:
                missing_deck.extra.append(card_id)

        # Process Side
        for card_id in current_deck.side:
            if owned_map.get(card_id, 0) > 0:
                owned_map[card_id] -= 1
            else:
                missing_deck.side.append(card_id)

        return missing_deck

    def refresh_zone(self, zone):
        self._refresh_zone_content(zone)


    async def load_initial_data(self):
        self.state['loading'] = True
        try:
            # 1. Fast Deck Library & Reference Collection bootstrap (renders /decks instantly)
            self.state['available_deck_groups'] = await _run_io(persistence.list_deck_groups)

            if self._initial_group_param:
                try:
                    req_group = persistence.normalize_deck_group(self._initial_group_param)
                    if req_group in self.state['available_deck_groups']:
                        self.state['current_deck_group'] = req_group
                except ValueError:
                    pass

            if self.state['current_deck_group'] not in self.state['available_deck_groups']:
                self.state['current_deck_group'] = 'main'

            self.state['available_decks'] = await _run_io(
                persistence.list_decks, self.state['current_deck_group']
            )

            cols = await _run_io(persistence.list_collections)
            self.state['available_collections'] = cols

            target_col = self.state.get('reference_collection_name')
            if target_col and target_col in cols:
                try:
                    self.state['reference_collection'] = await _run_io(persistence.load_collection, target_col)
                except Exception as e:
                    logger.error(f"Failed to load reference collection {target_col}: {e}")
                    self.state['reference_collection'] = None
            else:
                self.state['reference_collection'] = None
                self.state['reference_collection_name'] = None
            self._invalidate_owned_map_cache()
            self._get_filtered_owned_map()

            if self.library_view._mounted:
                await self.library_view.refresh_data()
            self._safe_refresh_topbar()

            # 2. Load Card Database & Banlists for Deck Editor
            lang = (config_manager.get_language() or 'en').lower()
            api_cards = await ygo_service.load_card_database(lang)
            self.state['all_api_cards'] = api_cards
            self.api_card_map = {c.id: c for c in api_cards}

            # Build Alt Art Map
            self.alt_art_map = {}
            for c in api_cards:
                if c.card_images:
                    for img in c.card_images:
                        if img.id != c.id:
                            self.alt_art_map[img.id] = c.id

            # Load Banlists
            self.state['available_banlists'] = banlist_service.get_banlists()

            # Fetch banlists in background if empty
            if not self.state['available_banlists']:
                async def fetch_missing_banlists():
                    try:
                        await banlist_service.fetch_default_banlists()
                        self.state['available_banlists'] = banlist_service.get_banlists()

                        # Load current map if it was successfully fetched
                        if self.state['current_banlist_name'] and self.state['current_banlist_name'] in self.state['available_banlists']:
                            ban_data = await banlist_service.load_banlist(self.state['current_banlist_name'])
                            self.state['current_banlist_map'] = ban_data.get('cards', {})
                            self.state['current_banlist_type'] = ban_data.get('type', 'classical')
                            self.state['current_banlist_limit'] = ban_data.get('max_points', 100)

                        self.refresh_deck_area()
                        self.refresh_search_results()
                        self.render_header.refresh()
                    except Exception as e:
                        logger.error(f"Background banlist fetch failed: {e}")

                asyncio.create_task(fetch_missing_banlists())

            # Load default banlist
            # If current selection is invalid (e.g. file deleted), revert to None (No Banlist)
            if self.state['current_banlist_name'] and self.state['current_banlist_name'] not in self.state['available_banlists']:
                 self.state['current_banlist_name'] = None

            # Load the actual map if a banlist is selected
            if self.state['current_banlist_name']:
                 ban_data = await banlist_service.load_banlist(self.state['current_banlist_name'])
                 self.state['current_banlist_map'] = ban_data.get('cards', {})
                 self.state['current_banlist_type'] = ban_data.get('type', 'classical')
                 self.state['current_banlist_limit'] = ban_data.get('max_points', 100)
            else:
                 self.state['current_banlist_map'] = {}
                 self.state['current_banlist_type'] = 'classical'

            self.state.update(await ygo_service.get_filter_metadata(lang))

            # Load requested deck or session deck
            if self._initial_deck_param:
                req_file = (
                    self._initial_deck_param
                    if self._initial_deck_param.lower().endswith('.ydk')
                    else f"{self._initial_deck_param}.ydk"
                )
                await self.load_deck(req_file)
            elif self.state['current_deck_name']:
                candidate_file = f"{self.state['current_deck_name']}.ydk"
                if candidate_file in self.state['available_decks']:
                    await self.load_deck(candidate_file)

            # Apply initial filters
            await self.apply_filters()
            if self.filter_pane:
                self.filter_pane.update_options()

            # Refresh Deck Library once more with alt_art_map populated
            if self.alt_art_map:
                await self.library_view.refresh_data()

        except Exception as e:
            logger.error(f"Error loading initial data: {e}", exc_info=True)
            ui.notify(f"Error loading data: {e}", type='negative')
        finally:
            self.state['loading'] = False
            self._safe_refresh_topbar()
            self.render_header.refresh()
            self.refresh_search_results()

    async def load_deck(self, filename):
        try:
            await self.flush_pending_save()
            group = self.state['current_deck_group']
            deck = await run.io_bound(persistence.load_deck, filename, group)
            self.state['current_deck'] = deck
            name = filename[:-4] if filename.lower().endswith('.ydk') else filename
            self.state['current_deck_name'] = name
            self.state['test_hand_state'] = None

            persistence.save_ui_state({'deck_builder_last_deck': name})

            # Check for unknown cards
            unknown_ids = set()
            all_deck_ids = deck.main + deck.extra + deck.side
            for cid in all_deck_ids:
                if cid not in self.api_card_map and cid not in self.alt_art_map:
                    unknown_ids.add(cid)

            if unknown_ids:
                msg = f"Warning: {len(unknown_ids)} unknown cards found in deck: {', '.join(map(str, sorted(list(unknown_ids))[:5]))}"
                if len(unknown_ids) > 5:
                    msg += "..."
                ui.notify(msg, type='warning', timeout=0, close_button=True)

            self.refresh_deck_area()
            self.render_header.refresh()
            ui.notify(f"Loaded deck: {self.state['current_deck_name']}", type='positive')
        except Exception as e:
            logger.error(f"Error loading deck {filename}: {e}")
            ui.notify(f"Error loading deck: {e}", type='negative')

    def schedule_deck_save(self, delay: Optional[float] = None) -> None:
        """Coalesce rapid deck edits into a single non-blocking background disk write."""
        if not self.state['current_deck'] or not self.state['current_deck_name']:
            return

        wait_s = self._save_debounce_seconds if delay is None else max(0.0, float(delay))
        filename = f"{self.state['current_deck_name']}.ydk"
        group = self.state['current_deck_group']
        self._pending_save_payload = (copy.deepcopy(self.state['current_deck']), filename, group)
        try:  # the debounced save runs outside this UI event; keep its page for notifications
            self._save_client = ui.context.client
        except RuntimeError:
            pass

        if self._save_debounce_task is not None and not self._save_debounce_task.done():
            self._save_debounce_task.cancel()

        try:
            loop = asyncio.get_running_loop()
            self._save_debounce_task = loop.create_task(self._debounced_save_worker(wait_s))
        except RuntimeError:
            self._save_debounce_task = None

    async def _debounced_save_worker(self, wait_s: float) -> None:
        try:
            if wait_s > 0:
                await asyncio.sleep(wait_s)
        except asyncio.CancelledError:
            return
        await self._persist_pending_snapshot()

    async def _persist_pending_snapshot(self) -> None:
        payload = self._pending_save_payload
        self._pending_save_payload = None
        if not payload:
            return
        deck_copy, filename, group = payload
        try:
            await self._save_deck_copy(deck_copy, filename, group)
        except SaveConflictError:
            pass  # the dialog already explains it
        except Exception as e:
            logger.error(f"Error saving deck {filename}: {e}")
            ui.notify(f"Error saving deck: {error_text(e)}", type='negative')

    async def _save_deck_copy(self, deck_copy: Deck, filename: str, group: str) -> None:
        """Save a copy of the edited deck; changes made elsewhere since it was
        loaded (e.g. through the API) are merged, not overwritten (#585), and
        then shown in the editor."""
        sent = {"main": list(deck_copy.main), "extra": list(deck_copy.extra), "side": list(deck_copy.side)}
        log_key = self._changelog_key_for(filename, group)
        entries = self.pending_log.take(log_key)
        try:
            await run.io_bound(in_current_context(persistence.save_deck), deck_copy, filename, group)
        except BaseException as exc:
            self.pending_log.restore(entries)  # unsaved: no undo entry (#600)
            if not isinstance(exc, SaveConflictError):
                raise
            logger.warning(str(exc))
            client = getattr(self, '_save_client', None)
            try:
                if client is not None:
                    with client:
                        ask_deck_reload(exc)
                else:
                    ask_deck_reload(exc)
            except RuntimeError:  # page closed meanwhile
                pass
            raise
        self.pending_log.commit(entries)
        if entries:
            self._refresh_undo_button()
        live = self.state.get('current_deck')
        same_deck = (live is not None and f"{self.state.get('current_deck_name')}.ydk" == filename
                     and self.state.get('current_deck_group') == group)
        if same_deck and rebase_live_deck(live, sent, deck_copy):
            client = getattr(self, '_save_client', None)
            try:
                if client is not None:
                    with client:
                        ui.notify('Merged changes made elsewhere into this deck.', type='info')
                        self.refresh_deck_area()
                else:
                    ui.notify('Merged changes made elsewhere into this deck.', type='info')
                    self.refresh_deck_area()
            except RuntimeError as exc:  # page closed meanwhile
                logger.info(f"Deck merged but the page could not be refreshed: {exc}")

    def cancel_pending_save(self) -> None:
        """Cancel any pending debounced save without writing to disk (e.g., before deleting a deck)."""
        task = self._save_debounce_task
        self._save_debounce_task = None
        if task is not None and not task.done():
            task.cancel()
        self._pending_save_payload = None

    async def flush_pending_save(self) -> None:
        """Immediately flush any debounced deck save before switching/exporting/playtesting."""
        task = self._save_debounce_task
        self._save_debounce_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._pending_save_payload is not None:
            await self._persist_pending_snapshot()

    async def save_current_deck(self, notify: bool = True):
        if not self.state['current_deck'] or not self.state['current_deck_name']:
            return
        try:
            self.cancel_pending_save()

            filename = f"{self.state['current_deck_name']}.ydk"
            group = self.state['current_deck_group']
            await self._save_deck_copy(copy.deepcopy(self.state['current_deck']), filename, group)
            if notify:
                ui.notify('Deck saved.', type='positive')
                self.state['available_decks'] = await run.io_bound(persistence.list_decks, group)
                self.render_header.refresh()
        except SaveConflictError:
            pass  # the dialog already explains it
        except Exception as e:
            logger.error(f"Error saving deck: {e}")
            ui.notify(f"Error saving deck: {error_text(e)}", type='negative')

    def open_move_deck_dialog(self):
        """Open a picker for transferring the selected deck to another deck group."""
        if not self.state['current_deck'] or not self.state['current_deck_name']:
            ui.notify("No deck selected.", type='warning')
            return

        source_group = self.state['current_deck_group']
        destination_groups = [
            group for group in self.state['available_deck_groups']
            if group != source_group
        ]
        if not destination_groups:
            ui.notify("Create another deck group before moving this deck.", type='warning')
            return

        with ui.dialog() as d, ui.card().classes('w-[420px] max-w-full'):
            ui.label(f"Move '{self.state['current_deck_name']}'").classes('text-h6')
            ui.label(f"From deck group: {source_group}").classes('text-sm text-grey')
            destination_input = ui.select(
                {group: group for group in destination_groups},
                value=destination_groups[0],
                label='Destination Deck Group',
            ).classes('w-full')

            async def move():
                destination_group = destination_input.value
                if not destination_group:
                    ui.notify("Choose a destination deck group.", type='warning')
                    return

                filename = f"{self.state['current_deck_name']}.ydk"
                try:
                    await self.flush_pending_save()
                    await run.io_bound(
                        in_current_context(deck_library_service.move_deck),
                        filename,
                        source_group,
                        destination_group,
                    )
                    self.state['current_deck_group'] = destination_group
                    self.state['available_deck_groups'] = await run.io_bound(persistence.list_deck_groups)
                    self.state['available_decks'] = await run.io_bound(
                        persistence.list_decks,
                        destination_group,
                    )
                    persistence.save_ui_state({
                        'deck_builder_last_deck_group': destination_group,
                        'deck_builder_last_deck': self.state['current_deck_name'],
                    })
                    await self.load_deck(filename)
                    d.close()
                    ui.notify(f"Moved deck to {destination_group}.", type='positive')
                except FileExistsError:
                    ui.notify(
                        f"A deck named '{self.state['current_deck_name']}' already exists in {destination_group}.",
                        type='negative',
                    )
                except Exception as e:
                    logger.error("Error moving deck: %s", e, exc_info=True)
                    ui.notify(f"Error moving deck: {e}", type='negative')

            with ui.row().classes('w-full justify-end gap-2 q-mt-md'):
                ui.button('Cancel', on_click=d.close).props('flat')
                ui.button('Move', on_click=move).props('color=secondary')
        d.open()

    async def _add_deck(self, content: Union[Deck, str], name: str, group: str, *, next_free: bool = False) -> str:
        """Save a new deck, never over another one, and return its file name."""
        return await run.io_bound(in_current_context(deck_library_service.add_deck), content, name, group,
                                  next_free=next_free)

    async def create_new_deck(self, name: str, group: Optional[str] = None) -> bool:
        """Create an empty deck and open it. The page stays as it is if that fails."""
        if not name:
            return False
        group = group or self.state['current_deck_group']
        await self.flush_pending_save()
        new_deck = Deck(name=name)
        try:
            filename = await self._add_deck(new_deck, name, group)
        except FileExistsError as e:
            ui.notify(str(e), type='warning')
            return False
        except Exception as e:
            logger.error(f"Error creating deck: {e}", exc_info=True)
            ui.notify(f"Error creating deck: {error_text(e)}", type='negative')
            return False

        new_deck.name = filename[:-4]
        self.state['current_deck_group'] = group
        self.state['current_deck'] = new_deck
        self.state['current_deck_name'] = new_deck.name
        self.state['test_hand_state'] = None
        self.state['available_decks'] = await run.io_bound(persistence.list_decks, group)
        persistence.save_ui_state({'deck_builder_last_deck_group': group, 'deck_builder_last_deck': new_deck.name})
        ui.notify(f"Created deck: {new_deck.name}", type='positive')
        self.render_header.refresh()
        self.refresh_deck_area()
        return True

    async def _open_imported(self, filename: str, wanted: str, group: str) -> None:
        """Open a deck that was just imported into ``group`` and say if it got another name."""
        await self.flush_pending_save()
        self.state['current_deck_group'] = group
        persistence.save_ui_state({'deck_builder_last_deck_group': group})
        self.state['available_decks'] = await run.io_bound(persistence.list_decks, group)
        await self.load_deck(filename)
        await self.library_view.refresh_data()
        if filename == wanted:
            ui.notify(f"Imported deck: {filename[:-4]}", type='positive')
        else:
            ui.notify(f"There is already a deck '{wanted[:-4]}', so the new one was imported as '{filename[:-4]}'.",
                      type='warning')

    def _log_change(self, action: str, card_id: int, quantity: int, target_zone: str, from_zone: str = None):
        filename = self._changelog_deck_key()
        if not filename:
            return

        card_data = {
            'card_id': card_id,
            'target_zone': target_zone
        }
        if from_zone:
            card_data['from_zone'] = from_zone

        self.pending_log.log_change(filename, action, card_data, quantity)  # written once saved (#600)

    def _refresh_downstream_zones(self, changed_zone: str):
        """Refresh lower-priority zones so hierarchical ownership shading stays accurate."""
        if not self.state.get('reference_collection'):
            return
        if changed_zone == 'main':
            self.refresh_zone('extra')
            self.refresh_zone('side')
        elif changed_zone == 'extra':
            self.refresh_zone('side')

    async def add_card_to_deck(self, card_id: int, quantity: int, target: str):
        if not self.state['current_deck']:
            ui.notify("Please select or create a deck first.", type='warning')
            return

        deck = self.state['current_deck']
        target_list = getattr(deck, target)

        for _ in range(quantity):
            target_list.append(card_id)

        if target == 'main':
            self.state['test_hand_state'] = None

        self.schedule_deck_save()
        self._log_change('ADD', card_id, quantity, target)
        self.refresh_zone(target)
        self._refresh_downstream_zones(target)
        self.update_zone_headers()

    async def quick_add_card(
        self,
        card: ApiCard,
        requested_zone: str = 'auto',
        card_id_override: Optional[int] = None,
    ):
        """Quick-add a card using deck_analytics zone routing and copy-limit feedback."""
        if not self.state['current_deck']:
            ui.notify("Please select or create a deck first.", type='warning')
            return None

        route = resolve_target_zone(
            card,
            requested_zone=requested_zone,
            current_deck=self.state['current_deck'],
            banlist_map=self.state.get('current_banlist_map'),
            banlist_type=self.state.get('current_banlist_type', 'classical'),
            alt_art_map=self.alt_art_map,
        )
        effective_card_id = card_id_override if card_id_override is not None else card.id
        await self.add_card_to_deck(effective_card_id, 1, route.target_zone)
        if route.feedback:
            notify_type = 'warning' if (route.exceeds_limit or route.exceeds_zone_limit) else 'info'
            ui.notify(route.feedback, type=notify_type)
        return route

    def get_deck_breakdown(self) -> DeckBreakdown:
        """Compute live breakdown, curve, and ownership stats for the current deck."""
        return analyze_deck(
            self.state.get('current_deck'),
            self.api_card_map,
            collection=self.state.get('reference_collection'),
            reference_storage=self.state.get('reference_storage'),
            alt_art_map=self.alt_art_map,
        )

    def _sync_right_tab_visibility(self):
        active = self.state.get('active_right_tab', 'zones')
        if self.zones_panel is not None:
            self.zones_panel.set_visibility(active == 'zones')
        if self.hand_panel is not None:
            self.hand_panel.set_visibility(active == 'hand')
        if self.pull_panel is not None:
            self.pull_panel.set_visibility(active == 'pull')
        if self.empty_deck_banner is not None:
            self.empty_deck_banner.set_visibility(self.state.get('current_deck') is None)

    def set_right_tab(self, tab_name: str):
        """Switch persistent right-pane sub-view between 'zones', 'hand', and 'pull'."""
        if tab_name not in ('zones', 'hand', 'pull'):
            tab_name = 'zones'
        self.state['active_right_tab'] = tab_name
        if tab_name == 'hand' and self.state.get('test_hand_state') is None:
            deck = self.state.get('current_deck')
            if deck and deck.main:
                self.state['test_hand_state'] = draw_test_hand(deck.main, count=5)
        self._sync_right_tab_visibility()
        self._refresh_aux_panels()

    def new_test_hand(self, seed: Optional[int] = None) -> Optional[TestHandState]:
        """Draw a fresh 5-card opening test hand without mutating the deck."""
        deck = self.state.get('current_deck')
        if not deck or not deck.main:
            self.state['test_hand_state'] = None
            self._refresh_aux_panels()
            return None
        hand_state = draw_test_hand(deck.main, count=5, seed=seed)
        self.state['test_hand_state'] = hand_state
        self._refresh_aux_panels()
        return hand_state

    def draw_sixth_test_card(self) -> Optional[TestHandState]:
        """Draw the next card into the current test hand without mutating the deck."""
        hand_state = self.state.get('test_hand_state')
        if hand_state is None:
            hand_state = self.new_test_hand()
            if hand_state is None:
                return None
        updated, drawn = draw_next_card(hand_state)
        self.state['test_hand_state'] = updated
        if drawn is None:
            ui.notify('No cards remaining in Main Deck.', type='info')
        self._refresh_aux_panels()
        return updated

    def mulligan_current_test_hand(self, seed: Optional[int] = None) -> Optional[TestHandState]:
        """Reshuffle Main Deck into a fresh test hand without mutating the deck."""
        deck = self.state.get('current_deck')
        if not deck or not deck.main:
            self.state['test_hand_state'] = None
            self._refresh_aux_panels()
            return None
        updated = mulligan_test_hand(
            deck.main,
            previous_state=self.state.get('test_hand_state'),
            count=5,
            seed=seed,
        )
        self.state['test_hand_state'] = updated
        self._refresh_aux_panels()
        return updated

    def _refresh_aux_panels(self):
        """Safely refresh persistent sub-nav and active sub-panels if mounted."""
        if hasattr(self, 'render_right_subnav') and hasattr(self.render_right_subnav, 'refresh'):
            try:
                self.render_right_subnav.refresh()
            except Exception:
                pass
        if hasattr(self, 'render_test_hand_panel') and hasattr(self.render_test_hand_panel, 'refresh'):
            try:
                self.render_test_hand_panel.refresh()
            except Exception:
                pass
        if hasattr(self, 'render_pull_list_panel') and hasattr(self.render_pull_list_panel, 'refresh'):
            try:
                self.render_pull_list_panel.refresh()
            except Exception:
                pass

    async def remove_card_from_deck(self, card_id: int, target: str, card_element: ui.card = None, card_uid: str = None):
        if not self.state['current_deck']: return

        real_target = target
        if card_uid:
            try:
                # Find which deck-zone contains this card element (in case it was moved via drag-and-drop)
                zone_id = await ui.run_javascript(f"return document.getElementById('{card_uid}')?.closest('[id^=deck-]')?.id", timeout=1.0)
                if zone_id:
                    real_target = zone_id.replace('deck-', '')
            except Exception as e:
                logger.warning(f"Failed to detect card zone via JS: {e}")

        deck = self.state['current_deck']
        if not hasattr(deck, real_target): return

        target_list = getattr(deck, real_target)

        if card_id in target_list:
            target_list.remove(card_id)
            if real_target == 'main':
                self.state['test_hand_state'] = None
            self.schedule_deck_save()
            self._log_change('REMOVE', card_id, 1, real_target)

            if card_element:
                card_element.delete()
            else:
                self.refresh_zone(real_target)

            self._refresh_downstream_zones(real_target)
            self.update_zone_headers()

    async def apply_filters(self):
        source = self.state['all_api_cards']
        ref_col = self.state['reference_collection']
        owned_map = self._get_owned_card_obj_map()
        state = self.state
        text = (state['search_text'] or '').strip()
        search_scores: Dict[int, float] = {}
        if text:
            lang_code = (config_manager.get_language() or 'en').lower()
            active_search = self._get_gallery_search_service(source, lang_code)
            search_scores = active_search.search_card_scores(
                text,
                collection=ref_col,
                include_description=True,
                primary_language=lang_code,
            )
            if not search_scores:
                candidates = []
            elif len(self.api_card_map) == len(source) and all(cid in self.api_card_map for cid in search_scores):
                candidates = [self.api_card_map[cid] for cid in search_scores]
            else:
                candidates = [card for card in source if card.id in search_scores]
        else:
            candidates = source

        card_types = state['filter_card_type']
        if isinstance(card_types, str):
            card_types = [card_types]
        set_target = (state['filter_set'] or '').split('|')[0].strip().lower()
        rarity_target = (state['filter_rarity'] or '').lower()
        categories = state['filter_monster_category']
        level = int(state['filter_level']) if state['filter_level'] is not None else None
        atk_min, atk_max = state['filter_atk_min'], state['filter_atk_max']
        def_min, def_max = state['filter_def_min'], state['filter_def_max']
        own_min, own_max = state['filter_ownership_min'], state['filter_ownership_max']
        price_min, price_max = state['filter_price_min'], state['filter_price_max']
        conditions = set(state['filter_condition']) if ref_col else set()
        owned_language = state['filter_owned_lang'] if ref_col else ''
        atk_active = atk_min > 0 or atk_max < 5000
        def_active = def_min > 0 or def_max < 5000
        ownership_active = own_min > 0 or own_max < 100
        price_active = price_min > 0 or price_max < 1000
        result = []

        for card in candidates:
            # Search first because it normally eliminates nearly all cards.
            if text and card.id not in search_scores:
                continue
            if card_types and not any(card_type in card.type for card_type in card_types):
                continue
            if state['filter_attr'] and card.attribute != state['filter_attr']:
                continue
            if state['filter_monster_race'] and (
                "Monster" not in card.type or card.race != state['filter_monster_race']
            ):
                continue
            if state['filter_st_race'] and (
                ("Spell" not in card.type and "Trap" not in card.type)
                or card.race != state['filter_st_race']
            ):
                continue
            if state['filter_archetype'] and card.archetype != state['filter_archetype']:
                continue
            if set_target and not any(
                set_target in (card_set.set_name or '').lower()
                or set_target in (card_set.set_code or '').lower()
                for card_set in card.card_sets
            ):
                continue
            if rarity_target and not any(
                rarity_target == (card_set.set_rarity or '').lower()
                for card_set in card.card_sets
            ):
                continue
            if categories and not any(card.matches_category(category) for category in categories):
                continue
            if level is not None and card.level != level:
                continue
            if atk_active and (card.atk is None or not atk_min <= int(card.atk) <= atk_max):
                continue
            if def_active and (card.def_ is None or not def_min <= int(card.def_) <= def_max):
                continue

            owned_card = owned_map.get(card.id)
            owned_quantity = owned_card.total_quantity if owned_card else 0
            if state['only_owned'] and ref_col and not owned_card:
                continue
            if ownership_active and not own_min <= owned_quantity <= own_max:
                continue

            if conditions or owned_language:
                condition_match = not conditions
                language_match = not owned_language
                if owned_card:
                    for variant in owned_card.variants:
                        for entry in variant.entries:
                            if entry.quantity <= 0:
                                continue
                            if conditions and entry.condition in conditions:
                                condition_match = True
                            if owned_language and entry.language == owned_language:
                                language_match = True
                            if condition_match and language_match:
                                break
                        if condition_match and language_match:
                            break
                if not condition_match or not language_match:
                    continue

            if price_active:
                try:
                    price = float(card.card_prices[0].tcgplayer_price or 0) if card.card_prices else 0.0
                except (TypeError, ValueError):
                    price = 0.0
                if not price_min <= price <= price_max:
                    continue

            result.append(card)

        def get_quantity(card):
            owned_card = owned_map.get(card.id)
            return owned_card.total_quantity if owned_card else 0

        def get_price(card):
            if not card.card_prices:
                return 0.0
            try:
                return float(card.card_prices[0].tcgplayer_price or 0)
            except (TypeError, ValueError):
                return 0.0

        key = state['sort_by']
        reverse = state['sort_descending']

        if key == 'Name':
            if search_scores and not reverse:
                result.sort(key=lambda card: (-search_scores.get(card.id, 0.0), card.name))
            else:
                result.sort(key=lambda card: card.name, reverse=reverse)
        elif key == 'ATK':
            result.sort(key=lambda card: card.atk or -1, reverse=reverse)
        elif key == 'DEF':
            result.sort(key=lambda card: card.def_ or -1, reverse=reverse)
        elif key == 'Level':
            result.sort(key=lambda card: card.level or -1, reverse=reverse)
        elif key == 'Newest':
            result.sort(key=lambda card: card.id, reverse=reverse)
        elif key == 'Price':
            result.sort(key=get_price, reverse=reverse)
        elif key == 'Quantity':
            result.sort(key=get_quantity, reverse=reverse)
        elif key == 'Set Code':
            result.sort(
                key=lambda card: card.card_sets[0].set_code if card.card_sets else "",
                reverse=reverse,
            )

        state['filtered_items'] = result
        state['page'] = 1
        state['extra_loaded_pages'] = 0
        self.update_pagination()
        await self.prepare_current_page_images()
        self.refresh_search_results()

    def update_pagination(self):
        count = len(self.state['filtered_items'])
        self.state['total_pages'] = (count + self.state['page_size'] - 1) // self.state['page_size']

    async def prepare_current_page_images(self):
        start = (self.state['page'] - 1) * self.state['page_size']
        span = (1 + self.state.get('extra_loaded_pages', 0)) * self.state['page_size']
        end = min(start + span, len(self.state['filtered_items']))
        items = self.state['filtered_items'][start:end]
        if not items: return

        url_map = {}
        for card in items:
             if card.card_images:
                 url_map[card.card_images[0].id] = card.card_images[0].image_url_small

        if url_map:
             await image_manager.download_batch(url_map, concurrency=5)

    async def reset_filters(self):
        self.state.update({
            'search_text': '',
            'filter_set': '',
            'filter_rarity': '',
            'filter_attr': '',
            'filter_card_type': ['Monster', 'Spell', 'Trap'],
            'filter_condition': [],
            'filter_monster_race': '',
            'filter_st_race': '',
            'filter_archetype': '',
            'filter_monster_category': [],
            'filter_level': None,
            'filter_atk_min': 0, 'filter_atk_max': 5000,
            'filter_def_min': 0, 'filter_def_max': 5000,
            'filter_ownership_min': 0, 'filter_ownership_max': 100,
            'filter_price_min': 0.0, 'filter_price_max': 1000.0,
            'filter_owned_lang': '',
            'only_owned': False
        })
        if self.filter_pane: self.filter_pane.reset_ui_elements()
        await self.apply_filters()

    def open_new_group_dialog(self):
        with ui.dialog() as d, ui.card():
            ui.label('Create New Deck Group').classes('text-h6')
            name_input = ui.input('Group Name')

            async def create():
                try:
                    name = persistence.normalize_deck_group(name_input.value)
                except ValueError:
                    ui.notify("Invalid group name.", type='warning')
                    return

                # Check duplicates (case-insensitive) after sanitizing, so "Group/1" and "Group1" collide.
                existing = {g.lower() for g in self.state['available_deck_groups']}
                if name.lower() in existing:
                    ui.notify("Group already exists!", type='warning')
                    return

                await self.flush_pending_save()
                try:
                    name = await run.io_bound(in_current_context(deck_library_service.create_folder), name)
                except (OSError, ValueError) as e:
                    ui.notify(f"Error creating group: {error_text(e)}", type='negative')
                    return

                self.state['available_deck_groups'] = persistence.list_deck_groups()
                self.state['current_deck_group'] = name
                persistence.save_ui_state({'deck_builder_last_deck_group': name})
                self.state['available_decks'] = []
                self.state['current_deck'] = None
                self.state['current_deck_name'] = None
                persistence.save_ui_state({'deck_builder_last_deck': None})

                self.refresh_deck_area()
                self.render_header.refresh()
                d.close()
                ui.notify(f"Created group: {name}", type='positive')

            ui.button('Create', on_click=create).props('color=positive')
        d.open()

    def open_new_deck_dialog(
        self,
        target_folder: Optional[str] = None,
        initial_tab: str = 'new',
        open_in_editor: bool = True,
    ):
        groups = list(self.state.get('available_deck_groups') or ['main'])
        if 'main' not in groups:
            groups.insert(0, 'main')
        chosen_folder = target_folder or self.state.get('current_deck_group') or 'main'
        if chosen_folder not in groups:
            groups.append(chosen_folder)
        folder_options = {g: ('Main (Root)' if g == 'main' else g) for g in groups}

        with ui.dialog() as d, ui.card().classes('w-[600px] max-w-[95vw]'):
             ui.label('Create or Import Deck').classes('text-h6')
             folder_select = ui.select(
                 folder_options,
                 value=chosen_folder,
                 label='Target Folder',
             ).props('dense outlined dark').classes('w-full q-mb-sm')
             with ui.tabs().classes('w-full') as tabs:
                 t_new = ui.tab('New Empty')
                 t_import = ui.tab('Import .ydk')
                 t_url = ui.tab('Import from URL')
             initial_panel = t_import if initial_tab == 'import' else (t_url if initial_tab == 'url' else t_new)
             with ui.tab_panels(tabs, value=initial_panel).classes('w-full'):
                 with ui.tab_panel(t_new):
                     name_input = ui.input('Deck Name').classes('w-full')
                     async def create():
                         if not await self.create_new_deck(name_input.value, folder_select.value or 'main'):
                             return
                         await self.library_view.refresh_data()
                         d.close()
                         if open_in_editor and self.state.get('current_deck'):
                             await self.set_workspace('editor')
                     ui.button('Create', on_click=create).props('color=positive').classes('w-full q-mt-md')
                 with ui.tab_panel(t_import):
                     ui.label('Select .ydk file').classes('text-sm text-grey')
                     async def handle_upload(e):
                         try:
                             f_obj = None
                             if hasattr(e, 'content'): f_obj = e.content
                             elif hasattr(e, 'file'): f_obj = e.file
                             if not f_obj: raise Exception("Could not find file content")

                             content = (await f_obj.read()).decode('utf-8')

                             raw_name = None
                             if hasattr(e, 'name'): raw_name = e.name
                             elif hasattr(f_obj, 'name'): raw_name = f_obj.name
                             elif hasattr(f_obj, 'filename'): raw_name = f_obj.filename

                             if not raw_name: raise Exception("Could not determine filename")

                             wanted = persistence.new_deck_filename(os.path.basename(raw_name))
                             group = folder_select.value or self.state['current_deck_group'] or 'main'
                             filename = await self._add_deck(content, wanted, group, next_free=True)
                             await self._open_imported(filename, wanted, group)
                             d.close()
                             if open_in_editor:
                                 await self.set_workspace('editor')
                         except Exception as ex:
                             logger.error(f"Error importing deck: {ex}", exc_info=True)
                             ui.notify(f"Error importing: {error_text(ex)}", type='negative')
                     ui.upload(on_upload=handle_upload, auto_upload=True).props('accept=.ydk').classes('w-full')
                 with ui.tab_panel(t_url):
                     ui.label('Enter YGOPRODeck URL').classes('text-sm text-grey')
                     url_input = ui.input('URL').classes('w-full')

                     async def import_url():
                         url = url_input.value
                         if not url: return

                         n = ui.notification(f'Importing deck from {url}...', type='info', spinner=True, timeout=None)
                         try:
                             deck = await fetch_ygoprodeck_deck(url)
                             if deck:
                                 group = folder_select.value or self.state['current_deck_group'] or 'main'
                                 wanted = persistence.new_deck_filename(deck.name)
                                 filename = await self._add_deck(deck, wanted, group, next_free=True)
                                 await self._open_imported(filename, wanted, group)

                                 n.dismiss()
                                 d.close()
                                 if open_in_editor:
                                     await self.set_workspace('editor')
                             else:
                                 n.dismiss()
                                 ui.notify("Failed to parse deck.", type='negative')
                         except Exception as ex:
                             n.dismiss()
                             logger.error(f"Error importing deck from URL: {ex}", exc_info=True)
                             ui.notify(f"Error importing: {error_text(ex)}", type='negative')

                     ui.button('Import', on_click=import_url).props('color=accent').classes('w-full q-mt-md')
        d.open()

    @ui.refreshable
    def render_header(self):
        with ui.row().classes('oy-deck-builder-header w-full items-center gap-4 q-mb-md'):
            page_header('Deck Builder', 'Build decks straight from the cards you own.').classes('mr-2')

            deck_groups = list(self.state['available_deck_groups'] or ['main'])
            if self.state['current_deck_group'] not in deck_groups:
                deck_groups.append(self.state['current_deck_group'])
            group_options = {g: g for g in deck_groups}

            async def on_group_change(e):
                if e.value:
                    await self.flush_pending_save()
                    self.state['current_deck_group'] = e.value
                    persistence.save_ui_state({'deck_builder_last_deck_group': e.value})
                    self.state['available_decks'] = await run.io_bound(persistence.list_decks, e.value)

                    # Auto-select the first deck in the new group, or None
                    if self.state['available_decks']:
                        next_deck = self.state['available_decks'][0]
                        await self.load_deck(next_deck)
                    else:
                        self.state['current_deck'] = None
                        self.state['current_deck_name'] = None
                        self.state['test_hand_state'] = None
                        persistence.save_ui_state({'deck_builder_last_deck': None})
                        self.refresh_deck_area()
                        self.render_header.refresh()

            selected_group = self.state['current_deck_group']
            ui.select(group_options, value=selected_group, label='Deck Group', on_change=on_group_change).classes('min-w-[140px]')

            deck_options = {f: f.replace('.ydk', '') for f in self.state['available_decks']}

            async def on_deck_change(e):
                if e.value:
                    await self.load_deck(e.value)

            selected = f"{self.state['current_deck_name']}.ydk" if self.state['current_deck_name'] else None
            if selected and selected not in deck_options: selected = None
            ui.select(deck_options, value=selected, label='Current Deck', on_change=on_deck_change).classes('min-w-[190px]')

            ui.button('New / Import', icon='add', on_click=self.open_new_deck_dialog).props(
                'dense no-caps color=secondary'
            ).tooltip('Create New Deck or Import .ydk / URL')

            async def save_deck_as():
                if not self.state['current_deck']:
                    ui.notify("No deck loaded.", type='warning')
                    return

                with ui.dialog() as d, ui.card():
                    ui.label('Save Deck As').classes('text-h6')
                    name_input = ui.input('New Name', value=self.state['current_deck_name'])
                    group_input = ui.select(
                        {group: group for group in self.state['available_deck_groups']},
                        value=self.state['current_deck_group'],
                        label='Deck Group',
                    ).classes('w-full')
                    async def save():
                        name = name_input.value
                        if not name: return

                        group = group_input.value
                        if not group:
                            ui.notify("Choose a deck group.", type='warning')
                            return

                        live = self.state['current_deck']
                        unsaved = self._pending_save_payload is not None
                        try:
                            self.cancel_pending_save()
                            saved = copy.deepcopy(live)
                            sent = {"main": list(saved.main), "extra": list(saved.extra), "side": list(saved.side)}
                            name = (await self._add_deck(saved, name, group))[:-4]

                            # Switch to new deck
                            rebase_live_deck(live, sent, saved)
                            self.state['current_deck_group'] = group
                            self.state['current_deck_name'] = name
                            live.name = name
                            self.state['available_decks'] = await run.io_bound(persistence.list_decks, group)
                            persistence.save_ui_state({
                                'deck_builder_last_deck_group': group,
                                'deck_builder_last_deck': name,
                            })

                            self.render_header.refresh()
                            d.close()
                            ui.notify(f"Saved deck as: {name}", type='positive')
                        except Exception as e:
                            if unsaved:  # they still belong to the deck that is open
                                self.schedule_deck_save()
                            logger.error(f"Error saving deck: {e}")
                            ui.notify(str(e) if isinstance(e, FileExistsError) else f"Error saving: {error_text(e)}",
                                      type='negative')

                    ui.button('Save', on_click=save).props('color=secondary')
                d.open()

            col_options = {None: 'None (All Owned)'}
            for f in self.state['available_collections']:
                col_options[f] = f.replace('.json', '')

            async def on_col_change(e):
                val = e.value
                persistence.save_ui_state({'deck_builder_last_collection': val})
                self.state['reference_collection_name'] = val
                self.state['reference_storage'] = None # Reset storage filter
                if val:
                     self.state['reference_collection'] = await run.io_bound(persistence.load_collection, val)
                else:
                     self.state['reference_collection'] = None
                self._invalidate_owned_map_cache()
                self._get_filtered_owned_map()

                self.render_header.refresh() # Update storage options
                await self.apply_filters()
                self.refresh_deck_area()

            curr_col_file = self.state.get('reference_collection_name')
            if curr_col_file and curr_col_file not in col_options: curr_col_file = None
            ui.select(col_options, value=curr_col_file, label='Reference Collection', on_change=on_col_change).classes('min-w-[180px]')

            # Storage Dropdown
            storage_options = {None: 'All Storage'}
            ref_col = self.state['reference_collection']
            if ref_col:
                storage_options['__UNASSIGNED__'] = 'Unassigned'
                storages = set()
                for card in ref_col.cards:
                     for var in card.variants:
                          for entry in var.entries:
                               if entry.storage_location:
                                   storages.add(entry.storage_location)

                for s in sorted(list(storages)):
                    storage_options[s] = s

            # Ensure current value is valid
            curr_storage = self.state.get('reference_storage')
            if curr_storage and curr_storage not in storage_options:
                 curr_storage = None
                 self.state['reference_storage'] = None

            async def on_storage_change(e):
                 self.state['reference_storage'] = e.value
                 self._invalidate_owned_map_cache()
                 self._get_filtered_owned_map()
                 self.refresh_deck_area()

            ui.select(storage_options, value=curr_storage, label='Reference Storage', on_change=on_storage_change) \
                .classes('min-w-[140px]').bind_visibility_from(self.state, 'reference_collection')

            ui.space()

            # Banlist Selection
            banlist_options = {None: 'No Banlist'}
            for b in sorted(self.state['available_banlists'], reverse=True): # Newest first
                banlist_options[b] = b

            # Ensure current value is in options to prevent 'Invalid value' error
            # This handles the initial load state where available_banlists might be empty
            curr_ban = self.state['current_banlist_name']
            if curr_ban is not None and curr_ban not in banlist_options:
                banlist_options[curr_ban] = curr_ban

            async def on_banlist_change(e):
                val = e.value
                persistence.save_ui_state({'deck_builder_last_banlist': val})
                self.state['current_banlist_name'] = val
                if val:
                     ban_data = await banlist_service.load_banlist(val)
                     self.state['current_banlist_map'] = ban_data.get('cards', {})
                     self.state['current_banlist_type'] = ban_data.get('type', 'classical')
                     self.state['current_banlist_limit'] = ban_data.get('max_points', 100)
                else:
                     self.state['current_banlist_map'] = {}
                     self.state['current_banlist_type'] = 'classical'

                self.refresh_deck_area()
                self.refresh_search_results()
                self.render_header.refresh() # Update header for points display

            async def fetch_banlists():
                n = ui.notification('Fetching banlists...', type='info', spinner=True, timeout=None)
                try:
                    await banlist_service.fetch_default_banlists()
                    self.state['available_banlists'] = banlist_service.get_banlists()
                    self.render_header.refresh()
                    n.dismiss()
                    if banlist_service.problems:
                        ui.notify('Not everything was updated: ' + '; '.join(banlist_service.problems), type='warning')
                    else:
                        ui.notify('Banlists updated.', type='positive')
                except Exception as e:
                    n.dismiss()
                    ui.notify(f'Failed to fetch banlists: {e}', type='negative')

            async def save_banlist_as():
                with ui.dialog() as d, ui.card():
                    ui.label('Save Banlist As').classes('text-h6')
                    name_input = ui.input('New Name')
                    async def save():
                        if not name_input.value: return
                        await banlist_service.save_banlist(
                            name_input.value,
                            self.state['current_banlist_map'],
                            banlist_type=self.state['current_banlist_type'],
                            max_points=self.state['current_banlist_limit']
                        )
                        self.state['available_banlists'] = banlist_service.get_banlists()
                        self.state['current_banlist_name'] = name_input.value
                        self.render_header.refresh()
                        d.close()
                        ui.notify(f"Saved banlist: {name_input.value}", type='positive')

                    ui.button('Save', on_click=save).props('color=secondary')
                d.open()

            ui.select(banlist_options, value=curr_ban, label='Banlist', on_change=on_banlist_change).classes('min-w-[140px]')

            # Undo Button
            has_history = False
            deck_filename = self._changelog_deck_key()
            if deck_filename:
                 last = self.deck_changelog_manager.get_last_change(deck_filename)
                 has_history = last is not None

            undo_btn = ui.button('Undo', icon='undo', on_click=self.undo_last_action).props('outline dense no-caps color=white')
            if not has_history:
                 undo_btn.disable()
                 undo_btn.classes('opacity-50')
            else:
                 with undo_btn: ui.tooltip('Undo Last Action')

            # Decluttered secondary actions menu (fixes duplicate save_as icons)
            with ui.button('Deck Actions', icon='more_horiz').props('outline dense no-caps color=white') as actions_btn:
                actions_btn.tooltip('Save, move, export, banlist, and delete actions')
                with ui.menu():
                    ui.menu_item('Save Deck', on_click=self.save_current_deck)
                    ui.menu_item('Save Deck As…', on_click=save_deck_as)
                    ui.menu_item('Move Deck to Group…', on_click=self.open_move_deck_dialog)
                    ui.menu_item('New Deck Group…', on_click=self.open_new_group_dialog)
                    ui.separator()
                    ui.menu_item('Export Deck / Missing Cards…', on_click=self.open_export_dialog)
                    ui.menu_item('Open Storage Pull-List Dialog', on_click=self.open_pull_list_dialog)
                    ui.separator()
                    ui.menu_item('Fetch Latest Banlists', on_click=fetch_banlists)
                    ui.menu_item('Save Banlist As…', on_click=save_banlist_as)
                    ui.separator()
                    ui.menu_item('Delete Deck', on_click=self.delete_current_deck).classes('text-red-400')

            # Points Display (Genesys)
            if self.state['current_banlist_type'] == 'genesys' and self.state['current_banlist_name']:
                points = self.calculate_genesys_points()
                max_points = self.state['current_banlist_limit']
                text_color = 'text-red-400' if points > max_points else 'text-white'

                with ui.row().classes(f'items-center gap-1 px-3 py-1 bg-gray-800 rounded {text_color} border border-gray-700'):
                    ui.icon('star', color='yellow-600')
                    ui.label(f"Points: {points} / {max_points}").classes('font-bold')

    def _render_ban_icon(self, card_id: int):
        base_id = self._resolve_card_id(card_id)
        status = self.state['current_banlist_map'].get(str(base_id))
        if not status: return

        # Only render star icons for Genesys type AND if status is digit
        if self.state['current_banlist_type'] == 'genesys':
             if status.isdigit():
                 with ui.element('div').classes('absolute top-1 left-1 z-10 pointer-events-none'):
                     with ui.element('div').classes('flex items-center justify-center bg-white rounded px-1 shadow-sm border border-yellow-600 h-5'):
                         ui.icon('star', color='yellow-600').classes('text-xs')
                         ui.label(status).classes('text-xs font-bold text-black ml-0.5 leading-none')
        else:
             # Classical icons
             with ui.element('div').classes('absolute top-1 left-1 z-10 pointer-events-none'):
                 if status in ["Forbidden", "Banned"]:
                     ui.icon('block', color='red').classes('text-xl bg-white rounded-full shadow-sm')
                 elif status == "Limited":
                     with ui.element('div').classes('w-5 h-5 rounded-full bg-orange-600 text-white flex items-center justify-center font-bold text-xs border border-white shadow-sm'):
                         ui.label('1')
                 elif status == "Semi-Limited":
                     with ui.element('div').classes('w-5 h-5 rounded-full bg-yellow-500 text-black flex items-center justify-center font-bold text-xs border border-white shadow-sm'):
                         ui.label('2')

    def _get_attribute_color(self, attribute: str) -> str:
        attr_map = {
            'LIGHT': 'yellow-500',
            'DARK': 'purple-500',
            'FIRE': 'red-500',
            'WATER': 'blue-500',
            'EARTH': 'amber-700',
            'WIND': 'green-500',
            'DIVINE': 'yellow-300'
        }
        return attr_map.get(attribute, 'gray-400')

    def _get_attribute_icon(self, attribute: str) -> str:
        attr_map = {
            'LIGHT': 'light_mode',
            'DARK': 'dark_mode',
            'FIRE': 'local_fire_department',
            'WATER': 'water_drop',
            'EARTH': 'landscape',
            'WIND': 'air',
            'DIVINE': 'auto_awesome'
        }
        return attr_map.get(attribute, 'help_outline')

    def _get_type_icon(self, type_str: str) -> str:
        if "Spell" in type_str: return "auto_fix_high"
        if "Trap" in type_str: return "change_history"
        return "help_outline"

    def _get_card_storage_locations(self, card_id: int) -> List[tuple[str, str, int]]:
        """Return owned quantities grouped by printing and storage for the hover overlay."""
        collection = self.state.get('reference_collection')
        if not collection:
            return []

        for collection_card in collection.cards:
            if collection_card.card_id != card_id:
                continue

            locations: Dict[tuple[str, str], int] = {}
            for variant in collection_card.variants:
                variant_name = f"{variant.set_code} ({variant.rarity})"
                for entry in variant.entries:
                    if entry.quantity <= 0:
                        continue
                    location = entry.storage_location or 'Unsorted'
                    key = (variant_name, location)
                    locations[key] = locations.get(key, 0) + entry.quantity

            return [
                (variant_name, location, quantity)
                for (variant_name, location), quantity in sorted(locations.items())
            ]

        return []

    def _setup_card_tooltip(self, card: ApiCard, specific_image_id: int = None):
        if not card: return

        storage_locations = self._get_card_storage_locations(card.id)

        if specific_image_id:
            img_id = specific_image_id
        else:
            img_id = card.get_best_image_id()

        # Determine URL for this specific image ID
        target_img = next((i for i in card.card_images if i.id == img_id), None)
        if not target_img and card.card_images:
             target_img = card.card_images[0]

        high_res_url = target_img.image_url if target_img else None
        low_res_url = target_img.image_url_small if target_img else None

        # Check local high-res existence immediately
        is_local = image_manager.image_exists(img_id, high_res=True)
        # Use low res for tooltip speed, high res if available locally
        initial_src = f"/images/{img_id}.jpg" if image_manager.image_exists(img_id) else (low_res_url or high_res_url)
        if is_local:
            initial_src = f"/images/{img_id}_high.jpg"

        # New Detailed Overlay Tooltip
        with ui.tooltip().classes('bg-transparent shadow-none border-none p-0 overflow-visible z-[9999] max-w-none') \
                         .props('style="max-width: none" delay=10') as tooltip:

            with ui.row().classes('w-[600px] border border-gray-700 p-3 shadow-2xl rounded-lg gap-4 items-start') \
                    .style('background: var(--oy-ink);'):
                # Left Column: Image
                with ui.column().classes('w-[180px] shrink-0'):
                     ui.image(initial_src).classes('w-full rounded shadow-md')

                # Right Column: Details
                with ui.column().classes('flex-grow gap-1 text-white'):
                    # Header Row
                    with ui.row().classes('w-full justify-between items-start'):
                        ui.label(card.name).classes('text-lg font-bold leading-tight')

                        # Type Info (Top Right)
                        with ui.column().classes('items-end gap-0'):
                            ui.label(card.type).classes('text-xs font-bold text-gray-300')
                            if "Monster" in card.type:
                                # Attribute
                                color = self._get_attribute_color(card.attribute)
                                icon = self._get_attribute_icon(card.attribute)
                                with ui.row().classes('items-center gap-1'):
                                    ui.label(card.attribute).classes(f'text-xs font-bold text-{color}')
                                    ui.icon(icon, color=color).classes('text-sm')
                            else:
                                # Spell/Trap Property
                                # For Spells/Traps, race usually holds property (Normal, Continuous, etc.)
                                icon = self._get_type_icon(card.type)
                                with ui.row().classes('items-center gap-1'):
                                    ui.label(card.race).classes('text-xs font-bold text-gray-400')
                                    if card.race != "Normal": # Normal Spells usually don't have an icon besides the spell symbol
                                         # Map properties if needed, or just use generic
                                         pass
                                    ui.icon(icon).classes('text-sm text-gray-400')

                    # Stats Row (Monsters)
                    if "Monster" in card.type:
                         with ui.row().classes('w-full items-center gap-4 text-sm font-bold mt-1'):
                             # Level / Rank / Link
                             if "Link" in card.type:
                                 ui.label(f"LINK-{card.linkval}").classes('text-blue-400')
                                 if card.linkmarkers:
                                     ui.label(f"Markers: {', '.join(card.linkmarkers)}").classes('text-xs text-gray-400 font-normal')
                             elif "Xyz" in card.type:
                                 with ui.row().classes('items-center gap-1'):
                                     ui.label(f"Rank {card.level}").classes('text-black bg-white px-1 rounded')
                             else:
                                 with ui.row().classes('items-center gap-1'):
                                     ui.icon('star', color='yellow-500').classes('text-sm')
                                     ui.label(f"Level {card.level}").classes('text-yellow-500')

                             # ATK / DEF
                             with ui.row().classes('items-center gap-2 ml-auto'):
                                 ui.label(f"ATK/{card.atk}").classes('text-red-400')
                                 if "Link" not in card.type:
                                     ui.label(f"DEF/{card.def_}").classes('text-blue-400')

                             # Scale
                             if "Pendulum" in card.type:
                                  with ui.row().classes('items-center gap-1'):
                                     ui.icon('swap_vert', color='blue-300').classes('text-sm')
                                     ui.label(f"Scale {card.scale}").classes('text-blue-300')

                    ui.separator().classes('my-2 bg-gray-700')

                    # Description
                    # Truncate if too long? Or scroll? Tooltips shouldn't scroll usually.
                    # Let's limit height and ellipsis if needed, or just let it grow (but max height).
                    with ui.scroll_area().classes('w-full h-[150px] pr-2'):
                         ui.markdown(card.desc).classes('text-xs text-gray-300 leading-relaxed whitespace-pre-wrap')

                    if storage_locations:
                        ui.separator().classes('my-2 bg-gray-700')
                        with ui.column().classes('w-full gap-1'):
                            with ui.row().classes('items-center gap-1'):
                                ui.icon('inventory_2').classes('text-sm oy-text-accent')
                                ui.label('Storage').classes('text-xs font-bold oy-text-accent')
                            for variant_name, location, quantity in storage_locations:
                                with ui.row().classes('w-full justify-between gap-2 text-xs'):
                                    ui.label(variant_name).classes('text-gray-300')
                                    ui.label(f'{quantity} × {location}').classes('oy-text-muted text-right')

                    ui.separator().classes('my-2 bg-gray-700')

                    # Footer: Prices
                    with ui.row().classes('w-full justify-end items-center gap-4 text-xs'):
                         if card.card_prices:
                             p = card.card_prices[0]

                             if p.cardmarket_price:
                                 with ui.row().classes('items-center gap-1'):
                                     ui.icon('edit_document', color='blue-400').classes('text-sm')
                                     ui.label(f"€{p.cardmarket_price}").classes('text-blue-400 font-bold')

                             if p.tcgplayer_price:
                                 with ui.row().classes('items-center gap-1'):
                                     ui.icon('flash_on', color='yellow-500').classes('text-sm')
                                     ui.label(f"${p.tcgplayer_price}").classes('text-yellow-500 font-bold')

            # Trigger download on show if needed
            if not is_local and high_res_url:
                async def ensure_high():
                    # Check again to avoid redundant downloads
                    if not image_manager.image_exists(img_id, high_res=True):
                         await image_manager.ensure_image(img_id, high_res_url, high_res=True)

                tooltip.on('show', ensure_high)

    def refresh_search_results(self):
        if not self.search_results_container: return
        self.search_results_container.clear()
        with self.search_results_container:
            # Header is now static in build_ui

            total_items = len(self.state['filtered_items'])
            start = (self.state['page'] - 1) * self.state['page_size']
            span = (1 + self.state.get('extra_loaded_pages', 0)) * self.state['page_size']
            end = min(start + span, total_items)
            items = self.state['filtered_items'][start:end]

            with ui.row().classes('w-full items-center justify-between q-mb-xs px-2'):
                range_label = f"{start+1}-{end} of {total_items}" if total_items else "0 of 0"
                ui.label(range_label).classes('text-xs text-grey')
                with ui.row().classes('gap-1'):
                     async def change_page(delta):
                         new_p = max(1, min(max(1, self.state['total_pages']), self.state['page'] + delta))
                         if new_p != self.state['page']:
                             self.state['page'] = new_p
                             self.state['extra_loaded_pages'] = 0
                             await self.prepare_current_page_images()
                             self.refresh_search_results()
                     ui.button(icon='chevron_left', on_click=lambda: change_page(-1)).props('flat dense color=white')
                     ui.button(icon='chevron_right', on_click=lambda: change_page(1)).props('flat dense color=white')

            with ui.scroll_area().classes('w-full flex-grow border border-gray-800 rounded p-2'):
                if not items:
                    with ui.column().classes('oy-empty-state w-full py-8'):
                        ui.icon('search_off', size='md').classes('oy-text-faint')
                        ui.label('No matching cards').classes('text-sm font-semibold text-white')
                        ui.label('Try a different search term or reset active filters.').classes('text-xs oy-text-muted')
                    return

                # Reuse O(1) cached ownership map
                owned_map = self._get_filtered_owned_map()

                with ui.grid(columns='repeat(auto-fill, minmax(120px, 1fr))').classes('w-full gap-2').props('id="gallery-list"'):
                    for card in items:
                         img_id = card.get_best_image_id()
                         img_src = f"/images/{img_id}.jpg" if image_manager.image_exists(img_id) else (card.card_images[0].image_url_small if card.card_images else None)

                         owned_qty = owned_map.get(card.id, 0)
                         primary_zone = 'extra' if card.is_extra_deck else 'main'
                         primary_label = '+E' if card.is_extra_deck else '+M'

                         with ui.card().classes('p-0 cursor-pointer hover:scale-105 transition-transform border border-gray-800 w-full h-full select-none flex flex-col justify-between') \
                            .props(f'data-id="{card.id}"') \
                            .on('click', lambda c=card: self.open_deck_builder_wrapper(c)):

                             with ui.element('div').classes('relative w-full aspect-[2/3]'):
                                 ui.image(img_src).classes('w-full h-full object-cover')
                                 if owned_qty > 0:
                                     ui.label(f"{owned_qty}").classes('absolute top-1 right-1 bg-accent text-dark font-bold px-2 rounded-full text-xs')

                                 self._render_ban_icon(card.id)

                             with ui.column().classes('p-1 gap-0 w-full'):
                                 ui.label(card.name).classes('text-[10px] font-bold w-full leading-tight line-clamp-2 text-wrap h-6 select-none')
                                 ui.label(card.type).classes('text-[9px] oy-text-muted truncate w-full select-none')

                             with ui.row().classes('w-full gap-1 px-1 pb-1 pt-0.5 flex-nowrap'):
                                 ui.button(
                                     primary_label,
                                     on_click=lambda _=None, c=card, z=primary_zone: self.quick_add_card(c, z),
                                 ).props(
                                     f'dense no-caps size=xs color=secondary aria-label="Add {card.name} to {primary_zone} deck"'
                                 ).classes('oy-quick-add-btn flex-1').on('click.stop', lambda: None)
                                 ui.button(
                                     '+S',
                                     on_click=lambda _=None, c=card: self.quick_add_card(c, 'side'),
                                 ).props(
                                     f'dense outline no-caps size=xs color=white aria-label="Add {card.name} to side deck"'
                                 ).classes('oy-quick-add-btn flex-1').on('click.stop', lambda: None)

                             self._setup_card_tooltip(card)

                if end < total_items:
                    async def load_more():
                        self.state['extra_loaded_pages'] = self.state.get('extra_loaded_pages', 0) + 1
                        await self.prepare_current_page_images()
                        self.refresh_search_results()

                    with ui.row().classes('w-full justify-center py-2'):
                        ui.button(
                            f'Load More ({total_items - end} remaining)',
                            icon='expand_more',
                            on_click=load_more,
                        ).props('outline dense no-caps color=white size=sm')

                ui.run_javascript('initSortable("gallery-list", "deck", "clone", false)')

    async def open_deck_builder_wrapper(self, card):
        owned_count = 0
        owned_breakdown = {}
        if self.state['reference_collection']:
             for c in self.state['reference_collection'].cards:
                 if c.card_id == card.id:
                     for v in c.variants:
                         qty = v.total_quantity
                         if qty > 0:
                             key = f"{v.set_code} ({v.rarity})"
                             if key not in owned_breakdown:
                                 owned_breakdown[key] = {'total': 0, 'locations': {}}

                             owned_breakdown[key]['total'] += qty
                             owned_count += qty

                             for e in v.entries:
                                 if e.quantity > 0:
                                     loc = e.storage_location if e.storage_location else "Unsorted"
                                     owned_breakdown[key]['locations'][loc] = owned_breakdown[key]['locations'].get(loc, 0) + e.quantity
                     break

        # Sort breakdown by key (Set Code)
        sorted_breakdown = dict(sorted(owned_breakdown.items()))

        await self.single_card_view.open_deck_builder(card, self.add_card_to_deck, owned_count, sorted_breakdown)

    def _render_deck_card(self, card_id: int, target: str, usage_counter: Dict[int, int] = None, owned_map: Dict[int, int] = None):
        if usage_counter is None: usage_counter = {}
        if owned_map is None: owned_map = {}

        card = self._resolve_card(card_id)
        if not card: return None

        # Determine Image ID: Prefer the specific card_id if it's a known alt art/image
        img_id = card_id if card_id in self.alt_art_map or card_id == card.id else card.get_best_image_id()

        # Determine URL
        target_img = next((i for i in card.card_images if i.id == img_id), None)
        # Fallback if image object not found for this specific ID (unlikely if it's in alt_art_map, but safe)
        if not target_img and card.card_images:
             target_img = card.card_images[0]

        url_small = target_img.image_url_small if target_img else None

        img_src = f"/images/{img_id}.jpg" if image_manager.image_exists(img_id) else url_small

        # Ownership
        # We need to check ownership using Base ID because Collection aggregates by Base ID
        base_id = card.id
        # Note: usage_counter tracks specific ID usage.
        # But ownership is shared across all variants of the base card.
        # So we need to track usage of the BASE card to compare against OWNED total.
        # However, usage_counter is passed in from _refresh_zone_content which iterates deck IDs.
        # If deck has 1x Base and 1x Alt, usage_counter will have separate entries.
        # This means we might overestimate availability if we don't aggregate usage.
        # But modifying usage_counter structure here is risky as it is used for "used_so_far".

        # Correct approach:
        # We need a shared counter for Base IDs passed down from _refresh_zone_content.
        # But _refresh_zone_content only passes a Dict[int, int].
        # Let's check owned_map. It is keyed by Base ID (card_id).

        # If we want strict ownership checking, we should probably track usage by base_id.
        # But for now, let's just resolve to Base ID for lookup.
        # If the user has 3x Blue Eyes, and deck has 3x Blue Eyes (Alt Art),
        # usage_counter[AltID] will go 0, 1, 2.
        # owned_map[BaseID] is 3.
        # 0 < 3 (True), 1 < 3 (True), 2 < 3 (True). Works.

        # BUT if deck has 3x Base and 3x Alt.
        # Base: usage 0,1,2. All < 3. OK.
        # Alt: usage 0,1,2. All < 3. OK.
        # Total used: 6. Owned: 3. Result: All 6 marked owned? WRONG.

        # FIX: We need to count usage by BASE ID.
        # I will change usage_counter to key by Base ID.
        # But wait, _render_deck_card is called in a loop.
        # If I resolve card_id to Base ID, I can update usage_counter[BaseID].

        base_id = card.id
        used_so_far = usage_counter.get(base_id, 0)

        is_owned_copy = True
        missing_copy_index = 0
        if self.state['reference_collection']:
            owned_total = owned_map.get(base_id, 0)
            if used_so_far >= owned_total:
                is_owned_copy = False
                missing_copy_index = used_so_far - owned_total + 1

        usage_counter[base_id] = used_so_far + 1

        classes = 'oy-deck-tile p-0 cursor-pointer w-full hover:scale-105 transition-transform relative group select-none'
        if not is_owned_copy:
            classes += ' oy-deck-tile-missing'

        uid = f"card-{uuid.uuid4()}"
        card_el = ui.card().classes(classes).props(f'data-id="{card_id}" id="{uid}"')
        with card_el:
            with ui.element('div').classes('relative w-full aspect-[2/3]'):
                ui.image(img_src).classes('oy-deck-tile-art w-full h-full object-cover')

                self._render_ban_icon(card.id)

                if not is_owned_copy:
                    ui.label(f'-{missing_copy_index}').classes('oy-deck-tile-miss-badge').tooltip(
                        f'Unowned copy #{missing_copy_index} (not in selected collection/storage)'
                    )

                # Warning Logic
                warnings = []

                # Zone Check (Main/Extra only)
                if target == 'main' and card.is_extra_deck:
                    warnings.append("Invalid Zone: Extra Deck card in Main Deck")
                elif target == 'extra' and not card.is_extra_deck:
                    warnings.append("Invalid Zone: Main Deck card in Extra Deck")

                # Quantity Check (Global count)
                if used_so_far >= 3:
                    warnings.append("Limit Exceeded: Max 3 copies allowed")

                if warnings:
                    with ui.element('div').classes('absolute top-1 right-1 z-10'):
                        with ui.icon('warning', color='red').classes('text-xl bg-white rounded-full shadow-sm cursor-help'):
                            ui.tooltip("\n".join(warnings))

                self._setup_card_tooltip(card, specific_image_id=img_id)

            # Accessible tap/keyboard quick action bar (-1 / Info / +1)
            with ui.element('div').classes('oy-deck-tile-actions'):
                ui.button(
                    '-1',
                    on_click=lambda _=None, c=card_id, t=target, u=uid: self.remove_card_from_deck(c, t, None, u),
                ).props(
                    f'flat dense no-caps aria-label="Remove 1 copy of {card.name}"'
                ).classes('oy-tile-act-btn').on('click.stop', lambda: None)
                ui.button(
                    'i',
                    on_click=lambda _=None, c=card: self.open_deck_builder_wrapper(c),
                ).props(
                    f'flat dense no-caps aria-label="Inspect {card.name}"'
                ).classes('oy-tile-act-btn border-x border-white/10').on('click.stop', lambda: None)
                ui.button(
                    '+1',
                    on_click=lambda _=None, c=card, t=target, cid=card_id: self.quick_add_card(c, t, card_id_override=cid),
                ).props(
                    f'flat dense no-caps aria-label="Add 1 copy of {card.name} to {target}"'
                ).classes('oy-tile-act-btn').on('click.stop', lambda: None)

        card_el.on('click', lambda: self.open_deck_builder_wrapper(card))
        card_el.on('contextmenu.prevent', lambda _, c=card_id, t=target, el=card_el, u=uid: self.remove_card_from_deck(c, t, el, u))
        return card_el

    def _refresh_zone_content(self, target):
        if not hasattr(self, 'deck_grids') or target not in self.deck_grids: return
        grid = self.deck_grids[target]
        grid.clear()

        deck = self.state['current_deck']
        if not deck: return

        real_card_ids = getattr(deck, target)

        # Prepare ownership maps
        owned_map = self._get_filtered_owned_map()

        # Initialize usage counter with hierarchical usage (Main > Extra > Side)
        usage_counter = self.calculate_hierarchical_usage(target)

        with grid:
            for cid in real_card_ids:
                self._render_deck_card(cid, target, usage_counter, owned_map)

        ui.run_javascript(f'initSortable("deck-{target}", "deck", true, true)')

    def refresh_zone(self, zone):
        self._refresh_zone_content(zone)

    def refresh_deck_area(self):
        self.refresh_zone('main')
        self.refresh_zone('extra')
        self.refresh_zone('side')
        self.update_zone_headers()
        self._sync_right_tab_visibility()
        self._refresh_aux_panels()

    def setup_header(self, title, target):
        with ui.row().classes('w-full items-center justify-between q-mb-sm'):
            with ui.row().classes('gap-2 items-center'):
                ui.label(title).classes('oy-display font-semibold text-white text-[13px] uppercase tracking-wider')
                # Initialize label with placeholder
                lbl = ui.label('(0)').classes('text-[13px] oy-text-faint')
                if not hasattr(self, 'header_count_labels'): self.header_count_labels = {}
                self.header_count_labels[target] = lbl

                # Violation Icon
                warn_icon = ui.icon('error', color='red').classes('text-sm hidden cursor-help')
                with warn_icon:
                    ui.tooltip('Banlist Violation').classes('bg-red text-white')

                if not hasattr(self, 'header_warn_icons'): self.header_warn_icons = {}
                self.header_warn_icons[target] = warn_icon

            with ui.button(icon='sort', on_click=lambda t=target: self.sort_deck(t)).props('flat dense size=sm color=white'):
                 ui.tooltip(f'Sort {title}')

    def update_zone_headers(self):
        if not hasattr(self, 'header_count_labels'): return

        deck = self.state['current_deck']
        violations = self.check_violations()

        for target in ['main', 'extra', 'side']:
            if target not in self.header_count_labels: continue

            lbl = self.header_count_labels[target]
            warn_icon = self.header_warn_icons.get(target)

            count = 0
            if deck: count = len(getattr(deck, target))

            is_invalid_count = False
            if target == 'main':
                 if count < 40 or count > 60: is_invalid_count = True
            elif target in ['extra', 'side']:
                 if count > 15: is_invalid_count = True

            lbl.text = f"({count})"
            if is_invalid_count:
                lbl.classes(remove='text-white', add='text-red-400')
            else:
                lbl.classes(remove='text-red-400', add='text-white')

            has_violation = violations.get(target, False)
            if warn_icon:
                if has_violation:
                    warn_icon.classes(remove='hidden')
                else:
                    warn_icon.classes(add='hidden')

        self._refresh_aux_panels()

    def setup_zone(self, title, target):
        # Zones expand dynamically based on content
        height_class = 'h-auto min-h-[220px]'
        with ui.column().classes(f'w-full {height_class} oy-card p-3 flex flex-col relative'):
            self.setup_header(title, target)

            # The container handles drops on empty space (appending)
            with ui.column().classes('w-full bg-black/20 rounded p-2 block relative transition-colors'):
                if not hasattr(self, 'deck_grids'): self.deck_grids = {}

                # Use standard ui.grid instead of refreshable
                self.deck_grids[target] = ui.grid(columns='repeat(auto-fill, minmax(110px, 1fr))') \
                    .classes('w-full gap-2 min-h-[100px]') \
                    .props(f'id="deck-{target}"')

                # Initial render handled by load_initial_data -> refresh_deck_area

    async def sort_deck(self, zone):
        if not self.state['current_deck']: return
        deck = self.state['current_deck']
        target_list = getattr(deck, zone)

        sortable = []
        unknown = []

        for cid in target_list:
            card = self._resolve_card(cid)
            if card:
                sortable.append((cid, card))
            else:
                unknown.append(cid)

        def sort_key(item):
             c = item[1]
             t_score = 3
             if "Monster" in c.type: t_score = 0
             elif "Spell" in c.type: t_score = 1
             elif "Trap" in c.type: t_score = 2
             lvl = c.level or 0
             return (t_score, -lvl, c.name)

        sortable.sort(key=sort_key)

        new_list = [x[0] for x in sortable] + unknown
        setattr(deck, zone, new_list)
        self.schedule_deck_save()
        self.refresh_zone(zone)
        ui.notify(f"Sorted {zone} deck.", type='positive')

    async def delete_current_deck(self):
        if not self.state['current_deck']:
            ui.notify("No deck selected.", type='warning')
            return

        with ui.dialog() as d, ui.card():
            ui.label(f"Delete deck '{self.state['current_deck_name']}'?").classes('text-h6')
            ui.label("This action cannot be undone.").classes('text-sm text-grey')

            async def confirm():
                unsaved = self._pending_save_payload is not None
                try:
                    self.cancel_pending_save()
                    filename = f"{self.state['current_deck_name']}.ydk"
                    group = self.state['current_deck_group']
                    try:
                        result = await run.io_bound(in_current_context(deck_library_service.bulk_delete_decks),
                                                    [(group, filename)])
                        if result['errors']:
                            raise ValueError(result['errors'][0]['error'])
                    except Exception:
                        if unsaved:  # the deck is still there, and so are its unsaved cards
                            self.schedule_deck_save()
                        raise

                    ui.notify(f"Deleted deck: {self.state['current_deck_name']}", type='positive')

                    # Refresh list
                    self.state['available_decks'] = persistence.list_decks(group)

                    # Load next deck or reset
                    if self.state['available_decks']:
                        # Try to load the first one
                        next_deck = self.state['available_decks'][0]
                        await self.load_deck(next_deck)
                    else:
                        # Reset to empty state
                        self.state['current_deck'] = None
                        self.state['current_deck_name'] = None
                        self.state['test_hand_state'] = None
                        persistence.save_ui_state({'deck_builder_last_deck': None})
                        self.refresh_deck_area()
                        self.render_header.refresh()

                    d.close()
                except Exception as e:
                    logger.error(f"Error deleting deck: {e}", exc_info=True)
                    ui.notify(f"Error deleting deck: {error_text(e)}", type='negative')

            with ui.row().classes('w-full justify-end gap-2 q-mt-md'):
                ui.button('Cancel', on_click=d.close).props('flat')
                ui.button('Delete', on_click=confirm).props('color=negative')

        d.open()

    async def handle_deck_change(self, e):
        args = e.args.get('detail', {})
        to_zone = args.get('to_zone')
        to_ids_str = args.get('to_ids')
        from_zone = args.get('from_zone')
        from_ids_str = args.get('from_ids')

        # Convert strings to ints
        try:
            to_ids = [int(x) for x in to_ids_str] if to_ids_str else []
            from_ids = [int(x) for x in from_ids_str] if from_ids_str else []
        except ValueError:
            return

        # Check for no-op moves to prevent unnecessary saves
        new_index = args.get('new_index')
        old_index = args.get('old_index')

        # 1. Gallery to Gallery (micro-drag in gallery)
        if from_zone == 'gallery' and to_zone == 'gallery':
            return

        # 2. Same zone, same index (drop in place)
        if from_zone == to_zone and new_index == old_index:
            return

        deck = self.state['current_deck']
        if not deck: return

        # Validate zones
        valid_zones = ['main', 'extra', 'side']

        # Validate Card Type vs Zone
        validation_card_id = None
        if new_index is not None and new_index < len(to_ids):
             validation_card_id = to_ids[new_index]

        if validation_card_id and validation_card_id in self.api_card_map:
            card = self.api_card_map[validation_card_id]
            is_extra = card.is_extra_deck

            error_msg = None
            if to_zone == 'main' and is_extra:
                error_msg = "Extra Deck cards cannot be placed in Main Deck."
            elif to_zone == 'extra' and not is_extra:
                error_msg = "Main Deck cards cannot be placed in Extra Deck."

            if error_msg:
                ui.notify(error_msg, type='negative')
                # Immediately remove the invalid element from the DOM
                if new_index is not None and to_zone:
                    js_remove = f"var p = document.getElementById('deck-{to_zone}'); if(p && p.children[{new_index}]) p.children[{new_index}].remove();"
                    await ui.run_javascript(js_remove)

                # Revert UI by refreshing zones involved
                if to_zone in valid_zones:
                    self.refresh_zone(to_zone)
                if from_zone in valid_zones:
                    self.refresh_zone(from_zone)
                return

        # Update 'to' zone
        if to_zone in valid_zones:
            setattr(deck, to_zone, to_ids)

        # Update 'from' zone if it's a valid deck zone and different from 'to'
        if from_zone in valid_zones and from_zone != to_zone:
             setattr(deck, from_zone, from_ids)

        if 'main' in (to_zone, from_zone):
            self.state['test_hand_state'] = None

        # Logging for Drag & Drop
        try:
             new_index = args.get('new_index')
             if from_zone == 'gallery':
                 if new_index is not None and new_index < len(to_ids):
                     added_card_id = to_ids[new_index]
                     self._log_change('ADD', added_card_id, 1, to_zone)

             elif from_zone in valid_zones and to_zone in valid_zones and from_zone != to_zone:
                 if new_index is not None and new_index < len(to_ids):
                     moved_card_id = to_ids[new_index]
                     self._log_change('MOVE', moved_card_id, 1, to_zone, from_zone=from_zone)
        except Exception as e:
            logger.error(f"Error logging drag action: {e}")

        self.schedule_deck_save()

        # Refresh UI
        zones_to_refresh = set()

        if from_zone == 'gallery':
            # Optimize Gallery -> Deck addition to prevent flashing.
            # Instead of refreshing the whole zone, we replace the SortableJS clone with a real deck card.
            new_index = args.get('new_index')
            if new_index is not None and to_zone in self.deck_grids:
                 # 1. Identify the new card ID (it's the one in to_ids that wasn't there before, or we just trust the index)
                 if new_index < len(to_ids):
                     new_card_id = to_ids[new_index]

                     # 2. Remove the "dumb clone" dropped by SortableJS
                     await ui.run_javascript(f"var p = document.getElementById('deck-{to_zone}'); if(p && p.children[{new_index}]) p.children[{new_index}].remove();")

                     # 3. Prepare ownership data for rendering
                     owned_map = self._get_filtered_owned_map()

                     # Dynamic Update Strategy: "Last Arrived = Lowest Priority"
                     # We calculate the TOTAL count of this card in the entire deck (including the new one).
                     # We treat this new specific card instance as the Nth copy, where N is the total count.
                     # This ensures that if we have enough Owned copies, this one is colored.
                     # If we exceeded Owned copies, this NEW one becomes Grayscale, preserving the others.

                     global_usage = self.calculate_global_usage()
                     total_copies = global_usage.get(new_card_id, 0)

                     # The 'usage_so_far' passed to _render_deck_card is the count of *previous* copies.
                     # Since we want this card to be the Last one, we say there are (Total - 1) copies before it.
                     used_so_far = max(0, total_copies - 1)
                     usage_counter = {new_card_id: used_so_far}

                     # 4. Render the new real card (appends to end)
                     grid = self.deck_grids[to_zone]
                     with grid:
                         new_card = self._render_deck_card(new_card_id, to_zone, usage_counter, owned_map)

                     # 5. Move to correct index
                     if new_card:
                         new_card.move(grid, new_index)

            # Refresh gallery to reset state/listeners and fix potential UI glitches
            self.refresh_search_results()

            # No full refresh needed for the deck zone!
        else:
             # Intra-deck moves logic remains same (skip refresh)
             pass

        for z in zones_to_refresh:
            if z in valid_zones:
                self.refresh_zone(z)

        self.update_zone_headers()

    def open_export_dialog(self):
        if not self.state['current_deck']:
            ui.notify("Please select a deck first.", type='warning')
            return

        with ui.dialog() as d, ui.card().classes('w-[500px]') as container:
            # Content container that we can clear/replace
            content_area = ui.column().classes('w-full')

            def render_initial_options():
                content_area.clear()
                # Restore container width
                container.classes(remove='w-[800px]', add='w-[500px]')

                with content_area:
                    ui.label('Export Deck / Missing Cards').classes('text-h6')
                    scope_radio = ui.radio(['Full Deck', 'Missing Cards'], value='Full Deck').props('inline')

                    with ui.row().classes('w-full gap-2 q-mt-md'):
                        async def handle_export(format_type):
                            mode = 'full' if scope_radio.value == 'Full Deck' else 'missing'
                            data = self.get_export_data(mode)

                            if not data:
                                ui.notify("No cards to export.", type='warning')
                                return

                            if format_type == 'csv':
                                content = self.generate_csv_export(data)
                                ui.download(content.encode('utf-8'), f"{self.state['current_deck_name']}_{mode}.csv")
                                d.close()
                            elif format_type == 'json':
                                content = self.generate_json_export(data)
                                ui.download(content.encode('utf-8'), f"{self.state['current_deck_name']}_{mode}.json")
                                d.close()
                            elif format_type == 'ydk':
                                if mode == 'missing':
                                    deck_obj = self.calculate_missing_deck()
                                else:
                                    deck_obj = self.state['current_deck']

                                content = self.deck_to_ydk_string(deck_obj)
                                ui.download(content.encode('utf-8'), f"{self.state['current_deck_name']}_{mode}.ydk")
                                d.close()
                            elif format_type == 'cardmarket':
                                content = self.generate_cardmarket_export(data)
                                render_cardmarket_view(content)

                        ui.button('YDK', on_click=lambda: handle_export('ydk')).classes('flex-grow').props('color=accent')
                        ui.button('CSV', on_click=lambda: handle_export('csv')).classes('flex-grow')
                        ui.button('JSON', on_click=lambda: handle_export('json')).classes('flex-grow')
                        ui.button('Cardmarket', on_click=lambda: handle_export('cardmarket')).classes('flex-grow')

            def render_cardmarket_view(content):
                content_area.clear()
                # Expand container
                container.classes(remove='w-[500px]', add='w-[800px]')

                with content_area:
                    ui.label('Cardmarket Wants List').classes('text-h6')
                    ui.label('Copy the text below and paste it into Cardmarket.').classes('text-sm text-grey')
                    ui.textarea(value=content).props('readonly').classes('w-full h-[500px]')

                    with ui.row().classes('w-full gap-2 q-mt-md'):
                        ui.button('Back', on_click=render_initial_options).props('flat')
                        ui.button('Close', on_click=d.close).classes('flex-grow')

            render_initial_options()

        d.open()

    def _refresh_undo_button(self) -> None:
        client = getattr(self, '_save_client', None)
        try:
            if client is not None:
                with client:
                    self.render_header.refresh()
            else:
                self.render_header.refresh()
        except RuntimeError:  # page closed meanwhile
            pass

    @audited("Undo last change")
    async def undo_last_action(self):
        filename = self._changelog_deck_key()
        if not filename:
            return
        await self.flush_pending_save()  # a change waiting for its save first, so it can be undone
        if self.pending_log.has_pending(filename):
            ui.notify("Resolve the unsaved change first; nothing was undone.", type='warning')
            return

        last_change = self.deck_changelog_manager.get_last_change(filename)
        if not last_change:
            ui.notify("Nothing to undo.", type='warning')
            return

        action = last_change['action']
        data = last_change['card_data']
        quantity = last_change['quantity']
        card_id = data['card_id']
        to_zone = data['target_zone']
        from_zone = data.get('from_zone')

        # Revert on a copy, save it, and only then mark the change undone (#600):
        # a refused save leaves the editor and the changelog as they were.
        work = copy.deepcopy(self.state['current_deck'])
        touched: List[str] = []
        if action == 'ADD' and hasattr(work, to_zone):
            target_list = getattr(work, to_zone)
            for _ in range(quantity):
                if card_id in target_list:
                    target_list.remove(card_id)
            touched = [to_zone]
        elif action == 'REMOVE' and hasattr(work, to_zone):
            getattr(work, to_zone).extend([card_id] * quantity)
            touched = [to_zone]
        elif action == 'MOVE' and from_zone and hasattr(work, to_zone) and hasattr(work, from_zone):
            if card_id not in getattr(work, to_zone):
                ui.notify("Undo Failed: Card not found in target zone.", type='negative')
                return
            getattr(work, to_zone).remove(card_id)
            getattr(work, from_zone).append(card_id)
            touched = [to_zone, from_zone]

        try:
            self.cancel_pending_save()
            await self._save_deck_copy(work, f"{self.state['current_deck_name']}.ydk",
                                       self.state['current_deck_group'])
        except SaveConflictError:
            return  # the dialog explains it; Undo can be retried
        except Exception as e:
            logger.error(f"Undo failed: {e}", exc_info=True)
            ui.notify(f"Undo failed: {error_text(e)}", type='negative')
            return
        self.deck_changelog_manager.undo_last_change(filename)

        try:
            self.state['current_deck'] = work
            if 'main' in touched:
                self.state['test_hand_state'] = None
            ui.notify(f"Undid {action.capitalize()}.", type='positive')
            for zone in touched:
                self.refresh_zone(zone)
                self._refresh_downstream_zones(zone)
            self.update_zone_headers()
            self.render_header.refresh() # Update Undo button availability
        except Exception as e:
            logger.error(f"Undo refresh failed: {e}", exc_info=True)

    def open_pull_list_dialog(self):
        """Opens the Physical Storage Pull-List grouped by storage_location and storage_position."""
        deck = self.state.get('current_deck')
        if not deck:
            ui.notify('No deck loaded.', type='warning')
            return

        ref_col = self.state.get('reference_collection')
        ref_col_file = self.state.get('reference_collection_name')
        pull_list = build_deck_pull_list(deck, ref_col, self.api_card_map)

        with ui.dialog() as d, ui.card().classes('w-[680px] max-w-[95vw] max-h-[85vh] bg-gray-900 border border-gray-700 flex flex-col'):
            with ui.row().classes('w-full items-center justify-between pb-2 border-b border-gray-700'):
                with ui.column().classes('gap-0'):
                    ui.label(f"Physical Storage Pull-List — {pull_list.deck_name}").classes('text-h6 text-white')
                    ui.label(
                        f"Owned: {pull_list.total_cards_owned} / {pull_list.total_cards_needed} · Missing: {pull_list.total_cards_missing}"
                    ).classes('text-xs text-gray-400')
                ui.button(icon='close', on_click=d.close).props('flat round dense color=white')

            with ui.scroll_area().classes('w-full flex-grow pr-2 mt-2'):
                if not pull_list.groups and not pull_list.missing_cards:
                    ui.label('This deck has no cards yet.').classes('text-sm text-gray-400 py-4')
                else:
                    for group in pull_list.groups:
                        with ui.card().classes('w-full bg-gray-800/80 border border-gray-700 mb-3 p-3'):
                            with ui.row().classes('w-full items-center justify-between mb-2'):
                                with ui.row().classes('items-center gap-2'):
                                    ui.icon('inventory_2', size='sm').classes('text-amber-400')
                                    ui.label(group.display_name).classes('text-sm font-bold text-white')
                                    ui.label(f"{group.total_cards} cards").classes('text-xs text-gray-400')
                                if group.storage_location:
                                    group_url = build_storage_navigation_url(group.storage_location, None, ref_col_file)
                                    ui.button('Open Storage', icon='open_in_new', on_click=lambda u=group_url: ui.navigate.to(u)) \
                                        .props('flat dense no-caps size=sm color=amber')

                            with ui.column().classes('w-full gap-1'):
                                for entry in group.entries:
                                    with ui.row().classes('w-full items-center justify-between bg-gray-900/60 px-2 py-1 rounded gap-2'):
                                        with ui.row().classes('items-center gap-2 flex-grow min-w-0'):
                                            ui.checkbox(value=False).props('dense')
                                            ui.label(f"{entry.quantity_to_pull}×").classes('text-xs font-mono font-bold text-amber-300')
                                            ui.label(entry.card_name).classes('text-sm text-white truncate')
                                            ui.label(f"{entry.set_code} · {entry.rarity}").classes('text-xs text-gray-400 truncate')
                                        if entry.storage_location:
                                            chip_label = f"{entry.storage_location} · {entry.storage_position}" if entry.storage_position else entry.storage_location
                                            chip_url = build_storage_navigation_url(entry.storage_location, entry.storage_position, ref_col_file)
                                            ui.button(chip_label, icon='place', on_click=lambda u=chip_url: ui.navigate.to(u)) \
                                                .props('dense flat no-caps size=xs color=amber') \
                                                .classes('text-[11px] bg-amber-950/60 border border-amber-500/40 rounded px-2 shrink-0')

                    if pull_list.missing_cards:
                        with ui.card().classes('w-full bg-red-950/30 border border-red-700/60 mb-2 p-3'):
                            with ui.row().classes('w-full items-center justify-between mb-2'):
                                ui.label(f"Missing Cards ({pull_list.total_cards_missing})").classes('text-sm font-bold text-red-300')
                            with ui.column().classes('w-full gap-1'):
                                for m in pull_list.missing_cards:
                                    with ui.row().classes('w-full items-center justify-between bg-black/30 px-2 py-1 rounded'):
                                        ui.label(m.card_name).classes('text-sm text-red-100 truncate')
                                        ui.label(f"Need {m.missing} more (own {m.owned}/{m.needed})").classes('text-xs font-mono text-red-300 shrink-0')

            with ui.row().classes('w-full justify-end pt-2 border-t border-gray-700'):
                ui.button('Close', on_click=d.close).props('flat color=white')
        d.open()

    def open_in_playtest(self):
        """Navigate to /playtest with the currently active deck pre-selected as P1."""
        if getattr(self, '_save_debounce_task', None) is not None and not self._save_debounce_task.done():
            self._save_debounce_task.cancel()
            self._save_debounce_task = None
        pending = getattr(self, '_pending_save_payload', None)
        if pending is not None:
            self._pending_save_payload = None
            deck_copy, filename, group = pending
            try:
                persistence.save_deck(deck_copy, filename, group)
            except Exception as e:
                logger.error(f"Error flushing pending deck save before playtest: {e}")
        url = build_playtest_navigation_url(
            self.state.get('current_deck_name'),
            self.state.get('current_deck_group', 'main'),
        )
        ui.navigate.to(url)

    async def _open_in_playtest_async(self):
        await self.flush_pending_save()
        self.open_in_playtest()

    @ui.refreshable
    def render_right_subnav(self):
        """Persistent right-pane sub-navigation (Deck Zones | Test Hand | Storage Pull-List)."""
        active = self.state.get('active_right_tab', 'zones')
        breakdown = self.get_deck_breakdown()

        with ui.column().classes('w-full oy-card p-3 gap-2'):
            with ui.row().classes('w-full items-center justify-between flex-wrap gap-2'):
                with ui.row().classes('items-center gap-1.5 flex-wrap'):
                    for tab_id, label, icon in (
                        ('zones', 'Deck Zones', 'view_module'),
                        ('hand', 'Test Hand', 'style'),
                        ('pull', 'Storage Pull-List', 'inventory_2'),
                    ):
                        is_active = active == tab_id
                        props = 'dense no-caps color=secondary' if is_active else 'dense outline no-caps color=white'
                        ui.button(
                            label,
                            icon=icon,
                            on_click=lambda _=None, t=tab_id: self.set_right_tab(t),
                        ).props(props).classes('oy-subnav-btn' + (' btn-accent' if is_active else ''))

                    ui.button(
                        'Playtest',
                        icon='sports_esports',
                        on_click=self._open_in_playtest_async,
                    ).props('dense outline no-caps color=secondary').tooltip(
                        'Open current deck as Player 1 on the 2-Deck Playtest Board'
                    )

                with ui.row().classes('items-center gap-2 text-xs flex-wrap'):
                    if breakdown.has_reference_collection:
                        ui.label(f"Owned: {breakdown.total_owned} / {breakdown.total_needed}").classes('font-semibold oy-text-green')
                        if breakdown.total_missing > 0:
                            ui.label(f"{breakdown.total_missing} Missing").classes('font-semibold text-red-400')
                        else:
                            ui.label('All Owned').classes('oy-text-muted')
                    else:
                        ui.label(f"{breakdown.total_count} Total Cards").classes('oy-text-muted')

            if breakdown.total_count > 0:
                main_total = max(1, breakdown.main_count)
                mon_pct = (breakdown.main_monster_count / main_total) * 100.0
                spl_pct = (breakdown.main_spell_count / main_total) * 100.0
                trp_pct = (breakdown.main_trap_count / main_total) * 100.0

                with ui.element('div').classes('oy-ratio-bar').tooltip(
                    f"Monsters {breakdown.main_monster_count} · Spells {breakdown.main_spell_count} · Traps {breakdown.main_trap_count}"
                ):
                    if mon_pct > 0:
                        ui.element('div').style(f'width:{mon_pct:.1f}%;background:#c97b4b;')
                    if spl_pct > 0:
                        ui.element('div').style(f'width:{spl_pct:.1f}%;background:#218a7e;')
                    if trp_pct > 0:
                        ui.element('div').style(f'width:{trp_pct:.1f}%;background:#a83b7a;')

                with ui.row().classes('w-full items-center justify-between flex-wrap gap-2 text-[11px] oy-text-faint'):
                    ui.label(
                        f"Main {breakdown.main_count} ({breakdown.main_monster_count} Mon · {breakdown.main_spell_count} Spl · {breakdown.main_trap_count} Trp) · Extra {breakdown.extra_count} · Side {breakdown.side_count}"
                    )
                    summary_parts = []
                    if breakdown.hand_trap_count > 0:
                        summary_parts.append(f"Hand Traps: {breakdown.hand_trap_count}")
                    if breakdown.curve_summary:
                        top_curve = list(breakdown.curve_summary.items())[:4]
                        summary_parts.append("Curve: " + ", ".join(f"{k}×{v}" for k, v in top_curve))
                    if breakdown.archetype_counts:
                        top_arch = next(iter(breakdown.archetype_counts.items()))
                        summary_parts.append(f"Top Archetype: {top_arch[0]} ({top_arch[1]})")
                    if summary_parts:
                        ui.label(" · ".join(summary_parts))
                    else:
                        ui.label("Dashed red border + -N badge = unowned copy")

    @ui.refreshable
    def render_test_hand_panel(self):
        """Embedded Opening Test-Hand Simulator (non-mutating)."""
        deck = self.state.get('current_deck')
        if not deck or not deck.main:
            with ui.column().classes('oy-empty-state w-full'):
                ui.icon('style', size='lg').classes('oy-text-faint')
                ui.label('No Main Deck Cards to Test').classes('text-base font-semibold text-white')
                ui.label('Add cards to your Main Deck, then draw opening 5-card hands and 6th-card draws here.').classes('text-xs oy-text-muted max-w-md')
                ui.button('Back to Deck Zones', on_click=lambda: self.set_right_tab('zones')).props('dense no-caps color=secondary')
            return

        hand_state: Optional[TestHandState] = self.state.get('test_hand_state')
        if hand_state is None:
            hand_state = draw_test_hand(deck.main, count=5)
            self.state['test_hand_state'] = hand_state

        breakdown = self.get_deck_breakdown()
        main_size = len(deck.main)
        mon_prob = opening_hand_probability(main_size, breakdown.main_monster_count, hand_size=5, min_hits=1) * 100.0
        st_prob = opening_hand_probability(
            main_size, breakdown.main_spell_count + breakdown.main_trap_count, hand_size=5, min_hits=1
        ) * 100.0
        ht_prob = opening_hand_probability(main_size, breakdown.hand_trap_count, hand_size=5, min_hits=1) * 100.0

        with ui.column().classes('w-full oy-card p-4 gap-4'):
            with ui.row().classes('w-full items-center justify-between flex-wrap gap-2'):
                with ui.column().classes('gap-0'):
                    ui.label('OPENING HAND SIMULATOR').classes('oy-seclabel')
                    ui.label(
                        f"Test Hand ({len(hand_state.hand)} drawn from {main_size} · {len(hand_state.remaining_deck)} left)"
                    ).classes('text-base font-semibold text-white')
                with ui.row().classes('items-center gap-2 flex-wrap'):
                    ui.button(
                        'New 5-Card Hand',
                        icon='refresh',
                        on_click=lambda: self.new_test_hand(),
                    ).props('dense no-caps color=secondary').classes('btn-accent')
                    draw_btn = ui.button(
                        '+1 Draw 6th',
                        icon='add',
                        on_click=self.draw_sixth_test_card,
                    ).props('dense outline no-caps color=white')
                    if not hand_state.remaining_deck:
                        draw_btn.disable()
                    ui.button(
                        'Mulligan',
                        icon='shuffle',
                        on_click=lambda: self.mulligan_current_test_hand(),
                    ).props('dense outline no-caps color=white')

            with ui.grid(columns='repeat(auto-fill, minmax(130px, 1fr))').classes('w-full gap-3'):
                for idx, cid in enumerate(hand_state.hand):
                    card = self._resolve_card(cid)
                    card_name = card.name if card else f"Card #{cid}"
                    img_id = cid if card and (cid in self.alt_art_map or cid == card.id) else (card.get_best_image_id() if card else cid)
                    target_img = next((i for i in card.card_images if i.id == img_id), None) if card else None
                    if not target_img and card and card.card_images:
                        target_img = card.card_images[0]
                    url_small = target_img.image_url_small if target_img else None
                    img_src = f"/images/{img_id}.jpg" if image_manager.image_exists(img_id) else url_small

                    role = '6th+ Draw' if idx >= 5 else (
                        'Hand Trap' if is_hand_trap_card(card) else (
                            'Monster' if card and 'Monster' in card.type else (
                                'Spell' if card and 'Spell' in card.type else (
                                    'Trap' if card and 'Trap' in card.type else 'Card'
                                )
                            )
                        )
                    )
                    with ui.card().classes('p-2 flex flex-col items-center gap-1.5 cursor-pointer hover:border-purple-400/50').on(
                        'click', lambda c=card: self.open_deck_builder_wrapper(c) if c else None
                    ):
                        with ui.element('div').classes('w-full aspect-[2/3] rounded overflow-hidden'):
                            if img_src:
                                ui.image(img_src).classes('w-full h-full object-cover')
                        ui.label(card_name).classes('text-xs font-semibold text-white text-center line-clamp-2 leading-tight')
                        ui.label(role).classes('text-[10px] oy-mono px-2 py-0.5 rounded bg-white/10 oy-text-accent')

            with ui.grid(columns='repeat(3, minmax(0, 1fr))').classes('w-full gap-3'):
                with ui.card().classes('p-3 text-center'):
                    ui.label(f"{mon_prob:.1f}%").classes('text-lg font-bold oy-text-green')
                    ui.label(f"≥1 MONSTER ({breakdown.main_monster_count} IN {main_size})").classes('text-[10px] oy-text-faint')
                with ui.card().classes('p-3 text-center'):
                    ui.label(f"{st_prob:.1f}%").classes('text-lg font-bold oy-text-blue')
                    ui.label(f"≥1 SPELL/TRAP ({breakdown.main_spell_count + breakdown.main_trap_count} IN {main_size})").classes('text-[10px] oy-text-faint')
                with ui.card().classes('p-3 text-center'):
                    ui.label(f"{ht_prob:.1f}%").classes('text-lg font-bold oy-text-accent')
                    ui.label(f"≥1 HAND TRAP ({breakdown.hand_trap_count} IN {main_size})").classes('text-[10px] oy-text-faint')

            ui.label(
                f"Seed #{hand_state.seed} · Mulligans: {hand_state.mulligan_count} · Non-mutating simulation (your deck order is untouched)."
            ).classes('text-[11px] oy-text-faint')

    @ui.refreshable
    def render_pull_list_panel(self):
        """Embedded Physical Storage Pull-List grouped by storage location and position."""
        deck = self.state.get('current_deck')
        if not deck or (not deck.main and not deck.extra and not deck.side):
            with ui.column().classes('oy-empty-state w-full'):
                ui.icon('inventory_2', size='lg').classes('oy-text-faint')
                ui.label('No Cards to Pull Yet').classes('text-base font-semibold text-white')
                ui.label('Select or build a deck and choose a Reference Collection to see where each physical copy is stored.').classes('text-xs oy-text-muted max-w-md')
                ui.button('Back to Deck Zones', on_click=lambda: self.set_right_tab('zones')).props('dense no-caps color=secondary')
            return

        ref_col = self.state.get('reference_collection')
        ref_col_file = self.state.get('reference_collection_name')
        pull_list = build_deck_pull_list(deck, ref_col, self.api_card_map)

        with ui.column().classes('w-full oy-card p-4 gap-3'):
            with ui.row().classes('w-full items-center justify-between flex-wrap gap-2'):
                with ui.column().classes('gap-0'):
                    ui.label('PHYSICAL STORAGE PULL-LIST').classes('oy-seclabel')
                    ui.label(f"Pull {pull_list.total_cards_needed} Cards for {pull_list.deck_name}").classes('text-base font-semibold text-white')
                ui.label(
                    f"{pull_list.total_cards_owned} Owned · {pull_list.total_cards_missing} Missing"
                ).classes('text-xs font-semibold oy-text-green' if pull_list.total_cards_missing == 0 else 'text-xs font-semibold text-amber-300')

            if not ref_col:
                ui.label('Tip: Select a Reference Collection in the header to map cards to your binders and boxes.').classes('text-xs oy-text-muted')

            for group in pull_list.groups:
                with ui.card().classes('w-full p-3 gap-2'):
                    with ui.row().classes('w-full items-center justify-between flex-wrap gap-2'):
                        with ui.row().classes('items-center gap-2'):
                            ui.icon('inventory_2', size='sm').classes('text-amber-400')
                            ui.label(group.display_name).classes('text-sm font-bold text-white')
                            ui.label(f"{group.total_cards} cards").classes('text-xs oy-text-muted')
                        if group.storage_location:
                            group_url = build_storage_navigation_url(group.storage_location, None, ref_col_file)
                            ui.button('Open Storage', icon='open_in_new', on_click=lambda u=group_url: ui.navigate.to(u)) \
                                .props('flat dense no-caps size=sm color=amber')

                    with ui.column().classes('w-full gap-1'):
                        for entry in group.entries:
                            with ui.row().classes('w-full items-center justify-between bg-white/[.03] px-2 py-1.5 rounded gap-2 flex-nowrap'):
                                with ui.row().classes('items-center gap-2 flex-grow min-w-0'):
                                    ui.checkbox(value=False).props('dense')
                                    ui.label(f"{entry.quantity_to_pull}×").classes('text-xs oy-mono font-bold text-amber-300 shrink-0')
                                    ui.label(entry.card_name).classes('text-sm text-white truncate')
                                    ui.label(f"{entry.set_code} · {entry.rarity}").classes('text-xs oy-text-muted truncate')
                                if entry.storage_location:
                                    chip_label = f"{entry.storage_location} · {entry.storage_position}" if entry.storage_position else entry.storage_location
                                    chip_url = build_storage_navigation_url(entry.storage_location, entry.storage_position, ref_col_file)
                                    ui.button(chip_label, icon='place', on_click=lambda u=chip_url: ui.navigate.to(u)) \
                                        .props('dense flat no-caps size=xs color=amber') \
                                        .classes('text-[11px] bg-amber-950/60 border border-amber-500/40 rounded px-2 shrink-0')

            if pull_list.missing_cards:
                with ui.card().classes('w-full p-3 border border-red-400/50').style('background: var(--oy-red-bg);'):
                    ui.label(f"Missing / Need to Acquire ({pull_list.total_cards_missing} copies)").classes('text-sm font-bold text-red-300 mb-2')
                    with ui.column().classes('w-full gap-1'):
                        for m in pull_list.missing_cards:
                            with ui.row().classes('w-full items-center justify-between bg-black/30 px-2 py-1 rounded gap-2'):
                                ui.label(m.card_name).classes('text-sm text-white truncate')
                                ui.label(f"Need {m.missing} more (own {m.owned}/{m.needed})").classes('text-xs oy-mono text-red-300 shrink-0')

    def _safe_refresh_topbar(self) -> None:
        if self.library_workspace_container is None:
            return
        if hasattr(self, 'render_workspace_topbar') and hasattr(self.render_workspace_topbar, 'refresh'):
            try:
                self.render_workspace_topbar.refresh()
            except Exception:
                pass

    def _active_deck_key(self) -> Optional[str]:
        if not self.state.get('current_deck_name'):
            return None
        return f"{self.state.get('current_deck_group', 'main')}/{self.state['current_deck_name']}.ydk"

    def _sync_workspace_visibility(self) -> None:
        mode = self.state.get('active_workspace', 'library')
        if self.library_workspace_container is not None:
            self.library_workspace_container.set_visibility(mode == 'library')
        if self.editor_workspace_container is not None:
            self.editor_workspace_container.set_visibility(mode == 'editor')

    async def set_workspace(
        self,
        mode: str,
        library_scope: Optional[str] = None,
    ) -> None:
        """Switch between 'library' and 'editor', flushing pending edits first."""
        target = 'editor' if mode == 'editor' else 'library'
        if self.state.get('active_workspace') == 'editor' and target == 'library':
            await self.flush_pending_save()

        self.state['active_workspace'] = target
        if library_scope is not None:
            self.library_view.controller.set_scope(library_scope)

        self._sync_workspace_visibility()
        self._safe_refresh_topbar()

        if target == 'library':
            await self.library_view.refresh_data()
            self._safe_refresh_topbar()
        else:
            if self.editor_workspace_container is not None and hasattr(self, 'render_header') and hasattr(self.render_header, 'refresh'):
                try:
                    self.render_header.refresh()
                except Exception:
                    pass

    async def open_deck_from_library(self, folder: str, filename: str) -> None:
        """Load a deck chosen from the Deck Library and switch straight into Editor."""
        await self.flush_pending_save()
        self.state['current_deck_group'] = folder
        persistence.save_ui_state({'deck_builder_last_deck_group': folder})
        self.state['available_deck_groups'] = await run.io_bound(persistence.list_deck_groups)
        self.state['available_decks'] = await run.io_bound(persistence.list_decks, folder)
        await self.load_deck(filename)
        await self.set_workspace('editor')

    async def _handle_before_library_mutation(
        self,
        affected_keys: Optional[Set[str]],
        is_delete: bool,
        affected_folder: Optional[str] = None,
    ) -> None:
        active_key = self._active_deck_key()
        curr_group = self.state.get('current_deck_group', 'main')
        in_deleted_folder = bool(
            affected_folder
            and (curr_group == affected_folder or curr_group.startswith(affected_folder + '/'))
        )
        if is_delete and active_key and (
            (affected_keys is not None and active_key in affected_keys)
            or in_deleted_folder
            or (affected_keys is None and affected_folder is None)
        ):
            self.cancel_pending_save()
        else:
            await self.flush_pending_save()

    async def _handle_library_mutation_complete(
        self,
        event: str,
        payload: Dict[str, Any],
    ) -> None:
        curr_group = self.state.get('current_deck_group', 'main')
        curr_name = self.state.get('current_deck_name')
        curr_file = f"{curr_name}.ydk" if curr_name else None

        if event == 'rename_deck' and curr_file:
            if payload.get('folder') == curr_group and payload.get('old_filename') == curr_file:
                new_file = payload.get('new_filename', curr_file)
                new_name = new_file[:-4] if new_file.lower().endswith('.ydk') else new_file
                self.state['current_deck_name'] = new_name
                if self.state.get('current_deck') is not None:
                    self.state['current_deck'].name = new_name
                persistence.save_ui_state({'deck_builder_last_deck': new_name})

        elif event == 'move_deck' and curr_file:
            if payload.get('old_folder') == curr_group and payload.get('filename') == curr_file:
                new_folder = payload.get('new_folder', curr_group)
                self.state['current_deck_group'] = new_folder
                persistence.save_ui_state({'deck_builder_last_deck_group': new_folder})

        elif event == 'bulk_move' and curr_file:
            dst = payload.get('destination')
            result = payload.get('result') or {}
            moved = result.get('moved') or []
            errors = result.get('errors') or []
            source_items = payload.get('source_items') or []
            failed_pairs = {
                (str(e.get('folder', '')), str(e.get('filename', '')))
                for e in errors
                if isinstance(e, dict)
            }
            was_selected = any(
                grp == curr_group and fname == curr_file
                for grp, fname in source_items
            )
            if (
                dst
                and was_selected
                and (curr_group, curr_file) not in failed_pairs
                and any(fname == curr_file for _f, fname in moved)
            ):
                self.state['current_deck_group'] = dst
                persistence.save_ui_state({'deck_builder_last_deck_group': dst})

        elif event == 'delete_decks' and curr_file:
            deleted = payload.get('deleted') or []
            if any(grp == curr_group and fname == curr_file for grp, fname in deleted):
                self.state['current_deck'] = None
                self.state['current_deck_name'] = None
                self.state['test_hand_state'] = None
                persistence.save_ui_state({'deck_builder_last_deck': None})
                self.refresh_deck_area()

        elif event == 'rename_folder':
            old_f = payload.get('old_folder', '')
            new_f = payload.get('new_folder', '')
            if old_f and new_f:
                if curr_group == old_f:
                    self.state['current_deck_group'] = new_f
                    persistence.save_ui_state({'deck_builder_last_deck_group': new_f})
                elif curr_group.startswith(old_f + '/'):
                    remapped = new_f + curr_group[len(old_f):]
                    self.state['current_deck_group'] = remapped
                    persistence.save_ui_state({'deck_builder_last_deck_group': remapped})

        elif event == 'delete_folder':
            del_f = payload.get('folder', '')
            mode = payload.get('mode', 'move_to_main')
            if del_f and (curr_group == del_f or curr_group.startswith(del_f + '/')):
                if mode == 'move_to_main':
                    self.state['current_deck_group'] = 'main'
                    ui_updates: Dict[str, Any] = {'deck_builder_last_deck_group': 'main'}
                    if curr_file:
                        moved = payload.get('moved') or []
                        for entry in moved:
                            if len(entry) >= 3:
                                old_grp, old_fname, new_fname = entry[0], entry[1], entry[2]
                                if old_grp == curr_group and old_fname == curr_file:
                                    new_name = (
                                        new_fname[:-4]
                                        if new_fname.lower().endswith('.ydk')
                                        else new_fname
                                    )
                                    self.state['current_deck_name'] = new_name
                                    if self.state.get('current_deck') is not None:
                                        self.state['current_deck'].name = new_name
                                    ui_updates['deck_builder_last_deck'] = new_name
                                    break
                    persistence.save_ui_state(ui_updates)
                else:
                    self.state['current_deck_group'] = 'main'
                    self.state['current_deck'] = None
                    self.state['current_deck_name'] = None
                    self.state['test_hand_state'] = None
                    persistence.save_ui_state({
                        'deck_builder_last_deck_group': 'main',
                        'deck_builder_last_deck': None,
                    })
                    self.refresh_deck_area()

        self.state['available_deck_groups'] = await run.io_bound(persistence.list_deck_groups)
        self.state['available_decks'] = await run.io_bound(
            persistence.list_decks, self.state['current_deck_group']
        )
        self._safe_refresh_topbar()
        if self.editor_workspace_container is not None and hasattr(self, 'render_header') and hasattr(self.render_header, 'refresh'):
            try:
                self.render_header.refresh()
            except Exception:
                pass

    @ui.refreshable
    def render_workspace_topbar(self):
        """Top segmented switcher (Deck Library | Deck Editor) + Editor breadcrumb."""
        mode = self.state.get('active_workspace', 'library')
        ctrl = self.library_view.controller

        with ui.element('div').classes('oy-decks-topbar q-mb-md'):
            with ui.row().classes('items-center gap-3 flex-wrap min-w-0'):
                # Segmented Switcher
                with ui.element('div').classes('oy-seg-group'):
                    lib_cls = 'oy-seg-btn oy-seg-active' if mode == 'library' else 'oy-seg-btn'
                    ed_cls = 'oy-seg-btn oy-seg-active' if mode == 'editor' else 'oy-seg-btn'
                    ui.button(
                        'Deck Library',
                        icon='grid_view',
                        on_click=lambda: self.set_workspace('library'),
                    ).props('flat dense no-caps').classes(lib_cls)
                    ui.button(
                        'Deck Editor',
                        icon='edit_note',
                        on_click=lambda: self.set_workspace('editor'),
                    ).props('flat dense no-caps').classes(ed_cls)

                # Breadcrumb when in Editor mode
                if mode == 'editor':
                    curr_folder = self.state.get('current_deck_group') or 'main'
                    folder_label = 'Main' if curr_folder == 'main' else curr_folder
                    deck_label = self.state.get('current_deck_name') or 'No Deck Selected'
                    with ui.row().classes('items-center gap-1 text-xs flex-wrap min-w-0'):
                        ui.button(
                            'Library',
                            on_click=lambda: self.set_workspace('library', library_scope='all'),
                        ).props('flat dense no-caps size=sm color=secondary').classes('px-1')
                        ui.label('/').classes('oy-text-faint')
                        ui.button(
                            folder_label,
                            on_click=lambda f=curr_folder: self.set_workspace('library', library_scope=f),
                        ).props('flat dense no-caps size=sm color=white').classes('px-1')
                        ui.label('/').classes('oy-text-faint')
                        ui.label(deck_label).classes('font-semibold text-white truncate max-w-[220px]')

            # Right summary + quick Reference Collection selector when in Library mode
            if mode == 'library':
                with ui.row().classes('items-center gap-3 flex-wrap'):
                    ui.label(
                        f"{ctrl.total_decks_count} deck{'s' if ctrl.total_decks_count != 1 else ''} · "
                        f"{ctrl.favorites_count} ★"
                    ).classes('text-xs oy-mono oy-text-muted')

                    col_options = {None: 'No Collection (Hide Owned %)'}
                    for f in self.state.get('available_collections') or []:
                        col_options[f] = f.replace('.json', '')
                    curr_col_file = self.state.get('reference_collection_name')
                    if curr_col_file and curr_col_file not in col_options:
                        curr_col_file = None

                    async def on_lib_col_change(e):
                        val = e.value
                        persistence.save_ui_state({'deck_builder_last_collection': val})
                        self.state['reference_collection_name'] = val
                        self.state['reference_storage'] = None
                        if val:
                            self.state['reference_collection'] = await run.io_bound(
                                persistence.load_collection, val
                            )
                        else:
                            self.state['reference_collection'] = None
                        self._invalidate_owned_map_cache()
                        self._get_filtered_owned_map()
                        await self.library_view.refresh_data()
                        self.render_header.refresh()

                    ui.select(
                        col_options,
                        value=curr_col_file,
                        label='Collection',
                        on_change=on_lib_col_change,
                    ).props('dense outlined dark options-dense').classes('min-w-[190px]')

    def build_ui(self):
        self.filter_dialog = ui.dialog().props('position=right')
        with self.filter_dialog, ui.card().classes('h-full w-96 bg-gray-900 border-l border-gray-700 p-0 flex flex-col'):
             with ui.scroll_area().classes('flex-grow w-full'):
                 self.filter_pane = FilterPane(self.state, self.apply_filters, self.reset_filters)
                 self.filter_pane.build()

        self.render_workspace_topbar()

        # Deck Library Workspace
        self.library_workspace_container = ui.column().classes('w-full gap-3 min-w-0')
        with self.library_workspace_container:
            page_header(
                'Deck Library',
                'Organize decks across nested folders, track collection ownership, and jump straight into editing or playtesting.',
            )
            self.library_view.build()

        # Deck Editor Workspace (100% existing editor features preserved)
        self.editor_workspace_container = ui.column().classes('w-full gap-2 min-w-0')
        with self.editor_workspace_container:
            self.render_header()
            # Removed fixed height to allow page scrolling
            with ui.row().classes('w-full gap-4 flex-nowrap items-start') \
                .props('id="deck-builder-container"') \
                .on('deck_change', self.handle_deck_change):

                # Gallery is sticky so it stays visible while scrolling decks
                with ui.column().classes('w-1/4 h-[calc(100vh-140px)] sticky top-4 oy-card flex flex-col deck-builder-search-results relative overflow-hidden'):
                    # HEADER (Search, Filters, etc.)
                    with ui.column().classes('w-full p-2 gap-2 border-b border-white/10 bg-white/[.03]'):
                         with ui.row().classes('deck-builder-library-header w-full items-center justify-between'):
                             ui.label('Library').classes('oy-display text-base font-semibold text-white px-2')

                             with ui.row().classes('deck-builder-library-controls gap-1 items-center'):
                                 async def on_owned_toggle(e):
                                    self.state['only_owned'] = e.value
                                    persistence.save_ui_state({'deck_builder_only_owned': e.value})
                                    await self.apply_filters()
                                 ui.switch('Owned Only', value=self.state['only_owned'], on_change=on_owned_toggle).props('dense').classes('text-white text-xs')

                                 ui.separator().props('vertical').classes('mx-2 h-6 bg-gray-800')

                                 # Sort Controls
                                 sort_btn = None

                                 async def on_sort_change(e):
                                     self.state['sort_by'] = e.value
                                     # Smart default similar to Collection
                                     if e.value != 'Name': self.state['sort_descending'] = True
                                     else: self.state['sort_descending'] = False

                                     persistence.save_ui_state({
                                         'deck_builder_sort_by': self.state['sort_by'],
                                         'deck_builder_sort_desc': self.state['sort_descending']
                                     })

                                     if sort_btn:
                                         sort_btn.props(f'icon={"arrow_downward" if self.state["sort_descending"] else "arrow_upward"}')
                                     await self.apply_filters()

                                 ui.select(['Name', 'ATK', 'DEF', 'Level', 'Newest', 'Price', 'Quantity', 'Set Code'],
                                           value=self.state['sort_by'], on_change=on_sort_change) \
                                           .props('dense options-dense').classes('w-24 text-xs')

                                 async def toggle_sort():
                                     self.state['sort_descending'] = not self.state['sort_descending']
                                     persistence.save_ui_state({'deck_builder_sort_desc': self.state['sort_descending']})
                                     if sort_btn:
                                         sort_btn.props(f'icon={"arrow_downward" if self.state["sort_descending"] else "arrow_upward"}')
                                     await self.apply_filters()

                                 sort_icon = 'arrow_downward' if self.state['sort_descending'] else 'arrow_upward'
                                 with ui.button(icon=sort_icon, on_click=toggle_sort).props('flat dense size=sm color=white') as b:
                                     sort_btn = b
                                     ui.tooltip('Toggle Sort Direction')

                                 with ui.button(icon='filter_list', on_click=self.filter_dialog.open).props('flat color=white dense'):
                                     ui.tooltip('Filters')

                         async def on_search(e):
                            self.state['search_text'] = e.value
                            await self.apply_filters()

                         async def on_search_enter():
                            if self.state['filtered_items'] and self.state['current_deck']:
                                await self.quick_add_card(self.state['filtered_items'][0], 'auto')

                         ui.input(placeholder='Search name, set, passcode, storage… (↵ quick-add)', value=self.state['search_text'], on_change=on_search) \
                            .props('debounce=120 icon=search clearable dense outlined dark input-class=text-white').classes('w-full') \
                            .on('keydown.enter.prevent', on_search_enter)

                    # RESULTS CONTAINER
                    self.search_results_container = ui.column().classes('w-full flex-grow overflow-hidden flex flex-col')

                # Deck area grows with content; persistent sub-nav never disappears
                with ui.column().classes('flex-grow relative deck-builder-deck-area gap-3'):
                     self.render_right_subnav()

                     self.zones_panel = ui.column().classes('w-full gap-2')
                     with self.zones_panel:
                         self.empty_deck_banner = ui.column().classes('oy-empty-state w-full')
                         with self.empty_deck_banner:
                             ui.icon('style', size='lg').classes('oy-text-faint')
                             ui.label('No Deck Selected').classes('text-base font-semibold text-white')
                             ui.label('Create a new deck, import a .ydk or YGOPRODeck URL, or pick an existing deck above.').classes('text-xs oy-text-muted max-w-md')
                             ui.button('New / Import Deck', icon='add', on_click=self.open_new_deck_dialog).props('dense no-caps color=secondary')

                         self.setup_zone('Main Deck', 'main')
                         self.setup_zone('Extra Deck', 'extra')
                         self.setup_zone('Side Deck', 'side')

                     self.hand_panel = ui.column().classes('w-full gap-2')
                     with self.hand_panel:
                         self.render_test_hand_panel()

                     self.pull_panel = ui.column().classes('w-full gap-2')
                     with self.pull_panel:
                         self.render_pull_list_panel()

                     self._sync_right_tab_visibility()

        self._sync_workspace_visibility()
        self.refresh_search_results()
        ui.timer(0.1, self.load_initial_data, once=True)

def deck_builder_page(
    initial_deck: Optional[str] = None,
    initial_group: Optional[str] = None,
    initial_view: Optional[str] = None,
):
    page = DeckBuilderPage(
        initial_deck=initial_deck,
        initial_group=initial_group,
        initial_view=initial_view,
    )
    page.build_ui()
