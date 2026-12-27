"""Backup export/restore and legacy history import (``/api/v1``, admin only, #572)."""

from __future__ import annotations

import os
import tempfile
from dataclasses import asdict
from typing import Any, Dict, List, Literal, Optional, Union

from fastapi import HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from src.api.common import ADMIN, make_router
from src.api.errors import ApiError
from src.api.routes_jobs import JobOut
from src.core import waiting_restore
from src.core.actor_context import get_current_actor
from src.core.audit import audit
from src.services import automatic_backup, backup_service
from src.services.async_utils import io_bound
from src.services.jobs import jobs
from src.services.legacy_history import convert_legacy_history
from src.web.data_guard import data_guard

router = make_router("backup")


class AutomaticBackup(BaseModel):
    """The backup from before the last update of the app (``src/services/automatic_backup.py``)."""

    file: Optional[str] = Field(None, description="In the folder `backups` of the data folder. Null: none was needed yet")
    created_at: Optional[str] = None
    bytes: Optional[int] = None
    after_update: bool = Field(False, description="The first try failed, so it was made after the new version had started")
    problem: Optional[str] = Field(None, description="Why there is none of this update")


@router.get("/backup/automatic", dependencies=ADMIN, response_model=AutomaticBackup)
async def get_automatic_backup() -> AutomaticBackup:
    def read() -> AutomaticBackup:
        return AutomaticBackup(**{"after_update": False, **automatic_backup.status(), "problem": automatic_backup.problem()})

    return await io_bound(read)


