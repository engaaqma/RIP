"""Auth & security repository abstraction + Oracle PL/SQL implementation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

import oracledb

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import raw16_to_uuid, uuid7, uuid_to_raw16
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.schemas.auth import (
    AuditLogItem,
    BranchResponse,
    IntegrationKeySummary,
    MembershipResponse,
    MembershipSummary,
    RoleType,
    TenantRoleType,
)


@dataclass
class LoginCandidate:
    user_id: UUID
    email: str
    full_name: str
    password_hash: str
    is_platform_admin: bool
    is_active: bool
    must_change_password: bool
    failed_attempts: int
    locked_until: datetime | None


@dataclass
class RefreshSessionRecord:
    session_id: UUID
    user_id: UUID
    active_restaurant_id: UUID | None
    family_id: UUID
    is_rotated: bool
    revoked_at: datetime | None
    revoke_reason: str | None
    expires_at: datetime
    is_platform_admin: bool
    user_active: bool
    restaurant_status: str | None


@dataclass
class SessionPrincipal:
    session_id: UUID
    user_id: UUID
    email: str
    full_name: str
    is_platform_admin: bool
    active_restaurant_id: UUID | None
    role: RoleType | None


@dataclass
class IntegrationClientRecord:
    client_id: UUID
    restaurant_id: UUID
    scopes: list[str]
    is_active: bool
    revoked_at: datetime | None
    restaurant_status: str


class AuthRepository(Protocol):
    def get_login_candidate(self, email: str) -> LoginCandidate | None: ...
    def record_login_failure(
        self, user_id: UUID, failed_attempts: int, locked_until: datetime | None
    ) -> None: ...
    def record_login_success(self, user_id: UUID) -> None: ...
    def update_password_hash(self, user_id: UUID, password_hash: str) -> None: ...
    def get_user_memberships(self, user_id: UUID) -> list[MembershipSummary]: ...
    def create_session(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        active_restaurant_id: UUID | None,
        refresh_hash: str,
        family_id: UUID,
        expires_at: datetime,
    ) -> None: ...
    def get_refresh_session(self, refresh_hash: str) -> RefreshSessionRecord | None: ...
    def rotate_session(
        self,
        *,
        old_session_id: UUID,
        new_session_id: UUID,
        user_id: UUID,
        active_restaurant_id: UUID | None,
        new_refresh_hash: str,
        family_id: UUID,
        expires_at: datetime,
    ) -> None: ...
    def revoke_session_by_id(self, session_id: UUID, reason: str) -> None: ...
    def revoke_token_family(self, family_id: UUID, reason: str) -> None: ...
    def switch_session_restaurant(
        self, session_id: UUID, user_id: UUID, new_restaurant_id: UUID
    ) -> TenantRoleType: ...
    def validate_session_and_get_principal(self, session_id: UUID) -> SessionPrincipal: ...
    def create_restaurant_with_owner(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        name_ar: str,
        name_en: str | None,
        timezone_name: str,
        base_currency: str,
        cutoff_hour: int,
        owner_user_id: UUID,
        owner_email: str,
        owner_name: str,
        owner_hash: str,
        membership_id: UUID,
        actor_user_id: UUID,
        request_id: str,
    ) -> None: ...
    def suspend_user(
        self, *, session_id: UUID, target_user_id: UUID, actor_user_id: UUID, request_id: str
    ) -> None: ...
    def suspend_restaurant(
        self, *, session_id: UUID, restaurant_id: UUID, actor_user_id: UUID, request_id: str
    ) -> None: ...
    def verify_integration_key(self, key_hash: str) -> IntegrationClientRecord | None: ...
    def insert_audit_log(
        self,
        *,
        restaurant_id: UUID | None,
        actor_user_id: UUID | None,
        event_type: str,
        target_type: str | None,
        target_id: str | None,
        metadata: dict[str, Any] | None,
        request_id: str,
        ip_address: str | None,
    ) -> None: ...
    def list_branches(self, session_id: UUID, limit: int, offset: int) -> list[BranchResponse]: ...
    def create_branch(
        self, session_id: UUID, restaurant_id: UUID, name_ar: str, name_en: str | None
    ) -> BranchResponse: ...
    def list_memberships(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[MembershipResponse]: ...
    def create_integration_key(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        name: str,
        key_prefix: str,
        key_hash: str,
        scopes: list[str],
    ) -> UUID: ...
    def list_integration_keys(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[IntegrationKeySummary]: ...
    def revoke_integration_key(self, session_id: UUID, key_id: UUID) -> bool: ...
    def list_audit_logs(self, session_id: UUID, limit: int, offset: int) -> list[AuditLogItem]: ...


class OracleAuthRepository:
    """Oracle implementation calling pkg_ctx / pkg_auth and secured v_* views."""

    def __init__(self, pool_manager: OraclePoolManager) -> None:
        self._pool = pool_manager

    def get_login_candidate(self, email: str) -> LoginCandidate | None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                p_uid = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_name = cur.var(oracledb.DB_TYPE_NVARCHAR, 150)
                p_hash = cur.var(oracledb.DB_TYPE_VARCHAR, 255)
                p_admin = cur.var(oracledb.DB_TYPE_NUMBER)
                p_active = cur.var(oracledb.DB_TYPE_NUMBER)
                p_mcp = cur.var(oracledb.DB_TYPE_NUMBER)
                p_fails = cur.var(oracledb.DB_TYPE_NUMBER)
                p_locked = cur.var(oracledb.DB_TYPE_TIMESTAMP_TZ)
                p_found = cur.var(oracledb.DB_TYPE_NUMBER)
                cur.callproc(
                    "RIP_OWNER.pkg_auth.get_login_candidate",
                    [
                        email.strip().lower(),
                        p_uid,
                        p_name,
                        p_hash,
                        p_admin,
                        p_active,
                        p_mcp,
                        p_fails,
                        p_locked,
                        p_found,
                    ],
                )
                if int(p_found.getvalue() or 0) != 1:
                    return None
                return LoginCandidate(
                    user_id=raw16_to_uuid(p_uid.getvalue()),
                    email=email.strip().lower(),
                    full_name=str(p_name.getvalue() or ""),
                    password_hash=str(p_hash.getvalue() or ""),
                    is_platform_admin=int(p_admin.getvalue() or 0) == 1,
                    is_active=int(p_active.getvalue() or 0) == 1,
                    must_change_password=int(p_mcp.getvalue() or 0) == 1,
                    failed_attempts=int(p_fails.getvalue() or 0),
                    locked_until=p_locked.getvalue(),
                )

    def record_login_failure(
        self, user_id: UUID, failed_attempts: int, locked_until: datetime | None
    ) -> None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.record_login_failure",
                    [uuid_to_raw16(user_id), failed_attempts, locked_until],
                )
            conn.commit()

    def record_login_success(self, user_id: UUID) -> None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                cur.callproc("RIP_OWNER.pkg_auth.record_login_success", [uuid_to_raw16(user_id)])
            conn.commit()

    def update_password_hash(self, user_id: UUID, password_hash: str) -> None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.update_password_hash",
                    [uuid_to_raw16(user_id), password_hash],
                )
            conn.commit()

    def get_user_memberships(self, user_id: UUID) -> list[MembershipSummary]:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                out_cur = cur.var(oracledb.CURSOR)
                cur.callproc(
                    "RIP_OWNER.pkg_auth.get_user_memberships",
                    [uuid_to_raw16(user_id), out_cur],
                )
                ref_cur = out_cur.getvalue()
                rows = ref_cur.fetchall() if ref_cur is not None else []
                return [
                    MembershipSummary(
                        restaurant_id=raw16_to_uuid(r[0]),
                        name_ar=str(r[1]),
                        name_en=str(r[2]) if r[2] is not None else None,
                        role=str(r[3]),  # type: ignore[arg-type]
                        status=str(r[4]),
                    )
                    for r in rows
                ]

    def create_session(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        active_restaurant_id: UUID | None,
        refresh_hash: str,
        family_id: UUID,
        expires_at: datetime,
    ) -> None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.create_session",
                    [
                        uuid_to_raw16(session_id),
                        uuid_to_raw16(user_id),
                        uuid_to_raw16(active_restaurant_id) if active_restaurant_id else None,
                        refresh_hash,
                        uuid_to_raw16(family_id),
                        expires_at,
                    ],
                )
            conn.commit()

    def get_refresh_session(self, refresh_hash: str) -> RefreshSessionRecord | None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                p_sid = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_uid = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_rid = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_fam = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_rot = cur.var(oracledb.DB_TYPE_NUMBER)
                p_rev_at = cur.var(oracledb.DB_TYPE_TIMESTAMP_TZ)
                p_rev_rsn = cur.var(oracledb.DB_TYPE_VARCHAR, 32)
                p_exp = cur.var(oracledb.DB_TYPE_TIMESTAMP_TZ)
                p_adm = cur.var(oracledb.DB_TYPE_NUMBER)
                p_uact = cur.var(oracledb.DB_TYPE_NUMBER)
                p_rst = cur.var(oracledb.DB_TYPE_VARCHAR, 20)
                p_found = cur.var(oracledb.DB_TYPE_NUMBER)
                cur.callproc(
                    "RIP_OWNER.pkg_auth.get_refresh_session",
                    [
                        refresh_hash,
                        p_sid,
                        p_uid,
                        p_rid,
                        p_fam,
                        p_rot,
                        p_rev_at,
                        p_rev_rsn,
                        p_exp,
                        p_adm,
                        p_uact,
                        p_rst,
                        p_found,
                    ],
                )
                if int(p_found.getvalue() or 0) != 1:
                    return None
                rid_val = p_rid.getvalue()
                return RefreshSessionRecord(
                    session_id=raw16_to_uuid(p_sid.getvalue()),
                    user_id=raw16_to_uuid(p_uid.getvalue()),
                    active_restaurant_id=raw16_to_uuid(rid_val) if rid_val else None,
                    family_id=raw16_to_uuid(p_fam.getvalue()),
                    is_rotated=int(p_rot.getvalue() or 0) == 1,
                    revoked_at=p_rev_at.getvalue(),
                    revoke_reason=p_rev_rsn.getvalue(),
                    expires_at=p_exp.getvalue(),
                    is_platform_admin=int(p_adm.getvalue() or 0) == 1,
                    user_active=int(p_uact.getvalue() or 0) == 1,
                    restaurant_status=p_rst.getvalue(),
                )

    def rotate_session(
        self,
        *,
        old_session_id: UUID,
        new_session_id: UUID,
        user_id: UUID,
        active_restaurant_id: UUID | None,
        new_refresh_hash: str,
        family_id: UUID,
        expires_at: datetime,
    ) -> None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.rotate_session",
                    [
                        uuid_to_raw16(old_session_id),
                        uuid_to_raw16(new_session_id),
                        uuid_to_raw16(user_id),
                        uuid_to_raw16(active_restaurant_id) if active_restaurant_id else None,
                        new_refresh_hash,
                        uuid_to_raw16(family_id),
                        expires_at,
                    ],
                )
            conn.commit()

    def revoke_session_by_id(self, session_id: UUID, reason: str) -> None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.revoke_session_by_id",
                    [uuid_to_raw16(session_id), reason],
                )
            conn.commit()

    def revoke_token_family(self, family_id: UUID, reason: str) -> None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.revoke_token_family",
                    [uuid_to_raw16(family_id), reason],
                )
            conn.commit()

    def switch_session_restaurant(
        self, session_id: UUID, user_id: UUID, new_restaurant_id: UUID
    ) -> TenantRoleType:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                p_role = cur.var(oracledb.DB_TYPE_VARCHAR, 20)
                try:
                    cur.callproc(
                        "RIP_OWNER.pkg_auth.switch_session_restaurant",
                        [
                            uuid_to_raw16(session_id),
                            uuid_to_raw16(user_id),
                            uuid_to_raw16(new_restaurant_id),
                            p_role,
                        ],
                    )
                except oracledb.Error as exc:
                    msg = str(exc)
                    if "ORA-20403" in msg or "FORBIDDEN" in msg:
                        raise AppError(
                            status_code=403,
                            code="FORBIDDEN",
                            message_ar="?? ???? ????? ???? ?????? ???????.",
                            message_en="No active membership for target restaurant.",
                        ) from exc
                    if "ORA-20401" in msg or "UNAUTHORIZED" in msg:
                        raise AppError(
                            status_code=401,
                            code="UNAUTHORIZED",
                            message_ar="?????? ??? ????? ?? ??????.",
                            message_en="Session is invalid or expired.",
                        ) from exc
                    raise
            conn.commit()
            return str(p_role.getvalue())  # type: ignore[return-value]

    def validate_session_and_get_principal(self, session_id: UUID) -> SessionPrincipal:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                p_uid = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_email = cur.var(oracledb.DB_TYPE_VARCHAR, 320)
                p_name = cur.var(oracledb.DB_TYPE_NVARCHAR, 150)
                p_adm = cur.var(oracledb.DB_TYPE_NUMBER)
                p_rid = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_role = cur.var(oracledb.DB_TYPE_VARCHAR, 20)
                cur.callproc(
                    "RIP_OWNER.pkg_auth.get_session_principal",
                    [uuid_to_raw16(session_id), p_uid, p_email, p_name, p_adm, p_rid, p_role],
                )
                rid_val = p_rid.getvalue()
                role_val = p_role.getvalue()
                return SessionPrincipal(
                    session_id=session_id,
                    user_id=raw16_to_uuid(p_uid.getvalue()),
                    email=str(p_email.getvalue()),
                    full_name=str(p_name.getvalue()),
                    is_platform_admin=int(p_adm.getvalue() or 0) == 1,
                    active_restaurant_id=raw16_to_uuid(rid_val) if rid_val else None,
                    role=str(role_val) if role_val else None,  # type: ignore[arg-type]
                )

    def create_restaurant_with_owner(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        name_ar: str,
        name_en: str | None,
        timezone_name: str,
        base_currency: str,
        cutoff_hour: int,
        owner_user_id: UUID,
        owner_email: str,
        owner_name: str,
        owner_hash: str,
        membership_id: UUID,
        actor_user_id: UUID,
        request_id: str,
    ) -> None:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.create_restaurant_with_owner",
                    [
                        uuid_to_raw16(restaurant_id),
                        name_ar,
                        name_en,
                        timezone_name,
                        base_currency,
                        cutoff_hour,
                        uuid_to_raw16(owner_user_id),
                        owner_email,
                        owner_name,
                        owner_hash,
                        uuid_to_raw16(membership_id),
                        uuid_to_raw16(actor_user_id),
                        request_id,
                    ],
                )
            conn.commit()

    def suspend_user(
        self, *, session_id: UUID, target_user_id: UUID, actor_user_id: UUID, request_id: str
    ) -> None:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.suspend_user_and_revoke_sessions",
                    [
                        uuid_to_raw16(target_user_id),
                        uuid_to_raw16(actor_user_id),
                        request_id,
                    ],
                )
            conn.commit()

    def suspend_restaurant(
        self, *, session_id: UUID, restaurant_id: UUID, actor_user_id: UUID, request_id: str
    ) -> None:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.suspend_restaurant_and_revoke",
                    [
                        uuid_to_raw16(restaurant_id),
                        uuid_to_raw16(actor_user_id),
                        request_id,
                    ],
                )
            conn.commit()

    def verify_integration_key(self, key_hash: str) -> IntegrationClientRecord | None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                p_cid = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_rid = cur.var(oracledb.DB_TYPE_RAW, 16)
                p_scopes = cur.var(oracledb.DB_TYPE_CLOB)
                p_active = cur.var(oracledb.DB_TYPE_NUMBER)
                p_rev_at = cur.var(oracledb.DB_TYPE_TIMESTAMP_TZ)
                p_rst = cur.var(oracledb.DB_TYPE_VARCHAR, 20)
                p_found = cur.var(oracledb.DB_TYPE_NUMBER)
                cur.callproc(
                    "RIP_OWNER.pkg_auth.verify_integration_key",
                    [key_hash, p_cid, p_rid, p_scopes, p_active, p_rev_at, p_rst, p_found],
                )
                if int(p_found.getvalue() or 0) != 1:
                    return None
                scopes_raw = p_scopes.getvalue()
                scopes_str = scopes_raw.read() if hasattr(scopes_raw, "read") else str(scopes_raw)
                conn.commit()
                return IntegrationClientRecord(
                    client_id=raw16_to_uuid(p_cid.getvalue()),
                    restaurant_id=raw16_to_uuid(p_rid.getvalue()),
                    scopes=list(json.loads(scopes_str)),
                    is_active=int(p_active.getvalue() or 0) == 1,
                    revoked_at=p_rev_at.getvalue(),
                    restaurant_status=str(p_rst.getvalue()),
                )

    def insert_audit_log(
        self,
        *,
        restaurant_id: UUID | None,
        actor_user_id: UUID | None,
        event_type: str,
        target_type: str | None,
        target_id: str | None,
        metadata: dict[str, Any] | None,
        request_id: str,
        ip_address: str | None,
    ) -> None:
        with self._pool.acquire_app_connection() as conn:
            with conn.cursor() as cur:
                cur.callproc(
                    "RIP_OWNER.pkg_auth.insert_audit_log",
                    [
                        uuid_to_raw16(restaurant_id) if restaurant_id else None,
                        uuid_to_raw16(actor_user_id) if actor_user_id else None,
                        event_type,
                        target_type,
                        target_id,
                        json.dumps(metadata, ensure_ascii=False) if metadata is not None else None,
                        request_id,
                        ip_address,
                    ],
                )
            conn.commit()

    def list_branches(self, session_id: UUID, limit: int, offset: int) -> list[BranchResponse]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, name_ar, name_en, is_active
                    FROM RIP_OWNER.v_branches
                    ORDER BY created_at DESC
                    OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                    """,
                    {"off": offset, "lim": limit},
                )
                return [
                    BranchResponse(
                        id=raw16_to_uuid(r[0]),
                        restaurant_id=raw16_to_uuid(r[1]),
                        name_ar=str(r[2]),
                        name_en=str(r[3]) if r[3] is not None else None,
                        is_active=int(r[4]) == 1,
                    )
                    for r in cur.fetchall()
                ]

    def create_branch(
        self, session_id: UUID, restaurant_id: UUID, name_ar: str, name_en: str | None
    ) -> BranchResponse:
        branch_id = uuid7()
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_branches (
                        id, restaurant_id, name_ar, name_en, is_active
                    )
                    VALUES (:bid, :rid, :nar, :nen, 1)
                    """,
                    {
                        "bid": uuid_to_raw16(branch_id),
                        "rid": uuid_to_raw16(restaurant_id),
                        "nar": name_ar,
                        "nen": name_en,
                    },
                )
            conn.commit()
        return BranchResponse(
            id=branch_id,
            restaurant_id=restaurant_id,
            name_ar=name_ar,
            name_en=name_en,
            is_active=True,
        )

    def list_memberships(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[MembershipResponse]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, user_id, role, is_active
                    FROM RIP_OWNER.v_restaurant_memberships
                    ORDER BY created_at DESC
                    OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                    """,
                    {"off": offset, "lim": limit},
                )
                return [
                    MembershipResponse(
                        id=raw16_to_uuid(r[0]),
                        restaurant_id=raw16_to_uuid(r[1]),
                        user_id=raw16_to_uuid(r[2]),
                        role=str(r[3]),  # type: ignore[arg-type]
                        is_active=int(r[4]) == 1,
                    )
                    for r in cur.fetchall()
                ]

    def create_integration_key(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        name: str,
        key_prefix: str,
        key_hash: str,
        scopes: list[str],
    ) -> UUID:
        key_id = uuid7()
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_integration_clients (
                        id, restaurant_id, name, key_prefix, key_hash, scopes_json, is_active
                    ) VALUES (:kid, :rid, :name, :pfx, :khash, :scopes, 1)
                    """,
                    {
                        "kid": uuid_to_raw16(key_id),
                        "rid": uuid_to_raw16(restaurant_id),
                        "name": name,
                        "pfx": key_prefix,
                        "khash": key_hash,
                        "scopes": json.dumps(scopes),
                    },
                )
            conn.commit()
        return key_id

    def list_integration_keys(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[IntegrationKeySummary]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, name, key_prefix, scopes_json,
                           is_active, revoked_at, last_used_at
                    FROM RIP_OWNER.v_integration_clients
                    ORDER BY created_at DESC
                    OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                    """,
                    {"off": offset, "lim": limit},
                )
                items: list[IntegrationKeySummary] = []
                for r in cur.fetchall():
                    raw_scopes = r[4].read() if hasattr(r[4], "read") else str(r[4])
                    items.append(
                        IntegrationKeySummary(
                            id=raw16_to_uuid(r[0]),
                            restaurant_id=raw16_to_uuid(r[1]),
                            name=str(r[2]),
                            key_prefix=str(r[3]),
                            scopes=list(json.loads(raw_scopes)),
                            is_active=int(r[5]) == 1,
                            revoked_at=r[6],
                            last_used_at=r[7],
                        )
                    )
                return items

    def revoke_integration_key(self, session_id: UUID, key_id: UUID) -> bool:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE RIP_OWNER.v_integration_clients
                    SET is_active  = 0,
                        revoked_at = SYSTIMESTAMP,
                        updated_at = SYSTIMESTAMP
                    WHERE id = :kid
                      AND revoked_at IS NULL
                    """,
                    {"kid": uuid_to_raw16(key_id)},
                )
                updated = bool(cur.rowcount and cur.rowcount > 0)
            conn.commit()
        return updated

    def list_audit_logs(self, session_id: UUID, limit: int, offset: int) -> list[AuditLogItem]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, actor_user_id, event_type,
                           target_type, target_id, request_id, created_at
                    FROM RIP_OWNER.v_audit_logs
                    ORDER BY created_at DESC
                    OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                    """,
                    {"off": offset, "lim": limit},
                )
                return [
                    AuditLogItem(
                        id=raw16_to_uuid(r[0]),
                        restaurant_id=raw16_to_uuid(r[1]) if r[1] else None,
                        actor_user_id=raw16_to_uuid(r[2]) if r[2] else None,
                        event_type=str(r[3]),
                        target_type=str(r[4]) if r[4] else None,
                        target_id=str(r[5]) if r[5] else None,
                        request_id=str(r[6]),
                        created_at=r[7],
                    )
                    for r in cur.fetchall()
                ]
