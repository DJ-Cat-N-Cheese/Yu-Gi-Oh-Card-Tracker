from nicegui import ui, run
from src.core.audit import audited
from src.services.storage import (
    storage_service,
    parse_binder_position,
    format_binder_position,
    position_sort_key,
)
from src.services.search_service import SearchService, search_service
from src.services.ygo_api import ygo_service, ApiCard
from src.services.image_manager import image_manager
from src.services.collection_editor import CollectionEditor
from src.core.persistence import persistence
from src.ui.save_conflict import save_collection_from_ui, undo_collection_from_ui, error_text
from src.services.undo_service import revert_quantity
from src.core.save_merge import SaveConflictError
from src.services.pending_changelog import PendingChangelog
from src.core.changelog_manager import changelog_manager
from src.core.config import config_manager
from src.ui.components.filter_pane import FilterPane
from src.ui.components.single_card_view import SingleCardView
from src.ui.theme import page_header, TILE_GRID_COLUMNS
from src.ui.collection import CARD_GRID_COLUMNS
from src.core.utils import LANGUAGE_COUNTRY_MAP
from dataclasses import dataclass
from typing import List, Optional, Dict, Callable
import logging
import asyncio

logger = logging.getLogger(__name__)

@dataclass
class StorageRow:
    api_card: ApiCard
    set_code: str
    set_name: str
    rarity: str
    image_url: str
    quantity: int
    language: str
    condition: str
    first_edition: bool
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    storage_location: Optional[str] = None
    storage_position: Optional[str] = None

class StorageDialog:
    def __init__(self, on_save: Callable):
        self.on_save = on_save
        self.dialog = ui.dialog()
        self.sets_info = []
        self.set_options = {} # code -> name

        self.current_data = {} # For edit mode
        self.uploaded_image_path = None

        self._build_ui()

    async def load_sets(self):
        try:
            all_sets = await ygo_service.get_all_sets_info()
            # Filter out promo cards
            self.sets_info = [
                s for s in all_sets
                if "promo card" not in s['name'].lower() and "promocard" not in s['name'].lower() and "promotional card" not in s['name'].lower() and "prize card" not in s['name'].lower()
            ]
            self.set_options = {s['code']: f"{s['code']} - {s['name']}" for s in self.sets_info}
            # Update select if it exists
            if self.set_select:
                self.set_select.set_options(self.set_options)
        except Exception as e:
            logger.error(f"Error loading sets for storage dialog: {e}")

    def _build_ui(self):
        with self.dialog, ui.card().classes('w-[500px]'):
            self.title_label = ui.label('New Storage').classes('text-h6')

            with ui.column().classes('w-full gap-2'):
                # Name
                self.name_input = ui.input('Name').classes('w-full').props('autofocus')

                # Type
                type_opts = ['Box', 'Binder', 'Sealed Product']
                self.type_select = ui.select(type_opts, label='Type', value='Box').classes('w-full')

                # Set Selection Container
                self.set_select_container = ui.column().classes('w-full')

                def on_type_change(e):
                    val = e.value if hasattr(e, 'value') else e
                    if isinstance(val, dict) and 'value' in val:
                        val = val['value']
                    self.set_select_container.set_visibility(val == 'Sealed Product')

                self.type_select.on_value_change(on_type_change)

                with self.set_select_container:
                     async def on_set_change(e):
                         if not e.value: return
                         set_code = e.value

                         try:
                             # Auto-fill name if empty or default
                             current_name = self.name_input.value
                             if not current_name or current_name.endswith('Box'):
                                 set_name_full = self.set_options.get(set_code, '')
                                 if ' - ' in set_name_full:
                                    set_name = set_name_full.split(' - ')[-1]
                                    self.name_input.value = f"{set_name} Box"

                             # Preview Image
                             if self.sets_info and self.image_preview:
                                 s_info = next((s for s in self.sets_info if s['code'] == set_code), None)
                                 if s_info and s_info.get('image'):
                                      url = s_info.get('image')
                                      path = await ygo_service.download_set_image(set_code, url)
                                      if path:
                                           safe_code = "".join(c for c in set_code if c.isalnum() or c in ('-', '_')).strip()
                                           self.image_preview.set_source(f"/sets/{safe_code}.jpg")
                         except Exception as ex:
                             logger.error(f"Error handling set change: {ex}")
                             ui.notify(f"Error loading set info: {ex}", type='warning')

                     # Filter Input
                     def filter_sets(e):
                         val = e.value
                         if not val:
                             self.set_select.options = self.set_options
                         else:
                             self.set_select.options = {k: v for k, v in self.set_options.items() if val.lower() in v.lower()}
                         self.set_select.update()

                     self.filter_input = ui.input(placeholder='Filter Product...').classes('w-full') \
                         .props('debounce=300 clearable').on('update:model-value', filter_sets)

                     self.set_select = ui.select(self.set_options, label='Select Product', on_change=on_set_change) \
                        .classes('w-full').props('clearable behavior="menu"')

                self.set_select_container.set_visibility(False)

                # Description
                self.desc_input = ui.textarea('Description').classes('w-full').props('rows=2')

                # Optional Layout Configuration (Q1 approved: optional per storage, default off)
                ui.separator()
                ui.label('Optional Physical Layout').classes('text-sm font-semibold text-gray-300')
                layout_opts = {
                    'none': 'None (Simple list/grid)',
                    'binder': 'Binder Grid (Pages × Rows × Cols)',
                    'box': 'Bulk Box (Named Dividers)',
                }
                self.layout_select = ui.select(layout_opts, label='Layout Type', value='none').classes('w-full')

                self.binder_layout_container = ui.row().classes('w-full gap-2')
                with self.binder_layout_container:
                    self.pages_input = ui.number('Pages', value=20, min=1, max=200, step=1).classes('flex-1')
                    self.rows_input = ui.number('Rows', value=3, min=1, max=8, step=1).classes('flex-1')
                    self.cols_input = ui.number('Cols', value=3, min=1, max=8, step=1).classes('flex-1')

                self.box_layout_container = ui.column().classes('w-full')
                with self.box_layout_container:
                    self.dividers_input = ui.input(
                        'Dividers (comma-separated)',
                        placeholder='e.g. Handtraps, Staples, Monsters, Spells'
                    ).classes('w-full')

                def _update_layout_visibility(layout_val):
                    if isinstance(layout_val, dict) and 'value' in layout_val:
                        layout_val = layout_val['value']
                    self.binder_layout_container.set_visibility(layout_val == 'binder')
                    self.box_layout_container.set_visibility(layout_val == 'box')

                self.layout_select.on_value_change(lambda e: _update_layout_visibility(e.value if hasattr(e, 'value') else e))
                _update_layout_visibility('none')

                # Image Upload
                ui.label('Image').classes('text-sm text-gray-500')

                async def handle_upload(e):
                    # e is UploadEventArguments
                    # e.file is FileUpload (Small or Large)
                    # e.file.name is filename
                    path = await storage_service.save_uploaded_image(e.file, e.file.name)
                    if path:
                        self.uploaded_image_path = path
                        self.image_preview.set_source(f"/storage/{path}")
                        ui.notify('Image uploaded', type='positive')

                self.upload_element = ui.upload(on_upload=handle_upload, auto_upload=True).props('accept=".jpg, .jpeg, .png" flat dense').classes('w-full')

                # Preview
                self.image_preview = ui.image().classes('w-full h-40 object-contain bg-black rounded')

            with ui.row().classes('w-full justify-end q-mt-md gap-4'):
                ui.button('Cancel', on_click=self.dialog.close).props('flat')
                ui.button('Save', on_click=self.save).props('color=secondary')

    def open(self, existing_data: Optional[Dict] = None):
        self.current_data = existing_data or {}
        self.uploaded_image_path = self.current_data.get('image_path')

        if not self.sets_info:
            asyncio.create_task(self.load_sets())

        # Update UI Elements
        is_edit = bool(existing_data)
        self.title_label.text = "Edit Storage" if is_edit else "New Storage"

        self.name_input.value = self.current_data.get('name', '')
        self.type_select.value = self.current_data.get('type', 'Box')
        self.desc_input.value = self.current_data.get('description', '')
        self.set_select.value = self.current_data.get('set_code')

        layout_type = self.current_data.get('layout_type') or 'none'
        self.layout_select.value = layout_type
        self.pages_input.value = self.current_data.get('pages') or 20
        self.rows_input.value = self.current_data.get('rows') or 3
        self.cols_input.value = self.current_data.get('cols') or 3
        self.dividers_input.value = ', '.join(self.current_data.get('dividers') or [])
        self.binder_layout_container.set_visibility(layout_type == 'binder')
        self.box_layout_container.set_visibility(layout_type == 'box')

        # Visibility
        self.set_select_container.set_visibility(self.type_select.value == 'Sealed Product')

        # Image
        if self.uploaded_image_path:
            self.image_preview.set_source(f"/storage/{self.uploaded_image_path}")
        elif self.current_data.get('set_code'):
             safe_code = "".join(c for c in self.current_data.get('set_code') if c.isalnum() or c in ('-', '_')).strip()
             self.image_preview.set_source(f"/sets/{safe_code}.jpg")
        else:
            self.image_preview.set_source(None)

        self.dialog.open()

    async def save(self):
        name = self.name_input.value.strip()
        if not name:
            ui.notify('Name is required', type='warning')
            return

        # Check uniqueness handled by storage page callback context

        type_val = self.type_select.value
        set_code = self.set_select.value if type_val == 'Sealed Product' else None
        desc = self.desc_input.value
        layout_type = self.layout_select.value or 'none'
        pages = int(self.pages_input.value) if layout_type == 'binder' and self.pages_input.value else None
        rows = int(self.rows_input.value) if layout_type == 'binder' and self.rows_input.value else None
        cols = int(self.cols_input.value) if layout_type == 'binder' and self.cols_input.value else None
        raw_divs = self.dividers_input.value or ''
        dividers = [d.strip() for d in raw_divs.split(',') if d.strip()] if layout_type == 'box' else []

        data = {
            'name': name,
            'type': type_val,
            'description': desc,
            'set_code': set_code,
            'image_path': self.uploaded_image_path,
            'layout_type': layout_type,
            'pages': pages,
            'rows': rows,
            'cols': cols,
            'dividers': dividers,
        }

        await self.on_save(self.current_data.get('name'), data)
        self.dialog.close()


