from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.core.models import Collection, CollectionCard, StorageDefinition
from src.core.utils import LANGUAGE_COUNTRY_MAP

LANGUAGE_CODES = tuple(sorted(LANGUAGE_COUNTRY_MAP))


def check_language(value: Optional[str]) -> Optional[str]:
    """A card language code the UI knows (EN, DE, FR, IT, ES, PT, JP, ...), upper-cased."""
    if value is None:
        return value
    code = value.strip().upper()
    if code not in LANGUAGE_COUNTRY_MAP:
        raise ValueError(f"language must be one of {', '.join(LANGUAGE_CODES)}")
    return code


def check_iso_date(value: Optional[str]) -> Optional[str]:
    """An ISO 8601 date or date-time (``2026-12-01`` or ``2026-12-01T10:00:00``)."""
    if value is None:
        return value
    from datetime import datetime

    text = value.strip()
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("purchase_date must be an ISO date, e.g. 2026-12-01") from None
    return text


def _check_whole(value: Any) -> None:
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("a text holds half a character, such as a cut emoji") from None
    elif isinstance(value, (dict, list)):
        for item in (*value, *value.values()) if isinstance(value, dict) else value:
            _check_whole(item)


class CollectionInput(BaseModel):
    """What goes into a collection file. Half a character would be stored, and then no answer could repeat it."""

    @model_validator(mode="before")
    @classmethod
    def _whole_texts(cls, data: Any) -> Any:
        _check_whole(data)
        return data


class CollectionCreateRequest(CollectionInput):
    name: str = Field(..., min_length=1)
    storages_from: Optional[str] = Field(None, description="File of a collection whose storages the new one gets as well, without their cards")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("name must not be empty")
        return name


EXPECTED_QUANTITY = Field(None, ge=0, description=(
    "Copies you saw in this stack, 0 for none. If there is another number now, nothing is changed, and the answer is "
    "409 with `code: stack_changed` and the stack in `current` (null: it is gone)"))


EXACT_CODE = Field(False, description=(
    "Store `set_code` as it is written. Otherwise a code without letters that neither the catalog nor this collection has "
    "(DS11-012) means the one the catalog lists with them (DS11-EN012), written in the language of the copy"))


NOT_IN_CATALOG = Field(False, description=(
    "This printing is meant, although the catalog does not have it for the card. Otherwise a printing (`set_code` and "
    "`rarity`) that neither the catalog nor this collection has is refused: 422 with `code: unknown_printing` and those of "
    "the card in `current.printings`"))


class CardMutationRequest(CollectionInput):
    card_id: int
    set_code: str = Field(..., min_length=1)
    rarity: str = Field(..., min_length=1)
    quantity: int = Field(..., ge=0)
    language: str = "EN"
    condition: str = "Near Mint"
    first_edition: bool = False
    storage_location: Optional[str] = None
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    exact_code: bool = EXACT_CODE
    not_in_catalog: bool = NOT_IN_CATALOG
    expected_quantity: Optional[int] = EXPECTED_QUANTITY

    _language = field_validator("language")(classmethod(lambda cls, v: check_language(v)))


class CardAddRequest(CardMutationRequest):
    quantity: int = Field(..., gt=0)


class CardSetQuantityRequest(CardMutationRequest):
    pass


class ImportUrlRequest(BaseModel):
    url: str = Field(..., min_length=1)


class ImportSetRequest(ImportUrlRequest):
    set_name: Optional[str] = Field(None, min_length=1, max_length=200, description="The set here that gets the printings, if it has another name than the page")


class PrintingChoice(BaseModel):
    set_code: str
    set_rarity: str


class ImportCardRequest(ImportUrlRequest):
    language: str = Field("en", pattern="^[a-z]{2}$")
    printings: Optional[List[PrintingChoice]] = Field(None, description="Only these of the page; default: all")


class MessageResponse(BaseModel):
    message: str


