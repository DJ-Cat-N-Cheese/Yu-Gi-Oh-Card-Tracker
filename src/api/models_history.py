"""Request and response models of the history routes."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

EventKind = Literal["undo", "opened", "bought", "sold", "collection", "added", "removed", "moved", "edited",
                    "storage", "deck", "money", "update", "settings", "other"]
EventFilter = Literal["added", "removed", "moved", "bought", "sold", "opened", "decks", "updates"]




class HistoryStatus(BaseModel):
    healthy: bool
    pending: int = Field(..., description="Entries waiting to be written")
    failures: int
    last_error: Optional[str] = None
    last_failure_at: Optional[str] = None
    oldest_pending_at: Optional[str] = None
    storage: Dict[str, Any] = Field(..., description="Disk space used by the history")


class HistoryActor(BaseModel):
    model_config = ConfigDict(extra="allow")

    kind: Optional[str] = Field(None, description="user, api_key or system")
    name: Optional[str] = None
    key_id: Optional[str] = None


class HistoryEntry(BaseModel):
    """One line of the log, as it was written (docs/History.md)."""

    model_config = ConfigDict(extra="allow")

    schema_version: int = 1
    id: str
    timestamp: str = Field(description="UTC")
    actor: HistoryActor = Field(default_factory=HistoryActor)
    source: Optional[str] = None
    via: Optional[str] = None
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    action: Optional[str] = None
    summary: Optional[str] = None
    reason: Optional[str] = None
    operation: Optional[str] = None
    correlation_id: Optional[str] = None
    before: Any = None
    after: Any = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class HistoryPage(BaseModel):
    items: List[HistoryEntry]
    total: Optional[int] = Field(description="null: the search stopped after this page, see has_more")
    limit: int
    offset: int
    has_more: bool


class HistoryFull(BaseModel):
    model_config = ConfigDict(extra="allow")

    before: Any = None
    after: Any = None


class EventCard(BaseModel):
    card_id: int
    image_id: Optional[int] = None
    name: str
    change: int = Field(description="Copies more or less; 0: moved or edited")
    copies: int = Field(description="Copies that were touched")


class EventDeal(BaseModel):
    """The purchase or sale of the event."""

    partner: str
    copies: int
    total: Optional[int] = Field(description="Cents with shipping and fees; null: a price is not known")
    currency: str


class EventDeck(BaseModel):
    deck: str
    pictures: List[int] = Field(description="The cards that stand for it as it was then, its cover first")


class HistoryEvent(BaseModel):
    """Everything that was written under one correlation id."""

    id: str
    at: str
    until: str = Field(description="When its last entry was written")
    kind: EventKind
    source: str
    via: str
    actor: str
    by_key: bool = Field(description="Done with an API key; actor is its name")
    collections: List[str]
    storages: List[str] = Field(description="Where copies went")
    storage_gone: str = Field(description="The storage that was deleted with it")
    decks: List[str]
    deck_pictures: List[EventDeck] = Field(description="Of the decks whose cards are known")
    folders: List[str] = Field(description="Folders of decks")
    product: str = Field(description="The sealed product that was opened")
    deal: Optional[EventDeal]
    added: int
    removed: int
    moved: int
    cards: List[EventCard] = Field(description="The first ones; all in GET /history/events/{id}")
    card_count: int = Field(description="Different cards")
    summary: str
    operation: Optional[str]
    entries: int = Field(description="Entries in the log")
    undone: bool


class HistoryEvents(BaseModel):
    events: List[HistoryEvent]
    next: Optional[str] = Field(description="``before`` for the next page; null: that was all")


class EventSuggestion(BaseModel):
    folder: str
    filename: str
    id: str


class EventUndo(BaseModel):
    possible: bool = Field(description="Whether it can be tried")
    reason: str = Field("", description="Why not")
    operation_id: Optional[str] = Field(None, description="For POST /undo")
    decks: List[str] = Field(default_factory=list, description="For POST /decks/restore")
    suggestion: Optional[EventSuggestion] = Field(None, description="For POST /decks/{filename}/suggestions/{id}/undo")


class HistoryEventDetail(HistoryEvent):
    undo: EventUndo


class HistoryTotal(BaseModel):
    start: str
    added: int
    removed: int
