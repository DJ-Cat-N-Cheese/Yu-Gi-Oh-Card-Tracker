"""What the web app loads once and keeps (``/app/...``) and the owner's last choices.

Lists that belong together are columns: position ``i`` in each of them is the same card, printing or copy. That is
a third of the size of one object per row. A number that names a word is its position in the list of words.
"""

from typing import Annotated, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from src.core.models import StorageDefinition
from src.services.sealed.products import ProductType

PriceState = Literal["normal", "medium", "low", "none", "offer_only", "converted", "card"]


class CatalogVersion(BaseModel):
    version: str
    cards: int
    printings: int
    languages: List[str] = Field(..., description="Languages whose card texts are on this server")


class PriceVersion(BaseModel):
    version: str = Field(..., description="Changes with the prices and with the catalog")
    currency: Literal["EUR"] = "EUR"


class Features(BaseModel):
    scanner: bool = Field(..., description="Whether the parts the scanner needs are installed")


class Manifest(BaseModel):
    server_id: str = Field(..., description="New with every start of the server")
    catalog: CatalogVersion
    prices: PriceVersion
    vocabulary: str = Field(..., description="Version of the vocabulary")
    features: Features


class CatalogCards(BaseModel):
    version: str
    types: List[str]
    kinds: List[str] = Field(..., description="Per type: monster, spell, trap, skill or token")
    category_sets: List[List[str]] = Field(..., description="Each combination of monster categories that occurs")
    arrow_sets: List[List[str]] = Field(..., description="Each combination of link arrows that occurs: Top-Left, Top ...")
    races: List[str] = Field(..., description="Monster types (Dragon) and spell and trap types (Quick-Play)")
    attributes: List[str]
    archetypes: List[str]
    id: List[int]
    name: List[str]
    type: List[int]
    categories: List[int]
    race: List[Optional[int]]
    attribute: List[Optional[int]]
    archetype: List[Optional[int]]
    level: List[Optional[int]] = Field(..., description="Level or rank")
    link: List[Optional[int]]
    arrows: List[Optional[int]] = Field(..., description="The combination of link arrows; null without")
    scale: List[Optional[int]]
    attack: List[Optional[int]] = Field(..., description="-1 stands for a question mark on the card")
    defense: List[Optional[int]]
    images: List[List[int]] = Field(..., description="Every artwork, the main one first")


class CatalogProduct(BaseModel):
    id: str = Field(..., description="As in `/db/sets/{set_code}/products`, which has the price")
    name: str
    type: ProductType


class CatalogSet(BaseModel):
    code: str = Field(..., description="The part of the set codes before the dash. Several sets can share one")
    name: str
    released: Optional[str] = Field(None, description="Day of release, if known for exactly this set")
    code_released: Optional[str] = Field(None, description="Day of release of the main set with this code; for sorting")
    picture: Optional[str] = Field(None, description="File name of the picture somebody chose for exactly this set, for `/media/own-sets`")
    cover: Optional[str] = Field(None, description="What shows this set under `/media/sets`: its code, or its id if it is not the main set of the code. Null: only another set of the code is known")
    source_name: Optional[str] = Field(None, description="What the sources call it, if somebody gave it another name")
    products: Optional[List[CatalogProduct]] = Field(None, description="Its sealed products, so that a page can lay them out before their prices are there. Only where some are known")


class CatalogPrintings(BaseModel):
    version: str
    sets: List[CatalogSet]
    rarities: List[str]
    card: List[int] = Field(..., description="Position of the card in the list of cards")
    set: List[int]
    code: List[str]
    rarity: List[int]
    image: List[Optional[int]] = Field(..., description="The artwork, if the printing names one")


class CatalogTexts(BaseModel):
    version: str
    language: str
    name: List[Optional[str]] = Field(..., description="In the order of the cards; null if not translated")
    text: List[Optional[str]]


class UnlistedPrices(BaseModel):
    """Printings that collections have and the catalog does not, as far as they have a price."""

    card_id: List[int]
    code: List[str]
    rarity: List[str]
    cents: List[int]
    state: List[int]
    date: List[Optional[int]]


