"""The scanner lab for developers (``/api/v1/scan/lab``, admin): what the scanner sees in one picture, pictures with the
right answer, and how often it finds that answer. The recognition itself is in ``src/services/scanner/lab.py``."""

from __future__ import annotations

import io
import os
from typing import Any, Dict, List, Literal, Optional

from fastapi import HTTPException, Request, status
from pydantic import BaseModel, Field

from src.api import common
from src.api.common import ADMIN, _io_bound, make_router
from src.api.errors import ApiError
from src.api.routes_jobs import JobOut
from src.api.routes_scan import _photo_bytes
from src.services import image_sync, lab_benchmark, lab_camera, lab_pictures, lab_scanner, scan_api
from src.services.scanner import field_recording

router = make_router("scan")
PICTURES = {"quad": "Card found", "warped": "Straightened", "warped_180": "Turned round", "art": "Artwork",
            "set_roi": "Set code", "name_roi": "Name", "edition_roi": "Edition"}
ROTATIONS = (0, 90, 180, 270)


class LabPicture(BaseModel):
    title: str
    image: str = Field(description="data: URL")


class LabHit(BaseModel):
    card_id: int
    name: str
    score: Optional[float] = None


class LabMethod(BaseModel):
    method: str
    top: List[LabHit]
    confident: Optional[bool] = None
    ms: Optional[float] = None
    detail: Optional[str] = None


class LabReading(BaseModel):
    kind: str
    read: str
    status: str
    value: Optional[str] = None
    options: List[str] = []


class LabLine(BaseModel):
    text: str
    confidence: Optional[float] = Field(None, description="0 to 1")


class LabReader(BaseModel):
    reader: str = Field(description="accurate, fast or doctr")
    ms: Optional[float] = None
    error: Optional[str] = None
    lines: List[LabLine] = []


class LabAnalysis(BaseModel):
    card_found: bool
    name: Optional[str] = None
    card_id: Optional[int] = None
    set_code: Optional[str] = None
    sure: bool
    reason: Optional[str] = Field(None, description="Why a person has to look")
    total_ms: float
    pictures: List[LabPicture]
    text: Dict[str, Optional[str]] = Field(description="What was read, by field")
    readings: List[LabReading] = Field(description="Codes and numbers that look like others")
    methods: List[LabMethod]
    readers: List[LabReader] = Field([], description="Everything each text reader of this computer saw")


class LabFailure(BaseModel):
    file: str
    expected: LabHit
    found: List[LabHit]
    reason: Optional[str] = None


class LabBenchmark(BaseModel):
    frames: int
    rotation: int
    first: float = Field(description="Share of pictures with the right card in the first place")
    first_five: float
    confident: int
    confident_right: Optional[float] = None
    median_ms: Optional[float] = None
    failures: List[LabFailure] = Field(description="The first 200")
    file: str = Field(description="All of them, in the folder `debug/scan_bench`")


class LabDecision(BaseModel):
    at: str
    used: bool
    reason: Optional[str] = Field(None, description="Why it was not used, or what is open about the card")
    card: Optional[str] = None
    measured: Dict[str, float]


class LabLogLine(BaseModel):
    at: str
    text: str
    bad: bool


class LabLimit(BaseModel):
    name: str
    label: str
    low: float
    high: float
    step: float
    default: float
    value: float


class LabScanner(BaseModel):
    decisions: List[LabDecision] = Field(description="About the last 50 pictures of the camera on the scan page, the newest first")
    log: List[LabLogLine] = Field(description="The last 50 lines of the scanner's log, the newest last. In memory only")
    limits: List[LabLimit] = Field(description="Hold for all scans until the app restarts")


class LabLimitIn(BaseModel):
    model_config = {"extra": "forbid"}

    value: Optional[float] = Field(description="null: back to the default")


class LabState(BaseModel):
    available: bool
    message: str
    references: Optional[int] = Field(None, description="Card pictures on this computer that the scanner compares with")
    unusable: List[LabHit] = Field([], description="Cards with a damaged or empty picture, at most 50, from the last time all were read")
    unusable_pictures: Optional[int] = Field(None, description="All of these pictures. Null: not read since the start of the app")
    cards: int = Field(0, description="Cards in the card database")
    cards_without_picture: int = Field(0, description="Of these, those without a picture on this computer: the scanner can only find them by their text")
    building: bool = Field(False, description="They are being read again: the job `scan_pictures`")
    labelled: int = Field(description="Pictures with the right answer")
    camera: bool = Field(description="Whether the private folder for camera pictures and recordings is there, see docs/CardScanning.md")
    benchmark: Optional[LabBenchmark] = Field(None, description="The last one since the start of the app")


