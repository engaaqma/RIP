"""Platform Admin endpoints (Stage 3): tenant provisioning & suspension — ZERO business data."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Header

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.logging import request_id_ctx
from ai_service_fastapi.app.db.repository import AuthRepository, SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    get_auth_repo,
    get_auth_service,
    get_redis_store,
    require_role,
)
from ai_service_fastapi.app.schemas.auth import (
    CreateRestaurantRequest,
    CreateRestaurantResponse,
    SuspendResponse,
)
from ai_service_fastapi.app.services.auth_service import AuthService
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore

router = APIRouter(prefix="/api/v1/admin", tags=["platform-admin"])


@router.post("/restaurants", response_model=CreateRestaurantResponse, status_code=201)
def create_restaurant(
    payload: CreateRestaurantRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: SessionPrincipal = Depends(require_role("platform_admin")),
    auth_service: AuthService = Depends(get_auth_service),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
) -> CreateRestaurantResponse:
    """Create a restaurant and its owner with a one-time temporary password (AUT-10, API-14)."""
    if not idempotency_key or len(idempotency_key.strip()) < 8:
        raise AppError(
            status_code=400,
            code="IDEMPOTENCY_KEY_REQUIRED",
            message_ar="مطلوب ترويسة Idempotency-Key صالحة لإنشاء مطعم جديد.",
            message_en="A valid Idempotency-Key header is required to create a restaurant.",
        )

    idem_scope = f"create_restaurant:{principal.user_id}"
    cached = redis_store.get_idempotent_response(idem_scope, idempotency_key.strip())
    if cached is not None:
        return CreateRestaurantResponse(**cached)

    created = auth_service.create_restaurant_with_owner(
        session_id=principal.session_id,
        actor_user_id=principal.user_id,
        payload=payload,
        request_id=request_id_ctx.get(),
    )
    redis_store.save_idempotent_response(
        idem_scope, idempotency_key.strip(), created.model_dump(mode="json")
    )
    return created


@router.post("/restaurants/{restaurant_id}/suspend", response_model=SuspendResponse)
def suspend_restaurant(
    restaurant_id: UUID,
    principal: SessionPrincipal = Depends(require_role("platform_admin")),
    repo: AuthRepository = Depends(get_auth_repo),
) -> SuspendResponse:
    """Suspend restaurant and immediately revoke all active sessions (AUT-09)."""
    repo.suspend_restaurant(
        session_id=principal.session_id,
        restaurant_id=restaurant_id,
        actor_user_id=principal.user_id,
        request_id=request_id_ctx.get(),
    )
    return SuspendResponse(target_id=restaurant_id)


@router.post("/users/{user_id}/suspend", response_model=SuspendResponse)
def suspend_user(
    user_id: UUID,
    principal: SessionPrincipal = Depends(require_role("platform_admin")),
    repo: AuthRepository = Depends(get_auth_repo),
) -> SuspendResponse:
    """Suspend user and immediately revoke all active sessions (AUT-09)."""
    repo.suspend_user(
        session_id=principal.session_id,
        target_user_id=user_id,
        actor_user_id=principal.user_id,
        request_id=request_id_ctx.get(),
    )
    return SuspendResponse(target_id=user_id)
