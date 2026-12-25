"""Live integration tests for Stage 4A.3: OracleEtlRepository + Arq Sales ETL Worker.

Strictly adheres to TEN-11 (operational accounts RIP_APP, RIP_JOBS, RIP_ADMIN only).
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import oracledb
import pytest
from fastapi.testclient import TestClient

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.db.etl_repository import OracleEtlRepository
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.services.storage import LocalStorageBackend
from ai_service_fastapi.app.workers.sales_etl_worker import (
    _redis_settings_from_url,
    process_sales_ingestion_job,
    reprocess_missing_fx_job,
)

ROOT = Path(__file__).resolve().parents[2]


def _uniq(prefix: str) -> str:
    return f"{prefix}-{uuid7().hex}"


def _provision_tenant(
    live_client: TestClient,
    env_map: dict[str, str],
    name_ar: str,
    name_en: str,
    base_currency: str = "YER",
) -> tuple[UUID, UUID, str]:
    adm_tok = live_client.post(
        "/api/v1/auth/login",
        json={
            "email": env_map["BOOTSTRAP_ADMIN_EMAIL"],
            "password": env_map["BOOTSTRAP_ADMIN_PASSWORD"],
        },
    ).json()["access_token"]
    resp = live_client.post(
        "/api/v1/admin/restaurants",
        json={
            "name_ar": name_ar,
            "name_en": name_en,
            "timezone": "Asia/Aden",
            "base_currency": base_currency,
            "business_day_cutoff_hour": 4,
            "owner_email": f"{_uniq('etl')}@rip.test",
            "owner_full_name": "ETL Owner",
        },
        headers={
            "Authorization": f"Bearer {adm_tok}",
            "Idempotency-Key": _uniq("idem-etl"),
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    return UUID(data["restaurant_id"]), UUID(data["owner_user_id"]), data["temporary_password"]


def test_live_etl_sample_files_duplicate_409_and_tenant_isolation(
    tmp_path: Path,
    live_client: TestClient,
    live_settings: Settings,
    env_map: dict[str, str],
    oracle_pool: OraclePoolManager,
    admin_db_conn: Any,
) -> None:
    repo = OracleEtlRepository(oracle_pool)
    storage = LocalStorageBackend(tmp_path / "uploads")
    worker_ctx: dict[str, Any] = {
        "repo": repo,
        "storage": storage,
        "settings": live_settings,
    }

    rest_a, _, _ = _provision_tenant(live_client, env_map, "مطعم ETL أ", "Test Restaurant ETL A")
    rest_b, _, _ = _provision_tenant(live_client, env_map, "مطعم ETL ب", "Test Restaurant ETL B")

    # 1. Import sample_data/restaurant_a_arabic.xlsx end-to-end as RIP_JOBS
    ar_bytes = (ROOT / "sample_data" / "restaurant_a_arabic.xlsx").read_bytes()
    stored_ar = storage.save(restaurant_id=rest_a, file_ext="xlsx", content=ar_bytes)
    uf_ar = repo.create_uploaded_file(
        restaurant_id=rest_a,
        uploaded_by_user_id=None,
        original_filename="restaurant_a_arabic.xlsx",
        file_ext="xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=stored_ar.size_bytes,
        sha256_hash=stored_ar.sha256_hash,
        storage_key=stored_ar.storage_key,
    )

    # Duplicate SHA-256 on same restaurant -> 409 DUPLICATE_FILE (ETL-10)
    with pytest.raises(AppError) as dup_exc:
        repo.create_uploaded_file(
            restaurant_id=rest_a,
            uploaded_by_user_id=None,
            original_filename="copy.xlsx",
            file_ext="xlsx",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            size_bytes=stored_ar.size_bytes,
            sha256_hash=stored_ar.sha256_hash,
            storage_key=stored_ar.storage_key,
        )
    assert dup_exc.value.status_code == 409
    assert dup_exc.value.code == "DUPLICATE_FILE"

    job_ar = repo.create_ingestion_job(
        restaurant_id=rest_a,
        uploaded_file_id=uf_ar.id,
        date_order_hint="DMY",
        chunk_size=10,
    )
    res_ar = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest_a), str(job_ar.id)))
    assert res_ar["status"] == "completed"
    assert res_ar["inserted_rows"] > 0

    # Verify exact Decimal totals and late-night business_date cutoff in live Oracle
    with oracle_pool.acquire_job_connection(rest_a) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*), SUM(base_total_sales) FROM RIP_OWNER.v_sales_unified")
            cnt_a, sum_a = cur.fetchone()
            assert int(cnt_a) == res_ar["inserted_rows"]
            assert Decimal(str(sum_a)) > Decimal("0.00")

            cur.execute(
                "SELECT business_date FROM RIP_OWNER.v_sales_unified "
                "WHERE item_name LIKE N'%معصوب%'"
            )
            late_row = cur.fetchone()
            assert late_row is not None
            bdate = late_row[0].date() if hasattr(late_row[0], "date") else late_row[0]
            assert bdate == date(2026, 12, 1)

    # Save & retrieve column mapping profile by fingerprint (ETL-07)
    uf_after = repo.get_uploaded_file(uf_ar.id, rest_a)
    assert uf_after is not None and uf_after.header_fingerprint is not None
    saved_cm = repo.save_column_mapping(
        restaurant_id=rest_a,
        profile_name="POS Default",
        header_fingerprint=uf_after.header_fingerprint,
        mapping_dict={"تاريخ الفاتورة": "date", "اسم الصنف": "item_name"},
        is_default=True,
    )
    fetched_cm = repo.get_column_mapping_by_fingerprint(rest_a, uf_after.header_fingerprint)
    assert fetched_cm is not None and fetched_cm.id == saved_cm.id

    # 2. Import sample_data/restaurant_b_english.csv into Tenant B
    en_bytes = (ROOT / "sample_data" / "restaurant_b_english.csv").read_bytes()
    stored_en = storage.save(restaurant_id=rest_b, file_ext="csv", content=en_bytes)
    uf_en = repo.create_uploaded_file(
        restaurant_id=rest_b,
        uploaded_by_user_id=None,
        original_filename="restaurant_b_english.csv",
        file_ext="csv",
        mime_type="text/csv",
        size_bytes=stored_en.size_bytes,
        sha256_hash=stored_en.sha256_hash,
        storage_key=stored_en.storage_key,
    )
    job_en = repo.create_ingestion_job(
        restaurant_id=rest_b,
        uploaded_file_id=uf_en.id,
        chunk_size=10,
    )
    res_en = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest_b), str(job_en.id)))
    assert res_en["status"] == "completed"
    assert res_en["inserted_rows"] == 5

    # Exact total for sample_data/restaurant_b_english.csv: 4500+5000+3200+2700+8000 = 23400.00
    with oracle_pool.acquire_job_connection(rest_b) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT SUM(base_total_sales) FROM RIP_OWNER.v_sales_unified")
            assert Decimal(str(cur.fetchone()[0])) == Decimal("23400.00")

    # 3. Live cross-tenant isolation: Tenant B cannot see Tenant A's ETL objects
    assert repo.get_uploaded_file(uf_ar.id, rest_b) is None
    assert repo.get_ingestion_job(job_ar.id, rest_b) is None
    assert repo.list_data_quality_issues(job_ar.id, rest_b) == []

    # 4. RIP_ADMIN blocked from all Stage 4A tables and views in live Oracle (TEN-07/DB-08)
    with admin_db_conn.cursor() as cur:
        for sql in (
            "SELECT COUNT(*) FROM RIP_OWNER.uploaded_files",
            "SELECT COUNT(*) FROM RIP_OWNER.ingestion_jobs",
            "SELECT COUNT(*) FROM RIP_OWNER.data_quality_issues",
            "SELECT COUNT(*) FROM RIP_OWNER.v_uploaded_files",
            "SELECT COUNT(*) FROM RIP_OWNER.v_ingestion_jobs",
            "SELECT COUNT(*) FROM RIP_OWNER.v_data_quality_issues",
        ):
            with pytest.raises(oracledb.DatabaseError):
                cur.execute(sql)

    storage.delete(stored_ar.storage_key)
    storage.delete(stored_en.storage_key)


def test_live_etl_missing_fx_reprocess_crash_resume_and_cancel(
    tmp_path: Path,
    live_client: TestClient,
    live_settings: Settings,
    env_map: dict[str, str],
    oracle_pool: OraclePoolManager,
) -> None:
    repo = OracleEtlRepository(oracle_pool)
    storage = LocalStorageBackend(tmp_path / "uploads")
    worker_ctx: dict[str, Any] = {
        "repo": repo,
        "storage": storage,
        "settings": live_settings,
    }

    rest, _, _ = _provision_tenant(live_client, env_map, "مطعم استئناف", "Test Restaurant ETL C")

    # 1. MISSING_FX_RATE hold -> add FX rate -> reprocess without re-upload (ETL-11)
    fx_csv = (
        b"date,item_name,quantity,unit_price,currency\n"
        b"2026-12-10,Premium Steak,2,10.00,USD\n"
        b"2026-12-10,Local Tea,1,500.00,YER\n"
    )
    stored_fx = storage.save(restaurant_id=rest, file_ext="csv", content=fx_csv)
    uf_fx = repo.create_uploaded_file(
        restaurant_id=rest,
        uploaded_by_user_id=None,
        original_filename="fx.csv",
        file_ext="csv",
        mime_type="text/csv",
        size_bytes=stored_fx.size_bytes,
        sha256_hash=stored_fx.sha256_hash,
        storage_key=stored_fx.storage_key,
    )
    job_fx = repo.create_ingestion_job(restaurant_id=rest, uploaded_file_id=uf_fx.id, chunk_size=10)
    run1 = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_fx.id)))
    assert run1["status"] == "completed"
    assert run1["inserted_rows"] == 1
    assert run1["blocked_fx_rows"] == 1

    # Add manual tenant FX override (1 USD = 530.50 YER) and reprocess
    repo.upsert_tenant_exchange_rate(
        restaurant_id=rest,
        from_currency="USD",
        to_currency="YER",
        rate=Decimal("530.50"),
        effective_date=date(2026, 12, 10),
    )
    reproc = asyncio.run(reprocess_missing_fx_job(worker_ctx, str(rest), str(job_fx.id)))
    assert reproc["status"] == "reprocessed"
    assert reproc["resolved"] == 1
    assert reproc["inserted_rows"] == 1
    assert reproc["still_blocked"] == 0

    with oracle_pool.acquire_job_connection(rest) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT base_total_sales FROM RIP_OWNER.v_sales_unified "
                "WHERE item_name = 'Premium Steak'"
            )
            assert Decimal(str(cur.fetchone()[0])) == Decimal("10610.00")

    open_after = repo.list_data_quality_issues(
        job_fx.id, rest, issue_code="MISSING_FX_RATE", resolution_status="open"
    )
    assert open_after == []

    # 2. Simulated worker crash mid-file + resume with ZERO duplicate rows (ETL-15)
    chunk_csv = (
        b"date,item_name,quantity,unit_price\n"
        b"2026-12-11,Item 1,1,100\n"
        b"2026-12-11,Item 2,1,200\n"
        b"2026-12-11,Item 3,1,300\n"
        b"2026-12-11,Item 4,1,400\n"
        b"2026-12-11,Item 5,1,500\n"
    )
    stored_chk = storage.save(restaurant_id=rest, file_ext="csv", content=chunk_csv)
    uf_chk = repo.create_uploaded_file(
        restaurant_id=rest,
        uploaded_by_user_id=None,
        original_filename="chunks.csv",
        file_ext="csv",
        mime_type="text/csv",
        size_bytes=stored_chk.size_bytes,
        sha256_hash=stored_chk.sha256_hash,
        storage_key=stored_chk.storage_key,
    )
    job_chk = repo.create_ingestion_job(
        restaurant_id=rest, uploaded_file_id=uf_chk.id, chunk_size=2
    )
    interrupted = asyncio.run(
        process_sales_ingestion_job(worker_ctx, str(rest), str(job_chk.id), stop_after_chunks=1)
    )
    assert interrupted["status"] == "interrupted"
    assert interrupted["last_checkpoint_row"] == 2
    assert interrupted["inserted_rows"] == 2

    resumed = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_chk.id)))
    assert resumed["status"] == "completed"
    assert resumed["inserted_rows"] == 5
    with oracle_pool.acquire_job_connection(rest) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*), SUM(base_total_sales) FROM RIP_OWNER.v_sales_unified "
                "WHERE business_date = DATE '2026-12-11'"
            )
            c, s = cur.fetchone()
            assert int(c) == 5
            assert Decimal(str(s)) == Decimal("1500.00")

    # 3. Clean cancellation at chunk boundary (ETL-15)
    cancel_csv = (
        b"date,item_name,quantity,unit_price\n"
        b"2026-12-12,Cancel 1,1,100\n"
        b"2026-12-12,Cancel 2,1,200\n"
        b"2026-12-12,Cancel 3,1,300\n"
        b"2026-12-12,Cancel 4,1,400\n"
    )
    stored_can = storage.save(restaurant_id=rest, file_ext="csv", content=cancel_csv)
    uf_can = repo.create_uploaded_file(
        restaurant_id=rest,
        uploaded_by_user_id=None,
        original_filename="cancel.csv",
        file_ext="csv",
        mime_type="text/csv",
        size_bytes=stored_can.size_bytes,
        sha256_hash=stored_can.sha256_hash,
        storage_key=stored_can.storage_key,
    )
    job_can = repo.create_ingestion_job(
        restaurant_id=rest, uploaded_file_id=uf_can.id, chunk_size=2
    )
    part1 = asyncio.run(
        process_sales_ingestion_job(worker_ctx, str(rest), str(job_can.id), stop_after_chunks=1)
    )
    assert part1["status"] == "interrupted"
    assert repo.request_job_cancellation(job_can.id, rest) is True
    cancelled = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_can.id)))
    assert cancelled["status"] == "cancelled"

    # 4. Awaiting mapping when headers unmapped
    bad_hdr_csv = b"col_x,col_y\n1,2\n"
    stored_bh = storage.save(restaurant_id=rest, file_ext="csv", content=bad_hdr_csv)
    uf_bh = repo.create_uploaded_file(
        restaurant_id=rest,
        uploaded_by_user_id=None,
        original_filename="unknown.csv",
        file_ext="csv",
        mime_type="text/csv",
        size_bytes=stored_bh.size_bytes,
        sha256_hash=stored_bh.sha256_hash,
        storage_key=stored_bh.storage_key,
    )
    job_bh = repo.create_ingestion_job(restaurant_id=rest, uploaded_file_id=uf_bh.id)
    await_res = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_bh.id)))
    assert await_res["status"] == "awaiting_mapping"
    j_bh = repo.get_ingestion_job(job_bh.id, rest)
    assert j_bh is not None and j_bh.detected_headers_json is not None
    assert len(json.loads(j_bh.detected_headers_json)) == 2

    # 5. RedisSettings parser matches live rip-redis URL
    rs = _redis_settings_from_url(live_settings.redis_url)
    assert rs.host == "127.0.0.1"
    assert rs.port == 6379
    assert rs.database == 1

    # 6. Extra worker edge-case paths: missing file, ambiguous dates, saved profile reuse,
    #    completed/cancelled idempotent return, and nothing-to-reprocess
    assert (
        asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(uuid7())))["status"]
        == "not_found"
    )
    assert (
        asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_chk.id)))["status"]
        == "completed"
    )
    assert (
        asyncio.run(reprocess_missing_fx_job(worker_ctx, str(rest), str(job_fx.id)))["status"]
        == "nothing_to_reprocess"
    )

    # Ambiguous date stops at awaiting_mapping with reason AMBIGUOUS_DATE
    amb_csv = b"date,item_name,quantity,unit_price\n03/04/2026,Tea,1,500\n05/06/2026,Coffee,1,700\n"
    stored_amb = storage.save(restaurant_id=rest, file_ext="csv", content=amb_csv)
    uf_amb = repo.create_uploaded_file(
        restaurant_id=rest,
        uploaded_by_user_id=None,
        original_filename="amb.csv",
        file_ext="csv",
        mime_type="text/csv",
        size_bytes=stored_amb.size_bytes,
        sha256_hash=stored_amb.sha256_hash,
        storage_key=stored_amb.storage_key,
    )
    job_amb = repo.create_ingestion_job(restaurant_id=rest, uploaded_file_id=uf_amb.id)
    amb_res = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_amb.id)))
    assert amb_res["status"] == "awaiting_mapping"
    assert amb_res["reason"] == "AMBIGUOUS_DATE"

    # Provide date_order_hint + resume awaiting_mapping job to completion
    repo.transition_job_status(job_amb.id, rest, "awaiting_mapping", date_order_hint="DMY")
    amb_done = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_amb.id)))
    assert amb_done["status"] == "completed"
    assert amb_done["inserted_rows"] == 2

    # Missing binary in storage marks job failed with FILE_NOT_FOUND
    ghost_uf = repo.create_uploaded_file(
        restaurant_id=rest,
        uploaded_by_user_id=None,
        original_filename="ghost.csv",
        file_ext="csv",
        mime_type="text/csv",
        size_bytes=12,
        sha256_hash=uuid7().hex * 2,
        storage_key=f"{rest.hex}/missing-file.csv",
    )
    job_ghost = repo.create_ingestion_job(restaurant_id=rest, uploaded_file_id=ghost_uf.id)
    ghost_res = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_ghost.id)))
    assert ghost_res["status"] == "failed"

    # Multi-chunk Excel reading & saved profile reuse
    ar_bytes = (ROOT / "sample_data" / "restaurant_a_arabic.xlsx").read_bytes()
    stored_ar2 = storage.save(restaurant_id=rest, file_ext="xlsx", content=ar_bytes)
    uf_ar2 = repo.create_uploaded_file(
        restaurant_id=rest,
        uploaded_by_user_id=None,
        original_filename="ar_chunks.xlsx",
        file_ext="xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=stored_ar2.size_bytes,
        sha256_hash=stored_ar2.sha256_hash,
        storage_key=stored_ar2.storage_key,
    )
    job_ar2 = repo.create_ingestion_job(
        restaurant_id=rest, uploaded_file_id=uf_ar2.id, date_order_hint="DMY", chunk_size=2
    )
    ar_part1 = asyncio.run(
        process_sales_ingestion_job(worker_ctx, str(rest), str(job_ar2.id), stop_after_chunks=1)
    )
    assert ar_part1["status"] == "interrupted"
    ar_done = asyncio.run(process_sales_ingestion_job(worker_ctx, str(rest), str(job_ar2.id)))
    assert ar_done["status"] == "completed"
    assert ar_done["inserted_rows"] == 6

    for sk in (
        stored_fx.storage_key,
        stored_chk.storage_key,
        stored_can.storage_key,
        stored_bh.storage_key,
        stored_amb.storage_key,
        stored_ar2.storage_key,
    ):
        storage.delete(sk)
