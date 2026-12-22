"""Reading uploaded files with a limit that holds while reading, not after everything has arrived."""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException, Request
from starlette.datastructures import FormData, UploadFile

FORM_HEADERS = 64 * 1024  # what a form needs besides its files


async def read_limited(request: Request, limit: int, message: str) -> bytes:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit:
        raise HTTPException(status_code=413, detail=message)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(status_code=413, detail=message)
    return bytes(body)


def is_form(request: Request) -> bool:
    return request.headers.get("content-type", "").startswith("multipart/form-data")


async def parse_form(request: Request, body: bytes) -> FormData:
    """The fields of a form whose body has been read already."""
    sent = False

    async def replay() -> dict:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return await Request(request.scope, replay).form()


async def read_form(request: Request, limit: int, message: str) -> FormData:
    if not is_form(request):
        raise HTTPException(status_code=400, detail="Send a form (multipart/form-data)")
    return await parse_form(request, await read_limited(request, limit + FORM_HEADERS, message))


async def form_file(form: FormData, name: str) -> Optional[bytes]:
    """``None`` without this field, or if it is a text field or an empty file."""
    upload = form.get(name)
    return (await upload.read() or None) if isinstance(upload, UploadFile) else None


def form_text(form: FormData, name: str) -> Optional[str]:
    value = form.get(name)
    return (value.strip() or None) if isinstance(value, str) else None
