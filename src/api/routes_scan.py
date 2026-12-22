"""Photo scan API (#575): identify a card from one photo, then add the chosen printing.

``POST /scan`` (write scope) takes a JPEG, PNG or WebP photo (multipart field
``file``, raw body, or JSON ``{"image_base64": ...}``; at most 10 MB, read
with a running limit) and returns ranked candidates with confidence and the
evidence behind each. The photo is never stored. ``POST /scan/{scan_id}/commit``
adds one of those candidates to a collection; it is audited with source
``scan`` (channel ``api``) and the caller as actor. ``GET /scan/status`` says
whether cards can be recognised on this computer.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, ValidationError, field_validator

from src.api import common, routes_collections, routes_scan_session
from src.api.common import _io_bound, bad_request, make_router, not_found
from src.api.models import CardAddRequest, Condition, MutationResponse, check_language
from src.api.routes_storage import MAX_IMAGE_BYTES, _read_limited, _sniff, _too_large
from src.core.audit import audit
from src.services import scan_api

router = make_router("scan")
router.include_router(routes_scan_session.router)  # first: /scan/session/commit is not a scan called "session"
SCAN_TIMEOUT_SECONDS = 120.0


class ScanCommitRequest(BaseModel):
    collection: str = Field(..., description="Collection file, e.g. main.json")
    rank: int = Field(1, ge=1, description="Which candidate of the scan to add (1 = best)")
    quantity: int = Field(1, gt=0, le=1000)
    condition: Condition = "Near Mint"
    language: Optional[str] = Field(None, description="Defaults to the language read on the photo; needed when that was not clear")
    first_edition: Optional[bool] = Field(None, description="Defaults to the edition read on the photo; needed when that was not clear")
    storage_location: Optional[str] = None

    @field_validator("language")
    @classmethod
    def _language(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else check_language(value)


class ScanCommitResponse(MutationResponse):
    already_committed: bool = Field(False, description="True when this scan was committed before: nothing changed")


def _invalid(error: ValidationError) -> HTTPException:
    """422 naming each failing field, instead of a 500 from deeper validation."""
    problems = [f"{'.'.join(str(p) for p in e.get('loc', ())) or 'value'}: {e.get('msg')}" for e in error.errors()]
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="; ".join(problems))


async def _photo_bytes(request: Request) -> bytes:
    body = await _read_limited(request)
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        try:
            payload = json.loads(body or b"{}")
            raw = payload["image_base64"]
            if "," in raw[:100] and raw.startswith("data:"):
                raw = raw.split(",", 1)[1]
            data = base64.b64decode(raw, validate=True)
        except (ValueError, KeyError, TypeError, binascii.Error):
            raise bad_request("Send JSON as {\"image_base64\": \"<base64 image>\"}") from None
    elif content_type.startswith("multipart/form-data"):
        sent = False

        async def replay() -> dict:
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        form = await Request(request.scope, replay).form()
        try:
            upload = form.get("file")
            if upload is None or isinstance(upload, str):
                raise bad_request("Send the photo as the multipart field 'file', the raw body, or JSON image_base64")
            data = await upload.read()
        finally:
            await form.close()  # Starlette may spool a large part to an anonymous temp file
    else:
        data = body
    if len(data) > MAX_IMAGE_BYTES:
        raise _too_large()
    if not data:
        raise bad_request("No image received")
    if _sniff(data) not in ("jpg", "png", "webp"):
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Send a JPEG, PNG or WebP photo")
    return data


@router.get("/scan/status")
async def scan_status() -> Dict[str, Any]:
    """Whether photo scanning is available on this install, and why not."""
    return scan_api.status()


@router.post(
    "/scan",
    openapi_extra={"requestBody": {"required": True, "content": {
        "multipart/form-data": {"schema": {"type": "object", "properties": {"file": {"type": "string", "format": "binary"}}}},
        "image/*": {"schema": {"type": "string", "format": "binary"}},
        "application/json": {"schema": {"type": "object", "properties": {"image_base64": {"type": "string"}}}},
    }}},
)
async def scan_photo(request: Request, rotation: int = Query(0, description="Rotate the photo first: 0, 90, 180 or 270"),
                     max_candidates: int = Query(5, ge=1, le=20)) -> Dict[str, Any]:
    """Identify the card on one photo. Returns ranked candidates; nothing is added.

    Check ``best``, ``auto_accept`` and ``review_reason``, confirm the printing
    with the user when unsure, then call ``POST /scan/{scan_id}/commit``. The
    photo is not stored; the candidates are kept in memory for 30 minutes.
    503 when cards cannot be recognised here, or not at the moment.
    """
    if rotation not in (0, 90, 180, 270):
        raise bad_request("rotation must be 0, 90, 180 or 270")
    state = scan_api.status()
    if not state["available"]:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=state)
    data = await _photo_bytes(request)
    await common.card_database()
    try:
        return await asyncio.wait_for(
            _io_bound(scan_api.identify, data, rotation=rotation, max_candidates=max_candidates),
            timeout=SCAN_TIMEOUT_SECONDS,
        )
    except scan_api.ImageTooLarge as exc:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc)) from None
    except scan_api.InvalidImage as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    except scan_api.ScannerUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    except scan_api.ScannerBusy as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
                            headers={"Retry-After": "10"}) from None
    except asyncio.TimeoutError:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Scanning took too long") from None


@router.post("/scan/{scan_id}/commit", response_model=ScanCommitResponse, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(common.revision_guard)])
async def commit_scan(scan_id: str, request: ScanCommitRequest) -> ScanCommitResponse:
    """Add candidate ``rank`` of a scan to a collection (audited, source ``scan``).

    Idempotent per scan: repeating the same commit (an agent retrying after a
    timeout) returns the first result with ``already_committed: true`` and adds
    nothing. A different commit for an already committed scan gets 409.
    """
    entry = scan_api.get_scan(scan_id)
    if entry is None:
        raise not_found("Scan not found or expired; scan the photo again")
    candidates = entry["candidates"]
    if request.rank > len(candidates):
        raise bad_request(f"The scan has {len(candidates)} candidate(s)")
    chosen = candidates[request.rank - 1]
    for field in ("language", "first_edition"):
        if getattr(request, field) is None and entry[field] is None:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail=f"{field}: the photo does not show it clearly; send it with the commit")
    filename = common.safe_collection_filename(request.collection)
    try:
        add = CardAddRequest(
            card_id=chosen["card_id"], set_code=chosen["set_code"], rarity=chosen["rarity"],
            quantity=request.quantity, condition=request.condition,
            language=request.language or entry["language"],
            first_edition=entry["first_edition"] if request.first_edition is None else request.first_edition,
            storage_location=request.storage_location, image_id=chosen.get("image_id"),
            variant_id=chosen.get("variant_id"),
        )
    except ValidationError as error:
        raise _invalid(error) from None
    api_card = await common.resolve_api_card(add.card_id)
    fingerprint = {**request.model_dump(mode="json"), "collection": filename}

    def apply():
        with entry["commit_lock"]:  # a retry racing the first commit waits for it
            done = entry.get("committed")
            if done is not None:
                if done["request"] != fingerprint:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={"message": "This scan was already committed with different values; scan again "
                                           "to add another copy", "committed": done["request"]})
                return done["collection"], True
            with audit.batch(f"Scan API: add {chosen['name']} {chosen['set_code']}", source="scan"):
                collection = routes_collections._locked_apply(
                    filename,
                    lambda col: routes_collections._apply_request(col, api_card, add, mode="ADD"))
            entry["committed"] = {"request": fingerprint, "collection": collection}
            return collection, False

    try:
        collection, repeated = await _io_bound(apply)
    except ValidationError as error:
        raise _invalid(error) from None
    return ScanCommitResponse(modified=not repeated, collection=collection, already_committed=repeated)
