from nicegui import ui, run
from src.core.audit import audited
from src.core.persistence import persistence, sanitize_collection_filename
from src.ui.save_conflict import save_collection_from_ui
from src.services.pending_changelog import PendingChangelog
from src.core.changelog_manager import changelog_manager
from src.core.models import Collection, CollectionCard, CollectionVariant, CollectionEntry, Card, CardMetadata
from src.services.ygo_api import ygo_service, ApiCard
from src.services.image_manager import image_manager
from src.core.config import config_manager
from src.core.utils import transform_set_code, generate_variant_id, normalize_set_code, LANGUAGE_COUNTRY_MAP, REGION_TO_LANGUAGE_MAP, is_set_code_compatible, extract_language_code
from src.ui.components.filter_pane import FilterPane
from src.ui.components.single_card_view import SingleCardView
from src.ui.theme import METRIC_VALUE_CLASSES, page_header
from src.services.collection_editor import CollectionEditor
from src.services.pricing_service import pricing_service
from src.services.search_service import SearchService, search_service
from dataclasses import dataclass, field, replace
from typing import List, Optional, Dict, Set, Callable, Tuple
from urllib.parse import urlencode
import asyncio
import traceback
import re
import logging
import os

logger = logging.getLogger(__name__)

COLLECTION_DESKTOP_PAGE_SIZE = 48
COLLECTION_MOBILE_PAGE_SIZE = 12
COLLECTION_MOBILE_BREAKPOINT = 639

# Phone widths get 2 columns so a card stays legible (~170px wide at 390px viewport);
# four columns squeezed each card down to ~70px. Tablet and up keep the denser grid.
CARD_GRID_COLUMNS = ('grid-cols-2 sm:grid-cols-3 md:grid-cols-6 '
                     'lg:grid-cols-8 xl:grid-cols-10 2xl:grid-cols-12')

@dataclass
class CardViewModel:
    api_card: ApiCard
    owned_quantity: int
    is_owned: bool
    lowest_price: float = 0.0
    owned_languages: Set[str] = field(default_factory=set)
    owned_conditions: Set[str] = field(default_factory=set)
    owned_storages: Set[str] = field(default_factory=set)
    storage_entries: List[CollectionEntry] = field(default_factory=list)


def build_storage_navigation_url(
    location: str,
    position: Optional[str] = None,
    collection_file: Optional[str] = None,
) -> str:
    params = {'location': location}
    if position:
        params['position'] = position
    if collection_file:
        params['collection'] = collection_file
    return f"/storage?{urlencode(params)}"


def _unique_storage_chips(entries: List[CollectionEntry], max_chips: int = 2) -> List[Tuple[str, Optional[str], int]]:
    """Aggregates entries into unique (storage_location, storage_position, qty) tuples for UI chips."""
    counts: Dict[Tuple[str, Optional[str]], int] = {}
    for e in entries:
        if e.quantity <= 0 or not e.storage_location:
            continue
        key = (e.storage_location, e.storage_position)
        counts[key] = counts.get(key, 0) + e.quantity
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0][0].lower(), (kv[0][1] or '').lower()))
    return [(loc, pos, qty) for (loc, pos), qty in ordered[:max_chips]]

@dataclass
class CollectorRow:
    api_card: ApiCard
    set_code: str
    set_name: str
    rarity: str
    price: float
    image_url: str
    owned_count: int
    is_owned: bool
    language: str
    condition: str
    first_edition: bool
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    entries: List[CollectionEntry] = field(default_factory=list)

def build_consolidated_vms(api_cards: List[ApiCard], owned_details: Dict[int, CollectionCard]) -> List[CardViewModel]:
    vms = []
    for card in api_cards:
        c_card = owned_details.get(card.id)
        qty = c_card.total_quantity if c_card else 0
        owned_langs = set()
        owned_conds = set()
        owned_storages = set()
        storage_entries: List[CollectionEntry] = []
        if c_card:
            for v in c_card.variants:
                for e in v.entries:
                    if e.quantity <= 0:
                        continue
                    owned_langs.add(e.language)
                    owned_conds.add(e.condition)
                    owned_storages.add(e.storage_location if e.storage_location else 'None')
                    storage_entries.append(e)

        lowest = 0.0
        prices = []
        if card.card_prices:
            p = card.card_prices[0]
            for val in [p.cardmarket_price, p.tcgplayer_price, p.coolstuffinc_price]:
                 if val:
                     try:
                         prices.append(float(val))
                     except:
                         pass
        if prices:
            lowest = min(prices)

        vms.append(CardViewModel(card, qty, qty > 0, lowest, owned_langs, owned_conds, owned_storages, storage_entries))
    return vms


def get_display_price_for_variant(card: ApiCard, variant_id: Optional[str] = None, set_code: Optional[str] = None, rarity: Optional[str] = None, image_id: Optional[int] = None) -> float:
    """Helper to get the daily cardmarket price for UI display, falling back to set_price, and then general cardmarket_price"""
    price = 0.0
    matched_variant_id = variant_id
    default_image_id = card.card_images[0].id if card.card_images else None
    effective_image_id = image_id if image_id is not None else default_image_id

    # Find the matching ApiCardSet to use for variant_id resolution and set_price fallback
    matched_set = None
    if card.card_sets:
        for s in card.card_sets:
            # Match by variant_id if provided
            if matched_variant_id and s.variant_id == matched_variant_id:
                matched_set = s
                break

            # Match by characteristics if provided
            if set_code and rarity:
                s_img = s.image_id if s.image_id is not None else default_image_id
                if s.set_code == set_code and s.set_rarity == rarity and s_img == effective_image_id:
                    matched_set = s
                    matched_variant_id = s.variant_id
                    break

    # If we couldn't find a variant ID but have attributes, generate one deterministically
    if not matched_variant_id and set_code and rarity:
        matched_variant_id = generate_variant_id(card.id, set_code, rarity, effective_image_id)

    # 1. Try daily pricing
    if matched_variant_id:
        try:
            c_id_str = str(card.id)
            v_id_str = str(matched_variant_id)
            if c_id_str in pricing_service.daily_pricing and v_id_str in pricing_service.daily_pricing[c_id_str]:
                cm_data = pricing_service.daily_pricing[c_id_str][v_id_str].get('cardmarket', {})
                if cm_data:
                    latest_date = max(cm_data.keys())
                    return float(cm_data[latest_date])
        except Exception:
            pass

    # 2. Fallback to set_price from matching set
    if matched_set and matched_set.set_price:
        try:
            return float(matched_set.set_price)
        except Exception:
            pass

    # 3. Fallback to general cardmarket_price on card
    if card.card_prices and card.card_prices[0].cardmarket_price:
        try:
            return float(card.card_prices[0].cardmarket_price)
        except Exception:
            pass

    return price

