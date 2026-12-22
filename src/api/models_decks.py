"""Requests and answers of the deck pages (``/api/v1/decks``, ``/api/v1/banlists``)."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.api.models import (DeckContent, DeckDetail, DeckImportRequest, DeckMetadataRequest, DeckSummaryModel,
                            FolderDeleteResponse, FolderNodeModel, FolderRenameRequest, FolderStyleRequest)
from src.api.models_app import PriceState
from src.services.deck_proposals import MAX_NAME as MAX_PROPOSED_NAME
from src.services.deck_suggestions import MAX_AT_ONCE, MAX_CHANGES, MAX_TEXT, DeckChange

Section = Literal["main", "extra", "side"]


class DeckMoney(BaseModel):
    amount: Optional[str] = Field(..., description="Decimal text; null: no price is known at all")
    currency: str
    unpriced: int = Field(..., description="Copies without a known price. They are not in `amount`")
    general: bool = Field(..., description="`amount` contains prices that are known only for a card and not for one of its "
                                           "printings: show it as 'from €8.14', like such a price of a single card")


class CardPrice(BaseModel):
    amount: str = Field(..., description="Decimal text: the cheapest printing")
    currency: str
    exact: bool = Field(..., description="False: only a price of the card is known, not of one of its printings")
    state: PriceState = Field(..., description="How sure the price is, as in every list")


class DeckCounts(BaseModel):
    main: int
    extra: int
    side: int
    monsters: int = Field(..., description="In the Main Deck, like `spells` and `traps`")
    spells: int
    traps: int
    unknown: int = Field(..., description="Copies in the whole deck that the card catalog does not know")


class DeckArchetype(BaseModel):
    name: str
    cards: int = Field(..., description="Different cards")
    copies: int = Field(..., description="In the Main and Extra Deck")
    main: int
    extra: int


class CurveStep(BaseModel):
    kind: Literal["level", "rank", "link"]
    value: int
    main: int
    extra: int


class NamedCopies(BaseModel):
    card_id: int
    name: Optional[str] = Field(..., description="null: the card catalog does not know this card")
    copies: int


class KeyCard(NamedCopies):
    image_id: int = Field(..., description="The artwork the deck uses")


class HandTraps(BaseModel):
    copies: int
    cards: List[NamedCopies]


class OpeningHand(BaseModel):
    """Chance (0 to 1) of at least one such card; null: the Main Deck is smaller than the hand."""

    cards: int
    monster: Optional[float]
    spell_or_trap: Optional[float]
    hand_trap: Optional[float]


class DeckProblem(BaseModel):
    code: Literal["too_many", "not_allowed", "not_in_format", "too_many_points", "wrong_section", "too_few_cards", "too_many_cards",
                  "unknown_card"]
    card_id: Optional[int] = None
    name: Optional[str] = None
    section: Optional[Section] = None
    found: int
    allowed: Optional[int] = Field(None, description="The most copies, cards or points; for `too_few_cards` the fewest")


class GenesysPoints(BaseModel):
    points: int
    limit: Optional[int]


class DeckLegality(BaseModel):
    banlist: Optional[str] = Field(..., description="The list that was used; null: none was chosen")
    family: Optional[str] = Field(..., description="For example `TCG`")
    date: Optional[str] = Field(..., description="Date of the list")
    state: Literal["legal", "not_legal", "within_limits", "not_checked"] = Field(..., description=(
        "`legal`: everything was checked. `within_limits`: the list allows the deck, but whether all its cards belong "
        "to the format was not checked. `not_checked`: no list was chosen, or `reason`"))
    reason: Optional[str] = Field(None, description="What was not checked, as a sentence")
    problems: List[DeckProblem] = Field(..., description="Wrong sections, sizes and copies are named without a list too")
    genesys: Optional[GenesysPoints] = None
    unavailable: Optional[str] = Field(None, description="The deck asks for this list, but the server does not have it")


class DeckOwned(BaseModel):
    needed: int
    owned: int
    missing: int
    share: Optional[float] = Field(..., description="0 to 1; null for an empty deck")


class MissingCard(BaseModel):
    card_id: int
    name: Optional[str]
    quantity: int
    price: Optional[CardPrice] = Field(..., description="For one copy; null: unknown")


class DeckCard(BaseModel):
    """One card of the deck. Alternate artworks count as their card."""

    card_id: int
    name: Optional[str]
    main: int
    extra: int
    side: int
    owned: Optional[int] = Field(..., description="Copies in the collection; null: no collection was chosen")
    missing: Optional[int]
    allowed: int = Field(..., description="Copies the list allows; 3 without a list")
    points: Optional[int] = Field(..., description="Per copy, only for a points list")
    price: Optional[CardPrice]


class DeckSummary(BaseModel):
    """Counted from the cards; nothing here is an opinion about the deck."""

    counts: DeckCounts
    archetypes: List[DeckArchetype] = Field(..., description=(
        "Most frequent first. The catalog knows one archetype per card; cards without one are not listed"))
    main_archetype: Optional[str] = Field(..., description="The most frequent archetype, if it has at least 4 copies")
    curve: List[CurveStep]
    hand_traps: HandTraps
    opening_hand: OpeningHand
    key_cards: List[KeyCard] = Field(..., description=(
        "At most 6: the chosen cover, the main archetype, the Extra Deck, then the rest, each by copies"))
    legality: DeckLegality
    owned: Optional[DeckOwned] = Field(..., description="null: no collection was chosen")
    missing: List[MissingCard]
    missing_cost: Optional[DeckMoney] = Field(..., description="The cheapest printing of every missing copy")
    card_ids: List[int]
    automatic_text: str = Field(..., description="At most two sentences built from the numbers. May be empty")
    value: Optional[DeckMoney] = Field(None, description="Every copy at its cheapest printing. Not in the deck list")
    cards: Optional[List[DeckCard]] = Field(None, description="Not in the deck list")


class DeckInfo(DeckSummaryModel):
    chosen_cover_id: Optional[int] = Field(None, description="null: `cover_card_id` is only the default")
    banlist: Optional[str] = Field(None, description=(
        "List this deck is checked with, a file name or a family such as `TCG` (its newest list). "
        "Empty: no list. null: never chosen for this deck"))
    open_suggestions: int = Field(0, description="Suggestions of an assistant that wait for a decision")


class DeckInfoChanged(DeckInfo):
    undo_id: Optional[str] = Field(None, description="`operation_id` for `POST /undo`; null: nothing was changed, or it cannot be undone")


class DeckListItem(DeckInfo):
    summary: Optional[DeckSummary] = Field(..., description="null: see `unreadable`")
    unreadable: Optional[str] = Field(None, description="Why the file of this deck cannot be read")


class DeckLastChange(BaseModel):
    undo_id: str = Field(..., description="`operation_id` for `POST /undo`")
    summary: str
    reason: Optional[str] = Field(..., description="Why it cannot be undone")
    at: float = Field(..., description="Unix time")
    by: str = Field("", description="Name of the user or of the API key; empty: not known")
    by_key: bool = False
    source: Optional[str] = Field(None, description="As in the history, such as `ui` or `mcp`")
    before: DeckContent = Field(..., description="The cards before it")


class DeckPage(DeckDetail):
    metadata: Optional[DeckInfo] = None
    undo_id: Optional[str] = Field(None, description="`operation_id` for `POST /undo`; null: nothing was changed, or it cannot be undone")
    last_change: Optional[DeckLastChange] = Field(None, description="The latest change of its cards that is not undone, also of an earlier visit")


class DeckDetailsRequest(DeckMetadataRequest):
    banlist: Optional[str] = Field(None, max_length=100, description=(
        "A list, or a family such as `TCG` for its newest list; empty: no list; null: back to never chosen"))
    expected: Optional[DeckMetadataRequest] = Field(None, description=(
        "The details you saw, best those you change. If the deck has others by now, nothing is changed: 409"))


class DeckSummaryRequest(DeckContent):
    """Cards that need not be saved."""

    collection: Optional[str] = None
    storage: Optional[str] = None
    banlist: Optional[str] = Field(None, max_length=100)
    cover_card_id: Optional[int] = None


class DeckImportOptions(DeckImportRequest):
    keep_both: bool = Field(False, description="If the name is taken, save under a free one instead of refusing")


class DeckImportPreview(DeckContent):
    """What an import would save. Nothing has been saved."""

    name: str
    folder: str
    exists: bool = Field(..., description="A deck with this name is already in the folder")
    free_name: str = Field(..., description="The name `keep_both` would use")
    total: int
    known: int = Field(..., description="Copies the card catalog knows")
    unknown_card_ids: List[int]


class DeckRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder: str = "main"
    filename: str


class DeckBulkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decks: List[DeckRef] = Field(..., min_length=1, max_length=1000)


class DeckBulkMoveRequest(DeckBulkRequest):
    destination_folder: str


class DeckBulkError(DeckRef):
    error: str


class DeckBulkResult(BaseModel):
    done: List[DeckRef] = Field(..., description="Where the decks are now, or were")
    errors: List[DeckBulkError] = Field(..., description="These decks are unchanged")
    undo: List[str] = Field([], description="After deleting: what `POST /decks/restore` takes to bring the decks back")
    undo_id: Optional[str] = Field(None, description="`operation_id` for `POST /undo`; null: nothing was changed, or it cannot be undone")


class DeckDeleted(BaseModel):
    message: str
    undo: List[str] = Field(..., description="What `POST /decks/restore` takes to bring the deck back")
    undo_id: Optional[str] = Field(None, description="`operation_id` for `POST /undo`; null: nothing was changed, or it cannot be undone")


class DeckFolderDeleted(FolderDeleteResponse):
    folder_stays: bool = Field(..., description="Something else than decks is in it, or a deck could not be moved. "
                                                "Nothing of that was deleted")
    left: List[str] = Field(..., description="What is still in the folder, as paths inside it")
    undo: List[str] = Field(..., description="What `POST /decks/restore` takes to bring the deleted decks and their folders back")
    undo_id: Optional[str] = Field(None, description="`operation_id` for `POST /undo`; null: nothing was changed, or it cannot be undone")


class FolderLook(BaseModel):
    color: Optional[str] = None
    icon: Optional[str] = None
    description: Optional[str] = None


_LOOK_SEEN = "The look you saw, best of what you change. If the folder has another one by now, nothing is changed: 409"


class DeckFolderStyle(FolderStyleRequest):
    expected: Optional[FolderLook] = Field(None, description=_LOOK_SEEN)


class DeckFolderRename(FolderRenameRequest):
    color: Optional[str] = None
    icon: Optional[str] = None
    description: Optional[str] = None
    expected: Optional[FolderLook] = Field(None, description=_LOOK_SEEN)


class DeckFolderChanged(FolderNodeModel):
    undo_id: Optional[str] = Field(None, description="`operation_id` for `POST /undo`; null: nothing was changed, or it cannot be undone")


class DeckRestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    undo: List[str] = Field(..., min_length=1, max_length=1000, description="`undo` of the answer to the deletion")


class DeckSuggestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=1, max_length=MAX_TEXT, description="Why, for a person. Plain text")
    changes: List[DeckChange] = Field(..., min_length=1, max_length=MAX_CHANGES, description=(
        "Applied together. Only `to_section`: copies are added; only `from_section`: removed; both: moved"))


class DeckSuggestionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asked: str = Field("", max_length=MAX_TEXT, description="What the person asked for. Plain text")
    revision: Optional[str] = Field(None, description="`revision` of the deck they are made for. If it was changed since: 412")
    suggestions: List[DeckSuggestionInput] = Field(..., min_length=1, max_length=MAX_AT_ONCE)


class SuggestedChange(DeckChange):
    name: Optional[str] = Field(..., description="null: the card catalog does not know this card")


class DeckSuggestion(BaseModel):
    """`asked`, `reason` and `by` are words of an assistant or a person: show them as plain text only."""

    id: str
    asked: str
    reason: str
    by: str = Field(..., description="Name of the user or API key that added it")
    by_key: bool
    at: float
    state: Literal["open", "applied", "dismissed"]
    decided_at: Optional[float]
    changes: List[SuggestedChange]
    deck_changed: bool = Field(..., description="Open, and the deck is another one than it was made for")
    problem: Optional[str] = Field(..., description="Why it cannot be applied (open), or not be undone (applied)")


class DeckSuggestionList(BaseModel):
    revision: str = Field(..., description="Of the deck as it is now")
    suggestions: List[DeckSuggestion] = Field(..., description="Open ones first, then the latest decisions")


class SuggestionApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: str = Field(..., description="`revision` of the deck the person sees")
    although_changed: bool = Field(False, description="The person was told that the deck changed since the suggestion")


class DeckSuggestionDone(DeckSuggestionList):
    deck: DeckPage
    undo_id: Optional[str] = Field(None, description="After an undo that changed the deck: `operation_id` for `POST /undo`, which applies it again")


class DeckProposalInput(DeckContent):
    """A whole new deck. It may still have too few cards, but none that no deck may have."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=MAX_PROPOSED_NAME, description="Plain text")
    asked: str = Field("", max_length=MAX_TEXT, description="What the person asked for. Plain text")
    reason: str = Field(..., min_length=1, max_length=MAX_TEXT, description="How the deck works, for a person. Plain text")


