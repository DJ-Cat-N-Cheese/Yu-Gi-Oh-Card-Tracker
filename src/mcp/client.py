"""HTTP client the MCP server uses to reach the OpenYuGi REST API (``/api/v1``).

The MCP layer never touches OpenYuGi's files: every tool is an API call made with
the configured API key, so scopes, validation, conflicts and the history log
apply exactly as for any other API client. Requests carry
``X-OpenYuGi-Source: mcp`` (history shows the key name with source ``mcp``) and,
for changes, a fresh ``X-OpenYuGi-Correlation-Id`` that the server uses for the
history batch of that call.

The key is read from the environment by :func:`from_env` and only ever placed in
the ``Authorization`` header; it is never logged or returned.
"""

from __future__ import annotations

import os
import re
from urllib.parse import quote, unquote
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Set, Tuple

import httpx

API_PREFIX = "/api/v1"
OPENAPI_PATH = "/api/openapi.json"
URL_ENV = "OPENYUGI_URL"
KEY_ENV = "OPENYUGI_API_KEY"
DEFAULT_URL = "http://127.0.0.1:8080"
SCHEMA_TTL_SECONDS = 300


class ApiError(Exception):
    """An API call failed; ``str()`` is a message an agent can act on."""

    def __init__(self, status: int, detail: Any, method: str, path: str, body: Any = None):
        self.status = status
        self.detail = detail
        body = body if isinstance(body, dict) else {}
        self.code = body.get("code")
        hint = {
            401: "The API key is missing, invalid, revoked or expired.",
            403: "The API key's scope does not allow this.",
            404: "Not found.",
            409: "Conflict: nothing was changed.",
            422: "The request was rejected as invalid.",
            429: "Too many failed authentication attempts; wait and retry.",
        }.get(status, "")
        if isinstance(detail, dict) and detail.get("message"):  # the sentence first, then what it is about
            rest = {k: v for k, v in detail.items() if k not in ("message", "code") and v not in (None, [], {}) and k not in body}
            code = "" if self.code in (None, "conflict", "invalid") else f" ({self.code})"
            detail = f"{str(detail['message']).rstrip('.')}{code}{f'. {rest}' if rest else ''}"
        if isinstance(detail, list) and all(isinstance(issue, dict) and "loc" in issue for issue in detail):  # wrong fields
            detail = "; ".join(f"{'.'.join(str(part) for part in issue['loc'][1:])}: {issue.get('msg')}" for issue in detail)
        more = [f"{name}: {_short(body[name])}" for name in ("field", "current") if body.get(name) is not None]
        if self.code in NEXT and (self.code != "conflict" or "existing_id" in str(detail)):
            more.append(NEXT[self.code])
        super().__init__(" ".join((f"{method} {path} failed with {status}. {hint} Detail: {_short(detail).rstrip('.')}.".replace("  ", " "), *more)))


# What helps after an error, by the server's stable error code.
NEXT = {
    "revision_changed": "Next: read it again, show the user what is different, then repeat with the new revision.",
    "conflict": "Next: read it again before you repeat anything. existing_id names what is recorded already.",
    "does_not_add_up": "Next: something later uses these copies. Look at it with ledger_get, or undo the later entry first (undo_list).",
    "not_all_recorded": "Next: ask the user what became of the missing packs and cards, then call again with their answer.",
    "missing_values": "Next: ask the user for the named fields; do not guess.",
    "already_undone": "Next: nothing to do; it is taken back already.",
    "operation_pending": "Next: ledger_check shows what waits for the user's decision.",
    "busy": "Next: nothing was saved; try again in a few seconds.",
    "stack_changed": "Next: the number of copies changed meanwhile. Read it again (collection_list_cards), then decide.",
    "unreadable_source": "Next: ask for the file in another form, for example CSV or the order as text.",
    "validation_failed": "Next: correct the named field; info_describe_route shows what the route takes.",
    "not_saved": "Next: nothing was saved. Tell the user the reason, for example a full disk.",
    "save_conflict": "Next: show the user both sides; to keep the edits, answer with overwrite = current.answer.",
    "ledger_damaged": "Next: tell the user. The app shows the repair under purchases; ledger_check says what is wrong.",
}
MAX_ERROR_TEXT = 3000


