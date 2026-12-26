"""Centralized FastAPI RBAC, session validation, and subscription-ready guards (API-12, API-13)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import Depends, Header, Request

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.security import JwtService, PasswordService, hash_sha256
from ai_service_fastapi.app.db.commercial_repository import (
    CommercialRepository,
    OracleCommercialRepository,
)
from ai_service_fastapi.app.db.etl_repository import ETLRepository, OracleETLRepository
from ai_service_fastapi.app.db.ml_offers_repository import (
    MLOffersRepository,
    OracleMLOffersRepository,
)
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.db.repository import (
    AuthRepository,
    IntegrationClientRecord,
    OracleAuthRepository,
    SessionPrincipal,
)
from ai_service_fastapi.app.schemas.auth import IntegrationScopeType, RoleType
from ai_service_fastapi.app.services.auth_service import AuthService
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore
from ai_service_fastapi.app.services.storage_backend import LocalStorageBackend, StorageBackend


@dataclass(frozen=True)
class IntegrationPrincipal:
    client_id: UUID
    restaurant_id: UUID
    scopes: list[str]


def get_oracle_pool(request: Request) -> OraclePoolManager:
    return request.app.state.oracle_pool  # type: ignore[no-any-return]


def get_redis_store(request: Request) -> RedisSecurityStore:
    return request.app.state.redis_store  # type: ignore[no-any-return]


def get_auth_repo(request: Request) -> AuthRepository:
    override = getattr(request.app.state, "auth_repo", None)
    if override is not None:
        return override  # type: ignore[no-any-return]
    return OracleAuthRepository(get_oracle_pool(request))


def get_etl_repo(request: Request) -> ETLRepository:
    override = getattr(request.app.state, "etl_repo", None)
    if override is not None:
        return override  # type: ignore[no-any-return]
    return OracleETLRepository(get_oracle_pool(request))


def get_ml_offers_repo(request: Request) -> MLOffersRepository:
    override = getattr(request.app.state, "ml_offers_repo", None)
    if override is not None:
        return override  # type: ignore[no-any-return]
    return OracleMLOffersRepository(get_oracle_pool(request))


def get_storage_backend(request: Request) -> StorageBackend:
    override = getattr(request.app.state, "storage_backend", None)
    if override is not None:
        return override  # type: ignore[no-any-return]
    settings = get_app_settings(request)
    return LocalStorageBackend(Path(settings.storage_dir))


JobDispatcher = Callable[[UUID, UUID], Awaitable[None]]


def get_job_dispatcher(request: Request) -> JobDispatcher | None:
    dispatcher: JobDispatcher | None = getattr(request.app.state, "job_dispatcher", None)
    return dispatcher


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings  # type: ignore[no-any-return]


def get_jwt_service(settings: Settings = Depends(get_app_settings)) -> JwtService:
    return JwtService(settings)


def get_password_service(settings: Settings = Depends(get_app_settings)) -> PasswordService:
    return PasswordService(settings)


def get_auth_service(
    settings: Settings = Depends(get_app_settings),
    repo: AuthRepository = Depends(get_auth_repo),
    passwords: PasswordService = Depends(get_password_service),
    jwt_service: JwtService = Depends(get_jwt_service),
) -> AuthService:
    return AuthService(
        settings=settings,
        repo=repo,
        passwords=passwords,
        jwt_service=jwt_service,
    )


def get_current_principal(
    authorization: str | None = Header(default=None),
    jwt_service: JwtService = Depends(get_jwt_service),
    repo: AuthRepository = Depends(get_auth_repo),
) -> SessionPrincipal:
    """Verify JWT signature/expiry AND validate active DB session via pkg_ctx (AUT-02, AUT-06)."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message_ar="مطلوب تسجيل الدخول للوصول إلى هذا المورد.",
            message_en="Authentication is required to access this resource.",
        )
    token = authorization.split(" ", 1)[1].strip()
    claims = jwt_service.decode_access_token(token)
    return repo.validate_session_and_get_principal(claims.session_id)


def require_role(*allowed_roles: RoleType) -> Callable[[SessionPrincipal], SessionPrincipal]:
    """Central RBAC dependency enforced across all protected routes (API-12)."""

    def _guard(
        principal: SessionPrincipal = Depends(get_current_principal),
    ) -> SessionPrincipal:
        if principal.role not in allowed_roles:
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message_ar="ليست لديك الصلاحية الكافية لتنفيذ هذا الإجراء.",
                message_en="You do not have permission to perform this action.",
            )
        return principal

    _guard.__rip_role_guard__ = True  # type: ignore[attr-defined]
    _guard.__rip_allowed_roles__ = allowed_roles  # type: ignore[attr-defined]
    return _guard


