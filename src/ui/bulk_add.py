from nicegui import ui, run
from src.core.audit import audited
from src.core.persistence import persistence
from src.ui.save_conflict import save_collection_from_ui, error_text
from src.ui.collection_saving import CollectionSaving
from src.services.pending_changelog import PendingChangelog
from src.core.changelog_manager import changelog_manager
from src.core.config import config_manager
from src.services.ygo_api import ygo_service, ApiCard
from src.services.image_manager import image_manager
from src.services.collection_editor import CollectionEditor, EditError
from src.core.utils import normalize_set_code, extract_language_code, transform_set_code, LANGUAGE_COUNTRY_MAP
from src.core.constants import CARD_CONDITIONS, CONDITION_ABBREVIATIONS
from src.ui.components.filter_pane import FilterPane
from src.ui.components.single_card_view import SingleCardView
from src.ui.components.structure_deck_dialog import StructureDeckDialog
from src.ui.theme import page_header
from src.ui.collection import get_display_price_for_variant
from src.core.models import ApiCardSet, Collection
from dataclasses import dataclass
from typing import Iterable, Iterator, List, Optional, Any, Dict, Tuple
import logging
import asyncio
import re

logger = logging.getLogger(__name__)

# Filter values that let every card through, for both panes. The upper end of a
# range means "and more": 5000 ATK/DEF, a price of 1000 and 100 copies.
NO_FILTERS = {
    'filter_set': '', 'filter_rarity': '', 'filter_attr': '',
    'filter_card_type': ['Monster', 'Spell', 'Trap'],
    'filter_monster_race': '', 'filter_st_race': '', 'filter_archetype': '',
    'filter_monster_category': [], 'filter_level': None,
    'filter_atk_min': 0, 'filter_atk_max': 5000,
    'filter_def_min': 0, 'filter_def_max': 5000,
    'filter_price_min': 0.0, 'filter_price_max': 1000.0,
    'filter_ownership_min': 0, 'filter_ownership_max': 100,
    'filter_condition': [], 'filter_owned_lang': '', 'filter_storage': [],
}
# About owned copies: the library pane neither offers nor applies these.
OWNED_FILTERS = ('filter_ownership_min', 'filter_ownership_max', 'filter_condition', 'filter_owned_lang',
                 'filter_storage')


def _no_filters() -> Dict[str, Any]:
    return {key: list(value) if isinstance(value, list) else value for key, value in NO_FILTERS.items()}


def _is_filtered(state: Dict[str, Any], search_key: str, ignore: Iterable[str] = ()) -> bool:
    """Whether the filters of a pane hide anything, by the same values the pane applies."""
    if (state[search_key] or '').strip():
        return True
    for key, neutral in NO_FILTERS.items():
        value = state[key]
        if key in ignore:
            continue
        if key == 'filter_level':
            active = value is not None
        elif key == 'filter_card_type':
            active = bool(value) and not set(neutral) <= set(value)
        elif key.endswith('_min'):
            active = (value or 0) > neutral
        elif key.endswith('_max'):
            active = value is not None and value < neutral
        else:
            active = bool(value)
        if active:
            return True
    return False


def _in_range(value: Optional[float], low: Optional[float], high: Optional[float], limit: float) -> bool:
    """``low <= value <= high``; ``high`` at the end of the scale means no upper limit.
    A card without the value (a spell's ATK) only passes if no limit is set."""
    low = low or 0
    high = limit if high is None else high
    if low <= 0 and high >= limit:
        return True
    return value is not None and value >= low and (high >= limit or value <= high)


def get_grouping_key_parts(set_code: str):
    """
    Parses set code into (Prefix, Category, Number).
    Category distinguishes between "Standard" (2-letter region or merged languages),
    "Legacy EU" (1-letter region), and "NA" (No region).
    """
    # Case 1: Code-RegionNumber (e.g. RA01-EN054, LOB-E001)
    match = re.match(r'^([A-Za-z0-9]+)-([A-Za-z]+)(\d+)$', set_code)
    if match:
        prefix = match.group(1).upper()
        region = match.group(2)
        number = match.group(3)

        # 1-letter region -> Legacy EU (E, G, F, I, S, P)
        if len(region) == 1:
            category = 'LEGACY_EU'
        else:
            # 2+ letter region -> Standard (EN, DE, FR, etc.) - merged
            category = 'STD'
        return prefix, category, number

    # Case 2: Code-Number (e.g. SDY-006) -> NA
    match = re.match(r'^([A-Za-z0-9]+)-(\d+)$', set_code)
    if match:
        prefix = match.group(1).upper()
        number = match.group(2)
        return prefix, 'NA', number

    # Fallback
    return set_code, 'UNKNOWN', '000'

# Library and Collection side by side from lg up; stacked (each 70% of the screen) on
# phones, where two half-width panes left no room for search or the card grid.
BULK_ADD_PANES_CLASSES = (
    'w-full gap-4 flex-col lg:flex-row lg:flex-nowrap lg:h-[calc(100vh-140px)] relative z-[60]'
)
BULK_ADD_PANE_CLASSES = 'w-full lg:w-1/2 h-[70vh] lg:h-full oy-card flex flex-col overflow-hidden'
# Pane headers wrap instead of scrolling sideways (each pane is only ~330 px wide at
# 1024 px and ~310 px on phones); the search box gets its own row until xl.
BULK_ADD_PANE_HEADER_CLASSES = (
    'w-full p-2 bg-white/[.03] border-b border-white/10 items-center justify-between gap-2 flex-wrap'
)
BULK_ADD_PANE_TOOLS_CLASSES = 'items-center gap-1 flex-wrap'
BULK_ADD_SEARCH_CLASSES = 'w-full xl:w-52 text-sm'


@dataclass
class LibraryEntry:
    id: str # Unique ID for UI (card_id + variant hash)
    api_card: ApiCard
    set_code: str
    set_name: str
    rarity: str
    image_url: str
    image_id: int
    price: float = 0.0

@dataclass
class BulkCollectionEntry:
    id: str # Unique ID for UI
    api_card: ApiCard
    quantity: int
    set_code: str
    set_name: str
    rarity: str
    language: str
    condition: str
    first_edition: bool
    image_url: str
    image_id: int
    variant_id: str
    storage_location: Optional[str] = None
    price: float = 0.0
    storage_position: Optional[str] = None
    market_price: float = 0.0  # what the price filter compares, as on the Collection page

def _resolve_set_name(api_card: ApiCard, target_set_code: str) -> str:
    if not api_card or not api_card.card_sets:
        return "Unknown Set"

    # 1. Exact Match
    for s in api_card.card_sets:
         if s.set_code == target_set_code:
             return s.set_name

    # 2. Normalized Match
    target_norm = normalize_set_code(target_set_code)
    for s in api_card.card_sets:
        if normalize_set_code(s.set_code) == target_norm:
            return s.set_name

    return "Unknown Set"

def _build_collection_entries(col: Collection, api_card_map: Dict[int, ApiCard],
                              card_id: Optional[int] = None) -> List[BulkCollectionEntry]:
    """One row per stack; ``card_id``: only the rows of that card."""
    entries = []
    for card in col.cards:
        if card_id is not None and card.card_id != card_id: continue
        api_card = api_card_map.get(card.card_id)
        if not api_card: continue

        for variant in card.variants:
            img_id = variant.image_id if variant.image_id else (api_card.card_images[0].id if api_card.card_images else api_card.id)
            img_url = api_card.card_images[0].image_url_small if api_card.card_images else None
            if variant.image_id and api_card.card_images:
                for img in api_card.card_images:
                    if img.id == variant.image_id:
                        img_url = img.image_url_small
                        break

            set_name = _resolve_set_name(api_card, variant.set_code)
            market_price = get_display_price_for_variant(
                api_card, variant.variant_id, variant.set_code, variant.rarity, variant.image_id)

            for entry in variant.entries:
                # Include storage and position in ID to distinguish stacks
                loc_str = str(entry.storage_location) if entry.storage_location else "None"
                unique_id = f"{variant.variant_id}_{entry.language}_{entry.condition}_{entry.first_edition}_{loc_str}"
                if entry.storage_position:
                    unique_id += f"_{entry.storage_position}"
                entries.append(BulkCollectionEntry(
                    id=unique_id,
                    api_card=api_card,
                    quantity=entry.quantity,
                    set_code=variant.set_code,
                    set_name=set_name,
                    rarity=variant.rarity,
                    language=entry.language,
                    condition=entry.condition,
                    first_edition=entry.first_edition,
                    image_url=img_url,
                    image_id=img_id,
                    variant_id=variant.variant_id,
                    storage_location=entry.storage_location,
                    storage_position=entry.storage_position,
                    price=0.0,
                    market_price=market_price or 0.0,
                ))
    return entries