class LabLabel(BaseModel):
    file: str
    labelled: int


class LabBenchmarkIn(BaseModel):
    model_config = {"extra": "forbid"}

    rotation: int = Field(0, description="0, 90, 180 or 270")


def _rotation(value: int) -> int:
    if value not in ROTATIONS:
        raise ApiError(422, "rotation is 0, 90, 180 or 270", "validation_error", field="rotation")
    return value


def _hit(card_id: int) -> LabHit:
    return LabHit(card_id=card_id, name=getattr(common.ygo_service.lookup_card_by_id_or_image(card_id), "name", None) or f"Card {card_id}")


def _benchmark() -> Optional[LabBenchmark]:
    last = lab_benchmark.last
    if last is None:
        return None
    return LabBenchmark(
        frames=last["frames"], rotation=last["rotation"], first=last["top1"], first_five=last["top5"], confident=last["confident"],
        confident_right=last["confident_precision"], median_ms=last["median_ms"], file=os.path.basename(last["export"]),
        failures=[LabFailure(file=one["file"], expected=_hit(one["label"]), found=[_hit(found) for found in one["top"][:3] if found is not None],
                             reason=one.get("review_reason") or one.get("error")) for one in last["failures"][:200]])


def _pictures() -> tuple[int, int, List[int]]:
    """All cards, those of which no picture is on this computer, and the pictures that are."""
    cards = common.ygo_service._cards_cache.get("en") or []
    try:
        there = {name.partition(".")[0] for name in os.listdir(image_sync.IMAGES_DIR) if name.endswith(".jpg")}
    except FileNotFoundError:
        there = set()
    here = [[one.id for one in card.card_images or [] if str(one.id) in there] for card in cards]
    return len(cards), sum(not images for images in here), list(dict.fromkeys(image for images in here for image in images))


def _state() -> LabState:
    state = scan_api.status()
    labelled = 0
    if state["available"]:
        from src.services.scanner import lab

        labelled = len(lab.labelled_frames())
    cards, without, pictures = _pictures()
    checked = lab_pictures.last
    return LabState(cards=cards, cards_without_picture=without, available=state["available"], message=state["message"], references=len(pictures),
                    unusable=[_hit(found) for found in checked.unusable[:50]] if checked else [],
                    unusable_pictures=len(checked.unusable) if checked else None, building=lab_pictures.running(), labelled=labelled,
                    camera=lab_camera.enabled(), benchmark=_benchmark())


def _ready() -> None:
    state = scan_api.status()
    if not state["available"]:
        raise ApiError(503, state["message"], "scanner_unavailable")


async def _photo(request: Request) -> bytes:
    data = await _photo_bytes(request)
    try:
        scan_api.check_dimensions(data)
    except scan_api.ImageTooLarge as error:
        raise HTTPException(status_code=413, detail=str(error)) from None
    except scan_api.InvalidImage as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return data


PHOTO_BODY = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}}}}}}}


@router.get("/scan/lab", response_model=LabState, dependencies=ADMIN)
async def lab_state() -> LabState:
    await common.card_database()
    return await _io_bound(_state)


def _scanner() -> LabScanner:
    return LabScanner(decisions=lab_scanner.decisions(), log=lab_scanner.log(), limits=lab_scanner.limits())


@router.get("/scan/lab/scanner", response_model=LabScanner, dependencies=ADMIN)
async def running_scanner() -> LabScanner:
    """The last decisions about camera pictures, and what can be changed about the scanner."""
    return _scanner()


@router.put("/scan/lab/limits/{name}", response_model=LabScanner, dependencies=ADMIN)
async def change_limit(name: str, body: LabLimitIn) -> LabScanner:
    """For all scans until the app restarts."""
    try:
        if not await _io_bound(lab_scanner.change, name, body.value):
            raise ApiError(404, "The scanner has no such limit", "not_found")
    except ValueError as error:
        raise ApiError(422, str(error), "validation_error", field="value") from None
    return _scanner()


