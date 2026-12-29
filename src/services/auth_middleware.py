"""Who is calling: resolves the session cookie or API key of every request."""

import asyncio
import re
from collections import OrderedDict

from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.auth import PRINCIPAL_STATE_ATTR, READ_METHODS, Principal, suggest_may
from src.api.errors import error_body
from src.core.actor_context import Actor, reset_current_actor, set_current_actor
from src.core.audit import audit
from src.services.api_key_service import SUGGEST, ApiKeyRecord, api_key_auth_limiter, api_key_service, scope_allows
from src.services.users import capped_scope, highest_scope, owner_of_old_keys, user_store
from src.web import security, sessions
from src.web.session_cookie import cookie_header, session_token, sets_session_cookie


# Everything that holds data. All other addresses are the web app's own files, which are public.
PROTECTED_PREFIXES = ('/api', '/media')
# Signing in, asking whether one is signed in, and signing out work without a session.
SESSION_PATH = '/api/v1/session'
# Making an account with an invitation (or with open registration) works without a session as well (routes_users).
REGISTER_PATH = '/api/v1/session/register'
# Without a session nobody can send more than a sign-in needs.
MAX_PUBLIC_BODY_BYTES = 16 * 1024
PUBLIC_BODY_SECONDS = 15.0
SOURCE_HEADER = 'x-openyugi-source'
# A key's mutating request runs in one history batch; its correlation id is returned in this
# header (a client such as the MCP server may propose one) so the caller can find its entries.
CORRELATION_HEADER = 'x-openyugi-correlation-id'
_CORRELATION_ID = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
# Which key used a correlation id (newest 10000 ids; the history knows the older ones and those from
# before a restart): a key may reuse its own id (a retry) but never join another's history batch.
_CORRELATION_OWNERS: 'OrderedDict[str, str]' = OrderedDict()
_CORRELATION_OWNERS_MAX = 10000


async def claim_correlation_id(proposed: str, key_id: str) -> str | None:
    """Return ``proposed`` if it is well formed and unused or already this key's; else ``None``."""
    if not _CORRELATION_ID.match(proposed):
        return None
    if proposed not in _CORRELATION_OWNERS:
        try:
            used_by = await asyncio.to_thread(audit.keys_of, proposed)
        except OSError:
            return None  # unsure: the server makes a new one
        if used_by and used_by - {None} != {key_id}:
            return None
    # Asked again, because another request may have taken it in the meantime.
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
    """Whether ``path`` can be opened without signing in: the web app's files, which hold no data."""
    return not any(path == prefix or path.startswith(f'{prefix}/') for prefix in PROTECTED_PREFIXES)


def bearer_token(connection: HTTPConnection) -> str | None:
    """Return the bearer token from the Authorization header, if one is present."""
    header = connection.headers.get('authorization', '')
    scheme, _, token = header.partition(' ')
    if scheme.lower() != 'bearer':
        return None
    return token.strip()


def client_identifier(connection: HTTPConnection) -> str:
    return connection.client.host if connection.client else 'unknown'


def json_error(status_code: int, detail: str, headers: dict[str, str] | None = None,
               code: str | None = None) -> JSONResponse:
    return JSONResponse(error_body(status_code, detail, code), status_code=status_code, headers=headers)


async def verify_api_key(connection: HTTPConnection, token: str) -> ApiKeyRecord | JSONResponse:
    """The key's record, or the error to answer with."""
    client = client_identifier(connection)
    # A valid key always authenticates, even from a throttled address, so
    # nobody can lock a key holder out; only failed attempts are throttled.
    record = await asyncio.to_thread(api_key_service.verify, token)
    if record is not None:
        return record
    if not await asyncio.to_thread(lambda: api_key_service.store_available):
        # Server-side problem, not a guess: don't count it against the client.
        return json_error(503, 'API key store unavailable')
    retry_after = api_key_auth_limiter.retry_after(client)
    if retry_after:
        return json_error(429, 'Too many failed authentication attempts', {'Retry-After': str(retry_after)})
    api_key_auth_limiter.record_failure(client)
    return json_error(401, 'Invalid API key', {'WWW-Authenticate': 'Bearer error="invalid_token"'},
                      code='invalid_api_key')


def key_principal(record: ApiKeyRecord) -> Principal | None:
    """The key's principal: it acts for its owner, never with more than the owner's role allows. ``None`` if the owner is
    gone or deactivated."""
    owner = user_store.get(record.user_id or owner_of_old_keys(user_store) or '')
    if owner is None or not owner.active:
        return None
    return Principal(kind='api_key', name=record.name, scope=capped_scope(record.scope, owner.role), key_id=record.id,
                     user_id=owner.id, role=owner.role)


async def session_principal(connection: HTTPConnection) -> tuple[Principal | None, bool]:
    """The signed-in user of the request's cookie, and whether to send the cookie again."""
    token = session_token(connection)
    # A WebSocket handshake cannot return a renewed cookie. Leave renewal for the next HTTP request.
    verified = await asyncio.to_thread(sessions.session_store.verify, token, renew=connection.scope['type'] == 'http') if token else None
    if verified is None:
        return None, False
    session, renew = verified
    user = user_store.get(session.user_id)
    if user is None or not user.active:
        return None, False
    return Principal(kind='user', name=user.username, scope=highest_scope(user.role), session_id=session.id,
                     user_id=user.id, role=user.role), renew


def still_signed_in(principal: Principal) -> bool:
    """For a channel that stays open: whether the session or key it began with still counts. Extends neither."""
    if principal.session_id is not None:
        return sessions.session_store.is_live(principal.session_id)
    record = api_key_service.get_key(principal.key_id) if principal.key_id else None
    if record is None or record.status != 'active':
        return False
    now = key_principal(record)
    return now is not None and now.scope == principal.scope and now.user_id == principal.user_id