class MutationResponse(BaseModel):
    modified: bool
    collection: Collection
    warnings: List[str] = Field(default_factory=list, description="Codes that were stored in another way than they were sent, see `exact_code`, and printings that could not be checked")


class EditedCollection(Collection):
    warnings: List[str] = Field(default_factory=list, description="As in `MutationResponse`")


class CollectionListResponse(BaseModel):
    collections: List[str]


class CardsListResponse(BaseModel):
    cards: List[CollectionCard]


class SetDetailResponse(BaseModel):
    set: Dict[str, Any]
    cards: List[Any]


class ImportResponse(BaseModel):
    success: bool
    message: str
    undo_id: Optional[str] = Field(None, description="For ``POST /db/edits/{edit_id}/undo``")
    warnings: List[str] = Field(default_factory=list)


ChangeAction = Literal["ADD", "REMOVE", "SET"]


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    scope: Literal["suggest", "read", "write", "admin"] = Field(..., description="suggest: read decks and cards, send suggestions, nothing else")
    expires_in_days: Optional[int] = Field(None, ge=1, le=3650)


class ApiKeyInfo(BaseModel):
    id: str
    name: str
    prefix: str
    scope: str
    created_at: str
    expires_at: Optional[str] = None
    last_used_at: Optional[str] = None
    revoked_at: Optional[str] = None
    status: str


class ApiKeyCreatedResponse(ApiKeyInfo):
    key: str = Field(..., description="The API key value. Shown only once; store it securely.")


class WhoAmIResponse(BaseModel):
    kind: str
    name: str
    scope: str
    key_id: Optional[str] = None
    source: str


# --------------------------------------------------------------------------- collections (#571)

Condition = Literal["Mint", "Near Mint", "Excellent", "Good", "Light Played", "Played", "Poor", "Damaged"]


class CollectionRenameRequest(CollectionInput):
    new_name: str = Field(..., min_length=1, description="New file name (`.json` added if missing)")
    display_name: Optional[str] = Field(None, description="New display name; defaults to the new file name")

    @field_validator("new_name")
    @classmethod
    def validate_new_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("new_name must not be empty")
        return name


class CollectionUpdateRequest(CollectionInput):
    name: Optional[str] = Field(None, min_length=1, description="Display name (the file name stays)")
    description: Optional[str] = None


class EntryRefModel(CollectionInput):
    """Identifies one entry (stack): the card, its variant, and the entry's identity fields."""

    card_id: int
    variant_id: Optional[str] = Field(None, description="Variant id; or give set_code and rarity")
    set_code: Optional[str] = None
    rarity: Optional[str] = None
    image_id: Optional[int] = None
    condition: Condition = "Near Mint"
    language: str = "EN"
    first_edition: bool = False
    storage_location: Optional[str] = Field(None, description="null = unassigned")
    storage_position: Optional[str] = None
    expected_quantity: Optional[int] = EXPECTED_QUANTITY


class EntryChanges(CollectionInput):
    """Fields to change; omitted fields stay as they are (send null to clear a field)."""

    condition: Optional[Condition] = None
    language: Optional[str] = Field(None, min_length=1)
    first_edition: Optional[bool] = None
    storage_location: Optional[str] = None
    storage_position: Optional[str] = None
    quantity: Optional[int] = Field(None, ge=0, description="0 removes the entry")
    purchase_price: Optional[float] = Field(None, ge=0)
    market_value: Optional[float] = Field(None, ge=0)
    purchase_date: Optional[str] = None

    _language = field_validator("language")(classmethod(lambda cls, v: check_language(v)))
    _date = field_validator("purchase_date")(classmethod(lambda cls, v: check_iso_date(v)))

    def provided(self) -> Dict[str, Any]:
        values = {name: getattr(self, name) for name in self.model_fields_set}
        for name in ("condition", "language", "first_edition", "quantity"):
            if name in values and values[name] is None:
                raise ValueError(f"{name} cannot be null")
        return values


