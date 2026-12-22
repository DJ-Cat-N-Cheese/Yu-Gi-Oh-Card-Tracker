from nicegui import ui, run
from src.core.persistence import persistence
from src.core.models import ApiCard
from src.services.ygo_api import VariantConflict, ygo_service
from src.services.image_manager import image_manager
from src.services import image_sync
from src.core.config import config_manager
from src.core.utils import generate_variant_id, normalize_set_code
from src.ui.components.filter_pane import FilterPane
from src.ui.components.single_card_view import SingleCardView, STANDARD_RARITIES
from src.ui.theme import page_header
from dataclasses import dataclass
from typing import List, Optional
import logging
import html
import re
import asyncio

logger = logging.getLogger(__name__)

@dataclass
class DbEditorRow:
    api_card: ApiCard
    set_code: str
    set_name: str
    rarity: str
    image_url: str
    image_id: Optional[int]
    variant_id: str
    set_price: float = 0.0

def build_db_rows(api_cards: List[ApiCard]) -> List[DbEditorRow]:
    rows = []
    for card in api_cards:
        img_url = card.card_images[0].image_url_small if card.card_images else None
        default_image_id = card.card_images[0].id if card.card_images else None

        if card.card_sets:
            for cset in card.card_sets:
                row_img_url = img_url
                if cset.image_id:
                     for img in card.card_images:
                         if img.id == cset.image_id:
                             row_img_url = img.image_url_small
                             break

                price = 0.0
                if cset.set_price:
                    try: price = float(cset.set_price)
                    except: pass

                rows.append(DbEditorRow(
                    api_card=card,
                    set_code=cset.set_code,
                    set_name=cset.set_name,
                    rarity=cset.set_rarity,
                    image_url=row_img_url,
                    image_id=cset.image_id or default_image_id,
                    variant_id=cset.variant_id,
                    set_price=price
                ))
        else:
             # Card with no sets
             rows.append(DbEditorRow(
                api_card=card,
                set_code="NO SET",
                set_name="No Set Info",
                rarity="Common",
                image_url=img_url,
                image_id=default_image_id,
                variant_id=generate_variant_id(card.id, "NO SET", "Common", default_image_id),
                set_price=0.0
            ))
    return rows

