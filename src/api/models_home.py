"""Models of ``GET /api/v1/home``."""

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class RunningOpening(BaseModel):
    id: str
    name: str
    pack: Optional[int] = Field(None, description="Where the next card goes; null: every pack is full, or it has none")
    packs_closed: Optional[int] = Field(None, description="null: not known")


class WaitingImport(BaseModel):
    id: str
    filename: Optional[str] = None
    kind: str
    rows: int


class HomeMoney(BaseModel):
    """What orders have cost, by currency. Undone imports do not count."""

    orders: int
    total: Dict[str, float]
    this_month: Dict[str, float]


class OwnChangesOpen(BaseModel):
    """Whether the file with the own card changes needs a decision; ``/api/v1/db/overlay/migration`` has the details."""

    missing: int = Field(description="Own changes that the file lacks and its last good copy has")
    damaged: bool = Field(description="The file cannot be used at all")


class ToClaim(BaseModel):
    """Copies that never came and for which nobody recorded money back. Those still on their way do not count."""

    copies: int
    shops: List[str] = Field(description="Each once, the newest purchase first")
    amounts: Dict[str, float] = Field(description="What these copies cost, by currency, without postage")
    without_price: int = Field(description="Copies whose price is not known, so they are in no amount")


class HomeStatus(BaseModel):
    """What waits for a decision and what was spent. A part that could not be read is null and named in ``failed``;
    it never looks like nothing."""

    scans_to_check: Optional[int] = Field(description="Cards of Review without an answer, scanned and imported, without the skipped ones")
    openings: Optional[List[RunningOpening]] = Field(description="Not finished, the one used last first")
    imports: Optional[List[WaitingImport]] = Field(description="Not saved yet, the newest first")
    failed_updates: Optional[List[str]] = Field(description="Names of sources whose last update failed")
    own_changes: Optional[OwnChangesOpen]
    card_questions: Optional[Dict[str, int]] = Field(description="Open questions about the card database, by the kind of an update or the topic of a correction")
    to_claim: Optional[ToClaim]
    money: Optional[HomeMoney]
    failed: List[Literal["scans_to_check", "openings", "imports", "failed_updates", "own_changes", "card_questions", "to_claim", "money"]]


class AddedPrinting(BaseModel):
    card_id: int
    variant_id: str
    copies: int
    at: float = Field(description="The last time, in seconds since 1970")


class AddedCopies(BaseModel):
    days: int
    added: List[AddedPrinting] = Field(description="The latest first. What was removed again or undone does not count")
