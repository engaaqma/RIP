"""Live end-to-end integration tests against Oracle Free (FREEPDB1) and Redis (Stages 1-3).

Strictly adheres to TEN-11: connects ONLY using RIP_APP, RIP_JOBS, and RIP_ADMIN.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import httpx
import oracledb
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from redis import Redis
from redis.exceptions import RedisError

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.ids import raw16_to_uuid, uuid7, uuid_to_raw16
from ai_service_fastapi.app.core.security import JwtService, PasswordService
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.main import create_app
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore


def _uniq(prefix: str) -> str:
    return f"{prefix}-{uuid7().hex[:10]}"


class _BrokenRedis:
    def ping(self) -> bool:
        raise RedisError("simulated redis outage")

    def pipeline(self, transaction: bool = True) -> Any:
        raise RedisError("simulated redis outage")

    def get(self, key: str) -> Any:
        raise RedisError("simulated redis outage")

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        raise RedisError("simulated redis outage")


def test_live_container_health_and_readyz_probes() -> None:
    """Verify running rip-fastapi container reports 200 OK on /healthz and /readyz."""
    with httpx.Client(base_url="http://localhost:8001", timeout=5.0) as http:
        h = http.get("/healthz")
        assert h.status_code == 200
        assert h.json() == {"status": "ok"}
        assert "x-request-id" in h.headers
        assert h.headers["x-content-type-options"] == "nosniff"
        assert h.headers["referrer-policy"] == "strict-origin-when-cross-origin"

        r = http.get("/readyz")
        assert r.status_code == 200
        assert r.json() == {
            "status": "ready",
            "checks": {"oracle": "ok", "redis": "ok"},
        }


def test_live_route_audit_and_central_dependencies(live_client: TestClient) -> None:
    """API-12 & API-13: all mutating routes enforce central guards; deps exist."""
    from ai_service_fastapi.app.dependencies import (
        require_integration_scope,
        require_read_access,
        require_role,
        require_write_access,
    )

    assert callable(require_role)
    assert callable(require_read_access)
    assert callable(require_write_access)
    assert callable(require_integration_scope)

    def _iter_api_routes(routes: list[Any]) -> list[APIRoute]:
        found: list[APIRoute] = []
        for route in routes:
            if isinstance(route, APIRoute):
                found.append(route)
            elif hasattr(route, "original_router"):
                found.extend(_iter_api_routes(route.original_router.routes))
        return found

    whitelist = {"/api/v1/auth/login", "/api/v1/auth/refresh"}
    checked = 0
    for route in _iter_api_routes(live_client.app.routes):  # type: ignore[union-attr]
        mutating = route.methods & {"POST", "PUT", "PATCH", "DELETE"}
        if not mutating or route.path in whitelist:
            continue
        has_guard = any(
            getattr(dep.call, "__rip_role_guard__", False) for dep in route.dependant.dependencies
        )
        assert has_guard, f"Route {route.path} missing central role guard (API-12)"
        checked += 1
    assert checked >= 9


def test_live_oracle_uuid7_and_operational_restrictions(
    oracle_pool: OraclePoolManager,
) -> None:
    """DB-02, DB-05, TEN-03, TEN-04, ARC-23: live operational account enforcement."""
    with oracle_pool.acquire_app_connection() as conn:
        with conn.cursor() as cur:
            # ARC-23: Oracle pkg_ids.new_id returns valid RFC 9562 UUID v7
            raw_id = cur.callfunc("RIP_OWNER.pkg_ids.new_id", oracledb.DB_TYPE_RAW)
            parsed = raw16_to_uuid(raw_id)
            assert parsed.version == 7

            # TEN-04: without context, secured view returns 0 rows
            cur.execute("SELECT COUNT(*) FROM RIP_OWNER.v_branches")
            assert cur.fetchone()[0] == 0

            # DB-02: RIP_APP cannot CREATE TABLE
            with pytest.raises(oracledb.DatabaseError):
                cur.execute("CREATE TABLE rip_should_fail (id NUMBER)")

            # TEN-03: RIP_APP cannot call pkg_ctx.set_job_tenant
            with pytest.raises(oracledb.DatabaseError):
                cur.callproc("RIP_OWNER.pkg_ctx.set_job_tenant", [uuid_to_raw16(uuid7())])

            # DB-03: RIP_APP cannot query base tables directly
            with pytest.raises(oracledb.DatabaseError):
                cur.execute("SELECT COUNT(*) FROM RIP_OWNER.sales_unified")

            # DB-05: RIP_APP cannot UPDATE or DELETE audit_logs
            with pytest.raises(oracledb.DatabaseError):
                cur.execute("UPDATE RIP_OWNER.v_audit_logs SET event_type = 'TAMPER'")
            with pytest.raises(oracledb.DatabaseError):
                cur.execute("DELETE FROM RIP_OWNER.v_audit_logs")


def test_live_rip_admin_strict_isolation(admin_db_conn: Any) -> None:
    """TEN-07 & SEC-04: RIP_ADMIN is blocked from all business data in live Oracle."""
    forbidden_queries = [
        "SELECT COUNT(*) FROM RIP_OWNER.v_sales_unified",
        "SELECT COUNT(*) FROM RIP_OWNER.v_inventory",
        "SELECT COUNT(*) FROM RIP_OWNER.v_expenses",
        "SELECT COUNT(*) FROM RIP_OWNER.v_purchase_invoices",
        "SELECT COUNT(*) FROM RIP_OWNER.sales_unified",
        "SELECT COUNT(*) FROM RIP_OWNER.inventory",
        "SELECT COUNT(*) FROM RIP_OWNER.expenses",
    ]
    with admin_db_conn.cursor() as cur:
        for sql in forbidden_queries:
            with pytest.raises(oracledb.DatabaseError):
                cur.execute(sql)

        # Allowed platform views work, and v_admin_users NEVER exposes password_hash (TEN-12)
        cur.execute("SELECT COUNT(*) FROM RIP_OWNER.v_admin_restaurants")
        assert cur.fetchone()[0] >= 0

        cur.execute("SELECT COUNT(*) FROM RIP_OWNER.v_admin_audit_logs")
        assert cur.fetchone()[0] >= 0

        cur.execute("SELECT * FROM RIP_OWNER.v_admin_users FETCH FIRST 1 ROWS ONLY")
        col_names = {d[0].upper() for d in cur.description}
        assert "PASSWORD_HASH" not in col_names
        assert "EMAIL" in col_names

        # RIP_ADMIN cannot call set_tenant or set_job_tenant
        with pytest.raises(oracledb.DatabaseError):
            cur.callproc("RIP_OWNER.pkg_ctx.set_job_tenant", [uuid_to_raw16(uuid7())])


def test_live_full_auth_rbac_rotation_isolation_and_lockout(
    live_client: TestClient,
    live_settings: Settings,
    env_map: dict[str, str],
    oracle_pool: OraclePoolManager,
    redis_client: Redis,
) -> None:
    """Full live lifecycle against Oracle + Redis covering AUT-03..15, API-14, TEN-05/06/09."""
    admin_email = env_map["BOOTSTRAP_ADMIN_EMAIL"]
    admin_pwd = env_map["BOOTSTRAP_ADMIN_PASSWORD"]

    # 1. Bootstrapped Platform Admin login (AUT-10)
    adm_login = live_client.post(
        "/api/v1/auth/login",
        json={"email": admin_email, "password": admin_pwd},
    )
    assert adm_login.status_code == 200
    adm_data = adm_login.json()
    assert adm_data["role"] == "platform_admin"
    assert adm_data["must_change_password"] is True
    adm_headers = {"Authorization": f"Bearer {adm_data['access_token']}"}

    # Verify JWT kid header & 15-min access expiry (AUT-04)
    jwt_svc = JwtService(live_settings)
    claims = jwt_svc.decode_access_token(adm_data["access_token"])
    assert claims.kid == live_settings.jwt_current_kid
    assert claims.is_platform_admin is True
    assert adm_data["expires_in"] == 900

    # Admin blocked from tenant endpoint (TEN-07)
    assert live_client.get("/api/v1/branches", headers=adm_headers).status_code == 403

    # Admin reads platform audit logs (restaurant_id IS NULL) via pkg_auth
    adm_logs = live_client.get("/api/v1/audit-logs", headers=adm_headers)
    assert adm_logs.status_code == 200
    assert isinstance(adm_logs.json(), list)
    assert all(item["restaurant_id"] is None for item in adm_logs.json())

    # 2. Provision Tenant A and Tenant B with Idempotency-Key (API-14)
    idem_a = _uniq("idem-rest-a")
    owner_a_email = f"{_uniq('ownera')}@rip.test"
    payload_a = {
        "name_ar": "مطعم اختبار أ",
        "name_en": "Test Restaurant A",
        "timezone": "Asia/Aden",
        "base_currency": "YER",
        "business_day_cutoff_hour": 4,
        "owner_email": owner_a_email,
        "owner_full_name": "Owner Alpha",
    }
    assert (
        live_client.post(
            "/api/v1/admin/restaurants", json=payload_a, headers=adm_headers
        ).status_code
        == 400
    )

    ra1 = live_client.post(
        "/api/v1/admin/restaurants",
        json=payload_a,
        headers={**adm_headers, "Idempotency-Key": idem_a},
    )
    ra2 = live_client.post(
        "/api/v1/admin/restaurants",
        json=payload_a,
        headers={**adm_headers, "Idempotency-Key": idem_a},
    )
    assert ra1.status_code == 201
    assert ra2.status_code == 201
    assert ra1.json()["restaurant_id"] == ra2.json()["restaurant_id"]
    assert redis_client.ttl(f"idem:create_restaurant:{claims.user_id}:{idem_a}") > 86000

    owner_b_email = f"{_uniq('ownerb')}@rip.test"
    rb = live_client.post(
        "/api/v1/admin/restaurants",
        json={
            "name_ar": "مطعم اختبار ب",
            "name_en": "Test Restaurant B",
            "timezone": "Asia/Aden",
            "base_currency": "SAR",
            "business_day_cutoff_hour": 4,
            "owner_email": owner_b_email,
            "owner_full_name": "Owner Beta",
        },
        headers={**adm_headers, "Idempotency-Key": _uniq("idem-rest-b")},
    )
    assert rb.status_code == 201

    rest_a_id = UUID(ra1.json()["restaurant_id"])
    rest_b_id = UUID(rb.json()["restaurant_id"])
    owner_a_temp = ra1.json()["temporary_password"]
    owner_b_temp = rb.json()["temporary_password"]
    owner_a_uid = ra1.json()["owner_user_id"]

    # 3. Owner A login, change-password (weak rejected), /me, branches, memberships, audit logs
    la = live_client.post(
        "/api/v1/auth/login", json={"email": owner_a_email, "password": owner_a_temp}
    )
    assert la.status_code == 200
    assert la.json()["must_change_password"] is True
    tok_a = la.json()["access_token"]
    ref_a1 = la.json()["refresh_token"]
    hdr_a = {"Authorization": f"Bearer {tok_a}"}

    me_a = live_client.get("/api/v1/auth/me", headers=hdr_a)
    assert me_a.status_code == 200
    assert me_a.json()["active_restaurant_id"] == str(rest_a_id)

    # Weak/common password rejected (AUT-03)
    weak = live_client.post(
        "/api/v1/auth/change-password",
        json={"current_password": owner_a_temp, "new_password": "password123"},
        headers=hdr_a,
    )
    assert weak.status_code == 422

    # Valid password change succeeds
    new_pwd_a = "StrongOwnerA#2026!"
    ch_ok = live_client.post(
        "/api/v1/auth/change-password",
        json={"current_password": owner_a_temp, "new_password": new_pwd_a},
        headers=hdr_a,
    )
    assert ch_ok.status_code == 200

    # Create branch in Tenant A
    br_a = live_client.post(
        "/api/v1/branches",
        json={"name_ar": "فرع حدة", "name_en": "Hadda Branch"},
        headers=hdr_a,
    )
    assert br_a.status_code == 201

    # Owner A cannot switch to Tenant B (TEN-06)
    bad_sw = live_client.post(
        "/api/v1/auth/switch-restaurant",
        json={"restaurant_id": str(rest_b_id)},
        headers=hdr_a,
    )
    assert bad_sw.status_code == 403

    # Integration keys: issue inventory-only & sales keys, verify scope & revocation (AUT-15)
    inv_k = live_client.post(
        "/api/v1/integration-keys",
        json={"name": "Inv POS", "scopes": ["inventory"]},
        headers=hdr_a,
    )
    assert inv_k.status_code == 201
    assert (
        live_client.get(
            "/api/v1/integrations/auth-verify", headers={"X-API-Key": inv_k.json()["api_key"]}
        ).status_code
        == 403
    )

    sales_k = live_client.post(
        "/api/v1/integration-keys",
        json={"name": "Sales POS", "scopes": ["sales"]},
        headers=hdr_a,
    )
    assert sales_k.status_code == 201
    sv = live_client.get(
        "/api/v1/integrations/auth-verify", headers={"X-API-Key": sales_k.json()["api_key"]}
    )
    assert sv.status_code == 200
    assert sv.json()["restaurant_id"] == str(rest_a_id)
    assert len(live_client.get("/api/v1/integration-keys", headers=hdr_a).json()) == 2
    assert (
        live_client.delete(
            f"/api/v1/integration-keys/{sales_k.json()['id']}", headers=hdr_a
        ).status_code
        == 200
    )
    assert (
        live_client.get(
            "/api/v1/integrations/auth-verify", headers={"X-API-Key": sales_k.json()["api_key"]}
        ).status_code
        == 401
    )

    assert len(live_client.get("/api/v1/memberships", headers=hdr_a).json()) == 1
    assert len(live_client.get("/api/v1/audit-logs", headers=hdr_a).json()) >= 1

    # 4. Owner B login & branch isolation + concurrent pool leak test (TEN-05, TEN-09)
    lb = live_client.post(
        "/api/v1/auth/login", json={"email": owner_b_email, "password": owner_b_temp}
    )
    assert lb.status_code == 200
    tok_b = lb.json()["access_token"]
    hdr_b = {"Authorization": f"Bearer {tok_b}"}
    br_b = live_client.post(
        "/api/v1/branches",
        json={"name_ar": "فرع عدن", "name_en": "Aden Branch"},
        headers=hdr_b,
    )
    assert br_b.status_code == 201

    def _fetch_branch_names(headers: dict[str, str]) -> set[str]:
        resp = live_client.get("/api/v1/branches", headers=headers)
        assert resp.status_code == 200
        return {row["name_en"] for row in resp.json()}

    # 20 concurrent alternating requests across the SAME OraclePoolManager
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [
            (i % 2, ex.submit(_fetch_branch_names, hdr_a if i % 2 == 0 else hdr_b))
            for i in range(20)
        ]
        for parity, fut in futures:
            names = fut.result()
            if parity == 0:
                assert names == {"Hadda Branch"}
            else:
                assert names == {"Aden Branch"}

    # Cross-tenant insert via RIP_JOBS with WITH CHECK OPTION must fail
    with oracle_pool.acquire_job_connection(rest_a_id) as conn:
        with conn.cursor() as cur:
            with pytest.raises(oracledb.DatabaseError):
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_branches (id, restaurant_id, name_ar, is_active)
                    VALUES (:bid, :rid, :nar, 1)
                    """,
                    {
                        "bid": uuid_to_raw16(uuid7()),
                        "rid": uuid_to_raw16(rest_b_id),
                        "nar": "تجاوز غير مصرح",
                    },
                )

    # 5. Refresh Rotation & Reuse Detection -> entire family revoked (AUT-04)
    rot = live_client.post("/api/v1/auth/refresh", json={"refresh_token": ref_a1})
    assert rot.status_code == 200
    ref_a2 = rot.json()["refresh_token"]
    assert ref_a2 != ref_a1

    reuse = live_client.post("/api/v1/auth/refresh", json={"refresh_token": ref_a1})
    assert reuse.status_code == 401
    assert reuse.json()["code"] == "TOKEN_REUSE_DETECTED"
    assert (
        live_client.post("/api/v1/auth/refresh", json={"refresh_token": ref_a2}).status_code == 401
    )

    # 6. Account Lockout after 5 failed attempts on Owner A (AUT-07)
    for _ in range(5):
        bad = live_client.post(
            "/api/v1/auth/login",
            json={"email": owner_a_email, "password": "DefinitelyWrong#999"},
        )
        assert bad.status_code == 401
    locked = live_client.post(
        "/api/v1/auth/login",
        json={"email": owner_a_email, "password": new_pwd_a},
    )
    assert locked.status_code == 429
    assert locked.json()["code"] == "ACCOUNT_LOCKED"

    # 7. Suspend user & distinguish suspension from token theft (AUT-05, AUT-09)
    # hdr_a was already revoked by rotation/reuse above -> stays 401
    assert live_client.get("/api/v1/auth/me", headers=hdr_a).status_code == 401

    # Provision Tenant C with an active session to prove user suspension -> 403 ACCOUNT_SUSPENDED
    owner_c_email = f"{_uniq('ownerc')}@rip.test"
    rc = live_client.post(
        "/api/v1/admin/restaurants",
        json={
            "name_ar": "مطعم اختبار ج",
            "name_en": "Test Restaurant C",
            "timezone": "Asia/Aden",
            "base_currency": "USD",
            "business_day_cutoff_hour": 4,
            "owner_email": owner_c_email,
            "owner_full_name": "Owner Gamma",
        },
        headers={**adm_headers, "Idempotency-Key": _uniq("idem-rest-c")},
    )
    assert rc.status_code == 201
    lc = live_client.post(
        "/api/v1/auth/login",
        json={"email": owner_c_email, "password": rc.json()["temporary_password"]},
    )
    assert lc.status_code == 200
    hdr_c = {"Authorization": f"Bearer {lc.json()['access_token']}"}
    su = live_client.post(
        f"/api/v1/admin/users/{rc.json()['owner_user_id']}/suspend", headers=adm_headers
    )
    assert su.status_code == 200
    me_c_after = live_client.get("/api/v1/auth/me", headers=hdr_c)
    assert me_c_after.status_code == 403
    assert me_c_after.json()["code"] == "ACCOUNT_SUSPENDED"
    ref_c_after = live_client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": lc.json()["refresh_token"]},
    )
    assert ref_c_after.status_code == 403
    assert ref_c_after.json()["code"] == "ACCOUNT_SUSPENDED"

    # Also suspend user A directly (idempotent)
    assert (
        live_client.post(
            f"/api/v1/admin/users/{owner_a_uid}/suspend", headers=adm_headers
        ).status_code
        == 200
    )

    # Suspend restaurant B & confirm both /me and /refresh return 403 ACCOUNT_SUSPENDED (not reuse!)
    sr = live_client.post(f"/api/v1/admin/restaurants/{rest_b_id}/suspend", headers=adm_headers)
    assert sr.status_code == 200
    me_b_after = live_client.get("/api/v1/auth/me", headers=hdr_b)
    assert me_b_after.status_code == 403
    assert me_b_after.json()["code"] == "ACCOUNT_SUSPENDED"
    ref_b_after = live_client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": lb.json()["refresh_token"]},
    )
    assert ref_b_after.status_code == 403
    assert ref_b_after.json()["code"] == "ACCOUNT_SUSPENDED"

    # 8. Logout platform admin session & verify immediate revocation
    lo = live_client.post("/api/v1/auth/logout", headers=adm_headers)
    assert lo.status_code == 200
    assert live_client.get("/api/v1/auth/me", headers=adm_headers).status_code == 401


