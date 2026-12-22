"""Pictures of cards: of the catalog, of an exact printing, and the owner's own scans."""

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class ExactPrinting(BaseModel):
    """Everything two printings can differ in. Pictures are shown for a printing only if all of it is the same."""

    set_code: str = Field(..., description="With the letters of its region")
    rarity: str
    language: Optional[str] = Field(None, description="null: not known")
    first_edition: Optional[bool] = Field(None, description="null: not known")
    image_id: Optional[int] = Field(None, description="The artwork; null is the main one")


class RealPicture(ExactPrinting):
    """A photo or scan of exactly this printing, from the catalog. Foil may show."""

    card_id: int
    picture_id: int


class ConfirmedArtwork(BaseModel):
    """A printing that shows another artwork than the catalog says."""

    card_id: int
    set_code: str
    rarity: str
    image_id: Optional[int] = None
    picture_id: int = Field(..., description="The picture to show instead of `image_id`")


class NeutralPicture(BaseModel):
    card_id: int
    picture_id: int


class ScanCount(ExactPrinting):
    card_id: int
    scans: int
    poor: int = Field(..., description="How many of them are hard to read")
    scan_id: str = Field(..., description="The one to show: the newest that is easy to read, else the newest")


class PictureOverview(BaseModel):
    """What lists need to know about pictures. A printing that is not named has a neutral picture and no scan."""

    real: List[RealPicture]
    confirmed: List[ConfirmedArtwork]
    photos: List[int] = Field(..., description="Pictures of the catalog that show one printed card. They stand for no "
                                               "other printing, also where the catalog names them as artwork")
    neutral: List[NeutralPicture] = Field(..., description="Cards whose main picture is such a photo: the picture to "
                                                           "show instead for the card and its other printings")
    scans: List[ScanCount]
    open_scans: int = Field(..., description="Own scans whose printing is not certain")
    damaged_scans: int = Field(0, description="Own scans whose record cannot be read. They are kept, but not shown")


class CatalogPicture(BaseModel):
    picture_id: int
    source: Optional[str] = Field(None, description="ygoprodeck, ygoresources, yugipedia, or own for the owner's own "
                                                    "file; null: not known")
    page: Optional[str] = Field(None, description="Where it comes from")
    credit: Optional[str] = None
    photo: bool = Field(False, description="true: a photo or scan of one printed card, not a neutral picture")
    shows: Optional[ExactPrinting] = Field(None, description="The printing on the photo; null: not known, or no photo")


class ScanSuggestion(BaseModel):
    variant_id: Optional[str] = None
    set_code: str
    rarity: str
    image_id: Optional[int] = None
    owned: bool


class ScanLink(BaseModel):
    """The copy a scan belongs to."""

    file: str = Field(..., description="Collection file")
    key: str = Field(..., description="`key` of the stack in the compact collection")
    gone_at: Optional[str] = Field(None, description="Set: these copies were sold or removed")


class ScanDeparture(BaseModel):
    """What became of the copies."""

    how: Literal["sold", "lost", "damaged", "given_away", "removed"] = Field(..., description="removed: no sale or loss "
                                                                                              "is known for it")
    date: str = Field(..., description="The day of the ledger entry; for `removed` the moment")


class ScanPrinting(ExactPrinting):
    variant_id: Optional[str] = None


class CardScan(BaseModel):
    scan_id: str
    card_id: int
    state: Literal["assigned", "open"] = Field(..., description="open: its printing is not certain")
    printing: Optional[ScanPrinting] = Field(None, description="null: not known")
    link: Optional[ScanLink] = None
    departure: Optional[ScanDeparture] = Field(None, description="Set if the copies are gone, where scans are listed")
    link_unclear: bool = Field(False, description="true: it was linked, but nobody can say any more to which copy it "
                                                  "belongs. Offer to choose one")
    source_file: Optional[str] = Field(None, description="Set for a picture of the old scan page. Such a file always "
                                                         "stays; deleting only hides it")
    sha256: str = Field(..., description="Equal for doubles")
    captured_at: Optional[str] = None
    date_from: Optional[Literal["scan", "file"]] = Field(None, description="file: only the date of the file is known")
    quality: Optional[Literal["ok", "poor"]] = Field(None, description="null: not judged")
    quality_reason: Optional[Literal["blurry", "cut_off", "too_bright"]] = None
    decided_by: Literal["scanner", "person"]
    other_name: Optional[str] = Field(None, description="The card the picture seems to show instead")
    reasons: List[str] = Field(..., description="Why it is open")
    suggestions: List[ScanSuggestion] = Field(..., description="The best first")
    deleted_at: Optional[str] = None
    undo_id: Optional[str] = Field(None, description="`correlation_id` for `POST /card-scans/undo`, in the answer to a change")


class CardPictures(BaseModel):
    card_id: int
    catalog: List[CatalogPicture] = Field(..., description="Every artwork, the main one first")
    real: List[RealPicture]
    confirmed: List[ConfirmedArtwork]
    scans: List[CardScan] = Field(..., description="Newest first, only those with a certain printing")
    open_scans: int
    deleted_scans: List[CardScan] = Field(..., description="Those that can still be brought back")


class CardScanList(BaseModel):
    items: List[CardScan]
    total: int


class ScanLeft(BaseModel):
    scan_id: str
    reason: str


class CardScansUndone(CardScanList):
    left: List[ScanLeft] = Field(..., description="Scans of the same operation that were changed again since, and stay")


class ScanPrintingRequest(BaseModel):
    """`printing: null`: not known."""

    model_config = ConfigDict(extra="forbid")

    card_id: int = Field(..., ge=1)
    printing: Optional[ScanPrinting] = Field(...)


class ScanLinkRequest(BaseModel):
    """`file: null`: the scan belongs to no copy."""

    model_config = ConfigDict(extra="forbid")

    file: Optional[str] = Field(..., max_length=255)
    key: Optional[str] = Field(None, max_length=1000)
    other_printing: bool = Field(False, description="true: the scan gets the printing of the copy, also if it had another")


class ScanUndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    correlation_id: str = Field(..., min_length=1, max_length=100)


class ArtworkAdded(BaseModel):
    undo_id: Optional[str] = Field(None, description="For `POST /db/edits/{edit_id}/undo`")
    picture_id: int
    variant_id: Optional[str] = Field(None, description="The printing that has the artwork now")
    set_code: str
    rarity: str
