"""The API reference at ``/api/docs`` and its schema at ``/api/openapi.json``.

Both need a signed-in browser or any valid API key (``read`` scope). The page
is written by the server without scripts: the usual Swagger page loads its code
from another site, which would then run with the owner's rights.
"""

from __future__ import annotations

from html import escape
from typing import Any, Callable, Dict, List

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, JSONResponse

from src.api.auth import require_scope

OPENAPI_URL = "/api/openapi.json"
DOCS_URL = "/api/docs"


def _reference_page(schema: Dict[str, Any]) -> str:
    areas: Dict[str, List[str]] = {}
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            parameters = "".join(
                f"<li><code>{escape(p['name'])}</code> ({escape(p['in'])}{', required' if p.get('required') else ''})"
                f" {escape(p.get('description', ''))}</li>" for p in operation.get("parameters", []))
            body = "<p>Has a request body.</p>" if "requestBody" in operation else ""
            areas.setdefault(operation.get("tags", ["other"])[0], []).append(
                f"<details><summary><code>{method.upper()} {escape(path)}</code> "
                f"{escape(operation.get('summary', ''))}</summary>"
                f"<p>{escape(operation.get('description', ''))}</p>{body}<ul>{parameters}</ul></details>")
    sections = "".join(f"<h2>{escape(area)}</h2>{''.join(items)}" for area, items in sorted(areas.items()))
    return (f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f"<title>{escape(schema['info']['title'])}</title><h1>{escape(schema['info']['title'])}</h1>"
            f"<p>{escape(schema['info'].get('description', ''))}</p>"
            f'<p>The complete description, with every request and answer, is the OpenAPI schema (it also opens in '
            f'Swagger UI and similar tools): <a href="{OPENAPI_URL}">{OPENAPI_URL}</a></p>{sections}</html>')


def build_docs_router(document: Callable[[], Dict[str, Any]]) -> APIRouter:
    """``document`` returns the OpenAPI schema; it is built once, on the first request."""
    router = APIRouter(include_in_schema=False, dependencies=[Depends(require_scope("read"))])
    cache: Dict[str, Dict[str, Any]] = {}

    def schema() -> Dict[str, Any]:
        if "schema" not in cache:
            cache["schema"] = document()
        return cache["schema"]

    @router.get(OPENAPI_URL)
    def openapi_schema() -> JSONResponse:
        return JSONResponse(schema())

    @router.get(DOCS_URL)
    def reference() -> HTMLResponse:
        return HTMLResponse(_reference_page(schema()))

    return router