@router.post("/scan/lab/analyse", response_model=LabAnalysis, dependencies=ADMIN, openapi_extra=PHOTO_BODY)
async def analyse_photo(request: Request, rotation: int = 0, recording: Optional[str] = None, browser_ms: Optional[float] = None) -> LabAnalysis:
    """Everything the scanner makes of one picture. Nothing is stored, unless the picture was taken during a `recording`
    (at `browser_ms`, on the clock the recording was started with): then both are kept with it."""
    _rotation(rotation)
    _ready()
    data = await _photo(request)
    await common.card_database()
    from src.services.scanner import lab

    attempt = await _io_bound(lab_camera.begin_attempt, recording, data, rotation, browser_ms) if recording else {}
    try:
        found = await _io_bound(lab.analyze, data, rotation)
    except Exception as error:
        lab_camera.finish_attempt(attempt, failure=type(error).__name__)
        if not isinstance(error, (scan_api.InvalidImage, RuntimeError)):
            raise
        raise HTTPException(status_code=422 if isinstance(error, scan_api.InvalidImage) else 503, detail=str(error)) from None
    lab_camera.finish_attempt(attempt, found["decision"])
    steps, decision = found["steps"], found["decision"]
    return LabAnalysis(
        card_found=found["card_detected"], name=decision.get("name"), card_id=decision.get("card_id"), set_code=decision.get("set_code"),
        sure=bool(decision.get("auto_accept")), reason=decision.get("review_reason"), total_ms=found["total_ms"],
        pictures=[LabPicture(title=title, image=steps[key]) for key, title in PICTURES.items() if steps.get(key)],
        text={key: None if value is None else str(value) for key, value in (steps.get("ocr") or {}).items()},
        readings=[LabReading(kind=str(one["kind"]), read=str(one["read"]), status=str(one["status"]), value=one.get("value"),
                             options=[str(option) for option in one.get("options") or []]) for one in steps.get("corrections") or []],
        methods=[LabMethod(**{**one, "top": [LabHit(**hit) for hit in one["top"]]}) for one in found["methods"]],
        readers=[LabReader(**one) for one in steps.get("readers") or []])


