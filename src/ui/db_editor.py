from nicegui import ui, run
from src.core.persistence import persistence
from src.core.models import ApiCard
from src.services.ygo_api import ygo_service
from src.services.image_manager import image_manager
from src.core.config import config_manager
from src.core.utils import generate_variant_id, normalize_set_code
from src.ui.components.filter_pane import FilterPane
from src.ui.components.single_card_view import SingleCardView, STANDARD_RARITIES
from src.ui.theme import page_header
from dataclasses import dataclass
from typing import List, Optional
import logging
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
        cards = await ygo_service.get_set_cards(set_code, self.state['language'])
        self.state['set_detail_cards'] = cards

        all_rows = await run.io_bound(build_db_rows, cards)
        prefix = set_code.split('-')[0]

        def match_set(row):
            parts = row.set_code.split('-')
            p = parts[0] if parts else row.set_code
            return p == prefix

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
            success = await ygo_service.update_card_variant(
                card_id=row.api_card.id,
                variant_id=row.variant_id,
                set_code=set_code,
                set_rarity=rarity,
                image_id=image_id,
                language=self.state['language'],
                cardmarket_url=cardmarket_url
            )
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
                known_variants=all_card_rows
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
                    success = await ygo_service.update_card_variant(
                        card_id=card.id,
                        variant_id=r.variant_id,
                        set_code=r.set_code,
                        set_rarity=r.rarity,
                        image_id=new_image_id,
                        language=self.state['language']
                    )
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
                if image_manager.image_exists(item.image_id): img_src = f"/images/{item.image_id}.jpg"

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
                if image_manager.image_exists(item.image_id): img_src = f"/images/{item.image_id}.jpg"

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
        info = next((s for s in self.state['set_gallery_items'] if s['code'] == code), None)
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

             with ui.row().classes('items-end gap-4'):
                 # Prefix Edit
                 prefix_input = ui.input('Set Prefix', value=code).props('dark').classes('w-32')

                 async def save_prefix():
                     old = code
                     new = prefix_input.value
                     if not new: return
                     count = await ygo_service.bulk_update_set_prefix(old, new, self.state['language'])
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
        from src.services.ygo_api import ygo_service
        from src.core.utils import generate_variant_id
        import datetime

        dialog_state = {
            'import_daily': True,
            'import_offers': True,
            'url_input': '',
            'files': [],
            'parsed_results': [],
            'ambiguous_items': [],
            'step': 1,
            'offers_date': datetime.datetime.now().strftime('%Y-%m-%d')
        }

        with ui.dialog() as dialog, ui.card().classes('w-full max-w-4xl bg-gray-900 border border-gray-700'):
            ui.label("Import Pricing Info").classes('text-h6 text-white mb-4')

            step_container = ui.column().classes('w-full gap-4')

            def render_step():
                step_container.clear()
                with step_container:
                    if dialog_state['step'] == 1:
                        # Step 1: Configuration & Upload
                        with ui.row().classes('w-full gap-4 items-center'):
                            ui.checkbox('Import Daily Prices', value=dialog_state['import_daily']).bind_value(dialog_state, 'import_daily')
                            ui.checkbox('Import Offers', value=dialog_state['import_offers']).bind_value(dialog_state, 'import_offers')
                            ui.input('Offers Date (YYYY-MM-DD)', placeholder='2023-10-10').bind_value(dialog_state, 'offers_date')

                        ui.separator().classes('mt-4 mb-4')

                        with ui.tabs().classes('w-full') as tabs:
                            file_tab = ui.tab('File Upload')
                            url_tab = ui.tab('URL Link')

                        with ui.tab_panels(tabs, value=file_tab).classes('w-full bg-transparent'):
                            with ui.tab_panel(file_tab):
                                async def handle_upload(e):
                                    if hasattr(e, 'file'): # NiceGUI 1.4.15+ / 2.0+ / 3.0+
                                        content = await e.file.read()
                                        filename = e.file.name
                                    elif hasattr(e, 'content'): # Legacy
                                        content = e.content.read()
                                        filename = getattr(e, 'name', 'unknown')
                                        if asyncio.iscoroutine(content):
                                            content = await content
                                    else:
                                        ui.notify("Failed to parse upload event", type='negative')
                                        return

                                    if content:
                                        dialog_state['files'].append({'name': filename, 'content': content})
                                        ui.notify(f"Added {filename}")
                                    else:
                                        ui.notify(f"Failed to read file {filename}", type='negative')

                                ui.upload(on_upload=handle_upload, multiple=True, auto_upload=True, label="Upload Cardmarket HTML files").props('accept=".html" dark').classes('w-full')

                            with ui.tab_panel(url_tab):
                                ui.input('Paste Cardmarket URL', placeholder='https://www.cardmarket.com/...').bind_value(dialog_state, 'url_input').classes('w-full')


                        async def process_inputs():
                            logger.info(f"Process inputs triggered. Files: {len(dialog_state['files'])}, URL: {dialog_state['url_input']}")
                            if len(dialog_state['files']) == 0 and not dialog_state['url_input']:
                                ui.notify("Please upload a file or enter a URL.", type='warning')
                                return


                            dialog_state['parsed_results'].clear()
                            dialog_state['ambiguous_items'].clear()

                            ui.notify("Processing...", type='info')

                            # Process Files
                            total_files = len(dialog_state['files'])
                            progress_notify = ui.notify("Processing files...", type='info', timeout=0) if total_files > 0 else None

                            for i, f in enumerate(dialog_state['files']):
                                await asyncio.sleep(0)  # Yield to event loop to prevent UI freezing
                                logger.info(f"Processing file {i+1}/{total_files}: {f['name']}")
                                if progress_notify and i % max(1, total_files // 10) == 0:
                                    progress_notify.message = f"Processing file {i+1} of {total_files}..."

                                try:
                                    html_text = f['content'].decode('utf-8')
                                    parsed = pricing_service.parse_cardmarket_html(html_text)
                                    card_id, variant_id, candidates = pricing_service.resolve_card_variant(parsed, ygo_service)

                                    item = {'source': f['name'], 'parsed': parsed, 'card_id': card_id, 'variant_id': variant_id, 'candidates': candidates}
                                    if variant_id:
                                        dialog_state['parsed_results'].append(item)
                                    else:
                                        dialog_state['ambiguous_items'].append(item)
                                except Exception as e:
                                    logger.error(f"Failed to parse file {f['name']}: {e}")
                                    ui.notify(f"Failed to parse {f['name']}", type='negative')

                            if progress_notify:
                                progress_notify.dismiss()

                            # Process URL
                            if dialog_state['url_input']:
                                try:
                                    fetch_res = await pricing_service.fetch_html_from_url(dialog_state['url_input'])
                                    html_text = fetch_res.html if hasattr(fetch_res, 'html') else fetch_res
                                    if fetch_res and html_text:
                                        parsed = pricing_service.parse_cardmarket_html(html_text)
                                        card_id, variant_id, candidates = pricing_service.resolve_card_variant(parsed, ygo_service)

                                        item = {'source': 'URL', 'parsed': parsed, 'card_id': card_id, 'variant_id': variant_id, 'candidates': candidates}
                                        if variant_id:
                                            dialog_state['parsed_results'].append(item)
                                        else:
                                            dialog_state['ambiguous_items'].append(item)
                                    elif hasattr(fetch_res, 'message') and fetch_res.message:
                                        ui.notify(fetch_res.message, type='warning', timeout=10000)
                                except Exception as e:
                                    logger.error(f"Failed to fetch URL: {e}")
                                    ui.notify("Failed to process URL", type='negative')

                            if dialog_state['ambiguous_items']:
                                dialog_state['step'] = 2
                            else:
                                dialog_state['step'] = 3
                            render_step()

                        ui.button('Next', on_click=process_inputs).classes('w-full mt-4')

                    elif dialog_state['step'] == 2:
                        # Step 2: Ambiguity Resolution
                        ui.label("Resolve Ambiguities").classes('text-lg font-bold text-yellow-500')
                        ui.label("Some items could not be uniquely matched. Please select the correct variant.").classes('text-gray-300 mb-4')

                        for idx, item in enumerate(dialog_state['ambiguous_items']):
                            title = item['parsed']['card_info'].get('title', 'Unknown')
                            number = item['parsed']['card_info'].get('number', 'Unknown')
                            rarity = item['parsed']['card_info'].get('rarity', 'Unknown')

                            with ui.card().classes('w-full p-4 mb-2 bg-gray-800'):
                                ui.label(f"{title} ({number} - {rarity})").classes('font-bold')

                                if not item['candidates']:
                                    ui.label("No variants found in database. Item will be skipped.").classes('text-red-400')
                                else:
                                    item['selected_variant_id'] = None
                                    with ui.row().classes('w-full items-start gap-4 flex-nowrap'):

                                        options = {getattr(c, "variant_id", None) or generate_variant_id(item['card_id'], c.set_code, c.set_rarity, c.image_id): f"{c.set_code} - {c.set_rarity} (Art: {c.image_id})" for c in item['candidates']}

                                        # We need a mapping from variant_id to image url
                                        var_images = {}
                                        for c in item['candidates']:
                                            vid = getattr(c, "variant_id", None) or generate_variant_id(item['card_id'], c.set_code, c.set_rarity, c.image_id)
                                            img_url = f"/images/{c.image_id}.jpg" if c.image_id else f"/images/{item['card_id']}.jpg"
                                            var_images[vid] = img_url

                                        with ui.card().classes('w-32 h-48 p-0 bg-black flex-shrink-0 flex items-center justify-center overflow-hidden border border-gray-700'):
                                            preview_image = ui.image('').classes('w-full h-full object-contain hidden')

                                        def on_change(e, img=preview_image, img_map=var_images):
                                            val = e.value
                                            if isinstance(val, dict):
                                                val = val.get('value', val)
                                            if val and isinstance(val, str) and val in img_map:
                                                img.source = img_map[val]
                                                img.classes(remove='hidden')
                                            else:
                                                img.classes(add='hidden')

                                        with ui.column().classes('flex-grow w-full'):
                                            select = ui.select(options, label="Select Variant", on_change=on_change).bind_value(item, 'selected_variant_id').classes('w-full')

                        def finish_resolution():
                            # Move resolved to parsed, ignore skipped
                            for item in dialog_state['ambiguous_items']:
                                if item.get('selected_variant_id'):
                                    item['variant_id'] = item['selected_variant_id']
                                    dialog_state['parsed_results'].append(item)
                            dialog_state['step'] = 3
                            render_step()

                        ui.button('Continue', on_click=finish_resolution).classes('w-full mt-4')

                    elif dialog_state['step'] == 3:
                        # Step 3: Preview & Confirm
                        ui.label("Preview & Confirm").classes('text-lg font-bold text-green-500')

                        if not dialog_state['parsed_results']:
                            ui.label("No valid items to import.").classes('text-gray-300')
                        else:
                            with ui.grid(columns='1fr 1fr 1fr 1fr').classes('w-full bg-gray-800 p-2 font-bold'):
                                ui.label('Source')
                                ui.label('Card Name')
                                ui.label('Daily Prices')
                                ui.label('Offers')

                            for item in dialog_state['parsed_results']:
                                with ui.grid(columns='1fr 1fr 1fr 1fr').classes('w-full p-2 border-b border-gray-700'):
                                    ui.label(item['source'])
                                    ui.label(item['parsed']['card_info'].get('title', 'Unknown')).classes('truncate')
                                    ui.label(str(len(item['parsed'].get('prices', []))))
                                    ui.label(str(len(item['parsed'].get('offers', []))))

                        async def finalize_import():
                            try:
                                for item in dialog_state['parsed_results']:
                                    # Use url from input if this is from URL and no url was in card_info
                                    if item['source'] == 'URL' and 'url' not in item['parsed']['card_info'] and dialog_state['url_input']:
                                        item['parsed']['card_info']['url'] = dialog_state['url_input']

                                    pricing_service.save_pricing_data(
                                        card_id=item['card_id'],
                                        variant_id=item['variant_id'],
                                        html_date=dialog_state['offers_date'], # User specified date
                                        parsed_data=item['parsed'],
                                        save_daily=dialog_state['import_daily'],
                                        save_offers=dialog_state['import_offers'],
                                        ygo_service=ygo_service
                                    )
                                ui.notify("Pricing imported successfully!", type='positive')
                                dialog.close()
                                await self.load_data()
                            except Exception as e:
                                logger.error(f"Error finalizing import: {e}")
                                ui.notify("Error saving data", type='negative')

                        ui.button('Confirm & Save', on_click=finalize_import).classes('w-full mt-4')

            render_step()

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

            close_btn = ui.button('Close', on_click=dialog.close).props('color=secondary').classes('mt-4 w-full')
            close_btn.set_visibility(False)

        dialog.open()

        def update_ui(card_name, progress_val):
            status_label.set_text(card_name)
            progress_bar.set_value(progress_val)

            # Build HTML for results
            html_content = []
            for res in reversed(dialog_state['results'][-100:]): # Show last 100
                color = 'text-green-400' if res['status'] == 'Updated' else 'text-yellow-400' if res['status'] == 'Skipped' else 'text-red-400'
                html_content.append(f"<div class='{color}'>{res['name']}: {res['status']} ({res['reason']})</div>")

            if html_content:
                results_html.set_content(''.join(html_content))
            else:
                results_html.set_content('<div class="text-gray-400">Waiting to start...</div>')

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
            variant_id = generate_variant_id(card.id, variant.set_code, variant.set_rarity, variant.image_id)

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
                            parsed_data = pricing_service.parse_cardmarket_html(html_text)
                            if parsed_data:
                                pricing_service.save_pricing_data(
                                    card_id=card_id_str,
                                    variant_id=variant_id,
                                    html_date=html_date,
                                    parsed_data=parsed_data,
                                    save_daily=True,
                                    save_offers=True,
                                    ygo_service=ygo_service
                                )
                                success = True
                                dialog_state['results'].append({'name': display_name, 'status': 'Updated', 'reason': 'Fetched new data'})
                                break
                        elif hasattr(fetch_res, 'error_code') and fetch_res.error_code in ('HTTP_403_BLOCKED', 'CLOUDFLARE_CHALLENGE'):
                            last_error_reason = fetch_res.message or 'HTTP 403 Forbidden (Cardmarket blocked direct scraping)'
                            break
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

    def build_ui(self):
        self.filter_dialog = ui.dialog().props('position=right')
        with self.filter_dialog, ui.card().classes('h-full w-96 bg-gray-900 border-l border-gray-700 p-0 flex flex-col'):
             with ui.scroll_area().classes('flex-grow w-full'):
                 self.filter_pane = FilterPane(self.state, self.apply_filters, self.reset_filters)
                 self.filter_pane.build()

        self.render_header()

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
