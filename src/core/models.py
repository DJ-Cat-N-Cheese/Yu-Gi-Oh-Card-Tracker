from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Literal, Optional, TypeVar
from pydantic import BaseModel, Field, PrivateAttr
import uuid

from src.core import stack_origin

# --- Collection Models ---

T = TypeVar("T")


def language_key(code: Any) -> str:
    """What two spellings of a language are compared by. Older files write ``en``; it is the language ``EN``."""
    return str(code or "").strip().upper()


def held_spelling(asked: str, held: Iterable[Any]) -> str:
    """The spelling under which the language of ``asked`` is ``held``: as asked if it is there so, or not at all."""
    same = [one for one in held if language_key(one) == language_key(asked)]
    return asked if asked in same or not same else str(same[0])


def meant_first(stacks: Iterable[T], asked: Any, spelled: Callable[[T], Any] = lambda stack: stack.language, *, only: bool = False) -> List[T]:
    """Stacks of one language, however each spells it, in the order in which copies are taken from them: the ones spelled
    as ``asked`` first, then the others. ``only``: a stack was chosen, so no other one if there is one spelled so."""
    found = list(stacks)
    exact = [stack for stack in found if spelled(stack) == asked]
    return exact if only and exact else exact + [stack for stack in found if spelled(stack) != asked]


class CollectionEntry(BaseModel):
    condition: Literal["Mint", "Near Mint", "Excellent", "Good", "Light Played", "Played", "Poor", "Damaged"] = "Near Mint"
    language: str = "EN"
    first_edition: bool = False
    quantity: int = 1
    storage_location: Optional[str] = Field(None, description="e.g., Box A, Row 2")
    storage_position: Optional[str] = Field(None, description="Optional slot or divider, e.g., P3-S5 or Div: Handtraps")
    # Average price of the priced copies; None (or an older file's 0.0) = unknown, not free.
    purchase_price: Optional[float] = None
    # How many copies purchase_price covers; None = all of them (src/core/stack_cost.py).
    priced_quantity: Optional[int] = Field(None, ge=0, description="Copies covered by purchase_price; null = all")
    market_value: Optional[float] = 0.0
    purchase_date: Optional[str] = None
    scanned_at: Optional[str] = Field(None, description="When the scanner last added this entry (ISO timestamp)")
    # Which stacks of the file these copies are (src/core/stack_origin.py); empty for new ones. Never stored.
    _marks: Dict[int, FrozenSet[int]] = PrivateAttr(default_factory=dict)

class StorageDefinition(BaseModel):
    name: str
    type: str = "Box" # Box, Binder, Sealed Product
    description: Optional[str] = ""
    image_path: Optional[str] = None
    set_code: Optional[str] = None
    layout_type: Optional[Literal["none", "binder", "box"]] = "none"
    pages: Optional[int] = None
    rows: Optional[int] = None
    cols: Optional[int] = None
    dividers: List[str] = Field(default_factory=list)

class CollectionVariant(BaseModel):
    variant_id: str
    set_code: str
    rarity: str
    image_id: Optional[int] = None
    entries: List[CollectionEntry] = []

    @property
    def total_quantity(self) -> int:
        return sum(e.quantity for e in self.entries)

class CollectionCard(BaseModel):
    card_id: int
    name: str
    variants: List[CollectionVariant] = []

    @property
    def total_quantity(self) -> int:
        return sum(v.total_quantity for v in self.variants)

class Collection(BaseModel):
    name: str
    description: Optional[str] = ""
    cards: List[CollectionCard] = []
    storage_definitions: List[StorageDefinition] = []
    # State of the file when this object was loaded or last saved (not serialized).
    # PersistenceManager.save_collection uses it to merge changes made by others
    # since then instead of overwriting them (#585).
    _base_snapshot: Optional[dict] = PrivateAttr(default=None)
    _base_path: Optional[str] = PrivateAttr(default=None)  # file the base belongs to
    _stack_keys: Optional[Dict[int, str]] = PrivateAttr(default=None)  # mark -> key of the stack in that file

    @property
    def total_cards(self) -> int:
        return sum(c.total_quantity for c in self.cards)

    def working_copy(self) -> "Collection":
        """An independent copy that still knows which file and state it came from."""
        copy = Collection(**self.model_dump())
        copy.adopt_base(self)
        stack_origin.copy_marks(self, copy)
        return copy

    def adopt_base(self, other: "Collection") -> None:
        """Treat ``other``'s file state as the one this collection is based on."""
        self._base_snapshot, self._base_path = other._base_snapshot, other._base_path
        self._stack_keys = other._stack_keys

