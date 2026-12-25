"""Tenant-scoped security resources: branches, memberships, integration keys, audit logs."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.logging import request_id_ctx
from ai_service_fastapi.app.core.security import generate_integration_api_key
from ai_service_fastapi.app.db.repository import AuthRepository, SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    IntegrationPrincipal,
    get_auth_repo,
    require_integration_scope,
    require_read_access,
    require_role,
    require_write_access,
)
from ai_service_fastapi.app.schemas.auth import (
    AuditLogItem,
    BranchCreateRequest,
    BranchResponse,
    IntegrationKeyCreateRequest,
    IntegrationKeyCreateResponse,
    IntegrationKeySummary,
    MembershipResponse,
)

router = APIRouter(prefix="/api/v1", tags=["tenant-security"])


@router.get("/branches", response_model=list[BranchResponse])
def list_branches(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    repo: AuthRepository = Depends(get_auth_repo),
) -> list[BranchResponse]:
    return repo.list_branches(principal.session_id, limit, offset)


@router.post("/branches", response_model=BranchResponse, status_code=201)
def create_branch(
    payload: BranchCreateRequest,
    principal: SessionPrincipal = Depends(require_role("owner")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    repo: AuthRepository = Depends(get_auth_repo),
) -> BranchResponse:
    assert principal.active_restaurant_id is not None
    branch = repo.create_branch(
        principal.session_id,
        principal.active_restaurant_id,
        payload.name_ar,
        payload.name_en,
    )
    repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="BRANCH_CREATED",
        target_type="branch",
        target_id=str(branch.id),
        metadata={"name_ar": payload.name_ar},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return branch


@router.get("/memberships", response_model=list[MembershipResponse])
def list_memberships(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    repo: AuthRepository = Depends(get_auth_repo),
) -> list[MembershipResponse]:
    return repo.list_memberships(principal.session_id, limit, offset)


@router.get("/integration-keys", response_model=list[IntegrationKeySummary])
def list_integration_keys(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    repo: AuthRepository = Depends(get_auth_repo),
) -> list[IntegrationKeySummary]:
    return repo.list_integration_keys(principal.session_id, limit, offset)


@router.post("/integration-keys", response_model=IntegrationKeyCreateResponse, status_code=201)
def create_integration_key(
    payload: IntegrationKeyCreateRequest,
    principal: SessionPrincipal = Depends(require_role("owner")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    repo: AuthRepository = Depends(get_auth_repo),
) -> IntegrationKeyCreateResponse:
    """Issue a >= 256-bit scoped integration API key shown once (AUT-15)."""
    assert principal.active_restaurant_id is not None
    plaintext, prefix, key_hash = generate_integration_api_key()
    key_id = repo.create_integration_key(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        name=payload.name,
        key_prefix=prefix,
        key_hash=key_hash,
        scopes=list(payload.scopes),
    )
    repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="INTEGRATION_KEY_ISSUED",
        target_type="integration_client",
        target_id=str(key_id),
        metadata={"scopes": payload.scopes},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return IntegrationKeyCreateResponse(
        id=key_id,
        restaurant_id=principal.active_restaurant_id,
        name=payload.name,
        key_prefix=prefix,
        api_key=plaintext,
        scopes=payload.scopes,
    )


@router.delete("/integration-keys/{key_id}")
def revoke_integration_key(
    key_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    repo: AuthRepository = Depends(get_auth_repo),
) -> dict[str, str]:
    assert principal.active_restaurant_id is not None
    revoked = repo.revoke_integration_key(principal.session_id, key_id)
    if not revoked:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="مفتاح التكامل غير موجود أو تم إبطاله مسبقاً.",
            message_en="Integration key not found or already revoked.",
        )
    repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="INTEGRATION_KEY_REVOKED",
        target_type="integration_client",
        target_id=str(key_id),
        metadata=None,
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return {"status": "revoked"}


@router.get("/audit-logs", response_model=list[AuditLogItem])
def list_audit_logs(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner", "platform_admin")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    repo: AuthRepository = Depends(get_auth_repo),
) -> list[AuditLogItem]:
    return repo.list_audit_logs(principal.session_id, limit, offset)


@router.get("/integrations/auth-verify")
def verify_integration_access(
    integration: IntegrationPrincipal = Depends(require_integration_scope("sales")),
) -> dict[str, str | list[str]]:
    """Minimal Stage 3 verification endpoint for scoped integration API keys (AUT-15)."""
    return {
        "client_id": str(integration.client_id),
        "restaurant_id": str(integration.restaurant_id),
        "scopes": integration.scopes,
    }