class CatalogPrices(BaseModel):
    version: str
    catalog: str = Field(..., description="Version of the catalog whose printings are meant")
    currency: Literal["EUR"] = "EUR"
    states: List[PriceState]
    dates: List[str]
    cents: List[Optional[int]] = Field(..., description="In the order of the printings; null without a price, never 0")
    state: List[int]
    low: List[Optional[int]]
    high: List[Optional[int]]
    date: List[Optional[int]]
    unlisted: UnlistedPrices


class Term(BaseModel):
    id: str = Field(..., description="The value in the catalog or in the collection")
    label: str = Field(..., description="The name to show")


class ShortTerm(Term):
    short: str = Field(..., description="The usual short form, for narrow places")


class RarityTerm(ShortTerm):
    badge: str = Field(..., description="What a badge says: short words, or one of C, R, SR, UR and ScR")
    tiny: str = Field(..., description="The same for places too small for words")
    aliases: List[str] = Field(..., description="Other spellings of the same rarity; case never matters")


class Vocabulary(BaseModel):
    version: str
    rarities: List[RarityTerm] = Field(..., description="The most special first")
    conditions: List[ShortTerm] = Field(..., description="The best first")
    languages: List[Term]
    card_kinds: List[Term]
    monster_categories: List[Term]
    attributes: List[Term]
    spell_trap_types: List[Term]
    limited_editions: List[str] = Field(..., description="Patterns of set codes that were only printed as Limited "
                                                         "Edition, for the code in capital letters")
    regions: Dict[str, str] = Field(..., description="Language per region letters in a set code: `LOB-DE001`, `LOB-G001`")


class CardSearchHit(BaseModel):
    card_id: int
    score: float
    field: str = Field(..., description="Where it was found: name, passcode, archetype, type or description")
    text: str


class CardSearchResult(BaseModel):
    hits: List[CardSearchHit] = Field(..., description="The best first")


class CompactStorage(BaseModel):
    name: str
    type: str
    set_code: Optional[str] = None


class CompactEntries(BaseModel):
    card_id: List[int]
    variant_id: List[str] = Field(..., description="Names the printing when a stack is changed")
    set_code: List[str]
    rarity: List[int]
    image_id: List[Optional[int]]
    quantity: List[int]
    condition: List[int]
    language: List[int]
    first_edition: List[bool]
    storage: List[Optional[int]]
    position: List[Optional[str]]
    paid_cents: List[Optional[int]] = Field(..., description="Per copy; null if not recorded, never 0")
    bought: List[Optional[str]]
    added: List[Optional[str]] = Field(..., description="When the scanner last added to this copy")


class CompactCollection(BaseModel):
    """Every stack of equal copies of a collection."""

    file: str
    name: str
    revision: str
    rarities: List[str]
    conditions: List[str]
    languages: List[str] = Field(..., description="As stored; older files have some in small letters")
    storages: List[CompactStorage] = Field(..., description="Defined ones first, then names only found on copies")
    names: Dict[int, str] = Field(..., description="Name per card id as saved in the collection")
    entries: CompactEntries
    former_codes: Optional[Dict[str, str]] = Field(None, description="By `variant_id`: the stored code, where `set_code` shows one that was corrected in the card catalog")


class CollectionStack(BaseModel):
    """Equal copies kept together, as they are stored."""

    key: str = Field(..., description="Card, variant, condition, language, edition (`1st` or `unl`), storage and "
                                      "position with `|` between them")
    card_id: int
    name: str
    variant_id: str
    set_code: str
    rarity: str
    image_id: Optional[int] = None
    condition: str
    language: str
    first_edition: bool
    storage_location: Optional[str] = None
    storage_position: Optional[str] = None
    quantity: int
    purchase_price: Optional[float] = Field(None, description="Per copy; null or 0 if not recorded")
    priced_quantity: Optional[int] = Field(None, description="Copies covered by purchase_price; null = all")
    market_value: Optional[float] = None
    purchase_date: Optional[str] = None
    scanned_at: Optional[str] = None