class PrintingModel(BaseModel):
    set_code: str = Field(..., min_length=1, max_length=40)
    rarity: str = Field(..., min_length=1, max_length=80)
    image_id: Optional[int] = None
    exact_code: bool = EXACT_CODE
    not_in_catalog: bool = NOT_IN_CATALOG


class EntryEditRequest(CollectionInput):
    entry: EntryRefModel
    changes: EntryChanges
    copies: Optional[int] = Field(None, ge=1, description="Change only so many copies of the stack; omit for all")
    printing: Optional[PrintingModel] = Field(None, description="They are copies of this printing of the card: a "
                                              "correction, so cost, dates and links of scans stay")


class EntryMoveRequest(CollectionInput):
    entry: EntryRefModel
    to_storage: Optional[str] = Field(..., description="Destination storage name; null = unassigned")
    to_position: Optional[str] = None
    quantity: int = Field(1, ge=1)


class BatchAdd(CardAddRequest):
    op: Literal["add"]
    purchase_price: Optional[float] = Field(None, ge=0)
    market_value: Optional[float] = Field(None, ge=0)
    purchase_date: Optional[str] = None
    storage_position: Optional[str] = None

    _date = field_validator("purchase_date")(classmethod(lambda cls, v: check_iso_date(v)))


class BatchSet(CardSetQuantityRequest):
    op: Literal["set"]
    purchase_price: Optional[float] = Field(None, ge=0)
    market_value: Optional[float] = Field(None, ge=0)
    purchase_date: Optional[str] = None
    storage_position: Optional[str] = None

    _date = field_validator("purchase_date")(classmethod(lambda cls, v: check_iso_date(v)))


class BatchRemove(BaseModel):
    op: Literal["remove"]
    entry: EntryRefModel
    quantity: Optional[int] = Field(None, ge=1, description="Copies to remove; omit to remove the whole entry")


class BatchEdit(EntryEditRequest):
    op: Literal["edit"]


class BatchMove(EntryMoveRequest):
    op: Literal["move"]


BatchOperation = Annotated[Union[BatchAdd, BatchSet, BatchRemove, BatchEdit, BatchMove], Field(discriminator="op")]


class StorageCreateRequest(CollectionInput):
    name: str = Field(..., min_length=1, max_length=100)
    type: str = Field("Box", min_length=1, max_length=50, description="Box, Binder, Sealed Product, ...")
    description: str = ""
    set_code: Optional[str] = None
    layout_type: Literal["none", "binder", "box"] = "none"
    pages: Optional[int] = Field(None, ge=1, le=1000)
    rows: Optional[int] = Field(None, ge=1, le=20)
    cols: Optional[int] = Field(None, ge=1, le=20)
    dividers: List[str] = Field(default_factory=list)


class BatchRequest(CollectionInput):
    operations: List[BatchOperation] = Field(..., min_length=1, max_length=10_000)
    description: Optional[str] = Field(None, max_length=200, description="Shown in the undo log")
    of_change: Optional[str] = Field(None, max_length=300, description=(
        "An earlier `undo_id` of this collection. Refused with 409 if the collection does not have that change: it was renamed, and another one has its name"))
    new_storage: Optional[StorageCreateRequest] = Field(
        None, description="Made before the operations. One undo takes back all of it; the storage only if it is empty then")


class LastChanges(BaseModel):
    cards: Dict[int, float]
    printings: Dict[str, float] = Field(description="By ``variant_id``")


class BatchResponse(BaseModel):
    applied: int
    collection: Collection
    warnings: List[str] = Field(default_factory=list, description="Codes that were stored in another way than they were sent, see `exact_code`, and printings that could not be checked")


class CollectionExport(BaseModel):
    schema_version: int = 1
    exported_at: str
    filename: str
    collection: Collection


# --------------------------------------------------------------------------- storage (#571)


