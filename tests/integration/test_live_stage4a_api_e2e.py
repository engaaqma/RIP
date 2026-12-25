"""Live end-to-end API tests for Stage 4A.4 against running rip-fastapi (:8001) + rip-worker.

Covers: template download, upload security (.xls rejection), upload + 10-row preview,
duplicate 409, mapping confirm + save/list/export/import, Arq background execution via rip-redis,
job polling (API-11), MISSING_FX_RATE reprocess without re-upload, cross-tenant isolation,
RIP_ADMIN 403 block, cancel, and resume. Strictly operational accounts only (TEN-11).
"""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.db.etl_repository import OracleEtlRepository
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager

ROOT = Path(__file__).resolve().parents[2]
API_BASE = "http://localhost:8001"


def _uniq(prefix: str) -> str:
    return f"{prefix}-{uuid7().hex}"


def _login(http: httpx.Client, email: str, password: str) -> dict[str, Any]:
    r = http.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return dict(r.json())


def _provision_restaurant(
    http: httpx.Client,
    adm_headers: dict[str, str],
    name_ar: str,
    name_en: str,
) -> tuple[UUID, dict[str, str]]:
    email = f"{_uniq('e2e')}@rip.test"
    r = http.post(
        "/api/v1/admin/restaurants",
        json={
            "name_ar": name_ar,
            "name_en": name_en,
            "timezone": "Asia/Aden",
            "base_currency": "YER",
            "business_day_cutoff_hour": 4,
            "owner_email": email,
            "owner_full_name": "E2E Owner",
        },
        headers={**adm_headers, "Idempotency-Key": _uniq("idem-e2e")},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    tok = _login(http, email, body["temporary_password"])["access_token"]
    return UUID(body["restaurant_id"]), {"Authorization": f"Bearer {tok}"}


def _poll_until(
    http: httpx.Client,
    headers: dict[str, str],
    job_id: str,
    target_statuses: set[str],
    timeout_s: float = 25.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        r = http.get(f"/api/v1/upload/jobs/{job_id}", headers=headers)
        assert r.status_code == 200, r.text
        last = dict(r.json())
        if last["status"] in target_statuses:
            return last
        time.sleep(0.5)
    pytest.fail(f"Job {job_id} did not reach {target_statuses} within {timeout_s}s; last={last}")


def test_live_api_stage4a_full_e2e_via_fastapi_and_arq_worker(
    env_map: dict[str, str],
    oracle_pool: OraclePoolManager,
) -> None:
    etl_repo = OracleEtlRepository(oracle_pool)

    with httpx.Client(base_url=API_BASE, timeout=15.0) as http:
        # 1. Verify /readyz on running container
        rz = http.get("/readyz")
        assert rz.status_code == 200
        assert rz.json() == {"status": "ready", "checks": {"oracle": "ok", "redis": "ok"}}

        adm_tok = _login(
            http,
            env_map["BOOTSTRAP_ADMIN_EMAIL"],
            env_map["BOOTSTRAP_ADMIN_PASSWORD"],
        )["access_token"]
        adm_headers = {"Authorization": f"Bearer {adm_tok}"}

        rest_a, hdr_a = _provision_restaurant(
            http, adm_headers, "مطعم E2E أ", "Test Restaurant E2E A"
        )
        _rest_b, hdr_b = _provision_restaurant(
            http, adm_headers, "مطعم E2E ب", "Test Restaurant E2E B"
        )

        # 2. Platform Admin MUST be blocked from all Stage 4A upload routes (TEN-07 / SEC-04)
        assert http.get("/api/v1/upload/template", headers=adm_headers).status_code == 403
        assert http.get("/api/v1/upload/mappings", headers=adm_headers).status_code == 403

        # 3. Standard template download (ETL-17)
        tpl = http.get("/api/v1/upload/template", headers=hdr_a)
        assert tpl.status_code == 200
        assert tpl.content.startswith(b"PK\x03\x04")
        assert "standard_template.xlsx" in tpl.headers.get("content-disposition", "")

        # 4. Upload security: reject legacy .xls with literal Arabic instruction (ETL-14)
        bad_xls = http.post(
            "/api/v1/upload",
            files={"file": ("old.xls", b"legacy-binary", "application/vnd.ms-excel")},
            headers=hdr_a,
        )
        assert bad_xls.status_code == 422
        assert "احفظ الملف بصيغة xlsx" in bad_xls.json()["message"]

        # 5. Upload Arabic Excel -> preview -> confirm mapping (save profile) -> Arq worker -> poll
        ar_bytes = (ROOT / "sample_data" / "restaurant_a_arabic.xlsx").read_bytes()
        up_ar = http.post(
            "/api/v1/upload",
            files={
                "file": (
                    "restaurant_a_arabic.xlsx",
                    ar_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=hdr_a,
        )
        assert up_ar.status_code == 201, up_ar.text
        up_data = up_ar.json()
        assert up_data["status"] == "awaiting_mapping"
        assert up_data["header_row_index"] == 3
        assert len(up_data["preview_rows"]) >= 5
        assert len(up_data["feature_gating"]) == 3
        job_a_id = up_data["job_id"]

        # Duplicate upload on same restaurant -> 409 DUPLICATE_FILE (ETL-10)
        dup = http.post(
            "/api/v1/upload",
            files={
                "file": (
                    "restaurant_a_arabic.xlsx",
                    ar_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=hdr_a,
        )
        assert dup.status_code == 409
        assert dup.json()["code"] == "DUPLICATE_FILE"

        # Confirm mapping & save profile
        confirmed_map = {
            c["source_column"]: c["canonical_field"]
            for c in up_data["suggested_mappings"]
            if c["canonical_field"] is not None
        }
        conf = http.post(
            f"/api/v1/upload/{job_a_id}/confirm-mapping",
            json={
                "mappings": confirmed_map,
                "date_order_hint": "DMY",
                "save_profile_name": "E2E Arabic Profile",
                "is_default_profile": True,
            },
            headers=hdr_a,
        )
        assert conf.status_code == 200, conf.text
        saved_profile_id = conf.json()["saved_profile_id"]
        assert saved_profile_id is not None
        assert conf.json()["arq_job_id"] is not None

        # Poll until live rip-worker finishes loading into Oracle
        done_a = _poll_until(http, hdr_a, job_a_id, {"completed", "failed"})
        assert done_a["status"] == "completed", done_a
        assert done_a["inserted_rows"] == 6

        # Verify exact Decimal total (31700.00) in live Oracle
        with oracle_pool.acquire_job_connection(rest_a) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT SUM(base_total_sales) FROM RIP_OWNER.v_sales_unified")
                assert Decimal(str(cur.fetchone()[0])) == Decimal("31700.00")

        # 6. Column mappings list / export / import (ETL-07)
        mlist = http.get("/api/v1/upload/mappings", headers=hdr_a)
        assert mlist.status_code == 200
        assert len(mlist.json()) == 1
        exported = http.get(f"/api/v1/upload/mappings/{saved_profile_id}/export", headers=hdr_a)
        assert exported.status_code == 200
        imp = http.post(
            "/api/v1/upload/mappings/import",
            json={
                "profile_name": "Imported Clone",
                "header_fingerprint": exported.json()["header_fingerprint"],
                "mappings": exported.json()["mappings"],
            },
            headers=hdr_b,
        )
        assert imp.status_code == 201

        # 7. Cross-tenant isolation: Tenant B cannot access Tenant A's job or mapping
        assert http.get(f"/api/v1/upload/jobs/{job_a_id}", headers=hdr_b).status_code == 404
        assert (
            http.get(
                f"/api/v1/upload/mappings/{saved_profile_id}/export", headers=hdr_b
            ).status_code
            == 404
        )
        assert http.post(f"/api/v1/upload/jobs/{job_a_id}/cancel", headers=hdr_b).status_code == 404

        # 8. MISSING_FX_RATE hold -> add rate -> POST /reprocess-fx via live rip-worker (ETL-11)
        fx_csv = (
            b"date,item_name,quantity,unit_price,currency\n"
            b"2026-12-15,Wagyu Burger,2,10.00,USD\n"
            b"2026-12-15,Karak Tea,1,300.00,YER\n"
        )
        up_fx = http.post(
            "/api/v1/upload",
            files={"file": ("fx_e2e.csv", fx_csv, "text/csv")},
            headers=hdr_a,
        )
        assert up_fx.status_code == 201
        fx_job_id = up_fx.json()["job_id"]
        fx_map = {
            c["source_column"]: c["canonical_field"]
            for c in up_fx.json()["suggested_mappings"]
            if c["canonical_field"] is not None
        }
        assert (
            http.post(
                f"/api/v1/upload/{fx_job_id}/confirm-mapping",
                json={"mappings": fx_map},
                headers=hdr_a,
            ).status_code
            == 200
        )
        fx_done = _poll_until(http, hdr_a, fx_job_id, {"completed", "failed"})
        assert fx_done["status"] == "completed"
        assert fx_done["inserted_rows"] == 1
        assert fx_done["blocked_fx_rows"] == 1
        assert any(i["issue_code"] == "MISSING_FX_RATE" for i in fx_done["issues"])

        # Add manual tenant FX rate (1 USD = 530.00 YER) and trigger live reprocess-fx
        etl_repo.upsert_tenant_exchange_rate(
            restaurant_id=rest_a,
            from_currency="USD",
            to_currency="YER",
            rate=Decimal("530.00"),
            effective_date=date(2026, 12, 15),
        )
        reproc = http.post(f"/api/v1/upload/jobs/{fx_job_id}/reprocess-fx", headers=hdr_a)
        assert reproc.status_code == 200

        deadline = time.monotonic() + 20.0
        resolved_ok = False
        while time.monotonic() < deadline:
            st = http.get(f"/api/v1/upload/jobs/{fx_job_id}", headers=hdr_a).json()
            if st["blocked_fx_rows"] == 0 and st["inserted_rows"] == 2:
                resolved_ok = True
                break
            time.sleep(0.5)
        assert resolved_ok is True

        # 9. Cancel an awaiting_mapping job cleanly
        up_can = http.post(
            "/api/v1/upload",
            files={"file": ("cancel_me.csv", b"date,item_name,quantity,unit_price\n", "text/csv")},
            headers=hdr_a,
        )
        assert up_can.status_code == 201
        can_id = up_can.json()["job_id"]
        can_resp = http.post(f"/api/v1/upload/jobs/{can_id}/cancel", headers=hdr_a)
        assert can_resp.status_code == 200
        assert can_resp.json()["status"] == "cancelled"
        assert http.post(f"/api/v1/upload/jobs/{can_id}/resume", headers=hdr_a).status_code == 409

        # Logout admin test session
        http.post("/api/v1/auth/logout", headers=adm_headers)
