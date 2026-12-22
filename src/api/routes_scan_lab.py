"""The scanner lab for developers (``/api/v1/scan/lab``, admin): what the scanner sees in one picture, pictures with the
right answer, and how often it finds that answer. The recognition itself is in ``src/services/scanner/lab.py``."""

from __future__ import annotations

import io
import os
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, Request, status
from pydantic import BaseModel, Field

from src.api import common
from src.api.common import ADMIN, _io_bound, make_router
from src.api.errors import ApiError
from src.api.routes_jobs import JobOut
from src.api.routes_scan import _photo_bytes
from src.services import lab_benchmark, scan_api

router = make_router("scan")
PICTURES = {"quad": "Card found", "warped": "Straightened", "warped_180": "Turned round", "art": "Artwork",
            "set_roi": "Set code", "name_roi": "Name"}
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


class LabState(BaseModel):
    available: bool
    message: str
    references: Optional[int] = Field(None, description="Card pictures the scanner compares with")
    building: bool = Field(False, description="They are being read again")
    labelled: int = Field(description="Pictures with the right answer")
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


def _hit(card_id: Any, name: Optional[str] = None, score: Optional[float] = None) -> LabHit:
    from src.services.scanner import lab

    return LabHit(card_id=card_id, name=name or lab._card_name(card_id), score=score)


def _benchmark() -> Optional[LabBenchmark]:
    last = lab_benchmark.last
    if last is None:
        return None
    return LabBenchmark(
        frames=last["frames"], rotation=last["rotation"], first=last["top1"], first_five=last["top5"], confident=last["confident"],
        confident_right=last["confident_precision"], median_ms=last["median_ms"], file=os.path.basename(last["export"]),
        failures=[LabFailure(file=one["file"], expected=_hit(one["label"]), found=[_hit(found) for found in one["top"][:3] if found is not None],
                             reason=one.get("review_reason") or one.get("error")) for one in last["failures"][:200]])


def _state() -> LabState:
    state = scan_api.status()
    index = state.get("art_index") or {}
    labelled = 0
    if state["available"]:
        from src.services.scanner import lab

        labelled = len(lab.labelled_frames())
    return LabState(available=state["available"], message=state["message"], references=index.get("items"),
                    building=bool(index.get("building")), labelled=labelled, benchmark=_benchmark())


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
    return await _io_bound(_state)


@router.post("/scan/lab/analyse", response_model=LabAnalysis, dependencies=ADMIN, openapi_extra=PHOTO_BODY)
async def analyse_photo(request: Request, rotation: int = 0) -> LabAnalysis:
    """Everything the scanner makes of one picture. Nothing is stored."""
    _rotation(rotation)
    _ready()
    data = await _photo(request)
    await common.card_database()
    from src.services.scanner import lab

    try:
        found = await _io_bound(lab.analyze, data, rotation)
    except scan_api.InvalidImage as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from None
    steps, decision = found["steps"], found["decision"]
    return LabAnalysis(
        card_found=found["card_detected"], name=decision.get("name"), card_id=decision.get("card_id"), set_code=decision.get("set_code"),
        sure=bool(decision.get("auto_accept")), reason=decision.get("review_reason"), total_ms=found["total_ms"],
        pictures=[LabPicture(title=title, image=steps[key]) for key, title in PICTURES.items() if steps.get(key)],
        text={key: None if value is None else str(value) for key, value in (steps.get("ocr") or {}).items()},
        readings=[LabReading(kind=str(one["kind"]), read=str(one["read"]), status=str(one["status"]), value=one.get("value"),
                             options=[str(option) for option in one.get("options") or []]) for one in steps.get("corrections") or []],
        methods=[LabMethod(**{**one, "top": [LabHit(**hit) for hit in one["top"]]}) for one in found["methods"]])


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
    return JobOut(**lab_benchmark.start(body.rotation).public())


@router.post("/scan/lab/index", response_model=LabState, status_code=status.HTTP_202_ACCEPTED, dependencies=ADMIN)
async def read_references_again() -> LabState:
    """Read all card pictures again, in the background."""
    _ready()
    await _io_bound(lambda: scan_api._manager().rebuild_art_index(force=True))
    return await _io_bound(_state)