def build_collector_rows(api_cards: List[ApiCard], owned_details: Dict[int, CollectionCard], language: str) -> List[CollectorRow]:
    rows = []

    for card in api_cards:
        c_card = owned_details.get(card.id)

        owned_variants = {v.variant_id: v for v in c_card.variants} if c_card else {}
        processed_variant_ids = set()

        img_url = card.card_images[0].image_url_small if card.card_images else None
        default_image_id = card.card_images[0].id if card.card_images else None

        # 1. Group API sets by (normalized_code, rarity)
        api_groups = {} # (norm_code, rarity) -> List[ApiCardSet]
        if card.card_sets:
            for cset in card.card_sets:
                norm = normalize_set_code(cset.set_code)
                key = (norm, cset.set_rarity)
                if key not in api_groups: api_groups[key] = []
                api_groups[key].append(cset)

        # 2. Process Groups
        for (norm_code, rarity), group_sets in api_groups.items():
            matched_owned = []

            # Find owned variants belonging to this group
            for var_id, var in owned_variants.items():
                if var_id in processed_variant_ids:
                    continue

                # Check compatibility
                # Exact variant ID match? (Ideally yes, if API variant ID matches)
                # Or fuzzy match on normalized code + rarity

                # Note: normalize_set_code is cheap
                var_norm = normalize_set_code(var.set_code)
                if var_norm == norm_code and var.rarity == rarity:
                     matched_owned.append(var)
                     processed_variant_ids.add(var_id)

            if matched_owned:
                # Create rows for owned variants
                for cv in matched_owned:
                    groups = {}
                    for entry in cv.entries:
                        k = (entry.language, entry.condition, entry.first_edition)
                        groups[k] = groups.get(k, 0) + entry.quantity

                    # Resolve image
                    row_img_url = img_url
                    if cv.image_id:
                         for img in card.card_images:
                             if img.id == cv.image_id:
                                 row_img_url = img.image_url_small
                                 break

                    # Get Set Name/Price from API group if possible (best effort match)
                    # We can pick the API set that matches the owned set code best
                    best_api_set = group_sets[0]
                    for s in group_sets:
                        if s.set_code == cv.set_code:
                            best_api_set = s
                            break

                    set_name = best_api_set.set_name
                    price = get_display_price_for_variant(card, cv.variant_id, cv.set_code, rarity, cv.image_id)

                    for (lang, cond, first), qty in groups.items():
                        group_entries = [e for e in cv.entries if e.language == lang and e.condition == cond and e.first_edition == first]
                        rows.append(CollectorRow(
                            api_card=card,
                            set_code=cv.set_code,
                            set_name=set_name,
                            rarity=rarity,
                            price=price,
                            image_url=row_img_url,
                            owned_count=qty,
                            is_owned=True,
                            language=lang,
                            condition=cond,
                            first_edition=first,
                            image_id=cv.image_id,
                            variant_id=cv.variant_id,
                            entries=group_entries
                        ))
            else:
                # Create ONE unowned row for this group
                # Pick representative set
                # Priority: Match 'language' arg, then 'EN', then first
                representative = None

                # Try exact language match (Explicit Region)
                for s in group_sets:
                    if extract_language_code(s.set_code) == language.upper():
                        representative = s
                        break

                if not representative:
                     # Try compatible match (e.g. Base codes for any language)
                    for s in group_sets:
                        if is_set_code_compatible(s.set_code, language):
                            representative = s
                            break

                if not representative:
                    # Try EN
                    for s in group_sets:
                        if is_set_code_compatible(s.set_code, "EN"):
                            representative = s
                            break

                if not representative:
                    representative = group_sets[0]

                set_name = representative.set_name
                set_code = representative.set_code
                price = get_display_price_for_variant(card, representative.variant_id, set_code, rarity, representative.image_id)

                row_img_url = img_url
                if representative.image_id:
                     for img in card.card_images:
                         if img.id == representative.image_id:
                             row_img_url = img.image_url_small
                             break

                # Determine base language for display
                base_lang = "EN"
                if "-" in set_code:
                    parts = set_code.split('-')
                    if len(parts) > 1:
                        reg_match = re.match(r'^([A-Za-z]+)', parts[1])
                        if reg_match:
                            r = reg_match.group(1).upper()
                            if r in REGION_TO_LANGUAGE_MAP:
                                base_lang = REGION_TO_LANGUAGE_MAP[r]
                            elif r in ['EN', 'DE', 'FR', 'IT', 'PT', 'ES', 'JP']: # Fallback
                                base_lang = r

                rows.append(CollectorRow(
                    api_card=card,
                    set_code=set_code,
                    set_name=set_name,
                    rarity=rarity,
                    price=price,
                    image_url=row_img_url,
                    owned_count=0,
                    is_owned=False,
                    language=base_lang,
                    condition="Near Mint",
                    first_edition=False,
                    image_id=representative.image_id,
                    variant_id=representative.variant_id
                ))

        # 3. Handle Custom/Unknown Variants
        for var_id, cv in owned_variants.items():
            if var_id not in processed_variant_ids:
                groups = {}
                for entry in cv.entries:
                    k = (entry.language, entry.condition, entry.first_edition)
                    groups[k] = groups.get(k, 0) + entry.quantity

                row_img_url = img_url
                if cv.image_id:
                     for img in card.card_images:
                         if img.id == cv.image_id:
                             row_img_url = img.image_url_small
                             break

                for (lang, cond, first), qty in groups.items():
                     group_entries = [e for e in cv.entries if e.language == lang and e.condition == cond and e.first_edition == first]
                     rows.append(CollectorRow(
                        api_card=card,
                        set_code=cv.set_code,
                        set_name="Custom / Unmatched",
                        rarity=cv.rarity,
                        price=get_display_price_for_variant(card, cv.variant_id, cv.set_code, cv.rarity, cv.image_id),
                        image_url=row_img_url,
                        owned_count=qty,
                        is_owned=True,
                        language=lang,
                        condition=cond,
                        first_edition=first,
                        image_id=cv.image_id,
                        variant_id=cv.variant_id,
                        entries=group_entries
                    ))

        # 4. Fallback if no sets in API and no owned variants
        if not card.card_sets and not owned_variants:
             rows.append(CollectorRow(
                    api_card=card,
                    set_code="N/A",
                    set_name="No Set Info",
                    rarity="Common",
                    price=get_display_price_for_variant(card, None),
                    image_url=img_url,
                    owned_count=0,
                    is_owned=False,
                    language="EN",
                    condition="Near Mint",
                    first_edition=False,
                    image_id=default_image_id,
                    variant_id=None
                ))

    return rows