class StoragePage:
    def __init__(
        self,
        initial_location: Optional[str] = None,
        initial_position: Optional[str] = None,
        initial_collection: Optional[str] = None,
    ):
        # Load persisted UI state
        saved_state = persistence.load_ui_state()

        self._initial_location = initial_location
        self._initial_position = initial_position

        self.state = {
            'view': 'gallery', # gallery, detail
            'current_storage': None, # Storage dict
            'storages': [],
            'detail_view_mode': 'grid', # grid or binder
            'binder_page': 1,
            'highlighted_position': initial_position,
            'selected_divider': None, # None = All, '__UNASSIGNED__' = no divider, else divider label

            'rows': [],
            'filtered_rows': [],
            'in_storage_only': True,
            # 'add_mode': True, # Deprecated

            'current_collection': None,
            'selected_collection_file': None,

            'search_text': '',
            'page': 1,
            'page_size': 48,
            'total_pages': 1,

            'filter_set': '',
            'filter_rarity': '',
            'filter_attr': '',
            'filter_card_type': [],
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
            'filter_owned_only': True,
            'sort_by': 'Name',
            'sort_desc': False,

            'storage_detail_sort_by': saved_state.get('storage_detail_sort_by', 'Name'),
            'storage_detail_sort_desc': saved_state.get('storage_detail_sort_desc', False),

            'storage_sort_by': saved_state.get('storage_sort_by', 'Name'),
            'storage_sort_desc': saved_state.get('storage_sort_desc', False),
            'storage_counts': {},

            'available_sets': [],
            'available_monster_races': [],
            'available_st_races': [],
            'available_archetypes': [],
            'available_card_types': ['Monster', 'Spell', 'Trap', 'Skill'],
            'max_owned_quantity': 100,
        }

        files = persistence.list_collections()
        saved_file = saved_state.get('storage_selected_file')

        if initial_collection and initial_collection in files:
            self.state['selected_collection_file'] = initial_collection
        elif saved_file and saved_file in files:
            self.state['selected_collection_file'] = saved_file
        elif files:
            self.state['selected_collection_file'] = files[0]

        self.single_card_view = SingleCardView()
        self.filter_pane = None
        self.filter_dialog = None

        self.storage_dialog = StorageDialog(self.on_storage_save)
        self.save_lock = asyncio.Lock()
        self.save_task = None
        # Undo entries are written only after the change is saved (#600).
        self.pending_log = PendingChangelog(changelog_manager)

    async def load_data(self):
        if self.state['selected_collection_file']:
            try:
                self.state['current_collection'] = await run.io_bound(persistence.load_collection, self.state['selected_collection_file'])
                # Load Storages from Collection
                self.state['storages'] = storage_service.get_all_storage(self.state['current_collection'])
            except Exception as e:
                logger.error(f"Error loading collection: {e}")
                ui.notify(f"Error loading collection: {e}", type='negative')
                self.state['storages'] = []
        else:
            self.state['storages'] = []

        # Calculate storage counts
        counts = {}
        if self.state['current_collection']:
            for card in self.state['current_collection'].cards:
                for variant in card.variants:
                    for entry in variant.entries:
                        if entry.storage_location:
                            counts[entry.storage_location] = counts.get(entry.storage_location, 0) + entry.quantity
        self.state['storage_counts'] = counts

        self.sort_storages()

        # Handle deep-link navigation from clickable storage chips (e.g. /storage?location=...&position=...)
        if self._initial_location:
            target_loc = self._initial_location
            target_pos = self._initial_position
            self._initial_location = None
            matched = storage_service.get_storage(self.state['current_collection'], target_loc)
            if matched:
                await self.open_storage(matched, focus_position=target_pos)
                return

        if self.state['view'] == 'gallery':
            self.render_content.refresh()
        elif self.state['view'] == 'detail':
            # Refresh storage object
            if self.state['current_storage']:
                updated = storage_service.get_storage(self.state['current_collection'], self.state['current_storage']['name'])
                if updated:
                    self.state['current_storage'] = updated
                else:
                    # Storage might have been deleted or we switched collection
                    self.state['view'] = 'gallery'
                    self.state['current_storage'] = None

            await self.load_detail_rows()
            self.render_content.refresh()

    async def _perform_save(self):
        """Internal method to perform the save with locking."""
        if self.state['current_collection'] and self.state['selected_collection_file']:
            async with self.save_lock:
                await save_collection_from_ui(self.state['current_collection'], self.state['selected_collection_file'],
                                              self.pending_log)
                logger.info(f"Saved collection {self.state['selected_collection_file']}")

    def schedule_save(self):
        """Debounced save: schedules a save in the future, cancelling any pending one."""
        if self.save_task:
            self.save_task.cancel()

        try:
            client = ui.context.client
        except RuntimeError:
            client = None

        async def delayed_save():
            try:
                await asyncio.sleep(2.0)
                if client is not None:  # keep the page so a conflict dialog can be shown
                    with client:
                        await self._perform_save()
                else:
                    await self._perform_save()
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.error(f"Error in debounced save: {e}")
                ui.notify(f"Auto-save failed: {error_text(e)}", type='negative')
            finally:
                self.save_task = None

        self.save_task = asyncio.create_task(delayed_save())

    async def save_immediately(self):
        """Cancels any pending debounced save and saves immediately."""
        if self.save_task:
            self.save_task.cancel()
            self.save_task = None
        await self._perform_save()

    async def on_storage_save(self, original_name, data):
        col = self.state['current_collection']
        if not col:
            ui.notify('No collection selected', type='negative')
            return

        if original_name:
            # Update
            success = storage_service.update_storage(
                col,
                original_name,
                data['name'],
                data['type'],
                data['description'],
                data['image_path'],
                data['set_code'],
                layout_type=data.get('layout_type', 'none'),
                pages=data.get('pages'),
                rows=data.get('rows'),
                cols=data.get('cols'),
                dividers=data.get('dividers'),
            )
            if success:
                # Handle Rename: Update internal card references
                modified = False
                if original_name != data['name']:
                    logger.info(f"Storage renamed from {original_name} to {data['name']}. Updating collection entries...")
                    modified = CollectionEditor.rename_storage_location(col, original_name, data['name'])

                # Save Collection (asks on a conflicting change made elsewhere, #585)
                await self.save_immediately()
                ui.notify('Storage updated', type='positive')
                if modified:
                    ui.notify("Updated card references for rename.", type='positive')

                # Update current_storage reference
                if self.state['current_storage'] and self.state['current_storage']['name'] == original_name:
                    self.state['current_storage'] = storage_service.get_storage(col, data['name'])
        else:
            # Create
            success = storage_service.add_storage(
                col,
                data['name'],
                data['type'],
                data['description'],
                data['image_path'],
                data['set_code'],
                layout_type=data.get('layout_type', 'none'),
                pages=data.get('pages'),
                rows=data.get('rows'),
                cols=data.get('cols'),
                dividers=data.get('dividers'),
            )
            if success:
                await self.save_immediately()
                ui.notify('Storage created', type='positive')

        if not success:
            ui.notify('Operation failed (Name collision?)', type='negative')

        await self.load_data()

    async def load_detail_rows(self, reset_page: bool = True):
        if not self.state['current_collection']: return

        target_loc = self.state['current_storage']['name'] if self.state['current_storage'] else None
        rows = []

        lang = config_manager.get_language()
        await ygo_service.load_card_database(lang)

        api_card_map = {c.id: c for c in ygo_service._cards_cache.get(lang, [])}

        sets = set()
        m_races = set()
        st_races = set()
        archetypes = set()

        for c_card in self.state['current_collection'].cards:
            api_card = api_card_map.get(c_card.card_id)
            if not api_card: continue

            if api_card.archetype: archetypes.add(api_card.archetype)
            if "Monster" in api_card.type: m_races.add(api_card.race)
            elif "Spell" in api_card.type or "Trap" in api_card.type:
                 if api_card.race: st_races.add(api_card.race)

            for v in c_card.variants:
                set_name = "Unknown"
                if api_card.card_sets:
                    for s in api_card.card_sets:
                         if s.set_code == v.set_code:
                             set_name = s.set_name
                             sets.add(f"{s.set_name} | {s.set_code.split('-')[0]}")
                             break

                for e in v.entries:
                    qty = e.quantity
                    if qty <= 0: continue

                    if self.state['in_storage_only']:
                        # Showing items IN the current box
                        if e.storage_location != target_loc: continue
                    else:
                        # Showing items NOT in ANY box (Unassigned) to add to current box
                        if e.storage_location is not None: continue

                    img_url = api_card.card_images[0].image_url_small if api_card.card_images else None
                    if v.image_id:
                        for img in api_card.card_images:
                            if img.id == v.image_id:
                                img_url = img.image_url_small
                                break

                    rows.append(StorageRow(
                        api_card=api_card,
                        set_code=v.set_code,
                        set_name=set_name,
                        rarity=v.rarity,
                        image_url=img_url,
                        quantity=qty,
                        language=e.language,
                        condition=e.condition,
                        first_edition=e.first_edition,
                        image_id=v.image_id,
                        variant_id=v.variant_id,
                        storage_location=e.storage_location,
                        storage_position=e.storage_position
                    ))

        self.state['available_sets'] = sorted([s for s in sets if s])
        self.state['available_monster_races'] = sorted([r for r in m_races if r])

        # Ensure standard Spell/Trap types are always available
        standard_st_races = {"Normal", "Continuous", "Equip", "Field", "Quick-Play", "Ritual", "Counter"}
        self.state['available_st_races'] = sorted([r for r in st_races.union(standard_st_races) if r])

        self.state['available_archetypes'] = sorted([a for a in archetypes if a])

        if self.filter_pane: self.filter_pane.update_options()

        self.state['rows'] = rows

        # Download flags
        unique_langs = set(row.language for row in rows if row.language)
        unique_codes = set()
        for lang in unique_langs:
             code = LANGUAGE_COUNTRY_MAP.get(lang.strip().upper())
             if code: unique_codes.add(code)

        if unique_codes:
             tasks = [image_manager.ensure_flag_image(code) for code in unique_codes]
             await asyncio.gather(*tasks)

        await self.apply_filters(reset_page=reset_page)

    async def apply_filters(self, reset_page: bool = True):
        res = list(self.state['rows'])

        # Box divider filter (when viewing a box layout in storage)
        selected_div = self.state.get('selected_divider')
        if selected_div and self.state.get('in_storage_only'):
            if selected_div == '__UNASSIGNED__':
                res = [r for r in res if not r.storage_position]
            else:
                target_norm = selected_div.strip().lower()
                prefixed_norm = f"div: {target_norm}"
                res = [
                    r for r in res
                    if r.storage_position and r.storage_position.strip().lower() in (target_norm, prefixed_norm)
                ]

        txt = (self.state['search_text'] or '').strip()
        search_scores: Dict[int, float] = {}
        if txt:
            lang_code = (config_manager.get_language() or 'en').lower()
            search_service.sync_from_ygo_service(ygo_service, primary_language=lang_code)
            row_ids = {r.api_card.id for r in res}
            if row_ids and row_ids.issubset(search_service._cards_by_id.keys()):
                active_search = search_service
            else:
                active_search = SearchService()
                unique_cards = list({r.api_card.id: r.api_card for r in res}.values())
                active_search.build_index(unique_cards, primary_language=lang_code)

            search_scores = active_search.search_card_scores(
                txt,
                collection=self.state.get('current_collection'),
                include_description=True,
                primary_language=lang_code,
            )
            txt_lower = txt.lower()
            res = [
                r for r in res
                if r.api_card.id in search_scores
                or txt_lower in (r.set_code or '').lower()
                or txt_lower in (r.storage_position or '').lower()
            ]

        if self.state['filter_rarity']:
             res = [r for r in res if r.rarity.lower() == self.state['filter_rarity'].lower()]

        if self.state['filter_attr']:
             res = [r for r in res if r.api_card.attribute == self.state['filter_attr']]

        if self.state['filter_card_type']:
             ctypes = self.state['filter_card_type']
             if isinstance(ctypes, str): ctypes = [ctypes]
             res = [r for r in res if any(t in r.api_card.type for t in ctypes)]

        # Set
        if self.state['filter_set']:
            target = self.state['filter_set']
            res = [r for r in res if f"{r.set_name} | {r.set_code.split('-')[0]}" == target]

        # Monster Type (Race)
        if self.state['filter_monster_race']:
            res = [r for r in res if r.api_card.race == self.state['filter_monster_race']]

        # Spell/Trap Type (Race)
        if self.state['filter_st_race']:
            res = [r for r in res if r.api_card.race == self.state['filter_st_race']]

        # Archetype
        if self.state['filter_archetype']:
            res = [r for r in res if r.api_card.archetype == self.state['filter_archetype']]

        # Monster Category
        if self.state['filter_monster_category']:
            cats = self.state['filter_monster_category']
            if isinstance(cats, str): cats = [cats]
            if cats:
                res = [r for r in res if any(r.api_card.matches_category(c) for c in cats)]

        # Level/Rank
        if self.state['filter_level'] is not None:
             res = [r for r in res if r.api_card.level == self.state['filter_level']]

        # ATK
        if self.state['filter_atk_min'] > 0 or self.state['filter_atk_max'] < 5000:
            min_v = self.state['filter_atk_min']
            max_v = self.state['filter_atk_max']
            res = [r for r in res if r.api_card.atk is not None and min_v <= r.api_card.atk <= max_v]

        # DEF
        if self.state['filter_def_min'] > 0 or self.state['filter_def_max'] < 5000:
            min_v = self.state['filter_def_min']
            max_v = self.state['filter_def_max']
            res = [r for r in res if r.api_card.def_ is not None and min_v <= r.api_card.def_ <= max_v]

        # Ownership Quantity
        if self.state['filter_ownership_min'] > 0 or self.state['filter_ownership_max'] < self.state['max_owned_quantity']:
            min_v = self.state['filter_ownership_min']
            max_v = self.state['filter_ownership_max']
            res = [r for r in res if min_v <= r.quantity <= max_v]

        # Price
        def get_price(card):
            if not card.card_prices: return 0.0
            try:
                p = card.card_prices[0].tcgplayer_price
                return float(p) if p else 0.0
            except: return 0.0

        if self.state['filter_price_min'] > 0 or self.state['filter_price_max'] < 1000:
            min_v = self.state['filter_price_min']
            max_v = self.state['filter_price_max']
            res = [r for r in res if min_v <= get_price(r.api_card) <= max_v]

        # Owned Language
        if self.state['filter_owned_lang']:
             res = [r for r in res if r.language == self.state['filter_owned_lang']]

        # Condition
        if self.state['filter_condition']:
             conds = self.state['filter_condition']
             if isinstance(conds, str): conds = [conds]
             if conds:
                res = [r for r in res if r.condition in conds]

        key = self.state['storage_detail_sort_by']
        desc = self.state['storage_detail_sort_desc']

        if key == 'Name':
            if search_scores and not desc:
                res.sort(key=lambda x: (-search_scores.get(x.api_card.id, 0.0), x.api_card.name))
            else:
                res.sort(key=lambda x: x.api_card.name, reverse=desc)
        elif key == 'Position':
            res.sort(key=lambda x: (position_sort_key(x.storage_position), x.api_card.name), reverse=desc)
        elif key == 'ATK':
            res.sort(key=lambda x: (x.api_card.atk or -1), reverse=desc)
        elif key == 'DEF':
            res.sort(key=lambda x: (getattr(x.api_card, 'def_', None) or -1), reverse=desc)
        elif key == 'Level':
            res.sort(key=lambda x: (x.api_card.level or -1), reverse=desc)
        elif key == 'Newest':
            res.sort(key=lambda x: x.api_card.id, reverse=desc)
        elif key == 'Price':
             res.sort(key=lambda x: get_price(x.api_card), reverse=desc)
        elif key == 'Quantity':
             res.sort(key=lambda x: x.quantity, reverse=desc)
        elif key == 'Set Code':
            res.sort(key=lambda x: x.set_code, reverse=desc)

        self.state['filtered_rows'] = res
        self.update_pagination()

        if reset_page:
            self.state['page'] = 1
        elif self.state['page'] > self.state['total_pages']:
            self.state['page'] = max(1, self.state['total_pages'])

        if hasattr(self, 'render_detail_grid'): self.render_detail_grid.refresh()
        if hasattr(self, 'render_pagination_controls'): self.render_pagination_controls.refresh()

    def update_pagination(self):
        count = len(self.state['filtered_rows'])
        self.state['total_pages'] = (count + self.state['page_size'] - 1) // self.state['page_size']

    def sort_storages(self):
        key = self.state['storage_sort_by']
        desc = self.state['storage_sort_desc']

        def get_sort_key(s):
            if key == 'Name':
                return s['name'].lower()
            elif key == 'Count':
                return self.state['storage_counts'].get(s['name'], 0)
            return s['name']

        self.state['storages'].sort(key=get_sort_key, reverse=desc)

    async def open_storage(self, storage, focus_position: Optional[str] = None):
        self.state['current_storage'] = storage
        self.state['view'] = 'detail'
        self.state['highlighted_position'] = focus_position
        self.state['selected_divider'] = None

        layout_type = (storage.get('layout_type') or 'none') if isinstance(storage, dict) else 'none'
        if layout_type == 'binder':
            self.state['detail_view_mode'] = 'binder'
            parsed = parse_binder_position(focus_position)
            self.state['binder_page'] = parsed[0] if parsed else 1
        else:
            self.state['detail_view_mode'] = 'grid'
            self.state['binder_page'] = 1
            if layout_type == 'box' and focus_position:
                div_clean = focus_position.strip()
                if div_clean.lower().startswith('div:'):
                    div_clean = div_clean[4:].strip()
                if div_clean:
                    self.state['selected_divider'] = div_clean

        await self.load_detail_rows()
        self.render_content.refresh()

    async def back_to_gallery(self):
        self.state['view'] = 'gallery'
        self.state['current_storage'] = None
        self.state['highlighted_position'] = None
        self.state['selected_divider'] = None
        self.render_content.refresh()

    def open_delete_storage_dialog(self, storage):
        col = self.state['current_collection']
        if not col or not storage:
            return
        storage_name = storage['name']
        other_storages = {None: 'Leave Unassigned'}
        for s in col.storage_definitions:
            if s.name != storage_name:
                other_storages[s.name] = f"Move cards to: {s.name}"

        with ui.dialog() as d, ui.card().classes('w-96'):
            ui.label(f'Delete "{storage_name}"?').classes('text-h6 text-red-400')
            ui.label('Choose what to do with cards currently assigned to this storage:').classes('text-sm text-gray-300')
            remap_select = ui.select(other_storages, value=None, label='Assigned Cards').classes('w-full')

            async def confirm_delete():
                remap_to = remap_select.value
                ok = storage_service.delete_storage(col, storage_name, remap_to=remap_to)
                if ok:
                    await self.save_immediately()
                    d.close()
                    ui.notify(f'Deleted storage "{storage_name}"', type='positive')
                    await self.back_to_gallery()
                    await self.load_data()
                else:
                    ui.notify('Failed to delete storage.', type='negative')

            with ui.row().classes('w-full justify-end gap-2 mt-4'):
                ui.button('Cancel', on_click=d.close).props('flat')
                ui.button('Delete', on_click=confirm_delete).props('color=negative')
        d.open()

    def open_position_dialog(self, row: StorageRow):
        """Allows assigning or changing a card entry's binder slot or box divider."""
        col = self.state['current_collection']
        storage = self.state['current_storage']
        if not col or not storage or not self.state['in_storage_only']:
            return

        layout_type = storage.get('layout_type') or 'none'
        current_pos = row.storage_position or ''

        with ui.dialog() as d, ui.card().classes('w-96'):
            ui.label(f"Position: {row.api_card.name}").classes('text-h6 truncate')
            ui.label(f"{row.set_code} · {row.rarity} (Qty: {row.quantity})").classes('text-xs text-gray-400')

            page_inp = None
            slot_inp = None
            div_sel = None
            free_inp = None

            if layout_type == 'binder':
                parsed = parse_binder_position(current_pos)
                max_pages = storage.get('pages') or 20
                max_slots = (storage.get('rows') or 3) * (storage.get('cols') or 3)
                with ui.row().classes('w-full gap-2'):
                    page_inp = ui.number('Page', value=parsed[0] if parsed else self.state['binder_page'], min=1, max=max_pages, step=1).classes('flex-1')
                    slot_inp = ui.number('Slot', value=parsed[1] if parsed else 1, min=1, max=max_slots, step=1).classes('flex-1')
            elif layout_type == 'box':
                dividers = storage.get('dividers') or []
                opts = {'': 'None (Unassigned)'}
                for div in dividers:
                    opts[f"Div: {div}"] = div
                cur_val = current_pos if current_pos in opts else (f"Div: {current_pos}" if f"Div: {current_pos}" in opts else '')
                div_sel = ui.select(opts, value=cur_val, label='Box Divider').classes('w-full')
            else:
                free_inp = ui.input('Position / Slot / Divider', value=current_pos, placeholder='e.g. P3-S5 or Div: Handtraps').classes('w-full')

            async def apply_pos(clear_pos: bool = False):
                if clear_pos:
                    new_pos = None
                elif layout_type == 'binder' and page_inp and slot_inp:
                    new_pos = format_binder_position(int(page_inp.value or 1), int(slot_inp.value or 1))
                elif layout_type == 'box' and div_sel:
                    new_pos = div_sel.value or None
                else:
                    new_pos = (free_inp.value or '').strip() or None

                if new_pos == row.storage_position:
                    d.close()
                    return

                ok = CollectionEditor.move_card(
                    col,
                    row.api_card,
                    row.set_code,
                    row.rarity,
                    row.language,
                    row.condition,
                    row.first_edition,
                    from_storage=row.storage_location,
                    to_storage=row.storage_location,
                    quantity=row.quantity,
                    image_id=row.image_id,
                    variant_id=row.variant_id,
                    from_position=row.storage_position,
                    to_position=new_pos,
                )
                if ok:
                    d.close()
                    self.schedule_save()
                    await self.load_detail_rows(reset_page=False)
                    self.render_content.refresh()
                    ui.notify(f"Updated position to {new_pos or 'Unassigned'}", type='positive')
                else:
                    ui.notify('Could not update position.', type='warning')

            with ui.row().classes('w-full justify-between mt-4'):
                ui.button('Clear', on_click=lambda: apply_pos(clear_pos=True)).props('flat color=warning')
                with ui.row().classes('gap-2'):
                    ui.button('Cancel', on_click=d.close).props('flat')
                    ui.button('Save', on_click=lambda: apply_pos(False)).props('color=secondary')
        d.open()

    # --- Renderers ---

    @ui.refreshable
    def render_content(self):
        if self.state['view'] == 'gallery':
            self.render_gallery_view()
        else:
            self.render_detail_view()

    def render_gallery_view(self):
        # Header
        with ui.row().classes('w-full items-end justify-between mb-6'):
            page_header('Storage', 'Where your physical cards actually live.')

            with ui.row().classes('items-center gap-4'):
                # Collection Selector
                files = persistence.list_collections()
                file_options = {}
                for f in files:
                    display_name = f
                    if f.endswith('.json'): display_name = f[:-5]
                    file_options[f] = display_name

                async def handle_collection_change(e):
                    self.state['selected_collection_file'] = e.value
                    persistence.save_ui_state({'storage_selected_file': e.value})
                    await self.load_data()

                ui.select(file_options, value=self.state['selected_collection_file'], label='Collection',
                          on_change=handle_collection_change).classes('w-40')

                # Sorting Controls
                async def handle_sort_change(e):
                    self.state['storage_sort_by'] = e.value
                    persistence.save_ui_state({'storage_sort_by': e.value})
                    self.sort_storages()
                    self.render_content.refresh()

                ui.select(['Name', 'Count'], value=self.state['storage_sort_by'], label='Sort By',
                          on_change=handle_sort_change).classes('w-32')

                async def toggle_sort_order():
                    self.state['storage_sort_desc'] = not self.state['storage_sort_desc']
                    persistence.save_ui_state({'storage_sort_desc': self.state['storage_sort_desc']})
                    self.sort_storages()
                    self.render_content.refresh()

                ui.button(icon='arrow_downward' if self.state['storage_sort_desc'] else 'arrow_upward',
                          on_click=toggle_sort_order).props('flat round color=white')

                ui.button('New Storage', icon='add', on_click=self.open_new_storage_dialog).props('color=secondary')

        # Grid
        with ui.element('div').classes(f'grid {TILE_GRID_COLUMNS} gap-4 sm:gap-6 w-full'):
            for s in self.state['storages']:
                self.render_storage_card(s)

            self.render_add_storage_card()

    def render_add_storage_card(self):
        with ui.element('div').classes('oy-add-storage w-full h-full min-h-[11rem] sm:min-h-[14rem] cursor-pointer rounded-[14px] border border-dashed border-white/20 bg-transparent flex items-center justify-center transition-colors group') \
                .on('click', self.open_new_storage_dialog):

            with ui.column().classes('items-center gap-2'):
                ui.icon('add', size='2.5rem').classes('oy-add-storage-icon oy-text-soft transition-colors')
                ui.label('Add Storage').classes('oy-add-storage-label text-sm font-medium oy-text-muted transition-colors')

    @staticmethod
    def _storage_type_color(storage_type: str) -> str:
        return {'Binder': 'oy-text-blue', 'Deck': 'oy-text-green'}.get(storage_type, 'oy-text-accent')

    def render_storage_card(self, storage):
        count = self.state['storage_counts'].get(storage['name'], 0)

        with ui.card().classes('oy-accent-border-hover w-full p-0 overflow-hidden cursor-pointer hover:-translate-y-0.5 transition-all') \
                .on('click', lambda s=storage: self.open_storage(s)):

            with ui.element('div').classes('relative w-full h-36 sm:h-48 bg-black/40 overflow-hidden'):
                if storage.get('image_path'):
                    src = f"/storage/{storage['image_path']}"
                    ui.image(src).classes('w-full h-full object-cover')
                elif storage.get('set_code'):
                    safe_code = "".join(c for c in storage['set_code'] if c.isalnum() or c in ('-', '_')).strip()
                    src = f"/sets/{safe_code}.jpg"
                    ui.image(src).classes('w-full h-full object-contain')
                else:
                    ui.icon('inventory_2', size='4xl').classes('oy-text-placeholder absolute top-1/2 left-1/2 transform -translate-x-1/2 -translate-y-1/2')

            with ui.column().classes('px-4 py-3 w-full gap-1'):
                ui.label(storage['name']).classes('oy-display text-base font-semibold truncate w-full text-white')

                with ui.row().classes('w-full justify-between items-center'):
                    ui.label(storage.get('type', 'Unknown')).classes(f"text-xs font-semibold {self._storage_type_color(storage.get('type', ''))}")
                    ui.label(f"{count} cards").classes('text-xs oy-text-soft')

                if storage.get('description'):
                    ui.label(storage['description']).classes('text-xs oy-text-faint truncate w-full')

    def render_detail_view(self):
        s = self.state['current_storage']
        if not s: return

        with ui.row().classes('w-full items-start gap-6 mb-6'):
            with ui.element('div').classes('w-24 h-24 relative bg-black/40 rounded-xl border border-white/10 overflow-hidden'):
                 if s.get('image_path'):
                     ui.image(f"/storage/{s['image_path']}").classes('w-full h-full object-cover')
                 elif s.get('set_code'):
                     safe_code = "".join(c for c in s['set_code'] if c.isalnum() or c in ('-', '_')).strip()
                     ui.image(f"/sets/{safe_code}.jpg").classes('w-full h-full object-contain')
                 else:
                     ui.icon('inventory_2', size='xl').classes('oy-text-placeholder absolute top-1/2 left-1/2 transform -translate-x-1/2 -translate-y-1/2')

            with ui.column().classes('gap-1 flex-grow'):
                ui.label(s['name']).classes('oy-h1')
                ui.label(s.get('type', '')).classes(f"text-sm font-semibold {self._storage_type_color(s.get('type', ''))}")
                ui.label(s.get('description', '')).classes('oy-sub')

            with ui.column().classes('items-end gap-2'):
                with ui.row().classes('gap-2'):
                    ui.button('Back', icon='arrow_back', on_click=self.back_to_gallery).props('flat color=white')
                    ui.button('Edit Storage', icon='edit', on_click=lambda: self.open_edit_storage_dialog(s)).props('outline color=white')
                    ui.button('Delete', icon='delete', on_click=lambda: self.open_delete_storage_dialog(s)).props('outline color=negative')

        layout_type = s.get('layout_type') or 'none'

        # Optional Box Divider strip
        if layout_type == 'box' and self.state['in_storage_only']:
            dividers = s.get('dividers') or []
            div_counts: Dict[str, int] = {}
            unassigned_count = 0
            for r in self.state['rows']:
                if not r.storage_position:
                    unassigned_count += r.quantity
                else:
                    raw = r.storage_position.strip()
                    key_name = raw[4:].strip() if raw.lower().startswith('div:') else raw
                    div_counts[key_name] = div_counts.get(key_name, 0) + r.quantity
            all_div_names = list(dividers)
            for k in sorted(div_counts.keys()):
                if k not in all_div_names:
                    all_div_names.append(k)

            async def select_divider(div_val):
                self.state['selected_divider'] = div_val
                await self.apply_filters(reset_page=True)
                self.render_content.refresh()

            with ui.row().classes('w-full flex-wrap items-center gap-2 mb-3'):
                ui.label('Dividers:').classes('text-xs text-gray-400 font-semibold')
                all_active = self.state.get('selected_divider') is None
                ui.button(
                    f"All ({sum(r.quantity for r in self.state['rows'])})",
                    on_click=lambda: select_divider(None),
                ).props('dense unelevated color=secondary' if all_active else 'dense outline color=grey-5')
                for div_name in all_div_names:
                    is_active = self.state.get('selected_divider') == div_name
                    cnt = div_counts.get(div_name, 0)
                    ui.button(
                        f"{div_name} ({cnt})",
                        on_click=lambda d=div_name: select_divider(d),
                    ).props('dense unelevated color=secondary' if is_active else 'dense outline color=grey-5')
                if unassigned_count > 0:
                    un_active = self.state.get('selected_divider') == '__UNASSIGNED__'
                    ui.button(
                        f"No Divider ({unassigned_count})",
                        on_click=lambda: select_divider('__UNASSIGNED__'),
                    ).props('dense unelevated color=secondary' if un_active else 'dense outline color=grey-5')

        with ui.row().classes('w-full items-center gap-4 bg-gray-800 p-2 rounded mb-4'):
            async def on_search(e):
                self.state['search_text'] = e.value
                await self.apply_filters()
            ui.input(placeholder='Search name, set, passcode, slot...', value=self.state['search_text'], on_change=on_search) \
                .props('dark icon=search debounce=250 clearable').classes('w-64')

            async def on_sort_change(e):
                self.state['storage_detail_sort_by'] = e.value
                persistence.save_ui_state({'storage_detail_sort_by': self.state['storage_detail_sort_by']})
                self.render_content.refresh()
                await self.apply_filters()

            with ui.row().classes('items-center gap-1'):
                with ui.select(['Name', 'Position', 'ATK', 'DEF', 'Level', 'Newest', 'Price', 'Quantity', 'Set Code'], value=self.state['storage_detail_sort_by'], label='Sort',
                        on_change=on_sort_change).classes('w-32'):
                    ui.tooltip('Choose how to sort the displayed cards')

                async def toggle_sort_dir():
                    self.state['storage_detail_sort_desc'] = not self.state['storage_detail_sort_desc']
                    persistence.save_ui_state({'storage_detail_sort_desc': self.state['storage_detail_sort_desc']})
                    self.render_content.refresh()
                    await self.apply_filters()

                icon = 'arrow_downward' if self.state.get('storage_detail_sort_desc') else 'arrow_upward'
                with ui.button(icon=icon, on_click=toggle_sort_dir).props('flat round dense color=white'):
                    ui.tooltip('Toggle sort direction')

            if layout_type == 'binder' and self.state['in_storage_only']:
                async def set_view_mode(mode):
                    self.state['detail_view_mode'] = mode
                    self.render_content.refresh()

                with ui.button_group():
                    is_binder = self.state.get('detail_view_mode') == 'binder'
                    ui.button('Binder Grid', on_click=lambda: set_view_mode('binder')) \
                        .props('dense unelevated color=secondary' if is_binder else 'dense outline color=grey-5')
                    ui.button('List Grid', on_click=lambda: set_view_mode('grid')) \
                        .props('dense outline color=grey-5' if is_binder else 'dense unelevated color=secondary')

            ui.separator().props('vertical')

            # Action Label Reference
            action_label = ui.label().classes('text-sm font-bold ml-4')

            def update_action_label():
                txt = "Right-Click: Remove from Storage" if self.state['in_storage_only'] else "Right-Click: Add to Storage"
                color = "text-negative" if self.state['in_storage_only'] else "text-positive"
                # Clear existing color classes
                action_label.classes(remove="text-negative text-positive")
                action_label.classes(add=color)
                action_label.text = txt

            async def toggle_storage(e):
                self.state['in_storage_only'] = e.value
                update_action_label()
                await self.load_detail_rows()
                self.render_detail_grid.refresh()
                self.render_pagination_controls.refresh()

            ui.switch('In Storage', value=self.state['in_storage_only'], on_change=toggle_storage).props('color=secondary').classes('mr-4')

            ui.separator().props('vertical')

            # Init label
            update_action_label()

            ui.space()

            self.render_pagination_controls()
            self.render_undo_button()
            ui.button('Filters', icon='filter_list', on_click=self.filter_dialog.open).props('color=secondary')

        self.render_detail_grid()

        with ui.row().classes('w-full justify-center mt-4'):
             self.render_pagination_controls()

    @ui.refreshable
    def render_detail_grid(self):
        storage = self.state.get('current_storage') or {}
        if (
            self.state.get('in_storage_only')
            and storage.get('layout_type') == 'binder'
            and self.state.get('detail_view_mode') == 'binder'
        ):
            self._render_binder_page_grid(storage)
            return

        rows = self.state['filtered_rows']
        start = (self.state['page'] - 1) * self.state['page_size']
        end = min(start + self.state['page_size'], len(rows))
        visible_rows = rows[start:end]

        with ui.element('div').classes(f'grid {CARD_GRID_COLUMNS} gap-4 w-full'):
            for row in visible_rows:
                self.render_card(row)

    def _render_binder_page_grid(self, storage: Dict):
        pages = int(storage.get('pages') or 20)
        rows_count = int(storage.get('rows') or 3)
        cols_count = int(storage.get('cols') or 3)
        slots_per_page = rows_count * cols_count
        current_page = max(1, min(pages, int(self.state.get('binder_page') or 1)))
        self.state['binder_page'] = current_page
        highlighted = (self.state.get('highlighted_position') or '').strip().upper()

        # Index filtered rows on this binder page by slot number
        slot_map: Dict[int, List[StorageRow]] = {}
        unslotted: List[StorageRow] = []
        for r in self.state['filtered_rows']:
            parsed = parse_binder_position(r.storage_position)
            if parsed and parsed[0] == current_page and 1 <= parsed[1] <= slots_per_page:
                slot_map.setdefault(parsed[1], []).append(r)
            elif not parsed:
                unslotted.append(r)

        async def change_binder_page(delta: int):
            self.state['binder_page'] = max(1, min(pages, current_page + delta))
            self.render_detail_grid.refresh()

        with ui.column().classes('w-full gap-4'):
            with ui.row().classes('w-full items-center justify-between bg-gray-800/80 px-4 py-2 rounded'):
                ui.label(f"Binder Page {current_page} of {pages} ({rows_count}×{cols_count})").classes('text-sm font-semibold text-white')
                with ui.row().classes('items-center gap-2'):
                    ui.button(icon='chevron_left', on_click=lambda: change_binder_page(-1)).props('flat dense color=white').set_enabled(current_page > 1)
                    ui.label(f"P{current_page}").classes('text-sm font-mono font-bold text-amber-400')
                    ui.button(icon='chevron_right', on_click=lambda: change_binder_page(1)).props('flat dense color=white').set_enabled(current_page < pages)

            with ui.element('div').classes('grid gap-4 w-full max-w-4xl mx-auto').style(f'grid-template-columns: repeat({cols_count}, minmax(0, 1fr));'):
                for slot_idx in range(1, slots_per_page + 1):
                    coord = format_binder_position(current_page, slot_idx)
                    is_target = highlighted == coord.upper()
                    slot_rows = slot_map.get(slot_idx, [])
                    ring_cls = 'border-2 border-amber-400 ring-2 ring-amber-400/50 bg-amber-950/20' if is_target else 'border border-gray-700 bg-gray-900/60'

                    with ui.column().classes(f'p-2 rounded-lg min-h-[200px] gap-1 {ring_cls}'):
                        with ui.row().classes('w-full justify-between items-center'):
                            ui.label(coord).classes('text-xs font-mono font-bold ' + ('text-amber-300' if is_target else 'text-gray-400'))
                            if is_target:
                                ui.label('TARGET').classes('text-[10px] font-bold px-1 rounded bg-amber-500 text-black')
                        if slot_rows:
                            for r in slot_rows:
                                self.render_card(r)
                        else:
                            with ui.column().classes('w-full flex-grow items-center justify-center border border-dashed border-gray-700 rounded p-4'):
                                ui.label('Empty Slot').classes('text-xs text-gray-500')

            if unslotted:
                ui.label(f"Unslotted cards in this binder ({len(unslotted)}) — click a card to assign a slot:").classes('text-xs text-gray-400 mt-2')
                with ui.element('div').classes(f'grid {CARD_GRID_COLUMNS} gap-4 w-full'):
                    for r in unslotted[:24]:
                        self.render_card(r)

    def _setup_card_tooltip(self, card: ApiCard, specific_image_id: int = None):
        if not card: return

        # Determine target ID
        if specific_image_id:
            img_id = specific_image_id
        else:
            img_id = card.get_best_image_id()

        high_res_url = None
        low_res_url = None

        # Try to find URL for this ID
        if card.card_images:
            target_img = next((img for img in card.card_images if img.id == img_id), None)
            if target_img:
                high_res_url = target_img.image_url
                low_res_url = target_img.image_url_small
            else:
                 # Fallback to default if specific/best ID has no URL (e.g. custom) but we need a fallback for non-local
                 high_res_url = card.card_images[0].image_url
                 low_res_url = card.card_images[0].image_url_small

        # Check local high-res existence immediately
        is_local = image_manager.image_exists(img_id, high_res=True)
        initial_src = f"/images/{img_id}_high.jpg" if is_local else (high_res_url or low_res_url)

        if not initial_src:
             return

        # Create tooltip with transparent background and no padding
        with ui.tooltip().classes('bg-transparent shadow-none border-none p-0 overflow-visible z-[9999] max-w-none') \
                         .props('style="max-width: none" delay=1050') as tooltip:
            # Image at 65vh height and 1000px min width for readability
            if initial_src:
                ui.image(initial_src).classes('w-auto h-[65vh] min-w-[1000px] object-contain rounded-lg shadow-2xl') \
                                     .props('fit=contain')

            # Trigger download on show if needed
            if not is_local and high_res_url:
                async def ensure_high():
                    # Check again to avoid redundant downloads
                    # Only download if we are not using a fallback URL for a custom ID

                    real_target_id = img_id

                    # Check if img_id corresponds to the URL
                    is_exact_match = False
                    if card.card_images:
                        for img in card.card_images:
                            if img.id == img_id:
                                is_exact_match = True
                                break

                    if not is_exact_match and card.card_images:
                        # We are using fallback. Download to default ID instead.
                        real_target_id = card.card_images[0].id

                    if not image_manager.image_exists(real_target_id, high_res=True):
                         await image_manager.ensure_image(real_target_id, high_res_url, high_res=True)

                tooltip.on('show', ensure_high)

    def render_card(self, row: StorageRow):
        opacity = "opacity-100"
        highlighted = (self.state.get('highlighted_position') or '').strip().lower()
        is_highlighted = bool(highlighted and row.storage_position and row.storage_position.strip().lower() == highlighted)
        border_color = "border-amber-400 ring-2 ring-amber-400/50" if is_highlighted else ("border-accent" if self.state['in_storage_only'] else "border-gray-700")

        card_el = ui.card().classes(f'collection-card w-full p-0 cursor-pointer {opacity} border {border_color} hover:scale-105 transition-transform') \
            .on('contextmenu.prevent', lambda e, r=row: self.handle_right_click(e, r))
        if self.state['in_storage_only']:
            card_el.on('click', lambda _e, r=row: self.open_position_dialog(r))

        with card_el:

            with ui.element('div').classes('relative w-full aspect-[2/3] bg-black'):
                if row.image_url:
                    ui.image(row.image_url).classes('w-full h-full object-cover')

                self._setup_card_tooltip(row.api_card, specific_image_id=row.image_id)

                lang_code = row.language.strip().upper()
                country_code = LANGUAGE_COUNTRY_MAP.get(lang_code)
                flag_url = image_manager.get_flag_image_url(country_code) if country_code else None

                if flag_url:
                     ui.image(flag_url).classes('absolute top-[1px] left-[1px] h-4 w-6 shadow-black drop-shadow-md rounded bg-black/30')
                else:
                     ui.label(lang_code).classes('absolute top-[1px] left-[1px] text-xs font-bold shadow-black drop-shadow-md bg-black/30 rounded px-1')

                ui.label(f"{row.quantity}").classes('absolute top-1 right-1 bg-accent text-dark font-bold px-2 rounded-full text-xs')

                with ui.row().classes('absolute bottom-0 left-0 bg-black/80 text-white text-[10px] px-1 gap-1 items-center rounded-tr'):
                    ui.label(row.condition).classes('font-bold text-yellow-500')
                    if row.first_edition:
                         ui.label("1st").classes('font-bold text-orange-400')

                ui.label(row.set_code).classes('absolute bottom-0 right-0 bg-black/80 text-white text-[10px] px-1 font-mono rounded-tl')

            with ui.column().classes('p-2 gap-0 w-full'):
                ui.label(row.api_card.name).classes('text-xs font-bold truncate w-full')
                ui.label(row.rarity).classes('text-[10px] text-gray-400')
                if row.storage_position:
                    ui.label(row.storage_position).classes('text-[10px] font-mono text-amber-300 truncate w-full')

    async def _update_view_model(
        self,
        card_id,
        variant_id,
        set_code,
        rarity,
        language,
        condition,
        first_edition,
        image_id,
        quantity_change,
        storage_location=None,
        storage_position=None,
    ):
        """Updates the in-memory rows and refreshes the grid without full reload."""
        rows = self.state['rows']

        # Determine if we should ignore this update based on current view filter (storage location)
        # We display cards where row.storage_location matches the current view target.
        # target_loc is the specific storage name, or None (if viewing Unassigned).
        target_loc = self.state['current_storage']['name'] if self.state['in_storage_only'] else None

        if storage_location != target_loc:
            # This update is for a storage location not currently being viewed.
            return

        norm_pos = (storage_position.strip() or None) if isinstance(storage_position, str) else None
        target_row = None
        target_index = -1

        # Find existing row matching exact storage_position as well
        for i, row in enumerate(rows):
            row_pos = (row.storage_position.strip() or None) if isinstance(row.storage_position, str) else None
            if (row.variant_id == variant_id and
                row.language == language and
                row.condition == condition and
                row.first_edition == first_edition and
                row.storage_location == storage_location and
                row_pos == norm_pos):
                target_row = row
                target_index = i
                break

        if target_row:
            target_row.quantity += quantity_change
            if target_row.quantity <= 0:
                rows.pop(target_index)
        elif quantity_change > 0:
            # Create new row if adding
            lang = config_manager.get_language()
            cards = ygo_service._cards_cache.get(lang, [])
            api_card = next((c for c in cards if c.id == card_id), None)

            if api_card:
                # Resolve Set Name
                set_name = "Unknown"
                if api_card.card_sets:
                    for s in api_card.card_sets:
                         if s.set_code == set_code:
                             set_name = s.set_name
                             break

                # Resolve Image URL
                img_url = api_card.card_images[0].image_url_small if api_card.card_images else None
                if image_id and api_card.card_images:
                     for img in api_card.card_images:
                         if img.id == image_id:
                             img_url = img.image_url_small
                             break

                new_row = StorageRow(
                    api_card=api_card,
                    set_code=set_code,
                    set_name=set_name,
                    rarity=rarity,
                    image_url=img_url,
                    quantity=quantity_change,
                    language=language,
                    condition=condition,
                    first_edition=first_edition,
                    image_id=image_id,
                    variant_id=variant_id,
                    storage_location=storage_location,
                    storage_position=norm_pos,
                )
                rows.append(new_row)

        await self.apply_filters(reset_page=False)
        self.render_detail_grid.refresh()
        if hasattr(self, 'render_undo_button'): self.render_undo_button.refresh()

    @audited("Undo last change")
    async def undo_last_action(self):
        col_name = self.state['selected_collection_file']
        if not col_name: return
        if self.pending_log.has_pending(col_name) or self.save_task:
            try:
                await self.save_immediately()  # the scheduled change first, so it can be undone
            except Exception as e:
                logger.error(f"Save before undo failed: {e}")
                ui.notify('Resolve the unsaved change first; nothing was undone.', type='warning')
                return

        col = self.state['current_collection']
        if not col: return

        async def get_api_card(card_id):
            lang = config_manager.get_language()
            if not ygo_service._cards_cache.get(lang):
                 await ygo_service.load_card_database(lang)
            cards = ygo_service._cards_cache.get(lang, [])
            for c in cards:
                if c.id == card_id:
                    return c
            return None

        def entries_of(change):
            return change.get('changes', []) if change.get('type') == 'batch' else [change]

        def revert_qty_of(change):
            return revert_quantity(change)  # refuses legacy SET entries

        async def revert(work, last):
            for change in entries_of(last):
                data = change['card_data']
                api_card = await get_api_card(data['card_id'])
                if api_card:
                    CollectionEditor.apply_change(
                        collection=work,
                        api_card=api_card,
                        set_code=data.get('set_code', ''),
                        rarity=data.get('rarity', ''),
                        language=data['language'],
                        quantity=revert_qty_of(change),
                        condition=data['condition'],
                        first_edition=data['first_edition'],
                        image_id=data.get('image_id'),
                        variant_id=data.get('variant_id'),
                        mode='ADD',
                        storage_location=data.get('storage_location'),
                        storage_position=data.get('storage_position'),
                    )

        # Revert on a copy, save it, and only then mark the change undone (#600):
        # a refused save leaves the page and the changelog as they were.
        try:
            async with self.save_lock:
                undone = await undo_collection_from_ui(col, col_name, changelog_manager, revert)
        except SaveConflictError:
            return  # the dialog explains it; Undo can be retried
        except Exception as e:
            logger.error(f"Undo failed: {e}")
            ui.notify(f"Undo failed: {error_text(e)}", type='negative')
            return
        if not undone:
            ui.notify("Nothing to undo.", type='warning')
            return
        last_change, saved = undone
        self.state['current_collection'] = saved

        # Update the view model of the storage shown
        view_loc = None
        if self.state.get('current_storage') and self.state['in_storage_only']:
            view_loc = self.state['current_storage']['name']
        for change in entries_of(last_change):
            data = change['card_data']
            change_loc = data.get('storage_location')
            if change_loc == view_loc:
                await self._update_view_model(
                    card_id=data['card_id'],
                    variant_id=data.get('variant_id'),
                    set_code=data.get('set_code', ''),
                    rarity=data.get('rarity', ''),
                    language=data['language'],
                    condition=data['condition'],
                    first_edition=data['first_edition'],
                    image_id=data.get('image_id'),
                    quantity_change=revert_qty_of(change),
                    storage_location=change_loc,
                    storage_position=data.get('storage_position'),
                )
        label = last_change.get('description') if last_change.get('type') == 'batch' else last_change.get('action')
        ui.notify(f"Undid: {label}", type='positive')
        if hasattr(self, 'render_undo_button'): self.render_undo_button.refresh()

    async def handle_right_click(self, e, row: StorageRow):
        col = self.state['current_collection']
        storage_name = self.state['current_storage']['name']
        qty = 1
        success = False
        msg = ""

        from_loc = None
        to_loc = None

        if not self.state['in_storage_only']:
            # ADD Logic (None -> Storage)
            from_loc = None
            to_loc = storage_name
            msg = f"Added 1 {row.api_card.name} to {storage_name}"
        else:
            # SUBTRACT Logic (Storage -> None)
            from_loc = storage_name
            to_loc = None
            msg = f"Removed 1 {row.api_card.name} from {storage_name}"

        avail = CollectionEditor.get_quantity(
            col, row.api_card.id, row.variant_id, row.set_code, row.rarity, row.image_id,
            row.language, row.condition, row.first_edition, storage_location=from_loc,
            storage_position=row.storage_position
        )

        if avail >= qty:
            CollectionEditor.move_card(
                col, row.api_card, row.set_code, row.rarity, row.language,
                row.condition, row.first_edition, from_storage=from_loc, to_storage=to_loc,
                quantity=qty, image_id=row.image_id, variant_id=row.variant_id,
                from_position=row.storage_position, to_position=None
            )
            success = True

            # Log Change
            col_file = self.state['selected_collection_file']
            changes = [
                {'action': 'REMOVE', 'quantity': qty, 'card_data': {
                    'card_id': row.api_card.id,
                    'variant_id': row.variant_id,
                    'set_code': row.set_code, 'rarity': row.rarity,
                    'language': row.language, 'condition': row.condition, 'first_edition': row.first_edition,
                    'image_id': row.image_id,
                    'storage_location': from_loc,
                    'storage_position': row.storage_position,
                }},
                {'action': 'ADD', 'quantity': qty, 'card_data': {
                    'card_id': row.api_card.id,
                    'variant_id': row.variant_id,
                    'set_code': row.set_code, 'rarity': row.rarity,
                    'language': row.language, 'condition': row.condition, 'first_edition': row.first_edition,
                    'image_id': row.image_id,
                    'storage_location': to_loc,
                    'storage_position': None,
                }}
            ]
            self.pending_log.log_batch_change(col_file, f"Moved {row.api_card.name}", changes)

        else:
            msg = "Not enough copies available!" if not self.state['in_storage_only'] else "Not enough copies in storage!"

        if success:
            # Update View Model
            # Right Click in this view ALWAYS implies removing the card from the CURRENT view context
            # (either moving it OUT of storage, or moving it INTO storage which removes it from Unassigned view)

            view_loc = self.state['current_storage']['name'] if self.state['in_storage_only'] else None

            await self._update_view_model(
                card_id=row.api_card.id,
                variant_id=row.variant_id,
                set_code=row.set_code,
                rarity=row.rarity,
                language=row.language,
                condition=row.condition,
                first_edition=row.first_edition,
                image_id=row.image_id,
                quantity_change=-qty,
                storage_location=view_loc,
                storage_position=row.storage_position,
            )

            self.schedule_save()
            ui.notify(msg, type='positive')
        else:
            ui.notify(msg, type='warning')

    @ui.refreshable
    def render_undo_button(self):
         has_history = False
         if self.state['selected_collection_file']:
              last = changelog_manager.get_last_change(self.state['selected_collection_file'])
              has_history = last is not None

         btn = ui.button('Undo', icon='undo', on_click=self.undo_last_action).props('flat color=white')
         if not has_history:
              btn.disable()
              btn.classes('opacity-50')
         else:
              with btn: ui.tooltip('Undo last action')

    @ui.refreshable
    def render_pagination_controls(self):
        if self.state['total_pages'] <= 1: return
        async def change_p(delta):
            self.state['page'] += delta
            self.render_detail_grid.refresh()
            self.render_pagination_controls.refresh()
        with ui.row().classes('items-center gap-2'):
            ui.button(icon='chevron_left', on_click=lambda: change_p(-1)).props('flat dense color=white').set_enabled(self.state['page'] > 1)
            ui.label(f"{self.state['page']} / {self.state['total_pages']}").classes('text-white text-sm font-bold')
            ui.button(icon='chevron_right', on_click=lambda: change_p(1)).props('flat dense color=white').set_enabled(self.state['page'] < self.state['total_pages'])

    def open_new_storage_dialog(self):
        self.storage_dialog.open()

    def open_edit_storage_dialog(self, storage):
        self.storage_dialog.open(storage)

    def build_ui(self):
        self.filter_dialog = ui.dialog().props('position=right')
        with self.filter_dialog, ui.card().classes('h-full w-96 bg-gray-900 border-l border-gray-700 p-0 flex flex-col'):
             with ui.scroll_area().classes('flex-grow w-full'):
                 self.filter_pane = FilterPane(self.state, self.apply_filters, self.reset_filters, show_set_selector=False)
                 self.filter_pane.build()

        self.render_content()
        ui.timer(0.1, self.load_data, once=True)

    async def reset_filters(self):
        self.state['search_text'] = ''
        self.state['filter_rarity'] = ''
        if self.filter_pane: self.filter_pane.reset_ui_elements()
        await self.apply_filters()

def storage_page(
    initial_location: Optional[str] = None,
    initial_position: Optional[str] = None,
    initial_collection: Optional[str] = None,
):
    page = StoragePage(
        initial_location=initial_location,
        initial_position=initial_position,
        initial_collection=initial_collection,
    )
    page.build_ui()