def test_live_redis_rate_limit_and_fail_closed(live_settings: Settings) -> None:
    """AUT-08: live Redis enforces 429 rate limit and fails closed (503) on outage."""
    tight_settings = live_settings.model_copy(
        update={"rate_limit_login_max": 2, "rate_limit_login_window_seconds": 60}
    )
    # 1. Live Redis 429 enforcement
    r_live = Redis.from_url(tight_settings.redis_url, decode_responses=True, socket_timeout=2.0)
    r_live.flushdb()
    app = create_app(settings=tight_settings, redis_store=RedisSecurityStore(r_live))
    with TestClient(app) as c:
        assert (
            c.post(
                "/api/v1/auth/login", json={"email": "nobody@rip.test", "password": "x"}
            ).status_code
            == 401
        )
        assert (
            c.post(
                "/api/v1/auth/login", json={"email": "nobody@rip.test", "password": "x"}
            ).status_code
            == 401
        )
        r3 = c.post("/api/v1/auth/login", json={"email": "nobody@rip.test", "password": "x"})
        assert r3.status_code == 429
        assert r3.json()["code"] == "RATE_LIMIT_EXCEEDED"
    r_live.flushdb()
    r_live.close()

    # 2. Fail-closed 503 when Redis is unreachable
    down_app = create_app(
        settings=tight_settings,
        redis_store=RedisSecurityStore(_BrokenRedis()),  # type: ignore[arg-type]
    )
    with TestClient(down_app) as c_down:
        res = c_down.post("/api/v1/auth/login", json={"email": "a@b.c", "password": "x"})
        assert res.status_code == 503
        assert res.json()["code"] == "SERVICE_UNAVAILABLE"


def test_argon2id_hash_format_and_verification(live_settings: Settings) -> None:
    svc = PasswordService(live_settings)
    hashed = svc.hash_password("ValidStrongPass#2026")
    assert hashed.startswith("$argon2id$")
    assert svc.verify_password("ValidStrongPass#2026", hashed) is True
    assert svc.verify_password("WrongStrongPass#2026", hashed) is False
