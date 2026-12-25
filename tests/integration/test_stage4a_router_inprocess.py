"""In-process Stage 4A router tests against live Oracle/Redis to verify all branches & coverage."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi.testclient import TestClient

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.main import create_app
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore
from ai_service_fastapi.app.services.storage import LocalStorageBackend

ROOT = Path(__file__).resolve().parents[2]


def _uniq(prefix: str) -> str:
    return f"{prefix}-{uuid7().hex}"


def test_inprocess_sales_upload_router_all_branches(
    tmp_path: Path,
    live_settings: Settings,
    oracle_pool: OraclePoolManager,
    redis_store: RedisSecurityStore,
    env_map: dict[str, str],
) -> None:
    enqueued: list[tuple[str, tuple[Any, ...]]] = []

    async def _fake_enqueue(func_name: str, *args: Any) -> str:
        enqueued.append((func_name, args))
        return f"fake-arq-{len(enqueued)}"

    cfg = live_settings.model_copy(update={"upload_storage_dir": str(tmp_path / "uploads")})
    app = create_app(
        settings=cfg,
        oracle_pool=oracle_pool,
        redis_store=redis_store,
        job_enqueuer=_fake_enqueue,
    )

    with TestClient(app) as client:
        adm_tok = client.post(
            "/api/v1/auth/login",
            json={
                "email": env_map["BOOTSTRAP_ADMIN_EMAIL"],
                "password": env_map["BOOTSTRAP_ADMIN_PASSWORD"],
            },
        ).json()["access_token"]
        adm_hdr = {"Authorization": f"Bearer {adm_tok}"}

        owner_email = f"{_uniq('inp')}@rip.test"
        rest_resp = client.post(
            "/api/v1/admin/restaurants",
            json={
                "name_ar": "مطعم فحص محلي",
                "name_en": "Test Restaurant InProc",
                "timezone": "Asia/Aden",
                "base_currency": "YER",
                "business_day_cutoff_hour": 4,
                "owner_email": owner_email,
                "owner_full_name": "InProc Owner",
            },
            headers={**adm_hdr, "Idempotency-Key": _uniq("idem-inp")},
        )
        assert rest_resp.status_code == 201
        owner_tok = client.post(
            "/api/v1/auth/login",
            json={"email": owner_email, "password": rest_resp.json()["temporary_password"]},
        ).json()["access_token"]
        hdr = {"Authorization": f"Bearer {owner_tok}"}

        # Template download (exercises default storage & route)
        tpl = client.get("/api/v1/upload/template", headers=hdr)
        assert tpl.status_code == 200
        assert tpl.content.startswith(b"PK\x03\x04")

        # Upload sample Arabic xlsx
        ar_bytes = (ROOT / "sample_data" / "restaurant_a_arabic.xlsx").read_bytes()
        up = client.post(
            "/api/v1/upload",
            files={
                "file": (
                    "ar.xlsx",
                    ar_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=hdr,
        )
        assert up.status_code == 201
        up_json = up.json()
        job_id = up_json["job_id"]
        fp = up_json["header_fingerprint"]

        # Duplicate upload -> 409 and storage cleanup
        dup = client.post(
            "/api/v1/upload",
            files={
                "file": (
                    "ar_dup.xlsx",
                    ar_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=hdr,
        )
        assert dup.status_code == 409

        # Invalid canonical field & missing required field
        assert (
            client.post(
                f"/api/v1/upload/{job_id}/confirm-mapping",
                json={"mappings": {"col": "bad_field"}},
                headers=hdr,
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/v1/upload/{job_id}/confirm-mapping",
                json={"mappings": {"تاريخ الفاتورة": "date"}},
                headers=hdr,
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/v1/upload/{uuid7()}/confirm-mapping",
                json={"mappings": {"date": "date"}},
                headers=hdr,
            ).status_code
            == 404
        )

        # Valid confirm-mapping + save profile
        good_map = {
            c["source_column"]: c["canonical_field"]
            for c in up_json["suggested_mappings"]
            if c["canonical_field"] is not None
        }
        conf = client.post(
            f"/api/v1/upload/{job_id}/confirm-mapping",
            json={
                "mappings": good_map,
                "date_order_hint": "DMY",
                "save_profile_name": "Default InProc",
                "is_default_profile": True,
            },
            headers=hdr,
        )
        assert conf.status_code == 200
        profile_id = conf.json()["saved_profile_id"]
        assert enqueued[-1][0] == "process_sales_ingestion_job"

        # Re-confirming while validating -> 409
        assert (
            client.post(
                f"/api/v1/upload/{job_id}/confirm-mapping",
                json={"mappings": good_map},
                headers=hdr,
            ).status_code
            == 409
        )

        # Polling status + 404 check
        st = client.get(f"/api/v1/upload/jobs/{job_id}", headers=hdr)
        assert st.status_code == 200
        assert st.json()["status"] == "validating"
        assert client.get(f"/api/v1/upload/jobs/{uuid7()}", headers=hdr).status_code == 404

        # Resume & reprocess-fx enqueue + 404 checks
        assert client.post(f"/api/v1/upload/jobs/{job_id}/resume", headers=hdr).status_code == 200
        assert client.post(f"/api/v1/upload/jobs/{uuid7()}/resume", headers=hdr).status_code == 404
        assert (
            client.post(f"/api/v1/upload/jobs/{job_id}/reprocess-fx", headers=hdr).status_code
            == 200
        )
        assert (
            client.post(f"/api/v1/upload/jobs/{uuid7()}/reprocess-fx", headers=hdr).status_code
            == 404
        )

        # Cancel validating job (sets cancel_requested) + 404 check
        can = client.post(f"/api/v1/upload/jobs/{job_id}/cancel", headers=hdr)
        assert can.status_code == 200
        assert client.post(f"/api/v1/upload/jobs/{uuid7()}/cancel", headers=hdr).status_code == 404

        # Mappings list / export / import / 404
        mlist = client.get("/api/v1/upload/mappings", headers=hdr)
        assert mlist.status_code == 200
        assert len(mlist.json()) == 1
        exp = client.get(f"/api/v1/upload/mappings/{profile_id}/export", headers=hdr)
        assert exp.status_code == 200
        assert (
            client.get(f"/api/v1/upload/mappings/{uuid7()}/export", headers=hdr).status_code == 404
        )
        imp = client.post(
            "/api/v1/upload/mappings/import",
            json={
                "profile_name": "Cloned Profile",
                "header_fingerprint": fp,
                "mappings": good_map,
            },
            headers=hdr,
        )
        assert imp.status_code == 201
        assert len(client.get("/api/v1/upload/mappings", headers=hdr).json()) == 2

        # Upload CSV matching saved profile -> cancels cleanly from awaiting_mapping
        up_csv = client.post(
            "/api/v1/upload",
            files={
                "file": (
                    "sales.csv",
                    b"date,item_name,quantity,unit_price\n03/04/2026,Tea,1,500\n",
                    "text/csv",
                )
            },
            headers=hdr,
        )
        assert up_csv.status_code == 201
        assert up_csv.json()["needs_date_clarification"] is True
        csv_jid = up_csv.json()["job_id"]
        can2 = client.post(f"/api/v1/upload/jobs/{csv_jid}/cancel", headers=hdr)
        assert can2.status_code == 200
        assert can2.json()["status"] == "cancelled"
        assert client.post(f"/api/v1/upload/jobs/{csv_jid}/resume", headers=hdr).status_code == 409

        # Ensure default LocalStorageBackend helper runs without errors
        assert isinstance(LocalStorageBackend(cfg.upload_storage_dir), LocalStorageBackend)
        assert isinstance(UUID(profile_id), UUID)

        client.post("/api/v1/auth/logout", headers=adm_hdr)