class DeckProposal(DeckContent):
    """`name`, `asked`, `reason` and `by` are words of an assistant or a person: show them as plain text only."""

    id: str
    name: str
    asked: str
    reason: str
    by: str = Field(..., description="Name of the user or API key that added it")
    by_key: bool
    at: float
    state: Literal["open", "applied", "dismissed"]
    decided_at: Optional[float]
    deck: Optional[DeckRef] = Field(..., description="The deck that was made of it, under its name of today")
    problem: Optional[str] = Field(..., description="Why it cannot be undone (applied)")


class DeckProposalList(BaseModel):
    proposals: List[DeckProposal] = Field(..., description="Open ones first, then the latest decisions")


class ProposalApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(None, min_length=1, max_length=120, description=(
        "409 if a deck has it. Left out: the proposed name, with a number if a deck has it"))
    folder: str = "main"


class DeckProposalDone(DeckProposalList):
    deck: DeckPage


class CardCopies(BaseModel):
    card_id: int
    name: Optional[str] = Field(..., description="null: the card catalog does not know this card")
    type: Optional[str]
    archetype: Optional[str]
    owned: int
    in_decks: int = Field(..., description="Copies in all saved decks, as if every one of them were built")
    free: int = Field(..., description="Owned copies no other deck needs")


