from nicegui import background_tasks, ui, run
from src.core.models import ApiCardSet
from src.services.ygo_api import ApiCard, ygo_service
from src.services.collection_editor import CollectionEditor
from src.services.image_manager import image_manager
from src.services import image_sync
from src.services.pricing_service import pricing_service
from src.services.purchases_service import purchases_service
from src.services.async_utils import io_bound
from src.core.utils import transform_set_code, generate_variant_id, normalize_set_code, extract_language_code, LANGUAGE_COUNTRY_MAP
from src.core.constants import CARD_CONDITIONS
from typing import List, Optional, Dict, Set, Callable, Any
import logging
import asyncio
import random
import requests
import os
from PIL import Image
import io
import base64

logger = logging.getLogger(__name__)

SUPPORTED_LANGUAGES = ['EN', 'DE', 'FR', 'IT', 'ES', 'PT']
STANDARD_RARITIES = [
    'Common', 'Rare', 'Super Rare', 'Ultra Rare', 'Secret Rare',
    'Ultimate Rare', 'Ghost Rare', 'Starlight Rare', "Collector's Rare",
    'Prismatic Secret Rare', 'Platinum Secret Rare', 'Quarter Century Secret Rare',
    'Gold Rare', 'Premium Gold Rare'
]

class SingleCardView:
    @staticmethod
    def _render_close_button(dialog):
        """Render a close control that does not depend on an icon font."""
        return (
            ui.button('×', on_click=dialog.close)
            .props('flat round aria-label="Close" title="Close"')
            .classes('oy-single-card-close absolute top-3 right-3 z-50')
        )

    def _setup_high_res_image_logic(self, img_id: int, high_res_remote_url: str, low_res_url: str, image_element: ui.image, current_id_check: Callable[[], bool] = None):
        """
        Sets the source of the image element.
        Prioritizes local high-res > remote high-res.
        If local high-res is missing but remote high-res is available, downloads it in background.
        """
        try:
            self._show_image_attribution(img_id, high_res_remote_url or low_res_url, image_element)
        except Exception as exc:  # attribution must never break the detail view
            logger.debug("Image attribution not shown: %s", exc)
        if not img_id:
                image_element.source = high_res_remote_url or low_res_url
                return

        # Check local high-res
        if image_manager.image_exists(img_id, high_res=True):
                image_element.source = f"/images/{img_id}_high.jpg"
                image_element.update()
                return

        # Check local standard-res (fallback for custom art that doesn't have remote high-res)
        if not high_res_remote_url and image_manager.image_exists(img_id, high_res=False):
                image_element.source = f"/images/{img_id}.jpg"
                image_element.update()
                return

        # Use remote high-res directly, fallback to low-res only if high-res is missing
        image_element.source = high_res_remote_url if high_res_remote_url else low_res_url
        image_element.update()

        # Background download high-res
        if high_res_remote_url:
                async def download_task():
                    await image_manager.ensure_image(img_id, high_res_remote_url, high_res=True)

                # Run in background
                asyncio.create_task(download_task())

    @staticmethod
    def _show_image_attribution(img_id: Optional[int], remote_url: Optional[str], image_element: ui.image) -> None:
        """Source of the image shown (#621): from data/image_sources.json, else the catalog URL's host."""
        info = image_sync.attribution_for(img_id, True, fallback_url=remote_url)
        label = getattr(image_element, '_oy_attribution', None)
        if label is None:
            with image_element.parent_slot:
                label = ui.label('').classes('oy-image-attribution absolute bottom-1 left-0 right-0 text-center '
                                             'text-[10px] text-grey-6 select-none')
            image_element._oy_attribution = label
        text = info['attribution'] if info else ''
        label.set_text(text)
        label.set_visibility(bool(text))

    def _get_flag_url(self, set_code_key: str) -> Optional[str]:
        """Helper to extract language from set code key and return flag URL."""
        if '(' in set_code_key:
            set_code = set_code_key.split(' (')[0].strip()
        else:
            set_code = set_code_key

        lang = extract_language_code(set_code)
        country = LANGUAGE_COUNTRY_MAP.get(lang)
        if country:
            return image_manager.get_flag_image_url(country)
        return None

    async def _ensure_breakdown_flags(self, breakdown_keys: List[str]):
        """Ensures flag images exist for the languages in the breakdown."""
        countries = set()
        for key in breakdown_keys:
            if '(' in key:
                set_code = key.split(' (')[0].strip()
            else:
                set_code = key
            lang = extract_language_code(set_code)
            country = LANGUAGE_COUNTRY_MAP.get(lang)
            if country:
                countries.add(country)

        if countries:
            tasks = [image_manager.ensure_flag_image(c) for c in countries]
            await asyncio.gather(*tasks)

    @staticmethod
    def _only_storage(collection, card_id, variant_id, language, condition, first_edition, storage_options=None):
        """The storage that holds every owned copy of this row, to preselect it; ``None``
        if there is none or more than one."""
        if collection is None or not variant_id:
            return None
        places = {entry.storage_location for entry in CollectionEditor.stacks_in(
            collection, card_id, variant_id, language, condition, first_edition)}
        if len(places) != 1:
            return None
        place = places.pop()
        known = storage_options if storage_options is not None else {s.name for s in collection.storage_definitions}
        return place if place in known else None

    def _render_inventory_management(
        self,
        card: ApiCard,
        input_state: Dict[str, Any],
        set_options: Dict[str, str],
        set_info_map: Dict[str, Any],
        on_change_callback: Callable[[], None],
        on_save_callback: Callable[[str], Any],
        default_set_base_code: str = None,
        original_variant_id: str = None,
        show_remove_button: bool = True,
        rarity_map: Dict[str, Set[str]] = None,
        view_mode: str = 'consolidated',
        current_collection: Any = None,
        original_quantity: int = 0,
        storage_options: Dict[str, str] = None
    ):
        """
        Renders the inventory management section (Language, Set, Rarity, etc.).
        Shared by both Consolidated and Collectors views.
        """
        # Ensure set_base_code is valid or default
        if input_state['set_base_code'] not in set_options and default_set_base_code:
            input_state['set_base_code'] = default_set_base_code

        # Ensure image_id is valid or default
        if input_state['image_id'] is None and card.card_images:
            input_state['image_id'] = card.card_images[0].id

        # Store initial input state for comparison
        initial_check_state = {
            'set_base_code': input_state['set_base_code'],
            'rarity': input_state['rarity'],
            'image_id': input_state['image_id'],
            'language': input_state['language']
        }

        with ui.card().classes('oy-single-card-panel oy-single-card-inventory w-full p-4 sm:p-5 gap-5'):
            # Determine initial rarity options based on the current set code
            current_base_code = input_state['set_base_code']
            if rarity_map and current_base_code in rarity_map:
                rarity_options = sorted(list(rarity_map[current_base_code]))
            else:
                rarity_options = list(STANDARD_RARITIES)

            # Ensure current rarity is available in options to prevent crash
            if input_state['rarity'] not in rarity_options:
                rarity_options.append(input_state['rarity'])

            with ui.grid(columns=12).classes('w-full gap-3 items-center'):
                lang_select = ui.select(SUPPORTED_LANGUAGES, label='Language', value=input_state['language'],
                            on_change=lambda e: [input_state.update({'language': e.value}), on_change_callback()]).classes('col-span-12 sm:col-span-2').props('dense options-dense dark')

                set_select = ui.select(set_options, label='Set Name', value=input_state['set_base_code']).classes('col-span-12 sm:col-span-6').props('dense options-dense dark')

                rarity_select = ui.select(rarity_options, label='Rarity', value=input_state['rarity'],
                            on_change=lambda e: [input_state.update({'rarity': e.value}), on_change_callback()]).classes('col-span-12 sm:col-span-4').props('dense options-dense dark')

                def on_set_change(e):
                    new_code = e.value
                    input_state['set_base_code'] = new_code

                    # Update Rarity Options
                    if rarity_map and new_code in rarity_map:
                        new_rarity_opts = sorted(list(rarity_map[new_code]))
                        rarity_select.options = new_rarity_opts
                        # Default to first available rarity if current is invalid
                        if rarity_select.value not in new_rarity_opts and new_rarity_opts:
                             input_state['rarity'] = new_rarity_opts[0]
                             rarity_select.value = new_rarity_opts[0]
                    else:
                        # Fallback if no strict map found (e.g. Custom Set)
                        rarity_select.options = STANDARD_RARITIES

                    if new_code in set_info_map:
                        s_info = set_info_map[new_code]
                        # Update rarity if available and compatible
                        if s_info.set_rarity and s_info.set_rarity in rarity_select.options:
                            input_state['rarity'] = s_info.set_rarity
                            rarity_select.value = s_info.set_rarity
                        elif rarity_select.options:
                            # If default not available, ensure we pick a valid one from options
                            if rarity_select.value not in rarity_select.options:
                                input_state['rarity'] = rarity_select.options[0]
                                rarity_select.value = rarity_select.options[0]

                    # Update language based on set code
                    extracted_lang = extract_language_code(new_code)
                    if extracted_lang in SUPPORTED_LANGUAGES:
                        input_state['language'] = extracted_lang
                        lang_select.value = extracted_lang

                    on_change_callback()

                set_select.on_value_change(on_set_change)

                ui.select(CARD_CONDITIONS, label='Condition', value=input_state['condition'],
                            on_change=lambda e: [input_state.update({'condition': e.value}), on_change_callback()]).classes('col-span-6 sm:col-span-3').props('dense options-dense dark')

                # Storage Dropdown
                storage_opts = {None: 'None'}
                if storage_options:
                     storage_opts = storage_options
                elif current_collection and hasattr(current_collection, 'storage_definitions'):
                     for s in current_collection.storage_definitions:
                         storage_opts[s.name] = s.name

                ui.select(storage_opts, label='Storage', value=input_state.get('storage_location'),
                          on_change=lambda e: input_state.update({'storage_location': e.value})).classes('col-span-6 sm:col-span-5').props('dense options-dense dark')

                ui.checkbox('1st Edition', value=input_state['first_edition'],
                            on_change=lambda e: [input_state.update({'first_edition': e.value}), on_change_callback()]).classes('col-span-6 sm:col-span-2 my-auto').props('dense dark')

                ui.number('Quantity', min=0, value=input_state['quantity'],
                            on_change=lambda e: input_state.update({'quantity': int(e.value or 0)})).classes('col-span-6 sm:col-span-2').props('dense dark')

                # Build Artwork Options
                art_options = {}
                # 1. Official Images
                if card.card_images:
                    for i, img in enumerate(card.card_images):
                        art_options[img.id] = f"Artwork {i+1} (ID: {img.id})"

                # 2. Collection Variants (Custom Arts)
                if current_collection:
                    for c in current_collection.cards:
                        if c.card_id == card.id:
                            for v in c.variants:
                                if v.image_id and v.image_id not in art_options:
                                    art_options[v.image_id] = f"Custom Art (ID: {v.image_id})"
                            break

                # 3. Ensure Current ID is present
                current_img_id = int(input_state['image_id']) if input_state['image_id'] is not None else None
                if current_img_id is not None and current_img_id not in art_options:
                     art_options[current_img_id] = f"Custom/Unknown (ID: {current_img_id})"

                # Render if we have options (usually > 1, but if current is custom and only 1 official exists, we have 2)
                # Or if we have 1 custom option and no official?
                if len(art_options) > 1:
                    ui.select(art_options, label='Artwork', value=current_img_id,
                                on_change=lambda e: [input_state.update({'image_id': e.value}), on_change_callback()]).classes('col-span-12').props('dense options-dense dark')

            with ui.row().classes('w-full gap-2 sm:gap-3 justify-end pt-2 border-t border-white/10'):
                async def handle_update(mode, quantity_override: int = None):
                    base_code = input_state['set_base_code']
                    sel_rarity = input_state['rarity']
                    sel_img = input_state['image_id']

                    # Check if inputs still match original
                    is_original = (
                        base_code == initial_check_state['set_base_code'] and
                        sel_rarity == initial_check_state['rarity'] and
                        sel_img == initial_check_state['image_id'] and
                        input_state['language'] == initial_check_state['language']
                    )

                    # If inputs haven't changed and we have the original variant ID, use it.
                    if is_original and original_variant_id:
                        if mode == 'MOVE' and view_mode == 'collectors':
                             # Moving to same place = no-op
                             ui.notify('No changes detected.', type='warning')
                             return
                        await on_save_callback(mode, original_variant_id, quantity_override=quantity_override, storage_location=input_state.get('storage_location'))
                        return

                    # Calculate the target code based on language
                    final_code = transform_set_code(base_code, input_state['language'])

                    # Resolve target variant ID
                    matched_variant_id = None
                    if card.card_sets:
                        for s in card.card_sets:
                            s_img = s.image_id if s.image_id is not None else (card.card_images[0].id if card.card_images else None)
                            if s.set_code == final_code and s.set_rarity == sel_rarity and s_img == sel_img:
                                matched_variant_id = s.variant_id
                                break

                    if not matched_variant_id:
                         # Use generated ID check/creation
                         matched_variant_id = generate_variant_id(card.id, final_code, sel_rarity, sel_img)
                         # We might need to create it if it doesn't exist in DB, handled by CollectionEditor/Service generally,
                         # but here we ensured logic adds it if missing previously.
                         # Re-implementing ensure-variant logic:
                         s_name = set_info_map[base_code].set_name if base_code in set_info_map else "Custom Set"
                         # Optimistic: It will be created if missing by ygo_service if we call add_card_variant.
                         # Since we need to be sure for duplicate check, we should probably ensure it exists or use the generated ID for check.
                         # The ID is deterministic.

                    # Duplicate Check for MOVE (Collectors Mode)
                    if mode == 'MOVE' and view_mode == 'collectors' and current_collection:
                         # Check if target entry exists
                         qty = CollectionEditor.get_quantity(
                             current_collection,
                             card.id,
                             variant_id=matched_variant_id,
                             language=input_state['language'],
                             condition=input_state['condition'],
                             first_edition=input_state['first_edition'],
                             storage_location=input_state.get('storage_location')
                         )

                         if qty > 0:
                             with ui.dialog() as d, ui.card():
                                 ui.label(f"You already have {qty} copies of this card in the target configuration.").classes('text-lg')
                                 ui.label(f"Do you want to merge your {original_quantity} copies into it? (Total: {qty + original_quantity})")
                                 with ui.row().classes('w-full justify-end'):
                                     ui.button('Cancel', on_click=d.close).props('flat')
                                     async def do_merge():
                                         d.close()
                                         # Proceed with MOVE
                                         await on_save_callback(mode, matched_variant_id, quantity_override=quantity_override, storage_location=input_state.get('storage_location'))
                                     ui.button('Merge', on_click=do_merge).props('color=secondary')
                             d.open()
                             return

                    # Normal flow
                    await on_save_callback(mode, matched_variant_id, quantity_override=quantity_override, storage_location=input_state.get('storage_location'))

                async def do_add():
                    await handle_update('ADD')

                async def do_subtract():
                    qty = int(input_state['quantity'] or 0)
                    if qty > 0:
                        await handle_update('ADD', quantity_override=-qty)
                    else:
                        ui.notify("Quantity must be > 0", type='warning')

                with ui.button('ADD', on_click=do_add).props('color=secondary'):
                    ui.tooltip('Add the specified quantity to your collection').classes('bg-black text-white')

                if view_mode == 'collectors':
                    with ui.button('SUBTRACT', on_click=do_subtract).props('color=warning text-color=dark'):
                        ui.tooltip('Subtract the specified quantity from your collection').classes('bg-black text-white')

                if show_remove_button:
                    async def confirm_remove():
                        with ui.dialog() as d, ui.card():
                            ui.label("Are you sure you want to remove this card variant from your collection?").classes('text-lg')
                            with ui.row().classes('w-full justify-end'):
                                ui.button('Cancel', on_click=d.close).props('flat')
                                async def do_remove():
                                    d.close()
                                    input_state['quantity'] = 0
                                    # In collectors mode, remove means quantity -> 0 or just delete.
                                    # We can reuse SET 0 or ADD -qty.
                                    # Using SET 0 is cleaner for "Remove".
                                    await handle_update('SET')
                                ui.button('Remove', on_click=do_remove).props('color=negative')
                        d.open()

                    with ui.button('REMOVE', on_click=confirm_remove).props('color=negative'):
                         ui.tooltip('Remove this entry from your collection').classes('bg-black text-white')

    def _render_storage_breakdown(self, chip, locations: Dict[str, int]):
        """Expose a variant's storage locations on hover *and* on tap.

        A bare tooltip is unreachable on a touch screen, so the chip also anchors a
        menu that opens on tap. The tooltip is suppressed on touch devices (see
        `.oy-storage-tip` in theme.py) so the two never fire together.
        """
        chip.props('clickable')
        chip.classes('oy-storage-chip cursor-pointer')

        def location_rows():
            for loc, qty in locations.items():
                with ui.row().classes('gap-6 items-baseline justify-between w-full flex-nowrap'):
                    ui.label(f"{loc}:").classes('font-semibold whitespace-nowrap')
                    ui.label(str(qty)).classes('oy-text-accent font-semibold')

        ui.icon('expand_more').classes('oy-storage-chip-caret text-base ml-1')

        with ui.tooltip().classes('oy-storage-tip border border-white/10 shadow-xl text-base p-3'):
            location_rows()

        with ui.menu().props('anchor="bottom middle" self="top middle"').classes('oy-storage-menu'):
            with ui.column().classes('gap-1 px-4 py-3'):
                ui.label('Storage').classes('oy-seclabel select-none')
                location_rows()

    async def _render_collection_status(self, total_owned: int, owned_breakdown: Dict[str, Dict[str, Any]]):
        """Collection Status panel shared by the consolidated and deck-builder views."""
        with ui.element('section').classes('oy-single-card-panel oy-single-card-status w-full p-5 sm:p-6 mb-5'):
            ui.label('Collection Status').classes('oy-seclabel mb-3 select-none')
            with ui.row().classes('gap-2 items-center flex-wrap'):
                with ui.chip(icon='format_list_numbered'):
                    ui.label(f"Total: {total_owned}").classes('select-text')

                if owned_breakdown:
                    # Start ensuring flags immediately
                    await self._ensure_breakdown_flags(list(owned_breakdown.keys()))

                    for key, count_data in owned_breakdown.items():
                        if isinstance(count_data, dict):
                            total = count_data.get('total', 0)
                            locations = count_data.get('locations', {})
                        else:
                            total = count_data
                            locations = {}

                        flag_url = self._get_flag_url(key)
                        with ui.chip() as chip:
                            if flag_url:
                                ui.image(flag_url).classes('w-6 h-4 shadow-sm rounded-[2px] object-cover mr-1')
                            else:
                                ui.icon('layers').classes('oy-text-accent text-lg mr-1')
                            ui.label(f"{key}: {total}").classes('select-text')

                            if locations:
                                self._render_storage_breakdown(chip, locations)
                elif total_owned == 0:
                    ui.label('Not in collection').classes('oy-text-faint italic')

    def _render_available_sets(self, card: ApiCard):
        ui.label('Available Sets').classes('oy-seclabel mt-2 select-none')

        if card.card_sets:
            with ui.element('div').classes('oy-single-card-panel oy-single-card-set-list w-full'):
                with ui.grid(columns=4).classes('oy-single-card-set-header w-full gap-3 px-4 py-3'):
                    ui.label('Set Code')
                    ui.label('Set Name')
                    ui.label('Rarity')
                    ui.label('Price')
                for s in card.card_sets:
                    with ui.grid(columns=4).classes('oy-single-card-set-row w-full gap-3 px-4 py-3 text-sm items-center'):
                        ui.label(s.set_code).classes('oy-mono oy-text-gold font-semibold')
                        ui.label(s.set_name).classes('truncate')
                        ui.label(s.set_rarity).classes('oy-text-soft')
                        price = s.set_price
                        if price:
                            try:
                                price_str = f"${float(price):.2f}"
                            except:
                                price_str = str(price)
                        else:
                            price_str = "-"
                        ui.label(price_str).classes('oy-text-green font-semibold')
        else:
            ui.label('No set information available.').classes('oy-single-card-panel w-full p-4 oy-text-faint italic')

    async def open_consolidated(
        self,
        card: ApiCard,
        total_owned: int,
        owned_breakdown: Dict[str, Dict[str, Any]],
        save_callback: Callable,
        current_collection: Any = None,
        storage_options: Dict[str, str] = None
    ):
        try:
            with ui.dialog().props('maximized transition-show=slide-up transition-hide=slide-down') as d, ui.card().classes('oy-single-card-dialog w-full h-full p-0 no-shadow'):
                d.open()
                self._render_close_button(d)

                with ui.element('div').classes('oy-single-card-shell flex flex-col sm:flex-row w-full h-full gap-0'):
                    # Image Column
                    with ui.column().classes('oy-single-card-art w-full sm:w-[38%] sm:min-w-[300px] h-[42vh] sm:h-full items-center justify-center p-6 sm:p-10 shrink-0 relative'):
                        img_id = card.get_best_image_id()
                        high_res_url = card.card_images[0].image_url if card.card_images else None
                        low_res_url = card.card_images[0].image_url_small if card.card_images else None

                        image_element = ui.image().classes('oy-single-card-image max-h-full max-w-full object-contain')

                        # Initial image setup
                        self._setup_high_res_image_logic(img_id, high_res_url, low_res_url, image_element)

                        # Function to update image based on selection
                        def update_image(new_img_id):
                            h_res = None
                            l_res = None
                            if card.card_images:
                                for img in card.card_images:
                                    if img.id == new_img_id:
                                        h_res = img.image_url
                                        l_res = img.image_url_small
                                        break
                            if not l_res:
                                l_res = low_res_url

                            self._setup_high_res_image_logic(new_img_id, h_res, l_res, image_element, current_id_check=lambda: True)


                    with ui.element('div').classes('oy-single-card-content flex-1 h-full p-5 sm:p-8 lg:p-10 overflow-y-auto'):
                        with ui.column().classes('w-full gap-2 pr-12 mb-6'):
                            ui.label(card.name).classes('oy-single-card-title text-3xl sm:text-4xl select-text')

                        with ui.element('div').classes('grid grid-cols-2 lg:grid-cols-4 gap-3 w-full mb-6'):
                            def stat(label, value):
                                with ui.column().classes('oy-single-card-stat'):
                                    ui.label(label).classes('oy-single-card-stat-label select-none')
                                    ui.label(str(value) if value is not None else '-').classes('oy-single-card-stat-value select-text')

                            stat('Card Type', card.type)
                            if 'Monster' in card.type:
                                stat('Attribute', card.attribute)
                                stat('Race', card.race)
                                stat('Archetype', card.archetype or '-')
                                if 'Link' in card.type:
                                    stat('Link Rating', card.linkval)
                                    if card.linkmarkers:
                                        stat('Link Markers', ', '.join(card.linkmarkers))
                                else:
                                    stat('Level/Rank', card.level)
                                if 'Pendulum' in card.type:
                                    stat('Scale', card.scale)
                                stat('ATK', card.atk)
                                if 'Link' not in card.type:
                                    val = card.def_
                                    stat('DEF', val if val is not None else '-')
                            else:
                                stat('Property', card.race)
                                stat('Archetype', card.archetype or '-')

                        if card.typeline:
                                ui.label(' / '.join(card.typeline)).classes('oy-mono oy-text-muted text-xs mb-6 select-text')

                        with ui.element('section').classes('oy-single-card-panel w-full p-5 sm:p-6 mb-5'):
                            ui.label('Effect').classes('oy-seclabel mb-3 select-none')
                            ui.markdown(card.desc).classes('oy-single-card-effect select-text')

                        await self._render_collection_status(total_owned, owned_breakdown)

                        self._render_available_sets(card)

        except Exception as e:
            logger.error(f"ERROR in render_consolidated_single_view: {e}", exc_info=True)


    async def open_collectors(
        self,
        card: ApiCard,
        owned_count: int,
        set_code: str,
        rarity: str,
        set_name: str,
        language: str,
        condition: str,
        first_edition: bool,
        image_url: str = None,
        image_id: int = None,
        set_price: float = 0.0,
        current_collection: Any = None,
        save_callback: Callable = None,
        variant_id: str = None,
        hide_header_stats: bool = False,
        storage_options: Dict[str, str] = None
    ):
        try:
            active_timers = []
            set_options = {}
            set_info_map = {}
            rarity_map = {}

            if card.card_sets:
                for s in card.card_sets:
                    code = s.set_code
                    if code not in set_options:
                        set_options[code] = f"{s.set_name} ({code})"
                        set_info_map[code] = s

                    if code not in rarity_map:
                        rarity_map[code] = set()
                    rarity_map[code].add(s.set_rarity)
            else:
                set_options["Custom"] = "Custom Set"

            initial_base_code = None
            if set_code in set_options:
                initial_base_code = set_code
            else:
                found = False
                for base in set_options.keys():
                    if transform_set_code(base, language) == set_code:
                        initial_base_code = base
                        found = True
                        break

                if not found:
                    # Try normalized matching (ignore region code differences)
                    norm_target = normalize_set_code(set_code)
                    for base in set_options.keys():
                        if normalize_set_code(base) == norm_target:
                            initial_base_code = base
                            found = True
                            break

                if not found:
                    # Fallback: Attempt to resolve set name from global DB
                    fallback_name = await ygo_service.get_set_name_by_code(set_code)

                    # Determine name to use
                    final_name = fallback_name
                    if not final_name:
                        final_name = set_name if set_name and set_name != "Custom Set" else "Unknown Set"

                    set_options[set_code] = f"{final_name} ({set_code})"

                    # Create dummy ApiCardSet for set_info_map to prevent crash/Custom fallback
                    dummy_set = ApiCardSet(
                        set_name=final_name,
                        set_code=set_code,
                        set_rarity=rarity or "Common"
                    )
                    set_info_map[set_code] = dummy_set
                    initial_base_code = set_code

                    # Update the display name if it was missing/custom
                    if fallback_name:
                        set_name = fallback_name

            input_state = {
                'language': language,
                'quantity': 1,
                'rarity': rarity,
                'condition': condition,
                'first_edition': first_edition,
                'set_base_code': initial_base_code,
                'image_id': image_id,
                'storage_location': self._only_storage(current_collection, card.id, variant_id, language,
                                                       condition, first_edition, storage_options),
            }

            def get_ownership_text(set_base_code, rarity, image_id, language, condition, first_edition):
                cur_owned = 0
                storage_breakdown = {}
                final_code = transform_set_code(set_base_code, language)

                # BulkAdd might save cards with the original base code (e.g. LOB-EN001) even if language is DE.
                # So we check both the transformed code (LOB-DE001) and the base code (LOB-EN001).
                target_codes = {final_code}
                if set_base_code:
                    target_codes.add(set_base_code)

                if current_collection:
                    for c in current_collection.cards:
                        if c.card_id == card.id:
                            for v in c.variants:
                                if v.set_code in target_codes and v.rarity == rarity and v.image_id == image_id:
                                    for e in v.entries:
                                        if e.language == language and e.condition == condition and e.first_edition == first_edition:
                                            cur_owned += e.quantity
                                            loc = e.storage_location if e.storage_location else "Unsorted"
                                            storage_breakdown[loc] = storage_breakdown.get(loc, 0) + e.quantity
                                    # Don't break here, we might have multiple variants matching (e.g. one EN code, one DE code)
                                    # break
                            break

                locations_text = ''
                if cur_owned > 0 and storage_breakdown:
                    parts = [f"{loc}: {qty}" for loc, qty in sorted(storage_breakdown.items())]
                    locations_text = ' · '.join(parts)
                return cur_owned, locations_text

            with ui.dialog().props('maximized transition-show=slide-up transition-hide=slide-down') as d, ui.card().classes('oy-single-card-dialog w-full h-full p-0 no-shadow'):
                d.on('close', lambda e: [t.cancel() for t in active_timers])
                d.open()
                self._render_close_button(d)

                with ui.element('div').classes('oy-single-card-shell flex flex-col sm:flex-row w-full h-full gap-0'):
                    with ui.column().classes('oy-single-card-art w-full sm:w-[38%] sm:min-w-[300px] h-[42vh] sm:h-full items-center justify-center p-6 sm:p-10 shrink-0 relative'):

                        image_element = ui.image().classes('oy-single-card-image max-h-full max-w-full object-contain')

                        def update_image():
                            img_id = input_state['image_id']
                            high_res_remote_url = None
                            low_res_url = None

                            if card.card_images:
                                for img in card.card_images:
                                    if img.id == img_id:
                                        high_res_remote_url = img.image_url
                                        low_res_url = img.image_url_small
                                        break

                            if not low_res_url:
                                low_res_url = image_url or (card.card_images[0].image_url_small if card.card_images else None)

                            self._setup_high_res_image_logic(
                                img_id,
                                high_res_remote_url,
                                low_res_url,
                                image_element,
                                current_id_check=lambda: input_state['image_id'] == img_id
                            )

                        update_image()

                    with ui.element('div').classes('oy-single-card-content flex-1 h-full p-5 sm:p-8 lg:p-10 overflow-y-auto'):
                        with ui.column().classes('w-full gap-2 pr-12 mb-5'):
                            ui.label(card.name).classes('oy-single-card-title text-3xl sm:text-4xl select-text')

                        initial_owned_qty, initial_owned_locations = get_ownership_text(
                            initial_base_code, rarity, image_id, language, condition, first_edition
                        )
                        # Fallback to passed owned_count if calculation fails (e.g. mismatch), though calculation is preferred for breakdown
                        if initial_owned_qty == 0 and owned_count > 0:
                             # This happens if there's a mismatch in finding the variant/entries by properties
                             # We use the simple count but lose the breakdown
                             initial_owned_qty = owned_count
                             initial_owned_locations = ''

                        # Card Details Grid
                        with ui.element('div').classes('grid grid-cols-2 lg:grid-cols-3 gap-3 w-full mb-5'):
                                def info_label(title, initial_value, color='white'):
                                    with ui.column().classes('oy-single-card-stat'):
                                        ui.label(title).classes('oy-single-card-stat-label select-none')
                                        l = ui.label(str(initial_value)).classes(f'oy-single-card-stat-value text-{color} select-text')
                                    return l

                                # Total Owned is one of the card's fields, so it belongs in this
                                # grid -- as its own banner above it, it rendered as an empty
                                # box whenever the count was zero.
                                with ui.column().classes('oy-single-card-stat oy-single-card-owned-stat') as owned_stat:
                                    ui.label('Total Owned').classes('oy-single-card-stat-label select-none')
                                    owned_label = ui.label(str(initial_owned_qty)) \
                                        .classes('oy-single-card-stat-value oy-single-card-owned select-text')
                                    owned_locations = ui.label(initial_owned_locations) \
                                        .classes('oy-single-card-owned-locations select-text')
                                owned_locations.set_visibility(bool(initial_owned_locations))

                                if hide_header_stats:
                                    owned_stat.set_visibility(False)

                                lbl_set_name = info_label('Set Name', set_name or 'N/A')
                                lbl_set_code = info_label('Set Code', set_code, 'yellow-500')
                                lbl_rarity = info_label('Rarity', rarity)

                                if not hide_header_stats:
                                    lbl_lang = info_label('Language', language)
                                    lbl_cond = info_label('Condition', condition)
                                    lbl_edition = info_label('Edition', "1st Edition" if first_edition else "Unlimited")
                                else:
                                    # Create placeholders or just skip?
                                    # Since we use variables later in update_display_stats, we must define them.
                                    # But we can hide the UI elements.
                                    # Or simpler: Define them but set visibility false.
                                    lbl_lang = info_label('Language', language)
                                    lbl_lang.parent_slot.parent.set_visibility(False)
                                    lbl_cond = info_label('Condition', condition)
                                    lbl_cond.parent_slot.parent.set_visibility(False)
                                    lbl_edition = info_label('Edition', "1st Edition" if first_edition else "Unlimited")
                                    lbl_edition.parent_slot.parent.set_visibility(False)

                        # Market Prices
                        with ui.element('section').classes('oy-single-card-panel w-full p-5 sm:p-6 mb-5'):
                            ui.label('Market Prices').classes('oy-seclabel mb-3 select-none')
                            with ui.element('div').classes('grid grid-cols-2 lg:grid-cols-4 gap-3 w-full'):
                                tcg_price = '-'
                                cm_price = '-'
                                csi_price = '-'
                                if card.card_prices:
                                    p = card.card_prices[0]
                                    if p.tcgplayer_price: tcg_price = f"${p.tcgplayer_price}"
                                    if p.cardmarket_price: cm_price = f"€{p.cardmarket_price}"
                                    if p.coolstuffinc_price: csi_price = f"${p.coolstuffinc_price}"

                                lbl_tcg = info_label('TCGPlayer', tcg_price, 'green-400')
                                lbl_cm = info_label('CardMarket', cm_price, 'blue-400')
                                lbl_csi = info_label('CoolStuffInc', csi_price, 'orange-400')

                                lbl_set_price = info_label('Set Price', f"${set_price:.2f}" if set_price else "-", 'purple-400')

                                # Immediately trigger stat update to load daily prices for cm_price
                                t = ui.timer(0.1, lambda: update_display_stats(), once=True)
                                active_timers.append(t)

                        def update_display_stats():
                            base_code = input_state['set_base_code']
                            s_name = "N/A"
                            s_price = None

                            if base_code in set_info_map:
                                s_obj = set_info_map[base_code]
                                s_name = s_obj.set_name
                                matched_set = None
                                for s in card.card_sets:
                                    s_img = s.image_id if s.image_id is not None else (card.card_images[0].id if card.card_images else None)
                                    if s.set_code == base_code and s.set_rarity == input_state['rarity'] and s_img == input_state['image_id']:
                                        matched_set = s
                                        break
                                if matched_set and matched_set.set_price:
                                    try: s_price = float(matched_set.set_price)
                                    except: pass

                            lbl_set_name.text = s_name
                            final_code = transform_set_code(base_code, input_state['language'])
                            lbl_set_code.text = final_code
                            lbl_rarity.text = input_state['rarity']
                            lbl_lang.text = input_state['language']
                            lbl_cond.text = input_state['condition']
                            lbl_edition.text = "1st Edition" if input_state['first_edition'] else "Unlimited"

                            lbl_set_price.text = f"${s_price:.2f}" if s_price is not None else "-"

                            # Check for specific variant price in daily JSON
                            c_id_str = str(card.id)
                            matched_variant_id = None
                            if card.card_sets:
                                for s in card.card_sets:
                                    s_img = s.image_id if s.image_id is not None else (card.card_images[0].id if card.card_images else None)
                                    if s.set_code == final_code and s.set_rarity == input_state['rarity'] and s_img == input_state['image_id']:
                                        matched_variant_id = s.variant_id
                                        break

                            if not matched_variant_id:
                                matched_variant_id = generate_variant_id(card.id, final_code, input_state['rarity'], input_state['image_id'])

                            has_cm_daily = False
                            # The printing's newest EUR market value, else the card-level one (D4).
                            info = pricing_service.market_price_info(c_id_str, matched_variant_id)
                            if info is not None and info.get("price") is not None:
                                lbl_cm.text = f"€{float(info['price']):.2f}"
                                has_cm_daily = True
                                source_text = pricing_service.describe_market_source(info)
                                lbl_cm.props(f'title="{source_text}"' if source_text else 'title=""')

                            if not has_cm_daily:
                                # Fallback to default cardmarket price
                                default_cm = '-'
                                if card.card_prices and card.card_prices[0].cardmarket_price:
                                    default_cm = f"€{card.card_prices[0].cardmarket_price}"
                                lbl_cm.text = default_cm
                                lbl_cm.props('title="YGOPRODeck card price"' if default_cm != '-' else 'title=""')

                            cur_owned, locations_text = get_ownership_text(
                                input_state['set_base_code'],
                                input_state['rarity'],
                                input_state['image_id'],
                                input_state['language'],
                                input_state['condition'],
                                input_state['first_edition']
                            )

                            owned_label.text = str(cur_owned)
                            owned_locations.text = locations_text
                            owned_locations.set_visibility(bool(locations_text))

                            update_image()
                            render_chart()

                        chart_container = ui.element('div').classes('oy-single-card-chart w-full mb-5')
                        purchases_container = ui.element('div').classes('w-full mb-5').props('data-testid="variant-purchases"')

                        async def render_purchases(var_id: str) -> None:
                            try:
                                rows = await io_bound(purchases_service.purchases_for_variant, card.id, var_id)
                                basis = await io_bound(purchases_service.cost_basis, card.id, var_id)
                            except Exception as exc:
                                logger.warning("Could not load purchases for %s: %s", var_id, exc)
                                return
                            if purchases_container.is_deleted:
                                return
                            purchases_container.clear()
                            if not rows:
                                return
                            with purchases_container:
                                ui.label('Purchase History').classes('text-sm font-bold text-gray-300 mb-1')
                                for cur, b in sorted(basis.items()):
                                    ui.label(f"Cost basis: {b['quantity']} bought, average {b['average']:.2f} {cur}"
                                             ).classes('text-xs text-gray-400')
                                for r in rows[:20]:
                                    parts = [r['order_date'] or 'No date', r['seller'] or r['platform'],
                                             f"{r['quantity']}× {r['unit_price']:.2f} {r['currency']}",
                                             r['condition'] or '', r['language'] or '',
                                             '1st Edition' if r.get('first_edition') else ('Unlimited' if r.get('first_edition') is False else '')]
                                    ui.link(' · '.join(p for p in parts if p), f"/purchases?order={r['order_id']}").classes('text-xs block')

                        def calculate_daily_averages(card_id: str, var_id: str) -> List[Dict[str, float]]:
                            if not card_id or not var_id:
                                return []

                            c_id_str = str(card_id)
                            if c_id_str not in pricing_service.daily_pricing:
                                return []
                            if var_id not in pricing_service.daily_pricing[c_id_str]:
                                return []

                            var_data = pricing_service.daily_pricing[c_id_str][var_id]

                            # Gather all dates
                            all_dates = set()
                            for source, dates in var_data.items():
                                all_dates.update(dates.keys())

                            sorted_dates = sorted(list(all_dates))
                            avg_prices = []

                            for date_str in sorted_dates:
                                total_price = 0
                                count = 0
                                for source, dates in var_data.items():
                                    if date_str in dates:
                                        total_price += dates[date_str]
                                        count += 1

                                if count > 0:
                                    avg_prices.append({
                                        'date': date_str,
                                        'price': round(total_price / count, 2)
                                    })

                            return avg_prices

                        def render_chart():
                            chart_container.clear()

                            c_id_str = str(card.id)
                            base_code = input_state['set_base_code']
                            final_code = transform_set_code(base_code, input_state['language'])
                            matched_variant_id = None
                            if card.card_sets:
                                for s in card.card_sets:
                                    s_img = s.image_id if s.image_id is not None else (card.card_images[0].id if card.card_images else None)
                                    if s.set_code == final_code and s.set_rarity == input_state['rarity'] and s_img == input_state['image_id']:
                                        matched_variant_id = s.variant_id
                                        break

                            if not matched_variant_id:
                                matched_variant_id = generate_variant_id(card.id, final_code, input_state['rarity'], input_state['image_id'])

                            daily_averages = calculate_daily_averages(card.id, matched_variant_id)
                            background_tasks.create(render_purchases(matched_variant_id), name='variant-purchases')

                            with chart_container:
                                if daily_averages:
                                    dates = [d['date'] for d in daily_averages]
                                    prices = [d['price'] for d in daily_averages]

                                    chart_options = {
                                        'title': {
                                            'text': 'Price History',
                                            'textStyle': {'color': '#a79fc0', 'fontSize': 14}
                                        },
                                        'tooltip': {
                                            'trigger': 'axis',
                                            'formatter': '{b}<br/>{c} €'
                                        },
                                        'xAxis': {
                                            'type': 'category',
                                            'data': dates,
                                            'axisLabel': {'color': '#8f89a3'},
                                            'axisLine': {'lineStyle': {'color': 'rgba(255,255,255,.12)'}}
                                        },
                                        'yAxis': {
                                            'type': 'value',
                                            'axisLabel': {'color': '#8f89a3', 'formatter': '{value} €'},
                                            'splitLine': {'lineStyle': {'color': 'rgba(255,255,255,.07)'}},
                                            'min': 'dataMin'
                                        },
                                        'series': [{
                                            'data': prices,
                                            'type': 'line',
                                            'smooth': True,
                                            'itemStyle': {'color': '#cba6f7'},
                                            'lineStyle': {'color': '#cba6f7', 'width': 2},
                                            'areaStyle': {
                                                'color': {
                                                    'type': 'linear',
                                                    'x': 0, 'y': 0, 'x2': 0, 'y2': 1,
                                                    'colorStops': [{
                                                        'offset': 0, 'color': 'rgba(203, 166, 247, 0.34)'
                                                    }, {
                                                        'offset': 1, 'color': 'rgba(203, 166, 247, 0)'
                                                    }]
                                                }
                                            }
                                        }],
                                        'grid': {
                                            'left': '3%',
                                            'right': '4%',
                                            'bottom': '3%',
                                            'containLabel': True
                                        }
                                    }

                                    ui.echart(chart_options).classes('w-full min-h-[250px] p-2')

                        # Initial render
                        render_chart()

                        self._render_available_sets(card)

        except Exception as e:
            logger.error(f"ERROR in render_collectors_single_view: {e}", exc_info=True)

    async def open_deck_builder(
        self,
        card: ApiCard,
        on_add_callback: Callable[[int, int, str], Any],
        owned_count: int = 0,
        owned_breakdown: Dict[str, Dict[str, Any]] = None
    ):
        try:
             with ui.dialog().props('maximized transition-show=slide-up transition-hide=slide-down') as d, ui.card().classes('oy-single-card-dialog w-full h-full p-0 no-shadow'):
                d.open()
                self._render_close_button(d)

                with ui.element('div').classes('oy-single-card-shell flex flex-col sm:flex-row w-full h-full gap-0'):
                    # Image Column (Simplified, just use default/first image)
                    with ui.column().classes('oy-single-card-art w-full sm:w-[38%] sm:min-w-[300px] h-[42vh] sm:h-full items-center justify-center p-6 sm:p-10 shrink-0 relative'):
                         img_id = card.get_best_image_id()
                         url = card.card_images[0].image_url if card.card_images else None
                         small_url = card.card_images[0].image_url_small if card.card_images else None
                         image_element = ui.image().classes('oy-single-card-image max-h-full max-w-full object-contain')
                         self._setup_high_res_image_logic(img_id, url, small_url, image_element)

                    with ui.column().classes('oy-single-card-content flex-1 h-full p-5 sm:p-8 lg:p-10 overflow-y-auto gap-5'):
                         # Basic Info
                         with ui.column().classes('w-full gap-2 pr-12'):
                             ui.label(card.name).classes('oy-single-card-title text-3xl sm:text-4xl select-text')

                         with ui.element('div').classes('grid grid-cols-2 lg:grid-cols-4 gap-3 w-full'):
                             def stat(label, value):
                                 with ui.column().classes('oy-single-card-stat'):
                                     ui.label(label).classes('oy-single-card-stat-label')
                                     ui.label(str(value) if value is not None else '-').classes('oy-single-card-stat-value')

                             stat('Type', card.type)
                             if 'Monster' in card.type:
                                 stat('ATK', card.atk)
                                 stat('DEF', getattr(card, 'def_', '-'))
                                 stat('Level', card.level)
                                 stat('Race', card.race)
                                 stat('Attribute', card.attribute)
                                 stat('Archetype', card.archetype or '-')
                             else:
                                 stat('Race', card.race)
                                 stat('Archetype', card.archetype or '-')

                         with ui.element('section').classes('oy-single-card-panel w-full p-5 sm:p-6'):
                             ui.markdown(card.desc).classes('oy-single-card-effect select-text')

                         await self._render_collection_status(owned_count, owned_breakdown)

                         # Add to Deck Section
                         with ui.element('section').classes('oy-single-card-panel w-full p-5 sm:p-6'):
                             ui.label('Add to Deck').classes('oy-seclabel mb-3')

                             qty_input = ui.number('Quantity', value=1, min=1, max=3).classes('w-32').props('dark')

                             with ui.row().classes('gap-3 mt-4 flex-wrap'):
                                 async def add(target):
                                     qty = int(qty_input.value or 1)
                                     await on_add_callback(card.id, qty, target)
                                     d.close()

                                 async def add_main(): await add('main')
                                 async def add_side(): await add('side')
                                 async def add_extra(): await add('extra')

                                 if not card.is_extra_deck:
                                     ui.button('Add to Main', on_click=add_main).props('color=positive icon=add')

                                 ui.button('Add to Side', on_click=add_side).props('color=warning text-color=dark icon=add')

                                 if card.is_extra_deck:
                                     ui.button('Add to Extra', on_click=add_extra).props('color=purple icon=add')

                         self._render_available_sets(card)

        except Exception as e:
            logger.error(f"Error opening deck builder view: {e}", exc_info=True)

    def _open_new_art_dialog(self, on_success: Callable[[int], None], on_cancel: Callable[[], None]):
        # State to hold image data (bytes)
        new_art_state = {
            'low_res': None,
            'high_res': None
        }

        # UI Elements references for updates
        previews = {
            'low_res': None,
            'high_res': None
        }

        with ui.dialog() as new_art_d, ui.card().classes('oy-single-card-dialog w-[90vw] max-w-5xl p-6 sm:p-8'):

            def on_close():
                on_cancel()

            new_art_d.on('close', on_close)

            ui.label('Add New Artstyle').classes('oy-single-card-title text-2xl sm:text-3xl mt-1')
            ui.label('Both Low Resolution (Standard) and High Resolution images are required.').classes('oy-text-muted mb-4')

            def update_preview(key, content: bytes):
                if not content: return
                try:
                    # Convert bytes to base64 for preview
                    b64 = base64.b64encode(content).decode('utf-8')
                    src = f"data:image/jpeg;base64,{b64}"
                    if previews[key]:
                        previews[key].source = src
                        previews[key].update()
                except Exception as e:
                    logger.error(f"Error updating preview for {key}: {e}")

            async def process_image_input(key, content: bytes):
                try:
                    # Validate/Convert to JPEG
                    img = Image.open(io.BytesIO(content))
                    img = img.convert('RGB')
                    out = io.BytesIO()
                    img.save(out, 'JPEG', quality=90)
                    final_content = out.getvalue()

                    new_art_state[key] = final_content
                    update_preview(key, final_content)
                    ui.notify(f"{'Low' if key == 'low_res' else 'High'} Res image updated!", type='positive')
                except Exception as e:
                    logger.error(f"Error processing image input: {e}")
                    ui.notify(f"Invalid image data: {e}", type='negative')

            def render_input_column(key, title):
                with ui.column().classes('oy-single-card-panel w-full flex-1 p-4 sm:p-5'):
                    ui.label(title).classes('text-lg font-semibold text-white mb-2')

                    # Preview Area
                    with ui.element('div').classes('oy-single-card-art w-full aspect-[2/3] mb-4 flex items-center justify-center overflow-hidden rounded-xl relative border border-white/10'):
                        previews[key] = ui.image().classes('w-full h-full object-contain')
                        ui.label('No Image').classes('absolute oy-text-faint text-sm')

                    # Inputs
                    ui.label('Input Method (New input overwrites existing)').classes('oy-label mb-1')

                    # 1. URL
                    url_input = ui.input('Image URL').props('dark dense').classes('w-full')

                    async def download_url():
                        url = url_input.value
                        if not url: return
                        ui.notify('Downloading...', type='info')
                        try:
                            resp = await run.io_bound(requests.get, url)
                            if resp.status_code == 200:
                                await process_image_input(key, resp.content)
                            else:
                                ui.notify(f"Download failed: {resp.status_code}", type='negative')
                        except Exception as e:
                            ui.notify(f"Error: {e}", type='negative')

                    ui.button('Download URL', on_click=download_url).props('color=secondary icon=cloud_download dense').classes('w-full mb-2')

                    # 2. Clipboard
                    async def paste_clipboard():
                        try:
                            js_code = """
                            (async () => {
                                try {
                                    const items = await navigator.clipboard.read();
                                    for (const item of items) {
                                        const imageType = item.types.find(type => type.startsWith('image/'));
                                        if (imageType) {
                                            const blob = await item.getType(imageType);
                                            return await new Promise((resolve) => {
                                                const reader = new FileReader();
                                                reader.onload = () => resolve(reader.result);
                                                reader.readAsDataURL(blob);
                                            });
                                        }
                                    }
                                    return null;
                                } catch (err) {
                                    return 'ERROR: ' + err.message;
                                }
                            })()
                            """
                            data_url = await ui.run_javascript(js_code, timeout=5.0)

                            if not data_url:
                                ui.notify('No image found in clipboard.', type='warning')
                                return

                            if isinstance(data_url, str) and data_url.startswith('ERROR:'):
                                ui.notify(f"Clipboard Error: {data_url[7:]}", type='negative')
                                return

                            if ',' in data_url:
                                _, encoded = data_url.split(',', 1)
                                content = base64.b64decode(encoded)
                                await process_image_input(key, content)
                            else:
                                ui.notify('Invalid clipboard data.', type='negative')
                        except Exception as e:
                            ui.notify(f"Paste failed: {e}", type='negative')

                    ui.button('Paste Clipboard', on_click=paste_clipboard).props('color=accent icon=content_paste dense').classes('w-full mb-2')

                    # 3. Upload
                    async def handle_upload(e):
                        try:
                            file_obj = getattr(e, 'content', getattr(e, 'file', None))
                            if not file_obj:
                                ui.notify("No file content found", type='negative')
                                return
                            content = await file_obj.read()
                            await process_image_input(key, content)
                        except Exception as err:
                            logger.error(f"Upload error: {err}")
                            ui.notify(f"Upload failed: {err}", type='negative')

                    ui.upload(on_upload=handle_upload, auto_upload=True).props('accept=".jpg,.jpeg,.png,.webp" dark dense flat').classes('w-full')

            # Layout
            with ui.row().classes('w-full gap-4 flex-col sm:flex-row'):
                render_input_column('low_res', 'Low Resolution (Standard)')
                render_input_column('high_res', 'High Resolution')

            ui.separator().classes('my-4')

            # Footer Actions
            with ui.row().classes('w-full justify-end gap-4'):
                ui.button('Cancel', on_click=new_art_d.close).props('flat color=white')

                async def save_final():
                    if not new_art_state['low_res'] or not new_art_state['high_res']:
                        ui.notify('Both Low and High resolution images are required.', type='warning')
                        return

                    # Generate ID
                    while True:
                        new_id = random.randint(100000000, 999999999)
                        if not image_manager.image_exists(new_id):
                            break

                    # Save Files
                    try:
                        # Ensure data dir exists
                        # get_local_path returns full path including filename
                        path_low = image_manager.get_local_path(new_id, high_res=False)
                        os.makedirs(os.path.dirname(path_low), exist_ok=True)

                        with open(path_low, 'wb') as f:
                            f.write(new_art_state['low_res'])

                        path_high = image_manager.get_local_path(new_id, high_res=True)
                        with open(path_high, 'wb') as f:
                            f.write(new_art_state['high_res'])

                        # Success
                        ui.notify('New artwork saved!', type='positive')

                        # Disable on_close handler to prevent cancel callback
                        new_art_d.on('close', None)
                        new_art_d.close()

                        on_success(new_id)

                    except Exception as e:
                        logger.error(f"Error saving new artwork files: {e}")
                        ui.notify(f"Save failed: {e}", type='negative')

                ui.button('Save Picture', on_click=save_final).props('color=positive icon=save')

        new_art_d.open()

    async def open_db_edit_view(
        self,
        card: ApiCard,
        variant_id: str,
        set_code: str,
        rarity: str,
        image_id: int,
        on_save_callback: Callable[[str, str, int, str], Any],
        on_delete_callback: Callable[[], Any] = None,
        on_add_callback: Callable[[str, str, int], Any] = None,
        known_variants: List[Any] = None,
        on_save_card_callback: Callable[[Dict[str, Any]], Any] = None,
    ):
        try:
            # find variant to get its cardmarket_url
            cm_url = ""
            if card.card_sets:
                for s in card.card_sets:
                    if s.variant_id == variant_id:
                        cm_url = s.cardmarket_url or ""
                        break

            input_state = {
                'set_code': set_code,
                'rarity': rarity,
                'image_id': image_id,
                'cardmarket_url': cm_url
            }

            with ui.dialog().props('maximized transition-show=slide-up transition-hide=slide-down') as d, ui.card().classes('oy-single-card-dialog w-full h-full p-0 no-shadow'):
                d.open()
                self._render_close_button(d)

                with ui.element('div').classes('oy-single-card-shell flex flex-col sm:flex-row w-full h-full gap-0'):
                    # Image Column
                    with ui.column().classes('oy-single-card-art w-full sm:w-[38%] sm:min-w-[300px] h-[42vh] sm:h-full items-center justify-center p-6 sm:p-10 shrink-0 relative'):
                        image_element = ui.image().classes('oy-single-card-image max-h-full max-w-full object-contain')

                        def update_image():
                            img_id = input_state['image_id']
                            high_res_remote_url = None
                            low_res_url = None

                            if card.card_images:
                                for img in card.card_images:
                                    if img.id == img_id:
                                        high_res_remote_url = img.image_url
                                        low_res_url = img.image_url_small
                                        break
                                # Fallback if specific ID not found in images (legacy/custom)
                                if not low_res_url:
                                    low_res_url = card.card_images[0].image_url_small if card.card_images else None

                            self._setup_high_res_image_logic(
                                img_id,
                                high_res_remote_url,
                                low_res_url,
                                image_element,
                                current_id_check=lambda: input_state['image_id'] == img_id
                            )

                        update_image()

                    with ui.column().classes('oy-single-card-content flex-1 h-full p-5 sm:p-8 lg:p-10 overflow-y-auto gap-5'):
                        # Header
                        with ui.column().classes('w-full gap-1 pr-12'):
                            ui.label(f"Edit Database Entry: {card.name}").classes('oy-single-card-title text-2xl sm:text-3xl')
                            ui.label(f"Card ID: {card.id}").classes('oy-single-card-meta')
                            ui.label(f"Variant ID: {variant_id}").classes('oy-single-card-meta')

                        if on_save_card_callback:
                            self._render_card_fields_form(card, on_save_card_callback)

                        # Form
                        with ui.card().classes('oy-single-card-panel w-full p-5 sm:p-6 gap-5'):
                            ui.label('Edit Variant Details').classes('text-h6')

                            # Set Code Input
                            ui.input('Set Code', value=input_state['set_code'],
                                     on_change=lambda e: input_state.update({'set_code': e.value})).classes('w-full').props('dark')

                            # Rarity Select
                            rarity_options = list(STANDARD_RARITIES)
                            if input_state['rarity'] not in rarity_options:
                                rarity_options.append(input_state['rarity'])

                            ui.select(rarity_options, label='Rarity', value=input_state['rarity'],
                                      on_change=lambda e: input_state.update({'rarity': e.value})).classes('w-full').props('dark')

                            # Image/Artstyle Select
                            art_options = {}
                            if card.card_images:
                                for i, img in enumerate(card.card_images):
                                    art_options[img.id] = f"Artwork {i+1} (ID: {img.id})"

                            # Add custom arts from other variants
                            if known_variants:
                                for v in known_variants:
                                    vid = v.image_id
                                    if vid and vid not in art_options:
                                        art_options[vid] = f"Custom (ID: {vid})"

                            if card.card_sets:
                                for cset in card.card_sets:
                                    vid = cset.image_id
                                    if vid and vid not in art_options:
                                        art_options[vid] = f"Custom (ID: {vid})"

                            # Ensure current image_id is in options
                            if input_state['image_id'] not in art_options:
                                art_options[input_state['image_id']] = f"Custom/Unknown (ID: {input_state['image_id']})"

                            art_options['NEW'] = "+ New Artstyle"

                            art_select = ui.select(art_options, label='Artwork / Image ID', value=input_state['image_id'])
                            art_select.classes('w-full').props('dark')

                            def open_new_art_dialog():
                                def on_success(new_id):
                                    art_options[new_id] = f"Custom Art (ID: {new_id})"
                                    art_select.options = art_options
                                    art_select.value = new_id
                                    art_select.update()

                                def on_cancel():
                                    if art_select.value == 'NEW':
                                        art_select.value = input_state['image_id']

                                self._open_new_art_dialog(on_success, on_cancel)

                            def on_art_change(e):
                                if e.value == 'NEW':
                                    open_new_art_dialog()
                                else:
                                    input_state['image_id'] = e.value
                                    update_image()

                            art_select.on_value_change(on_art_change)

                            # Cardmarket URL input
                            ui.input('Cardmarket URL', value=input_state['cardmarket_url'],
                                     on_change=lambda e: input_state.update({'cardmarket_url': e.value})).classes('w-full').props('dark')

                            ui.separator().classes('q-my-md')

                            # Actions
                            with ui.row().classes('w-full justify-between gap-4 flex-wrap'):
                                with ui.row().classes('items-center gap-2'):
                                    if on_delete_callback:
                                        async def confirm_delete():
                                            with ui.dialog() as del_d, ui.card():
                                                ui.label('Are you sure you want to delete this variant?').classes('text-lg font-bold')
                                                ui.label('This cannot be undone. Deleted cards can only be restored via the API.')
                                                with ui.row().classes('w-full justify-end'):
                                                    ui.button('Cancel', on_click=del_d.close).props('flat')
                                                    async def do_delete():
                                                        del_d.close()
                                                        await on_delete_callback()
                                                        d.close()
                                                    ui.button('Delete', on_click=do_delete).props('color=negative')
                                            del_d.open()

                                        ui.button('Delete Variant', on_click=confirm_delete).props('color=negative icon=delete flat')

                                    if on_add_callback:
                                        async def do_add():
                                            await on_add_callback(
                                                input_state['set_code'],
                                                input_state['rarity'],
                                                input_state['image_id']
                                            )
                                        ui.button('Add Variant', on_click=do_add).props('color=secondary icon=add_circle outline')

                                with ui.row().classes('gap-4'):
                                    ui.button('Cancel', on_click=d.close).props('flat color=white')

                                    async def save():
                                        success = await on_save_callback(
                                            input_state['set_code'],
                                            input_state['rarity'],
                                            input_state['image_id'],
                                            input_state['cardmarket_url']
                                        )
                                        if success:
                                            d.close()
                                            ui.notify('Changes saved to database.', type='positive')
                                        else:
                                            ui.notify('Failed to save changes.', type='negative')

                                    ui.button('Save Changes', on_click=save).props('color=positive icon=save')

        except Exception as e:
            logger.error(f"Error opening db edit view: {e}", exc_info=True)

    def _render_card_fields_form(self, card: ApiCard, on_save: Callable[[Dict[str, Any]], Any]) -> None:
        """Card text and stats; saved edits are kept across database refreshes."""
        original = {
            'name': card.name, 'desc': card.desc or '', 'archetype': card.archetype or '',
            'atk': card.atk, 'def': card.def_, 'level': card.level,
        }
        values = dict(original)
        with ui.expansion('Edit Card Details', icon='edit_note').classes('oy-single-card-panel w-full') \
                .props('data-testid="db-card-details"'):
            with ui.column().classes('w-full gap-3 p-2'):
                ui.input('Name', value=values['name'],
                         on_change=lambda e: values.update({'name': e.value})).classes('w-full').props('dark')
                ui.textarea('Card Text', value=values['desc'],
                            on_change=lambda e: values.update({'desc': e.value})).classes('w-full').props('dark autogrow')
                ui.input('Archetype', value=values['archetype'],
                         on_change=lambda e: values.update({'archetype': e.value})).classes('w-full').props('dark')
                stats_row = ui.row().classes('w-full gap-3 no-wrap')
                stats_row.set_visibility('Monster' in (card.type or '') or card.type == 'Token')  # none for Spells/Traps
                with stats_row:
                    for key, label in (('atk', 'ATK'), ('def', 'DEF'), ('level', 'Level/Rank')):
                        ui.number(label, value=values[key], format='%d',
                                  on_change=lambda e, k=key: values.update({k: None if e.value is None else int(e.value)})) \
                            .classes('flex-1').props('dark clearable')

                async def save_card():
                    def norm(key, value):
                        return None if key == 'archetype' and value == '' else value
                    changed = {
                        key: norm(key, value) for key, value in values.items()
                        if norm(key, value) != norm(key, original[key])
                    }
                    if not changed:
                        ui.notify('No card changes to save.', type='info')
                        return
                    if not (values['name'] or '').strip():
                        ui.notify('Name must not be empty.', type='warning')
                        return
                    if await on_save(changed):
                        original.update(values)
                        ui.notify('Card details saved; they are kept when the database is refreshed.', type='positive')
                    else:
                        ui.notify('Failed to save card details.', type='negative')

                ui.button('Save Card Details', on_click=save_card).props('color=positive icon=save outline')

    async def open_db_consolidated_view(
        self,
        card: ApiCard,
        variants: List[Any],
        on_apply_art: Callable[[List[str], int], Any],
        on_add_variant: Callable[[List[Any], int], Any]
    ):
        try:
            # Prepare initial state
            # Sort variants by Set Code
            sorted_variants = sorted(variants, key=lambda x: x.set_code)

            # Default selected image ID (first available)
            default_image_id = None
            if card.card_images:
                default_image_id = card.card_images[0].id
            elif variants:
                default_image_id = variants[0].image_id

            state = {
                'selected_image_id': default_image_id,
                'selected_variant_ids': set(),  # Set of selected variant IDs
                'all_selected': False
            }

            with ui.dialog().props('maximized transition-show=slide-up transition-hide=slide-down') as d, ui.card().classes('oy-single-card-dialog w-full h-full p-0 no-shadow'):
                d.open()
                self._render_close_button(d)

                with ui.element('div').classes('oy-single-card-shell flex flex-col sm:flex-row w-full h-full gap-0'):
                    # --- Left Column: Image Preview ---
                    with ui.column().classes('oy-single-card-art w-full sm:w-[38%] sm:min-w-[300px] h-[42vh] sm:h-full items-center justify-center p-6 sm:p-10 shrink-0 relative'):
                        image_element = ui.image().classes('oy-single-card-image max-h-full max-w-full object-contain')

                        def update_preview_image():
                            img_id = state['selected_image_id']
                            high_res_remote_url = None
                            low_res_url = None

                            if card.card_images:
                                for img in card.card_images:
                                    if img.id == img_id:
                                        high_res_remote_url = img.image_url
                                        low_res_url = img.image_url_small
                                        break

                            # Fallback
                            if not low_res_url:
                                low_res_url = card.card_images[0].image_url_small if card.card_images else None

                            self._setup_high_res_image_logic(
                                img_id,
                                high_res_remote_url,
                                low_res_url,
                                image_element,
                                current_id_check=lambda: state['selected_image_id'] == img_id
                            )

                        update_preview_image()

                    # --- Right Column: List & Controls ---
                    with ui.column().classes('oy-single-card-content flex-1 h-full p-5 sm:p-8 lg:p-10 overflow-y-auto gap-5'):
                        # Header
                        with ui.column().classes('w-full gap-1 pr-12'):
                            ui.label(f"Consolidated View: {card.name}").classes('oy-single-card-title text-2xl sm:text-3xl')
                            ui.label(f"Card ID: {card.id}").classes('oy-single-card-meta')
                            ui.label(f"Total Variants: {len(sorted_variants)}").classes('oy-text-muted text-sm')

                        # --- Variant List ---
                        with ui.card().classes('oy-single-card-panel w-full p-0 flex-grow overflow-hidden flex flex-col'):
                            # Table Header
                            with ui.grid(columns=12).classes('oy-single-card-table-header w-full px-3 py-3 items-center oy-label gap-2'):
                                # Select All Checkbox
                                select_all_cb = ui.checkbox(value=False).props('dense dark').classes('col-span-1 flex justify-center')
                                ui.label('Set Code').classes('col-span-4')
                                ui.label('Rarity').classes('col-span-4')
                                ui.label('Image ID').classes('col-span-3 text-right')

                            # Scrollable List Area
                            with ui.scroll_area().classes('flex-grow w-full p-2'):
                                checkboxes = {}
                                updating_batch = [False]  # Mutable flag for closure

                                for v in sorted_variants:
                                    with ui.grid(columns=12).classes('oy-single-card-table-row w-full px-3 py-3 items-center gap-2'):
                                        cb = ui.checkbox(value=False).props('dense dark').classes('col-span-1 flex justify-center')
                                        checkboxes[v.variant_id] = cb

                                        def on_cb_change(e, vid=v.variant_id):
                                            if updating_batch[0]:
                                                return

                                            if e.value:
                                                state['selected_variant_ids'].add(vid)
                                                # Check if all selected now? (Optional optimization)
                                            else:
                                                state['selected_variant_ids'].discard(vid)
                                                state['all_selected'] = False
                                                if select_all_cb.value:
                                                    updating_batch[0] = True
                                                    select_all_cb.value = False
                                                    updating_batch[0] = False

                                        cb.on_value_change(on_cb_change)

                                        # Row Content
                                        ui.label(v.set_code).classes('col-span-4 font-mono text-yellow-500 font-bold')
                                        ui.label(v.rarity).classes('col-span-4 truncate')
                                        ui.label(str(v.image_id)).classes('col-span-3 oy-text-muted text-right font-mono')

                                # Select All Logic
                                def toggle_select_all(e):
                                    if updating_batch[0]:
                                        return

                                    is_checked = e.value
                                    state['all_selected'] = is_checked
                                    state['selected_variant_ids'] = set()

                                    updating_batch[0] = True
                                    try:
                                        for vid, cb in checkboxes.items():
                                            if cb.value != is_checked:
                                                cb.value = is_checked
                                                cb.update() # Ensure UI update
                                            if is_checked:
                                                state['selected_variant_ids'].add(vid)
                                    finally:
                                        updating_batch[0] = False

                                select_all_cb.on_value_change(toggle_select_all)


                        # --- Controls Panel ---
                        with ui.card().classes('oy-single-card-panel w-full p-5'):
                            ui.label('Batch Actions').classes('text-h6 mb-2')

                            with ui.row().classes('w-full items-end gap-4'):
                                # Art Style Selector
                                art_options = {}
                                if card.card_images:
                                    for i, img in enumerate(card.card_images):
                                        art_options[img.id] = f"Artwork {i+1} (ID: {img.id})"

                                # Add custom arts from other variants
                                for v in variants:
                                    vid = v.image_id
                                    if vid and vid not in art_options:
                                        art_options[vid] = f"Custom (ID: {vid})"

                                # Ensure default is in options
                                if state['selected_image_id'] and state['selected_image_id'] not in art_options:
                                    art_options[state['selected_image_id']] = f"Custom ({state['selected_image_id']})"

                                art_options['NEW'] = "+ New Artstyle"

                                art_select = ui.select(art_options, label='Target Art Style', value=state['selected_image_id'])
                                art_select.classes('flex-grow').props('dark')

                                def on_art_change(e):
                                    if e.value == 'NEW':
                                        def on_success(new_id):
                                            # Update local options
                                            art_options[new_id] = f"Custom Art (ID: {new_id})"
                                            art_select.options = art_options

                                            # Update state and selection
                                            state['selected_image_id'] = new_id
                                            art_select.value = new_id
                                            art_select.update()

                                            update_preview_image()

                                        def on_cancel():
                                            if art_select.value == 'NEW':
                                                art_select.value = state['selected_image_id']

                                        self._open_new_art_dialog(on_success, on_cancel)
                                    else:
                                        state['selected_image_id'] = e.value
                                        update_preview_image()

                                art_select.on_value_change(on_art_change)

                                # Buttons
                                async def do_apply():
                                    selected = list(state['selected_variant_ids'])
                                    if not selected:
                                        ui.notify('No variants selected.', type='warning')
                                        return

                                    await on_apply_art(selected, state['selected_image_id'])
                                    d.close()

                                async def do_add():
                                    selected_ids = list(state['selected_variant_ids'])
                                    if not selected_ids:
                                        ui.notify('No variants selected.', type='warning')
                                        return

                                    # Find the actual variant objects
                                    selected_objs = [v for v in sorted_variants if v.variant_id in state['selected_variant_ids']]

                                    await on_add_variant(selected_objs, state['selected_image_id'])
                                    d.close()

                                ui.button('Apply Art', on_click=do_apply).props('color=secondary icon=brush')
                                ui.button('Add as New Variant', on_click=do_add).props('color=secondary icon=add_circle')

        except Exception as e:
            logger.error(f"Error opening consolidated view: {e}", exc_info=True)
