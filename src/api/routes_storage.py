"""Storage definitions of a collection (``/api/v1/collections/{filename}/storage``).

Storage definitions (binders, boxes, ...) live inside the collection file, so
every change is a locked collection save and recorded in the history as a
``storage`` change. Renaming a storage also renames it on every card entry;
deleting one unassigns (or remaps) its cards.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from fastapi import HTTPException, Query, Request, status
from fastapi.responses import FileResponse

from src.api import common, uploads
from src.api.common import _io_bound, bad_request, make_router, not_found
from src.api.models import StorageCreateRequest, StorageUpdateRequest, StorageWithCount
from src.api.routes_collections import _locked_apply, check_storage_name, make_storage
from src.api.routes_undo import guarded
from src.core.audit import audit
from src.core.audit_snapshots import collection_snapshot
from src.core.collection_change import SavedChange
from src.core.file_locks import lock_for
from src.core.models import Collection, StorageDefinition
from src.core.persistence import RevisionError
from src.services import collection_operations as ops
from src.services import scanning
from src.services import storage as storage_module
from src.services.collection_editor import CollectionEditor
from src.services.operations import Parts
from src.services.sealed import products
from src.services.undo_service import record_change

router = make_router("storage", common.revision_guard)

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000  # as for card pictures
KEPT_SECONDS = 30 * 86400
IMAGE_TYPES = {  # magic bytes -> extension
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG\r\n\x1a\n": "png",
    b"GIF87a": "gif",
    b"GIF89a": "gif",
}
IMAGE_BODY = {"requestBody": {"required": True, "content": {
    "multipart/form-data": {"schema": {"type": "object", "properties": {"file": {"type": "string", "format": "binary"}}}},
    "image/*": {"schema": {"type": "string", "format": "binary"}},
}}}
_SAFE_IMAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")


def storage_image_dir() -> str:
    return storage_module.STORAGE_IMG_DIR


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


def _cards_in(collection: Collection, name: str) -> Set[int]:
    return {card.card_id for card in collection.cards for variant in card.variants for entry in variant.entries
            if entry.storage_location == name}


@router.post("/collections/{filename}/storage", **common.changes_collection(StorageWithCount),
             status_code=status.HTTP_201_CREATED)
async def create_storage(filename: str, request: StorageCreateRequest) -> Any:
    await _io_bound(_locked_apply, filename, lambda collection: ops.OperationResult(changed=make_storage(collection, request)),
                    f"New storage {request.name.strip()}")
    return common.saved_summary() or await _result(filename, request.name.strip())


@router.patch("/collections/{filename}/storage/{name:path}", **common.changes_collection(StorageWithCount))
async def update_storage(filename: str, name: str, request: StorageUpdateRequest) -> Any:
    """Change fields; a new ``name`` also moves every card entry stored here."""
    fields = request.model_fields_set
    if not fields:
        raise bad_request("No changes given")
    new_name = check_storage_name(request.name) if "name" in fields and request.name is not None else name
    renamed = {old: (new or "").strip() or None for old, new in request.renamed_dividers.items()}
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

        def carry_cards() -> None:
            CollectionEditor.rename_sections(collection, name, renamed)
            CollectionEditor.rename_storage_location(collection, name, new_name)

        _, records = record_change(collection, _cards_in(collection, name), carry_cards)
        return ops.OperationResult(changed=bool(records) or _find(collection, new_name).model_dump() != before, records=records)

    old_image = (await _result(filename, name)).image_path if "image_path" in fields else None
    await _io_bound(_locked_apply, filename, mutate, f"Edit storage {name}")
    if "image_path" in fields and old_image != image_path:
        await _io_bound(_put_aside, old_image)
    return common.saved_summary() or await _result(filename, new_name)


@router.delete("/collections/{filename}/storage/{name:path}", **common.changes_collection(List[StorageWithCount]))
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
            follow, undo_follow = scanning.storage_deleted(filename, name, remap_to)
            storage_module.storage_service.delete_storage(collection, name, remap_to=remap_to)
        except RevisionError as exc:
            raise common.revision_changed(exc) from exc
        except ops.OperationError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        except ValueError as exc:
            raise bad_request(str(exc)) from exc
        was.append(collection_snapshot(collection))
        return Parts({"storage": name}, f"Deleted storage {name}", follow=follow, undo_follow=undo_follow)

    with audit.batch("delete storage") as correlation:
        done = common.operations_service().run("delete storage", prepare, collection=filename, uses_ledger=False,
                                                 locks=[lambda: scanning.scan_session.lock])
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


_WITH_LENGTH = {bytes([kind]) for kind in (0xC4, 0xDB, 0xDD, 0xFE, *range(0xE0, 0xF0))}  # what may stand before a JPEG's picture


def _in_one_pass(data: bytes) -> bool:
    """Whether this is a JPEG with all its colours in one pass, as cameras save it. Only such a one can be read smaller."""
    at, colours = 2, 0
    while data[:2] == b"\xff\xd8" and data[at:at + 1] == b"\xff":
        kind = data[at + 1:at + 2]
        if kind == b"\xff":  # only fills up
            at += 1
            continue
        if kind in (b"\xc0", b"\xc1"):
            colours = int.from_bytes(data[at + 9:at + 10], "big")
        elif kind == b"\xda":
            return 0 < colours == int.from_bytes(data[at + 4:at + 5], "big")
        elif kind not in _WITH_LENGTH:
            return False
        at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    return False


def _problem_of(data: bytes) -> Optional[str]:
    """Why the picture cannot be shown to its end. Some phones put several pictures into a JPEG; the first counts."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "GIF", "WEBP"]) as picture:
            smaller = _in_one_pass(data)
            if picture.width * picture.height > MAX_PIXELS and not smaller:  # the size in the header
                return "The picture has too many pixels. Please send a smaller one"
            if smaller:
                picture.draft("L", (1, 1))  # in an eighth of its size, so a large photo of a phone fits
            picture.load()
        return None
    except Exception:  # Pillow has many ways to say no
        return "The picture is damaged or not complete"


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