class CardCopiesPage(BaseModel):
    total: int = Field(..., description="Different cards that match, not only those in `cards`")
    unreadable_decks: int = Field(..., description="Decks whose file could not be read; their cards count as free")
    cards: List[CardCopies]


class PullEntry(BaseModel):
    card_id: int
    card_name: str
    quantity_to_pull: int
    set_code: str
    rarity: str
    language: str
    condition: str
    first_edition: bool
    storage_location: Optional[str] = Field(..., description="null: in no storage")
    storage_position: Optional[str]


class PullGroup(BaseModel):
    storage_location: Optional[str]
    total_cards: int
    entries: List[PullEntry]


class PullMissing(BaseModel):
    card_id: int
    card_name: str
    needed: int
    owned: int
    missing: int


class PullList(BaseModel):
    """Which copies to take out of which storage for a deck."""

    total_cards_needed: int
    total_cards_owned: int
    total_cards_missing: int
    groups: List[PullGroup]
    missing_cards: List[PullMissing]


class BanListInfo(BaseModel):
    name: str
    family: str = Field(..., description="Name without the date")
    kind: Literal["limits", "points"]
    date: Optional[str]
    date_seen: bool = Field(False, description="The date is the day on which the app first saw the list: its source does not say from when it counts")
    own: bool = Field(..., description="Saved by the owner; the automatic update never changes it")
    newest: bool = Field(..., description="The newest list of its family")
    cards: int
    max_points: Optional[int]
    unclear: Optional[str] = Field(None, description="Why no deck can be called allowed under this list")


class BanListContent(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = Field(None, description="`classical` or `genesys` (points)")
    date: Optional[str] = None
    max_points: Optional[int] = None
    revision: Optional[str] = Field(None, description="Of exactly this content. Send it when you replace the list")
    cards: Dict[str, str] = Field(..., description="Card id -> Forbidden, Limited, Semi-Limited, or points")
