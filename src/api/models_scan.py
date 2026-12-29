"""The scan session (``/scan/session``, ``/scan/captures``, ``/scan/items``)."""

from typing import Annotated, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from src.api.models import Condition, check_language

ItemState = Literal["reading", "needs_review", "ready", "saved", "removed"]
CardPart = Literal["card", "printing", "rarity", "artwork", "language", "edition"]
QuestionField = Literal["card", "printing", "rarity", "artwork", "language", "edition", "possible_copy", "product"]
ItemId = Annotated[str, StringConstraints(min_length=1, max_length=120)]
CaptureId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]
DeviceId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]
Place = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
MAX_IDS = 5000


class Strict(BaseModel):
    """A field this version does not know is an error, not something to ignore."""

    model_config = ConfigDict(extra="forbid")


class ScanCounts(BaseModel):
    """Physical cards by state, and pictures."""

    reading: int
    needs_review: int = Field(..., description="Open questions")
    skipped: int = Field(..., description="Outdated, always 0: a card that was skipped waits like the others")
    ready: int
    saved: int
    waiting_pictures: int = Field(..., description="Taken in, still to be read")
    unread_pictures: int = Field(..., description="Could not be read; a person decides")
    asks_edition: int = Field(..., description="Waiting cards whose edition was not read, while nothing is said for all: one question "
                                               "for the whole session, see `same_for_all.first_edition`")
    pictures_due: int = Field(..., description="Saved cards whose picture is still to be stored; happens by itself")
    pictures_missing: int = Field(..., description="Saved cards whose picture is lost or not stored yet; those still in pictures_due are tried again")
    pictures_unlinked: int = Field(..., description="Saved cards whose picture is kept, but not linked to a copy: moved or sold before it was stored")


Reader = Literal["accurate", "fast", "doctr"]
READER = "The text reader. automatic: the best one of this computer"
SECOND_LOOK = "A small language model on this computer reads a set code or an edition that stayed open. Switching it on downloads it if it is missing, switching it off ends that; see `GET /scan/second-look`"


class ScanEngineState(BaseModel):
    status: Literal["stopped", "starting", "ready", "unavailable"]
    message: Optional[str] = None
    reader: Optional[str] = Field(None, description="Which text reader works")
    readers: List[Reader] = Field([], description="Text readers that can be chosen here (`settings.reader`). Empty: the scanner chooses by itself")


class ScanCameraState(BaseModel):
    name: str
    this_device: bool


class ScanDefaults(BaseModel):
    language: str = Field(..., description="Offered first in a question. Never used instead of an answer")
    condition: Condition
    storage: Optional[str]


class ScanSameForAll(BaseModel):
    """Said by the owner about every card of this session. Fills only what the scanner could not read; a card on which
    it saw something else becomes a question. Off again when the list was saved or cleared."""

    language: Optional[str] = Field(..., description="null: off")
    first_edition: Optional[bool] = Field(..., description="null: off")
    mixed_editions: bool = Field(..., description="Both occur: every card is asked about on its own")


class ScanAutoSlot(BaseModel):
    enabled: bool
    page: int
    slot: int = Field(..., description="The slot the next card gets")
    slots_per_page: int


class ScanSettings(BaseModel):
    collection: Optional[str] = Field(..., description="Chosen for scanned cards, or kept since the first of them; null: they go to the open one, see `target`")
    defaults: ScanDefaults
    same_for_all: ScanSameForAll
    auto_slot: ScanAutoSlot
    paused: bool
    hands_free: bool
    sound: bool
    vibration: bool
    rotation: Literal[0, 90, 180, 270]
    keep_card_pictures: bool = Field(..., description="Keep the straightened picture of each saved card")
    keep_camera_pictures: bool = Field(..., description="Keep the whole camera picture of each saved card: it may show the table, and it is in the backup")
    reading_paused: bool = Field(..., description="Pictures are taken, but wait to be read")
    reader: Literal["automatic", "accurate", "fast", "doctr"] = Field(..., description=READER)
    second_look: bool = Field(..., description=SECOND_LOOK)
    result_ms: int = Field(..., description="How long the card that was read stands over the camera picture")
    not_from: List[str] = Field(..., description="Openings and sealed products these cards are not from")


