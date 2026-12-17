import os
import re
import json
import logging
import shutil
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any, Tuple
from nicegui import run
from src.core.models import Collection, StorageDefinition, Deck, ApiCard
from src.services.collection_editor import CollectionEditor

DATA_DIR = os.path.join(os.getcwd(), "data")
STORAGE_IMG_DIR = os.path.join(DATA_DIR, "collections", "storage")

logger = logging.getLogger(__name__)

_BINDER_POS_RE = re.compile(r"^P(\d+)-S(\d+)$", re.IGNORECASE)


def parse_binder_position(position: Optional[str]) -> Optional[Tuple[int, int]]:
    """Parses a binder slot coordinate like 'P3-S5' into (page, slot), or None."""
    if not position:
        return None
    m = _BINDER_POS_RE.match(position.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def format_binder_position(page: int, slot: int) -> str:
    return f"P{int(page)}-S{int(slot)}"


def position_sort_key(position: Optional[str]) -> Tuple[int, int, int, str]:
    """Natural sort key for storage positions (binder slots first in page/slot order, then dividers, then empty)."""
    if not position:
        return (2, 0, 0, "")
    parsed = parse_binder_position(position)
    if parsed:
        return (0, parsed[0], parsed[1], position.lower())
    return (1, 0, 0, position.strip().lower())


@dataclass
class PullListEntry:
    card_id: int
    card_name: str
    quantity_to_pull: int
    set_code: str
    rarity: str
    language: str
    condition: str
    first_edition: bool
    storage_location: Optional[str] = None
    storage_position: Optional[str] = None
    zones: Dict[str, int] = field(default_factory=dict)


@dataclass
class PullListGroup:
    storage_location: Optional[str]
    display_name: str
    total_cards: int
    entries: List[PullListEntry] = field(default_factory=list)


@dataclass
class MissingPullItem:
    card_id: int
    card_name: str
    needed: int
    owned: int
    missing: int
    zones: Dict[str, int] = field(default_factory=dict)


@dataclass
class DeckPullList:
    deck_name: str
    total_cards_needed: int
    total_cards_owned: int
    total_cards_missing: int
    groups: List[PullListGroup] = field(default_factory=list)
    missing_cards: List[MissingPullItem] = field(default_factory=list)


def build_deck_pull_list(
    deck: Optional[Deck],
    collection: Optional[Collection],
    api_cards_by_id: Optional[Dict[int, ApiCard]] = None,
) -> DeckPullList:
    """
    Pure service function that builds a physical storage pull-list for a deck
    against a collection, grouping owned copies by storage_location and
    storage_position and clearly listing missing cards.
    """
    if not deck:
        return DeckPullList(
            deck_name="",
            total_cards_needed=0,
            total_cards_owned=0,
            total_cards_missing=0,
        )

    # Resolve alt-art image IDs to base card IDs when api_cards_by_id is supplied
    alt_to_base: Dict[int, int] = {}
    if api_cards_by_id:
        for cid, api_card in api_cards_by_id.items():
            if api_card.id != cid:
                alt_to_base[cid] = api_card.id
            for img in (api_card.card_images or []):
                if img.id is not None and img.id != api_card.id:
                    alt_to_base.setdefault(img.id, api_card.id)

    # 1. Aggregate required counts per base card_id across main/extra/side
    needed_by_card: Dict[int, int] = {}
    zones_by_card: Dict[int, Dict[str, int]] = {}
    for zone_name in ("main", "extra", "side"):
        for raw_id in getattr(deck, zone_name, []) or []:
            base_id = alt_to_base.get(raw_id, raw_id)
            needed_by_card[base_id] = needed_by_card.get(base_id, 0) + 1
            zmap = zones_by_card.setdefault(base_id, {})
            zmap[zone_name] = zmap.get(zone_name, 0) + 1

    # 2. Index collection cards by base card_id
    col_by_id = {}
    if collection:
        for c_card in collection.cards:
            base_id = alt_to_base.get(c_card.card_id, c_card.card_id)
            col_by_id.setdefault(base_id, []).append(c_card)

    grouped_entries: Dict[Optional[str], List[PullListEntry]] = {}
    missing_cards: List[MissingPullItem] = []
    total_needed = 0
    total_owned = 0

    for card_id, needed in needed_by_card.items():
        total_needed += needed
        zones = dict(zones_by_card.get(card_id, {}))

        # Resolve display name
        card_name = None
        if api_cards_by_id and card_id in api_cards_by_id:
            card_name = api_cards_by_id[card_id].name
        col_cards = col_by_id.get(card_id, [])
        if not card_name and col_cards:
            card_name = col_cards[0].name
        if not card_name:
            card_name = f"Card #{card_id}"

        # Collect candidate physical stacks
        candidate_stacks = []
        for c_card in col_cards:
            for variant in c_card.variants:
                for entry in variant.entries:
                    if entry.quantity > 0:
                        candidate_stacks.append((variant, entry))

        # Sort stacks deterministically: assigned locations first, then natural position, then set code
        candidate_stacks.sort(
            key=lambda pair: (
                1 if pair[1].storage_location is None else 0,
                (pair[1].storage_location or "").lower(),
                position_sort_key(pair[1].storage_position),
                pair[0].set_code.lower(),
                pair[0].rarity.lower(),
            )
        )

        remaining = needed
        pulled_for_card = 0
        for variant, entry in candidate_stacks:
            if remaining <= 0:
                break
            take = min(remaining, entry.quantity)
            remaining -= take
            pulled_for_card += take
            loc = entry.storage_location
            grouped_entries.setdefault(loc, []).append(
                PullListEntry(
                    card_id=card_id,
                    card_name=card_name,
                    quantity_to_pull=take,
                    set_code=variant.set_code,
                    rarity=variant.rarity,
                    language=entry.language,
                    condition=entry.condition,
                    first_edition=entry.first_edition,
                    storage_location=loc,
                    storage_position=entry.storage_position,
                    zones=zones,
                )
            )

        total_owned += pulled_for_card
        if remaining > 0:
            missing_cards.append(
                MissingPullItem(
                    card_id=card_id,
                    card_name=card_name,
                    needed=needed,
                    owned=pulled_for_card,
                    missing=remaining,
                    zones=zones,
                )
            )

    # 3. Build sorted PullListGroups (named storages A-Z, Unassigned last)
    groups: List[PullListGroup] = []
    sorted_locs = sorted(
        grouped_entries.keys(),
        key=lambda loc: (1 if loc is None else 0, (loc or "").lower()),
    )
    for loc in sorted_locs:
        entries = grouped_entries[loc]
        entries.sort(key=lambda e: (position_sort_key(e.storage_position), e.card_name.lower(), e.set_code.lower()))
        groups.append(
            PullListGroup(
                storage_location=loc,
                display_name=loc if loc is not None else "Unassigned",
                total_cards=sum(e.quantity_to_pull for e in entries),
                entries=entries,
            )
        )

    missing_cards.sort(key=lambda m: m.card_name.lower())

    return DeckPullList(
        deck_name=deck.name,
        total_cards_needed=total_needed,
        total_cards_owned=total_owned,
        total_cards_missing=total_needed - total_owned,
        groups=groups,
        missing_cards=missing_cards,
    )

class StorageService:
    def __init__(self):
        self._ensure_dirs()

    def _ensure_dirs(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(STORAGE_IMG_DIR, exist_ok=True)

    def get_all_storage(self, collection: Collection) -> List[Dict[str, Any]]:
        """Retrieves all storage definitions from the collection."""
        if not collection:
            return []

        # Convert Pydantic models to dict for UI consumption
        return [s.model_dump() for s in collection.storage_definitions]

    def get_storage(self, collection: Collection, name: str) -> Optional[Dict[str, Any]]:
        if not collection:
            return None

        for s in collection.storage_definitions:
            if s.name == name:
                return s.model_dump()
        return None

    def add_storage(
        self,
        collection: Collection,
        name: str,
        type_name: str,
        description: str = "",
        image_path: str = None,
        set_code: str = None,
        layout_type: Optional[str] = "none",
        pages: Optional[int] = None,
        rows: Optional[int] = None,
        cols: Optional[int] = None,
        dividers: Optional[List[str]] = None,
    ) -> bool:
        if not collection:
            return False

        if self.get_storage(collection, name):
            return False # Exists

        clean_dividers = [d.strip() for d in (dividers or []) if d and d.strip()]
        new_storage = StorageDefinition(
            name=name,
            type=type_name,
            description=description,
            image_path=image_path,
            set_code=set_code,
            layout_type=layout_type or "none",
            pages=pages,
            rows=rows,
            cols=cols,
            dividers=clean_dividers,
        )
        collection.storage_definitions.append(new_storage)
        return True

    def update_storage(
        self,
        collection: Collection,
        old_name: str,
        new_name: str,
        type_name: str,
        description: str,
        image_path: str,
        set_code: str,
        layout_type: Optional[str] = None,
        pages: Optional[int] = None,
        rows: Optional[int] = None,
        cols: Optional[int] = None,
        dividers: Optional[List[str]] = None,
    ) -> bool:
        if not collection:
            return False

        # Find storage
        target_s = None
        for s in collection.storage_definitions:
            if s.name == old_name:
                target_s = s
                break

        if not target_s:
            return False

        # If renaming, check conflict
        if old_name != new_name:
            if self.get_storage(collection, new_name):
                return False

        target_s.name = new_name
        target_s.type = type_name
        target_s.description = description
        target_s.image_path = image_path
        target_s.set_code = set_code
        if layout_type is not None:
            target_s.layout_type = layout_type
            target_s.pages = pages if layout_type == "binder" else None
            target_s.rows = rows if layout_type == "binder" else None
            target_s.cols = cols if layout_type == "binder" else None
            target_s.dividers = (
                [d.strip() for d in (dividers or []) if d and d.strip()]
                if layout_type == "box"
                else []
            )
        else:
            if pages is not None:
                target_s.pages = pages
            if rows is not None:
                target_s.rows = rows
            if cols is not None:
                target_s.cols = cols
            if dividers is not None:
                target_s.dividers = [d.strip() for d in dividers if d and d.strip()]

        return True

    def delete_storage(
        self,
        collection: Collection,
        name: str,
        remap_to: Optional[str] = None,
    ) -> bool:
        if not collection:
            return False

        target_s = None
        for s in collection.storage_definitions:
            if s.name == name:
                target_s = s
                break

        if not target_s:
            return False

        if remap_to is not None:
            if remap_to == name or not any(s.name == remap_to for s in collection.storage_definitions):
                raise ValueError(f"Invalid remap_to storage target: {remap_to!r}")

        collection.storage_definitions.remove(target_s)

        # Safely clear or remap all entries referencing the deleted storage so
        # no orphaned storage_location / storage_position references remain.
        CollectionEditor.clear_storage_location(collection, name, remap_to=remap_to)

        return True

    async def save_uploaded_image(self, file_obj, filename: str) -> str:
        """
        Saves an uploaded file to data/storage/ and returns the filename.
        """
        # Clean filename
        safe_name = "".join(c for c in filename if c.isalnum() or c in ('-', '_', '.')).strip()
        file_path = os.path.join(STORAGE_IMG_DIR, safe_name)

        try:
            # Check if it has a save method (NiceGUI FileUpload)
            if hasattr(file_obj, 'save'):
                await file_obj.save(file_path)
            else:
                # Fallback for generic file-like objects
                with open(file_path, 'wb') as f:
                    shutil.copyfileobj(file_obj.file, f)
            return safe_name
        except Exception as e:
            logger.error(f"Error saving storage image: {e}")
            return None

storage_service = StorageService()