class Deck(BaseModel):
    name: str = "New Deck"
    main: List[int] = []
    extra: List[int] = []
    side: List[int] = []
    # Sections of the file when this deck was loaded or last saved (see Collection).
    _base_sections: Optional[dict] = PrivateAttr(default=None)
    _base_path: Optional[str] = PrivateAttr(default=None)
    _revision: Optional[str] = PrivateAttr(default=None)

# --- Legacy Models (Deprecated) ---
# Keeping these temporarily to prevent immediate ImportErrors in other files during refactoring
class CardMetadata(BaseModel):
    set_code: str
    rarity: str
    image_id: Optional[int] = None
    language: str = "EN"
    condition: str = "Near Mint"
    first_edition: bool = False
    market_value: float = 0.0

class Card(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    quantity: int = 1
    image_url: Optional[str] = None
    metadata: CardMetadata

# --- API/Database Models ---

class ApiCardImage(BaseModel):
    id: int
    image_url: str
    image_url_small: str
    image_url_cropped: Optional[str] = None

class ApiCardSet(BaseModel):
    variant_id: Optional[str] = None
    set_name: str
    set_code: str
    set_rarity: str
    set_rarity_code: Optional[str] = None
    set_price: Optional[str] = None
    image_id: Optional[int] = Field(None, alias='card_image_id')
    cardmarket_url: Optional[str] = None
    # Set by the automatic update while only this source lists the printing ("yugipedia", "ygoprodeck").
    one_source: Optional[str] = None

    model_config = {
        "populate_by_name": True
    }

class ApiCardPrice(BaseModel):
    cardmarket_price: Optional[str] = None
    tcgplayer_price: Optional[str] = None
    ebay_price: Optional[str] = None
    amazon_price: Optional[str] = None
    coolstuffinc_price: Optional[str] = None

class ApiCard(BaseModel):
    id: int
    name: str
    type: str
    frameType: str
    desc: str
    typeline: Optional[List[str]] = None
    race: Optional[str] = None
    atk: Optional[int] = None
    def_: Optional[int] = Field(None, alias="def")
    level: Optional[int] = None
    scale: Optional[int] = None
    linkval: Optional[int] = None
    linkmarkers: Optional[List[str]] = None
    attribute: Optional[str] = None
    archetype: Optional[str] = None
    card_images: List[ApiCardImage] = []
    card_sets: List[ApiCardSet] = []
    card_prices: List[ApiCardPrice] = []

    @property
    def is_extra_deck(self) -> bool:
        """
        Determines if the card belongs in the Extra Deck.
        Checks for Fusion, Synchro, XYZ, or Link in the card type.
        """
        extra_types = ["Fusion", "Synchro", "XYZ", "Link"]
        return any(t in self.type for t in extra_types)

    def get_best_image_id(self) -> int:
        """
        Returns the best available image ID for the card.
        Prioritizes official images, then custom variant images, then falls back to card ID.
        """
        if self.card_images:
            return self.card_images[0].id

        # Check variants for custom images (e.g. imported cards)
        if self.card_sets:
            for s in self.card_sets:
                if s.image_id:
                    return s.image_id

        return self.id

    def matches_category(self, category: str) -> bool:
        """
        Checks if the card belongs to the specified monster category (e.g., 'Normal', 'Effect', 'Synchro').
        Handles special logic for 'Normal' vs 'Effect' distinction for Extra Deck monsters.
        """
        # Use typeline if available
        if self.typeline is not None:
            if category == "Effect":
                return "Effect" in self.typeline
            elif category == "Normal":
                if "Normal" in self.typeline:
                    return True
                # Check for Non-Effect Extra Deck / Ritual
                # Synchro/Fusion/XYZ/Link/Ritual without "Effect" in typeline are "Normal" (Non-Effect).
                is_extra_or_ritual = any(t in self.type for t in ["Synchro", "Fusion", "XYZ", "Link", "Ritual"])
                if is_extra_or_ritual and "Effect" not in self.typeline:
                    return True
                return False
            else:
                return category in self.type or category in self.typeline

        # Fallback Legacy Logic
        card_type = self.type
        if category == "Effect":
            # Special logic for Effect:
            # 1. Explicitly in type string
            if "Effect" in card_type: return True
            # 2. Implied by Extra Deck / Ritual / Pendulum types (unless Normal is present)
            implied_types = ["Synchro", "Fusion", "XYZ", "Link", "Ritual", "Pendulum"]
            if any(t in card_type for t in implied_types) and "Normal" not in card_type:
                return True
            return False
        else:
            return category in card_type
