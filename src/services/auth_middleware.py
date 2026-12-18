from urllib.parse import quote

from nicegui import app
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from src.core.actor_context import Actor, acting_as
from src.services.auth_service import AUTH_REVISION_KEY, AUTH_SESSION_KEY, auth_service


PUBLIC_PATHS = {'/login', '/login/callback', '/_nicegui_ws'}
PUBLIC_PREFIXES = ('/_nicegui/', '/.well-known/')


def is_public_path(path: str) -> bool:
    """Allow login, framework assets, and well-known URIs before authentication."""
    return path in PUBLIC_PATHS or any(path.startswith(prefix) for prefix in PUBLIC_PREFIXES)


class AuthenticationMiddleware(BaseHTTPMiddleware):
    """Protect UI pages, API endpoints, debug files, and application static data."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if is_public_path(request.url.path):
            return await call_next(request)

        session = app.storage.user
        authenticated = bool(
            session.get(AUTH_SESSION_KEY)
            and session.get(AUTH_REVISION_KEY) == auth_service.revision()
        )
        if authenticated:
            # Signed-in session: the local user, via the API or the UI. API-key requests will
            # set their own actor here.
            source = 'api' if request.url.path.startswith('/api/') else 'ui'
            with acting_as(Actor(kind='user', name='local-user', source=source)):
                return await call_next(request)

        if request.url.path.startswith('/api/'):
            return JSONResponse({'detail': 'Not authenticated'}, status_code=401)

        next_path = request.url.path
        if request.url.query:
            next_path += f'?{request.url.query}'
        return RedirectResponse(f'/login?next={quote(next_path, safe="")}', status_code=303)