MAX_UPLOAD_BODY = MAX_IMAGE_BYTES + uploads.FORM_HEADERS
_TOO_LARGE = "Image is larger than 10 MB"
_GENERATED_IMAGE = re.compile(r"^[A-Za-z0-9_-]+-[0-9a-f]{12}\.(jpg|png|gif|webp)$")


def _too_large() -> HTTPException:
    return HTTPException(status_code=413, detail=_TOO_LARGE)


async def _read_limited(request: Request) -> bytes:
    return await uploads.read_limited(request, MAX_UPLOAD_BODY, _TOO_LARGE)


async def _image_bytes(request: Request) -> bytes:
    body = await _read_limited(request)
    if not uploads.is_form(request):
        return body  # raw image body (Content-Type: image/png, ...)
    upload = (await uploads.parse_form(request, body)).get("file")
    if upload is None or isinstance(upload, str):
        raise bad_request("Send the image as the multipart field 'file' or as the raw request body")
    return await upload.read()


async def sent_image(request: Request) -> Tuple[bytes, str]:
    """The picture in a request, and the ending that fits it."""
    data = await _image_bytes(request)
    if len(data) > MAX_IMAGE_BYTES:
        raise _too_large()
    ext = _sniff(data)
    if ext is None:
        raise bad_request("Not a JPEG, PNG, GIF or WebP image")
    problem = await _io_bound(_problem_of, data)
    if problem:
        raise bad_request(problem)
    return data, ext


def _put_aside(image_name: Optional[str]) -> None:
    """A replaced image stays for undo. Server-generated ones that no storage has used for 30 days are deleted,
    unless they are or were the picture of a sealed product."""
    folder = storage_image_dir()
    if image_name and _GENERATED_IMAGE.match(image_name) and os.path.isfile(os.path.join(folder, image_name)):
        os.utime(os.path.join(folder, image_name))
    now = time.time()
    old = [name for name in os.listdir(folder) if _GENERATED_IMAGE.match(name)
           and now - os.path.getmtime(os.path.join(folder, name)) > KEPT_SECONDS]
    if not old:
        return
    pm = common.persistence_manager()
    used = set()
    for collection_file in pm.list_collections():
        try:
            used |= {one.image_path for one in pm.load_collection(collection_file).storage_definitions}
        except Exception:
            return  # unsure: keep the files
    try:
        used |= products.product_service.pictures()
    except Exception:
        return
    for name in set(old) - used:
        path = os.path.join(folder, name)
        with lock_for(path):
            if os.path.isfile(path):
                os.remove(path)
                audit.record("storage_image", name, "delete", before={"file": name}, after=None,
                             summary=f"Removed replaced storage image {name}")


@router.post(
    "/collections/{filename}/storage/{name:path}/image", **common.changes_collection(StorageWithCount),
    openapi_extra=IMAGE_BODY,
)
async def upload_storage_image(filename: str, name: str, request: Request) -> Any:
    """Upload a JPEG, PNG, GIF or WebP image (max 10 MB) and set it as the storage's image.

    Send it as the multipart field ``file`` or as the raw body. The size limit is
    enforced while reading. The file gets a generated name (the client's file
    name is never used as a path); the image it replaces is deleted.
    """
    common.safe_collection_filename(filename)
    await _result(filename, name)  # 404 before reading anything
    data, ext = await sent_image(request)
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
        await _io_bound(_put_aside, previous[0])
    return common.saved_summary() or await _result(filename, name)


@router.get("/collections/{filename}/storage/{name:path}/image", response_model=StorageWithCount,
            responses={200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}})
async def get_storage_image(filename: str, name: str) -> Union[FileResponse, StorageWithCount]:
    """The picture wins if the storage exists. Otherwise an older name ending in /image returns the storage as JSON."""
    collection = await common.load_collection(filename)
    try:
        storage = _find(collection, name)
    except ops.OperationError as exc:
        legacy = next((s for s in collection.storage_definitions if s.name == f"{name}/image"), None)
        if legacy is None:
            raise not_found(str(exc)) from exc
        return _with_count(legacy, _counts(collection))
    if not storage.image_path or not _SAFE_IMAGE_NAME.match(storage.image_path) or ".." in storage.image_path:
        raise not_found("Storage has no image")
    path = os.path.join(storage_image_dir(), storage.image_path)
    real_dir = os.path.realpath(storage_image_dir())
    if not os.path.realpath(path).startswith(real_dir + os.sep) or not os.path.isfile(path):
        raise not_found("Storage has no image")
    return FileResponse(path)


# After the picture, because this address takes any name, also an older one with a slash.
@router.get("/collections/{filename}/storage/{name:path}", response_model=StorageWithCount)
async def get_storage(filename: str, name: str) -> StorageWithCount:
    return await _result(filename, name)