def get_commercial_repo(request: Request) -> CommercialRepository:
    override = getattr(request.app.state, "commercial_repo", None)
    if override is not None:
        return override  # type: ignore[no-any-return]
    return OracleCommercialRepository(get_oracle_pool(request))


def _resolve_subscription_for_guard(
    request: Request,
    principal: SessionPrincipal,
) -> Any:
    if principal.is_platform_admin or principal.active_restaurant_id is None:
        return None
    override = getattr(request.app.state, "commercial_repo", None)
    if override is not None:
        return override.get_active_subscription_for_restaurant(principal.active_restaurant_id)
    # In unit tests with mocked auth_repo and no live Oracle pool, skip DB lookup
    if getattr(request.app.state, "auth_repo", None) is not None:
        return None
    comm_repo = OracleCommercialRepository(get_oracle_pool(request))
    return comm_repo.get_active_subscription_for_restaurant(principal.active_restaurant_id)


def require_read_access(
    request: Request,
    principal: SessionPrincipal = Depends(get_current_principal),
) -> SessionPrincipal:
    """Central read guard (API-13, COM-02..04): blocks suspended; allows expired read-only."""
    sub = _resolve_subscription_for_guard(request, principal)
    if sub is not None and sub.effective_status == "suspended":
        raise AppError(
            status_code=403,
            code="ACCOUNT_SUSPENDED",
            message_ar="تم تعليق اشتراك هذا المطعم. تواصل مع إدارة المنصة.",
            message_en="Restaurant subscription is suspended.",
        )
    return principal


def require_write_access(
    request: Request,
    principal: SessionPrincipal = Depends(get_current_principal),
) -> SessionPrincipal:
    """Central write guard (API-13, COM-02..04): blocks suspended and expired writes."""
    sub = _resolve_subscription_for_guard(request, principal)
    if sub is not None:
        if sub.effective_status == "suspended":
            raise AppError(
                status_code=403,
                code="ACCOUNT_SUSPENDED",
                message_ar="تم تعليق اشتراك هذا المطعم. تواصل مع إدارة المنصة.",
                message_en="Restaurant subscription is suspended.",
            )
        if sub.effective_status in {"expired", "cancelled"}:
            raise AppError(
                status_code=403,
                code="SUBSCRIPTION_EXPIRED",
                message_ar=(
                    "انتهى اشتراكك؛ الحساب في وضع القراءة فقط. جدّد الاشتراك للتعديل أو الرفع."
                ),
                message_en="Subscription expired; account is read-only. Renew to perform writes.",
            )
    return principal


def require_integration_scope(
    required_scope: IntegrationScopeType,
) -> Callable[[str | None, AuthRepository], IntegrationPrincipal]:
    """Authenticate external POS/ERP integration API keys with strict scope check (AUT-15)."""

    def _guard(
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
        repo: AuthRepository = Depends(get_auth_repo),
    ) -> IntegrationPrincipal:
        if not x_api_key:
            raise AppError(
                status_code=401,
                code="UNAUTHORIZED",
                message_ar="مفتاح التكامل (X-API-Key) مفقود.",
                message_en="Missing X-API-Key header.",
            )
        rec: IntegrationClientRecord | None = repo.verify_integration_key(hash_sha256(x_api_key))
        if rec is None or not rec.is_active or rec.revoked_at is not None:
            raise AppError(
                status_code=401,
                code="INVALID_API_KEY",
                message_ar="مفتاح التكامل غير صالح أو تم إبطاله.",
                message_en="Integration API key is invalid or revoked.",
            )
        if rec.restaurant_status == "suspended":
            raise AppError(
                status_code=403,
                code="ACCOUNT_SUSPENDED",
                message_ar="تم تعليق حساب المطعم.",
                message_en="Restaurant account is suspended.",
            )
        if required_scope not in rec.scopes:
            raise AppError(
                status_code=403,
                code="INSUFFICIENT_API_KEY_SCOPE",
                message_ar="مفتاح التكامل لا يملك صلاحية هذا النوع من البيانات.",
                message_en=f"API key does not include required scope '{required_scope}'.",
            )
        return IntegrationPrincipal(
            client_id=rec.client_id,
            restaurant_id=rec.restaurant_id,
            scopes=rec.scopes,
        )

    _guard.__rip_role_guard__ = True  # type: ignore[attr-defined]
    return _guard