class ScanTarget(BaseModel):
    """Where the cards go: the collection chosen for them, otherwise the open one. Neither: a person has to choose, or there is no collection."""

    collection: Optional[str]
    gone: Optional[str] = Field(..., description="They were to go there, but it was deleted. No other one is taken for it: ask, and set `settings.collection`")


class WaitingPicture(BaseModel):
    capture_id: str
    state: Literal["waiting", "unread"]
    received_at: str
    problem: Optional[str] = None
    picture_url: str


class ScanUndoStep(BaseModel):
    id: str
    at: str
    scope: Literal["scan", "review"]
    summary: str
    operation_id: Optional[str] = Field(None, description="It is a save: undo this operation instead")
    possible: bool
    reason: str = Field("", description="Why it is not possible")


class ClosedProduct(BaseModel):
    """Still marked as sealed, but cards of this list could come out of it. Ask once whether it was opened."""

    product_id: str
    name: str
    language: Optional[str]
    lot_id: str
    item_ids: List[str] = Field(..., description="Cards it could contain")


class ScanProducts(BaseModel):
    """What happens to scanned cards while a sealed product is being opened."""

    scanning_into: Optional[str] = Field(..., description="The chosen opening, the same on every device")
    waiting: int = Field(..., description="Ready cards whose product is not decided yet; for a moment only. They cannot be saved before")
    filed: int = Field(..., description="Cards of this list that are in the collection already, because a product is being opened")
    still_closed: List[ClosedProduct]


class ScanSessionOut(BaseModel):
    revision: int = Field(..., description="Rises with every change of the session")
    settings: ScanSettings
    target: ScanTarget
    counts: ScanCounts
    engine: ScanEngineState
    camera: Optional[ScanCameraState] = Field(None, description="The device that sends pictures now")
    pictures: List[WaitingPicture]
    products: ScanProducts
    can_save: bool = Field(..., description="false: this version cannot save scanned cards yet")
    undo: List[ScanUndoStep] = Field(..., description="Latest first. With `device_id` only what this device did")
    asks_about_older: bool = Field(..., description="The session was damaged. A person has to say whether cards of the older scan page are taken over")
    notice: Optional[str] = Field(None, description="Something about the stored session a person should know")
    undo_id: Optional[str] = Field(None, description="Only after a change of settings that answered waiting cards: its undo step")


class ScanDefaultsChange(Strict):
    language: Optional[str] = None
    condition: Optional[Condition] = None
    storage: Optional[Place] = None

    _language = field_validator("language")(classmethod(lambda cls, value: check_language(value)))


class ScanSameForAllChange(Strict):
    """`null` turns it off."""

    language: Optional[str] = None
    first_edition: Optional[bool] = None
    mixed_editions: Optional[bool] = Field(None, description="Ends an answer for all, and that ends this")

    _language = field_validator("language")(classmethod(lambda cls, value: check_language(value)))


class ScanAutoSlotChange(Strict):
    enabled: Optional[bool] = None
    page: Optional[int] = Field(None, ge=1, le=10000)
    slot: Optional[int] = Field(None, ge=1, le=100)
    slots_per_page: Optional[int] = Field(None, ge=1, le=100)


