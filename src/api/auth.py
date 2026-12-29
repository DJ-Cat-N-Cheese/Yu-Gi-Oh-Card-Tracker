"""Scope enforcement for ``/api/v1`` routes.

The authentication middleware (``src/services/auth_middleware.py``) resolves who
is calling and stores a :class:`Principal` on ``request.state``. Routes declare
the scope they need with FastAPI dependencies:

* every area router (``src.api.common.make_router``, registered in
  ``src/api/routes.py``) gets :func:`require_method_scope`
  (GET/HEAD/OPTIONS need ``read``, everything else needs ``write``);
* admin routes add ``dependencies=[Depends(require_scope("admin"))]``.

Fail-closed defaults: the middleware itself refuses non-read methods to keys
below ``write`` (so a router that forgets its dependency is never writable by a
``read`` key), and ``tests/test_api_keys.py`` fails if any ``/api`` route lacks
a declared scope (:func:`unscoped_api_routes`).

A key with the scope ``suggest`` is for an assistant that only suggests. It is no smaller ``write``: it may call
exactly what stands in ``_SUGGEST_READS`` and ``_SUGGEST_SENDS``, whatever a route declares. The middleware refuses
everything else, live channels and pictures included, and so do the dependencies here.

A browser session is the single local owner and therefore has ``admin``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterator

from fastapi import Depends, HTTPException, Request, Security, status
from starlette.requests import HTTPConnection
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.services.api_key_service import SCOPES, SUGGEST, scope_allows

PRINCIPAL_STATE_ATTR = "openyugi_principal"
# Attribute set on scope dependencies so route guards can be audited.
SCOPE_MARKER = "openyugi_scope"
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# All that a key with the scope ``suggest`` may do: decks, the card catalog, ban lists, how many copies are owned and
# free, the names of the collections to count from. Not the collections themselves, prices paid, history or settings.
_SUGGEST_READS = re.compile(
    r"/api/openapi\.json|/api/v1/(auth/me|collections|deck-folders|deck-proposals|deck-copies"
    r"|decks(/[^/]+(/(summary|pull-list|ownership|export|suggestions))?)?|db/(cards|sets)(/[^/]+)?|banlists(/[^/]+)?)")
_SUGGEST_SENDS = re.compile(r"/api/v1/(decks/summary|decks/[^/]+/suggestions|deck-proposals)")  # the first only counts


def suggest_may(connection: HTTPConnection) -> bool:
    method, path = connection.scope.get("method", ""), connection.scope["path"]
    allowed = {"GET": _SUGGEST_READS, "HEAD": _SUGGEST_READS, "POST": _SUGGEST_SENDS}.get(method.upper())
    return allowed is not None and allowed.fullmatch(path) is not None


# Declares the bearer scheme in the OpenAPI document (Swagger "Authorize").
# Validation itself happens in the middleware, so auto_error is off.
bearer_scheme = HTTPBearer(auto_error=False, description="OpenYuGi API key: `Authorization: Bearer oyk_...`")


@dataclass(frozen=True)
class Principal:
    kind: str  # "user" (browser session) | "api_key"
    name: str
    scope: str  # one of ``SCOPES``
    key_id: str | None = None
    session_id: str | None = None
    # Multi-user: the account behind the session or key (immutable id) and its role (``admin`` or ``user``).
    user_id: str | None = None
    role: str | None = None


def unauthenticated_error(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_principal(
    request: Request,
    _credentials: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
) -> Principal:
    """Return the caller resolved by the middleware; 401 if there is none."""
    principal = getattr(request.state, PRINCIPAL_STATE_ATTR, None)
    if not isinstance(principal, Principal):
        raise unauthenticated_error()
    return principal


def require_scope(scope: str) -> Callable[..., Principal]:
    """FastAPI dependency factory: 403 unless the caller's scope covers ``scope``."""
    if scope not in SCOPES:
        raise ValueError(f"Unknown scope {scope!r}")

    def dependency(request: HTTPConnection, principal: Principal = Depends(get_principal)) -> Principal:
        return _check(request, principal, scope)

    dependency.__name__ = f"require_scope_{scope}"
    setattr(dependency, SCOPE_MARKER, scope)
    return dependency


# Multi-user: the scope says how strong a credential is over its account's own data; administering the server is
# the role's. These routes are for administrators of the server only, whatever the scope (docs/MultiUser.md). A route
# whose data is not yet kept per account is here as well, until it is. tests/test_users.py checks that every route
# needing ``admin`` is either here or listed as personal (PERSONAL_ADMIN_ROUTES).
SERVER_ADMIN_PREFIXES = (
    "/api/v1/users", "/api/v1/invitations", "/api/v1/registration", "/api/v1/settings", "/api/v1/updates", "/api/v1/db/", "/api/v1/banlists", "/api/v1/images/",
    "/api/v1/backup/", "/api/v1/scan/lab", "/api/v1/scan/second-look",
    "/api/v1/history/legacy-import",
    "/api/v1/jobs/",  # every job is the server's (pictures, prices, backups, updates)
)
# Routes needing ``admin`` that are about the account's own data: every account may, with a credential strong enough.
PERSONAL_ADMIN_ROUTES = (
    "/api/v1/collections/", "/api/v1/deck-folders", "/api/v1/decks/", "/api/v1/card-scans/", "/api/v1/ledger/",
    "/api/v1/recovery/", "/api/v1/session/backup",
)