class CollectionPage:
    def __init__(self):
        # Load persisted UI state
        saved_state = persistence.load_ui_state()

        self.state = {
            'cards_consolidated': [],
            'cards_collectors': [],
            'filtered_items': [],
            'current_collection': None,
            'selected_file': None,
            'available_sets': [],
            'available_monster_races': [],
            'available_st_races': [],
            'available_archetypes': [],
            'available_card_types': ['Monster', 'Spell', 'Trap', 'Skill'],
            'max_owned_quantity': 100,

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
            'filter_storage': [],
            'available_storage': [],
            'only_owned': saved_state.get('collection_only_owned', False),
            'language': config_manager.get_language(),
            'sort_by': saved_state.get('collection_sort_by', 'Name'),
            'sort_descending': saved_state.get('collection_sort_descending', False),

            'view_scope': saved_state.get('collection_view_scope', 'consolidated'),
            'view_mode': saved_state.get('collection_view_mode', 'grid'),
            'page': 1,
            'page_size': COLLECTION_DESKTOP_PAGE_SIZE,
            'total_pages': 1,
        }

        files = persistence.list_collections()
        saved_file = saved_state.get('collection_selected_file')
        if saved_file and saved_file in files:
            self.state['selected_file'] = saved_file
        else:
            self.state['selected_file'] = files[0] if files else None
        self.filter_pane: Optional[FilterPane] = None
        self.single_card_view = SingleCardView()

        # UI Element references for pagination updates
        self.pagination_showing_label = None
        self.pagination_total_label = None
        self.api_card_map = {}
        self.save_task = None
        self.metrics = None
        # Undo entries are written only after the change is saved (#600).
        self.pending_log = PendingChangelog(changelog_manager)

    async def _perform_save(self):
        try:
            if self.state['current_collection'] and self.state['selected_file']:
                 await save_collection_from_ui(self.state['current_collection'], self.state['selected_file'],
                                               self.pending_log)
                 logger.info(f"Debounced save complete for {self.state['selected_file']}")
        except Exception as e:
            logger.error(f"Error in debounced save: {e}")
            ui.notify(f"Save Failed: {e}", type='negative')
        finally:
            self.save_task = None

    def _schedule_save(self):
        if self.save_task:
            self.save_task.cancel()

        try:
            client = ui.context.client
        except RuntimeError:
            client = None

        async def delayed_save():
            try:
                await asyncio.sleep(2.0) # 2 seconds debounce
                if client is not None:  # keep the page so a conflict dialog can be shown
                    with client:
                        await self._perform_save()
                else:
                    await self._perform_save()
            except asyncio.CancelledError:
                pass

        self.save_task = asyncio.create_task(delayed_save())

    async def load_data(self, keep_page=False):
        logger.info(f"Loading data... (Language: {self.state['language']})")

        await self._set_responsive_page_size()

        try:
            lang_code = self.state['language'].lower() if self.state['language'] else 'en'
            api_cards = await ygo_service.load_card_database(lang_code)
            self.api_card_map = {c.id: c for c in api_cards}
        except Exception as e:
            logger.error(f"Error loading database: {e}")
            ui.notify(f"Error loading database: {e}", type='negative')
            return

        self.state.update(await ygo_service.get_filter_metadata(lang_code))

        collection = None
        if self.state['selected_file']:
            try:
                collection = await run.io_bound(persistence.load_collection, self.state['selected_file'])
            except Exception as e:
                logger.warning(f"Error loading collection {self.state['selected_file']}: {e}")
                ui.notify(f"Error loading collection: {e}", type='warning')

        self.state['current_collection'] = collection

        owned_details = {}
        max_qty = 0
        if collection:
            storage_opts = ['None']
            if collection.storage_definitions:
                storage_opts.extend(sorted([s.name for s in collection.storage_definitions]))
            self.state['available_storage'] = storage_opts

            for c in collection.cards:
                owned_details[c.card_id] = c
                max_qty = max(max_qty, c.total_quantity)

        self.state['max_owned_quantity'] = max(100, max_qty)

        self.state['cards_consolidated'] = await run.io_bound(build_consolidated_vms, api_cards, owned_details)

        self.state['cards_collectors'] = []
        if self.state['view_scope'] == 'collectors':
             self.state['cards_collectors'] = await run.io_bound(build_collector_rows, api_cards, owned_details, self.state['language'])

        await self.apply_filters(reset_page=not keep_page)
        self.update_filter_ui()
        logger.info(f"Data loaded. Items: {len(self.state['cards_consolidated'])}")

    async def _set_responsive_page_size(self):
        """Use a smaller first page on phones without changing the desktop default."""
        try:
            viewport_width = await ui.run_javascript('window.innerWidth', timeout=2.0)
            viewport_width = float(viewport_width)
        except (TypeError, ValueError, TimeoutError, RuntimeError):
            logger.debug("Could not detect viewport width; keeping desktop page size")
            return

        page_size = (
            COLLECTION_MOBILE_PAGE_SIZE
            if viewport_width <= COLLECTION_MOBILE_BREAKPOINT
            else COLLECTION_DESKTOP_PAGE_SIZE
        )
        if self.state['page_size'] != page_size:
            self.state['page_size'] = page_size
            self.state['page'] = 1

    def update_filter_ui(self):
        if self.filter_pane:
            self.filter_pane.update_options()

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
            'filter_atk_min': 0,
            'filter_atk_max': 5000,
            'filter_def_min': 0,
            'filter_def_max': 5000,
            'filter_ownership_min': 0,
            'filter_ownership_max': self.state['max_owned_quantity'],
            'filter_price_min': 0.0,
            'filter_price_max': 1000.0,
            'filter_owned_lang': '',
            'filter_storage': [],
            'only_owned': False
        })

        if self.filter_pane:
            self.filter_pane.reset_ui_elements()

        await self.apply_filters()

    async def prepare_current_page_images(self):
        start = (self.state['page'] - 1) * self.state['page_size']
        end = min(start + self.state['page_size'], len(self.state['filtered_items']))
        items = self.state['filtered_items'][start:end]
        if not items: return

        url_map = {}
        for item in items:
            card = item.api_card
            image_id = None
            url = None

            if self.state['view_scope'] == 'collectors':
                image_id = item.image_id
                if not image_id and card.card_images:
                     image_id = card.card_images[0].id
                elif not image_id:
                     image_id = card.id
                url = item.image_url

                if image_id and url:
                    url_map[image_id] = url
            else:
                # Consolidated View: Prioritize Best Image, but ensure fallback default is available
                best_id = card.get_best_image_id()

                if card.card_images:
                    # 1. Ensure default image is downloaded (fallback)
                    def_id = card.card_images[0].id
                    def_url = card.card_images[0].image_url_small
                    url_map[def_id] = def_url

                    # 2. If best image is official (has URL), ensure it is downloaded too
                    if best_id != def_id:
                         img_obj = next((img for img in card.card_images if img.id == best_id), None)
                         if img_obj:
                             url_map[best_id] = img_obj.image_url_small

        if url_map:
             await image_manager.download_batch(url_map, concurrency=10)

        if self.state['view_scope'] == 'collectors':
             unique_codes = set()
             for item in items:
                 if hasattr(item, 'language') and item.language:
                     code = LANGUAGE_COUNTRY_MAP.get(item.language.strip().upper())
                     if code: unique_codes.add(code)

             if unique_codes:
                 tasks = [image_manager.ensure_flag_image(code) for code in unique_codes]
                 await asyncio.gather(*tasks)

    async def apply_filters(self, e=None, reset_page=True):
        if self.state['view_scope'] == 'consolidated':
            source = self.state['cards_consolidated']
        else:
            source = self.state['cards_collectors']

        if not source:
            self.state['filtered_items'] = []
            if hasattr(self, 'render_card_display'): self.render_card_display.refresh()
            self.update_pagination_labels()
            return

        res = list(source)

        txt = (self.state['search_text'] or '').strip()
        search_scores: Dict[int, float] = {}
        if txt:
            lang_code = (self.state.get('language') or 'en').lower()
            search_service.sync_from_ygo_service(ygo_service, primary_language=lang_code)
            source_ids = {item.api_card.id for item in res}
            if source_ids and source_ids.issubset(search_service._cards_by_id.keys()):
                active_search = search_service
            else:
                active_search = SearchService()
                unique_cards = list({item.api_card.id: item.api_card for item in res}.values())
                active_search.build_index(unique_cards, primary_language=lang_code)

            search_scores = active_search.search_card_scores(
                txt,
                collection=self.state.get('current_collection'),
                include_description=True,
                primary_language=lang_code,
            )

            if self.state['view_scope'] == 'collectors':
                txt_lower = txt.lower()
                filtered_rows = []
                for item in res:
                    if item.api_card.id in search_scores:
                        filtered_rows.append(item)
                    elif hasattr(item, 'set_code') and txt_lower in (item.set_code or '').lower():
                        filtered_rows.append(item)
                res = filtered_rows
            else:
                res = [c for c in res if c.api_card.id in search_scores]

        if self.state['only_owned']:
            res = [c for c in res if c.is_owned]

        min_q = self.state['filter_ownership_min']
        max_q = self.state['filter_ownership_max']

        def get_qty(item):
            if hasattr(item, 'owned_quantity'): return item.owned_quantity
            return getattr(item, 'owned_count', 0)

        res = [c for c in res if min_q <= get_qty(c) <= max_q]

        p_min = self.state['filter_price_min']
        p_max = self.state['filter_price_max']

        def get_price(item):
             if hasattr(item, 'lowest_price'): return item.lowest_price
             return getattr(item, 'price', 0.0)

        res = [c for c in res if p_min <= get_price(c) <= p_max]

        if self.state['filter_owned_lang']:
            target_lang = self.state['filter_owned_lang']
            if self.state['view_scope'] == 'consolidated':
                res = [c for c in res if target_lang in c.owned_languages]
            else:
                 res = [c for c in res if c.language == target_lang]

        if self.state.get('filter_condition'):
            conds = self.state['filter_condition']
            if self.state['view_scope'] == 'consolidated':
                res = [c for c in res if any(cond in c.owned_conditions for cond in conds)]
            else:
                res = [c for c in res if c.condition in conds]

        if self.state.get('filter_storage'):
            selected_storage = set(self.state['filter_storage'])

            new_res = []
            for item in res:
                if self.state['view_scope'] == 'collectors':
                    visible_qty = 0
                    for e in item.entries:
                        loc = e.storage_location if e.storage_location else 'None'
                        if loc in selected_storage:
                            visible_qty += e.quantity

                    if visible_qty > 0:
                        new_item = replace(item, owned_count=visible_qty)
                        new_res.append(new_item)
                else:
                    if item.storage_entries:
                        visible_qty = 0
                        for e in item.storage_entries:
                            loc = e.storage_location if e.storage_location else 'None'
                            if loc in selected_storage:
                                visible_qty += e.quantity
                        if visible_qty > 0:
                            new_item = replace(item, owned_quantity=visible_qty, is_owned=True)
                            new_res.append(new_item)
                    elif item.owned_storages and any(loc in selected_storage for loc in item.owned_storages):
                        new_res.append(item)

            res = new_res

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

                if self.state['view_scope'] == 'consolidated':
                    def match_set_strict(c):
                        if not c.api_card.card_sets: return False
                        for cs in c.api_card.card_sets:
                             parts = cs.set_code.split('-')
                             c_prefix = parts[0].lower() if parts else cs.set_code.lower()
                             if c_prefix == target_prefix:
                                 return True
                        return False
                    res = [c for c in res if match_set_strict(c)]
                else:
                    def match_row_strict(c):
                        parts = c.set_code.split('-')
                        c_prefix = parts[0].lower() if parts else c.set_code.lower()
                        return c_prefix == target_prefix

                    res = [c for c in res if match_row_strict(c)]

            else:
                txt = s_val.strip().lower()
                if self.state['view_scope'] == 'consolidated':
                    def match_set_loose(c):
                        if not c.api_card.card_sets: return False
                        for cs in c.api_card.card_sets:
                            if txt in cs.set_code.lower() or txt in cs.set_name.lower():
                                return True
                        return False
                    res = [c for c in res if match_set_loose(c)]
                else:
                    res = [c for c in res if txt in c.set_code.lower() or txt in c.set_name.lower()]

        if self.state['filter_rarity']:
            r = self.state['filter_rarity'].lower()
            if self.state['view_scope'] == 'consolidated':
                 res = [c for c in res if c.api_card.card_sets and any(r == cs.set_rarity.lower() for cs in c.api_card.card_sets)]
            else:
                 res = [c for c in res if r == c.rarity.lower()]

        key = self.state['sort_by']
        reverse = self.state.get('sort_descending', False)

        if key == 'Name':
            if search_scores and not reverse:
                res.sort(key=lambda x: (-search_scores.get(x.api_card.id, 0.0), x.api_card.name))
            else:
                res.sort(key=lambda x: x.api_card.name, reverse=reverse)
        elif key == 'ATK':
            res.sort(key=lambda x: (x.api_card.atk or -1), reverse=reverse)
        elif key == 'DEF':
            res.sort(key=lambda x: (getattr(x.api_card, 'def_', None) or -1), reverse=reverse)
        elif key == 'Level':
            res.sort(key=lambda x: (x.api_card.level or -1), reverse=reverse)
        elif key == 'Newest':
            timestamp_map = {}
            if self.state['selected_file']:
                history = changelog_manager.load_history(self.state['selected_file'])
                for entry in history:
                    ts = entry.get('timestamp', 0)
                    if entry.get('type') == 'single':
                        card_data = entry.get('card_data', {})
                        card_id = card_data.get('card_id')
                        var_id = card_data.get('variant_id')
                        if card_id is not None:
                            timestamp_map[card_id] = max(timestamp_map.get(card_id, 0), ts)
                        if var_id is not None:
                            timestamp_map[var_id] = max(timestamp_map.get(var_id, 0), ts)
                    elif entry.get('type') == 'batch':
                        for change in entry.get('changes', []):
                            card_data = change.get('card_data', {})
                            card_id = card_data.get('card_id')
                            var_id = card_data.get('variant_id')
                            if card_id is not None:
                                timestamp_map[card_id] = max(timestamp_map.get(card_id, 0), ts)
                            if var_id is not None:
                                timestamp_map[var_id] = max(timestamp_map.get(var_id, 0), ts)

            if self.state['view_scope'] == 'consolidated':
                res.sort(key=lambda x: timestamp_map.get(x.api_card.id, 0), reverse=reverse)
            else:
                res.sort(key=lambda x: timestamp_map.get(x.variant_id, timestamp_map.get(x.api_card.id, 0)), reverse=reverse)
        elif key == 'Price':
             res.sort(key=lambda x: get_price(x), reverse=reverse)
        elif key == 'Quantity':
             res.sort(key=lambda x: get_qty(x), reverse=reverse)
        elif key == 'Set Code':
            if self.state['view_scope'] == 'consolidated':
                # Sort by the first set code found
                def get_set_code(x):
                    if x.api_card.card_sets:
                         return x.api_card.card_sets[0].set_code
                    return ""
                res.sort(key=get_set_code, reverse=reverse)
            else:
                res.sort(key=lambda x: x.set_code, reverse=reverse)

        self.state['filtered_items'] = res
        if reset_page:
            self.state['page'] = 1
        self.update_pagination()

        await self.calculate_metrics()

        await self.prepare_current_page_images()
        if hasattr(self, 'render_card_display'): self.render_card_display.refresh()
        self.update_pagination_labels()
        if hasattr(self, 'render_metrics_area'): self.render_metrics_area.refresh()

    async def calculate_metrics(self):
        from src.services.pricing_service import pricing_service

        self.metrics = {
            'total_value': 0.0,
            'unique_cards': 0,
            'unique_variants': 0,
            'total_qty': 0,
            'rarity_dist': {},
            'language_dist': {}
        }

        if not self.state['filtered_items']:
            return

        unique_card_ids = set()
        unique_variant_ids = set()

        if self.state['view_scope'] == 'consolidated':
            collection_cards_map = {}
            if self.state['current_collection']:
                collection_cards_map = {c.card_id: c for c in self.state['current_collection'].cards}

            for vm in self.state['filtered_items']:
                if vm.owned_quantity > 0:
                    unique_card_ids.add(vm.api_card.id)

                    # Need to check the actual collection to get variants
                    if self.state['current_collection']:
                        c = collection_cards_map.get(vm.api_card.id)
                        if c:
                            for v in c.variants:
                                # apply current filters to variant?
                                # this is a bit tricky for consolidated view since filters are applied at card level.
                                # however, we want the value of the filtered set.
                                # We can check if the variant matches filters.

                                # Simplified: check language and condition filters since we have them at variant entry level.
                                var_qty = 0
                                for e in v.entries:
                                    if e.quantity > 0:
                                        # Apply lang/cond/storage filters to entries
                                        if self.state['filter_owned_lang'] and e.language != self.state['filter_owned_lang']: continue
                                        if self.state['filter_condition'] and e.condition not in self.state['filter_condition']: continue
                                        if self.state['filter_storage']:
                                            loc = e.storage_location if e.storage_location else 'None'
                                            if loc not in self.state['filter_storage']: continue

                                        var_qty += e.quantity

                                        # Update distributions
                                        self.metrics['language_dist'][e.language] = self.metrics['language_dist'].get(e.language, 0) + e.quantity
                                        self.metrics['rarity_dist'][v.rarity] = self.metrics['rarity_dist'].get(v.rarity, 0) + e.quantity
                                        self.metrics['total_qty'] += e.quantity

                                if var_qty > 0:
                                    unique_variant_ids.add(v.variant_id)
                                    price = get_display_price_for_variant(vm.api_card, v.variant_id, v.set_code, v.rarity, v.image_id)
                                    self.metrics['total_value'] += price * var_qty
        else:
            # Collectors view
            for row in self.state['filtered_items']:
                if row.owned_count > 0:
                    unique_card_ids.add(row.api_card.id)
                    if row.variant_id:
                        unique_variant_ids.add(row.variant_id)

                    price = row.price
                    self.metrics['total_value'] += price * row.owned_count

                    # Rarity
                    self.metrics['rarity_dist'][row.rarity] = self.metrics['rarity_dist'].get(row.rarity, 0) + row.owned_count

                    # Language (it's already broken down by language in CollectorRow)
                    self.metrics['language_dist'][row.language] = self.metrics['language_dist'].get(row.language, 0) + row.owned_count

                    self.metrics['total_qty'] += row.owned_count

        self.metrics['unique_cards'] = len(unique_card_ids)
        self.metrics['unique_variants'] = len(unique_variant_ids)

    def update_pagination(self):
        count = len(self.state['filtered_items'])
        self.state['total_pages'] = (count + self.state['page_size'] - 1) // self.state['page_size']

    def update_pagination_labels(self):
        if self.pagination_showing_label:
            start = (self.state['page'] - 1) * self.state['page_size']
            end = min(start + self.state['page_size'], len(self.state['filtered_items']))
            self.pagination_showing_label.text = f"Showing {start+1}-{end} of {len(self.state['filtered_items'])}"

        if self.pagination_total_label:
            self.pagination_total_label.text = f"/ {max(1, self.state['total_pages'])}"

    def _update_in_memory(self, api_card: ApiCard, set_code: str, rarity: str, language: str, quantity: int, condition: str, first_edition: bool, image_id: Optional[int], variant_id: Optional[str], mode: str = 'ADD'):
        """
        Updates the in-memory view models (consolidated and collectors) to reflect changes immediately
        without reloading from disk.
        """
        # 1. Update Consolidated View
        vm_index = -1
        for i, vm in enumerate(self.state['cards_consolidated']):
             if vm.api_card.id == api_card.id:
                 vm_index = i
                 break

        if vm_index != -1:
            # We found the VM. Since the collection object is updated, we can re-scan it for this card.
            c_card = None
            if self.state['current_collection']:
                 for c in self.state['current_collection'].cards:
                     if c.card_id == api_card.id:
                         c_card = c
                         break

            if c_card:
                total_qty = c_card.total_quantity
                owned_langs = set()
                owned_conds = set()
                owned_storages = set()
                storage_entries: List[CollectionEntry] = []
                for v in c_card.variants:
                    for e in v.entries:
                        if e.quantity <= 0:
                            continue
                        owned_langs.add(e.language)
                        owned_conds.add(e.condition)
                        owned_storages.add(e.storage_location if e.storage_location else 'None')
                        storage_entries.append(e)

                vm = self.state['cards_consolidated'][vm_index]
                vm.owned_quantity = total_qty
                vm.is_owned = total_qty > 0
                vm.owned_languages = owned_langs
                vm.owned_conditions = owned_conds
                vm.owned_storages = owned_storages
                vm.storage_entries = storage_entries
            else:
                vm = self.state['cards_consolidated'][vm_index]
                vm.owned_quantity = 0
                vm.is_owned = False
                vm.owned_languages = set()
                vm.owned_conditions = set()
                vm.owned_storages = set()
                vm.storage_entries = []

        # 2. Update Collectors View
        if not variant_id:
             if self.state['current_collection']:
                 for c in self.state['current_collection'].cards:
                     if c.card_id == api_card.id:
                         for v in c.variants:
                             if v.set_code == set_code and v.rarity == rarity and (v.image_id == image_id if image_id else True):
                                 variant_id = v.variant_id
                                 break
                         if variant_id: break

        if not variant_id:
             variant_id = generate_variant_id(api_card.id, set_code, rarity, image_id)

        target_row_index = -1
        empty_placeholder_index = -1

        for i, row in enumerate(self.state['cards_collectors']):
            if row.api_card.id != api_card.id:
                continue

            match_variant = False
            if row.variant_id and variant_id:
                if row.variant_id == variant_id:
                    match_variant = True
            elif row.set_code == set_code and row.rarity == rarity:
                 match_variant = True

            if match_variant:
                if (row.language == language and
                    row.condition == condition and
                    row.first_edition == first_edition):
                    target_row_index = i
                    break

                if not row.is_owned:
                    empty_placeholder_index = i

        new_qty = 0
        if self.state['current_collection']:
             qty = CollectionEditor.get_total_quantity(
                 self.state['current_collection'],
                 api_card.id,
                 variant_id=variant_id,
                 language=language,
                 condition=condition,
                 first_edition=first_edition
             )
             new_qty = qty

        # Refresh entries from collection to support storage filtering
        row_entries = []
        if self.state['current_collection']:
             for c in self.state['current_collection'].cards:
                 if c.card_id == api_card.id:
                     for v in c.variants:
                         if v.variant_id == variant_id:
                             row_entries = [e for e in v.entries
                                            if e.language == language
                                            and e.condition == condition
                                            and e.first_edition == first_edition]
                             break
                     break

        if target_row_index != -1:
            row = self.state['cards_collectors'][target_row_index]
            row.owned_count = new_qty
            row.is_owned = new_qty > 0
            row.entries = row_entries
        else:
            if new_qty > 0:
                set_name = "Unknown Set"
                price = get_display_price_for_variant(api_card, variant_id, set_code, rarity, image_id)
                if api_card.card_sets:
                    for s in api_card.card_sets:
                        if s.set_code == set_code:
                            set_name = s.set_name
                            break

                img_url = api_card.card_images[0].image_url_small if api_card.card_images else None
                if image_id and api_card.card_images:
                    for img in api_card.card_images:
                        if img.id == image_id:
                            img_url = img.image_url_small
                            break

                new_row = CollectorRow(
                    api_card=api_card,
                    set_code=set_code,
                    set_name=set_name,
                    rarity=rarity,
                    price=price,
                    image_url=img_url,
                    owned_count=new_qty,
                    is_owned=True,
                    language=language,
                    condition=condition,
                    first_edition=first_edition,
                    image_id=image_id,
                    variant_id=variant_id,
                    entries=row_entries
                )
                self.state['cards_collectors'].append(new_row)

        if new_qty > 0 and empty_placeholder_index != -1:
             self.state['cards_collectors'].pop(empty_placeholder_index)

        if new_qty == 0 and target_row_index != -1:
             self.state['cards_collectors'].pop(target_row_index)

             has_siblings = False
             for row in self.state['cards_collectors']:
                 if row.api_card.id == api_card.id and row.variant_id == variant_id:
                     has_siblings = True
                     break

             if not has_siblings:
                 is_standard = False
                 if api_card.card_sets:
                     for s in api_card.card_sets:
                         if s.set_code == set_code:
                             is_standard = True
                             break

                 if is_standard:
                     set_name = "Unknown Set"
                     price = get_display_price_for_variant(api_card, None, set_code, rarity, image_id)
                     if api_card.card_sets:
                        for s in api_card.card_sets:
                            if s.set_code == set_code:
                                set_name = s.set_name
                                break
                     img_url = api_card.card_images[0].image_url_small if api_card.card_images else None

                     ph_row = CollectorRow(
                        api_card=api_card,
                        set_code=set_code,
                        set_name=set_name,
                        rarity=rarity,
                        price=price,
                        image_url=img_url,
                        owned_count=0,
                        is_owned=False,
                        language="EN",
                        condition="Near Mint",
                        first_edition=False,
                        image_id=image_id,
                        variant_id=variant_id
                     )
                     self.state['cards_collectors'].append(ph_row)

    @audited("Undo last change")
    async def flush_pending_save(self) -> bool:
        """Save a scheduled change now; False if it could not be saved."""
        if self.save_task:
            self.save_task.cancel()
            self.save_task = None
        col_name = self.state['selected_file']
        if not col_name or not self.pending_log.has_pending(col_name):
            return True
        try:
            await save_collection_from_ui(self.state['current_collection'], col_name, self.pending_log)
        except Exception as e:
            logger.error(f"Save before undo failed: {e}")
            return False
        return True

    async def undo_last_action(self):
        col_name = self.state['selected_file']
        if not col_name: return
        if not await self.flush_pending_save():
            ui.notify('Resolve the unsaved change first; nothing was undone.', type='warning')
            return

        last_change = changelog_manager.undo_last_change(col_name)
        if last_change:
            # Batch Undo
            if last_change.get('type') == 'batch':
                changes = last_change.get('changes', [])
                count = 0
                if self.state['current_collection']:
                    col = self.state['current_collection']
                    for c in changes:
                        action = c['action']
                        qty = c['quantity']
                        data = c['card_data']
                        revert_qty = -qty if action == 'ADD' else qty

                        api_card = self.api_card_map.get(data['card_id'])
                        if api_card:
                             CollectionEditor.apply_change(
                                 collection=col,
                                 api_card=api_card,
                                 set_code=data.get('set_code', ''),
                                 rarity=data.get('rarity', ''),
                                 language=data['language'],
                                 quantity=revert_qty,
                                 condition=data['condition'],
                                 first_edition=data['first_edition'],
                                 image_id=data.get('image_id'),
                                 variant_id=data.get('variant_id'),
                                 mode='ADD'
                             )
                             count += 1

                    await save_collection_from_ui(col, col_name)
                    ui.notify(f"Undid batch: {last_change.get('description')}", type='positive')
                    await self.load_data(keep_page=True)
                    self.render_header.refresh()
                return

            # Single Undo
            action = last_change['action']
            qty = last_change['quantity']
            data = last_change['card_data']
            revert_qty = -qty if action == 'ADD' else qty

            api_card = self.api_card_map.get(data['card_id'])
            if api_card:
                 await self.save_card_change(
                     api_card=api_card,
                     set_code=data.get('set_code', ''),
                     rarity=data.get('rarity', ''),
                     language=data['language'],
                     quantity=revert_qty,
                     condition=data['condition'],
                     first_edition=data['first_edition'],
                     image_id=data.get('image_id'),
                     variant_id=data.get('variant_id'),
                     mode='ADD',
                     skip_log=True
                 )
                 ui.notify(f"Undid: {action}", type='positive')
                 self.render_header.refresh()
            else:
                ui.notify("Error: Card data not found for undo.", type='negative')
        else:
            ui.notify("Nothing to undo.", type='warning')

    async def save_card_change(self, api_card: ApiCard, set_code, rarity, language, quantity, condition, first_edition, image_id: Optional[int] = None, variant_id: Optional[str] = None, mode: str = 'SET', skip_log: bool = False, storage_location: Optional[str] = None, **kwargs):
        if not self.state['current_collection']:
            ui.notify('No collection selected.', type='negative')
            return

        col = self.state['current_collection']

        try:
            modified = False

            if mode == 'MOVE':
                src_var_id = kwargs.get('source_variant_id')
                src_lang = kwargs.get('source_language')
                src_cond = kwargs.get('source_condition')
                src_first = kwargs.get('source_first_edition')
                src_qty = kwargs.get('source_quantity', 0)

                if src_qty > 0:
                    # 1. Remove from Source
                    CollectionEditor.apply_change(
                        col, api_card,
                        set_code="", rarity="",
                        language=src_lang, quantity=-src_qty, condition=src_cond, first_edition=src_first,
                        variant_id=src_var_id, mode='ADD'
                    )
                    self._update_in_memory(api_card, "", "", src_lang, -src_qty, src_cond, src_first, None, src_var_id, mode='ADD')

                    # 2. Add to Target
                    # Ensure target variant exists
                    await ygo_service.ensure_card_variant(
                        card_id=api_card.id,
                        set_code=set_code,
                        set_rarity=rarity,
                        image_id=image_id,
                        language=config_manager.get_language().lower()
                    )

                    CollectionEditor.apply_change(
                        col, api_card,
                        set_code=set_code, rarity=rarity,
                        language=language, quantity=src_qty, condition=condition, first_edition=first_edition,
                        image_id=image_id, variant_id=variant_id, mode='ADD',
                        storage_location=storage_location
                    )
                    # Note: _update_in_memory does not currently track storage location, but that's fine for totals.
                    self._update_in_memory(api_card, set_code, rarity, language, src_qty, condition, first_edition, image_id, variant_id, mode='ADD')

                    modified = True

                    if not skip_log:
                        changes = [
                            {'action': 'REMOVE', 'quantity': src_qty, 'card_data': {
                                'card_id': api_card.id, 'variant_id': src_var_id, 'language': src_lang, 'condition': src_cond, 'first_edition': src_first
                            }},
                            {'action': 'ADD', 'quantity': src_qty, 'card_data': {
                                'card_id': api_card.id, 'variant_id': variant_id, 'set_code': set_code, 'rarity': rarity, 'language': language, 'condition': condition, 'first_edition': first_edition, 'image_id': image_id, 'storage_location': storage_location
                            }}
                        ]
                        self.pending_log.log_batch_change(self.state['selected_file'], "Moved Entry", changes)

            else:
                # Standard ADD/SET
                # Ensure variant exists in global DB
                await ygo_service.ensure_card_variant(
                    card_id=api_card.id,
                    set_code=set_code,
                    set_rarity=rarity,
                    image_id=image_id,
                    language=config_manager.get_language().lower()
                )

                modified = CollectionEditor.apply_change(
                    collection=col,
                    api_card=api_card,
                    set_code=set_code,
                    rarity=rarity,
                    language=language,
                    quantity=quantity,
                    condition=condition,
                    first_edition=first_edition,
                    image_id=image_id,
                    variant_id=variant_id,
                    mode=mode,
                    storage_location=storage_location
                )

                if modified:
                    self._update_in_memory(api_card, set_code, rarity, language, quantity, condition, first_edition, image_id, variant_id, mode)

                if modified and not skip_log:
                    card_data = {
                        'card_id': api_card.id,
                        'name': api_card.name,
                        'set_code': set_code,
                        'rarity': rarity,
                        'image_id': image_id,
                        'language': language,
                        'condition': condition,
                        'first_edition': first_edition,
                        'variant_id': variant_id,
                        'storage_location': storage_location
                    }
                    self.pending_log.log_change(self.state['selected_file'], mode, card_data, quantity)

            if modified:
                await self.apply_filters(reset_page=False)
                self._schedule_save()
                ui.notify('Collection updated.', type='positive')
                self.render_header.refresh()
            else:
                # No change needed, but maybe refresh just in case? Or just do nothing.
                pass

        except Exception as e:
            logger.error(f"Error saving collection: {e}", exc_info=True)
            ui.notify(f"Error saving: {e}", type='negative')

    async def open_single_view(self, card: ApiCard, is_owned: bool = False, quantity: int = 0, initial_set: str = None, owned_languages: Set[str] = None, rarity: str = None, set_name: str = None, language: str = None, condition: str = "Near Mint", first_edition: bool = False, image_url: str = None, image_id: int = None, set_price: float = 0.0, variant_id: str = None):
        async def on_save(c, set_code, rarity, language, quantity, condition, first_edition, image_id, variant_id, mode, **kwargs):
            await self.save_card_change(c, set_code, rarity, language, quantity, condition, first_edition, image_id, variant_id, mode, **kwargs)

        if self.state['view_scope'] == 'consolidated':
            owned_breakdown = {}
            total_owned = 0
            if self.state['current_collection']:
                 for c in self.state['current_collection'].cards:
                     if c.card_id == card.id:
                         for v in c.variants:
                             qty = v.total_quantity
                             if qty > 0:
                                 # Format: "SetCode (Rarity)"
                                 key = f"{v.set_code} ({v.rarity})"
                                 if key not in owned_breakdown:
                                     owned_breakdown[key] = {'total': 0, 'locations': {}}

                                 owned_breakdown[key]['total'] += qty
                                 total_owned += qty

                                 for e in v.entries:
                                     if e.quantity > 0:
                                         loc = e.storage_location if e.storage_location else "Unsorted"
                                         owned_breakdown[key]['locations'][loc] = owned_breakdown[key]['locations'].get(loc, 0) + e.quantity
                         break

            # Sort breakdown by key (Set Code)
            sorted_breakdown = dict(sorted(owned_breakdown.items()))

            await self.single_card_view.open_consolidated(card, total_owned, sorted_breakdown, on_save, current_collection=self.state['current_collection'])
            return

        if self.state['view_scope'] == 'collectors':
             await self.single_card_view.open_collectors(card, quantity, initial_set or "N/A", rarity, set_name, language, condition, first_edition, image_url, image_id, set_price, self.state['current_collection'], on_save, variant_id=variant_id)
             return

        # Fallback removed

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

    # --- Renderers ---

    def _render_storage_chips(self, entries: List[CollectionEntry], max_chips: int = 2):
        chips = _unique_storage_chips(entries, max_chips=max_chips)
        if not chips:
            return
        selected_file = self.state.get('selected_file')
        with ui.row().classes('w-full flex-wrap gap-1 mt-1'):
            for loc, pos, _qty in chips:
                label_txt = f"{loc} · {pos}" if pos else loc
                url = build_storage_navigation_url(loc, pos, selected_file)
                btn = ui.button(label_txt, icon='place').props('dense flat no-caps size=xs color=amber') \
                    .classes('text-[10px] px-1 py-0 min-h-0 bg-amber-950/60 border border-amber-500/40 rounded max-w-full truncate')
                btn.on('click.stop', lambda _e, target=url: ui.navigate.to(target))
                with btn:
                    ui.tooltip(f"Jump to {label_txt} in Storage")

    def render_consolidated_grid(self, items: List[CardViewModel]):
        with ui.element('div').classes(f'grid {CARD_GRID_COLUMNS} gap-4 w-full'):
            for vm in items:
                card = vm.api_card
                opacity = "opacity-100" if vm.is_owned else "opacity-60 grayscale"
                border = "border-accent" if vm.is_owned else "border-gray-700"

                with ui.card().classes(f'collection-card w-full p-0 cursor-pointer {opacity} border {border} hover:scale-105 transition-transform') \
                        .on('click', lambda c=vm: self.open_single_view(c.api_card, c.is_owned, c.owned_quantity, owned_languages=c.owned_languages)):

                    img_id = card.get_best_image_id()
                    img_src = f"/images/{img_id}.jpg" if image_manager.image_exists(img_id) else (card.card_images[0].image_url_small if card.card_images else None)

                    with ui.element('div').classes('relative w-full aspect-[2/3] bg-black'):
                        if img_src: ui.image(img_src).classes('w-full h-full object-cover')
                        if vm.owned_quantity > 0:
                            ui.label(f"{vm.owned_quantity}").classes('absolute top-1 right-1 bg-accent text-dark font-bold px-2 rounded-full text-xs')

                        if card.level:
                             ui.label(f"Lv {card.level}").classes('absolute bottom-1 right-1 bg-black/70 text-white text-[10px] px-1 rounded')

                    with ui.column().classes('p-2 gap-0 w-full'):
                        ui.label(card.name).classes('text-xs font-bold truncate w-full')
                        ui.label(card.type).classes('text-[10px] text-gray-400 truncate w-full')
                        if vm.storage_entries:
                            self._render_storage_chips(vm.storage_entries, max_chips=1)

                    self._setup_card_tooltip(card)

    def render_consolidated_list(self, items: List[CardViewModel]):
         headers = ['Image', 'Name', 'Type', 'Card Type', 'Owned']
         cols = '60px 4fr 2fr 2fr 1fr'
         with ui.column().classes('w-full gap-1'):
            with ui.grid(columns=cols).classes('w-full bg-gray-800 p-2 font-bold rounded'):
                for h in headers: ui.label(h)

            for vm in items:
                card = vm.api_card
                bg = 'bg-gray-900' if not vm.is_owned else 'bg-gray-800 border border-accent'
                img_id = card.get_best_image_id()
                img_src = f"/images/{img_id}.jpg" if image_manager.image_exists(img_id) else (card.card_images[0].image_url_small if card.card_images else None)

                with ui.grid(columns=cols).classes(f'w-full {bg} p-1 items-center rounded hover:bg-gray-700 transition cursor-pointer') \
                        .on('click', lambda c=vm: self.open_single_view(c.api_card, c.is_owned, c.owned_quantity, owned_languages=c.owned_languages)):
                    with ui.image(img_src).classes('h-10 w-8 object-cover'):
                         self._setup_card_tooltip(card)
                    with ui.column().classes('gap-0'):
                        ui.label(card.name).classes('truncate text-sm font-bold')
                        if card.level:
                            ui.label(f"Lv {card.level}").classes('text-[10px] text-gray-500')
                        if vm.storage_entries:
                            self._render_storage_chips(vm.storage_entries, max_chips=2)
                    ui.label(card.race).classes('text-xs text-gray-400')
                    ui.label(card.type).classes('text-xs text-gray-400')

                    with ui.row().classes('w-full justify-center'):
                         if vm.is_owned:
                              ui.label(str(vm.owned_quantity)).classes('font-bold text-accent text-lg')
                         else:
                              ui.label('-').classes('text-gray-600')

    def render_collectors_list(self, items: List[CollectorRow]):
        metrics_config = config_manager.get_collection_metrics_config()
        show_price = metrics_config.get('price_preview', False)

        cond_map = {'Mint': 'MT', 'Near Mint': 'NM', 'Played': 'PL', 'Damaged': 'DM'}

        if show_price:
            headers = ['Image', 'Name', 'Set', 'Rarity', 'Cond', '1st', 'Lang', 'Price', 'Owned']
            cols = '60px 4fr 2fr 1.5fr 0.8fr 0.5fr 0.5fr 1fr 0.8fr'
        else:
            headers = ['Image', 'Name', 'Set', 'Rarity', 'Cond', '1st', 'Lang', 'Owned']
            cols = '60px 4fr 2fr 1.5fr 0.8fr 0.5fr 0.5fr 0.8fr'

        with ui.column().classes('w-full gap-1'):
            with ui.grid(columns=cols).classes('w-full bg-gray-800 p-2 font-bold rounded'):
                for h in headers: ui.label(h)

            for item in items:
                bg = 'bg-gray-900' if not item.is_owned else 'bg-gray-800 border border-accent'

                img_src = item.image_url
                img_id = item.image_id if item.image_id else (item.api_card.card_images[0].id if item.api_card.card_images else item.api_card.id)
                if image_manager.image_exists(img_id):
                    img_src = f"/images/{img_id}.jpg"

                with ui.grid(columns=cols).classes(f'w-full {bg} p-1 items-center rounded hover:bg-gray-700 transition cursor-pointer') \
                        .on('click', lambda c=item: self.open_single_view(c.api_card, c.is_owned, c.owned_count, initial_set=c.set_code, rarity=c.rarity, set_name=c.set_name, language=c.language, condition=c.condition, first_edition=c.first_edition, image_url=c.image_url, image_id=c.image_id, set_price=c.price, variant_id=c.variant_id)):
                    with ui.image(img_src).classes('h-10 w-8 object-cover'):
                         self._setup_card_tooltip(item.api_card, specific_image_id=item.image_id)
                    with ui.column().classes('gap-0'):
                        ui.label(item.api_card.name).classes('truncate text-sm font-bold')
                        if item.entries:
                            self._render_storage_chips(item.entries, max_chips=2)
                    with ui.column().classes('gap-0'):
                        ui.label(item.set_code).classes('text-xs font-mono font-bold text-yellow-500')
                        ui.label(item.set_name).classes('text-xs text-gray-400 truncate')
                    ui.label(item.rarity).classes('text-xs')

                    ui.label(cond_map.get(item.condition, item.condition[:2].upper())).classes('text-xs font-bold text-yellow-500')
                    ui.label("1st" if item.first_edition else "").classes('text-xs font-bold text-orange-400')

                    lang_code = item.language.strip().upper()
                    country_code = LANGUAGE_COUNTRY_MAP.get(lang_code)
                    flag_url = image_manager.get_flag_image_url(country_code) if country_code else None
                    if flag_url:
                        ui.image(flag_url).classes('w-[18px] h-3 inline-block shadow-sm').props(f'alt="{lang_code}" fit="fill"')
                    else:
                        ui.label(lang_code).classes('text-sm font-bold')

                    if show_price:
                        ui.label(f"€{item.price:.2f}").classes('text-sm text-green-400')

                    with ui.row().classes('w-full justify-center'):
                         if item.is_owned:
                              ui.label(str(item.owned_count)).classes('font-bold text-accent text-lg')
                         else:
                              ui.label('-').classes('text-gray-600')

    def render_collectors_grid(self, items: List[CollectorRow]):
        metrics_config = config_manager.get_collection_metrics_config()
        show_price = metrics_config.get('price_preview', False)

        cond_map = {'Mint': 'MT', 'Near Mint': 'NM', 'Played': 'PL', 'Damaged': 'DM'}

        with ui.element('div').classes(f'grid {CARD_GRID_COLUMNS} gap-4 w-full'):
            for item in items:
                opacity = "opacity-100" if item.is_owned else "opacity-60 grayscale"
                border = "border-accent" if item.is_owned else "border-gray-700"

                img_src = item.image_url
                img_id = item.image_id if item.image_id else (item.api_card.card_images[0].id if item.api_card.card_images else item.api_card.id)
                if image_manager.image_exists(img_id):
                    img_src = f"/images/{img_id}.jpg"

                with ui.card().classes(f'collection-card w-full p-0 cursor-pointer {opacity} border {border} hover:scale-105 transition-transform') \
                        .on('click', lambda c=item: self.open_single_view(c.api_card, c.is_owned, c.owned_count, initial_set=c.set_code, rarity=c.rarity, set_name=c.set_name, language=c.language, condition=c.condition, first_edition=c.first_edition, image_url=c.image_url, image_id=c.image_id, set_price=c.price, variant_id=c.variant_id)):

                    with ui.element('div').classes('relative w-full aspect-[2/3] bg-black'):
                        if img_src: ui.image(img_src).classes('w-full h-full object-cover')

                        lang_code = item.language.strip().upper()
                        country_code = LANGUAGE_COUNTRY_MAP.get(lang_code)
                        flag_url = image_manager.get_flag_image_url(country_code) if country_code else None
                        if flag_url:
                            ui.element('img').props(f'src="{flag_url}" alt="{lang_code}"').classes('absolute top-[1px] left-[1px] h-4 w-6 shadow-black drop-shadow-md rounded bg-black/30')
                        else:
                            ui.label(lang_code).classes('absolute top-[1px] left-[1px] text-xs font-bold shadow-black drop-shadow-md bg-black/30 rounded px-1')

                        if item.is_owned:
                             ui.label(f"{item.owned_count}").classes('absolute top-1 right-1 bg-accent text-dark font-bold px-2 rounded-full text-xs')

                        cond_short = cond_map.get(item.condition, item.condition[:2].upper())
                        ed_text = "1st" if item.first_edition else ""

                        with ui.row().classes('absolute bottom-0 left-0 bg-black/80 text-white text-[10px] px-1 gap-1 items-center rounded-tr'):
                            ui.label(cond_short).classes('font-bold text-yellow-500')
                            if ed_text:
                                ui.label(ed_text).classes('font-bold text-orange-400')

                        ui.label(item.set_code).classes('absolute bottom-0 right-0 bg-black/80 text-white text-[10px] px-1 font-mono rounded-tl')

                    with ui.column().classes('p-2 gap-0 w-full'):
                        ui.label(item.api_card.name).classes('text-xs font-bold truncate w-full')
                        ui.label(f"{item.rarity}").classes('text-[10px] text-gray-400')
                        if show_price:
                            ui.label(f"€{item.price:.2f}").classes('text-xs text-green-400')
                        if item.entries:
                            self._render_storage_chips(item.entries, max_chips=1)

                    self._setup_card_tooltip(item.api_card, specific_image_id=item.image_id)

    async def switch_scope(self, scope):
        self.state['view_scope'] = scope
        persistence.save_ui_state({'collection_view_scope': scope})
        await self.load_data()
        self.render_header.refresh()

    def switch_view_mode(self, mode):
        self.state['view_mode'] = mode
        persistence.save_ui_state({'collection_view_mode': mode})
        self.render_card_display.refresh()
        self.render_header.refresh()

    def open_new_collection_dialog(self):
        with ui.dialog() as d, ui.card().classes('w-96'):
            ui.label('Create New Collection').classes('text-h6')

            name_input = ui.input('Collection Name').classes('w-full').props('autofocus')

            async def create():
                name = name_input.value.strip()
                if not name:
                    ui.notify('Please enter a name.', type='warning')
                    return

                # Ensure extension
                if not name.endswith(('.json', '.yaml', '.yml')):
                    name += '.json'

                try:
                    name = sanitize_collection_filename(name)
                except ValueError as e:
                    ui.notify(str(e), type='negative')
                    return

                # Check if exists
                existing = persistence.list_collections()
                if name in existing:
                    ui.notify(f'Collection "{name}" already exists.', type='negative')
                    return

                # Create empty collection
                new_col = Collection(name=name.replace('.json', '').replace('.yaml', '').replace('.yml', ''), cards=[])
                try:
                    await save_collection_from_ui(new_col, name)
                    ui.notify(f'Collection "{name}" created.', type='positive')
                    self.state['selected_file'] = name
                    d.close()
                    # Reload data and header
                    await self.load_data()
                    self.render_header.refresh()
                except Exception as e:
                    logger.error(f"Error creating collection: {e}")
                    ui.notify(f"Error creating collection: {e}", type='negative')

            with ui.row().classes('w-full justify-end q-mt-md'):
                ui.button('Cancel', on_click=lambda: [d.close(), self.render_header.refresh()]).props('flat')
                ui.button('Create', on_click=create).props('color=positive')
        d.open()

    @ui.refreshable
    def render_header(self):
        with ui.element('div').classes('oy-collection-controls w-full flex flex-wrap items-center gap-4 q-mb-md'):
            with ui.row().classes('oy-collection-title-row w-full items-end justify-between no-wrap'):
                page_header('Collection', 'Browse, filter, and value every card you own.')

                with ui.button_group().classes('oy-collection-view-toggle shrink-0'):
                    is_cons = self.state['view_scope'] == 'consolidated'
                    with ui.button('Consolidated', on_click=lambda: self.switch_scope('consolidated')) \
                        .props('unelevated color=secondary' if is_cons else 'outline color=grey-5'):
                        ui.tooltip('View consolidated gameplay statistics (totals per card)')
                    with ui.button('Collectors', on_click=lambda: self.switch_scope('collectors')) \
                        .props('outline color=grey-5' if is_cons else 'unelevated color=secondary'):
                        ui.tooltip('View detailed market and collection data (separate entries per set/rarity)')

            files = persistence.list_collections()
            # Transform file list to dict for cleaner display (hide .json/.yaml)
            file_options = {}
            for f in files:
                display_name = f
                if f.endswith('.json'): display_name = f[:-5]
                elif f.endswith('.yaml'): display_name = f[:-5]
                elif f.endswith('.yml'): display_name = f[:-4]
                file_options[f] = display_name

            # Add option to create new
            file_options['__NEW_COLLECTION__'] = '+ New Collection'

            async def handle_collection_change(e):
                val = e.value
                if val == '__NEW_COLLECTION__':
                    # Reset selection to previous valid one temporarily or None to avoid sticking on 'New'
                    # Actually keeping it momentarily is fine as we open dialog
                    self.open_new_collection_dialog()
                    # Revert selection to current real collection if dialog is cancelled?
                    # We will handle that in the dialog logic or just refresh header
                else:
                    self.state['selected_file'] = val
                    persistence.save_ui_state({'collection_selected_file': val})
                    await self.load_data()

            with ui.select(file_options, value=self.state['selected_file'], label='Collection',
                      on_change=handle_collection_change).classes('w-40'):
                ui.tooltip('Select which collection file to view')

            async def on_search(e):
                if self.state['search_text'] == e.value:
                    return
                self.state['search_text'] = e.value
                await self.apply_filters()

            with ui.input(placeholder='Search name, set, passcode, rarity, storage...', on_change=on_search) \
                .props('debounce=250 icon=search clearable').classes('w-72') as i:
                i.value = self.state['search_text']
                ui.tooltip('Fuzzy multilingual search across card names, set codes, passcodes, archetypes, rarities, and storage locations')

            async def on_sort_change(e):
                self.state['sort_by'] = e.value
                # Smart default: non-Name fields usually sort descending (High to Low)
                if e.value != 'Name':
                    self.state['sort_descending'] = True
                else:
                    self.state['sort_descending'] = False

                persistence.save_ui_state({
                    'collection_sort_by': self.state['sort_by'],
                    'collection_sort_descending': self.state['sort_descending']
                })
                self.render_header.refresh()
                await self.apply_filters()

            with ui.row().classes('items-center gap-1 shrink-0'):
                with ui.select(['Name', 'ATK', 'DEF', 'Level', 'Newest', 'Price', 'Quantity', 'Set Code'], value=self.state['sort_by'], label='Sort',
                        on_change=on_sort_change).classes('w-32'):
                    ui.tooltip('Choose how to sort the displayed cards')

                async def toggle_sort_dir():
                    self.state['sort_descending'] = not self.state['sort_descending']
                    persistence.save_ui_state({'collection_sort_descending': self.state['sort_descending']})
                    self.render_header.refresh()
                    await self.apply_filters()

                icon = 'arrow_downward' if self.state.get('sort_descending') else 'arrow_upward'
                with ui.button(icon=icon, on_click=toggle_sort_dir).props('flat round dense color=white'):
                    ui.tooltip('Toggle sort direction')

            async def on_owned_switch(e):
                self.state['only_owned'] = e.value
                persistence.save_ui_state({'collection_only_owned': e.value})
                await self.apply_filters()

            with ui.row().classes('items-center shrink-0'):
                with ui.switch('Owned', on_change=on_owned_switch).bind_value(self.state, 'only_owned'):
                    ui.tooltip('Toggle to show only cards you own')

            ui.separator().props('vertical').classes('hidden sm:block')

            with ui.button_group().classes('shrink-0'):
                is_grid = self.state['view_mode'] == 'grid'
                with ui.button(icon='grid_view', on_click=lambda: self.switch_view_mode('grid')) \
                    .props('unelevated color=secondary' if is_grid else 'outline color=grey-5'):
                    ui.tooltip('Show cards in a grid layout')
                with ui.button(icon='list', on_click=lambda: self.switch_view_mode('list')) \
                    .props('outline color=grey-5' if is_grid else 'unelevated color=secondary'):
                    ui.tooltip('Show cards in a list layout')

            ui.space()

            # Undo Button
            has_history = False
            if self.state['selected_file']:
                 last = changelog_manager.get_last_change(self.state['selected_file'])
                 has_history = last is not None

            undo_btn = ui.button('Undo Last', icon='undo', on_click=self.undo_last_action).props('flat color=white')
            if not has_history:
                 undo_btn.disable()
                 undo_btn.classes('opacity-50')
            else:
                 with undo_btn: ui.tooltip('Undo last action')

            with ui.button(icon='settings', on_click=self.open_metrics_settings).props('flat color=white size=md'):
                ui.tooltip('Header Metrics Settings')

            with ui.button(icon='filter_list', on_click=self.filter_dialog.open).props('color=secondary size=lg'):
                ui.tooltip('Open advanced filters')

    def open_metrics_settings(self):
        with ui.dialog() as d, ui.card().classes('w-96 bg-gray-900 text-white'):
            ui.label('Header Metrics Settings').classes('text-h6 font-bold')
            ui.label('Choose which metrics to display in the header based on your current filters.').classes('text-sm text-gray-400 q-mb-md')

            def on_setting_change(key, value):
                config_manager.set_collection_metrics_config(key, value)
                if hasattr(self, 'render_metrics_area'):
                    self.render_metrics_area.refresh()

            metrics_config = config_manager.get_collection_metrics_config()

            ui.checkbox('Total Value', value=metrics_config['total_value'],
                        on_change=lambda e: on_setting_change('total_value', e.value)).props('dark')

            ui.checkbox('Unique Cards', value=metrics_config['unique_cards'],
                        on_change=lambda e: on_setting_change('unique_cards', e.value)).props('dark')

            ui.checkbox('Unique Variants', value=metrics_config['unique_variants'],
                        on_change=lambda e: on_setting_change('unique_variants', e.value)).props('dark')

            ui.checkbox('Total QTY', value=metrics_config['total_qty'],
                        on_change=lambda e: on_setting_change('total_qty', e.value)).props('dark')

            ui.checkbox('Rarity Breakdown', value=metrics_config['rarity_breakdown'],
                        on_change=lambda e: on_setting_change('rarity_breakdown', e.value)).props('dark')

            ui.checkbox('Language Breakdown', value=metrics_config['language_breakdown'],
                        on_change=lambda e: on_setting_change('language_breakdown', e.value)).props('dark')

            ui.separator().classes('my-2 bg-gray-700 w-full')

            ui.checkbox('Show Price Preview (Collectors View)', value=metrics_config.get('price_preview', False),
                        on_change=lambda e: [on_setting_change('price_preview', e.value), getattr(self, 'render_card_display', type('Dummy', (), {'refresh': lambda: None})).refresh()]).props('dark')

            with ui.row().classes('w-full justify-end q-mt-md'):
                ui.button('Close', on_click=d.close).props('flat color=secondary')
        d.open()

    @ui.refreshable
    def render_metrics_area(self):
        config = config_manager.get_collection_metrics_config()

        # Check if we should render anything at all
        if not any(config.values()) or not self.metrics:
            return

        def metric_card(label, value, icon, color='accent'):
            with ui.card().classes('oy-metric-card flex-1 p-5 gap-2 min-w-[180px] transition-colors'):
                ui.label(label).classes('oy-label')
                ui.label(str(value)).classes(f"oy-stat text-3xl {METRIC_VALUE_CLASSES.get(color, 'text-white')}")

        with ui.element('div').classes('w-full flex flex-col gap-4 q-mb-md'):

            with ui.element('div').classes('grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 w-full gap-4'):
                if config['total_value']:
                    metric_card('Value', f"€{self.metrics['total_value']:,.2f}", 'euro', 'positive')

                if config['unique_cards']:
                    metric_card('Unique Cards', f"{self.metrics['unique_cards']:,}", 'style', 'primary')

                if config['unique_variants']:
                    metric_card('Unique Variants', f"{self.metrics['unique_variants']:,}", 'layers', 'secondary')

                if config.get('total_qty', True):
                    metric_card('Total QTY', f"{self.metrics['total_qty']:,}", 'inventory', 'info')

            with ui.element('div').classes('grid grid-cols-1 md:grid-cols-2 w-full gap-4'):
                if config['rarity_breakdown'] and self.metrics['rarity_dist']:
                    with ui.card().classes('w-full p-4'):
                        ui.label('Rarity Breakdown').classes('oy-label q-mb-sm')
                        with ui.row().classes('w-full gap-2 flex-wrap'):
                            sorted_rarities = sorted(self.metrics['rarity_dist'].items(), key=lambda x: x[1], reverse=True)
                            for r_name, r_count in sorted_rarities:
                                ui.label(f"{r_name}: {r_count}").classes('bg-white/5 border border-white/10 px-2.5 py-1 rounded-full text-xs oy-text-body')

                if config['language_breakdown'] and self.metrics['language_dist']:
                    with ui.card().classes('w-full p-4'):
                        ui.label('Language Breakdown').classes('oy-label q-mb-sm')
                        with ui.row().classes('w-full gap-2 flex-wrap'):
                            sorted_langs = sorted(self.metrics['language_dist'].items(), key=lambda x: x[1], reverse=True)
                            for l_name, l_count in sorted_langs:
                                l_code = l_name.strip().upper()
                                country_code = LANGUAGE_COUNTRY_MAP.get(l_code)
                                with ui.row().classes('items-center bg-white/5 border border-white/10 px-2.5 py-1 rounded-full gap-1'):
                                    if country_code:
                                        flag_url = image_manager.get_flag_image_url(country_code)
                                        if flag_url:
                                            ui.image(flag_url).classes('w-[18px] h-3 inline-block shadow-sm').props(f'alt="{l_code}" fit="fill"')
                                    ui.label(f"{l_name}: {l_count}").classes('text-xs text-white')

    @ui.refreshable
    def render_card_display(self):
        start = (self.state['page'] - 1) * self.state['page_size']
        end = min(start + self.state['page_size'], len(self.state['filtered_items']))
        page_items = self.state['filtered_items'][start:end]

        if not page_items:
            ui.label('No items found.').classes('w-full text-center text-xl text-grey italic q-mt-xl')
            return

        if self.state['view_scope'] == 'consolidated':
            if self.state['view_mode'] == 'grid':
                self.render_consolidated_grid(page_items)
            else:
                self.render_consolidated_list(page_items)
        else:
            if self.state['view_mode'] == 'grid':
                self.render_collectors_grid(page_items)
            else:
                self.render_collectors_list(page_items)

    def content_area(self):
        # Pagination controls - static
        with ui.row().classes('oy-collection-pagination w-full items-center justify-between q-mb-sm px-4'):
            self.pagination_showing_label = ui.label("Loading...").classes('text-grey')

            with ui.row().classes('items-center gap-2'):
                async def set_page(p):
                    new_val = int(p) if p else 1
                    self.state['page'] = new_val
                    await self.prepare_current_page_images()
                    self.render_card_display.refresh()
                    self.update_pagination_labels()

                async def change_page(delta):
                    new_p = max(1, min(self.state['total_pages'], self.state['page'] + delta))
                    if new_p != self.state['page']:
                        self.state['page'] = new_p
                        await self.prepare_current_page_images()
                        self.render_card_display.refresh()
                        self.update_pagination_labels()

                with ui.button(icon='chevron_left', on_click=lambda: change_page(-1)).props('flat dense'):
                    ui.tooltip('Go to previous page')

                # Bind value to state, but handle on_change for actions
                # Important: on_change fires on every keystroke usually unless debounced, or lazy.
                # For page numbers, enter or blur is better, but NiceGUI number input usually updates on change.
                # To prevent focus loss, this element is NOT rebuilt.

                n_input = ui.number(min=1).bind_value(self.state, 'page').props('dense borderless input-class="text-center"').classes('w-20')
                n_input.on('change', lambda e: set_page(getattr(e, 'args', getattr(e, 'value', None))))
                n_input.on('keydown.enter', lambda: set_page(self.state['page']))

                self.pagination_total_label = ui.label("/ 1")

                with ui.button(icon='chevron_right', on_click=lambda: change_page(1)).props('flat dense'):
                    ui.tooltip('Go to next page')

        # Render the refreshable card display
        self.render_card_display()

        # Initial label update
        self.update_pagination_labels()

    def build_ui(self):
        self.filter_dialog = ui.dialog().props('position=right')
        with self.filter_dialog, ui.card().classes('h-full w-96 bg-gray-900 border-l border-gray-700 p-0 flex flex-col'):
             with ui.scroll_area().classes('flex-grow w-full'):
                 self.filter_pane = FilterPane(self.state, self.apply_filters, self.reset_filters)
                 self.filter_pane.build()

        self.render_header()
        self.render_metrics_area()

        self.content_area()
        ui.timer(0.1, self.load_data, once=True)

def collection_page():
    page = CollectionPage()
    page.build_ui()