class AuthenticationMiddleware:
    """Let only signed-in browsers and API keys reach the API, pictures and live channels.

    Written as plain ASGI so that it also covers WebSockets. It stores the
    resolved :class:`Principal` on ``request.state`` for the scope checks and
    sets the request-scoped :class:`Actor` for services such as the history log.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] in {'http', 'websocket'} and not security.host_allowed(HTTPConnection(scope).headers):
            await security.refuse_host(scope, receive, send)
        elif scope['type'] == 'websocket':
            await self._websocket(scope, receive, send)
        elif scope['type'] != 'http' or is_public_path(scope['path']):
            await self.app(scope, receive, send)
        else:
            request = Request(scope)
            token = bearer_token(request)
            if token is None:
                await self._session_request(request, scope, receive, send)
            else:
                await self._api_key_request(request, token, scope, receive, send)

    async def _session_request(self, request: Request, scope: Scope, receive: Receive, send: Send) -> None:
        principal, renew = await session_principal(request)
        public = scope['path'] in (SESSION_PATH, REGISTER_PATH)
        if principal is None and not public:
            response = json_error(401, 'Not authenticated', {'WWW-Authenticate': 'Bearer'})
            await response(scope, receive, send)
            return
        if request.method.upper() not in READ_METHODS and not security.is_same_site_change(request.headers):
            security.log_refused_origin(request.headers)
            response = json_error(403, security.CROSS_SITE_MESSAGE, code='cross_site')
            await response(scope, receive, send)
            return
        if public:
            try:
                small = await security.receive_small_body(request.headers, receive, MAX_PUBLIC_BODY_BYTES,
                                                          PUBLIC_BODY_SECONDS)
            except TimeoutError:
                await json_error(408, 'The request took too long', {'Connection': 'close'})(scope, receive, send)
                return
            if small is None:
                await json_error(413, 'The request is too large')(scope, receive, send)
                return
            receive = small
        if principal is None:
            await self.app(scope, receive, send)
            return

        async def send_with_cookie(message: Message) -> None:
            if message['type'] == 'http.response.start' and not sets_session_cookie(message, request):
                cookie = cookie_header(request, session_token(request) or '')
                MutableHeaders(scope=message).append('Set-Cookie', cookie)
            await send(message)

        source = 'ui' if security.is_web_client(request.headers) else 'api'
        actor = Actor(kind='user', name=principal.name, source=source, user_id=principal.user_id)
        await self._call_as(principal, actor, scope, receive, send_with_cookie if renew else send)

    async def _api_key_request(self, request: Request, token: str, scope: Scope, receive: Receive,
                               send: Send) -> None:
        record = await verify_api_key(request, token)
        if isinstance(record, JSONResponse):
            await record(scope, receive, send)
            return
        principal = await asyncio.to_thread(key_principal, record)
        if principal is None:  # its account is gone or deactivated
            await json_error(401, 'Invalid API key', {'WWW-Authenticate': 'Bearer error="invalid_token"'}, code='invalid_api_key')(scope, receive, send)
            return
        reading = request.method.upper() in READ_METHODS
        only_suggests = record.scope == SUGGEST
        if only_suggests and not suggest_may(request):
            await json_error(403, 'Insufficient scope: this key only reads decks and cards and sends suggestions')(scope, receive, send)
            return
        # Fail closed: whatever the route declares, a key below ``write`` never
        # reaches a mutating handler (protects routers that forget their scope).
        if not reading and not only_suggests and not scope_allows(principal.scope, 'write'):
            await json_error(403, "Insufficient scope: requires 'write'")(scope, receive, send)
            return

        source = 'mcp' if request.headers.get(SOURCE_HEADER, '').strip().lower() == 'mcp' else 'api'
        actor = Actor(kind='api_key', name=record.name, key_id=record.id, source=source, user_id=principal.user_id)
        if reading:
            await self._call_as(principal, actor, scope, receive, send)
            return
        proposed = await claim_correlation_id(request.headers.get(CORRELATION_HEADER, '').strip(), record.id)
        with audit.batch(correlation_id=proposed) as correlation_id:
            _remember_correlation(correlation_id, record.id)

            async def send_with_correlation(message: Message) -> None:
                if message['type'] == 'http.response.start':
                    headers = MutableHeaders(scope=message)
                    if headers.get('idempotency-replayed') != 'true':  # else it names the entries of the first try
                        headers['X-OpenYuGi-Correlation-Id'] = correlation_id
                await send(message)

            await self._call_as(principal, actor, scope, receive, send_with_correlation)

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Accept a live channel only with a key, or with a session from the OpenYuGi page."""
        connection = HTTPConnection(scope)
        token = bearer_token(connection)
        own_page = security.origin_allowed(connection.headers)
        principal = None
        if token is not None and (own_page or 'origin' not in connection.headers):
            record = await verify_api_key(connection, token)
            principal = None if isinstance(record, JSONResponse) or record.scope == SUGGEST else key_principal(record)
        elif token is None and own_page:
            principal, _ = await session_principal(connection)
        if principal is None:
            await receive()  # websocket.connect
            await send({'type': 'websocket.close', 'code': 1008, 'reason': 'Not authenticated'})
            return
        actor = Actor(kind=principal.kind, name=principal.name, key_id=principal.key_id,
                      source='ui' if principal.kind == 'user' else 'api', user_id=principal.user_id)
        await self._call_as(principal, actor, scope, receive, send)

    async def _call_as(self, principal: Principal, actor: Actor, scope: Scope, receive: Receive, send: Send) -> None:
        scope.setdefault('state', {})[PRINCIPAL_STATE_ATTR] = principal
        token = set_current_actor(actor)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_actor(token)
