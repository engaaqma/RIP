"""Centralized FastAPI RBAC, session validation, and subscription-ready guards (API-12, API-13)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from arq import create_pool
from fastapi import Depends, Header, Request

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.security import JwtService, PasswordService, hash_sha256
from ai_service_fastapi.app.db.etl_repository import OracleEtlRepository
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
from ai_service_fastapi.app.services.storage import LocalStorageBackend, StorageBackend
from ai_service_fastapi.app.workers.sales_etl_worker import _redis_settings_from_url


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


def get_etl_repo(request: Request) -> OracleEtlRepository:
    override = getattr(request.app.state, "etl_repo", None)
    if override is not None:
        return override  # type: ignore[no-any-return]
    return OracleEtlRepository(get_oracle_pool(request))


def get_storage_backend(request: Request) -> StorageBackend:
    override = getattr(request.app.state, "storage_backend", None)
    if override is not None:
        return override  # type: ignore[no-any-return]
    cfg: Settings = get_app_settings(request)
    return LocalStorageBackend(cfg.upload_storage_dir)


def get_job_enqueuer(request: Request) -> Any:
    override = getattr(request.app.state, "job_enqueuer", None)
    if override is not None:
        return override
    cfg: Settings = get_app_settings(request)

    async def _enqueue(func_name: str, *args: Any) -> str | None:
        redis_pool = await create_pool(_redis_settings_from_url(cfg.redis_url))
        try:
            job = await redis_pool.enqueue_job(func_name, *args)
            return str(job.job_id) if job is not None else None
        finally:
            await redis_pool.close()

    return _enqueue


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


def require_read_access(
    principal: SessionPrincipal = Depends(get_current_principal),
) -> SessionPrincipal:
    """Read guard (API-13): allows active users in Stage 3; enforces subscription in Stage 10."""
    return principal


def require_write_access(
    principal: SessionPrincipal = Depends(get_current_principal),
) -> SessionPrincipal:
    """Write guard (API-13): allows active users in Stage 3; blocks expired in Stage 10."""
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