def _short(value: Any) -> str:
    text = str(value)
    return text if len(text) <= MAX_ERROR_TEXT else f"{text[:MAX_ERROR_TEXT]} ... (shortened)"


def seg(value: Any) -> str:
    """One URL path segment from a tool argument, percent-encoded so it can never change the
    route (``/``, ``?``, ``#`` and ``%`` are encoded). ``.``, ``..`` and empty values are refused:
    HTTP clients and servers remove dot segments, which would move the request elsewhere."""
    text = str(value)
    if text.strip() in ("", ".", ".."):
        raise ValueError(f"Invalid name or id: {text!r}")
    return quote(text, safe="")


class FeatureUnavailable(Exception):
    """The connected OpenYuGi server does not offer this route (older version or PR not merged)."""


class Unreachable(Exception):
    """The OpenYuGi server could not be reached (message names the URL, never the key)."""


@dataclass
class Result:
    data: Any
    status: int
    correlation_id: Optional[str] = None
    undo_id: Optional[str] = None  # what ``POST /undo`` takes


@dataclass
class OpenYuGiApi:
    base_url: str
    api_key: str = field(repr=False)
    transport: Optional[httpx.AsyncBaseTransport] = field(default=None, repr=False)
    timeout: float = 120.0
    _schema: Optional[Dict[str, Any]] = field(default=None, repr=False)
    _schema_at: float = 0.0

    def __post_init__(self) -> None:
        if not self.api_key:
            raise ValueError(f"No API key: set {KEY_ENV}")
        self.base_url = self.base_url.rstrip("/")

    def _client(self) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {self.api_key}", "X-OpenYuGi-Source": "mcp",
                   "User-Agent": "openyugi-mcp"}
        return httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=self.timeout,
                                 transport=self.transport, follow_redirects=False)

    async def request(self, method: str, path: str, *, params: Optional[Mapping[str, Any]] = None,
                      json: Any = None, content: Optional[bytes] = None,
                      content_type: Optional[str] = None, raw: bool = False,
                      request_id: Optional[str] = None) -> Result:
        method = method.upper()
        url = path if path.startswith("/api/") else API_PREFIX + path
        headers: Dict[str, str] = {}
        if method not in ("GET", "HEAD"):
            headers["X-OpenYuGi-Correlation-Id"] = uuid.uuid4().hex
        if content_type:
            headers["Content-Type"] = content_type
        if request_id:
            headers["Idempotency-Key"] = request_id
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            async with self._client() as client:
                response = await client.request(method, url, params=clean, json=json, content=content,
                                                headers=headers)
        except httpx.TimeoutException:
            raise Unreachable(f"OpenYuGi at {self.base_url} did not answer in time ({method} {url}). "
                              "Check that the app is running and not busy.") from None
        except httpx.HTTPError as exc:
            raise Unreachable(f"OpenYuGi at {self.base_url} is not reachable ({type(exc).__name__}). "
                              f"Check that the app is running and that {URL_ENV} is right.") from None
        if response.status_code in (301, 302, 303, 307, 308):
            raise ApiError(response.status_code, "redirected (is the URL an OpenYuGi server?)", method, url)
        if response.status_code >= 400:
            try:
                body = response.json()
                detail = body.get("detail", response.text)
            except (ValueError, AttributeError):
                body, detail = None, response.text[:500]
            raise ApiError(response.status_code, detail, method, url, body)
        correlation = response.headers.get("x-openyugi-correlation-id")
        undo_id = unquote(response.headers.get("x-openyugi-undo-id") or "") or None
        if raw:
            return Result(response.content, response.status_code, correlation, undo_id)
        try:
            data = response.json() if response.content else None
        except ValueError:
            raise ApiError(response.status_code, "the response is not JSON (is OPENYUGI_URL an OpenYuGi server?)",
                           method, url) from None
        return Result(data, response.status_code, correlation, undo_id)

    async def download(self, path: str, target, *, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """Stream a GET response body into the open binary file ``target``. Returns the byte
        count, SHA-256 and the server's suggested file name."""
        import hashlib

        url = path if path.startswith("/api/") else API_PREFIX + path
        digest, size = hashlib.sha256(), 0
        try:
            async with self._client() as client:
                async with client.stream("GET", url, params={k: v for k, v in (params or {}).items()
                                                              if v is not None}) as response:
                    if response.status_code >= 400:
                        body = await response.aread()
                        try:
                            detail = httpx.Response(response.status_code, content=body).json().get("detail")
                        except ValueError:
                            detail = body[:500].decode("utf-8", "replace")
                        raise ApiError(response.status_code, detail, "GET", url)
                    async for chunk in response.aiter_bytes():
                        target.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                    disposition = response.headers.get("content-disposition", "")
        except httpx.HTTPError as exc:
            raise Unreachable(f"OpenYuGi at {self.base_url} is not reachable ({type(exc).__name__}). "
                              f"Check that the app is running and that {URL_ENV} is right.") from None
        match = re.search(r'filename="?([^";]+)"?', disposition)
        return {"bytes": size, "sha256": digest.hexdigest(), "suggested_name": match.group(1) if match else None}

    # -- feature detection ----------------------------------------------------

    async def schema(self, refresh: bool = False) -> Dict[str, Any]:
        if refresh or self._schema is None or time.monotonic() - self._schema_at > SCHEMA_TTL_SECONDS:
            self._schema = (await self.request("GET", OPENAPI_PATH)).data
            self._schema_at = time.monotonic()
        return self._schema

    async def routes(self) -> Set[Tuple[str, str]]:
        paths = (await self.schema()).get("paths") or {}
        return {(method.upper(), path) for path, ops in paths.items() for method in ops}

    async def require(self, method: str, path: str, feature: str) -> None:
        """Raise :class:`FeatureUnavailable` unless the server offers ``method path``."""
        route = (method.upper(), path if path.startswith("/api/") else API_PREFIX + path)
        if route in await self.routes():
            return
        if route in {(m, p) for m, p in await self._fresh_routes()}:
            return
        raise FeatureUnavailable(
            f"This OpenYuGi server has no {route[0]} {route[1]} ({feature}). "
            "Update OpenYuGi to a version that includes it.")

    async def _fresh_routes(self) -> Set[Tuple[str, str]]:
        await self.schema(refresh=True)
        return await self.routes()

    async def describe(self, method: str, path: str) -> Dict[str, Any]:
        """The OpenAPI operation for a route, with referenced schemas resolved one level."""
        schema = await self.schema()
        full = path if path.startswith("/api/") else API_PREFIX + path
        op = ((schema.get("paths") or {}).get(full) or {}).get(method.lower())
        if op is None:
            raise FeatureUnavailable(f"No {method.upper()} {full} on this server")
        components = (schema.get("components") or {}).get("schemas") or {}
        refs = sorted(set(re.findall(r"#/components/schemas/([A-Za-z0-9_.-]+)", repr(op))))
        return {"operation": op, "schemas": {name: components.get(name) for name in refs}}


def from_env(environ: Mapping[str, str] = os.environ) -> OpenYuGiApi:
    """Build the client from ``OPENYUGI_URL`` (default ``http://127.0.0.1:8080``) and
    ``OPENYUGI_API_KEY``."""
    return OpenYuGiApi(base_url=environ.get(URL_ENV) or DEFAULT_URL, api_key=environ.get(KEY_ENV, "").strip())