class DbEditorPage:
    def __init__(self):
        saved_state = persistence.load_ui_state()
        self.state = {
            'cards_rows': [],
            'filtered_items': [],
            'language': config_manager.get_language(),

            # Filters
            'search_text': '',
            'filter_set': '',
            'filter_rarity': '',
            'filter_attr': '',
            'filter_card_type': ['Monster', 'Spell', 'Trap'],
            'filter_condition': [], # Not used but kept for FilterPane compatibility
            'filter_monster_race': '',
            'filter_st_race': '',
            'filter_archetype': '',
            'filter_monster_category': [],
            'filter_level': None,
            'filter_atk_min': 0,
            'filter_atk_max': 5000,
            'filter_def_min': 0,
            'filter_def_max': 5000,
            'filter_ownership_min': 0, # Not used
            'filter_ownership_max': 100, # Not used
            'filter_price_min': 0.0,
            'filter_price_max': 1000.0,
            'filter_owned_lang': '', # Not used
            'only_owned': False, # Not used

            'sort_by': saved_state.get('db_editor_sort_by', 'Name'),
            'sort_descending': saved_state.get('db_editor_sort_descending', False),
            'view_mode': saved_state.get('db_editor_view_mode', 'grid'),
            'main_view': 'cards', # cards, consolidated, sets, set_detail
            'consolidated_items': [],
            'selected_set_code': None,
            'selected_set_id': None,
            'set_gallery_items': [],
            'sets_search_query': '',

            'page': 1,
            'page_size': 48,
            'total_pages': 1,
            'max_owned_quantity': 100, # Mock for FilterPane
            'available_sets': [],
            'available_monster_races': [],
            'available_st_races': [],
            'available_archetypes': [],
            'available_card_types': ['Monster', 'Spell', 'Trap', 'Skill'],
        }

        self.filter_pane: Optional[FilterPane] = None
        self.single_card_view = SingleCardView()
        self.pagination_showing_label = None
        self.pagination_total_label = None

    async def load_data(self):
        logger.info(f"Loading DB Editor data... (Language: {self.state['language']})")
        try:
            lang_code = self.state['language'].lower() if self.state['language'] else 'en'
            api_cards = await ygo_service.load_card_database(lang_code)
        except Exception as e:
            logger.error(f"Error loading database: {e}")
            ui.notify(f"Error loading database: {e}", type='negative')
            return

        self.state.update(await ygo_service.get_filter_metadata(lang_code))

        self.state['cards_rows'] = await run.io_bound(build_db_rows, api_cards)
        await self.apply_filters()
        self.update_filter_ui()

    def update_filter_ui(self):
        if self.filter_pane: self.filter_pane.update_options()

    def load_sets_data(self):
        asyncio.create_task(self._async_load_sets())

    async def _async_load_sets(self):
        all_sets = await ygo_service.get_all_sets_info()
        q = (self.state['sets_search_query'] or "").lower()
        if q:
            self.state['set_gallery_items'] = [s for s in all_sets if q in s['name'].lower() or q in s['code'].lower()]
        else:
            self.state['set_gallery_items'] = all_sets

        self.state['set_gallery_items'].sort(key=lambda x: x['name'])

        # Reset pagination for sets
        self.state['page'] = 1
        self.update_pagination()

        if self.state['main_view'] == 'sets' and hasattr(self, 'render_content'):
             self.render_content.refresh()
        self.update_pagination_labels()

    async def load_set_detail_data(self, set_code):
        logger.info(f"Loading detail for set: {set_code}")
        # The set itself, not every set that shares its prefix.
        set_id = self.state['selected_set_id']
        set_info = await ygo_service.get_set_info(set_id) if set_id else None
        matcher = ygo_service.set_matcher() if set_info and set_info.get('code') == set_code else None
        cards = await ygo_service.get_set_cards(set_id if matcher else set_code, self.state['language'])
        self.state['set_detail_cards'] = cards

        all_rows = await run.io_bound(build_db_rows, cards)
        prefix = set_code.split('-')[0]

        def match_set(row):
            parts = row.set_code.split('-')
            p = parts[0] if parts else row.set_code
            return p == prefix and (matcher is None or matcher.set_id(row.set_code, row.set_name) == set_id)

        self.state['set_detail_rows'] = [r for r in all_rows if match_set(r)]
        self.state['page'] = 1
        self.update_pagination()
        self.update_pagination_labels()
        await self.prepare_current_page_images()

    async def reset_filters(self):
        self.state.update({
            'search_text': '',
            'filter_set': '',
            'filter_rarity': '',
            'filter_attr': '',
            'filter_card_type': ['Monster', 'Spell', 'Trap'],
            'filter_monster_race': '',
            'filter_st_race': '',
            'filter_archetype': '',
            'filter_monster_category': [],
            'filter_level': None,
            'filter_atk_min': 0,
            'filter_atk_max': 5000,
            'filter_def_min': 0,
            'filter_def_max': 5000,
            'filter_price_min': 0.0,
            'filter_price_max': 1000.0,
        })
        if self.filter_pane: self.filter_pane.reset_ui_elements()
        await self.apply_filters()

    async def prepare_current_page_images(self):
        start = (self.state['page'] - 1) * self.state['page_size']

        if self.state['main_view'] == 'set_detail':
            all_items = self.state.get('set_detail_rows', [])
        elif self.state['main_view'] == 'consolidated':
            all_items = self.state.get('consolidated_items', [])
        else:
            all_items = self.state['filtered_items']

        end = min(start + self.state['page_size'], len(all_items))
        items = all_items[start:end]
        if not items: return
        url_map = {item.image_id: item.image_url for item in items if item.image_id and item.image_url}
        if url_map:
             await image_manager.download_batch(url_map, concurrency=10)

    async def apply_filters(self):
        res = list(self.state['cards_rows'])
        txt = self.state['search_text'].lower()
        if txt:
            def matches(item):
                if (txt in item.api_card.name.lower() or
                    txt in item.api_card.type.lower() or
                    txt in item.api_card.desc.lower() or
                    txt in item.set_code.lower()):
                    return True
                return False
            res = [c for c in res if matches(c)]

        # Price Filter
        p_min = self.state['filter_price_min']
        p_max = self.state['filter_price_max']
        res = [c for c in res if p_min <= c.set_price <= p_max]

        if self.state['filter_attr']:
            res = [c for c in res if c.api_card.attribute == self.state['filter_attr']]

        if self.state['filter_card_type']:
             ctypes = self.state['filter_card_type']
             if isinstance(ctypes, str): ctypes = [ctypes]
             res = [c for c in res if any(t in c.api_card.type for t in ctypes)]

        if self.state['filter_monster_race']:
             res = [c for c in res if "Monster" in c.api_card.type and c.api_card.race == self.state['filter_monster_race']]
        if self.state['filter_st_race']:
             res = [c for c in res if ("Spell" in c.api_card.type or "Trap" in c.api_card.type) and c.api_card.race == self.state['filter_st_race']]
        if self.state['filter_archetype']:
             res = [c for c in res if c.api_card.archetype == self.state['filter_archetype']]

        if self.state['filter_monster_category']:
             categories = self.state['filter_monster_category']
             if isinstance(categories, list) and categories:
                 res = [c for c in res if all(c.api_card.matches_category(cat) for cat in categories)]

        if self.state['filter_level']:
             res = [c for c in res if c.api_card.level == int(self.state['filter_level'])]

        atk_min, atk_max = self.state['filter_atk_min'], self.state['filter_atk_max']
        if atk_min > 0 or atk_max < 5000:
             res = [c for c in res if c.api_card.atk is not None and atk_min <= int(c.api_card.atk) <= atk_max]

        def_min, def_max = self.state['filter_def_min'], self.state['filter_def_max']
        if def_min > 0 or def_max < 5000:
             res = [c for c in res if getattr(c.api_card, 'def_', None) is not None and def_min <= getattr(c.api_card, 'def_', -1) <= def_max]

        if self.state['filter_set']:
            s_val = self.state['filter_set']
            is_strict = '|' in s_val
            if is_strict:
                target_prefix = s_val.split('|')[-1].strip().lower()
                def match_strict(c):
                    parts = c.set_code.split('-')
                    c_prefix = parts[0].lower() if parts else c.set_code.lower()
                    return c_prefix == target_prefix
                res = [c for c in res if match_strict(c)]
            else:
                s_txt = s_val.strip().lower()
                res = [c for c in res if s_txt in c.set_code.lower() or s_txt in c.set_name.lower()]

        if self.state['filter_rarity']:
            r = self.state['filter_rarity'].lower()
            res = [c for c in res if r == c.rarity.lower()]

        key = self.state['sort_by']
        reverse = self.state.get('sort_descending', False)

        if key == 'Name':
            res.sort(key=lambda x: x.api_card.name, reverse=reverse)
        elif key == 'ATK':
            res.sort(key=lambda x: (x.api_card.atk or -1), reverse=reverse)
        elif key == 'DEF':
            res.sort(key=lambda x: (getattr(x.api_card, 'def_', None) or -1), reverse=reverse)
        elif key == 'Level':
            res.sort(key=lambda x: (x.api_card.level or -1), reverse=reverse)
        elif key == 'Newest':
            res.sort(key=lambda x: x.api_card.id, reverse=reverse)
        elif key == 'Price':
             res.sort(key=lambda x: x.set_price, reverse=reverse)
        elif key == 'Set Code':
             res.sort(key=lambda x: x.set_code, reverse=reverse)

        self.state['filtered_items'] = res

        # Build consolidated items (unique cards from the filtered results)
        seen_ids = set()
        cons_items = []
        for row in res:
            if row.api_card.id not in seen_ids:
                seen_ids.add(row.api_card.id)
                cons_items.append(row)
        self.state['consolidated_items'] = cons_items

        self.state['page'] = 1
        self.update_pagination()
        await self.prepare_current_page_images()
        if hasattr(self, 'render_card_display'): self.render_card_display.refresh()
        self.update_pagination_labels()

    def update_pagination(self):
        if self.state['main_view'] == 'sets':
            count = len(self.state['set_gallery_items'])
        elif self.state['main_view'] == 'set_detail':
            count = len(self.state.get('set_detail_rows', []))
        elif self.state['main_view'] == 'consolidated':
            count = len(self.state.get('consolidated_items', []))
        else:
            count = len(self.state['filtered_items'])
        self.state['total_pages'] = (count + self.state['page_size'] - 1) // self.state['page_size']

    def update_pagination_labels(self):
        if self.state['main_view'] == 'sets':
            items = self.state['set_gallery_items']
        elif self.state['main_view'] == 'set_detail':
            items = self.state.get('set_detail_rows', [])
        elif self.state['main_view'] == 'consolidated':
            items = self.state.get('consolidated_items', [])
        else:
            items = self.state['filtered_items']

        if self.pagination_showing_label:
            start = (self.state['page'] - 1) * self.state['page_size']
            end = min(start + self.state['page_size'], len(items))
            self.pagination_showing_label.text = f"Showing {start+1}-{end} of {len(items)}"
        if self.pagination_total_label:
            self.pagination_total_label.text = f"/ {max(1, self.state['total_pages'])}"

    async def open_edit_view(self, row: DbEditorRow):
        logger.info(f"Opening edit view for card: {row.api_card.name}, Variant: {row.variant_id}")

        # Find all variants for this card
        all_card_rows = [r for r in self.state['cards_rows'] if r.api_card.id == row.api_card.id]

        async def on_save(set_code, rarity, image_id, cardmarket_url):
            logger.info(f"Saving changes for variant {row.variant_id}")
            try:
                success = await ygo_service.update_card_variant(
                    card_id=row.api_card.id,
                    variant_id=row.variant_id,
                    set_code=set_code,
                    set_rarity=rarity,
                    image_id=image_id,
                    language=self.state['language'],
                    cardmarket_url=cardmarket_url
                )
            except VariantConflict as exc:
                ui.notify(f"{exc}. Edit or delete that variant instead.", type='warning')
                return None
            if success:
                # Reload data to reflect changes
                await self.load_data()
            return success

        async def on_delete():
            logger.info(f"Deleting variant {row.variant_id}")
            lang = self.state['language'].lower() if self.state['language'] else 'en'
            success = await ygo_service.delete_card_variant(
                card_id=row.api_card.id,
                variant_id=row.variant_id,
                language=lang
            )
            if success:
                ui.notify(f"Deleted variant {row.variant_id}", type='positive')
                await self.load_data()
            else:
                ui.notify(f"Failed to delete variant {row.variant_id}", type='negative')

        async def on_add(set_code, rarity, image_id):
            logger.info(f"Adding new variant: {set_code} / {rarity}")
            # Try to resolve set name from global or fallback to custom
            s_name = await ygo_service.get_set_name_by_code(set_code) or "Custom Set"

            new_variant = await ygo_service.add_card_variant(
                card_id=row.api_card.id,
                set_name=s_name,
                set_code=set_code,
                set_rarity=rarity,
                image_id=image_id,
                language=self.state['language']
            )

            if new_variant:
                 ui.notify(f"Added new variant: {set_code}", type='positive')
                 await self.load_data()
            else:
                 ui.notify(f"Variant already exists: {set_code} / {rarity}", type='warning')

        async def on_save_card(fields):
            try:
                await ygo_service.update_card_fields(row.api_card.id, fields, self.state['language'])
            except (KeyError, ValueError) as exc:
                logger.warning(f"Card edit rejected: {exc}")
                return False
            await self.load_data()
            return True

        try:
            await self.single_card_view.open_db_edit_view(
                card=row.api_card,
                variant_id=row.variant_id,
                set_code=row.set_code,
                rarity=row.rarity,
                image_id=row.image_id,
                on_save_callback=on_save,
                on_delete_callback=on_delete,
                on_add_callback=on_add,
                known_variants=all_card_rows,
                on_save_card_callback=on_save_card,
            )
            logger.info("Edit view opened successfully")
        except Exception as e:
            logger.error(f"Error opening edit view: {e}", exc_info=True)

    async def open_consolidated_view(self, row: DbEditorRow):
        card = row.api_card
        logger.info(f"Opening consolidated view for card: {card.name}")

        # Find all variants for this card from the global list (not filtered)
        # This allows seeing all variants even if filters hide them in the main view
        variants = [r for r in self.state['cards_rows'] if r.api_card.id == card.id]

        async def on_apply_art(variant_ids: List[str], new_image_id: int):
            logger.info(f"Applying art {new_image_id} to {len(variant_ids)} variants")
            count = 0
            for r in variants:
                if r.variant_id in variant_ids:
                    try:
                        success = await ygo_service.update_card_variant(
                            card_id=card.id,
                            variant_id=r.variant_id,
                            set_code=r.set_code,
                            set_rarity=r.rarity,
                            image_id=new_image_id,
                            language=self.state['language']
                        )
                    except VariantConflict as exc:
                        ui.notify(f"Skipped {r.set_code}: {exc}", type='warning')
                        continue
                    if success: count += 1

            ui.notify(f"Updated artwork for {count} variants.", type='positive')
            await self.load_data()

        async def on_add_variant(source_variants: List[DbEditorRow], new_image_id: int):
            logger.info(f"Adding {len(source_variants)} new variants with art {new_image_id}")
            count = 0
            for r in source_variants:
                # Try to resolve set name
                s_name = await ygo_service.get_set_name_by_code(r.set_code) or r.set_name or "Custom Set"

                new_variant = await ygo_service.add_card_variant(
                    card_id=card.id,
                    set_name=s_name,
                    set_code=r.set_code,
                    set_rarity=r.rarity,
                    image_id=new_image_id,
                    language=self.state['language']
                )
                if new_variant: count += 1

            ui.notify(f"Created {count} new variants.", type='positive')
            await self.load_data()

        await self.single_card_view.open_db_consolidated_view(
            card=card,
            variants=variants,
            on_apply_art=on_apply_art,
            on_add_variant=on_add_variant
        )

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
        is_local = image_manager.image_exists(img_id, high_res=True)
        initial_src = f"/images/{img_id}_high.jpg" if is_local else high_res_url
        with ui.tooltip().classes('bg-transparent shadow-none border-none p-0 overflow-visible z-[9999] max-w-none') \
                         .props('style="max-width: none" delay=1050') as tooltip:
            if initial_src:
                ui.image(initial_src).classes('w-auto h-[65vh] min-w-[1000px] object-contain rounded-lg shadow-2xl').props('fit=contain')

    def render_grid(self, items: List[DbEditorRow]):
        with ui.grid(columns='repeat(auto-fill, minmax(160px, 1fr))').classes('w-full gap-4'):
            for item in items:
                img_src = item.image_url
                shown_id = image_sync.display_image_id(item.api_card.id, item.set_code, item.rarity, item.image_id)
                if image_manager.image_exists(shown_id): img_src = f"/images/{shown_id}.jpg"

                click_handler = lambda c=item: self.open_edit_view(c)
                if self.state['main_view'] == 'consolidated':
                    click_handler = lambda c=item: self.open_consolidated_view(c)

                with ui.card().classes('collection-card w-full p-0 cursor-pointer opacity-100 border border-gray-700 hover:scale-105 transition-transform') \
                        .on('click', click_handler):
                    with ui.element('div').classes('relative w-full aspect-[2/3] bg-black'):
                        if img_src: ui.image(img_src).classes('w-full h-full object-cover')

                        if self.state['main_view'] != 'consolidated':
                            ui.label(item.set_code).classes('absolute bottom-0 right-0 bg-black/80 text-white text-[10px] px-1 font-mono rounded-tl')

                    with ui.column().classes('p-2 gap-0 w-full'):
                        ui.label(item.api_card.name).classes('text-xs font-bold truncate w-full')
                        if self.state['main_view'] != 'consolidated':
                            ui.label(f"{item.rarity}").classes('text-[10px] text-gray-400')
                        else:
                            ui.label(item.api_card.type).classes('text-[10px] text-gray-400 truncate')

                    self._setup_card_tooltip(item.api_card, specific_image_id=item.image_id)

    def render_list(self, items: List[DbEditorRow]):
        is_consolidated = self.state['main_view'] == 'consolidated'

        headers = ['Image', 'Name', 'Set', 'Rarity', 'Price']
        cols = '60px 4fr 2fr 1.5fr 1fr'

        if is_consolidated:
            headers = ['Image', 'Name', 'Type', 'Race', 'Level']
            cols = '60px 4fr 2fr 2fr 1fr'

        with ui.column().classes('w-full gap-1'):
            with ui.grid(columns=cols).classes('w-full bg-gray-800 p-2 font-bold rounded'):
                for h in headers: ui.label(h)
            for item in items:
                img_src = item.image_url
                shown_id = image_sync.display_image_id(item.api_card.id, item.set_code, item.rarity, item.image_id)
                if image_manager.image_exists(shown_id): img_src = f"/images/{shown_id}.jpg"

                click_handler = lambda c=item: self.open_edit_view(c)
                if is_consolidated:
                    click_handler = lambda c=item: self.open_consolidated_view(c)

                with ui.grid(columns=cols).classes('w-full bg-gray-900 p-1 items-center rounded hover:bg-gray-700 transition cursor-pointer') \
                        .on('click', click_handler):
                    with ui.image(img_src).classes('h-10 w-8 object-cover'):
                         self._setup_card_tooltip(item.api_card, specific_image_id=item.image_id)

                    ui.label(item.api_card.name).classes('truncate text-sm font-bold')

                    if not is_consolidated:
                        with ui.column().classes('gap-0'):
                            ui.label(item.set_code).classes('text-xs font-mono font-bold text-yellow-500')
                            ui.label(item.set_name).classes('text-xs text-gray-400 truncate')
                        ui.label(item.rarity).classes('text-xs')
                        ui.label(f"${item.set_price:.2f}").classes('text-sm text-green-400')
                    else:
                        ui.label(item.api_card.type).classes('text-xs text-gray-400')
                        ui.label(item.api_card.race).classes('text-xs text-gray-400')
                        level = str(item.api_card.level) if item.api_card.level else "-"
                        ui.label(level).classes('text-xs text-gray-400')

    @ui.refreshable
    def render_card_display(self):
        start = (self.state['page'] - 1) * self.state['page_size']

        items_source = self.state['filtered_items']
        if self.state['main_view'] == 'consolidated':
            items_source = self.state.get('consolidated_items', [])

        end = min(start + self.state['page_size'], len(items_source))
        page_items = items_source[start:end]

        if not page_items:
            ui.label('No items found.').classes('w-full text-center text-xl text-grey italic q-mt-xl')
            return

        if self.state['view_mode'] == 'grid':
            self.render_grid(page_items)
        else:
            self.render_list(page_items)

    @ui.refreshable
    def render_content(self):
        if self.state['main_view'] in ['cards', 'consolidated']:
            self.render_card_display()
        elif self.state['main_view'] == 'sets':
            self.render_set_list()
        elif self.state['main_view'] == 'set_detail':
            self.render_set_detail()

    def render_set_list(self):
        items = self.state['set_gallery_items']
        if not items:
            ui.label("No sets found.").classes('text-gray-400 p-4')
            return

        start = (self.state['page'] - 1) * self.state['page_size']
        end = min(start + self.state['page_size'], len(items))
        page_items = items[start:end]

        with ui.grid(columns='repeat(auto-fill, minmax(180px, 1fr))').classes('w-full gap-4 p-4'):
            for s in page_items:
                self.render_set_card_item(s)

    def render_set_card_item(self, set_info):
        code = set_info['code']
        name = set_info['name']
        image_url = set_info.get('image')

        async def open_detail():
            self.state['selected_set_code'] = code
            self.state['selected_set_id'] = set_info.get('id')
            self.state['main_view'] = 'set_detail'
            if hasattr(self, 'load_set_detail_data'):
                await self.load_set_detail_data(code)

            # Show pagination for set detail
            if hasattr(self, 'pagination_row'):
                self.pagination_row.set_visibility(True)

            self.render_content.refresh()
            self.render_header.refresh()

        with ui.card().classes('w-full p-0 cursor-pointer hover:scale-105 transition-transform bg-gray-900 border border-gray-700 shadow-lg').on('click', open_detail):
             with ui.element('div').classes('w-full bg-black relative flex items-center justify-center overflow-hidden').style('aspect-ratio: 2/3'):
                 if image_url:
                     ui.image(image_url).classes('h-full w-full object-contain')
                 else:
                     ui.icon('image_not_supported', color='grey')

             with ui.column().classes('p-2 gap-0 w-full'):
                 ui.label(name).classes('font-bold text-xs w-full text-white whitespace-normal leading-tight')
                 ui.label(code).classes('text-[10px] text-yellow-500 font-mono')

    def render_set_detail(self):
        code = self.state['selected_set_code']
        if not code: return

        # Find set info
        same_prefix = [s for s in self.state['set_gallery_items'] if s['code'] == code]
        info = next((s for s in same_prefix if s.get('id') == self.state['selected_set_id']), None) or next(
            (s for s in same_prefix if s.get('primary', True)), None)
        name = info['name'] if info else "Unknown Set"

        def go_back():
            self.state['main_view'] = 'sets'
            self.render_content.refresh()
            self.render_header.refresh()

        # Back link
        ui.label('← Back to Sets') \
            .classes('oy-interactive-muted text-xs font-medium cursor-pointer mb-3 transition-colors') \
            .on('click', go_back)

        # Header
        with ui.row().classes('w-full items-start gap-6 mb-6'):
            # Image
            if info and info.get('image'):
                with ui.element('div').classes('rounded-xl border border-white/10 overflow-hidden flex-none'):
                    ui.image(info['image']).classes('w-32 h-auto object-contain')

            with ui.column().classes('gap-1'):
                ui.label(name).classes('oy-h1')
                ui.label(code).classes('oy-mono text-sm oy-text-gold font-semibold')

        # Bulk Operations
        with ui.card().classes('w-full bg-gray-800 p-4 mb-4 gap-4'):
             ui.label('Edit Set Variants').classes('text-h6 text-white')
             if len(same_prefix) > 1:
                 ui.label(f"{len(same_prefix)} sets use the prefix {code}; these actions change all of them: "
                          + ", ".join(s['name'] for s in same_prefix)).classes('text-caption text-grey-5')

             with ui.row().classes('items-end gap-4'):
                 # Prefix Edit
                 prefix_input = ui.input('Set Prefix', value=code).props('dark').classes('w-32')

                 async def save_prefix():
                     old = code
                     new = prefix_input.value
                     if not new: return
                     try:
                         count = await ygo_service.bulk_update_set_prefix(old, new, self.state['language'])
                     except VariantConflict as exc:
                         shown = ", ".join(f"{c['name']} {c['set_code']}" for c in exc.conflicts[:3])
                         ui.notify(f"{exc}: {shown}. Nothing was renamed.", type='negative', multi_line=True)
                         return
                     ui.notify(f"Updated {count} variants.", type='positive')

                     self.state['selected_set_code'] = new
                     self.load_sets_data()
                     await self.load_set_detail_data(new)
                     self.render_content.refresh()

                 ui.button('Save Changes', on_click=save_prefix).props('color=secondary')

                 ui.separator().props('vertical')

                 # Add Rarity
                 rarity_select = ui.select(list(STANDARD_RARITIES), label='Rarity').props('dark').classes('w-48')

                 async def add_rarity():
                     r = rarity_select.value
                     if not r: return
                     count = await ygo_service.bulk_add_rarity_to_set(code, r, self.state['language'])
                     ui.notify(f"Added {count} variants.", type='positive')
                     await self.load_set_detail_data(code)
                     self.render_content.refresh()

                 ui.button('Add Variant', on_click=add_rarity).props('color=secondary')

                 ui.space()

                 # Delete Set
                 async def delete_set():
                     with ui.dialog() as d, ui.card():
                         ui.label(f"Delete all cards in set {code}?").classes('text-lg font-bold')
                         ui.label("This action cannot be undone.")
                         with ui.row().classes('w-full justify-end'):
                             ui.button('Cancel', on_click=d.close).props('flat')
                             async def do_del():
                                 d.close()
                                 count = await ygo_service.bulk_delete_set(code, self.state['language'])
                                 ui.notify(f"Deleted {count} variants.", type='positive')

                                 self.state['main_view'] = 'sets'
                                 self.load_sets_data()
                                 self.render_content.refresh()
                                 self.render_header.refresh()
                             ui.button('Delete', on_click=do_del).props('color=negative')
                     d.open()

                 ui.button('Delete Set', icon='delete', on_click=delete_set).props('color=negative flat')

        # Grid
        all_rows = self.state.get('set_detail_rows', [])

        start = (self.state['page'] - 1) * self.state['page_size']
        end = min(start + self.state['page_size'], len(all_rows))
        rows = all_rows[start:end]

        if not rows:
            ui.label("No cards found in this set.").classes('text-gray-400')
        else:
            self.render_grid(rows)

    @ui.refreshable
    def render_header(self):
        # View Toggle
        def switch_main_view(mode):
            self.state['main_view'] = mode
            if mode == 'sets':
                self.load_sets_data()
            elif mode == 'cards':
                self.state['selected_set_code'] = None
                self.update_pagination()
                self.update_pagination_labels()

            if hasattr(self, 'pagination_row'):
                self.pagination_row.set_visibility(mode in ['cards', 'sets', 'set_detail', 'consolidated'])

            self.render_content.refresh()
            self.render_header.refresh()

        with ui.row().classes('w-full items-end justify-between q-mb-md'):
            page_header('Database Editor', 'Fix data, add custom cards, manage sets directly.')

            with ui.button_group():
                is_cards = self.state['main_view'] == 'cards'
                is_consolidated = self.state['main_view'] == 'consolidated'
                is_sets = self.state['main_view'] in ['sets', 'set_detail']
                ui.button('Cards', on_click=lambda: switch_main_view('cards')).props('unelevated color=secondary' if is_cards else 'outline color=grey-5')
                ui.button('Consolidated', on_click=lambda: switch_main_view('consolidated')).props('unelevated color=secondary' if is_consolidated else 'outline color=grey-5')
                ui.button('Sets', on_click=lambda: switch_main_view('sets')).props('unelevated color=secondary' if is_sets else 'outline color=grey-5')

        with ui.row().classes('w-full items-center gap-4 q-mb-md'):
            if self.state['main_view'] in ['cards', 'consolidated']:
                async def on_search(e):
                    self.state['search_text'] = e.value
                    await self.apply_filters()

                with ui.input(placeholder='Search Cards...', on_change=on_search) \
                    .props('debounce=300 icon=search').classes('w-64') as i:
                    i.value = self.state['search_text']
                    ui.tooltip('Search by card name, set code, etc.')

                async def on_sort_change(e):
                    self.state['sort_by'] = e.value
                    if e.value != 'Name': self.state['sort_descending'] = True
                    else: self.state['sort_descending'] = False
                    persistence.save_ui_state({'db_editor_sort_by': e.value, 'db_editor_sort_descending': self.state['sort_descending']})
                    self.render_header.refresh()
                    await self.apply_filters()

                with ui.row().classes('items-center gap-1'):
                    with ui.select(['Name', 'ATK', 'DEF', 'Level', 'Newest', 'Price', 'Set Code'], value=self.state['sort_by'], label='Sort',
                            on_change=on_sort_change).classes('w-32'): pass

                    async def toggle_sort():
                        self.state['sort_descending'] = not self.state['sort_descending']
                        persistence.save_ui_state({'db_editor_sort_descending': self.state['sort_descending']})
                        self.render_header.refresh()
                        await self.apply_filters()

                    icon = 'arrow_downward' if self.state.get('sort_descending') else 'arrow_upward'
                    ui.button(icon=icon, on_click=toggle_sort).props('flat round dense color=white')

                ui.separator().props('vertical')

                with ui.button_group():
                    is_grid = self.state['view_mode'] == 'grid'
                    with ui.button(icon='grid_view', on_click=lambda: self.switch_view_mode('grid')).props('unelevated color=secondary' if is_grid else 'outline color=grey-5'): pass
                    with ui.button(icon='list', on_click=lambda: self.switch_view_mode('list')).props('outline color=grey-5' if is_grid else 'unelevated color=secondary'): pass

                ui.space()
                ui.button('+ New Card Info', on_click=self.show_yugipedia_import_dialog).props('color=green icon=add')
                ui.button('Import Pricing Info', on_click=self.show_pricing_import_dialog).props('color=purple icon=euro')
                ui.button('Update Prices', on_click=self.auto_update_prices).props('color=blue icon=sync')
                ui.button(icon='filter_list', on_click=self.filter_dialog.open).props('color=secondary size=lg')

            else:
                # Sets View Header Controls
                if self.state['main_view'] == 'sets':
                    async def on_set_search(e):
                        self.state['sets_search_query'] = e.value
                        self.load_sets_data()

                    ui.input(placeholder='Search Sets...', on_change=on_set_search) \
                        .bind_value(self.state, 'sets_search_query').props('debounce=300 icon=search dark clearable').classes('w-64')


    def show_pricing_import_dialog(self):
        from src.services.pricing_service import pricing_service
        from src.services.pricing_sync_helper import (
            PricingSyncHelper,
            SOURCE_CARDMARKET_URL,
            SOURCE_LOCAL_FILE,
            SOURCE_PRICE_GUIDE,
            SOURCE_YGOPRODECK,
        )
        from src.services.ygo_api import ygo_service
        import datetime

        dialog_state = {
            'source': SOURCE_YGOPRODECK,
            'import_daily': True,
            'import_offers': True,
            'overwrite_existing': True,
            'url_input': '',
            'price_guide_file': None,
            'catalog_file': None,
            'local_files': [],
            'offers_date': datetime.datetime.now().strftime('%Y-%m-%d'),
            'running': False,
            'status_text': '',
            'outcome': None,
        }

        async def _read_upload_bytes(e):
            if hasattr(e, 'file'):
                data = await e.file.read()
                fname = e.file.name
            elif hasattr(e, 'content'):
                data = e.content.read()
                fname = getattr(e, 'name', 'unknown')
                if asyncio.iscoroutine(data):
                    data = await data
            else:
                return None, 'unknown'
            return data, fname

        with ui.dialog() as dialog, ui.card().classes('w-full max-w-4xl bg-gray-900 border border-gray-700 p-5'):
            with ui.row().classes('w-full items-center justify-between mb-3'):
                with ui.column().classes('gap-0'):
                    ui.label("Import & Sync Pricing").classes('text-h6 text-white')
                    ui.label(
                        "Sync from YGOPRODeck, import Cardmarket Price Guide JSON/CSV, upload local price files, or fetch a URL with 403 fallback guidance."
                    ).classes('text-xs text-gray-400')
                ui.button(icon='close', on_click=dialog.close).props('flat round dense color=grey-4')

            @ui.refreshable
            def render_pricing_dialog():
                # Source selector
                source_options = {
                    SOURCE_YGOPRODECK: 'YGOPRODeck Sync (Recommended)',
                    SOURCE_PRICE_GUIDE: 'Cardmarket Price Guide (JSON/CSV)',
                    SOURCE_LOCAL_FILE: 'Local File (JSON / CSV / HTML)',
                    SOURCE_CARDMARKET_URL: 'Cardmarket URL (Direct Fetch)',
                }
                ui.toggle(
                    source_options,
                    value=dialog_state['source'],
                    on_change=lambda e: (
                        dialog_state.update({'source': e.value, 'outcome': None}),
                        render_pricing_dialog.refresh(),
                    ),
                ).props('dark dense no-caps toggle-color=purple').classes('mb-3')

                with ui.row().classes('w-full gap-4 items-center mb-3 flex-wrap'):
                    ui.input('Snapshot Date (YYYY-MM-DD)', placeholder='2026-01-01').bind_value(
                        dialog_state, 'offers_date'
                    ).props('dark dense outlined').classes('w-56')
                    if dialog_state['source'] == SOURCE_YGOPRODECK:
                        ui.checkbox('Overwrite existing date prices', value=dialog_state['overwrite_existing']).bind_value(
                            dialog_state, 'overwrite_existing'
                        ).props('dark dense')
                    elif dialog_state['source'] in (SOURCE_LOCAL_FILE, SOURCE_CARDMARKET_URL):
                        ui.checkbox('Import Daily Prices', value=dialog_state['import_daily']).bind_value(
                            dialog_state, 'import_daily'
                        ).props('dark dense')
                        ui.checkbox('Import Offers', value=dialog_state['import_offers']).bind_value(
                            dialog_state, 'import_offers'
                        ).props('dark dense')

                # Source-specific inputs
                if dialog_state['source'] == SOURCE_YGOPRODECK:
                    with ui.card().classes('w-full p-4 bg-gray-950 border border-gray-700'):
                        ui.label('YGOPRODeck API / Cache Price Sync').classes('text-sm font-bold text-white')
                        ui.label(
                            'Populates daily variant pricing from YGOPRODeck set prices and Cardmarket/TCGPlayer fallback prices without hitting Cardmarket bot protection.'
                        ).classes('text-xs text-gray-400 mt-1')

                elif dialog_state['source'] == SOURCE_PRICE_GUIDE:
                    with ui.card().classes('w-full p-4 bg-gray-950 border border-gray-700 flex flex-col gap-3'):
                        ui.label('Cardmarket Price Guide JSON / CSV').classes('text-sm font-bold text-white')
                        ui.label(
                            'Upload official price_guide_6.json or CSV export, plus optional products_singles_6.json catalog for idProduct resolution.'
                        ).classes('text-xs text-gray-400')

                        async def on_pg_upload(e):
                            data, fname = await _read_upload_bytes(e)
                            if data:
                                dialog_state['price_guide_file'] = {'name': fname, 'content': data}
                                ui.notify(f"Loaded Price Guide: {fname}", type='info')
                                render_pricing_dialog.refresh()

                        async def on_cat_upload(e):
                            data, fname = await _read_upload_bytes(e)
                            if data:
                                dialog_state['catalog_file'] = {'name': fname, 'content': data}
                                ui.notify(f"Loaded Products Catalog: {fname}", type='info')
                                render_pricing_dialog.refresh()

                        ui.upload(
                            on_upload=on_pg_upload,
                            auto_upload=True,
                            label=f"Price Guide File ({dialog_state['price_guide_file']['name'] if dialog_state['price_guide_file'] else 'JSON / CSV'})",
                        ).props('accept=".json,.csv" dark').classes('w-full')
                        ui.upload(
                            on_upload=on_cat_upload,
                            auto_upload=True,
                            label=f"Optional Products Catalog ({dialog_state['catalog_file']['name'] if dialog_state['catalog_file'] else 'products_singles_6.json'})",
                        ).props('accept=".json" dark').classes('w-full')

                elif dialog_state['source'] == SOURCE_LOCAL_FILE:
                    with ui.card().classes('w-full p-4 bg-gray-950 border border-gray-700 flex flex-col gap-2'):
                        ui.label('Upload Local Pricing Files (JSON, CSV, or Saved Cardmarket HTML)').classes(
                            'text-sm font-bold text-white'
                        )

                        async def on_local_upload(e):
                            data, fname = await _read_upload_bytes(e)
                            if data:
                                dialog_state['local_files'].append({'name': fname, 'content': data})
                                ui.notify(f"Queued {fname}", type='info')
                                render_pricing_dialog.refresh()

                        ui.upload(
                            on_upload=on_local_upload,
                            multiple=True,
                            auto_upload=True,
                            label='Drop JSON, CSV, or saved HTML pricing files',
                        ).props('accept=".json,.csv,.html,.htm" dark').classes('w-full')
                        if dialog_state['local_files']:
                            ui.label(
                                f"Queued {len(dialog_state['local_files'])} file(s): "
                                + ", ".join(f['name'] for f in dialog_state['local_files'][:5])
                            ).classes('text-xs text-green-300')

                elif dialog_state['source'] == SOURCE_CARDMARKET_URL:
                    with ui.card().classes('w-full p-4 bg-gray-950 border border-gray-700 flex flex-col gap-2'):
                        ui.label('Direct Cardmarket Product URL').classes('text-sm font-bold text-white')
                        ui.input(
                            'Cardmarket Product URL',
                            placeholder='https://www.cardmarket.com/en/YuGiOh/Products/Singles/...',
                        ).bind_value(dialog_state, 'url_input').props('dark dense outlined').classes('w-full')
                        ui.label(
                            'Note: Cardmarket frequently returns HTTP 403 / Cloudflare challenges to automated requests. If blocked, use the one-click fallback below.'
                        ).classes('text-xs text-amber-300')

                # Progress / Status Indicator
                if dialog_state['running']:
                    with ui.row().classes('w-full items-center gap-3 mt-3'):
                        ui.spinner(size='sm', color='purple')
                        ui.label(dialog_state['status_text'] or 'Syncing prices...').classes('text-sm text-purple-200')
                    ui.linear_progress().props('indeterminate color=purple').classes('w-full')

                # Structured Outcome / Actionable HTTP 403 Fallback Banner
                outcome = dialog_state['outcome']
                if outcome is not None:
                    if outcome.ok:
                        with ui.card().classes('w-full p-3 mt-3 bg-green-950/60 border border-green-600/70'):
                            ui.label(outcome.message).classes('text-sm font-bold text-green-300')
                    elif outcome.is_cardmarket_403:
                        with ui.card().classes('w-full p-4 mt-3 bg-amber-950/60 border border-amber-500/80'):
                            ui.label('Cardmarket Returned HTTP 403 Forbidden (Bot / Cloudflare Protection)').classes(
                                'text-sm font-bold text-amber-200'
                            )
                            ui.label(outcome.message).classes('text-xs text-amber-100 mt-1')
                            with ui.row().classes('w-full gap-2 mt-3 flex-wrap'):
                                ui.button(
                                    'Switch to YGOPRODeck Sync',
                                    icon='sync',
                                    on_click=lambda: (
                                        dialog_state.update({'source': SOURCE_YGOPRODECK, 'outcome': None}),
                                        render_pricing_dialog.refresh(),
                                    ),
                                ).props('color=positive dense unelevated')
                                ui.button(
                                    'Import Price Guide JSON',
                                    icon='upload_file',
                                    on_click=lambda: (
                                        dialog_state.update({'source': SOURCE_PRICE_GUIDE, 'outcome': None}),
                                        render_pricing_dialog.refresh(),
                                    ),
                                ).props('color=purple dense outline')
                    else:
                        with ui.card().classes('w-full p-3 mt-3 bg-red-950/60 border border-red-600/70'):
                            ui.label(outcome.message or 'Pricing sync failed.').classes('text-sm font-bold text-red-200')

                async def run_sync():
                    if dialog_state['running']:
                        return
                    dialog_state['running'] = True
                    dialog_state['outcome'] = None
                    dialog_state['status_text'] = 'Loading card database...'
                    render_pricing_dialog.refresh()

                    try:
                        cards = await ygo_service.load_card_database("en")
                        src = dialog_state['source']
                        snap = dialog_state['offers_date'] or None

                        if src == SOURCE_YGOPRODECK:
                            dialog_state['status_text'] = 'Refreshing prices from YGOPRODeck...'
                            render_pricing_dialog.refresh()
                            res = await run.io_bound(
                                lambda: PricingSyncHelper.sync_from_ygoprodeck(
                                    pricing_service,
                                    ygo_service,
                                    language="en",
                                    snapshot_date=snap,
                                    cards=cards,
                                    overwrite=bool(dialog_state['overwrite_existing']),
                                )
                            )
                            dialog_state['outcome'] = res

                        elif src == SOURCE_PRICE_GUIDE:
                            pg = dialog_state['price_guide_file']
                            if not pg:
                                ui.notify('Please upload a Price Guide JSON or CSV file first.', type='warning')
                                return
                            cat = dialog_state['catalog_file']
                            dialog_state['status_text'] = f"Importing Price Guide '{pg['name']}'..."
                            render_pricing_dialog.refresh()
                            res = await run.io_bound(
                                lambda: PricingSyncHelper.import_price_guide(
                                    pricing_service,
                                    pg['content'],
                                    pg['name'],
                                    ygo_service,
                                    products_catalog=cat['content'] if cat else None,
                                    snapshot_date=snap,
                                )
                            )
                            dialog_state['outcome'] = res

                        elif src == SOURCE_LOCAL_FILE:
                            if not dialog_state['local_files']:
                                ui.notify('Please upload at least one local pricing file.', type='warning')
                                return
                            total_updated = 0
                            total_unmatched = 0
                            all_errors = []
                            for idx, lf in enumerate(dialog_state['local_files'], start=1):
                                dialog_state['status_text'] = f"Importing {idx}/{len(dialog_state['local_files'])}: {lf['name']}..."
                                render_pricing_dialog.refresh()
                                file_res = await run.io_bound(
                                    lambda f=lf: PricingSyncHelper.import_local_file(
                                        pricing_service,
                                        f['content'],
                                        f['name'],
                                        ygo_service,
                                        snapshot_date=snap,
                                        save_daily=bool(dialog_state['import_daily']),
                                        save_offers=bool(dialog_state['import_offers']),
                                    )
                                )
                                total_updated += file_res.updated_variants
                                total_unmatched += file_res.unmatched
                                all_errors.extend(file_res.errors)
                            from src.services.pricing_sync_helper import PricingSyncOutcome
                            dialog_state['outcome'] = PricingSyncOutcome(
                                ok=(total_updated > 0 and not all_errors),
                                source=SOURCE_LOCAL_FILE,
                                updated_variants=total_updated,
                                matched=total_updated,
                                unmatched=total_unmatched,
                                snapshot_date=snap or '',
                                message=(
                                    f"Imported {total_updated} variant(s) from {len(dialog_state['local_files'])} file(s)"
                                    + (f" ({total_unmatched} unmatched)." if total_unmatched else ".")
                                ),
                                errors=all_errors,
                            )

                        elif src == SOURCE_CARDMARKET_URL:
                            url = (dialog_state['url_input'] or '').strip()
                            if not url:
                                ui.notify('Please enter a Cardmarket URL.', type='warning')
                                return
                            dialog_state['status_text'] = 'Fetching Cardmarket URL...'
                            render_pricing_dialog.refresh()
                            res = await PricingSyncHelper.fetch_and_import_url(
                                pricing_service,
                                url,
                                ygo_service,
                                snapshot_date=snap,
                                save_daily=bool(dialog_state['import_daily']),
                                save_offers=bool(dialog_state['import_offers']),
                            )
                            dialog_state['outcome'] = res

                        if dialog_state['outcome'] and dialog_state['outcome'].ok:
                            ui.notify(dialog_state['outcome'].message, type='positive')
                            await self.load_data()
                        elif dialog_state['outcome'] and dialog_state['outcome'].is_cardmarket_403:
                            ui.notify('Cardmarket returned HTTP 403 — use YGOPRODeck or Price Guide JSON fallback.', type='warning', timeout=8000)
                    except Exception as exc:
                        logger.error("Pricing sync error: %s", exc)
                        ui.notify(f"Pricing sync failed: {exc}", type='negative')
                    finally:
                        dialog_state['running'] = False
                        dialog_state['status_text'] = ''
                        render_pricing_dialog.refresh()

                with ui.row().classes('w-full justify-end gap-3 mt-4'):
                    ui.button('Close', on_click=dialog.close).props('flat color=grey-4')
                    sync_btn = ui.button('Run Pricing Sync', icon='sync', on_click=run_sync).props('color=purple unelevated')
                    if dialog_state['running']:
                        sync_btn.disable()

            render_pricing_dialog()

        dialog.open()

    def show_yugipedia_import_dialog(self):
        from src.services.yugipedia_service import yugipedia_service

        with ui.dialog() as dialog, ui.card().classes('w-full max-w-4xl bg-gray-900 border border-gray-700'):
            ui.label("Import Card from Yugipedia").classes('text-h6 text-white mb-4')

            # Step 1: URL Input
            url_input = ui.input("Yugipedia URL", placeholder="https://yugipedia.com/wiki/Stardust_Dragon") \
                .classes('w-full mb-4').props('dark clearable')

            # Preview Area
            preview_container = ui.column().classes('w-full gap-4')
            preview_container.set_visibility(False)

            # State for preview
            preview_data = {"card": None, "sets": []}

            # Set Selection State: Set of indices (or codes)
            selected_indices = set()

            def toggle_set(index: int, value: bool):
                if value:
                    selected_indices.add(index)
                else:
                    selected_indices.discard(index)

            async def fetch_preview():
                url = url_input.value
                if not url: return

                ui.notify("Fetching data...", type='info')
                data = await yugipedia_service.get_card_details(url)

                if not data:
                    ui.notify("Failed to fetch card details. Check URL.", type='negative')
                    return

                preview_data["card"] = data
                preview_data["sets"] = data.get("sets", [])

                # Render Preview
                preview_container.clear()
                preview_container.set_visibility(True)

                with preview_container:
                    # Card Stats
                    with ui.row().classes('w-full gap-4 items-start'):
                         with ui.column().classes('gap-1'):
                             ui.label(data['name']).classes('text-h5 font-bold text-white')

                             type_str = data.get('type', 'Unknown Type')
                             ui.label(type_str).classes('text-yellow-500 font-mono')

                             # ID Display
                             if data.get('database_id'):
                                 ui.label(f"ID: {data['database_id']}").classes('text-xs text-gray-500 font-mono')

                             # Conditional Stats Display
                             is_monster = "Monster" in type_str or "Token" in type_str
                             is_link = "Link" in type_str

                             if is_monster:
                                 atk = data.get('atk')
                                 def_ = data.get('def')
                                 if is_link:
                                     ui.label(f"ATK: {atk} / Link-{data.get('linkval', '?')}").classes('text-gray-300 font-bold')
                                     if data.get('linkmarkers'):
                                         arrows = ", ".join(data['linkmarkers'])
                                         ui.label(f"Arrows: {arrows}").classes('text-xs text-blue-400')
                                 else:
                                     ui.label(f"ATK: {atk} / DEF: {def_}").classes('text-gray-300 font-bold')
                                     level = data.get('level')
                                     if level:
                                         lbl = "Rank" if "XYZ" in type_str else "Level"
                                         ui.label(f"{lbl}: {level}").classes('text-gray-400 text-sm')

                                 ui.label(f"Attribute: {data.get('attribute')} | Race: {data.get('race')}").classes('text-gray-400 text-sm')
                             else:
                                 # Spell/Trap
                                 ui.label(f"Property: {data.get('race') or 'Normal'}").classes('text-gray-300')

                         with ui.column().classes('flex-grow'):
                             ui.markdown(f"**Description:**\n{data.get('desc')}").classes('text-gray-300 text-sm italic')

                    ui.separator().classes('my-2')

                    # Sets Table
                    ui.label("English Sets found:").classes('text-lg font-bold mb-2')

                    # Default all checked
                    selected_indices.clear()
                    for i in range(len(preview_data["sets"])): selected_indices.add(i)

                    with ui.scroll_area().classes('h-64 w-full border border-gray-700 rounded p-2'):
                         with ui.grid(columns='auto 1fr 1fr 1fr').classes('w-full items-center gap-2'):
                             ui.label("Add")
                             ui.label("Code")
                             ui.label("Name")
                             ui.label("Rarity")

                             for i, s in enumerate(preview_data["sets"]):
                                 ui.checkbox(value=True).on('change', lambda e, idx=i: toggle_set(idx, getattr(e, 'args', getattr(e, 'value', None))))
                                 ui.label(s['set_code']).classes('font-mono text-yellow-500')
                                 ui.label(s['set_name']).classes('truncate')
                                 ui.label(s['set_rarity']).classes('text-gray-400')

            ui.button("Preview", on_click=fetch_preview).props('color=secondary').classes('w-full')

            with preview_container:
                 pass # Placeholder for initial render

            # Actions
            with ui.row().classes('w-full justify-end gap-4 mt-4'):
                ui.button("Cancel", on_click=dialog.close).props('flat')

                async def confirm_add():
                    if not preview_data["card"]: return

                    selected_sets = [preview_data["sets"][i] for i in selected_indices]

                    ui.notify("Importing...", type='info')
                    lang = self.state['language'].lower() if self.state['language'] else 'en'
                    success, msg = await ygo_service.import_from_yugipedia(
                        preview_data["card"],
                        selected_sets,
                        language=lang
                    )

                    if success:
                        ui.notify(msg, type='positive')
                        dialog.close()
                        await self.load_data()
                    else:
                         ui.notify(f"Error: {msg}", type='negative')

                ui.button("Add Info", on_click=confirm_add).props('color=green')

        dialog.open()



    async def auto_update_prices(self):
        from src.services.pricing_service import pricing_service
        from src.services.ygo_api import ygo_service
        from src.core.utils import generate_variant_id
        import datetime
        import asyncio
        import random

        dialog_state = {
            'is_running': True,
            'current_card': 'Initializing...',
            'progress': 0.0,
            'results': [], # List of dicts: {'name': str, 'status': str, 'reason': str}
        }

        dialog = ui.dialog().classes('w-full max-w-2xl bg-gray-900 border border-gray-700')
        with dialog, ui.card().classes('w-full'):
            ui.label("Auto-Updating Prices").classes('text-h6 text-white mb-4')

            status_label = ui.label(dialog_state['current_card']).classes('text-gray-300 mb-2')
            progress_bar = ui.linear_progress(value=0).props('color=purple')

            ui.separator().classes('mt-4 mb-4')

            # Use an html element for fast updating of many lines without re-creating ui elements
            results_html = ui.html('<div class="text-gray-400">Waiting to start...</div>').classes('w-full h-64 overflow-y-auto bg-gray-800 p-2 rounded text-sm')

            fallback_banner = ui.card().classes('w-full p-3 mt-3 bg-amber-950/60 border border-amber-500/80')
            fallback_banner.set_visibility(False)
            with fallback_banner:
                ui.label('Cardmarket Returned HTTP 403 Forbidden (Bot / Cloudflare Protection)').classes('text-sm font-bold text-amber-200')
                ui.label(
                    'Direct URL scraping was blocked. Run YGOPRODeck Fallback Sync or open Import Pricing Info to load a Cardmarket Price Guide JSON.'
                ).classes('text-xs text-amber-100')

                async def run_ygoprodeck_fallback():
                    from src.services.pricing_sync_helper import PricingSyncHelper
                    update_ui('Running YGOPRODeck fallback sync...', 0.5)
                    cards_en = await ygo_service.load_card_database("en")
                    out = await run.io_bound(
                        lambda: PricingSyncHelper.sync_from_ygoprodeck(
                            pricing_service,
                            ygo_service,
                            language="en",
                            cards=cards_en,
                        )
                    )
                    dialog_state['results'].append({'name': 'YGOPRODeck Fallback', 'status': 'Updated', 'reason': out.message})
                    update_ui(out.message, 1.0)
                    ui.notify(out.message, type='positive')
                    await self.load_data()

                ui.button('Run YGOPRODeck Fallback Sync', icon='sync', on_click=run_ygoprodeck_fallback).props('color=positive dense unelevated').classes('mt-2')

            close_btn = ui.button('Close', on_click=dialog.close).props('color=secondary').classes('mt-4 w-full')
            close_btn.set_visibility(False)

        dialog.open()

        def update_ui(card_name, progress_val):
            from src.services.pricing_sync_helper import format_price_update_results_html
            status_label.set_text(card_name)
            progress_bar.set_value(progress_val)
            results_html.set_content(format_price_update_results_html(dialog_state['results']))

        # Load all cards
        cards = await ygo_service.load_card_database("en")

        # Collect variants with URLs
        variants_to_check = []
        for card in cards:
            for variant in card.card_sets:
                if variant.cardmarket_url:
                    variants_to_check.append({
                        'card': card,
                        'variant': variant
                    })

        total_variants = len(variants_to_check)
        if total_variants == 0:
            dialog_state['results'].append({'name': 'System', 'status': 'Skipped', 'reason': 'No cards with Cardmarket URLs found.'})
            update_ui('Finished', 1.0)
            close_btn.set_visibility(True)
            return

        now = datetime.datetime.now()
        html_date = now.strftime("%Y-%m-%d")

        for idx, item in enumerate(variants_to_check):
            card = item['card']
            variant = item['variant']
            card_id_str = str(card.id)
            variant_id = generate_variant_id(card.id, variant.set_code, variant.set_rarity, variant.image_id, variant.set_name)

            display_name = f"{card.name} ({variant.set_code} - {variant.set_rarity})"
            update_ui(f"Checking: {display_name}", idx / total_variants)

            # Check existing price date
            needs_update = True

            if card_id_str in pricing_service.daily_pricing and variant_id in pricing_service.daily_pricing[card_id_str]:
                cm_data = pricing_service.daily_pricing[card_id_str][variant_id].get('cardmarket', {})
                if cm_data:
                    # Find newest date
                    try:
                        newest_date_str = max(cm_data.keys())
                        newest_date = datetime.datetime.strptime(newest_date_str, "%Y-%m-%d")
                        days_diff = (now - newest_date).days
                        if days_diff <= 5:
                            needs_update = False
                            dialog_state['results'].append({'name': display_name, 'status': 'Skipped', 'reason': f'Recent price ({days_diff} days old)'})
                    except Exception as e:
                        pass

            if needs_update:
                update_ui(f"Fetching: {display_name}", idx / total_variants)

                success = False
                last_error_reason = 'Failed to fetch after retries'
                retries = 2
                for attempt in range(retries + 1):
                    try:
                        fetch_res = await pricing_service.fetch_html_from_url(variant.cardmarket_url)
                        html_text = fetch_res.html if hasattr(fetch_res, 'html') else fetch_res
                        if fetch_res and html_text and "No items found" not in html_text: # basic validation
                            def _parse_and_save_html(
                                _html=html_text,
                                _cid=card_id_str,
                                _vid=variant_id,
                                _date=html_date,
                            ):
                                parsed = pricing_service.parse_cardmarket_html(_html)
                                if parsed:
                                    pricing_service.save_pricing_data(
                                        card_id=_cid,
                                        variant_id=_vid,
                                        html_date=_date,
                                        parsed_data=parsed,
                                        save_daily=True,
                                        save_offers=True,
                                        ygo_service=None,
                                    )
                                    return True
                                return False

                            saved = await run.io_bound(_parse_and_save_html)
                            if saved:
                                success = True
                                dialog_state['results'].append({'name': display_name, 'status': 'Updated', 'reason': 'Fetched new data'})
                                break
                        elif hasattr(fetch_res, 'error_code') and fetch_res.error_code in ('HTTP_403_BLOCKED', 'CLOUDFLARE_CHALLENGE'):
                            last_error_reason = fetch_res.message or 'HTTP 403 Forbidden (Cardmarket blocked direct scraping)'
                            fallback_banner.set_visibility(True)
                            dialog_state['results'].append({'name': display_name, 'status': 'Error', 'reason': last_error_reason})
                            update_ui('Blocked by Cardmarket HTTP 403 — use YGOPRODeck or Price Guide JSON fallback', 1.0)
                            close_btn.set_visibility(True)
                            return
                        elif hasattr(fetch_res, 'message') and fetch_res.message:
                            last_error_reason = fetch_res.message
                    except Exception as e:
                        last_error_reason = str(e)
                        logger.error(f"Error fetching {variant.cardmarket_url}: {e}")

                    if attempt < retries:
                        await asyncio.sleep(random.uniform(1.5, 3.0)) # Wait before retry

                if not success:
                    dialog_state['results'].append({'name': display_name, 'status': 'Error', 'reason': last_error_reason})

                # Sleep to avoid bans
                await asyncio.sleep(random.uniform(1.0, 2.0))

        update_ui('Finished', 1.0)
        close_btn.set_visibility(True)

    def switch_view_mode(self, mode):


        self.state['view_mode'] = mode
        persistence.save_ui_state({'db_editor_view_mode': mode})
        self.render_card_display.refresh()
        self.render_header.refresh()

    async def render_migration_banner(self):
        """Overlay migration status: pending/deferred, or a report with items to review."""
        lang = (self.state.get('language') or 'en').lower()
        status = await run.io_bound(ygo_service.migration_status, lang)
        self.migration_banner.clear()
        with self.migration_banner:
            if status.get('overlay_error'):
                ui.label(f"Local catalog edits file problem: {status['overlay_error']}. Refreshing is blocked "
                         "until it is fixed.").classes('text-red-4 text-sm').props('data-testid="overlay-error"')
            if status['status'] in ('pending', 'deferred') and status.get('has_database'):
                text = "Saving your earlier catalog edits for future refreshes: waiting for the card database download"
                if status['status'] == 'deferred':
                    text += f" (last error: {status.get('last_error')}). Retrying automatically."
                ui.label(text).classes('text-amber-4 text-sm').props('data-testid="migration-pending"')
            elif status['status'] == 'failed' and status.get('has_database'):
                ui.label(f"Saving your earlier catalog edits failed: {status.get('last_error')}. It runs again at "
                         "the next start.").classes('text-red-4 text-sm').props('data-testid="migration-failed"')
            elif status['status'] == 'done' and status.get('report_available'):
                count = status.get('needs_review') or 0
                if not count:
                    return
                with ui.row().classes('items-center gap-3').props('data-testid="migration-review"'):
                    noun = 'item' if count == 1 else 'items'
                    ui.label(f"Earlier catalog edits were kept ({status.get('operations_added', 0)} entries); "
                             f"{count} {noun} to review.").classes('text-sm')
                    ui.button('View report', icon='fact_check',
                              on_click=lambda: self.show_migration_report(lang)).props('outline dense color=grey-4')

    async def show_migration_report(self, lang: str):
        report = await run.io_bound(ygo_service.migration_report, lang)
        if not report:
            ui.notify('No migration report.', type='info')
            return
        items = report.get('items') or {}
        labels = {
            'field_edits': 'Text and field differences (may be upstream errata; kept as local edits)',
            'custom_cards': 'Custom cards', 'variant_adds': 'Added variants', 'variant_edits': 'Edited variants',
            'missing_locally': 'Fields empty locally (not kept: they follow upstream)',
            # Reports from before decision D2 (never written by this version).
            'variant_deletes': 'Printings missing locally (kept deleted)',
            'card_deletes': 'Cards missing locally (kept deleted)',
        }
        possible = items.get('possible_deletions') or []
        selected: set = set()
        LIMIT = 500

        async def act(action: str, ids):
            try:
                result = await ygo_service.resolve_possible_deletions(ids, action, lang)
            except (KeyError, ValueError) as exc:
                ui.notify(str(exc), type='warning')
                return
            ui.notify(f"{action.capitalize()}: {result['changed']} possible deletions.", type='positive')
            dialog.close()
            await self.render_migration_banner()
            await self.show_migration_report(lang)

        async def forget(card_id: int):
            try:
                ok = await ygo_service.forget_card_edits(card_id, 'fields', lang)
            except ValueError as exc:
                ui.notify(str(exc), type='warning')
                return
            ui.notify('Local text edit dropped; the next refresh restores the upstream text.' if ok
                      else 'No kept edit left for this card.', type='info')
            await self.render_migration_banner()

        self.report_host.clear()
        with self.report_host, ui.dialog() as dialog, ui.card().classes('w-[60rem] max-w-full'):
            ui.label('Catalog migration report').classes('text-h6')
            ui.label(f"Copy of the database before migration: data/{report.get('pre_migration_copy') or '-'}; "
                     f"report file: data/db/pre_overlay/migration_report_{lang}.json.").classes('text-xs text-grey')
            with ui.scroll_area().classes('h-[60vh] w-full'):
                if possible:
                    states = {st: sum(1 for r in possible if r.get('state', 'pending') == st)
                              for st in ('pending', 'applied', 'dismissed')}
                    with ui.expansion(f"Possible deletions: {states['pending']} to decide, {states['applied']} applied, "
                                      f"{states['dismissed']} dismissed", value=bool(states['pending'])).classes('w-full'):
                        ui.label("In the card database but not in your old file. Usually they are just newer than your "
                                 "last download, so nothing was hidden. Apply only what you deleted on purpose.") \
                            .classes('text-xs text-grey')
                        with ui.row().classes('gap-2 q-my-sm'):
                            ui.button('Apply selected', icon='visibility_off',
                                      on_click=lambda: act('apply', sorted(selected))).props('unelevated color=negative dense')
                            ui.button('Dismiss selected', icon='done',
                                      on_click=lambda: act('dismiss', sorted(selected))).props('unelevated color=secondary dense')
                            ui.button('Undo selected', icon='undo',
                                      on_click=lambda: act('undo', sorted(selected))).props('outline color=grey-4 dense')
                            ui.button('Undo all applied', icon='restore',
                                      on_click=lambda: act('undo', [r['id'] for r in possible
                                                                    if r.get('state') == 'applied'])) \
                                .props('outline color=grey-4 dense')
                        for row in possible[:LIMIT]:
                            if row['kind'] == 'card':
                                detail = f"whole card, {len(row.get('printings') or [])} printings"
                                date = ', '.join(row.get('set_dates') or []) or 'no date'
                            else:
                                detail = f"{row['set_code']} {row['set_rarity']}"
                                date = row.get('set_date') or 'no date'
                            with ui.row().classes('items-center gap-2 no-wrap'):
                                ui.checkbox(on_change=lambda e, rid=row['id']: (
                                    selected.add(rid) if e.value else selected.discard(rid))).props('dense')
                                ui.label(f"{row['name']} ({row['card_id']}): {detail}, {date}").classes('text-sm')
                                state = row.get('state', 'pending')
                                color = {'applied': 'red-4', 'dismissed': 'grey-5'}.get(state, 'amber-4')
                                ui.label(state).classes(f'text-xs text-{color}')
                        if len(possible) > LIMIT:
                            ui.label(f"... and {len(possible) - LIMIT} more: use POST "
                                     "/api/v1/db/overlay/migration/possible-deletions").classes('text-xs')
                for kind, label in labels.items():
                    rows = items.get(kind) or []
                    if not rows:
                        continue
                    with ui.expansion(f"{label}: {len(rows)}").classes('w-full'):
                        for row in rows[:LIMIT]:
                            detail = row.get('set_code') or ', '.join(sorted(row.get('fields', {})))
                            with ui.row().classes('items-center gap-2 no-wrap'):
                                ui.label(f"{row.get('name')} ({row.get('card_id')}) {detail or ''}").classes('text-sm')
                                if kind == 'field_edits':
                                    ui.button('Use upstream text', on_click=lambda cid=row['card_id']: forget(cid)) \
                                        .props('flat dense no-caps color=grey-4 size=sm')
                        if len(rows) > LIMIT:
                            ui.label(f"... and {len(rows) - LIMIT} more (see the report file)").classes('text-xs')
            with ui.row().classes('w-full justify-end'):
                ui.button('Close', on_click=dialog.close).props('outline color=grey-4')
        dialog.open()

    def build_ui(self):
        self.filter_dialog = ui.dialog().props('position=right')
        with self.filter_dialog, ui.card().classes('h-full w-96 bg-gray-900 border-l border-gray-700 p-0 flex flex-col'):
             with ui.scroll_area().classes('flex-grow w-full'):
                 self.filter_pane = FilterPane(self.state, self.apply_filters, self.reset_filters)
                 self.filter_pane.build()

        self.render_header()
        self.migration_banner = ui.column().classes('w-full px-4 gap-0')
        self.report_host = ui.element('div')  # report dialogs live here, not inside the banner
        ui.timer(0.1, self.render_migration_banner, once=True)

        # Pagination
        with ui.row().classes('w-full items-center justify-between q-mb-sm px-4') as self.pagination_row:
            self.pagination_showing_label = ui.label("Loading...").classes('text-grey')
            with ui.row().classes('items-center gap-2'):
                async def change_page(delta):
                    new_p = max(1, min(self.state['total_pages'], self.state['page'] + delta))
                    if new_p != self.state['page']:
                        self.state['page'] = new_p
                        if self.state['main_view'] in ['cards', 'set_detail']:
                            await self.prepare_current_page_images()
                        self.render_content.refresh()
                        self.update_pagination_labels()

                ui.button(icon='chevron_left', on_click=lambda: change_page(-1)).props('flat dense')

                async def set_page(p):
                    new_val = int(p) if p else 1
                    self.state['page'] = new_val
                    if self.state['main_view'] in ['cards', 'set_detail']:
                        await self.prepare_current_page_images()
                    self.render_content.refresh()
                    self.update_pagination_labels()

                n_input = ui.number(min=1).bind_value(self.state, 'page').props('dense borderless input-class="text-center"').classes('w-20')
                n_input.on('change', lambda e: set_page(getattr(e, 'args', getattr(e, 'value', None))))
                n_input.on('keydown.enter', lambda: set_page(self.state['page']))

                self.pagination_total_label = ui.label("/ 1")
                ui.button(icon='chevron_right', on_click=lambda: change_page(1)).props('flat dense')

        self.render_content()
        self.update_pagination_labels()
        ui.timer(0.1, self.load_data, once=True)

def db_editor_page():
    page = DbEditorPage()
    page.build_ui()
