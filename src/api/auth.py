"""Scope enforcement for ``/api/v1`` routes.

The authentication middleware (``src/services/auth_middleware.py``) resolves who
is calling and stores a :class:`Principal` on ``request.state``. Routes declare
the scope they need with FastAPI dependencies:

* every route on ``src.api.routes.router`` gets :func:`require_method_scope`
  (GET/HEAD/OPTIONS need ``read``, everything else needs ``write``);
* admin routes add ``dependencies=[Depends(require_scope("admin"))]``.

A browser session is the single local owner and therefore has ``admin``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.services.api_key_service import SCOPES, scope_allows

PRINCIPAL_STATE_ATTR = "openyugi_principal"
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
    return dependency


_require_read = require_scope("read")
_require_write = require_scope("write")


def require_method_scope(request: Request, principal: Principal = Depends(get_principal)) -> Principal:
    """Default per-route rule: reads need ``read``, mutations need ``write``."""
    if request.method.upper() in READ_METHODS:
        return _require_read(principal)
    return _require_write(principal)