@router.post("/backup/automatic", dependencies=ADMIN, response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def make_automatic_backup() -> JobOut:
    """Make one now, for example after the one before the update failed. It never takes the place of the last one from
    before an update. The answer is the job; see `/jobs`."""
    return JobOut(**(await io_bound(jobs.run_now, "backup")).public())



DATA_DIR = "data"
MAX_UPLOAD_BYTES = 64 * 1024 ** 3


class LegacyTotals(BaseModel):
    """Lines of the old change logs."""

    model_config = ConfigDict(extra="allow")
    files: int
    lines: int
    converted: int
    already_present: int
    superseded: int = Field(description="The history had them already, recorded by itself")
    blank: int
    invalid: int = Field(description="Not readable")


class LegacyImport(BaseModel):
    model_config = ConfigDict(extra="allow")
    dry_run: bool
    ok: bool = Field(description="Every line is accounted for")
    totals: LegacyTotals


class LeftOutFile(BaseModel):
    path: str
    reason: str


class BackupCheck(BaseModel):
    """What stands in the way of a backup, before it is made."""

    problems: List[str] = Field(description="While there is one, `/backup/export` is refused")
    photos: int = Field(0, description="Photos of scanned cards that wait for a look; they are in it unless you leave them out. They can show the surroundings")
    photo_bytes: int = 0
    left_out: List[LeftOutFile] = Field(description="Files whose names a restore would refuse, so they are not in it")


class RestorePlan(BaseModel):
    """What a restore would do. The counts by folder count files."""

    mode: Literal["replace", "merge"]
    format_version: int
    bundle_app_version: Optional[str] = None
    bundle_created_at: Optional[str] = None
    include_images: bool = True
    bundle_counts: Dict[str, int]
    current_counts: Dict[str, int]
    files: int
    bytes: int
    added: Dict[str, int]
    unchanged: int
    changed: Dict[str, int] = Field({}, description="`replace`: by folder")
    removed: Dict[str, int] = Field({}, description="`replace`: by folder")
    conflicts: List[str] = Field([], description="`merge`: these differ and stay as they are here")


class CheckedBackup(RestorePlan):
    dry_run: Literal[True]


class WaitingRestore(BaseModel):
    """The backup is checked and is restored while OpenYuGi starts again. Until then every request is refused."""

    dry_run: Literal[False]
    id: str = Field(description="`GET /backup/restored` has the result under this id")
    mode: Literal["replace", "merge"]
    restarts: bool = Field(description="False: OpenYuGi cannot start itself again here; somebody has to do it")
    plan: RestorePlan


class RestoreResult(BaseModel):
    id: str
    at: str
    mode: Literal["replace", "merge", "back"] = Field(description="`back`: went back to the data from before a restore")
    ok: bool = Field(description="Every file of the backup is there with its size")
    error: Optional[str] = Field(None, description="Why it was not restored, or not completely")
    files: Optional[int] = Field(None, description="Restored files. Null: nothing was changed")
    mismatched: List[str] = []
    kept_in: Optional[str] = Field(None, description="The folder with the data from before, seen from the folder in which `data` is")
    can_go_back: bool = Field(False, description="`POST /backup/go-back` can use this folder")


class LastRestore(BaseModel):
    last: Optional[RestoreResult] = None


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def export_to_temp(include_images: bool, data_dir: str | None = None,
                   allow_pending_migration: bool = False, include_photos: bool = True) -> tuple[str, Dict[str, Any]]:
    """Write a bundle to a temporary file (outside ``data/``) and record the export."""
    fd, path = tempfile.mkstemp(prefix="openyugi-backup-", suffix=".zip")
    os.close(fd)
    try:
        manifest = backup_service.export_bundle(path, data_dir or DATA_DIR, include_images=include_images,
                                                allow_pending_migration=allow_pending_migration, include_photos=include_photos)
    except BaseException:
        _remove(path)
        raise
    audit.record("backup", "export", "export", after=manifest["counts"],
                 summary=f"Exported a backup ({manifest['counts']['files']} files, "
                         f"{'with' if include_images else 'without'} card images"
                         + (f", {len(manifest['left_out'])} left out because of their names)" if manifest["left_out"] else ")"),
                 metadata={"format_version": manifest["format_version"], "bytes": manifest["total_bytes"],
                           "overlay_migration": manifest.get("overlay_migration"), "left_out": manifest["left_out"][:50]})
    return path, manifest


@router.get("/backup/check", dependencies=ADMIN, response_model=BackupCheck)
async def check_backup(images: bool = Query(True, description="With the card image cache")) -> BackupCheck:
    """Whether a backup can be made, and what it would leave out. Makes none."""
    def read() -> BackupCheck:
        photos = backup_service.open_photos(DATA_DIR)
        return BackupCheck(photos=len(photos), photo_bytes=sum(os.path.getsize(path) for path in photos if os.path.exists(path)),
                           problems=backup_service.overlay_migration_problems(DATA_DIR),
                           left_out=[LeftOutFile(**one) for one in backup_service.left_out_files(DATA_DIR, images)])

    return await io_bound(read)


@router.get("/backup/export", dependencies=ADMIN, response_class=FileResponse,
            responses={200: {"content": {"application/zip": {}}}})
async def export_backup(images: bool = Query(True, description="Include the card image cache (large)"),
                        photos: bool = Query(True, description="Include the photos of scanned cards that wait for a look"),
                        allow_pending_migration: bool = Query(
                            False, description="Export even though the catalog overlay migration is not done; "
                                               "the instance the bundle is restored on runs it")):
    """Download a backup bundle of the whole instance (streamed from a temporary file). Multi-user: it holds every
    account's data, so it is for administrators and is written to the history.

    Refused with 409 while the catalog overlay migration is not ``done`` for every
    language (run ``POST /api/v1/db/overlay/migration`` first), unless
    ``allow_pending_migration=true``: the manifest's ``overlay_migration`` then lists each
    language's status and the restored instance migrates with the same result."""
    try:
        path, manifest = await io_bound(export_to_temp, images, None, allow_pending_migration, photos)
    except backup_service.BackupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    name = f"openyugi-backup-{manifest['created_at'][:19].replace(':', '').replace('-', '')}.zip"
    await io_bound(_record_export, manifest, images, photos)
    return FileResponse(path, media_type="application/zip", filename=name, background=BackgroundTask(_remove, path))


def _record_export(manifest: Dict[str, Any], images: bool, photos: bool) -> None:
    from src.core.audit import audit

    audit.record("account_backup", "server", "export_server", before=None,
                 after={"created_at": manifest.get("created_at"), "images": images, "photos": photos},
                 summary="Administrator: backup of the whole server (every account's data)")


async def _receive_upload(request: Request) -> str:
    fd, path = tempfile.mkstemp(prefix="openyugi-restore-", suffix=".zip")
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Bundle too large")
                await io_bound(out.write, chunk)
    except BaseException:
        _remove(path)
        raise
    if size == 0:
        _remove(path)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Send the bundle as the request body (Content-Type: application/zip)")
    return path


@router.post("/backup/restore", dependencies=ADMIN, response_model=Union[CheckedBackup, WaitingRestore], response_model_exclude_unset=True,
             openapi_extra={"requestBody": {"required": True, "content": {"application/zip": {
                 "schema": {"type": "string", "format": "binary"}}}}})
async def restore_backup(request: Request, response: Response,
                         mode: str = Query("replace", pattern="^(replace|merge)$"),
                         dry_run: bool = Query(True, description="Only verify and report (default)"),
                         legacy: bool = Query(True, description="Convert legacy changelogs after restoring")
                         ) -> Any:
    """Verify a bundle (request body) and, unless ``dry_run``, restore it.

    A tampered or incomplete bundle is rejected with 422 before anything changes. Otherwise the answer is 202: OpenYuGi
    finishes the changes that are being made, starts again by itself and restores the backup before it reads any data.
    Then ``GET /backup/restored`` has the result. ``replace`` keeps the previous data as ``data.pre-restore-<time>/``."""
    path = await _receive_upload(request)
    try:
        plan = await io_bound(backup_service.plan_restore, path, DATA_DIR, mode)
        if dry_run:
            return {"dry_run": True, **plan}
        restore = await _wait_for_restart(path, mode, legacy)
        response.status_code = status.HTTP_202_ACCEPTED
        return {"dry_run": False, "id": restore, "mode": mode, "restarts": data_guard.close(), "plan": plan}
    except backup_service.BackupError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    finally:
        _remove(path)


@router.get("/backup/restored", dependencies=ADMIN, response_model=LastRestore)
async def last_restore() -> LastRestore:
    """How the last restore through the web app or this API ended."""
    def read() -> LastRestore:
        last = waiting_restore.result(DATA_DIR)
        return LastRestore(last=last and RestoreResult(**{**last, "can_go_back": backup_service.kept_folder(DATA_DIR, last.get("kept_in")) is not None}))

    return await io_bound(read)


class KeptData(BaseModel):
    """The data from before a restore, in a folder beside the data (or in it, if that is a volume of its own)."""

    folder: str = Field(description="As in `kept_in` of `GET /backup/restored`")
    at: str = Field(description="When it was replaced")
    bytes: int


class KeptFolders(BaseModel):
    folders: List[KeptData] = Field(description="The newest first. OpenYuGi never deletes one by itself")


@router.get("/backup/kept", dependencies=ADMIN, response_model=KeptFolders)
async def list_kept_data() -> KeptFolders:
    """The data from before each restore that is still there, and how much space it takes."""
    return KeptFolders(folders=[KeptData(**one) for one in await io_bound(backup_service.kept_folders, DATA_DIR)])


GONE = "This data from before is not there any more"


@router.delete("/backup/kept", dependencies=ADMIN, response_model=KeptFolders)
async def delete_kept_data(folder: str = Query(description="From `GET /backup/kept`")) -> KeptFolders:
    """Delete the data from before one restore for good. The answer is what is left."""
    if data_guard.closed:
        raise ApiError(503, "Another backup is being restored", "restarting")
    try:
        await io_bound(backup_service.delete_kept, DATA_DIR, folder)
    except LookupError as exc:
        raise ApiError(404, GONE, "gone") from exc
    except waiting_restore.Busy as exc:
        raise ApiError(503, str(exc), "restarting") from exc
    audit.record("backup", folder, "delete", summary=f"Deleted the data from before a restore ({folder})")
    return await list_kept_data()


class GoBack(BaseModel):
    folder: str = Field(description="From `GET /backup/kept`, or `kept_in` of the last restore")


class WaitingGoBack(BaseModel):
    """OpenYuGi starts again and goes back to the data from before."""

    id: str = Field(description="`GET /backup/restored` has the result under this id")
    restarts: bool = Field(description="False: OpenYuGi cannot start itself again here; somebody has to do it")


@router.post("/backup/go-back", dependencies=ADMIN, response_model=WaitingGoBack, status_code=status.HTTP_202_ACCEPTED)
async def go_back(body: GoBack) -> WaitingGoBack:
    """Uses the data from before a restore again, in the same way as a restore: OpenYuGi starts again by itself.
    The data of now is kept in a folder in its turn, so this can be taken back as well."""
    if await io_bound(backup_service.kept_folder, DATA_DIR, body.folder) is None:
        raise ApiError(409, GONE, "gone")
    restore = await _wait_for_restart(body.folder, "back", False)
    return WaitingGoBack(id=restore, restarts=data_guard.close())


async def _wait_for_restart(what: str, mode: str, legacy: bool) -> str:
    if data_guard.closed:
        raise ApiError(503, "Another backup is being restored", "restarting")
    try:
        return await io_bound(waiting_restore.put, what, DATA_DIR, mode, legacy, asdict(get_current_actor()))
    except waiting_restore.Busy as exc:
        raise ApiError(503, str(exc), "restarting") from exc


@router.post("/history/legacy-import", dependencies=ADMIN, response_model=LegacyImport)
async def import_legacy_history(dry_run: bool = Query(False)) -> Any:
    """Convert legacy changelogs (``data/changelogs``) into history entries. Idempotent;
    the report accounts for every line and the original files stay unchanged."""
    return await io_bound(convert_legacy_history, DATA_DIR, None, dry_run)