class BulkAddPage(CollectionSaving):
    def __init__(self):
        # Global Metadata (shared)
        self.metadata = {
            'available_sets': [],
            'available_monster_races': [],
            'available_st_races': [],
            'available_archetypes': [],
            'available_card_types': ['Monster', 'Spell', 'Trap', 'Skill'],
        }

        # UI State
        default_lang = config_manager.get_language() or 'EN'
        if default_lang: default_lang = default_lang.upper()

        page_size = config_manager.get_bulk_add_page_size()

        self.state = {
            'selected_collection': None,
            'default_language': default_lang,
            'default_condition': 'Near Mint',
            'default_first_ed': False,
            'default_storage': None,
            'available_collections': [],

            # Library State
            'library_cards': [], # List[ApiCard]
            'library_filtered': [],
            'library_filtered_count': 0,
            'library_page': 1,
            'library_page_size': page_size,
            'library_total_pages': 1,
            'library_search_text': '',
            'library_sort_by': 'Name',
            'library_sort_desc': False,

            # Library Filters (FilterPane keys)
            **_no_filters(),

            # Linking metadata to state for FilterPane
            **self.metadata
        }

        # Collection View State (Separate filter state)
        self.col_state = {
            'collection_cards': [], # List[BulkCollectionEntry]
            'collection_filtered': [],
            'collection_page': 1,
            'collection_page_size': page_size,
            'collection_total_pages': 1,
            'search_text': '', # mapped manually in apply
            'sort_by': 'Newest',
            'sort_desc': True,

            # Filters (standard keys for FilterPane)
            **_no_filters(),
            'available_storage': [],

             # Metadata linking
            **self.metadata
        }

        self.single_card_view = SingleCardView()
        self.structure_deck_dialog = StructureDeckDialog(self.process_structure_deck_add)
        self.library_filter_pane = None
        self.collection_filter_pane = None
        self.current_collection_obj = None
        self.api_card_map = {} # id -> ApiCard
        self._library_filtered_cards: List[ApiCard] = []
        self._library_variant_sort_refs: Optional[List[Tuple[ApiCard, Optional[ApiCardSet]]]] = None
        self._library_filter_values: Dict[str, Any] = {}

        # Load available collections
        self.state['available_collections'] = persistence.list_collections()

        # Load UI state for persistence
        ui_state = persistence.load_ui_state()

        saved_col = ui_state.get('bulk_selected_collection')
        if saved_col and saved_col in self.state['available_collections']:
             self.state['selected_collection'] = saved_col
        elif self.state['available_collections']:
             self.state['selected_collection'] = self.state['available_collections'][0]

        # Load defaults
        self.state['default_language'] = ui_state.get('bulk_default_lang', self.state['default_language'])
        self.state['default_condition'] = ui_state.get('bulk_default_cond', self.state['default_condition'])
        self.state['default_first_ed'] = ui_state.get('bulk_default_first', self.state['default_first_ed'])
        self.state['default_storage'] = ui_state.get('bulk_default_storage', self.state['default_storage'])

        # Load update options
        self.state['update_apply_lang'] = ui_state.get('bulk_update_apply_lang', False)
        self.state['update_apply_cond'] = ui_state.get('bulk_update_apply_cond', False)
        self.state['update_apply_first'] = ui_state.get('bulk_update_apply_first', False)
        self.state['update_apply_storage'] = ui_state.get('bulk_update_apply_storage', False)

        # Load sort preferences
        self.state['library_sort_by'] = ui_state.get('bulk_library_sort_by', self.state['library_sort_by'])
        self.state['library_sort_desc'] = ui_state.get('bulk_library_sort_desc', self.state['library_sort_desc'])
        self.col_state['sort_by'] = ui_state.get('bulk_collection_sort_by', self.col_state['sort_by'])
        self.col_state['sort_desc'] = ui_state.get('bulk_collection_sort_desc', self.col_state['sort_desc'])

        self.undoing = False
        # Undo entries are written only after the change is saved (#600).
        self.pending_log = PendingChangelog(changelog_manager)

    # What CollectionSaving needs to know about this page
    def _selected_file(self): return self.state['selected_collection']
    def _select_file(self, filename): self.state['selected_collection'] = filename
    def _get_collection(self): return self.current_collection_obj
    def _set_collection(self, collection): self.current_collection_obj = collection

    async def _write_collection(self, collection, filename):
        await save_collection_from_ui(collection, filename, self.pending_log)

    def _schedule_save(self):
        current = self.editing()
        if current:
            self.schedule_collection_save(*current)

    async def reset_library_filters(self):
        # Reset State
        self.state.update(_no_filters(), library_search_text='')

        # Reset UI
        if self.library_filter_pane:
            self.library_filter_pane.reset_ui_elements()

        # Apply
        await self.apply_library_filters()

        # Force update of search input if bound
        # Note: Since we updated s['library_search_text'], if the input is bound, it should update.
        # However, for search inputs, we usually bind explicitly or use on_change.
        # In build_ui: ui.input(..., on_change=on_search)
        # It is NOT bound to value. We need to find the element and set value or force update.
        # I'll handle this in build_ui by assigning the input to a variable.

    async def reset_collection_filters(self):
        # Reset State
        self.col_state.update(_no_filters(), search_text='')

        # Reset UI
        if self.collection_filter_pane:
            self.collection_filter_pane.reset_ui_elements()

        # Apply
        await self.apply_collection_filters()

    async def _edit_card(self, api_card, set_code, rarity, image_id, change, description) -> bool:
        """Run ``change(collection)`` for one card, log it for Undo and schedule the save.

        Stays with the collection that is open now, also if another one is
        selected while this waits. ``False`` if nothing was changed.
        """
        current = self.editing()
        if not current:
            return False
        col, filename = current
        try:
            # Ensure variant exists in global DB (using app language)
            await ygo_service.ensure_card_variant(
                card_id=api_card.id,
                set_code=set_code,
                set_rarity=rarity,
                image_id=image_id,
                language=config_manager.get_language().lower()
            )
            if not self.record(col, filename, [api_card.id], lambda: change(col), description):
                ui.notify('Nothing changed: these copies are no longer in the collection.', type='warning')
                return False
            self.schedule_collection_save(col, filename)
            if self.current_collection_obj is col:
                await self._show_card_changes(col, api_card)
            return True
        except EditError as e:
            ui.notify(str(e), type='warning')
        except Exception as e:
            logger.error(f"Error updating collection: {e}")
            ui.notify(f"Error: {error_text(e)}", type='negative')
        return False

    async def _show_card_changes(self, col, api_card):
        """Rebuild the rows of one card; its new stacks go to the top."""
        fresh = {entry.id: entry for entry in
                 _build_collection_entries(col, {api_card.id: api_card}, card_id=api_card.id)}
        rows = []
        for row in self.col_state['collection_cards']:
            if row.api_card.id != api_card.id:
                rows.append(row)
            elif row.id in fresh:
                rows.append(fresh.pop(row.id))
        self.col_state['collection_cards'] = list(fresh.values()) + rows
        await self.apply_collection_filters(reset_page=False)

    @audited("Undo last change")
    async def undo_last_action(self):
        if await self.undo_last(changelog_manager):
            self.render_header.refresh()
            await self.refresh_collection_view_from_memory()

    async def _finish_batch(self, col, filename, records, done_message, nothing_message, nothing_type='warning'):
        """Save a batch that was applied and logged, then show the result."""
        if not records:
            ui.notify(nothing_message, type=nothing_type)
            return
        if await self.save_collection_now(col, filename):
            ui.notify(done_message, type='positive')
        self.render_header.refresh()
        if self.current_collection_obj is col:
            await self.refresh_collection_view_from_memory()

    async def process_structure_deck_add(self, deck_name: str, cards: List[Dict[str, Any]]):
        current = self.editing()
        if not current:
            ui.notify("No collection selected", type='negative')
            return
        collection, filename = current

        defaults = {
            'lang': self.state['default_language'],
            'cond': self.state['default_condition'],
            'first': self.state['default_first_ed'],
            'storage': self.state['default_storage']
        }

        additions = []

        requested_codes = {card_info['set_code'] for card_info in cards}
        set_code_map = {}
        for api_card in self.state['library_cards']:
            for card_set in api_card.card_sets:
                if card_set.set_code in requested_codes:
                    set_code_map[card_set.set_code] = api_card
            if len(set_code_map) == len(requested_codes):
                break

        for card_info in cards:
            set_code = card_info['set_code']
            qty = card_info['quantity']
            rarity = card_info['rarity']

            # Find ApiCard
            api_card = set_code_map.get(set_code)

            # If not found by exact match, try normalized
            if not api_card:
                 # Check if the set code exists in our known sets?
                 # If the card is not in our DB, we skip it as per instructions.
                 logger.warning(f"Card {set_code} not found in local DB. Skipping.")
                 continue

            # Determine Image ID
            # Look for the specific set variant in api_card
            image_id = None
            variant_id = None

            if api_card.card_sets:
                for s in api_card.card_sets:
                    if s.set_code == set_code:
                        image_id = s.image_id
                        variant_id = s.variant_id
                        break

            if not image_id and api_card.card_images:
                image_id = api_card.card_images[0].id

            # Transform Set Code
            final_set_code = transform_set_code(set_code, defaults['lang'])
            if final_set_code != set_code:
                # If set code changed, we cannot reuse the variant_id from the original set code
                variant_id = None

            additions.append(dict(api_card=api_card, set_code=final_set_code, rarity=rarity, quantity=qty,
                                  image_id=image_id, variant_id=variant_id))

        def add_all():
            for addition in additions:
                CollectionEditor.apply_change(
                    collection=collection, language=defaults['lang'], condition=defaults['cond'],
                    first_edition=defaults['first'], storage_location=defaults['storage'], mode='ADD', **addition)

        records = self.record(collection, filename, {a['api_card'].id for a in additions}, add_all,
                              f"Imported {deck_name}")
        await self._finish_batch(
            collection, filename, records,
            f"Added {sum(a['quantity'] for a in additions)} cards from {deck_name}",
            "No valid cards found to add (check database update?)")

    async def add_card_to_collection(self, entry: LibraryEntry, lang, cond, first, qty):
        final_set_code = transform_set_code(entry.set_code, lang)
        storage = self.state['default_storage']
        success = await self._edit_card(
            entry.api_card, final_set_code, entry.rarity, entry.image_id,
            lambda col: CollectionEditor.apply_change(
                collection=col, api_card=entry.api_card, set_code=final_set_code, rarity=entry.rarity,
                language=lang, quantity=qty, condition=cond, first_edition=first, image_id=entry.image_id,
                mode='ADD', storage_location=storage),
            f"Added {entry.api_card.name}")
        if success:
            ui.notify(f"Added {entry.api_card.name}", type='positive')
            self.render_header.refresh()
        return success

    async def _change_stack(self, entry: BulkCollectionEntry, quantity: int, mode: str, message: str):
        """Change the quantity of exactly the stack a row shows."""
        success = await self._edit_card(
            entry.api_card, entry.set_code, entry.rarity, entry.image_id,
            lambda col: CollectionEditor.apply_change(
                collection=col, api_card=entry.api_card, quantity=quantity, mode=mode, **self._stack_of(entry)),
            message)
        if success:
            ui.notify(message, type='info')
            self.render_header.refresh()
        return success

    @staticmethod
    def _stack_of(entry: BulkCollectionEntry) -> Dict[str, Any]:
        return dict(set_code=entry.set_code, rarity=entry.rarity, language=entry.language,
                    condition=entry.condition, first_edition=entry.first_edition, image_id=entry.image_id,
                    variant_id=entry.variant_id, storage_location=entry.storage_location,
                    storage_position=entry.storage_position)

    async def remove_card_from_collection(self, entry: BulkCollectionEntry):
        return await self._change_stack(entry, 0, 'SET', f"Removed {entry.api_card.name}")

    async def reduce_collection_card_qty(self, entry: BulkCollectionEntry):
        return await self._change_stack(entry, -1, 'ADD', f"Removed 1x {entry.api_card.name}")

    async def handle_drop(self, e):
        detail = e.args.get('detail', {})
        data_id = detail.get('data_id')
        from_id = detail.get('from_id')
        to_id = detail.get('to_id')

        if not data_id: return

        # ADD: Library -> Collection
        if from_id == 'library-list' and to_id == 'collection-list':
             entry = next((item for item in self.state['library_filtered'] if item.id == data_id), None)
             if not entry: return

             lang = self.state['default_language']
             cond = self.state['default_condition']
             is_first = self.state['default_first_ed']

             await self.add_card_to_collection(entry, lang, cond, is_first, 1)

        # REMOVE: Collection -> Library (Drag back to library to remove)
        elif from_id == 'collection-list' and to_id == 'library-list':
             entry = next((item for item in self.col_state['collection_cards'] if item.id == data_id), None)
             if not entry: return

             await self.remove_card_from_collection(entry)
             # Refresh library to ensure the dropped item doesn't stay as a ghost
             self.render_library_content.refresh()

        # REORDER/REFRESH: Collection -> Collection
        elif from_id == 'collection-list' and to_id == 'collection-list':
            self.render_collection_content.refresh()

    # ... [Previous methods: on_collection_change, _setup_card_tooltip, load_library_data, apply_library_filters, etc.]
    # (I will include the full class content in write_file to ensure consistency)

    async def process_batch_update(self, entries: List[BulkCollectionEntry]):
        current = self.editing()
        if not current:
            return
        collection, filename = current
        entries = list(entries)

        # Check what we are updating
        apply_lang = self.state.get('update_apply_lang', False)
        apply_cond = self.state.get('update_apply_cond', False)
        apply_first = self.state.get('update_apply_first', False)
        apply_storage = self.state.get('update_apply_storage', False)

        if not (apply_lang or apply_cond or apply_first or apply_storage):
            ui.notify("No update options selected.", type='warning')
            return

        defaults = {
            'lang': self.state['default_language'],
            'cond': self.state['default_condition'],
            'first': self.state['default_first_ed'],
            'storage': self.state['default_storage']
        }

        # Pre-process to ensure new variants exist if set code changes due to language
        variants_to_ensure = []
        for entry in entries:
            new_lang = defaults['lang'] if apply_lang else entry.language
            final_set_code = transform_set_code(entry.set_code, new_lang)
            if final_set_code != entry.set_code:
                 variants_to_ensure.append({
                    'card_id': entry.api_card.id,
                    'set_code': final_set_code,
                    'set_rarity': entry.rarity,
                    'image_id': entry.image_id
                })

        if variants_to_ensure:
            await ygo_service.ensure_card_variants(variants_to_ensure, language=config_manager.get_language().lower())

        changes = {}
        if apply_lang: changes['language'] = defaults['lang']
        if apply_cond: changes['condition'] = defaults['cond']
        if apply_first: changes['first_edition'] = defaults['first']
        if apply_storage: changes['storage_location'] = defaults['storage']
        updated = 0

        def update_all():
            nonlocal updated
            for entry in entries:
                # The stack as a whole: it keeps its slot, cost, dates and value.
                new_code = (transform_set_code(entry.set_code, defaults['lang'])
                            if apply_lang and entry.language != defaults['lang'] else None)
                if CollectionEditor.update_stack(
                    collection, entry.api_card.id, entry.variant_id, language=entry.language,
                    condition=entry.condition, first_edition=entry.first_edition,
                    storage_location=entry.storage_location, storage_position=entry.storage_position,
                    new_set_code=new_code, changes=changes,
                ):
                    updated += 1

        records = self.record(collection, filename, {entry.api_card.id for entry in entries}, update_all,
                              f"Bulk Updated {len(entries)} stacks")
        await self._finish_batch(collection, filename, records, f"Updated {updated} entries",
                                 "No cards required updates.", 'info')

    async def on_update_all_click(self):
        entries = list(self.col_state['collection_filtered'])  # what the user sees and confirms
        filtered = self.is_collection_filtered()
        count = len(entries)
        if count == 0:
            ui.notify("No cards to update.", type='warning')
            return

        if not (self.state.get('update_apply_lang') or
                self.state.get('update_apply_cond') or
                self.state.get('update_apply_first') or
                self.state.get('update_apply_storage')):
            ui.notify("Select at least one property to update (Lang, Cond, 1st, or Storage).", type='warning')
            return

        async def execute():
             await self.process_batch_update(entries)

        updates = []
        if self.state.get('update_apply_lang'): updates.append(f"Language -> {self.state['default_language']}")
        if self.state.get('update_apply_cond'): updates.append(f"Condition -> {self.state['default_condition']}")
        if self.state.get('update_apply_first'): updates.append(f"1st Ed -> {'Yes' if self.state['default_first_ed'] else 'No'}")
        if self.state.get('update_apply_storage'): updates.append(f"Storage -> {self.state['default_storage'] or 'None'}")

        update_str = ", ".join(updates)

        with ui.dialog() as d, ui.card():
             ui.label("Confirm Bulk Update").classes('text-h6')
             ui.label(f"Update {count} filtered entries?")
             ui.label(f"Applying: {update_str}").classes('font-bold text-accent')

             with ui.row().classes('justify-end'):
                 ui.button("Cancel", on_click=d.close).props('flat')
                 async def on_confirm():
                     d.close()
                     await asyncio.sleep(0.2)
                     if not filtered:
                         await self.show_double_confirmation(count, execute, "UPDATE ALL")
                     else:
                         await execute()
                 ui.button("Update All", on_click=on_confirm).props('color=warning')
        d.open()

    # Copying previous methods for completeness...
    async def process_batch_add(self, entries: Iterable[LibraryEntry]):
        current = self.editing()
        if not current:
            ui.notify("No collection selected", type='negative')
            return
        collection, filename = current

        lang = self.state['default_language']
        cond = self.state['default_condition']
        first = self.state['default_first_ed']
        storage = self.state['default_storage']

        variants_to_ensure = []
        for entry in entries:
            final_set_code = transform_set_code(entry.set_code, lang)
            variants_to_ensure.append({
                'card_id': entry.api_card.id,
                'set_code': final_set_code,
                'set_rarity': entry.rarity,
                'image_id': entry.image_id,
                '_api_card': entry.api_card,
            })

        if variants_to_ensure:
            await ygo_service.ensure_card_variants(variants_to_ensure, language=config_manager.get_language().lower())

        def add_all():
            for item in variants_to_ensure:
                CollectionEditor.apply_change(
                    collection=collection, api_card=item['_api_card'], set_code=item['set_code'],
                    rarity=item['set_rarity'], language=lang, quantity=1, condition=cond, first_edition=first,
                    image_id=item['image_id'], mode='ADD', storage_location=storage)

        records = self.record(collection, filename, {item['card_id'] for item in variants_to_ensure}, add_all,
                              f"Bulk Added {len(variants_to_ensure)} cards")
        await self._finish_batch(collection, filename, records, f"Added {len(variants_to_ensure)} cards",
                                 "No cards to add.")

    async def process_batch_remove(self, entries: List[BulkCollectionEntry]):
        current = self.editing()
        if not current:
            return
        collection, filename = current
        entries = list(entries)
        removed = 0

        def remove_all():
            nonlocal removed
            for entry in entries:
                if CollectionEditor.apply_change(collection=collection, api_card=entry.api_card, quantity=0,
                                                 mode='SET', **self._stack_of(entry)):
                    removed += 1

        records = self.record(collection, filename, {entry.api_card.id for entry in entries}, remove_all,
                              f"Bulk Removed {len(entries)} entries")
        await self._finish_batch(collection, filename, records, f"Removed {removed} entries", "No cards to remove.")

    def is_library_filtered(self):
        return _is_filtered(self.state, 'library_search_text', ignore=OWNED_FILTERS)

    def is_collection_filtered(self):
        return _is_filtered(self.col_state, 'search_text')

    async def show_double_confirmation(self, count, callback, action_label):
        self.warning_dialog.clear()
        with self.warning_dialog, ui.card():
             ui.label("WARNING: NO FILTERS ACTIVE").classes('text-h6 text-red font-bold')
             ui.label(f"You are about to {action_label} {count} items (ENTIRE SET).")
             ui.label("This cannot be easily undone.")
             with ui.row().classes('justify-end'):
                 ui.button("Cancel", on_click=self.warning_dialog.close).props('flat')
                 async def on_ok():
                     self.warning_dialog.close()
                     await callback()
                 ui.button(f"I UNDERSTAND - {action_label}", on_click=on_ok).props('color=red')
        self.warning_dialog.open()

    async def on_add_all_click(self):
        refs = list(self._iter_filtered_library_refs())  # what the user sees and confirms
        filtered = self.is_library_filtered()
        count = len(refs)
        if count == 0:
            ui.notify("No cards to add.", type='warning')
            return

        async def execute():
             await self.process_batch_add(self._build_library_entry(card, card_set) for card, card_set in refs)

        with ui.dialog() as d, ui.card():
             ui.label("Confirm Bulk Add").classes('text-h6')
             ui.label(f"Add {count} filtered cards to collection?")
             with ui.row().classes('justify-end'):
                 ui.button("Cancel", on_click=d.close).props('flat')
                 async def on_confirm():
                     d.close()
                     await asyncio.sleep(0.2)
                     if not filtered:
                         await self.show_double_confirmation(count, execute, "ADD ALL")
                     else:
                         await execute()
                 ui.button("Add", on_click=on_confirm).props('color=positive')
        d.open()

    async def on_remove_all_click(self):
        entries = list(self.col_state['collection_filtered'])  # what the user sees and confirms
        filtered = self.is_collection_filtered()
        count = len(entries)
        if count == 0:
            ui.notify("No cards to remove.", type='warning')
            return

        async def execute():
             await self.process_batch_remove(entries)

        with ui.dialog() as d, ui.card():
             ui.label("Confirm Bulk Remove").classes('text-h6')
             ui.label(f"Remove {count} filtered entries from collection?")
             ui.label("(This will set their quantity to 0)").classes('text-caption text-gray-400')
             with ui.row().classes('justify-end'):
                 ui.button("Cancel", on_click=d.close).props('flat')
                 async def on_confirm():
                     d.close()
                     await asyncio.sleep(0.2)
                     if not filtered:
                         await self.show_double_confirmation(count, execute, "REMOVE ALL")
                     else:
                         await execute()
                 ui.button("Remove All", on_click=on_confirm).props('color=negative')
        d.open()

    async def on_collection_change(self, new_val):
        if not await self.switch_collection(new_val):
            self.render_header.refresh()  # show the collection the page still has
            return
        self.col_state['collection_cards'] = []  # no actions on rows of the old collection
        self.col_state['collection_filtered'] = []
        await run.io_bound(persistence.save_ui_state, {'bulk_selected_collection': new_val})
        self.render_header.refresh()
        await self.load_collection_data()

    def _setup_card_tooltip(self, card: ApiCard, specific_image_id: int = None):
        if not card: return
        target_img = card.card_images[0] if card.card_images else None
        if specific_image_id and card.card_images:
            for img in card.card_images:
                if img.id == specific_image_id:
                    target_img = img
                    break
        if not target_img: return

        img_id = target_img.id
        high_res_url = target_img.image_url
        low_res_url = target_img.image_url_small
        is_local = image_manager.image_exists(img_id, high_res=True)
        initial_src = f"/images/{img_id}_high.jpg" if is_local else (high_res_url or low_res_url)

        with ui.tooltip().classes('bg-transparent shadow-none border-none p-0 overflow-visible z-[9999] max-w-none').props('style="max-width: none" delay=5000') as tooltip:
            if initial_src:
                ui.image(initial_src).classes('w-auto h-[65vh] min-w-[1000px] object-contain rounded-lg shadow-2xl').props('fit=contain')
            if not is_local and high_res_url:
                async def ensure_high():
                    if not image_manager.image_exists(img_id, high_res=True):
                         await image_manager.ensure_image(img_id, high_res_url, high_res=True)
                tooltip.on('show', ensure_high)

    def _iter_selected_card_sets(self, card: ApiCard) -> Iterator[Optional[ApiCardSet]]:
        """Yield one preferred-language printing for each logical card variant."""
        if not card.card_sets:
            yield None
            return

        default_lang = self.state['default_language'].upper()
        grouped_sets: Dict[Tuple[str, str, str, str], ApiCardSet] = {}
        for card_set in card.card_sets:
            prefix, category, number = get_grouping_key_parts(card_set.set_code)
            key = (prefix, category, number, card_set.set_rarity)
            selected = grouped_sets.get(key)
            if selected is None or (
                extract_language_code(selected.set_code) != default_lang
                and extract_language_code(card_set.set_code) == default_lang
            ):
                grouped_sets[key] = card_set

        yield from grouped_sets.values()

    @staticmethod
    def _variant_price(card_set: Optional[ApiCardSet]) -> float:
        if not card_set or not card_set.set_price:
            return 0.0
        try:
            return float(card_set.set_price)
        except (TypeError, ValueError):
            return 0.0

    def _build_library_entry(self, card: ApiCard, card_set: Optional[ApiCardSet]) -> LibraryEntry:
        if card_set is None:
            image_id = card.card_images[0].id if card.card_images else card.id
            image_url = card.card_images[0].image_url_small if card.card_images else None
            return LibraryEntry(
                id=str(card.id),
                api_card=card,
                set_code="N/A",
                set_name="No Set Info",
                rarity="Common",
                image_url=image_url,
                image_id=image_id,
            )

        image_id = card_set.image_id or (card.card_images[0].id if card.card_images else card.id)
        image_url = card.card_images[0].image_url_small if card.card_images else None
        if card_set.image_id and card.card_images:
            for image in card.card_images:
                if image.id == card_set.image_id:
                    image_url = image.image_url_small
                    break

        return LibraryEntry(
            id=f"{card.id}_{card_set.set_code}_{card_set.set_rarity}",
            api_card=card,
            set_code=card_set.set_code,
            set_name=card_set.set_name,
            rarity=card_set.set_rarity,
            image_url=image_url,
            image_id=image_id,
            price=self._variant_price(card_set),
        )

    def _variant_matches_library_filters(self, card: ApiCard, card_set: Optional[ApiCardSet]) -> bool:
        values = self._library_filter_values
        set_code = card_set.set_code if card_set else "N/A"
        set_name = card_set.set_name if card_set else "No Set Info"
        rarity = card_set.set_rarity if card_set else "Common"

        text = values['text']
        if text and not (
            text in card.name.lower()
            or text in card.desc.lower()
            or text in set_code.lower()
            or text in set_name.lower()
        ):
            return False

        code_target = values['set_code_target']
        name_target = values['set_name_target']
        if code_target:
            if code_target not in set_code.lower():
                return False
        elif name_target and name_target not in set_name.lower() and name_target not in set_code.lower():
            return False

        if values['rarity'] and rarity.lower() != values['rarity']:
            return False

        if values['price_active']:
            price = self._variant_price(card_set)
            if not values['price_min'] <= price <= values['price_max']:
                return False

        return True

    def _iter_variant_refs_for_cards(
        self,
        cards: Iterable[ApiCard],
    ) -> Iterator[Tuple[ApiCard, Optional[ApiCardSet]]]:
        for card in cards:
            for card_set in self._iter_selected_card_sets(card):
                if self._variant_matches_library_filters(card, card_set):
                    yield card, card_set

    def _iter_filtered_library_refs(self) -> Iterator[Tuple[ApiCard, Optional[ApiCardSet]]]:
        if self._library_variant_sort_refs is not None:
            yield from self._library_variant_sort_refs
            return
        yield from self._iter_variant_refs_for_cards(self._library_filtered_cards)

    def _refresh_library_page_entries(self) -> None:
        start = (self.state['library_page'] - 1) * self.state['library_page_size']
        end = start + self.state['library_page_size']
        entries = []
        for index, (card, card_set) in enumerate(self._iter_filtered_library_refs()):
            if index < start:
                continue
            if index >= end:
                break
            entries.append(self._build_library_entry(card, card_set))
        self.state['library_filtered'] = entries

    async def load_library_data(self):
        try:
            logger.info("Starting load_library_data")
            lang_code = config_manager.get_language().lower()
            api_cards = await ygo_service.load_card_database(lang_code)
            self.api_card_map = ygo_service.get_card_index(lang_code)
            logger.info(f"Loaded {len(api_cards)} cards into API map")
            self.state['library_cards'] = api_cards
            filter_metadata = await ygo_service.get_filter_metadata(lang_code)
            for key in self.metadata:
                if key in filter_metadata:
                    self.metadata[key][:] = filter_metadata[key]

            for k, v in self.metadata.items():
                self.state[k] = v
                self.col_state[k] = v

            logger.info("Library data loaded, applying filters")
            await self.apply_library_filters()
            if self.library_filter_pane: self.library_filter_pane.update_options()

            logger.info("Calling load_collection_data")
            await self.load_collection_data()
            logger.info("Initialization complete")
        except Exception as e:
            logger.exception("Error in load_library_data")
            ui.notify(f"Error loading data: {e}", type='negative')

    async def refresh_collection_view_from_memory(self):
        if not self.current_collection_obj:
            return

        entries = await run.io_bound(_build_collection_entries, self.current_collection_obj, self.api_card_map)
        self.col_state['collection_cards'] = entries
        await self.apply_collection_filters()
        if self.collection_filter_pane: self.collection_filter_pane.update_options()

    async def apply_library_filters(self):
        source = self.state['library_cards']
        s = self.state
        text = (s['library_search_text'] or '').lower()
        set_name_target = ''
        set_code_target = ''
        if s['filter_set']:
            parts = s['filter_set'].split('|')
            set_name_target = parts[0].strip().lower()
            set_code_target = parts[1].strip().lower() if len(parts) > 1 else ''

        atk_min, atk_max = s['filter_atk_min'], s['filter_atk_max']
        def_min, def_max = s['filter_def_min'], s['filter_def_max']
        price_min, price_max = s['filter_price_min'], s['filter_price_max']
        self._library_filter_values = {
            'text': text,
            'set_name_target': set_name_target,
            'set_code_target': set_code_target,
            'rarity': (s['filter_rarity'] or '').lower(),
            'price_active': price_min > 0 or price_max < 1000,
            'price_min': price_min,
            'price_max': price_max,
        }

        card_types = s['filter_card_type']
        categories = s['filter_monster_category']
        level = int(s['filter_level']) if s['filter_level'] is not None else None
        atk_active = atk_min > 0 or atk_max < 5000
        def_active = def_min > 0 or def_max < 5000
        filtered_cards = []

        for card in source:
            # Search first: it is normally the most selective condition.
            if text and not (
                text in card.name.lower()
                or text in card.desc.lower()
                or any(
                    text in card_set.set_code.lower() or text in card_set.set_name.lower()
                    for card_set in card.card_sets
                )
            ):
                continue
            if card_types and not any(card_type in card.type for card_type in card_types):
                continue
            if s['filter_attr'] and card.attribute != s['filter_attr']:
                continue
            if s['filter_monster_race'] and (
                "Monster" not in card.type or card.race != s['filter_monster_race']
            ):
                continue
            if s['filter_st_race'] and (
                ("Spell" not in card.type and "Trap" not in card.type)
                or card.race != s['filter_st_race']
            ):
                continue
            if s['filter_archetype'] and card.archetype != s['filter_archetype']:
                continue
            if categories and not any(card.matches_category(category) for category in categories):
                continue
            if level is not None and card.level != level:
                continue
            if atk_active and (
                card.atk is None or not atk_min <= int(card.atk) <= atk_max
            ):
                continue
            if def_active and (
                card.def_ is None or not def_min <= int(card.def_) <= def_max
            ):
                continue
            filtered_cards.append(card)

        key = s['library_sort_by']
        reverse = s['library_sort_desc']
        self._library_variant_sort_refs = None
        if key == 'Name':
            filtered_cards.sort(key=lambda card: card.name, reverse=reverse)
        elif key == 'ATK':
            filtered_cards.sort(key=lambda card: card.atk or -1, reverse=reverse)
        elif key == 'DEF':
            filtered_cards.sort(key=lambda card: card.def_ or -1, reverse=reverse)
        elif key == 'Level':
            filtered_cards.sort(key=lambda card: card.level or -1, reverse=reverse)
        elif key == 'Newest':
            filtered_cards.sort(key=lambda card: card.id, reverse=reverse)

        self._library_filtered_cards = filtered_cards
        if key in {'Price', 'Set Code'}:
            refs = list(self._iter_variant_refs_for_cards(filtered_cards))
            if key == 'Price':
                refs.sort(key=lambda ref: self._variant_price(ref[1]), reverse=reverse)
            else:
                refs.sort(key=lambda ref: ref[1].set_code if ref[1] else "N/A", reverse=reverse)
            self._library_variant_sort_refs = refs
            filtered_count = len(refs)
        else:
            filtered_count = sum(1 for _ in self._iter_variant_refs_for_cards(filtered_cards))

        self.state['library_filtered_count'] = filtered_count
        self.state['library_page'] = 1
        self.update_library_pagination()
        self._refresh_library_page_entries()
        self.render_library_content.refresh()

    def update_library_pagination(self):
        count = self.state['library_filtered_count']
        self.state['library_total_pages'] = max(1, (count + self.state['library_page_size'] - 1) // self.state['library_page_size'])

    async def load_collection_data(self):
        # Edits still waiting go to the file they were made in, before anything is replaced.
        if not await self.save_before_load():
            return
        load_id = self.begin_load()
        filename = self.state['selected_collection']
        self.show_collection(None, None)  # no edits while loading, and none if it fails
        col = None
        entries = []
        if filename:
            try:
                col = await run.io_bound(persistence.load_collection, filename)
                entries = await run.io_bound(_build_collection_entries, col, self.api_card_map)
            except Exception as e:
                col, entries = None, []
                logger.error(f"Failed to load collection: {e}")
                if self.load_is_current(load_id):
                    ui.notify(f"Failed to load collection: {error_text(e)}", type='negative')
        if not self.load_is_current(load_id):
            return  # another collection was selected meanwhile; its load shows the page

        self.show_collection(col, filename)
        self.col_state['available_storage'] = ['None'] + (
            sorted(s.name for s in col.storage_definitions) if col else [])
        self.render_header.refresh()
        self.col_state['collection_cards'] = entries
        await self.apply_collection_filters()
        if self.collection_filter_pane: self.collection_filter_pane.update_options()

    async def apply_collection_filters(self, reset_page=True):
        source = self.col_state['collection_cards']
        s = self.col_state
        text = (s['search_text'] or '').lower()
        set_name_target = ''
        set_code_target = ''
        if s['filter_set']:
            parts = s['filter_set'].split('|')
            set_name_target = parts[0].strip().lower()
            set_code_target = parts[1].strip().lower() if len(parts) > 1 else ''

        card_types = s['filter_card_type']
        rarity = (s['filter_rarity'] or '').lower()
        categories = s['filter_monster_category']
        conditions = set(s['filter_condition'] or [])
        storage_locations = set(s['filter_storage'] or [])
        level = int(s['filter_level']) if s['filter_level'] is not None else None
        result = []

        for entry in source:
            card = entry.api_card
            if text and not (
                text in card.name.lower()
                or text in entry.set_code.lower()
                or text in card.desc.lower()
            ):
                continue
            if card_types and not any(card_type in card.type for card_type in card_types):
                continue
            if s['filter_attr'] and card.attribute != s['filter_attr']:
                continue
            if s['filter_monster_race'] and (
                "Monster" not in card.type or card.race != s['filter_monster_race']
            ):
                continue
            if s['filter_st_race'] and (
                ("Spell" not in card.type and "Trap" not in card.type)
                or card.race != s['filter_st_race']
            ):
                continue
            if s['filter_archetype'] and card.archetype != s['filter_archetype']:
                continue
            if set_code_target:
                if set_code_target not in entry.set_code.lower():
                    continue
            elif set_name_target and (
                set_name_target not in entry.set_name.lower()
                and set_name_target not in entry.set_code.lower()
            ):
                continue
            if rarity and entry.rarity.lower() != rarity:
                continue
            if categories and not any(card.matches_category(category) for category in categories):
                continue
            if s['filter_owned_lang'] and entry.language != s['filter_owned_lang']:
                continue
            if conditions and entry.condition not in conditions:
                continue
            if storage_locations and (entry.storage_location or 'None') not in storage_locations:
                continue
            if level is not None and card.level != level:
                continue
            if not _in_range(card.atk, s['filter_atk_min'], s['filter_atk_max'], 5000):
                continue
            if not _in_range(card.def_, s['filter_def_min'], s['filter_def_max'], 5000):
                continue
            if not _in_range(entry.market_price, s['filter_price_min'], s['filter_price_max'], 1000):
                continue
            if not _in_range(entry.quantity, s['filter_ownership_min'], s['filter_ownership_max'], 100):
                continue
            result.append(entry)

        key = s['sort_by']
        reverse = s['sort_desc']
        if key == 'Name': result.sort(key=lambda entry: entry.api_card.name, reverse=reverse)
        elif key == 'ATK': result.sort(key=lambda entry: entry.api_card.atk or -1, reverse=reverse)
        elif key == 'DEF': result.sort(key=lambda entry: entry.api_card.def_ or -1, reverse=reverse)
        elif key == 'Level': result.sort(key=lambda entry: entry.api_card.level or -1, reverse=reverse)
        elif key == 'Set Code': result.sort(key=lambda entry: entry.set_code, reverse=reverse)
        elif key == 'Quantity': result.sort(key=lambda entry: entry.quantity, reverse=reverse)
        elif key == 'Newest': result.sort(key=lambda entry: entry.api_card.id, reverse=reverse)

        self.col_state['collection_filtered'] = result
        if reset_page:
            self.col_state['collection_page'] = 1
        self.update_collection_pagination()
        self.render_collection_content.refresh()

    def update_collection_pagination(self):
        count = len(self.col_state['collection_filtered'])
        self.col_state['collection_total_pages'] = max(1, (count + self.col_state['collection_page_size'] - 1) // self.col_state['collection_page_size'])

    async def _save_from_card_view(self, card, set_code, rarity, language, quantity, condition, first_edition,
                                   image_id, variant_id, mode, storage_location=None, **kwargs):
        if await self._edit_card(
            card, set_code, rarity, image_id,
            lambda col: CollectionEditor.apply_copies(
                col, card, set_code=set_code, rarity=rarity, language=language, quantity=quantity,
                condition=condition, first_edition=first_edition, image_id=image_id, variant_id=variant_id,
                mode=mode, storage_location=storage_location),
            f"Edited {card.name}",
        ):
            ui.notify('Collection updated.', type='positive')
            self.render_header.refresh()

    async def open_single_view_library(self, entry: LibraryEntry):
        await self.single_card_view.open_collectors(
            card=entry.api_card,
            owned_count=0,
            set_code=entry.set_code,
            rarity=entry.rarity,
            set_name=entry.set_name,
            language=self.state['default_language'],
            condition=self.state['default_condition'],
            first_edition=self.state['default_first_ed'],
            image_url=entry.image_url,
            image_id=entry.image_id,
            set_price=entry.price,
            current_collection=self.current_collection_obj,
            save_callback=self._save_from_card_view,
            hide_header_stats=True
        )

    async def open_single_view_collection(self, entry: BulkCollectionEntry):
        await self.single_card_view.open_collectors(
            card=entry.api_card,
            owned_count=entry.quantity,
            set_code=entry.set_code,
            rarity=entry.rarity,
            set_name=entry.set_name,
            language=entry.language,
            condition=entry.condition,
            first_edition=entry.first_edition,
            image_url=entry.image_url,
            image_id=entry.image_id,
            set_price=entry.price,
            current_collection=self.current_collection_obj,
            save_callback=self._save_from_card_view,
            variant_id=entry.variant_id,
            hide_header_stats=False
        )

    def open_new_collection_dialog(self):
        with ui.dialog() as d, ui.card().classes('w-96 bg-gray-900 border border-gray-700'):
            ui.label('Create New Collection').classes('text-h6')

            name_input = ui.input('Collection Name').classes('w-full').props('autofocus')

            async def create():
                name = await self.create_collection(name_input.value)
                if name:
                    d.close()
                    self.state['available_collections'] = persistence.list_collections()
                    await self.on_collection_change(name)

            with ui.row().classes('w-full justify-end q-mt-md'):
                ui.button('Cancel', on_click=lambda: [d.close(), self.render_header.refresh()]).props('flat')
                ui.button('Create', on_click=create).props('color=positive')
        d.open()

    @ui.refreshable
    def render_header(self):
        with ui.row().classes('w-full items-center gap-4 mb-4'):
             page_header('Bulk Add', 'Drag cards to build your collection.').classes('mr-2')

             cols = {c: c.replace('.json', '').replace('.yaml', '') for c in self.state['available_collections']}
             cols['__NEW_COLLECTION__'] = '+ New Collection'

             async def handle_col_change(e):
                 if e.value == '__NEW_COLLECTION__':
                     self.open_new_collection_dialog()
                 else:
                     await self.on_collection_change(e.value)

             ui.select(cols, label='Target Collection', value=self.state['selected_collection'],
                       on_change=handle_col_change).classes('w-48')

             storage_opts = {None: 'None'}
             if self.current_collection_obj:
                 for s in self.current_collection_obj.storage_definitions:
                     storage_opts[s.name] = s.name

             # Validate default_storage against current options to prevent ValueError
             if self.state['default_storage'] not in storage_opts:
                 self.state['default_storage'] = None

             with ui.row().classes('items-center gap-2'):
                 ui.label('DEFAULTS').classes('oy-label mr-2')
                 ui.select(['EN', 'DE', 'FR', 'IT', 'ES', 'PT', 'JP', 'KR'], label='Lang',
                           value=self.state['default_language'],
                           on_change=lambda e: [self.state.update({'default_language': e.value}), persistence.save_ui_state({'bulk_default_lang': e.value})]).props('dense options-dense').classes('w-20')
                 ui.select(CARD_CONDITIONS, label='Cond',
                           value=self.state['default_condition'],
                           on_change=lambda e: [self.state.update({'default_condition': e.value}), persistence.save_ui_state({'bulk_default_cond': e.value})]).props('dense options-dense').classes('w-32')
                 ui.checkbox('1st Ed', value=self.state['default_first_ed'],
                             on_change=lambda e: [self.state.update({'default_first_ed': e.value}), persistence.save_ui_state({'bulk_default_first': e.value})]).props('dense')

                 ui.select(storage_opts, label='Storage',
                           value=self.state['default_storage'],
                           on_change=lambda e: [self.state.update({'default_storage': e.value}), persistence.save_ui_state({'bulk_default_storage': e.value})]).props('dense options-dense').classes('w-32')

             ui.space()

             # Add Structure Deck Button
             ui.button("Add Structure Deck", icon="library_add", on_click=self.structure_deck_dialog.open).props('flat color=accent')

             has_history = False
             if self.state['selected_collection']:
                 last = changelog_manager.get_last_change(self.state['selected_collection'])
                 has_history = last is not None or self.pending_log.has_pending(self.state['selected_collection'])
             btn = ui.button('Undo Last', icon='undo', on_click=self.undo_last_action).props('flat color=white')
             if not has_history:
                 btn.disable()
                 btn.classes('opacity-50')
             else:
                 with btn: ui.tooltip('Undo the last add/remove action')

    @ui.refreshable
    def render_library_content(self):
        items = self.state['library_filtered']

        url_map = {}
        for item in items:
            if item.image_url: url_map[item.image_id] = item.image_url
        if url_map:
            asyncio.create_task(image_manager.download_batch(url_map, concurrency=5))

        if not items:
            ui.label('No cards found.').classes('text-gray-500 italic w-full text-center mt-10')
            return

        with ui.grid(columns='repeat(auto-fill, minmax(110px, 1fr))').classes('w-full gap-2 p-2').props('id="library-list"'):
            for item in items:
                img_src = f"/images/{item.image_id}.jpg" if image_manager.image_exists(item.image_id) else item.image_url

                with ui.card().classes('p-0 cursor-pointer hover:scale-105 transition-transform border border-gray-800 w-full aspect-[2/3] select-none') \
                        .props(f'data-id="{item.id}"') \
                        .on('click', lambda i=item: self.open_single_view_library(i)) \
                        .on('contextmenu.prevent', lambda i=item: self.add_card_to_collection(i, self.state['default_language'], self.state['default_condition'], self.state['default_first_ed'], 1)):

                    with ui.element('div').classes('relative w-full h-full'):
                         ui.image(img_src).classes('w-full h-full object-cover')

                         with ui.column().classes('absolute bottom-0 left-0 w-full bg-black/80 p-0.5 gap-0'):
                             ui.label(item.api_card.name).classes('text-[9px] font-bold text-white leading-none truncate w-full')
                             ui.label(item.set_code).classes('text-[10px] font-mono font-bold text-yellow-500 leading-none truncate')
                             ui.label(item.rarity).classes('text-[8px] text-gray-300 leading-none truncate')

                    self._setup_card_tooltip(item.api_card, specific_image_id=item.image_id)

        # putMode = true to allow dropping from collection (to remove)
        ui.run_javascript('initSortable("library-list", "shared", "clone", true)')

    @ui.refreshable
    def render_collection_content(self):
        start = (self.col_state['collection_page'] - 1) * self.col_state['collection_page_size']
        end = min(start + self.col_state['collection_page_size'], len(self.col_state['collection_filtered']))
        items = self.col_state['collection_filtered'][start:end]

        url_map = {}
        for item in items:
            if item.image_url: url_map[item.image_id] = item.image_url
        if url_map:
            asyncio.create_task(image_manager.download_batch(url_map, concurrency=5))

        if not items:
            ui.label('Collection is empty or no matches.').classes('text-gray-500 italic w-full text-center mt-10')
            return

        with ui.grid(columns='repeat(auto-fill, minmax(110px, 1fr))').classes('w-full gap-2 p-2').props('id="collection-list"'):
            for item in items:
                img_src = f"/images/{item.image_id}.jpg" if image_manager.image_exists(item.image_id) else item.image_url

                cond_short = CONDITION_ABBREVIATIONS.get(item.condition, item.condition[:2].upper())

                with ui.card().classes('p-0 cursor-pointer hover:scale-105 transition-transform border border-accent w-full aspect-[2/3] select-none') \
                        .props(f'data-id="{item.id}"') \
                        .on('click', lambda i=item: self.open_single_view_collection(i)) \
                        .on('contextmenu.prevent', lambda i=item: self.reduce_collection_card_qty(i)):

                    with ui.element('div').classes('relative w-full h-full'):
                         ui.image(img_src).classes('w-full h-full object-cover')

                         lang_code = item.language.strip().upper()
                         country_code = LANGUAGE_COUNTRY_MAP.get(lang_code)
                         if country_code:
                             ui.element('img').props(f'src="https://flagcdn.com/h24/{country_code}.png" alt="{lang_code}"').classes('absolute top-[1px] left-[1px] h-4 w-6 shadow-black drop-shadow-md rounded bg-black/30')
                         else:
                             ui.label(lang_code).classes('absolute top-[1px] left-[1px] text-xs font-bold shadow-black drop-shadow-md bg-black/30 rounded px-1')

                         ui.label(f"{item.quantity}").classes('absolute top-1 right-1 bg-accent text-dark font-bold px-2 rounded-full text-xs shadow-md')

                         with ui.column().classes('absolute bottom-0 left-0 bg-black/80 text-white text-[9px] px-1 gap-0 w-full'):
                             ui.label(item.api_card.name).classes('text-[9px] font-bold text-white leading-none truncate w-full')
                             with ui.row().classes('w-full justify-between items-center'):
                                 with ui.row().classes('gap-1'):
                                     ui.label(cond_short).classes('font-bold text-yellow-500')
                                     if item.first_edition:
                                         ui.label('1st').classes('font-bold text-orange-400')
                                 ui.label(item.set_code).classes('font-mono')
                             with ui.row().classes('w-full justify-between items-center gap-1'):
                                 ui.label(item.rarity).classes('text-[8px] text-gray-300 truncate flex-shrink')
                                 ui.label(item.storage_location or "None").classes('text-[8px] text-gray-400 font-mono truncate flex-shrink text-right')

                    self._setup_card_tooltip(item.api_card, specific_image_id=item.image_id)

        ui.run_javascript('initSortable("collection-list", "shared", true, true)')

    def build_ui(self):
        ui.add_head_html('<script src="https://cdnjs.cloudflare.com/ajax/libs/Sortable/1.15.0/Sortable.min.js"></script>')
        ui.add_head_html('<style>.sortable-ghost-custom { opacity: 0.5; }</style>')
        ui.add_body_html('''
            <script>
            window.initSortable = function(elementId, groupName, pullMode, putMode) {
                var el = document.getElementById(elementId);
                if (!el) return;
                if (el._sortable) el._sortable.destroy();

                el._sortable = new Sortable(el, {
                    group: { name: groupName, pull: pullMode, put: putMode },
                    animation: 150,
                    sort: true,
                    ghostClass: 'sortable-ghost-custom',
                    forceFallback: true,
                    fallbackTolerance: 3,
                    onClone: function (evt) { evt.clone.removeAttribute('id'); },
                    onEnd: function (evt) {
                        // Fix for context menu not working after drag (restore original element with events to source)
                        if (pullMode === 'clone' && evt.item && evt.clone) {
                            if (evt.to !== evt.from && evt.clone.parentNode === evt.from) {
                                evt.from.replaceChild(evt.item, evt.clone);
                            }
                        }
                    },
                    onAdd: function (evt) {
                         var itemEl = evt.item;
                         var fromId = evt.from.id;
                         var toId = evt.to.id;
                         var dataId = itemEl.getAttribute('data-id');

                         var container = document.getElementById('bulk-add-container');
                         if (container) {
                             container.dispatchEvent(new CustomEvent('card_drop', {
                                 detail: {
                                     data_id: dataId,
                                     from_id: fromId,
                                     to_id: toId
                                 },
                                 bubbles: true
                             }));
                         }
                         // For drops into library (from collection) or collection (from library), we remove the element visually
                         // so it doesn't stay as a "ghost" with incorrect events/state while the backend processes.
                         if (toId === 'library-list' || toId === 'collection-list') {
                             itemEl.remove();
                         }
                    }
                });
            }
            </script>
        ''')

        self.library_filter_dialog = ui.dialog().props('position=right')
        with self.library_filter_dialog, ui.card().classes('h-full w-96 bg-gray-900 border-l border-gray-700 p-0 flex flex-col'):
             with ui.scroll_area().classes('flex-grow w-full'):
                 self.library_filter_pane = FilterPane(self.state, self.apply_library_filters, self.reset_library_filters,
                                                      show_owned_filters=False)
                 self.library_filter_pane.build()

        self.collection_filter_dialog = ui.dialog().props('position=right')
        with self.collection_filter_dialog, ui.card().classes('h-full w-96 bg-gray-900 border-l border-gray-700 p-0 flex flex-col'):
             with ui.scroll_area().classes('flex-grow w-full'):
                 self.collection_filter_pane = FilterPane(self.col_state, self.apply_collection_filters, self.reset_collection_filters)
                 self.collection_filter_pane.build()

        self.warning_dialog = ui.dialog()
        self.render_header()

        with ui.row().classes(BULK_ADD_PANES_CLASSES).props('id="bulk-add-container"').on('card_drop', self.handle_drop):
            # Left: Library
            with ui.column().classes(BULK_ADD_PANE_CLASSES):
                # Header
                with ui.row().classes(BULK_ADD_PANE_HEADER_CLASSES):
                    ui.label('Library').classes('oy-display text-base font-semibold text-white px-2')
                    with ui.row().classes(BULK_ADD_PANE_TOOLS_CLASSES):
                        ui.button("Add All", on_click=self.on_add_all_click).props('flat dense color=positive size=sm')

                        ui.separator().props('vertical')

                        ui.input(placeholder='Search...',
                                 on_change=lambda e: self.apply_library_filters()) \
                            .bind_value(self.state, 'library_search_text') \
                            .props('dense borderless dark debounce=300') \
                            .classes(BULK_ADD_SEARCH_CLASSES)

                        ui.separator().props('vertical')

                        # Pagination
                        async def change_page(delta):
                             new_p = max(1, min(self.state['library_total_pages'], self.state['library_page'] + delta))
                             if new_p != self.state['library_page']:
                                 self.state['library_page'] = new_p
                                 self._refresh_library_page_entries()
                                 self.render_library_content.refresh()
                        ui.button(icon='chevron_left', on_click=lambda: change_page(-1)).props('flat dense color=white size=sm')
                        ui.label().bind_text_from(self.state, 'library_page', lambda p: f"{p}/{self.state['library_total_pages']}").classes('text-xs font-mono')
                        ui.button(icon='chevron_right', on_click=lambda: change_page(1)).props('flat dense color=white size=sm')

                        ui.separator().props('vertical')

                        # Sort
                        lib_sort_opts = ['Name', 'ATK', 'DEF', 'Level', 'Set Code', 'Price', 'Newest']
                        async def on_lib_sort(e):
                            self.state['library_sort_by'] = e.value
                            persistence.save_ui_state({'bulk_library_sort_by': e.value})
                            await self.apply_library_filters()
                        ui.select(lib_sort_opts, value=self.state['library_sort_by'], on_change=on_lib_sort).props('dense options-dense borderless').classes('w-20 text-xs')

                        async def toggle_sort():
                            self.state['library_sort_desc'] = not self.state['library_sort_desc']
                            persistence.save_ui_state({'bulk_library_sort_desc': self.state['library_sort_desc']})
                            await self.apply_library_filters()
                        ui.button(on_click=toggle_sort).props('flat dense color=white size=sm').bind_icon_from(self.state, 'library_sort_desc', lambda d: 'arrow_downward' if d else 'arrow_upward')

                        ui.button(icon='filter_list', on_click=self.library_filter_dialog.open).props('flat dense color=white size=sm')

                with ui.column().classes('w-full flex-grow relative bg-black/20 overflow-hidden'):
                    with ui.scroll_area().classes('w-full h-full'):
                         self.render_library_content()

            # Right: Collection
            with ui.column().classes(BULK_ADD_PANE_CLASSES):
                # Header
                with ui.row().classes(BULK_ADD_PANE_HEADER_CLASSES):
                    ui.label('Collection').classes('oy-display text-base font-semibold text-white px-2')
                    with ui.row().classes(BULK_ADD_PANE_TOOLS_CLASSES):
                        # Update Controls
                        with ui.row().classes('gap-1 items-center bg-gray-800 rounded px-1 border border-gray-700'):
                            ui.button("Update", on_click=self.on_update_all_click).props('flat dense color=warning size=sm')
                            ui.checkbox('Lang', value=self.state['update_apply_lang'],
                                        on_change=lambda e: [self.state.update({'update_apply_lang': e.value}), persistence.save_ui_state({'bulk_update_apply_lang': e.value})]).props('dense size=xs').classes('text-[10px]')
                            ui.checkbox('Cond', value=self.state['update_apply_cond'],
                                        on_change=lambda e: [self.state.update({'update_apply_cond': e.value}), persistence.save_ui_state({'bulk_update_apply_cond': e.value})]).props('dense size=xs').classes('text-[10px]')
                            ui.checkbox('1st', value=self.state['update_apply_first'],
                                        on_change=lambda e: [self.state.update({'update_apply_first': e.value}), persistence.save_ui_state({'bulk_update_apply_first': e.value})]).props('dense size=xs').classes('text-[10px]')
                            ui.checkbox('Storage', value=self.state['update_apply_storage'],
                                        on_change=lambda e: [self.state.update({'update_apply_storage': e.value}), persistence.save_ui_state({'bulk_update_apply_storage': e.value})]).props('dense size=xs').classes('text-[10px]')

                        ui.button("Remove All", on_click=self.on_remove_all_click).props('flat dense color=negative size=sm')

                        ui.separator().props('vertical')

                        ui.input(placeholder='Search...',
                                 on_change=lambda e: self.apply_collection_filters()) \
                            .bind_value(self.col_state, 'search_text') \
                            .props('dense borderless dark debounce=300') \
                            .classes(BULK_ADD_SEARCH_CLASSES)

                        ui.separator().props('vertical')

                        # Pagination
                        async def change_col_page(delta):
                             new_p = max(1, min(self.col_state['collection_total_pages'], self.col_state['collection_page'] + delta))
                             if new_p != self.col_state['collection_page']:
                                 self.col_state['collection_page'] = new_p
                                 self.render_collection_content.refresh()
                        ui.button(icon='chevron_left', on_click=lambda: change_col_page(-1)).props('flat dense color=white size=sm')
                        ui.label().bind_text_from(self.col_state, 'collection_page', lambda p: f"{p}/{self.col_state['collection_total_pages']}").classes('text-xs font-mono')
                        ui.button(icon='chevron_right', on_click=lambda: change_col_page(1)).props('flat dense color=white size=sm')

                        ui.separator().props('vertical')

                        # Sort
                        col_sort_opts = ['Name', 'ATK', 'DEF', 'Level', 'Set Code', 'Quantity', 'Newest']
                        async def on_col_sort(e):
                            self.col_state['sort_by'] = e.value
                            persistence.save_ui_state({'bulk_collection_sort_by': e.value})
                            await self.apply_collection_filters()
                        ui.select(col_sort_opts, value=self.col_state['sort_by'], on_change=on_col_sort).props('dense options-dense borderless').classes('w-20 text-xs')

                        async def toggle_col_sort():
                            self.col_state['sort_desc'] = not self.col_state['sort_desc']
                            persistence.save_ui_state({'bulk_collection_sort_desc': self.col_state['sort_desc']})
                            await self.apply_collection_filters()
                        ui.button(on_click=toggle_col_sort).props('flat dense color=white size=sm').bind_icon_from(self.col_state, 'sort_desc', lambda d: 'arrow_downward' if d else 'arrow_upward')

                        ui.button(icon='filter_list', on_click=self.collection_filter_dialog.open).props('flat dense color=white size=sm')

                with ui.column().classes('w-full flex-grow relative bg-black/20 overflow-hidden'):
                     with ui.scroll_area().classes('w-full h-full'):
                        self.render_collection_content()

        ui.timer(0.1, self.load_library_data, once=True)

def bulk_add_page():
    page = BulkAddPage()
    page.build_ui()