class StorageUpdateRequest(CollectionInput):
    """Fields to change; omitted fields stay. Renaming also updates every card entry stored there."""

    name: Optional[str] = Field(None, min_length=1, max_length=100)
    type: Optional[str] = Field(None, min_length=1, max_length=50)
    description: Optional[str] = None
    set_code: Optional[str] = None
    layout_type: Optional[Literal["none", "binder", "box"]] = None
    pages: Optional[int] = Field(None, ge=1, le=1000)
    rows: Optional[int] = Field(None, ge=1, le=20)
    cols: Optional[int] = Field(None, ge=1, le=20)
    dividers: Optional[List[str]] = None
    renamed_dividers: Dict[str, Optional[str]] = Field(
        default_factory=dict, description="Old to new names of dividers whose cards go along; null takes the cards out of the divider")
    image_path: Optional[str] = Field(None, description="File name of an uploaded image; null removes it")


class StorageWithCount(StorageDefinition):
    card_count: int = 0


# --------------------------------------------------------------------------- decks (#571)

DeckCardList = List[int]
MAX_SECTION = 200  # hard cap per section; play limits (60/15/15) only produce warnings


CardId = Annotated[int, Field(ge=1, le=2**31)]


class DeckContent(BaseModel):
    main: List[CardId] = Field(default_factory=list, max_length=MAX_SECTION)
    extra: List[CardId] = Field(default_factory=list, max_length=MAX_SECTION)
    side: List[CardId] = Field(default_factory=list, max_length=MAX_SECTION)


class _WholeDeck(DeckContent):
    """Cards sent to be saved: what is not understood is refused, so that a misspelled list empties nothing."""

    model_config = ConfigDict(extra="forbid")


# What reading a deck answers beside its cards (``DeckPage``): sent back with them, it changes nothing.
_DECK_ANSWERED = ("revision", "folder", "filename", "name", "metadata", "warnings", "unknown_card_ids", "undo_id", "last_change")


class DeckSaveRequest(_WholeDeck):
    """The cards of a deck. What reading it answered can be sent back with them."""

    @model_validator(mode="before")
    @classmethod
    def _without_answered(cls, data: Any) -> Any:
        return {key: value for key, value in data.items() if key not in _DECK_ANSWERED} if isinstance(data, dict) else data


class DeckCreateRequest(_WholeDeck):
    name: str = Field(..., min_length=1, max_length=120, description="Deck name (`.ydk` added)")
    folder: str = Field("main", description="Folder path, e.g. `Tournament/2026`; `main` is the root")


class DeckImportRequest(BaseModel):
    folder: str = "main"
    name: Optional[str] = Field(None, max_length=120, description="Deck name; defaults to the YGOPRODeck title")
    ydk: Optional[str] = Field(None, description="YDK file content")
    url: Optional[str] = Field(None, description="https://ygoprodeck.com/deck/... link")
    overwrite: bool = Field(False, description="Replace an existing deck of the same name")


class DeckMetadataRequest(BaseModel):
    favorite: Optional[bool] = None
    tags: Optional[List[str]] = Field(None, max_length=50)
    notes: Optional[str] = Field(None, max_length=20000)
    format_label: Optional[str] = Field(None, max_length=100)
    cover_card_id: Optional[int] = Field(None, description="null resets to the default cover")


class DeckRenameRequest(BaseModel):
    new_name: str = Field(..., min_length=1, max_length=120)


class DeckMoveRequest(BaseModel):
    destination_folder: str


class DeckDuplicateRequest(BaseModel):
    new_name: Optional[str] = Field(None, max_length=120)
    target_folder: Optional[str] = None


class DeckSummaryModel(BaseModel):
    key: str
    folder: str
    filename: str
    display_name: str
    main_count: int
    extra_count: int
    side_count: int
    total_count: int
    owned_count: int
    ownership_pct: float
    cover_card_id: Optional[int] = None
    favorite: bool = False
    tags: List[str] = Field(default_factory=list)
    notes: str = ""
    format_label: str = ""
    updated_at: float = 0.0


