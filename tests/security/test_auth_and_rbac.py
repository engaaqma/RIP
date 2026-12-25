"""Security & RBAC test suite covering AUT-01..15, API-04/05/07/12/14, TEN-06/07."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.core.security import JwtService, PasswordService
from ai_service_fastapi.app.db.repository import (
    IntegrationClientRecord,
    LoginCandidate,
    RefreshSessionRecord,
    SessionPrincipal,
)
from ai_service_fastapi.app.main import create_app
from ai_service_fastapi.app.schemas.auth import (
    AuditLogItem,
    BranchResponse,
    IntegrationKeySummary,
    MembershipResponse,
    MembershipSummary,
    TenantRoleType,
)
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore


class FakeRedis:
    """Minimal in-memory Redis test double."""

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}

    def ping(self) -> bool:
        return True

    def pipeline(self, transaction: bool = True) -> FakeRedisPipeline:
        return FakeRedisPipeline(self)

    def expire(self, key: str, seconds: int) -> None:
        pass

    def get(self, key: str) -> str | None:
        val = self._store.get(key)
        return str(val) if val is not None else None

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self._store[key] = value


class FakeRedisPipeline:
    def __init__(self, parent: FakeRedis) -> None:
        self._parent = parent
        self._ops: list[tuple[str, str]] = []

    def incr(self, key: str) -> None:
        self._ops.append(("incr", key))

    def ttl(self, key: str) -> None:
        self._ops.append(("ttl", key))

    def execute(self) -> list[int]:
        results: list[int] = []
        for op, key in self._ops:
            if op == "incr":
                cur = int(self._parent._store.get(key, 0)) + 1
                self._parent._store[key] = cur
                results.append(cur)
            elif op == "ttl":
                results.append(-1)
        return results


class FailingRedis:
    def ping(self) -> bool:
        raise RedisError("Redis down")

    def pipeline(self, transaction: bool = True) -> Any:
        raise RedisError("Redis down")

    def get(self, key: str) -> Any:
        raise RedisError("Redis down")

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        raise RedisError("Redis down")


@dataclass
class _UserRow:
    id: UUID
    email: str
    full_name: str
    password_hash: str
    is_platform_admin: bool
    is_active: bool = True
    must_change_password: bool = False
    failed_attempts: int = 0
    locked_until: datetime | None = None


@dataclass
class _RestaurantRow:
    id: UUID
    name_ar: str
    name_en: str | None = None
    status: str = "active"


@dataclass
class _MembershipRow:
    id: UUID
    restaurant_id: UUID
    user_id: UUID
    role: TenantRoleType
    is_active: bool = True


@dataclass
class _SessionRow:
    id: UUID
    user_id: UUID
    active_restaurant_id: UUID | None
    refresh_token_hash: str
    family_id: UUID
    expires_at: datetime
    is_rotated: bool = False
    revoked_at: datetime | None = None
    revoke_reason: str | None = None


@dataclass
class _IntegrationKeyRow:
    id: UUID
    restaurant_id: UUID
    name: str
    key_prefix: str
    key_hash: str
    scopes: list[str]
    is_active: bool = True
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None


class InMemoryAuthRepository:
    """In-memory test double mimicking Oracle pkg_ctx/pkg_auth/secured views."""

    def __init__(self) -> None:
        self.users: dict[UUID, _UserRow] = {}
        self.restaurants: dict[UUID, _RestaurantRow] = {}
        self.memberships: list[_MembershipRow] = []
        self.sessions: dict[UUID, _SessionRow] = {}
        self.branches: list[BranchResponse] = []
        self.integration_keys: dict[UUID, _IntegrationKeyRow] = {}
        self.audit_logs: list[AuditLogItem] = []

    def get_login_candidate(self, email: str) -> LoginCandidate | None:
        norm = email.strip().lower()
        for u in self.users.values():
            if u.email == norm:
                return LoginCandidate(
                    user_id=u.id,
                    email=u.email,
                    full_name=u.full_name,
                    password_hash=u.password_hash,
                    is_platform_admin=u.is_platform_admin,
                    is_active=u.is_active,
                    must_change_password=u.must_change_password,
                    failed_attempts=u.failed_attempts,
                    locked_until=u.locked_until,
                )
        return None

    def record_login_failure(
        self, user_id: UUID, failed_attempts: int, locked_until: datetime | None
    ) -> None:
        u = self.users[user_id]
        u.failed_attempts = failed_attempts
        u.locked_until = locked_until

    def record_login_success(self, user_id: UUID) -> None:
        u = self.users[user_id]
        u.failed_attempts = 0
        u.locked_until = None

    def update_password_hash(self, user_id: UUID, password_hash: str) -> None:
        u = self.users[user_id]
        u.password_hash = password_hash
        u.must_change_password = False

    def get_user_memberships(self, user_id: UUID) -> list[MembershipSummary]:
        res: list[MembershipSummary] = []
        for m in self.memberships:
            if m.user_id == user_id and m.is_active:
                r = self.restaurants[m.restaurant_id]
                res.append(
                    MembershipSummary(
                        restaurant_id=r.id,
                        name_ar=r.name_ar,
                        name_en=r.name_en,
                        role=m.role,
                        status=r.status,
                    )
                )
        return res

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
        self.sessions[session_id] = _SessionRow(
            id=session_id,
            user_id=user_id,
            active_restaurant_id=active_restaurant_id,
            refresh_token_hash=refresh_hash,
            family_id=family_id,
            expires_at=expires_at,
        )

    def get_refresh_session(self, refresh_hash: str) -> RefreshSessionRecord | None:
        for s in self.sessions.values():
            if s.refresh_token_hash == refresh_hash:
                u = self.users[s.user_id]
                rst = (
                    self.restaurants[s.active_restaurant_id].status
                    if s.active_restaurant_id
                    else None
                )
                return RefreshSessionRecord(
                    session_id=s.id,
                    user_id=s.user_id,
                    active_restaurant_id=s.active_restaurant_id,
                    family_id=s.family_id,
                    is_rotated=s.is_rotated,
                    revoked_at=s.revoked_at,
                    revoke_reason=s.revoke_reason,
                    expires_at=s.expires_at,
                    is_platform_admin=u.is_platform_admin,
                    user_active=u.is_active,
                    restaurant_status=rst,
                )
        return None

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
        old = self.sessions[old_session_id]
        old.is_rotated = True
        old.revoked_at = datetime.now(UTC)
        old.revoke_reason = "logout"
        self.create_session(
            session_id=new_session_id,
            user_id=user_id,
            active_restaurant_id=active_restaurant_id,
            refresh_hash=new_refresh_hash,
            family_id=family_id,
            expires_at=expires_at,
        )

    def revoke_session_by_id(self, session_id: UUID, reason: str) -> None:
        s = self.sessions.get(session_id)
        if s and s.revoked_at is None:
            s.revoked_at = datetime.now(UTC)
            s.revoke_reason = reason

    def revoke_token_family(self, family_id: UUID, reason: str) -> None:
        now = datetime.now(UTC)
        for s in self.sessions.values():
            if s.family_id == family_id and s.revoked_at is None:
                s.revoked_at = now
                s.revoke_reason = reason

    def switch_session_restaurant(
        self, session_id: UUID, user_id: UUID, new_restaurant_id: UUID
    ) -> TenantRoleType:
        for m in self.memberships:
            if m.user_id == user_id and m.restaurant_id == new_restaurant_id and m.is_active:
                r = self.restaurants[new_restaurant_id]
                if r.status == "suspended":
                    raise AppError(
                        status_code=403,
                        code="ACCOUNT_SUSPENDED",
                        message_ar="المطعم معلق",
                        message_en="Restaurant suspended",
                    )
                self.sessions[session_id].active_restaurant_id = new_restaurant_id
                return m.role
        raise AppError(
            status_code=403,
            code="FORBIDDEN",
            message_ar="لا تملك صلاحية على هذا المطعم",
            message_en="No active membership for target restaurant",
        )

    def validate_session_and_get_principal(self, session_id: UUID) -> SessionPrincipal:
        s = self.sessions.get(session_id)
        if s is None:
            raise AppError(
                status_code=401,
                code="UNAUTHORIZED",
                message_ar="جلسة غير صالحة",
                message_en="Invalid session",
            )
        if s.revoked_at is not None:
            if s.revoke_reason == "suspended":
                raise AppError(
                    status_code=403,
                    code="ACCOUNT_SUSPENDED",
                    message_ar="تم التعليق",
                    message_en="Suspended",
                )
            raise AppError(
                status_code=401,
                code="SESSION_REVOKED",
                message_ar="جلسة ملغاة",
                message_en="Session revoked",
            )
        u = self.users[s.user_id]
        if not u.is_active:
            raise AppError(
                status_code=403,
                code="ACCOUNT_SUSPENDED",
                message_ar="حساب معطل",
                message_en="User disabled",
            )
        if u.is_platform_admin:
            return SessionPrincipal(
                session_id=s.id,
                user_id=u.id,
                email=u.email,
                full_name=u.full_name,
                is_platform_admin=True,
                active_restaurant_id=None,
                role="platform_admin",
            )
        assert s.active_restaurant_id is not None
        r = self.restaurants[s.active_restaurant_id]
        if r.status == "suspended":
            raise AppError(
                status_code=403,
                code="ACCOUNT_SUSPENDED",
                message_ar="مطعم معلق",
                message_en="Restaurant suspended",
            )
        mem = next(m for m in self.memberships if m.user_id == u.id and m.restaurant_id == r.id)
        return SessionPrincipal(
            session_id=s.id,
            user_id=u.id,
            email=u.email,
            full_name=u.full_name,
            is_platform_admin=False,
            active_restaurant_id=r.id,
            role=mem.role,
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
        self.restaurants[restaurant_id] = _RestaurantRow(
            id=restaurant_id, name_ar=name_ar, name_en=name_en
        )
        self.users[owner_user_id] = _UserRow(
            id=owner_user_id,
            email=owner_email,
            full_name=owner_name,
            password_hash=owner_hash,
            is_platform_admin=False,
            must_change_password=True,
        )
        self.memberships.append(
            _MembershipRow(
                id=membership_id,
                restaurant_id=restaurant_id,
                user_id=owner_user_id,
                role="owner",
            )
        )
        self.insert_audit_log(
            restaurant_id=restaurant_id,
            actor_user_id=actor_user_id,
            event_type="RESTAURANT_CREATED",
            target_type="restaurant",
            target_id=str(restaurant_id),
            metadata=None,
            request_id=request_id,
            ip_address=None,
        )

    def suspend_user(
        self, *, session_id: UUID, target_user_id: UUID, actor_user_id: UUID, request_id: str
    ) -> None:
        self.users[target_user_id].is_active = False
        now = datetime.now(UTC)
        for s in self.sessions.values():
            if s.user_id == target_user_id and s.revoked_at is None:
                s.revoked_at = now
                s.revoke_reason = "suspended"

    def suspend_restaurant(
        self, *, session_id: UUID, restaurant_id: UUID, actor_user_id: UUID, request_id: str
    ) -> None:
        self.restaurants[restaurant_id].status = "suspended"
        now = datetime.now(UTC)
        for s in self.sessions.values():
            if s.active_restaurant_id == restaurant_id and s.revoked_at is None:
                s.revoked_at = now
                s.revoke_reason = "suspended"

    def verify_integration_key(self, key_hash: str) -> IntegrationClientRecord | None:
        for row in self.integration_keys.values():
            if row.key_hash == key_hash:
                return IntegrationClientRecord(
                    client_id=row.id,
                    restaurant_id=row.restaurant_id,
                    scopes=row.scopes,
                    is_active=row.is_active,
                    revoked_at=row.revoked_at,
                    restaurant_status=self.restaurants[row.restaurant_id].status,
                )
        return None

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
        self.audit_logs.append(
            AuditLogItem(
                id=uuid7(),
                restaurant_id=restaurant_id,
                actor_user_id=actor_user_id,
                event_type=event_type,
                target_type=target_type,
                target_id=target_id,
                request_id=request_id,
                created_at=datetime.now(UTC),
            )
        )

    def list_branches(self, session_id: UUID, limit: int, offset: int) -> list[BranchResponse]:
        p = self.validate_session_and_get_principal(session_id)
        return [b for b in self.branches if b.restaurant_id == p.active_restaurant_id][
            offset : offset + limit
        ]

    def create_branch(
        self, session_id: UUID, restaurant_id: UUID, name_ar: str, name_en: str | None
    ) -> BranchResponse:
        b = BranchResponse(
            id=uuid7(),
            restaurant_id=restaurant_id,
            name_ar=name_ar,
            name_en=name_en,
            is_active=True,
        )
        self.branches.append(b)
        return b

    def list_memberships(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[MembershipResponse]:
        p = self.validate_session_and_get_principal(session_id)
        return [
            MembershipResponse(
                id=m.id,
                restaurant_id=m.restaurant_id,
                user_id=m.user_id,
                role=m.role,
                is_active=m.is_active,
            )
            for m in self.memberships
            if m.restaurant_id == p.active_restaurant_id
        ][offset : offset + limit]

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
        kid = uuid7()
        self.integration_keys[kid] = _IntegrationKeyRow(
            id=kid,
            restaurant_id=restaurant_id,
            name=name,
            key_prefix=key_prefix,
            key_hash=key_hash,
            scopes=scopes,
        )
        return kid

    def list_integration_keys(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[IntegrationKeySummary]:
        p = self.validate_session_and_get_principal(session_id)
        return [
            IntegrationKeySummary(
                id=k.id,
                restaurant_id=k.restaurant_id,
                name=k.name,
                key_prefix=k.key_prefix,
                scopes=k.scopes,
                is_active=k.is_active,
                revoked_at=k.revoked_at,
                last_used_at=k.last_used_at,
            )
            for k in self.integration_keys.values()
            if k.restaurant_id == p.active_restaurant_id
        ][offset : offset + limit]

    def revoke_integration_key(self, session_id: UUID, key_id: UUID) -> bool:
        p = self.validate_session_and_get_principal(session_id)
        row = self.integration_keys.get(key_id)
        if row is None or row.restaurant_id != p.active_restaurant_id or row.revoked_at is not None:
            return False
        row.is_active = False
        row.revoked_at = datetime.now(UTC)
        return True

    def list_audit_logs(self, session_id: UUID, limit: int, offset: int) -> list[AuditLogItem]:
        p = self.validate_session_and_get_principal(session_id)
        if p.is_platform_admin:
            return [a for a in self.audit_logs if a.restaurant_id is None][offset : offset + limit]
        return [a for a in self.audit_logs if a.restaurant_id == p.active_restaurant_id][
            offset : offset + limit
        ]


def _build_test_env(
    *,
    redis_client: Any | None = None,
    rate_limit_login_max: int = 20,
) -> tuple[TestClient, InMemoryAuthRepository, Settings]:
    settings = Settings(
        jwt_current_kid="v2",
        jwt_secret_v1="v2-super-secret-signing-key-at-least-32-bytes!",
        jwt_previous_keys_json='{"v1": "v1-previous-secret-key-at-least-32-bytes!!"}',
        rate_limit_login_max=rate_limit_login_max,
        argon2_time_cost=1,
        argon2_memory_cost=8192,
        argon2_parallelism=1,
    )
    repo = InMemoryAuthRepository()
    pwd = PasswordService(settings)

    admin_id = uuid7()
    repo.users[admin_id] = _UserRow(
        id=admin_id,
        email="admin@rip.local",
        full_name="Platform Admin",
        password_hash=pwd.hash_password("SuperAdmin#2026!"),
        is_platform_admin=True,
    )

    rest1 = uuid7()
    rest2 = uuid7()
    repo.restaurants[rest1] = _RestaurantRow(id=rest1, name_ar="مطعم الأصالة", name_en="AlAsala")
    repo.restaurants[rest2] = _RestaurantRow(id=rest2, name_ar="مطعم السعادة", name_en="AlSaada")

    owner_id = uuid7()
    repo.users[owner_id] = _UserRow(
        id=owner_id,
        email="owner@rip.local",
        full_name="Owner One",
        password_hash=pwd.hash_password("OwnerStrong#2026!"),
        is_platform_admin=False,
    )
    repo.memberships.append(
        _MembershipRow(id=uuid7(), restaurant_id=rest1, user_id=owner_id, role="owner")
    )
    repo.memberships.append(
        _MembershipRow(id=uuid7(), restaurant_id=rest2, user_id=owner_id, role="manager")
    )

    app = create_app(
        settings=settings,
        redis_store=RedisSecurityStore(redis_client or FakeRedis()),
        auth_repo=repo,
    )
    return TestClient(app), repo, settings


def _iter_api_routes(routes: list[Any]) -> list[APIRoute]:
    collected: list[APIRoute] = []
    for route in routes:
        if isinstance(route, APIRoute):
            collected.append(route)
        elif hasattr(route, "original_router"):
            collected.extend(_iter_api_routes(route.original_router.routes))
    return collected


def test_route_audit_all_mutations_have_central_role_guard() -> None:
    """API-12: Every POST/PUT/PATCH/DELETE route must have require_role or be whitelisted."""
    client, _, _ = _build_test_env()
    whitelist = {"/api/v1/auth/login", "/api/v1/auth/refresh"}
    checked = 0
    for route in _iter_api_routes(client.app.routes):  # type: ignore[union-attr]
        mutating = route.methods & {"POST", "PUT", "PATCH", "DELETE"}
        if not mutating or route.path in whitelist:
            continue
        has_guard = any(
            getattr(dep.call, "__rip_role_guard__", False) for dep in route.dependant.dependencies
        )
        assert has_guard, (
            f"Mutating route {route.path} {mutating} missing central role guard (API-12)"
        )
        checked += 1
    assert checked >= 9


def test_password_policy_and_jwt_kid_rotation() -> None:
    settings = Settings(
        jwt_current_kid="v2",
        jwt_secret_v1="v2-super-secret-signing-key-at-least-32-bytes!",
        jwt_previous_keys_json='{"v1": "v1-previous-secret-key-at-least-32-bytes!!"}',
        argon2_time_cost=1,
        argon2_memory_cost=8192,
        argon2_parallelism=1,
    )
    pwd = PasswordService(settings)
    with pytest.raises(AppError):
        pwd.hash_password("short123")
    with pytest.raises(AppError):
        pwd.hash_password("password123")

    # Token signed with previous kid 'v1' still validates
    v1_jwt = JwtService(
        Settings(
            jwt_current_kid="v1",
            jwt_secret_v1="v1-previous-secret-key-at-least-32-bytes!!",
        )
    )
    v2_jwt = JwtService(settings)
    uid, sid = uuid7(), uuid7()
    tok, _ = v1_jwt.create_access_token(user_id=uid, session_id=sid, is_platform_admin=False)
    claims = v2_jwt.decode_access_token(tok)
    assert claims.user_id == uid
    assert claims.session_id == sid
    assert claims.kid == "v1"


def test_login_refresh_rotation_and_reuse_detection() -> None:
    client, repo, _ = _build_test_env()
    res = client.post(
        "/api/v1/auth/login",
        json={"email": "OWNER@rip.local", "password": "OwnerStrong#2026!"},
    )
    assert res.status_code == 200
    assert "X-Request-ID" in res.headers
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    data1 = res.json()
    refresh1 = data1["refresh_token"]

    # Rotate refresh token once -> succeeds
    res2 = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh1})
    assert res2.status_code == 200
    refresh2 = res2.json()["refresh_token"]
    assert refresh2 != refresh1

    # Present ALREADY-ROTATED refresh1 again -> reuse detected, entire family revoked!
    reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh1})
    assert reuse.status_code == 401
    assert reuse.json()["code"] == "TOKEN_REUSE_DETECTED"
    assert any(a.event_type == "REFRESH_TOKEN_REUSE_DETECTED" for a in repo.audit_logs)

    # Even the valid refresh2 in that family must now be rejected
    after = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh2})
    assert after.status_code == 401


def test_suspension_distinguished_from_token_theft() -> None:
    client, repo, _ = _build_test_env()
    admin_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@rip.local", "password": "SuperAdmin#2026!"},
    ).json()
    owner_login = client.post(
        "/api/v1/auth/login",
        json={"email": "owner@rip.local", "password": "OwnerStrong#2026!"},
    ).json()

    owner_id = next(u.id for u in repo.users.values() if u.email == "owner@rip.local")
    susp = client.post(
        f"/api/v1/admin/users/{owner_id}/suspend",
        headers={"Authorization": f"Bearer {admin_login['access_token']}"},
    )
    assert susp.status_code == 200

    # Refresh returns 403 ACCOUNT_SUSPENDED and does NOT log token theft (AUT-05)
    ref = client.post("/api/v1/auth/refresh", json={"refresh_token": owner_login["refresh_token"]})
    assert ref.status_code == 403
    assert ref.json()["code"] == "ACCOUNT_SUSPENDED"
    assert not any(a.event_type == "REFRESH_TOKEN_REUSE_DETECTED" for a in repo.audit_logs)

    # Existing access token also fails immediately via DB session check (AUT-06)
    me = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {owner_login['access_token']}"},
    )
    assert me.status_code == 403


def test_account_lockout_and_fail_closed_redis() -> None:
    client, _, _ = _build_test_env(rate_limit_login_max=20)
    for _ in range(5):
        bad = client.post(
            "/api/v1/auth/login",
            json={"email": "owner@rip.local", "password": "WrongPassword123"},
        )
        assert bad.status_code == 401

    locked = client.post(
        "/api/v1/auth/login",
        json={"email": "owner@rip.local", "password": "OwnerStrong#2026!"},
    )
    assert locked.status_code == 429
    assert locked.json()["code"] == "ACCOUNT_LOCKED"

    # Fail-closed when Redis is unavailable (AUT-08)
    broken_client, _, _ = _build_test_env(redis_client=FailingRedis())
    down = broken_client.post(
        "/api/v1/auth/login",
        json={"email": "owner@rip.local", "password": "OwnerStrong#2026!"},
    )
    assert down.status_code == 503
    assert down.json()["code"] == "SERVICE_UNAVAILABLE"


def test_rbac_admin_blocked_from_tenant_and_switch_restaurant() -> None:
    client, repo, _ = _build_test_env()
    admin_tok = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@rip.local", "password": "SuperAdmin#2026!"},
    ).json()["access_token"]

    # Platform admin cannot touch tenant endpoints (TEN-07 / SEC-04)
    assert (
        client.get("/api/v1/branches", headers={"Authorization": f"Bearer {admin_tok}"}).status_code
        == 403
    )

    # Admin creates restaurant idempotently (AUT-10, API-14)
    payload = {
        "name_ar": "مطعم النخيل",
        "name_en": "Palm Restaurant",
        "owner_email": "newowner@rip.local",
        "owner_full_name": "Ali Owner",
    }
    no_idem = client.post(
        "/api/v1/admin/restaurants",
        json=payload,
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert no_idem.status_code == 400

    c1 = client.post(
        "/api/v1/admin/restaurants",
        json=payload,
        headers={"Authorization": f"Bearer {admin_tok}", "Idempotency-Key": "idem-key-0001"},
    )
    c2 = client.post(
        "/api/v1/admin/restaurants",
        json=payload,
        headers={"Authorization": f"Bearer {admin_tok}", "Idempotency-Key": "idem-key-0001"},
    )
    assert c1.status_code == 201
    assert c2.status_code == 201
    assert c1.json()["restaurant_id"] == c2.json()["restaurant_id"]

    # Multi-membership switch_restaurant (TEN-06)
    owner_login = client.post(
        "/api/v1/auth/login",
        json={"email": "owner@rip.local", "password": "OwnerStrong#2026!"},
    ).json()
    owner_tok = owner_login["access_token"]
    second_rest = owner_login["memberships"][1]["restaurant_id"]

    # Owner cannot access admin endpoints
    assert (
        client.post(
            "/api/v1/admin/restaurants",
            json=payload,
            headers={"Authorization": f"Bearer {owner_tok}", "Idempotency-Key": "idem-key-0002"},
        ).status_code
        == 403
    )

    sw = client.post(
        "/api/v1/auth/switch-restaurant",
        json={"restaurant_id": second_rest},
        headers={"Authorization": f"Bearer {owner_tok}"},
    )
    assert sw.status_code == 200
    assert sw.json()["role"] == "manager"

    # Now role is manager -> creating branch (owner only) must fail with 403
    br_fail = client.post(
        "/api/v1/branches",
        json={"name_ar": "فرع جديد"},
        headers={"Authorization": f"Bearer {owner_tok}"},
    )
    assert br_fail.status_code == 403


def test_integration_api_key_scoping_and_revocation() -> None:
    client, _, _ = _build_test_env()
    owner_tok = client.post(
        "/api/v1/auth/login",
        json={"email": "owner@rip.local", "password": "OwnerStrong#2026!"},
    ).json()["access_token"]

    # Issue key scoped ONLY to inventory
    inv_key = client.post(
        "/api/v1/integration-keys",
        json={"name": "POS Inventory Sync", "scopes": ["inventory"]},
        headers={"Authorization": f"Bearer {owner_tok}"},
    )
    assert inv_key.status_code == 201
    inv_secret = inv_key.json()["api_key"]

    # Sales endpoint rejects inventory-only key with 403 (AUT-15)
    denied = client.get(
        "/api/v1/integrations/auth-verify",
        headers={"X-API-Key": inv_secret},
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "INSUFFICIENT_API_KEY_SCOPE"

    # Issue key with sales scope -> succeeds, then revoke -> 401
    sales_key = client.post(
        "/api/v1/integration-keys",
        json={"name": "POS Sales Sync", "scopes": ["sales"]},
        headers={"Authorization": f"Bearer {owner_tok}"},
    ).json()
    ok = client.get(
        "/api/v1/integrations/auth-verify",
        headers={"X-API-Key": sales_key["api_key"]},
    )
    assert ok.status_code == 200

    rev = client.delete(
        f"/api/v1/integration-keys/{sales_key['id']}",
        headers={"Authorization": f"Bearer {owner_tok}"},
    )
    assert rev.status_code == 200
    after_rev = client.get(
        "/api/v1/integrations/auth-verify",
        headers={"X-API-Key": sales_key["api_key"]},
    )
    assert after_rev.status_code == 401


def test_health_endpoints_and_trusted_proxy_ip_extraction() -> None:
    from types import SimpleNamespace

    from ai_service_fastapi.app.services.rate_limiter import extract_client_ip

    client, _, settings = _build_test_env()
    assert client.get("/healthz").json() == {"status": "ok"}
    # Oracle pool is uninitialized in test env -> readyz returns 503 degraded
    assert client.get("/readyz").status_code == 503

    # Untrusted peer cannot spoof X-Forwarded-For (AUT-08)
    untrusted_req = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.9"),
        headers={"X-Forwarded-For": "1.2.3.4"},
    )
    assert extract_client_ip(untrusted_req, settings) == "203.0.113.9"  # type: ignore[arg-type]

    # Trusted proxy header is honored
    trusted_req = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"X-Forwarded-For": "198.51.100.7, 127.0.0.1"},
    )
    assert extract_client_ip(trusted_req, settings) == "198.51.100.7"  # type: ignore[arg-type]


def test_me_branches_audit_change_password_logout_and_suspend_restaurant() -> None:
    client, repo, _ = _build_test_env()
    owner_login = client.post(
        "/api/v1/auth/login",
        json={"email": "owner@rip.local", "password": "OwnerStrong#2026!"},
    ).json()
    tok = owner_login["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "owner@rip.local"

    br = client.post("/api/v1/branches", json={"name_ar": "فرع تعز"}, headers=headers)
    assert br.status_code == 201
    assert len(client.get("/api/v1/branches", headers=headers).json()) == 1
    assert len(client.get("/api/v1/memberships", headers=headers).json()) >= 1
    assert len(client.get("/api/v1/integration-keys", headers=headers).json()) == 0
    assert len(client.get("/api/v1/audit-logs", headers=headers).json()) >= 1

    ch_ok = client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "OwnerStrong#2026!",
            "new_password": "NewOwnerStrong#2026!",
        },
        headers=headers,
    )
    assert ch_ok.status_code == 200

    out = client.post("/api/v1/auth/logout", headers=headers)
    assert out.status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401

    # Suspend restaurant as platform admin -> active owner session rejected
    admin_tok = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@rip.local", "password": "SuperAdmin#2026!"},
    ).json()["access_token"]
    owner2 = client.post(
        "/api/v1/auth/login",
        json={"email": "owner@rip.local", "password": "NewOwnerStrong#2026!"},
    ).json()
    rest_id = owner2["active_restaurant_id"]
    susp = client.post(
        f"/api/v1/admin/restaurants/{rest_id}/suspend",
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert susp.status_code == 200
    assert (
        client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {owner2['access_token']}"}
        ).status_code
        == 403
    )
