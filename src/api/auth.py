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

A browser session is the single local owner and therefore has ``admin``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterator

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.services.api_key_service import SCOPES, scope_allows

PRINCIPAL_STATE_ATTR = "openyugi_principal"
# Attribute set on scope dependencies so route guards can be audited.
SCOPE_MARKER = "openyugi_scope"
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Declares the bearer scheme in the OpenAPI document (Swagger "Authorize").
# Validation itself happens in the middleware, so auto_error is off.
bearer_scheme = HTTPBearer(auto_error=False, description="OpenYuGi API key: `Authorization: Bearer oyk_...`")


@dataclass(frozen=True)
class Principal:
    kind: str  # "user" (browser session) | "api_key"
    name: str
    scope: str  # "read" | "write" | "admin"
    key_id: str | None = None
    session_id: str | None = None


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

    def dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if not scope_allows(principal.scope, scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient scope: requires '{scope}'",
            )
        return principal

    dependency.__name__ = f"require_scope_{scope}"
    setattr(dependency, SCOPE_MARKER, scope)
    return dependency


_require_read = require_scope("read")
_require_write = require_scope("write")


def require_method_scope(request: Request, principal: Principal = Depends(get_principal)) -> Principal:
    """Default per-route rule: reads need ``read``, mutations need ``write``."""
    if request.method.upper() in READ_METHODS:
        return _require_read(principal)
    return _require_write(principal)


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