def _upright_jpeg(data: bytes, rotation: int) -> bytes:
    """As the benchmark reads it: the name ends with .jpg, and the card stands upright."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as image:
        if not rotation and image.format == "JPEG":
            return data
        out = io.BytesIO()
        ImageOps.exif_transpose(image).convert("RGB").rotate(-rotation, expand=True).save(out, "JPEG", quality=95)
        return out.getvalue()


@router.post("/scan/lab/labels", response_model=LabLabel, status_code=status.HTTP_201_CREATED, dependencies=ADMIN, openapi_extra=PHOTO_BODY)
async def label_photo(request: Request, card_id: int, rotation: int = 0) -> LabLabel:
    """Keep the picture with the right answer, for the benchmark (`data/scans/raw_images`)."""
    _rotation(rotation)
    _ready()
    data = await _photo(request)
    await common.card_database()
    if common.ygo_service.lookup_card_by_id_or_image(card_id) is None:
        raise ApiError(404, "This card is not in the card database", "not_found", field="card_id")

    def save() -> LabLabel:
        from src.services.scanner import lab

        try:
            content = _upright_jpeg(data, rotation)
        except (OSError, ValueError, SyntaxError):
            raise HTTPException(status_code=422, detail="The picture could not be read") from None
        path = lab.save_label(content, card_id)
        return LabLabel(file=os.path.basename(path), labelled=len(lab.labelled_frames()))

    return await _io_bound(save)


@router.post("/scan/lab/benchmark", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED, dependencies=ADMIN)
async def run_benchmark(body: LabBenchmarkIn = LabBenchmarkIn()) -> JobOut:
    """The scanner on every picture with the right answer. The answer is the job; the result is in `GET /scan/lab`."""
    _rotation(body.rotation)
    _ready()
    await common.card_database()
    if not (await _io_bound(_state)).labelled:
        raise ApiError(409, "There is no picture with the right answer yet.", "nothing_to_do")
    try:
        return JobOut(**lab_benchmark.start(body.rotation).public())
    except lab_benchmark.OtherRotation as error:
        raise ApiError(409, str(error), "benchmark_running", field="rotation") from None


@router.post("/scan/lab/index", response_model=LabState, status_code=status.HTTP_202_ACCEPTED, dependencies=ADMIN)
async def read_references_again() -> LabState:
    """Read all card pictures as the scanner does and find those it cannot use, in the background (the job
    `scan_pictures`). If that runs already, it goes on."""
    _ready()
    await common.card_database()
    pictures = (await _io_bound(_pictures))[2]
    if not pictures:
        raise ApiError(409, "There is no card picture on this computer yet.", "nothing_to_do")
    lab_pictures.start(image_sync.IMAGES_DIR, pictures)
    return await _io_bound(_state)


# --------------------------------------------------------------------------- the camera: its picture and recordings


class LabClip(BaseModel):
    """Times in milliseconds: `browser_ms` on the clock of the page, `epoch_ms` since 1970."""
    model_config = {"extra": "forbid"}

    rotation: int = 0
    browser_ms: float
    epoch_ms: float
    width: Optional[float] = None
    height: Optional[float] = None
    source_fps: Optional[float] = None


class LabRecordingIn(LabClip):
    container: Literal["webm", "mp4"]


class LabRecordingStarted(BaseModel):
    id: str
    max_seconds: int
    chunk_bytes: int = Field(description="The most that one piece can hold")


class LabChunk(LabClip):
    sequence: int = Field(ge=0, description="0, 1, 2 and so on. The last one can be sent again")
    data: str = Field(max_length=400_000, description="base64")
    timecode_ms: Optional[float] = None
    hidden: Optional[bool] = None
    measured_fps: Optional[float] = None
    frames: Optional[float] = None
    buffered_bytes: Optional[float] = None
    gap_ms: Optional[float] = None


class LabRecordingState(BaseModel):
    bytes: int
    attempts: int = Field(description="Pictures the scanner was asked about meanwhile")


class LabRecordingEnd(BaseModel):
    model_config = {"extra": "forbid"}

    reason: Literal["stop", "duration", "track_ended", "encoder_error", "backpressure", "disconnected"]


class LabRecording(LabRecordingState):
    id: str = Field(description="Its folder in `recordings`")
    complete: bool
    reason: str


class LabShared(BaseModel):
    id: str


class LabShownPicture(BaseModel):
    model_config = {"extra": "forbid"}

    image: Optional[str] = Field(None, max_length=940_000, description="data: URL of a JPEG, at most 1920 x 1080. Null: there is no new one, so the old one is removed")
    rotation: int = 0


NOT_THERE = "This recording has ended."


@router.post("/scan/lab/recordings", response_model=LabRecordingStarted, status_code=status.HTTP_201_CREATED, dependencies=ADMIN)
async def start_recording(body: LabRecordingIn) -> LabRecordingStarted:
    """Record the camera into the private folder of the computer the scanner runs on, one at a time. The video follows in
    pieces; a minute without one ends it."""
    _rotation(body.rotation)
    try:
        recording = await _io_bound(lab_camera.in_order, lab_camera.start, body.model_dump(exclude_none=True), body.rotation)
    except BlockingIOError:
        raise ApiError(409, "A recording is running already.", "recording_running") from None
    except OSError:
        raise ApiError(409, "Recording is switched off, or there is no room for it.", "recording_unavailable") from None
    return LabRecordingStarted(id=recording, max_seconds=field_recording.MAX_SECONDS, chunk_bytes=field_recording.CHUNK)


@router.post("/scan/lab/recordings/{recording}/chunks", response_model=LabRecordingState, dependencies=ADMIN)
async def add_to_recording(recording: str, body: LabChunk) -> LabRecordingState:
    _rotation(body.rotation)
    try:
        return LabRecordingState(**await _io_bound(lab_camera.in_order, lab_camera.append, recording, body.model_dump(exclude_none=True), body.rotation))
    except lab_camera.NotRunning:
        raise ApiError(404, NOT_THERE, "not_found") from None
    except OSError:
        raise ApiError(507, "There is no more room for the recording.", "storage_full") from None
    except ValueError as error:
        raise ApiError(422, str(error), "validation_error") from None


@router.post("/scan/lab/recordings/{recording}/end", response_model=LabRecording, dependencies=ADMIN)
async def end_recording(recording: str, body: LabRecordingEnd) -> LabRecording:
    """Can be asked again if the answer was lost."""
    try:
        return LabRecording(**await _io_bound(lab_camera.in_order, lab_camera.end, recording, body.reason))
    except lab_camera.NotRunning:
        raise ApiError(404, NOT_THERE, "not_found") from None


@router.post("/scan/lab/picture", response_model=LabShared, status_code=status.HTTP_201_CREATED, dependencies=ADMIN)
async def share_picture() -> LabShared:
    """Keep the present picture of the camera in the private folder (`latest.json`), for an hour at most."""
    try:
        shared = await _io_bound(lab_camera.share)
    except OSError:
        shared = None
    if shared is None:
        raise ApiError(409, "Sharing is switched off, or another page shares its camera.", "sharing_unavailable")
    return LabShared(id=shared)


@router.put("/scan/lab/picture/{shared}", status_code=status.HTTP_204_NO_CONTENT, dependencies=ADMIN)
async def show_picture(shared: str, body: LabShownPicture) -> None:
    _rotation(body.rotation)
    try:
        goes_on = await _io_bound(lab_camera.show, shared, body.image, body.rotation)
    except OSError:
        goes_on = False
    if not goes_on:
        raise ApiError(404, "Sharing has ended.", "not_found")


@router.delete("/scan/lab/picture/{shared}", status_code=status.HTTP_204_NO_CONTENT, dependencies=ADMIN)
async def stop_sharing_picture(shared: str) -> None:
    await _io_bound(lab_camera.stop_sharing, shared)