class DeckDetail(DeckContent):
    revision: str = Field(..., description="Send it as `If-Match` when you replace the deck")
    folder: str
    filename: str
    name: str
    metadata: Optional[DeckSummaryModel] = None
    warnings: List[str] = Field(default_factory=list)
    unknown_card_ids: List[int] = Field(default_factory=list)


class FolderNodeModel(BaseModel):
    path: str
    name: str
    depth: int
    direct_count: int
    total_count: int
    color: str = ""
    icon: str = "folder"
    description: str = ""
    problem: Optional[str] = Field(None, description="Only on `main`: why notes, tags and folder colours are missing right now")
    children: List["FolderNodeModel"] = Field(default_factory=list)


class FolderCreateRequest(BaseModel):
    path: str = Field(..., min_length=1)
    color: str = ""
    icon: str = "folder"
    description: str = ""


class FolderStyleRequest(BaseModel):
    path: str = Field(..., min_length=1)
    color: Optional[str] = None
    icon: Optional[str] = None
    description: Optional[str] = None


class FolderRenameRequest(BaseModel):
    path: str = Field(..., min_length=1)
    new_path: str = Field(..., min_length=1)


class FolderDeleteResponse(BaseModel):
    deleted: str
    mode: str
    moved: List[Dict[str, str]]
    left: List[str] = Field([], description="Other files in the folder. If there are any, the folder stays with them")
    errors: List[Dict[str, str]] = Field([], description="Decks that could not be moved or deleted: `folder`, `filename` and `error`")


class OwnershipLineModel(BaseModel):
    card_id: int
    name: str
    needed: int
    owned: int
    missing: int
    sections: Dict[str, int]


class OwnershipResponse(BaseModel):
    collection: Optional[str]
    storage: Optional[str]
    total_needed: int
    total_owned: int
    total_missing: int
    complete: bool
    cards: List[OwnershipLineModel]


# --------------------------------------------------------------------------- settings (#571)


class AppSettings(BaseModel):
    """Non-secret application settings (``config.json``). Credentials are never exposed."""

    language: Literal["en", "de", "fr", "it", "pt"] = "en"
    theme: Optional[str] = None
    deck_builder_page_size: int = Field(9, ge=1, le=100)
    bulk_add_page_size: int = Field(50, ge=1, le=100)
    collection_show_total_value: bool = True
    collection_show_unique_cards: bool = True
    collection_show_unique_variants: bool = True
    collection_show_total_qty: bool = True
    collection_show_rarity_breakdown: bool = True
    collection_show_language_breakdown: bool = True
    collection_show_price_preview: bool = False


class AppSettingsUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    language: Optional[Literal["en", "de", "fr", "it", "pt"]] = None
    theme: Optional[Literal["dark", "light"]] = None
    deck_builder_page_size: Optional[int] = Field(None, ge=1, le=100)
    bulk_add_page_size: Optional[int] = Field(None, ge=1, le=100)
    collection_show_total_value: Optional[bool] = None
    collection_show_unique_cards: Optional[bool] = None
    collection_show_unique_variants: Optional[bool] = None
    collection_show_total_qty: Optional[bool] = None
    collection_show_rarity_breakdown: Optional[bool] = None
    collection_show_language_breakdown: Optional[bool] = None
    collection_show_price_preview: Optional[bool] = None

    @field_validator("deck_builder_page_size", "bulk_add_page_size", mode="before")
    @classmethod
    def _a_number(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("must be a number")
        return value


class ScannerSettings(BaseModel):
    rotation: int = 0
    scan_overlay_duration: int = 1000
    save_raw_scan: Optional[bool] = None
    save_warped_scan: Optional[bool] = None


class ScannerSettingsUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    rotation: Optional[Literal[0, 90, 180, 270]] = None
    scan_overlay_duration: Optional[int] = Field(None, ge=0, le=60000)
    save_raw_scan: Optional[bool] = None
    save_warped_scan: Optional[bool] = None


class SettingsResponse(BaseModel):
    app: AppSettings
    scanner: ScannerSettings
    version: Optional[str] = Field(None, description="Of OpenYuGi, if it is known")
