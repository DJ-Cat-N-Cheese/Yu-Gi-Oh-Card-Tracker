"""The built web app (``src/web/dist``): its files, and ``index.html`` for every page address.

These files are the same for everyone and hold no data, so they are served
without signing in.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.convertors import Convertor, register_url_convertor

DIST_DIR = Path(__file__).resolve().parent / "dist"
IMMUTABLE = "public, max-age=31536000, immutable"  # assets/: the name changes with the content
REVALIDATE = "no-cache"
# A missing file at the top is an error. Below that, names in page addresses may end like a file:
# /storage/Holos.jpg is the storage "Holos.jpg".
FILE_SUFFIXES = {".js", ".css", ".map", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff2", ".webmanifest",
                 ".txt", ".xml", ".php"}
NOT_BUILT = """<!doctype html><html lang="en"><meta charset="utf-8"><title>OpenYuGi</title>
<h1>The web app has not been built</h1>
<p>OpenYuGi runs, but its pages are missing. With Node 22.12 or newer, run this in the <code>web</code> folder and
reload:</p><pre>npm ci --ignore-scripts
npm run build</pre></html>"""


class _PagePath(Convertor[str]):
    """Any path outside the API and the pictures. Those keep the router's own answers: the redirect to the
    address without a slash at the end, and 405 for a method that does not exist."""

    regex = r"(?!(?:api|media)(?:/|$)).*"

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("page", _PagePath())
router = APIRouter(include_in_schema=False)


@router.get("/.well-known/appspecific/com.chrome.devtools.json")
def chrome_devtools_probe() -> JSONResponse:
    """Chrome's developer tools ask for this; an empty answer keeps the log clean."""
    return JSONResponse(content={})


def _built_file(path: str) -> Path | None:
    """The file of the built app at ``path``; ``None`` if there is none or it lies outside."""
    root = DIST_DIR.resolve()
    try:
        candidate = (root / path).resolve()
        return candidate if candidate.is_relative_to(root) and candidate.is_file() else None
    except (OSError, ValueError):  # names the file system cannot hold
        return None


@router.api_route("/{path:page}", methods=["GET", "HEAD"])
def app_page(path: str) -> Response:
    built = _built_file(path) if path else None
    if built is not None and built.name != "index.html":
        return FileResponse(built, headers={"Cache-Control": IMMUTABLE if path.startswith("assets/") else REVALIDATE})
    missing_file = "/" not in path and os.path.splitext(path)[1].lower() in FILE_SUFFIXES
    if missing_file or path.startswith((".well-known/", "assets/", "images/")):
        raise HTTPException(404)
    index = _built_file("index.html")
    if index is None:
        return HTMLResponse(NOT_BUILT, status_code=503)
    return FileResponse(index, media_type="text/html", headers={"Cache-Control": REVALIDATE})
