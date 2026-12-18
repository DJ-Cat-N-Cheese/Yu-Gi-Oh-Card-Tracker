"""API key management and caller introspection routes (``/api/v1``)."""

from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, HTTPException, status

from src.api.auth import Principal, get_principal, require_method_scope, require_scope
from src.api.models import ApiKeyCreatedResponse, ApiKeyCreateRequest, ApiKeyInfo, WhoAmIResponse
from src.api.common import _io_bound
from src.core.actor_context import get_current_actor
from src.services.api_key_service import ApiKeyStoreUnavailable, api_key_service

router = APIRouter(prefix="/api/v1", tags=["auth"], dependencies=[Depends(require_method_scope)])
ADMIN = [Depends(require_scope("admin"))]


@router.get("/auth/me", response_model=WhoAmIResponse)
async def who_am_i(principal: Principal = Depends(get_principal)) -> WhoAmIResponse:
    """Return the authenticated caller, its scope and the request's actor context."""
    actor = get_current_actor()
    return WhoAmIResponse(
        kind=principal.kind,
        name=principal.name,
        scope=principal.scope,
        key_id=principal.key_id,
        source=actor.source,
    )


@router.get("/keys", response_model=List[ApiKeyInfo], dependencies=ADMIN)
async def list_api_keys() -> List[ApiKeyInfo]:
    records = await _io_bound(api_key_service.list_keys)
    return [ApiKeyInfo(**record.public_dict()) for record in records]


@router.post("/keys", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED, dependencies=ADMIN)
async def create_api_key(request: ApiKeyCreateRequest) -> ApiKeyCreatedResponse:
    try:
        created = await _io_bound(api_key_service.create_key, request.name, request.scope, request.expires_in_days)
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error
    except ApiKeyStoreUnavailable:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="API key store unavailable") from None
    return ApiKeyCreatedResponse(**created.record.public_dict(), key=created.key)


@router.delete("/keys/{key_id}", response_model=ApiKeyInfo, dependencies=ADMIN)
async def revoke_api_key(key_id: str) -> ApiKeyInfo:
    try:
        record = await _io_bound(api_key_service.revoke_key, key_id)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found") from None
    except ApiKeyStoreUnavailable:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="API key store unavailable") from None
    return ApiKeyInfo(**record.public_dict())