class CollectionChange(BaseModel):
    """What one change did. Whoever has the collection at `previous_revision` applies it and has `revision`."""

    file: str
    previous_revision: Optional[str] = None
    revision: str
    complete: bool = Field(..., description="False: too much changed to list it. Load the collection again")
    changed: List[CollectionStack] = Field(..., description="New and changed stacks as they are now")
    removed: List[str] = Field(..., description="Keys of the stacks that are gone")
    name: Optional[str] = Field(None, description="The collection's name, if its details changed")
    storages: Optional[List[StorageDefinition]] = Field(None, description="All storages, if one of them changed")
    correlation_id: Optional[str] = Field(None, description="Finds the change in the history")
    undo_id: Optional[str] = Field(None, description="`operation_id` for `POST /undo`, in the answer to the change")
    warnings: List[str] = Field(default_factory=list, description="As in the whole answer: codes stored in another way, printings the catalog does not have")


class CardListChoices(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owned: Optional[bool] = Field(None, description="Only cards in the collection")
    view: Optional[Literal["cards", "printings"]] = None
    sort: Optional[str] = Field(None, max_length=40, pattern=r"^-?[a-z_]+$",
                                description="Name of the order, with a minus for descending")


    look: Optional[Literal["tiles", "list"]] = Field(None, description="Pictures side by side, or a line for each")
    near_mint: Optional[bool] = Field(None, description="Show the condition also where it is Near Mint")
    scans: Optional[bool] = Field(None, description="Show the owner's own scans instead of the catalog pictures")
    prices: Optional[bool] = Field(None, description="Show prices and the value; unset counts as yes")


class DeckChoices(BaseModel):
    model_config = ConfigDict(extra="forbid")

    banlist: Optional[str] = Field(None, max_length=80, description="Ban list last chosen in the deck editor")
    storage: Optional[str] = Field(None, max_length=200, description="Storage last chosen for the owned copies of a deck")


class SetListChoices(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: Optional[Literal["large", "small"]] = Field(None, description="How large the covers are")
    sort: Optional[str] = Field(None, max_length=40, pattern=r"^-?[a-z_]+$",
                                description="Name of the order, with a minus for descending")


class CopyChoices(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Optional[str] = Field(None, max_length=8)
    condition: Optional[str] = Field(None, max_length=40)
    first_edition: Optional[bool] = None
    storage: Optional[str] = Field(None, max_length=200)


ChoiceName = Annotated[str, Field(max_length=60, pattern=r"^[a-z][a-z0-9_]*\.[a-z0-9_.]+$")]
ShortText = Annotated[str, Field(max_length=200)]
Choice = Union[StrictBool, StrictInt, ShortText, Annotated[List[ShortText], Field(max_length=50)]]


class Preferences(BaseModel):
    """The last choices, the same on every device. Unknown or never chosen: null."""

    model_config = ConfigDict(extra="forbid")

    collection: Optional[str] = Field(None, max_length=255, description="File name of the collection last opened")
    former_collections: Optional[List[Annotated[str, Field(max_length=255)]]] = Field(
        None, max_length=20, description="Which were open before it, the latest first: the first of them that is still there is open if "
                                         "`collection` is gone. Kept by the server; not to be changed")
    replaced_collection: Optional[str] = Field(
        None, max_length=255, description="It was open and was deleted, so `collection` is open instead of it without anybody having chosen "
                                          "it. Until somebody does, pages ask where new cards go. Kept by the server; not to be changed")
    owned_from: Optional[Literal["open", "all", "none"]] = Field(
        None, description="What sets, decks and the list of cards count as owned: the open collection (also if unset), all "
                          "collections together, or nothing")
    cards: CardListChoices = Field(default_factory=CardListChoices)
    decks: DeckChoices = Field(default_factory=DeckChoices)
    sets: SetListChoices = Field(default_factory=SetListChoices)
    recent_storages: Optional[List[Annotated[str, Field(max_length=200)]]] = Field(
        None, max_length=3, description="Where cards were moved last, the newest first")
    new_copies: CopyChoices = Field(default_factory=CopyChoices, description="What new copies start with")
    guest: Optional[bool] = Field(None, description="Whether the Cardmadillo of the logo comes by now and then; unset counts as yes")
    choices: Dict[ChoiceName, Optional[Choice]] = Field(
        default_factory=dict, max_length=200, description="What the pages remember besides, by page and choice, such as "
                                                          "`storages.sort`. Only the page knows what a value means")
