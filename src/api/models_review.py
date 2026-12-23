"""Questions about scanned cards (``/review``)."""

from typing import Annotated, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from src.api.models import Condition, check_language
from src.api.models_scan import MAX_IDS, ItemSeen, Place, QuestionField, ScanItemOut, PossiblePrinting, Strict

ReviewStatus = Literal["pending", "skipped", "resolved", "discarded"]


class ReviewQuestion(BaseModel):
    field: QuestionField
    text: str


class ReviewSuggested(BaseModel):
    """What to show first. null: nothing is known, so it has to be asked. What is still in `open` is only confirmed by an
    answer that says it: a page shows it to be checked."""

    choice_id: Optional[str]
    language: Optional[str]
    first_edition: Optional[bool]
    complete: bool = Field(..., description="The scanner has an answer for everything: one press on `choice_id`, sent with this language and "
                                            "edition, is enough. false: ask what is in `open`")


class ReviewItem(ScanItemOut):
    status: ReviewStatus
    asks: ReviewQuestion
    note: str = Field(..., description="More about the doubt, for people")
    read_code: Optional[str] = Field(..., description="Clearly printed, but not in the catalog")
    looks_first: bool = Field(..., description="Only a part of \"1st Edition\" could be read: to be shown, never chosen beforehand")
    from_import: bool
    confidence: Optional[float] = Field(..., description="0 to 1, only for questions of the older queue")
    can_accept: bool = Field(..., description="Nothing about it is open: may be accepted together with others")


class ReviewDetails(ReviewItem):
    choices: List[PossiblePrinting]
    likely: List[str] = Field(..., description="Choices the scanner names itself, best first; an order, not an answer. Empty: it read no set "
                                               "code, so offer all printings of the card")
    suggested: ReviewSuggested
    pictured: Optional[ScanItemOut] = Field(None, description="possible_copy: the card it may be a repeat of")


class ReviewList(BaseModel):
    total: int = Field(..., description="With all filters")
    pending: int = Field(..., description="Cards that wait, without any filter")
    skipped: int = Field(..., description="Outdated, always 0: a card that was skipped waits like the others")
    by_question: Dict[str, int]
    by_source: Dict[str, int]
    items: List[ReviewItem]


class ReviewAnswer(Strict):
    """Everything in ``open`` has to be said, by ``choice_id`` or in single parts."""

    choice_id: Optional[str] = Field(None, max_length=64)
    card_id: Optional[int] = Field(None, gt=0)
    set_code: Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40)]] = Field(
        None, description="Only chooses the printing, never the language: for a German card LOB-EN001 is stored as LOB-DE001, unless language says another one")
    rarity: Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]] = None
    image_id: Optional[int] = Field(None, gt=0)
    variant_id: Optional[str] = Field(None, max_length=80)
    language: Optional[str] = Field(None, description="Changes the language of the card, and the letters of its set code. Without it a language that is known stays")
    first_edition: Optional[bool] = None
    condition: Optional[Condition] = None
    storage: Optional[Place] = None
    not_in_catalog: bool = Field(False, description="The person says: this printing exists as `set_code` is written, the catalog lacks it. Only then is it added there")
    edition_for_all: bool = Field(False, description="`first_edition` is the answer for the other cards of the session too, as `same_for_all.first_edition`. One undo step")

    _language = field_validator("language")(classmethod(lambda cls, value: check_language(value)))

    @model_validator(mode="after")
    def _one_way(self) -> "ReviewAnswer":
        if self.choice_id and any((self.card_id, self.set_code, self.rarity, self.variant_id, self.not_in_catalog)):
            raise ValueError("send either choice_id, with image_id if the choice names no artwork, or the parts of a printing")
        if self.edition_for_all and self.first_edition is None:
            raise ValueError("edition_for_all needs first_edition")
        return self


class ResolveRequest(ReviewAnswer):
    revision: int = Field(..., description="The one you saw; `409 item_changed` if a further picture changed the card since")
    quantity: Optional[int] = Field(None, ge=1, le=100, description="More copies become cards of their own")


class ReviewAnswered(BaseModel):
    where: Literal["scan_session"] = Field("scan_session", description="Where the cards are now. Nothing is in a collection yet")
    items: List[ScanItemOut]


class DiscardRequest(Strict):
    revision: int = Field(..., description="The one you saw; `409 item_changed` if the card was changed since")


class ReviewGroup(BaseModel):
    """Cards with the same question."""

    id: str
    question: QuestionField
    card_id: Optional[int]
    name: Optional[str]
    set_code: Optional[str]
    image_id: Optional[int]
    items: List[ItemSeen] = Field(..., description="To be sent with the answer")
    quantity: int
    rarities: List[str] = Field(..., description="Possible for every card of the group")


class ReviewGroups(BaseModel):
    groups: List[ReviewGroup]


class ReviewBatch(Strict):
    action: Literal["resolve", "accept_confident", "discard", "one_more_copy"] = Field(
        ..., description="one_more_copy: for the question possible_copy. Says only that; what else is open is asked next")
    items: Optional[List[ItemSeen]] = Field(None, min_length=1, max_length=MAX_IDS,
                                            description="The cards as you saw them; `409 item_changed` names those that changed since, and nothing "
                                                        "is done. Only for accept_confident may it be missing: all")
    answer: Optional[ReviewAnswer] = Field(None, description="For resolve: the same answer for every card, for all or none")
    min_confidence: float = Field(0.9, ge=0, le=1, description="For accept_confident")

    @model_validator(mode="after")
    def _complete(self) -> "ReviewBatch":
        if self.action == "resolve" and self.answer is None:
            raise ValueError("resolve needs an answer")
        if self.action != "accept_confident" and not self.items:
            raise ValueError("say which cards")
        return self


class ReviewBatchDone(BaseModel):
    changed: int
    undo_id: Optional[str] = Field(..., description="For the undo of this change; null if nothing changed")
    items: List[ScanItemOut]


class ReviewPicturesDeleted(BaseModel):
    deleted: int