class ScanSessionChange(Strict):
    """Only what is sent changes."""

    collection: Optional[str] = None
    defaults: Optional[ScanDefaultsChange] = None
    same_for_all: Optional[ScanSameForAllChange] = None
    auto_slot: Optional[ScanAutoSlotChange] = None
    paused: Optional[bool] = None
    hands_free: Optional[bool] = None
    stack_mode: Optional[bool] = Field(None, deprecated=True, description="Does nothing any more: cards on a stack and cards laid down one by one are told apart by themselves")
    sound: Optional[bool] = None
    vibration: Optional[bool] = None
    rotation: Optional[Literal[0, 90, 180, 270]] = None
    keep_card_pictures: Optional[bool] = None
    keep_camera_pictures: Optional[bool] = None
    reading_paused: Optional[bool] = Field(None, description="Pictures are taken, but wait to be read")
    reader: Optional[Literal["automatic", "accurate", "fast", "doctr"]] = Field(None, description=READER)
    second_look: Optional[bool] = Field(None, description=SECOND_LOOK)
    result_ms: Optional[int] = Field(None, ge=0, le=10_000, description="How long the card that was read stands over the camera picture")
    not_from: Optional[List[ItemId]] = Field(None, max_length=200, description="Openings and sealed products that these cards are not from, whatever fits. Empty after the list was cleared")

    def changes(self) -> Dict[str, object]:
        """``null`` empties the collection or the storage; for everything else it means "not sent"."""
        sent = self.model_dump(exclude_unset=True, exclude={"stack_mode"})
        for part in ("defaults", "auto_slot"):
            if sent.get(part):
                sent[part] = {name: value for name, value in sent[part].items() if value is not None or name == "storage"}
        return {name: value for name, value in sent.items() if value is not None or name == "collection"}


class SecondLookOut(BaseModel):
    """The small language model that reads a set code or an edition the scanner left open."""

    state: Literal["off", "missing", "downloading", "ready", "loading", "paused", "unavailable"] = Field(..., description="missing: switched on, but not downloaded; send `second_look: true` again. paused: it failed and is tried again. unavailable: not for this computer")
    message: Optional[str] = Field(None, description="Why, in words")
    done_bytes: int = Field(..., description="Of the download, while it runs")
    download_bytes: int = Field(..., description="Size of the whole download; about as much stays on the disk")
    memory_bytes: int = Field(..., description="About what it needs while it is loaded. Given back after some minutes without a question")
    downloaded: bool = Field(..., description="Completely: it can be switched on without a download")
    on_disk: bool = Field(..., description="Something of it is on the disk and can be deleted")


class OlderCards(Strict):
    action: Literal["take", "leave"] = Field(..., description="take: some of them may be saved already, so check the list")


class CameraRequest(Strict):
    device_id: DeviceId = Field(..., description="Random name the page makes up when it loads")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] = "This device"
    take_over: bool = Field(False, description="Also if another device is scanning")


class ShownSlot(Strict):
    page: int = Field(..., ge=1, le=10000)
    slot: int = Field(..., ge=1, le=100)


class CapturePlace(Strict):
    condition: Condition
    storage: Optional[Place]
    slot: Optional[ShownSlot] = Field(None, description="The slot that the page showed; null: none is given. If a card of the session has it by "
                                                        "now, the next free one is given. Left out: the slot of the settings when it is read")


class CaptureMeta(Strict):
    """What the browser knows about a picture. Unknown = left out, never 0."""

    capture_id: CaptureId = Field(..., description="Sent again with the same id, it is one picture")
    device_id: DeviceId
    sequence: int = Field(0, ge=0)
    trigger: Optional[Literal["auto", "button", "file"]] = Field(None, description="file: chosen by a person. If no card comes of it, it stays as unread")
    force: bool = Field(False, description="The user says: this is one more copy")
    camera: Optional[Literal["holds", "held"]] = Field(None, description="holds: this device scans now. held: it did when the card was laid down. "
                                                                         "Either way the picture is taken, also after a pause or when another device "
                                                                         "has the camera since. Left out: refused then")
    placement: Optional[Annotated[str, StringConstraints(max_length=64)]] = Field(None, description="Changes when a card was put down")
    card: bool = Field(False, description="A card can be seen in the picture. It gets its entry at once, as being read, and keeps it if nothing "
                                          "can be read. Left out: the entry comes with the reading")
    covered: Optional[float] = Field(None, ge=0, le=1, description="Largest share of the card area hidden since the last placement")
    began: Optional[Literal["moved", "laid"]] = Field(None, description="How this placement began, if the page is sure. moved: a hand only pushed or "
                                                                        "covered the card. laid: one more card was put on it, also if it is the same. "
                                                                        "Left out: if it is the same card again, its entry only says so (`seen_again`)")
    watched: bool = Field(False, description="The page saw the card without a gap since it was put down, and it did not change: whatever is read, it is one card")
    at: Optional[float] = Field(None, ge=0, description="The device's running clock in seconds")
    waited: Optional[float] = Field(None, description="Seconds this picture waited on the device since it was taken, for example without a "
                                                      "connection. Its card counts as laid down that long ago, at most a day")
    rotation: Optional[Literal[0, 90, 180, 270]] = Field(None, description="Default: that of the session")
    place: Optional[CapturePlace] = Field(None, description="What the page showed for new cards when the picture was taken. The card gets "
                                                            "this, also if it is read after a change. Default: the settings when it arrives")
    recording: Optional[Annotated[str, StringConstraints(max_length=64)]] = Field(None, description="The running recording of `/scan/lab/recordings` "
                                                                                              "that this picture belongs to")
    browser_ms: Optional[float] = Field(None, description="For the recording: the page's clock when the picture was taken")


