import asyncio
import re
from collections import OrderedDict
from urllib.parse import quote

from nicegui import app
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from src.api.auth import PRINCIPAL_STATE_ATTR, READ_METHODS, Principal
from src.core.actor_context import Actor, reset_current_actor, set_current_actor
from src.core.audit import audit
from src.services.api_key_service import api_key_auth_limiter, api_key_service, scope_allows
from src.services.auth_service import AUTH_REVISION_KEY, AUTH_SESSION_KEY, auth_service


PUBLIC_PATHS = {'/login', '/login/callback', '/_nicegui_ws'}
PUBLIC_PREFIXES = ('/_nicegui/', '/.well-known/')
API_PREFIX = '/api/'
SOURCE_HEADER = 'x-openyugi-source'
# A key's mutating request runs in one history batch; its correlation id is returned in this
# header (a client such as the MCP server may propose one) so the caller can find its entries.
CORRELATION_HEADER = 'x-openyugi-correlation-id'
_CORRELATION_ID = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
# Which key used a correlation id (newest 10000 ids): a key may reuse its own id (a retry)
# but never join another key's history batch.
_CORRELATION_OWNERS: 'OrderedDict[str, str]' = OrderedDict()
_CORRELATION_OWNERS_MAX = 10000


def claim_correlation_id(proposed: str, key_id: str) -> str | None:
    """Return ``proposed`` if it is well formed and unused or already this key's; else ``None``."""
    if not _CORRELATION_ID.match(proposed):
        return None
    owner = _CORRELATION_OWNERS.get(proposed)
    if owner is not None and owner != key_id:
        return None
    _remember_correlation(proposed, key_id)
    return proposed


def _remember_correlation(correlation_id: str, key_id: str) -> None:
    _CORRELATION_OWNERS[correlation_id] = key_id
    _CORRELATION_OWNERS.move_to_end(correlation_id)
    while len(_CORRELATION_OWNERS) > _CORRELATION_OWNERS_MAX:
        _CORRELATION_OWNERS.popitem(last=False)


def is_public_path(path: str) -> bool:
    """Allow login, framework assets, and well-known URIs before authentication."""
    return path in PUBLIC_PATHS or any(path.startswith(prefix) for prefix in PUBLIC_PREFIXES)


def bearer_token(request: Request) -> str | None:
    """Return the bearer token from the Authorization header, if one is present."""
    header = request.headers.get('authorization', '')
    scheme, _, token = header.partition(' ')
    if scheme.lower() != 'bearer':
        return None
    return token.strip()


def client_identifier(request: Request) -> str:
    return request.client.host if request.client else 'unknown'


def json_error(status_code: int, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({'detail': detail}, status_code=status_code, headers=headers)


class AuthenticationMiddleware(BaseHTTPMiddleware):
    """Protect UI pages, API endpoints, debug files, and application static data.

    UI pages accept only the browser session. ``/api/`` routes additionally
    accept ``Authorization: Bearer <api key>``. The middleware stores the
    resolved :class:`Principal` on ``request.state`` for scope checks and sets
    the request-scoped :class:`Actor` for services such as the history log.
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        if is_public_path(path):
            return await call_next(request)

        is_api = path.startswith(API_PREFIX)
        token = bearer_token(request) if is_api else None
        if token is not None:
            return await self._dispatch_api_key(request, call_next, token)

        session = app.storage.user
        authenticated = bool(
            session.get(AUTH_SESSION_KEY)
            and session.get(AUTH_REVISION_KEY) == auth_service.revision()
        )
        if authenticated:
            username = auth_service.config_manager.get_auth_username()
            setattr(request.state, PRINCIPAL_STATE_ATTR, Principal(kind='user', name=username, scope='admin'))
            actor = Actor(kind='user', name=username, source='api' if is_api else 'ui')
            return await self._call_as(actor, request, call_next)

        if is_api:
            return json_error(401, 'Not authenticated', {'WWW-Authenticate': 'Bearer'})

        next_path = path
        if request.url.query:
            next_path += f'?{request.url.query}'
        return RedirectResponse(f'/login?next={quote(next_path, safe="")}', status_code=303)

    async def _dispatch_api_key(self, request: Request, call_next: RequestResponseEndpoint, token: str) -> Response:
        client = client_identifier(request)
        # A valid key always authenticates, even from a throttled address, so
        # nobody can lock a key holder out; only failed attempts are throttled.
        record = await asyncio.to_thread(api_key_service.verify, token)
        if record is None:
            if not await asyncio.to_thread(lambda: api_key_service.store_available):
                # Server-side problem, not a guess: don't count it against the client.
                return json_error(503, 'API key store unavailable')
            retry_after = api_key_auth_limiter.retry_after(client)
            if retry_after:
                return json_error(429, 'Too many failed authentication attempts', {'Retry-After': str(retry_after)})
            api_key_auth_limiter.record_failure(client)
            return json_error(401, 'Invalid API key', {'WWW-Authenticate': 'Bearer error="invalid_token"'})

        # Fail closed: whatever the route declares, a key below ``write`` never
        # reaches a mutating handler (protects routers that forget their scope).
        if request.method.upper() not in READ_METHODS and not scope_allows(record.scope, 'write'):
            return json_error(403, "Insufficient scope: requires 'write'")

        setattr(
            request.state,
            PRINCIPAL_STATE_ATTR,
            Principal(kind='api_key', name=record.name, scope=record.scope, key_id=record.id),
        )
        source = 'mcp' if request.headers.get(SOURCE_HEADER, '').strip().lower() == 'mcp' else 'api'
        actor = Actor(kind='api_key', name=record.name, key_id=record.id, source=source)
        if request.method.upper() in READ_METHODS:
            return await self._call_as(actor, request, call_next)
        proposed = claim_correlation_id(request.headers.get(CORRELATION_HEADER, '').strip(), record.id)
        with audit.batch(correlation_id=proposed) as correlation_id:
            _remember_correlation(correlation_id, record.id)
            response = await self._call_as(actor, request, call_next)
        response.headers['X-OpenYuGi-Correlation-Id'] = correlation_id
        return response

    @staticmethod
    async def _call_as(actor: Actor, request: Request, call_next: RequestResponseEndpoint) -> Response:
        token = set_current_actor(actor)
        try:
            return await call_next(request)
        finally:
            reset_current_actor(token)
