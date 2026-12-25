"""Authentication endpoints: login, refresh rotation, logout, switch-restaurant, me (Stage 3)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.logging import request_id_ctx
from ai_service_fastapi.app.db.repository import AuthRepository, SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    get_app_settings,
    get_auth_repo,
    get_auth_service,
    get_current_principal,
    get_redis_store,
    require_role,
)
from ai_service_fastapi.app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    LogoutRequest,
    MeResponse,
    RefreshRequest,
    SwitchRestaurantRequest,
    TokenPairResponse,
)
from ai_service_fastapi.app.services.auth_service import AuthService
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore, extract_client_ip

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post("/login", response_model=TokenPairResponse)
def login(
    payload: LoginRequest,
    request: Request,
    settings: Settings = Depends(get_app_settings),
    auth_service: AuthService = Depends(get_auth_service),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
) -> TokenPairResponse:
    client_ip = extract_client_ip(request, settings)
    redis_store.check_rate_limit(
        bucket="login",
        subject=f"{client_ip}:{payload.email.strip().lower()}",
        max_requests=settings.rate_limit_login_max,
        window_seconds=settings.rate_limit_login_window_seconds,
    )
    return auth_service.login(
        email=payload.email,
        password=payload.password,
        request_id=request_id_ctx.get(),
        ip_address=client_ip,
    )


@router.post("/refresh", response_model=TokenPairResponse)
def refresh(
    payload: RefreshRequest,
    request: Request,
    settings: Settings = Depends(get_app_settings),
    auth_service: AuthService = Depends(get_auth_service),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
) -> TokenPairResponse:
    client_ip = extract_client_ip(request, settings)
    redis_store.check_rate_limit(
        bucket="refresh",
        subject=client_ip,
        max_requests=settings.rate_limit_refresh_max,
        window_seconds=settings.rate_limit_refresh_window_seconds,
    )
    return auth_service.refresh(
        refresh_token=payload.refresh_token,
        request_id=request_id_ctx.get(),
        ip_address=client_ip,
    )


@router.post("/logout")
def logout(
    _payload: LogoutRequest | None = None,
    request: Request = None,  # type: ignore[assignment]
    principal: SessionPrincipal = Depends(
        require_role("platform_admin", "owner", "manager", "viewer")
    ),
    settings: Settings = Depends(get_app_settings),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, str]:
    client_ip = extract_client_ip(request, settings) if request is not None else "127.0.0.1"
    auth_service.logout(
        session_id=principal.session_id,
        user_id=principal.user_id,
        restaurant_id=principal.active_restaurant_id,
        request_id=request_id_ctx.get(),
        ip_address=client_ip,
    )
    return {"status": "logged_out"}


@router.post("/switch-restaurant")
def switch_restaurant(
    payload: SwitchRestaurantRequest,
    request: Request,
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    settings: Settings = Depends(get_app_settings),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, str]:
    client_ip = extract_client_ip(request, settings)
    rest_id, new_role = auth_service.switch_restaurant(
        session_id=principal.session_id,
        user_id=principal.user_id,
        target_restaurant_id=payload.restaurant_id,
        request_id=request_id_ctx.get(),
        ip_address=client_ip,
    )
    return {"active_restaurant_id": str(rest_id), "role": new_role}


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    principal: SessionPrincipal = Depends(
        require_role("platform_admin", "owner", "manager", "viewer")
    ),
    settings: Settings = Depends(get_app_settings),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, str]:
    client_ip = extract_client_ip(request, settings)
    auth_service.change_password(
        user_id=principal.user_id,
        email=principal.email,
        current_password=payload.current_password,
        new_password=payload.new_password,
        request_id=request_id_ctx.get(),
        ip_address=client_ip,
    )
    return {"status": "password_updated"}


@router.get("/me", response_model=MeResponse)
def me(
    principal: SessionPrincipal = Depends(get_current_principal),
    repo: AuthRepository = Depends(get_auth_repo),
) -> MeResponse:
    memberships = (
        [] if principal.is_platform_admin else repo.get_user_memberships(principal.user_id)
    )
    return MeResponse(
        user_id=principal.user_id,
        email=principal.email,
        full_name=principal.full_name,
        is_platform_admin=principal.is_platform_admin,
        active_restaurant_id=principal.active_restaurant_id,
        role=principal.role,
        memberships=[m for m in memberships if m.status == "active"],
    )