class CaptureAnswer(BaseModel):
    accepted: bool = Field(..., description="true: stored on the server and will be read")
    reason: Optional[Literal["paused", "other_camera", "scanner_unavailable", "queue_full"]] = None
    queue: int = Field(..., description="Pictures waiting to be read")
    item_id: Optional[str] = Field(None, description="The entry of this card, if there is one already")


class CaptureStatus(BaseModel):
    """What became of a picture; also sent as the event ``capture.done``."""

    capture_id: str
    state: Literal["waiting", "unread", "done"]
    accepted: Optional[bool] = Field(None, description="Whether it was of use; null while it waits")
    reason: Optional[str] = Field(None, description="Why not, for example blurry, no_card or unsure")
    item_id: Optional[str] = None
    more: bool = Field(False, description="Another picture of the same card would help")
    after: float = Field(0.0, description="Seconds to wait for it")
    lamp: bool = Field(False, description="A lamp mirrors on the card, so its edition cannot be read: the lamp should move to the side")
    undo_id: Optional[str] = Field(None, description="In the answer to ask and discard: the step that brings the picture back")


class CaptureAction(Strict):
    action: Literal["try_again", "ask", "discard"] = Field(
        ..., description="ask: becomes an open question in Review. discard: also for a picture that still waits; `409 being_read` for the one being read")


class ItemProduct(BaseModel):
    opening_id: str
    name: str
    pack: int = Field(..., description="0: fixed contents or a promo")
    pull_id: str


class FittingPrinting(BaseModel):
    """The one printing that goes with everything that was read. Not chosen: a person agrees by answering with it."""

    set_code: str
    rarity: str
    image_id: Optional[int]
    variant_id: Optional[str]
    language: Optional[str] = Field(..., description="null: has to be said")
    first_edition: Optional[bool] = Field(..., description="null: has to be said")


class ScanItemOut(BaseModel):
    """One physical card."""

    id: str
    revision: int
    person_revision: int = Field(0, description="The last revision that a person made. Above it, a reading came later: an answer about the card "
                                                "as it was before is still taken")
    order: int = Field(..., description="In the order the cards were put down")
    created_at: str
    changed_at: str
    state: ItemState
    source: Literal["camera", "copy", "review_queue", "older_session"]
    card_id: Optional[int]
    name: Optional[str]
    set_code: Optional[str]
    rarity: Optional[str]
    image_id: Optional[int]
    variant_id: Optional[str]
    language: Optional[str]
    first_edition: Optional[bool] = Field(..., description="null: not known")
    condition: str
    storage: Optional[str]
    position: Optional[str]
    quantity: int = Field(..., description="1, except for a question of the older review queue")
    question: Optional[QuestionField] = Field(..., description="What is or was unclear first")
    open: List[CardPart] = Field(..., description="Everything that is not certain")
    fits: Optional[FittingPrinting] = Field(None, description="A proposal while something is open")
    for_all: List[CardPart] = Field(..., description="Certain, but not read on this card: said about all of them")
    derived: List[CardPart] = Field(..., description="Certain, but not read: it follows from the rest, for example English from a set code without a region")
    evidence: List[str] = Field(..., description="What agreed: name, artwork, set_code")
    new_printing: bool = Field(..., description="A person chose a printing the catalog does not have. Saving adds it there, marked as known only from a scan")
    copy_of: Optional[str]
    seen_again: Optional[str] = Field(..., description="The camera saw this card once more, and it could not tell whether one more copy was put down. That makes no "
                                                        "line and no question, and nothing is counted by itself. Names the first of these times: said with "
                                                        "`POST /scan/items/{item_id}/copy`, it was one more copy. Null: not seen again")
    skipped: bool = Field(..., description="Outdated, always false")
    frame_url: Optional[str] = Field(..., description="The camera picture; private, not to be stored by the browser")
    card_url: Optional[str] = Field(..., description="The straightened card, if there is one")
    filed: bool = Field(..., description="Saved by itself while a product is being opened. It stays in the list until that is cleared")
    product: Optional[ItemProduct] = Field(..., description="The opened product it is recorded in")
    product_note: Optional[str] = Field(..., description="Why it is asked from which product it is")
    collection: Optional[str] = Field(..., description="Where it was saved")
    operation_id: Optional[str] = Field(..., description="With which operation it was saved")
    picture_problem: Optional[str] = Field(..., description="The card is saved, but its picture could not be stored")
    picture_note: Optional[str] = Field(..., description="Its picture is kept, but without a link to the copy")
    undo_id: Optional[str] = Field(..., description="Step that takes back the latest change of this card. In the answer to a change: this change; null if nothing changed")


