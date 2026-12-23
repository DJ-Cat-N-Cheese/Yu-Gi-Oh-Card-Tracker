"""Card image routes (#621).

* ``GET /api/v1/images/{filename}`` (read scope): one file from ``data/images``,
  e.g. ``89631139.jpg`` or ``89631139_high.jpg``. Strict name check (digits,
  optional ``_high``, ``.jpg``/``.png``); nothing outside ``data/images`` is served.
  Use it to copy ``local_only`` images (uploads) from another install.
* ``GET /api/v1/images/sync`` (admin): status and the last sync report.
* ``POST /api/v1/images/sync`` (admin): run the image sync, by default as a dry
  run (a report of what would be fetched from where, and what is missing).
* ``POST /api/v1/images/sync/cancel`` (admin): stop a running sync.
* ``POST /api/v1/images/sets`` (admin): load the set list and set pictures.
* ``GET`` and ``POST /api/v1/images/offline`` (admin): how much is missing for use without a connection, and load it.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Literal, Optional

from fastapi import Path, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from src.api.common import ADMIN, bad_request, conflict, make_router, not_found
from src.api.models_catalog import ImageSyncCancelled, ImageSyncStatus
from src.api.routes_jobs import JobOut
from src.services import image_sync, offline_pictures, set_pictures
from src.services.async_utils import io_bound
from src.services.jobs import jobs

router = make_router("images")

MEDIA_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "GIF": "image/gif"}


class ImageSyncRequest(BaseModel):
    model_config = {"extra": "forbid"}

    dry_run: bool = Field(True, description="Only report what would be fetched (no downloads)")
    high_res: bool = Field(False, description="Also fetch the large <id>_high.jpg files (detail views)")
    max_downloads: Optional[int] = Field(None, ge=1, le=100000, description="Stop after this many files")
    yugipedia: bool = Field(True, description="Fall back to Yugipedia files for printing-specific images")
    konami: bool = Field(True, description="Look up art versions in the Konami card database (slow, cached)")
    max_lookups: Optional[int] = Field(None, ge=1, le=100000,
                                       description="Network lookups for this run; the rest stay pending for the next")
    wait: bool = Field(False, description="Answer with the report when done instead of running in the background")


def _status() -> Dict[str, Any]:
    job = image_sync.sync_job
    return {"running": job.running, "status": job.status, "report": job.last_report}


@router.get("/images/sync", response_model=ImageSyncStatus, response_model_exclude_unset=True, dependencies=ADMIN, summary="Image sync status and last report")
async def get_image_sync() -> Dict[str, Any]:
    return _status()


@router.post("/images/sync", response_model=ImageSyncStatus, response_model_exclude_unset=True, dependencies=ADMIN, summary="Run the card image sync (dry run by default)",
             responses={202: {"description": "Started in the background"}, 409: {"description": "Already running"}})
async def post_image_sync(body: ImageSyncRequest = ImageSyncRequest()) -> Any:
    options = image_sync.SyncOptions(dry_run=body.dry_run, high_res=body.high_res,
                                     max_downloads=body.max_downloads, yugipedia=body.yugipedia,
                                     konami=body.konami, max_lookups=body.max_lookups)
    job = image_sync.sync_job
    if job.running:
        raise conflict("An image sync is already running; see GET /api/v1/images/sync")
    if body.wait:
        try:
            report = await job.run(options)
        except RuntimeError as exc:
            raise conflict(str(exc)) from None
        return {"running": False, "status": job.status, "report": report}
    try:
        job.start(options)
    except RuntimeError as exc:
        raise conflict(str(exc)) from None
    return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=_status())


@router.post("/images/sync/cancel", response_model=ImageSyncCancelled, response_model_exclude_unset=True, dependencies=ADMIN, summary="Stop a running image sync")
async def cancel_image_sync() -> Dict[str, Any]:
    return {"cancelled": image_sync.sync_job.cancel(), **_status()}


class SetPicturesRequest(BaseModel):
    model_config = {"extra": "forbid"}

    source: Literal["ygoprodeck", "yugipedia"] = Field(..., description=(
        "`ygoprodeck`: the list of sets and the pictures that are missing. `yugipedia`: its pictures in place of the others"))


@router.post("/images/sets", dependencies=ADMIN, response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def load_set_pictures(body: SetPicturesRequest) -> JobOut:
    """Takes minutes; the answer is the job, see `/jobs`. If it runs already, that is the answer."""
    kind = set_pictures.FROM_YGOPRODECK if body.source == "ygoprodeck" else set_pictures.FROM_YUGIPEDIA
    return JobOut(**(await io_bound(jobs.run_now, kind)).public())


class OfflinePictures(BaseModel):
    pictures: int = Field(..., description="Card pictures, small and large, and set pictures that are not here yet")
    not_available: int = Field(..., description="Missing too, but no source had them lately; not asked for again for three weeks")
    has_lists: bool = Field(..., description="False: the list of cards or of sets is not here, so more may be missing")
    bytes: int = Field(..., description="Their size, estimated")
    seconds: int = Field(..., description="How long that takes, estimated")
    free_bytes: int
    needed_bytes: int = Field(..., description="Must be free before it starts: more than the size, so that the disk is never full")


@router.get("/images/offline", dependencies=ADMIN, response_model=OfflinePictures)
async def get_offline_pictures() -> OfflinePictures:
    """What a download of everything would load. Asks nobody and loads nothing."""
    return OfflinePictures(**(await offline_pictures.download.size()))


@router.post("/images/offline", dependencies=ADMIN, response_model=JobOut, status_code=status.HTTP_202_ACCEPTED,
             responses={409: {"description": "Not enough free space, or the image sync is running"}})
async def load_offline_pictures() -> JobOut:
    """Load all card pictures and set pictures that are missing, one at a time. Takes hours; the answer is the job, see
    `/jobs`. If it runs already, that is the answer. Stopped, it goes on with the next call."""
    try:
        return JobOut(**(await offline_pictures.download.start()).public())
    except offline_pictures.NotNow as reason:
        raise conflict(str(reason)) from None


@router.get("/images/{filename}", summary="Download one card image file",
            responses={200: {"content": {"image/jpeg": {}, "image/png": {}}}, 400: {}, 404: {}})
async def get_image(filename: str = Path(..., max_length=40, description="e.g. 89631139.jpg or 89631139_high.jpg")):
    try:
        image_id, high = image_sync.validate_image_filename(filename)
    except ValueError as exc:
        raise bad_request(str(exc)) from None
    folder = os.path.realpath(image_sync.IMAGES_DIR)
    path = os.path.realpath(os.path.join(folder, filename))
    if os.path.dirname(path) != folder or not os.path.isfile(path):
        raise not_found(f"No image file {filename}")
    with open(path, "rb") as handle:
        info = image_sync.image_info(handle.read())
    if info is None:
        raise not_found(f"{filename} is not a valid image file")
    headers = {"Cache-Control": "private, max-age=3600"}
    source = image_sync.attribution_for(image_id, high)
    if source and source.get("source"):
        headers["X-Image-Source"] = str(source["source"])
    return FileResponse(path, media_type=MEDIA_TYPES.get(info[0], "application/octet-stream"),
                        headers=headers, filename=filename)