# Changes here alter what every account sees (which product a printing is, prices by hand, imported prices, exchange
# rates by hand): administrators only, whatever the scope; reading stays open. Prices of one's own per account are not
# part of this change.
SERVER_ADMIN_CHANGES = (
    (("PUT", "DELETE"), "/api/v1/prices/links"), (("POST",), "/api/v1/prices/points"),
    (("POST",), "/api/v1/prices/imports"), (("PUT", "DELETE"), "/api/v1/exchange-rates/"),
)


# The scan lab is the server's (recordings, shared pictures, the engine's limits): administrators only, reading included.
# The scanner itself is every account's: a scan session per account, the engine lent to one at a time
# (src/services/scan_lending.py).
SERVER_ADMIN_ANY_METHOD = ("/api/v1/scan/lab",)


def server_admin_only(path: str, method: str = "GET") -> bool:
    if path == "/api/v1/settings" or any(path.startswith(prefix) for prefix in SERVER_ADMIN_PREFIXES):
        return True
    return any(method.upper() in methods and path.startswith(prefix) for methods, prefix in SERVER_ADMIN_CHANGES)


def _check(request: HTTPConnection, principal: Principal, scope: str) -> Principal:
    allowed = scope != "admin" and suggest_may(request) if principal.scope == SUGGEST else scope_allows(principal.scope, scope)
    if not allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Insufficient scope: requires '{scope}'")
    if getattr(principal, "role", None) not in (None, "admin"):
        # The decoded path the router matched on: the route object of an included router knows only its own part.
        path = request.scope.get("path") or request.url.path
        method = request.scope.get("method", "GET")
        # Routes needing admin: the server list; other routes: only the changes listed (reading the catalog stays open).
        if (scope == "admin" and server_admin_only(path, method)) or any(path.startswith(p) for p in SERVER_ADMIN_ANY_METHOD) or (
                scope != "admin" and any(method.upper() in methods and path.startswith(prefix) for methods, prefix in SERVER_ADMIN_CHANGES)):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only an administrator of the server can do this")
    return principal


def require_method_scope(request: Request, principal: Principal = Depends(get_principal)) -> Principal:
    """Default per-route rule: reads need ``read``, mutations need ``write``."""
    return _check(request, principal, "read" if request.method.upper() in READ_METHODS else "write")


setattr(require_method_scope, SCOPE_MARKER, "method")


def declared_scopes(dependant: Any) -> set[str]:
    """Scopes declared by a route's dependency tree (``"method"`` for the method default)."""
    found: set[str] = set()
    stack = [dependant]
    while stack:
        current = stack.pop()
        marker = getattr(getattr(current, "call", None), SCOPE_MARKER, None)
        if marker:
            found.add(marker)
        stack.extend(getattr(current, "dependencies", []) or [])
    return found


def iter_routes(routes: Any) -> Iterator[Any]:
    """Yield every route (endpoints, mounts, raw routes), expanding FastAPI's lazily included routers."""
    for route in routes:
        effective = getattr(route, "effective_route_contexts", None)
        if callable(effective):
            yield from effective()
        else:
            yield route


def _is_api_path(path: str) -> bool:
    """Paths that serve data and so need a declared scope: the API and the pictures."""
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in ("/api", "/media"))


def public_route() -> None:
    """Declares that a route deliberately works without signing in (only the session routes do)."""


setattr(public_route, SCOPE_MARKER, "public")


def unscoped_api_routes(app: Any) -> list[str]:
    """Every route under ``/api`` or ``/media`` without a declared scope, as ``"METHOD /path"``.

    Covers FastAPI routes (including included routers), raw Starlette routes and
    WebSocket routes (``"ROUTE /path"`` / ``"WEBSOCKET /path"``), and mounted
    sub-apps (``"MOUNT /path"``). A mount or raw route counts as scoped only if
    its app/endpoint carries the ``openyugi_scope`` marker, i.e. it enforces
    scopes itself.
    """
    missing: list[str] = []

    def visit(routes: Any, prefix: str) -> None:
        for route in iter_routes(routes):
            path = prefix + getattr(route, "path", "")
            if hasattr(route, "dependant"):
                if _is_api_path(path) and not declared_scopes(route.dependant):
                    methods = getattr(route, "methods", None) or {"WEBSOCKET"}
                    missing.extend(f"{method} {path}" for method in sorted(methods))
                continue
            sub_routes = getattr(route, "routes", None)
            target = getattr(route, "app", None) if sub_routes is not None else getattr(route, "endpoint", None)
            marked = getattr(target, SCOPE_MARKER, None) is not None
            if sub_routes is not None and not _is_api_path(path):
                visit(sub_routes, path)  # e.g. a mount at "/" that serves /api paths
            elif _is_api_path(path) and not marked:
                kind = "MOUNT" if sub_routes is not None else type(route).__name__.replace("Route", "").upper() or "ROUTE"
                missing.append(f"{kind} {path}")

    visit(app.router.routes, "")
    return missing