class ScanItemList(BaseModel):
    total: int
    items: List[ScanItemOut]


MAX_SAVED = 20_000  # cards in one save


class SeenRevision(Strict):
    revision: int = Field(..., description="The one you saw; `409 item_changed` if the card was changed since")


class ItemSeen(Strict):
    """A card as it was on the screen."""

    id: ItemId
    revision: int


class ScanItemChange(Strict):
    """Only what is sent changes. A new printing is a whole one: card, set code, rarity and artwork."""

    revision: int = Field(..., description="The one you saw; `409 item_changed` if the card was changed since")
    condition: Optional[Condition] = None
    storage: Optional[Place] = None
    position: Optional[Place] = None
    language: Optional[str] = Field(None, description="Changes the language of the card, and the letters of its set code if a printing is sent too. Only this "
                                    "field changes it: the letters in a set_code never do")
    first_edition: Optional[bool] = None
    printing_id: Optional[str] = Field(None, max_length=64, description="From GET /scan/printings. The card keeps its language, if none is sent: the set code is written in it")
    card_id: Optional[int] = Field(None, gt=0, description="With printing_id, if it is another card")
    image_id: Optional[int] = Field(None, gt=0, description="With a printing, if the catalog does not know its artwork")
    set_code: Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40)]] = Field(
        None, description="With rarity, instead of printing_id: any set code. It only chooses the printing: for a German card LOB-EN001 is stored as LOB-DE001, unless language says another one")
    rarity: Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]] = None
    not_in_catalog: bool = Field(False, description="The person says: this set code and rarity exist, the catalog lacks them. Only then are they added there. Not for a card that is saved already")
    more_copies: int = Field(0, ge=0, le=99, description="So many more of the same, as cards of their own")

    _language = field_validator("language")(classmethod(lambda cls, value: check_language(value)))

    def changes(self) -> Dict[str, object]:
        sent = self.model_dump(exclude_unset=True, exclude={"revision", "printing_id", "card_id", "image_id", "set_code", "rarity", "not_in_catalog", "more_copies"})
        return {name: value or None if name in ("storage", "position") else value for name, value in sent.items()
                if value is not None or name in ("storage", "position")}

    @model_validator(mode="after")
    def _printing(self) -> "ScanItemChange":
        if (self.set_code is None) != (self.rarity is None) or (self.printing_id and self.set_code):
            raise ValueError("send printing_id, or set_code and rarity together")
        if self.printing_id is None and self.set_code is None and (self.card_id or self.image_id or self.not_in_catalog):
            raise ValueError("card_id, image_id and not_in_catalog need a printing")
        return self


