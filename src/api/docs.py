"""OpenAPI schema and Swagger UI for ``/api/v1`` at ``/api/openapi.json`` and ``/api/docs``.

NiceGUI disables FastAPI's built-in docs, so these routes serve them under
``/api/`` where the authentication middleware applies: a browser session or
any valid API key (``read`` scope) can open them.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable

from fastapi import APIRouter, Depends
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse

from src.api.auth import require_scope

OPENAPI_URL = "/api/openapi.json"
DOCS_URL = "/api/docs"


def build_docs_router(api_routers: Iterable[APIRouter]) -> APIRouter:
    routers = list(api_routers)
    router = APIRouter(include_in_schema=False, dependencies=[Depends(require_scope("read"))])
    cache: Dict[str, Any] = {}

    @router.get(OPENAPI_URL)
    async def openapi_schema() -> JSONResponse:
        if "schema" not in cache:
            # get_openapi expands included area routers and skips non-API routes itself.
            routes = [route for api_router in routers for route in api_router.routes]
            cache["schema"] = get_openapi(
                title="OpenYuGi API",
                version="1",
                description="Authenticate with a browser session or `Authorization: Bearer <api key>`. See docs/API.md.",
                routes=routes,
            )
        return JSONResponse(cache["schema"])

    @router.get(DOCS_URL)
    async def swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(openapi_url=OPENAPI_URL, title="OpenYuGi API")

    return router
