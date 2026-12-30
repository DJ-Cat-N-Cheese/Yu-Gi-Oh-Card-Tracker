"""Answers about the card database: doubled cards, corrections of the old version, imports from Yugipedia, picture sync.

Further keys pass through (``extra="allow"``): scripts that read more than the web app keep what they had.
"""

from typing import Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field


class _Answer(BaseModel):
    model_config = ConfigDict(extra="allow")


# --------------------------------------------------------------------------- cards listed twice


class DoubledCopy(_Answer):
    name: Optional[str]


class MergedCard(_Answer):
    name: Optional[str]
    shown_name: Optional[str] = Field(description="With the local edit, if there is one")
    printings: int
    images: int


class DoubledCard(_Answer):
    card_id: int
    copies: List[DoubledCopy]
    merged: MergedCard
    printings_kept: int
    printings_total: int
    local_edits_on_top: List[str]


class DoubledCards(_Answer):
    language: str
    duplicates: int
    items: List[DoubledCard]


class MergeResult(_Answer):
    """With ``dry_run`` the report, otherwise what was merged."""

    dry_run: bool
    items: Optional[List[DoubledCard]] = None
    merged: Optional[int] = None
    merge_id: Optional[str] = Field(None, description="For ``POST /db/duplicates/undo``")


class MergeUndone(_Answer):
    restored: int
    kept: List[int] = Field(description="Cards that were changed since and stay merged")
    merge_id: str


# --------------------------------------------------------------------------- corrections of the old version


class ReviewCounts(_Answer):
    field_edits: int
    possible_deletions: int
    total: int


class GoodCopy(_Answer):
    """The last good copy of the own changes, for a damaged ``overlay.json``."""

    at: Optional[str] = Field(description="Of the last change in it")
    missing: int = Field(description="Changes in the history that are not in it")
    cards: int = Field(description="Cards with own changes")
    lost: Optional[int] = Field(None, description="Changes in it that the file lacks, although the file can be read. A person decides. Null: the file cannot be read")


class KeepSmaller(BaseModel):
    lost: int = Field(description="`lost` of the good copy, as the person has seen it")


class GoodCopyUsed(_Answer):
    kept: str = Field(description="The file that is not used any more, in data/db/")
    used_at: str


class MigrationStatus(_Answer):
    language: str
    status: str = Field(description="pending, deferred, running, failed or done")
    migrated_at: Optional[str]
    has_database: bool
    overlay_error: Optional[str]
    good_copy: Optional[GoodCopy] = Field(None, description="Only with a damaged file. Null: there is none")
    report_available: bool
    review: Optional[ReviewCounts] = None
    last_error: Optional[str] = None


class ReportPrinting(_Answer):
    set_code: Optional[str] = None
    set_name: Optional[str] = None
    set_rarity: Optional[str] = None
    set_date: Optional[str] = None


class PossibleDeletion(ReportPrinting):
    id: str
    kind: Literal["variant", "card"]
    card_id: int
    name: Optional[str]
    state: Literal["pending", "applied", "dismissed"] = "pending"
    printings: Optional[List[ReportPrinting]] = Field(None, description="Of a whole card")


class OldEditField(BaseModel):
    field: str
    mine: Union[str, int, float, bool, List[Union[str, int, None]], None]
    source: Union[str, int, float, bool, List[Union[str, int, None]], None] = Field(description="Value of the source at that time")


class OldEdit(BaseModel):
    """One card or printing of the old card database that was not as in the sources."""

    kind: Literal["field_edits", "custom_cards", "variant_adds", "variant_edits", "missing_locally", "variant_deletes", "card_deletes"] = Field(
        description="missing_locally: fields that were empty and follow the source again. The last two only in reports of early versions")
    card_id: int
    name: Optional[str]
    set_code: Optional[str] = None
    set_rarity: Optional[str] = None
    fields: List[OldEditField] = Field([], description="Of field_edits and missing_locally")
    is_kept: bool = Field(description="field_edits: these own values are still in use")


class OldEdits(BaseModel):
    language: str
    items: List[OldEdit]


class MigrationReview(BaseModel):
    """What the old version left open."""

    language: str
    items: List[PossibleDeletion]
    total: int
    states: Dict[str, int] = Field(description="How many are pending, applied, dismissed")


class DeletionsChanged(BaseModel):
    action: Literal["apply", "dismiss", "undo"]
    changed: int
    ids: List[str]


# --------------------------------------------------------------------------- import by link


class LinkPrinting(BaseModel):
    set_code: str
    set_name: Optional[str] = None
    set_rarity: str
    is_known: bool = Field(description="The card database has it already")


class CardPreview(BaseModel):
    name: str
    type: str
    desc: str
    atk: Optional[int] = None
    defense: Optional[int] = None
    level: Optional[int] = None
    linkval: Optional[int] = None
    attribute: Optional[str] = None
    race: Optional[str] = None
    card_id: Optional[int] = Field(None, description="Of the card in the card database; missing if it is new")
    printings: List[LinkPrinting]


class SetPreviewCard(BaseModel):
    set_code: str
    name: str
    set_rarity: str
    is_new_card: bool
    is_known: bool


class SetPreview(BaseModel):
    name: str
    code: Optional[str]
    date: Optional[str]
    released: Literal["yes", "announced", "unknown"]
    cards: List[SetPreviewCard]


# --------------------------------------------------------------------------- picture sync


class SyncEntry(_Answer):
    image_id: Optional[int] = None
    card_id: Optional[int] = None
    name: Optional[str] = None
    files: Optional[List[str]] = None
    reason: Optional[str] = None
    set_code: Optional[str] = None
    rarity: Optional[str] = None
    printings: Optional[List["SyncPrinting"]] = None
    konami_rarities: Optional[List[str]] = None


class SyncPrinting(_Answer):
    set_code: Optional[str] = None
    rarity: Optional[str] = None


class SyncFailure(_Answer):
    file: str
    error: str


class SyncCounts(_Answer):
    by_source: Dict[str, int]
    missing: int
    ambiguous: int
    pending: int
    local_only: int


class SyncImages(SyncCounts):
    replace: int
    present_files: int
    files_to_fetch: int


class SyncPrintings(SyncCounts):
    art_mismatch: int = 0
    unverified: int = 0
    unmatched: int = 0
    yugipedia_fallback: int = 0
    missing_reasons: Dict[str, int] = {}


class SyncReport(_Answer):
    dry_run: bool
    finished_at: Optional[str] = None
    images: SyncImages
    printings: SyncPrintings
    missing: List[SyncEntry] = []
    ambiguous: List[SyncEntry] = []
    pending: List[SyncEntry] = []
    local_only: List[SyncEntry] = []
    printings_art_mismatch: List[SyncEntry] = []
    printings_unmatched: List[SyncEntry] = []
    printings_yugipedia: List[SyncEntry] = []
    failed: List[SyncFailure] = []


class SyncState(_Answer):
    state: str = Field(description="idle, running, finished, cancelled or failed")


class ImageSyncStatus(_Answer):
    running: bool
    status: SyncState
    report: Optional[SyncReport] = Field(description="Of the last run")


class ImageSyncCancelled(ImageSyncStatus):
    cancelled: bool


SyncEntry.model_rebuild()