class ScanItemsBatch(Strict):
    action: Literal["change", "remove", "take_again"] = Field(..., description="take_again: removed, and the card may still lie there: the next picture of it is a new card")
    items: List[ItemSeen] = Field(..., min_length=1, max_length=MAX_IDS, description="As you saw them; `409 item_changed` names those that changed since")
    condition: Optional[Condition] = None
    storage: Optional[Place] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None

    _language = field_validator("language")(classmethod(lambda cls, value: check_language(value)))

    def changes(self) -> Dict[str, object]:
        sent = self.model_dump(exclude_unset=True, exclude={"action", "items"})
        return {name: value or None if name == "storage" else value for name, value in sent.items() if value is not None or name == "storage"}

    @model_validator(mode="after")
    def _something(self) -> "ScanItemsBatch":
        if self.action == "change" and not self.changes():
            raise ValueError("say what to change")
        return self


class ItemsProduct(Strict):
    """From which opened product these cards are."""

    items: List[ItemSeen] = Field(..., min_length=1, max_length=MAX_IDS)
    opening_id: Optional[ItemId] = Field(None, description="null: from none. With order_lot_id: they are the ordered copies")
    pack: Optional[int] = Field(None, ge=0, le=1000, description="Default: the pack in progress. 0: fixed contents or a promo")
    order_lot_id: Optional[ItemId] = None

    @model_validator(mode="after")
    def _one(self) -> "ItemsProduct":
        if self.order_lot_id and self.opening_id:
            raise ValueError("send opening_id or order_lot_id, not both")
        if self.pack is not None and self.opening_id is None:
            raise ValueError("pack needs an opening_id")
        return self


class ProductSaid(BaseModel):
    operation_id: Optional[str] = Field(..., description="For the undo, if the cards were saved already")
    undo_id: Optional[str] = Field(..., description="For the undo, if they were not")


class ProductChoice(BaseModel):
    opening_id: str
    name: str
    pack: int
    reasons: List[str]
    cautions: List[str]
    packs_unopened: Optional[int]


class OrderChoice(BaseModel):
    lot_id: str
    name: str
    date: str


class ProductChoices(BaseModel):
    """Opened products this card could come from, the likelier one first."""

    products: List[ProductChoice]
    orders: List[OrderChoice]
    preselected: Optional[Literal["opening", "order"]]


class TakenOut(BaseModel):
    operation_id: str = Field(..., description="For the undo")


class ScanItemsChanged(BaseModel):
    changed: int
    undo_id: Optional[str] = Field(..., description="For the undo of this change")
    items: List[ScanItemOut]


class ScanCleared(BaseModel):
    removed: int = Field(..., description="Unsaved cards taken off the list; with `everything` all of its cards")
    in_review: int = Field(..., description="Open questions that are left")
    undo_id: Optional[str] = Field(..., description="For the undo; null if the list was empty")


class PossiblePrinting(BaseModel):
    id: str = Field(..., description="Made from the content: means the same printing for ever")
    card_id: int
    name: str
    set_code: str
    rarity: str
    image_id: Optional[int]
    variant_id: Optional[str]
    set_name: str
    source: Literal["catalog", "region", "saved"] = Field(..., description="region: the rarity is known from another region of this printing")


class ScanPrintings(BaseModel):
    printings: List[PossiblePrinting]


class ScanSaveRequest(Strict):
    collection: Optional[str] = Field(None, description="Default: `target` of the session")
    items: List[ItemSeen] = Field(..., min_length=1, max_length=MAX_SAVED, description="The ready cards as they were shown. Exactly these are saved, or none")


class ScanSaved(BaseModel):
    """The cards are in the collection. Their pictures follow (``pictures_due`` and ``pictures_missing`` of the session)."""

    cards: int
    collection: str
    operation_id: str = Field(..., description="For the undo")
    in_review: int = Field(..., description="Open questions; they were not saved")
    warnings: List[str]


class ScanUndoRequest(Strict):
    id: Optional[str] = Field(None, max_length=64, description="Default: the latest step")


class ScanUndone(BaseModel):
    id: str
    scope: Literal["scan", "review"]
    summary: str
    item_ids: List[str]


class ScanSessionExport(BaseModel):
    exported_at: str
    items: List[ScanItemOut]
