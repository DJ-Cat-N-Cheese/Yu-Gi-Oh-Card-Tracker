"""Storage definitions of a collection (``/api/v1/collections/{filename}/storage``).

Storage definitions (binders, boxes, ...) live inside the collection file, so
every change is a locked collection save and recorded in the history as a
``storage`` change. Renaming a storage also renames it on every card entry;
deleting one unassigns (or remaps) its cards.
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from typing import Any, List, Optional

from fastapi import HTTPException, Query, Request, status
from fastapi.responses import FileResponse

from src.api import common
from src.api.common import _io_bound, bad_request, make_router, not_found
from src.api.models import StorageCreateRequest, StorageUpdateRequest, StorageWithCount
from src.api.routes_collections import _locked_apply
from src.api.routes_undo import guarded
from src.core.audit import audit
from src.core.audit_snapshots import collection_snapshot
from src.core.collection_change import SavedChange
from src.core.file_locks import lock_for
from src.core.models import Collection, StorageDefinition
from src.core.persistence import RevisionError
from src.services import collection_operations as ops
from src.services import storage as storage_module
from src.services.collection_editor import CollectionEditor
from src.services.operations import Parts

router = make_router("storage", common.revision_guard)

MAX_IMAGE_BYTES = 10 * 1024 * 1024
IMAGE_TYPES = {  # magic bytes -> extension
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG\r\n\x1a\n": "png",
    b"GIF87a": "gif",
    b"GIF89a": "gif",
}
_SAFE_IMAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")


def storage_image_dir() -> str:
    return storage_module.STORAGE_IMG_DIR


def _check_name(name: str) -> str:
    clean = (name or "").strip()
    if not clean:
        raise bad_request("Storage name must not be empty")
    if "/" in clean or "\\" in clean or "\0" in clean:
        raise bad_request("Storage names cannot contain '/' or '\\'")
    return clean


def _check_image_name(image_path: str) -> str:
    """An image must be a plain file name inside the storage image folder."""
    if not _SAFE_IMAGE_NAME.match(image_path or "") or ".." in image_path:
        raise bad_request("Invalid image file name")
    if not os.path.isfile(os.path.join(storage_image_dir(), image_path)):
        raise bad_request("Image not found; upload it with POST .../image")
    return image_path


def _counts(collection: Collection) -> dict:
    counts: dict = {}
    for card in collection.cards:
        for variant in card.variants:
            for entry in variant.entries:
                if entry.storage_location:
                    counts[entry.storage_location] = counts.get(entry.storage_location, 0) + entry.quantity
    return counts


def _with_count(definition: StorageDefinition, counts: dict) -> StorageWithCount:
    return StorageWithCount(**definition.model_dump(), card_count=counts.get(definition.name, 0))


def _find(collection: Collection, name: str) -> StorageDefinition:
    found = next((s for s in collection.storage_definitions if s.name == name), None)
    if found is None:
        raise ops.OperationError("Storage not found", status=404)
    return found


async def _result(filename: str, name: str) -> StorageWithCount:
    collection = await common.load_collection(filename)
    try:
        return _with_count(_find(collection, name), _counts(collection))
    except ops.OperationError as exc:
        raise not_found(str(exc)) from exc


@router.get("/collections/{filename}/storage", response_model=List[StorageWithCount])
async def list_storage(filename: str) -> List[StorageWithCount]:
    collection = await common.load_collection(filename)
    counts = _counts(collection)
    return [_with_count(s, counts) for s in collection.storage_definitions]


@router.get("/collections/{filename}/storage/{name}", response_model=StorageWithCount)
async def get_storage(filename: str, name: str) -> StorageWithCount:
    return await _result(filename, name)


@router.post("/collections/{filename}/storage", **common.changes_collection(StorageWithCount),
             status_code=status.HTTP_201_CREATED)
async def create_storage(filename: str, request: StorageCreateRequest) -> Any:
    name = _check_name(request.name)
    binder = request.layout_type == "binder"

    def mutate(collection: Collection) -> ops.OperationResult:
        if any(s.name == name for s in collection.storage_definitions):
            raise ops.OperationError("A storage with that name already exists", status=409)
        added = storage_module.storage_service.add_storage(
            collection, name, request.type, request.description, None, request.set_code,
            layout_type=request.layout_type, pages=request.pages if binder else None,
            rows=request.rows if binder else None, cols=request.cols if binder else None,
            dividers=request.dividers if request.layout_type == "box" else [],
        )
        return ops.OperationResult(changed=added)

    await _io_bound(_locked_apply, filename, mutate)
    return common.saved_summary() or await _result(filename, name)


@router.patch("/collections/{filename}/storage/{name}", **common.changes_collection(StorageWithCount))
async def update_storage(filename: str, name: str, request: StorageUpdateRequest) -> Any:
    """Change fields; a new ``name`` also moves every card entry stored here."""
    fields = request.model_fields_set
    if not fields:
        raise bad_request("No changes given")
    new_name = _check_name(request.name) if "name" in fields and request.name is not None else name
    image_path = request.image_path
    if "image_path" in fields and image_path is not None:
        image_path = _check_image_name(image_path)

    def mutate(collection: Collection) -> ops.OperationResult:
        current = _find(collection, name)
        if new_name != name and any(s.name == new_name for s in collection.storage_definitions):
            raise ops.OperationError("A storage with that name already exists", status=409)
        layout = request.layout_type if "layout_type" in fields and request.layout_type else None
        before = current.model_dump()
        storage_module.storage_service.update_storage(
            collection, name, new_name,
            request.type if "type" in fields and request.type else current.type,
            request.description if "description" in fields and request.description is not None else current.description,
            image_path if "image_path" in fields else current.image_path,
            request.set_code if "set_code" in fields else current.set_code,
            layout_type=layout,
            pages=request.pages if "pages" in fields else (current.pages if layout else None),
            rows=request.rows if "rows" in fields else (current.rows if layout else None),
            cols=request.cols if "cols" in fields else (current.cols if layout else None),
            dividers=request.dividers if "dividers" in fields else (current.dividers if layout else None),
        )
        moved = CollectionEditor.rename_storage_location(collection, name, new_name) if new_name != name else False
        return ops.OperationResult(changed=moved or _find(collection, new_name).model_dump() != before)

    old_image = (await _result(filename, name)).image_path if "image_path" in fields else None
    await _io_bound(_locked_apply, filename, mutate)
    if "image_path" in fields and old_image != image_path:
        await _io_bound(_remove_unused_image, old_image)
    return common.saved_summary() or await _result(filename, new_name)


@router.delete("/collections/{filename}/storage/{name}", **common.changes_collection(List[StorageWithCount]))
async def delete_storage(
    filename: str,
    name: str,
    remap_to: Optional[str] = Query(None, description="Move its cards to this storage instead of unassigning them"),
) -> Any:
    """Remove a storage definition; its cards become unassigned (or move to ``remap_to``). ``POST /undo`` with the id in
    the header ``X-OpenYuGi-Undo-Id`` brings all of it back: the storage with its details, and its cards at their positions."""
    await common.load_collection(filename)  # a missing or unreadable file answers as everywhere
    await guarded(_delete_storage, common.safe_collection_filename(filename), name, remap_to)
    return common.saved_summary() or await list_storage(filename)


def _delete_storage(filename: str, name: str, remap_to: Optional[str]) -> None:
    pm = common.persistence_manager()
    was: List[Any] = []

    def prepare(collection: Collection) -> Parts:
        try:
            pm.check_revision(filename, common.expected_revision())
            _find(collection, name)
            was[:] = [collection_snapshot(collection), pm.collection_revision(filename)]
            storage_module.storage_service.delete_storage(collection, name, remap_to=remap_to)
        except RevisionError as exc:
            raise common.revision_changed(exc) from exc
        except ops.OperationError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        except ValueError as exc:
            raise bad_request(str(exc)) from exc
        was.append(collection_snapshot(collection))
        return Parts({"storage": name}, f"Deleted storage {name}")

    with audit.batch("delete storage") as correlation:
        done = common.operations_service().run("delete storage", prepare, collection=filename, uses_ledger=False)
    before, revision, after = was
    common.note_saved(filename, SavedChange(before, after, revision, pm.collection_revision(filename), correlation))
    common.note_undo(filename, done.operation_id)


def _sniff(data: bytes) -> Optional[str]:
    for magic, ext in IMAGE_TYPES.items():
        if data.startswith(magic):
            return ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _write_image(data: bytes, ext: str, storage_name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", storage_name).strip("-")[:40] or "storage"
    image_name = f"{slug}-{uuid.uuid4().hex[:12]}.{ext}"
    directory = storage_image_dir()
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, image_name)
    with lock_for(path):
        tmp = path + ".part"
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    return image_name


MAX_UPLOAD_BODY = MAX_IMAGE_BYTES + 64 * 1024  # image plus multipart headers
_GENERATED_IMAGE = re.compile(r"^[A-Za-z0-9_-]+-[0-9a-f]{12}\.(jpg|png|gif|webp)$")


def _too_large() -> HTTPException:
    return HTTPException(status_code=413, detail="Image is larger than 10 MB")


async def _read_limited(request: Request) -> bytes:
    """Read the body while counting: stop at the limit instead of spooling it all."""
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_UPLOAD_BODY:
        raise _too_large()
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_UPLOAD_BODY:
            raise _too_large()
    return bytes(body)


async def _image_bytes(request: Request) -> bytes:
    body = await _read_limited(request)
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith("multipart/form-data"):
        return body  # raw image body (Content-Type: image/png, ...)
    sent = False

    async def replay() -> dict:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    form = await Request(request.scope, replay).form()
    upload = form.get("file")
    if upload is None or isinstance(upload, str):
        raise bad_request("Send the image as the multipart field 'file' or as the raw request body")
    return await upload.read()


def _remove_unused_image(image_name: Optional[str]) -> None:
    """Delete a replaced, server-generated image unless another storage still uses it."""
    if not image_name or not _GENERATED_IMAGE.match(image_name):
        return
    pm = common.persistence_manager()
    for collection_file in pm.list_collections():
        try:
            collection = pm.load_collection(collection_file)
        except Exception:
            return  # unsure: keep the file
        if any(s.image_path == image_name for s in collection.storage_definitions):
            return
    path = os.path.join(storage_image_dir(), image_name)
    with lock_for(path):
        if os.path.isfile(path):
            os.remove(path)
            audit.record("storage_image", image_name, "delete", before={"file": image_name}, after=None,
                         summary=f"Removed replaced storage image {image_name}")


@router.post(
    "/collections/{filename}/storage/{name}/image", **common.changes_collection(StorageWithCount),
    openapi_extra={"requestBody": {"required": True, "content": {
        "multipart/form-data": {"schema": {"type": "object", "properties": {"file": {"type": "string", "format": "binary"}}}},
        "image/*": {"schema": {"type": "string", "format": "binary"}},
    }}},
)
async def upload_storage_image(filename: str, name: str, request: Request) -> Any:
    """Upload a JPEG, PNG, GIF or WebP image (max 10 MB) and set it as the storage's image.

    Send it as the multipart field ``file`` or as the raw body. The size limit is
    enforced while reading. The file gets a generated name (the client's file
    name is never used as a path); the image it replaces is deleted.
    """
    common.safe_collection_filename(filename)
    await _result(filename, name)  # 404 before reading anything
    data = await _image_bytes(request)
    if len(data) > MAX_IMAGE_BYTES:
        raise _too_large()
    ext = _sniff(data)
    if ext is None:
        raise bad_request("Not a JPEG, PNG, GIF or WebP image")
    image_name = await _io_bound(_write_image, data, ext, name)
    previous: List[Optional[str]] = [None]

    def mutate(collection: Collection) -> ops.OperationResult:
        current = _find(collection, name)
        previous[0] = current.image_path
        current.image_path = image_name
        return ops.OperationResult(changed=True)

    try:
        await _io_bound(_locked_apply, filename, mutate)
    except Exception:
        os.remove(os.path.join(storage_image_dir(), image_name))
        raise
    audit.record("storage_image", f"{common.safe_collection_filename(filename)}/{name}", "create", before=None,
                 after={"file": image_name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()},
                 summary=f"Uploaded image {image_name} for storage {name}")
    if previous[0] != image_name:
        await _io_bound(_remove_unused_image, previous[0])
    return common.saved_summary() or await _result(filename, name)


@router.get("/collections/{filename}/storage/{name}/image", response_class=FileResponse)
async def get_storage_image(filename: str, name: str) -> FileResponse:
    storage = await _result(filename, name)
    if not storage.image_path or not _SAFE_IMAGE_NAME.match(storage.image_path) or ".." in storage.image_path:
        raise not_found("Storage has no image")
    path = os.path.join(storage_image_dir(), storage.image_path)
    real_dir = os.path.realpath(storage_image_dir())
    if not os.path.realpath(path).startswith(real_dir + os.sep) or not os.path.isfile(path):
        raise not_found("Storage has no image")
    return FileResponse(path)


