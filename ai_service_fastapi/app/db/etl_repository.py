"""Oracle ETL repository strictly using secured v_* views (TEN-04/05/11, DB-03/14)."""

from __future__ import annotations

import json
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import oracledb
from pydantic import BaseModel

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import raw16_to_uuid, uuid7, uuid_to_raw16
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.schemas.canonical_schema import (
    ALLOWED_JOB_TRANSITIONS,
    CanonicalSalesRow,
    CurrencyCode,
    DataQualityIssueRecord,
    IssueResolution,
)


def _read_clob(val: Any) -> str | None:
    if val is None:
        return None
    if hasattr(val, "read"):
        return str(val.read())
    return str(val)


def _to_dec(val: Any) -> Decimal:
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val))


class RestaurantEtlSettings(BaseModel):
    restaurant_id: UUID
    timezone: str
    business_day_cutoff_hour: int
    base_currency: CurrencyCode


class UploadedFileRecord(BaseModel):
    id: UUID
    restaurant_id: UUID
    uploaded_by_user_id: UUID | None = None
    dataset_type: str
    original_filename: str
    file_ext: str
    mime_type: str | None = None
    size_bytes: int
    sha256_hash: str
    storage_key: str
    sheet_name: str | None = None
    detected_encoding: str | None = None
    detected_delimiter: str | None = None
    header_row_index: int | None = None
    header_fingerprint: str | None = None
    row_count_estimate: int | None = None
    expires_at: datetime
    purged_at: datetime | None = None


class IngestionJobRecord(BaseModel):
    id: UUID
    restaurant_id: UUID
    uploaded_file_id: UUID
    column_mapping_id: UUID | None = None
    dataset_type: str
    status: str
    mapping_json: str | None = None
    detected_headers_json: str | None = None
    feature_gating_json: str | None = None
    date_order_hint: str | None = None
    total_rows: int = 0
    processed_rows: int = 0
    inserted_rows: int = 0
    skipped_duplicate_rows: int = 0
    rejected_rows: int = 0
    blocked_fx_rows: int = 0
    last_checkpoint_row: int = 0
    chunk_size: int = 500
    current_attempt: int = 0
    cancel_requested: bool = False
    error_code: str | None = None
    error_message_ar: str | None = None
    error_message_en: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class ColumnMappingRecord(BaseModel):
    id: UUID
    restaurant_id: UUID
    dataset_type: str
    profile_name: str
    header_fingerprint: str
    mapping_json: str
    is_default: bool


class StoredIssueRecord(BaseModel):
    id: UUID
    restaurant_id: UUID
    ingestion_job_id: UUID
    row_number: int
    column_name: str | None = None
    issue_code: str
    severity: str
    message_ar: str
    message_en: str
    resolution_status: str
    missing_currency: str | None = None
    effective_date: date | None = None
    reprocess_ref: str | None = None


class OracleEtlRepository:
    """Data-access layer for Stage 4A ETL using ONLY RIP_APP / RIP_JOBS secured views."""

    def __init__(self, pool_manager: OraclePoolManager) -> None:
        self._pool = pool_manager

    @contextmanager
    def _conn(
        self,
        *,
        restaurant_id: UUID,
        session_id: UUID | None = None,
    ) -> Generator[Any, None, None]:
        if session_id is not None:
            with self._pool.acquire_tenant_connection(session_id) as conn:
                yield conn
        else:
            with self._pool.acquire_job_connection(restaurant_id) as conn:
                yield conn

    def get_restaurant_settings(
        self,
        restaurant_id: UUID,
        *,
        session_id: UUID | None = None,
    ) -> RestaurantEtlSettings:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, timezone, business_day_cutoff_hour, base_currency
                    FROM RIP_OWNER.v_restaurants_self
                    """
                )
                row = cur.fetchone()
                if row is None:
                    raise AppError(
                        status_code=404,
                        code="NOT_FOUND",
                        message_ar="المطعم غير موجود.",
                        message_en="Restaurant not found.",
                    )
                return RestaurantEtlSettings(
                    restaurant_id=raw16_to_uuid(row[0]),
                    timezone=str(row[1]),
                    business_day_cutoff_hour=int(row[2]),
                    base_currency=str(row[3]),  # type: ignore[arg-type]
                )

    def create_uploaded_file(
        self,
        *,
        restaurant_id: UUID,
        uploaded_by_user_id: UUID | None,
        dataset_type: str = "sales",
        original_filename: str,
        file_ext: str,
        mime_type: str | None,
        size_bytes: int,
        sha256_hash: str,
        storage_key: str,
        retention_days: int = 30,
        session_id: UUID | None = None,
    ) -> UploadedFileRecord:
        file_id = uuid7()
        expires_at = datetime.now(UTC) + timedelta(days=retention_days)
        try:
            with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO RIP_OWNER.v_uploaded_files (
                            id, restaurant_id, uploaded_by_user_id, dataset_type,
                            original_filename, file_ext, mime_type, size_bytes,
                            sha256_hash, storage_key, expires_at
                        ) VALUES (
                            :fid, :rid, :user_id, :dtype, :fname, :ext, :mime, :sz,
                            :sha, :skey, :exp
                        )
                        """,
                        {
                            "fid": uuid_to_raw16(file_id),
                            "rid": uuid_to_raw16(restaurant_id),
                            "user_id": uuid_to_raw16(uploaded_by_user_id)
                            if uploaded_by_user_id
                            else None,
                            "dtype": dataset_type,
                            "fname": original_filename,
                            "ext": file_ext,
                            "mime": mime_type,
                            "sz": size_bytes,
                            "sha": sha256_hash.lower(),
                            "skey": storage_key,
                            "exp": expires_at,
                        },
                    )
                conn.commit()
        except oracledb.IntegrityError as exc:
            if "ORA-00001" in str(exc):
                raise AppError(
                    status_code=409,
                    code="DUPLICATE_FILE",
                    message_ar=(
                        "تم رفع هذا الملف مسبقاً لهذا المطعم. لا يمكن استيراد نفس الملف مرتين."
                    ),
                    message_en=(
                        "This file has already been uploaded for this restaurant "
                        "(duplicate SHA-256)."
                    ),
                ) from exc
            raise
        return UploadedFileRecord(
            id=file_id,
            restaurant_id=restaurant_id,
            uploaded_by_user_id=uploaded_by_user_id,
            dataset_type=dataset_type,
            original_filename=original_filename,
            file_ext=file_ext,
            mime_type=mime_type,
            size_bytes=size_bytes,
            sha256_hash=sha256_hash.lower(),
            storage_key=storage_key,
            expires_at=expires_at,
        )

    def get_uploaded_file(
        self,
        file_id: UUID,
        restaurant_id: UUID,
        *,
        session_id: UUID | None = None,
    ) -> UploadedFileRecord | None:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, uploaded_by_user_id, dataset_type,
                           original_filename, file_ext, mime_type, size_bytes,
                           sha256_hash, storage_key, sheet_name, detected_encoding,
                           detected_delimiter, header_row_index, header_fingerprint,
                           row_count_estimate, expires_at, purged_at
                    FROM RIP_OWNER.v_uploaded_files
                    WHERE id = :fid
                    """,
                    {"fid": uuid_to_raw16(file_id)},
                )
                r = cur.fetchone()
                if r is None:
                    return None
                return UploadedFileRecord(
                    id=raw16_to_uuid(r[0]),
                    restaurant_id=raw16_to_uuid(r[1]),
                    uploaded_by_user_id=raw16_to_uuid(r[2]) if r[2] else None,
                    dataset_type=str(r[3]),
                    original_filename=str(r[4]),
                    file_ext=str(r[5]),
                    mime_type=str(r[6]) if r[6] is not None else None,
                    size_bytes=int(r[7]),
                    sha256_hash=str(r[8]),
                    storage_key=str(r[9]),
                    sheet_name=str(r[10]) if r[10] is not None else None,
                    detected_encoding=str(r[11]) if r[11] is not None else None,
                    detected_delimiter=str(r[12]) if r[12] is not None else None,
                    header_row_index=int(r[13]) if r[13] is not None else None,
                    header_fingerprint=str(r[14]) if r[14] is not None else None,
                    row_count_estimate=int(r[15]) if r[15] is not None else None,
                    expires_at=r[16],
                    purged_at=r[17],
                )

    def update_uploaded_file_metadata(
        self,
        file_id: UUID,
        restaurant_id: UUID,
        *,
        sheet_name: str | None = None,
        detected_encoding: str | None = None,
        detected_delimiter: str | None = None,
        header_row_index: int | None = None,
        header_fingerprint: str | None = None,
        row_count_estimate: int | None = None,
        session_id: UUID | None = None,
    ) -> None:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE RIP_OWNER.v_uploaded_files
                    SET sheet_name         = :sname,
                        detected_encoding  = :enc,
                        detected_delimiter = :delim,
                        header_row_index   = :hidx,
                        header_fingerprint = :hfp,
                        row_count_estimate = :rcnt,
                        updated_at         = SYSTIMESTAMP
                    WHERE id = :fid
                    """,
                    {
                        "fid": uuid_to_raw16(file_id),
                        "sname": sheet_name,
                        "enc": detected_encoding,
                        "delim": detected_delimiter,
                        "hidx": header_row_index,
                        "hfp": header_fingerprint,
                        "rcnt": row_count_estimate,
                    },
                )
            conn.commit()

    def create_ingestion_job(
        self,
        *,
        restaurant_id: UUID,
        uploaded_file_id: UUID,
        dataset_type: str = "sales",
        chunk_size: int = 500,
        mapping_json: str | None = None,
        column_mapping_id: UUID | None = None,
        date_order_hint: str | None = None,
        session_id: UUID | None = None,
    ) -> IngestionJobRecord:
        job_id = uuid7()
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_ingestion_jobs (
                        id, restaurant_id, uploaded_file_id, column_mapping_id,
                        dataset_type, status, mapping_json, date_order_hint, chunk_size
                    ) VALUES (
                        :jid, :rid, :fid, :cmid, :dtype, 'uploaded', :mjson, :dhint, :csize
                    )
                    """,
                    {
                        "jid": uuid_to_raw16(job_id),
                        "rid": uuid_to_raw16(restaurant_id),
                        "fid": uuid_to_raw16(uploaded_file_id),
                        "cmid": uuid_to_raw16(column_mapping_id) if column_mapping_id else None,
                        "dtype": dataset_type,
                        "mjson": mapping_json,
                        "dhint": date_order_hint,
                        "csize": chunk_size,
                    },
                )
            conn.commit()
        return IngestionJobRecord(
            id=job_id,
            restaurant_id=restaurant_id,
            uploaded_file_id=uploaded_file_id,
            column_mapping_id=column_mapping_id,
            dataset_type=dataset_type,
            status="uploaded",
            mapping_json=mapping_json,
            date_order_hint=date_order_hint,
            chunk_size=chunk_size,
        )

    def get_ingestion_job(
        self,
        job_id: UUID,
        restaurant_id: UUID,
        *,
        session_id: UUID | None = None,
    ) -> IngestionJobRecord | None:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, uploaded_file_id, column_mapping_id,
                           dataset_type, status, mapping_json, detected_headers_json,
                           feature_gating_json, date_order_hint, total_rows,
                           processed_rows, inserted_rows, skipped_duplicate_rows,
                           rejected_rows, blocked_fx_rows, last_checkpoint_row,
                           chunk_size, current_attempt, cancel_requested,
                           error_code, error_message_ar, error_message_en,
                           started_at, completed_at
                    FROM RIP_OWNER.v_ingestion_jobs
                    WHERE id = :jid
                    """,
                    {"jid": uuid_to_raw16(job_id)},
                )
                r = cur.fetchone()
                if r is None:
                    return None
                return IngestionJobRecord(
                    id=raw16_to_uuid(r[0]),
                    restaurant_id=raw16_to_uuid(r[1]),
                    uploaded_file_id=raw16_to_uuid(r[2]),
                    column_mapping_id=raw16_to_uuid(r[3]) if r[3] else None,
                    dataset_type=str(r[4]),
                    status=str(r[5]),
                    mapping_json=_read_clob(r[6]),
                    detected_headers_json=_read_clob(r[7]),
                    feature_gating_json=_read_clob(r[8]),
                    date_order_hint=str(r[9]) if r[9] is not None else None,
                    total_rows=int(r[10]),
                    processed_rows=int(r[11]),
                    inserted_rows=int(r[12]),
                    skipped_duplicate_rows=int(r[13]),
                    rejected_rows=int(r[14]),
                    blocked_fx_rows=int(r[15]),
                    last_checkpoint_row=int(r[16]),
                    chunk_size=int(r[17]),
                    current_attempt=int(r[18]),
                    cancel_requested=int(r[19]) == 1,
                    error_code=str(r[20]) if r[20] is not None else None,
                    error_message_ar=str(r[21]) if r[21] is not None else None,
                    error_message_en=str(r[22]) if r[22] is not None else None,
                    started_at=r[23],
                    completed_at=r[24],
                )

    def transition_job_status(
        self,
        job_id: UUID,
        restaurant_id: UUID,
        new_status: str,
        *,
        mapping_json: str | None = None,
        detected_headers_json: str | None = None,
        feature_gating_json: str | None = None,
        date_order_hint: str | None = None,
        total_rows: int | None = None,
        error_code: str | None = None,
        error_message_ar: str | None = None,
        error_message_en: str | None = None,
        increment_attempt: bool = False,
        session_id: UUID | None = None,
    ) -> IngestionJobRecord:
        current = self.get_ingestion_job(job_id, restaurant_id, session_id=session_id)
        if current is None:
            raise AppError(
                status_code=404,
                code="NOT_FOUND",
                message_ar="مهمة الاستيراد غير موجودة.",
                message_en="Ingestion job not found.",
            )
        if new_status != current.status:
            allowed = ALLOWED_JOB_TRANSITIONS.get(current.status, frozenset())
            if new_status not in allowed:
                raise ValueError(f"Invalid job transition: {current.status} -> {new_status}")

        now_utc = datetime.now(UTC)
        started_at = current.started_at or (now_utc if new_status == "parsing" else None)
        completed_at = (
            now_utc if new_status in ("completed", "failed", "cancelled") else current.completed_at
        )
        next_attempt = current.current_attempt + (1 if increment_attempt else 0)

        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE RIP_OWNER.v_ingestion_jobs
                    SET status                = :st,
                        mapping_json          = :mjson,
                        detected_headers_json = :hjson,
                        feature_gating_json   = :gjson,
                        date_order_hint       = :dhint,
                        total_rows            = :trows,
                        error_code            = :ecode,
                        error_message_ar      = :emar,
                        error_message_en      = :emen,
                        started_at            = :sat,
                        completed_at          = :cat,
                        current_attempt       = :att,
                        updated_at            = SYSTIMESTAMP
                    WHERE id = :jid
                    """,
                    {
                        "jid": uuid_to_raw16(job_id),
                        "st": new_status,
                        "mjson": mapping_json if mapping_json is not None else current.mapping_json,
                        "hjson": (
                            detected_headers_json
                            if detected_headers_json is not None
                            else current.detected_headers_json
                        ),
                        "gjson": (
                            feature_gating_json
                            if feature_gating_json is not None
                            else current.feature_gating_json
                        ),
                        "dhint": (
                            date_order_hint
                            if date_order_hint is not None
                            else current.date_order_hint
                        ),
                        "trows": total_rows if total_rows is not None else current.total_rows,
                        "ecode": error_code,
                        "emar": error_message_ar,
                        "emen": error_message_en,
                        "sat": started_at,
                        "cat": completed_at,
                        "att": next_attempt,
                    },
                )
            conn.commit()
        updated = self.get_ingestion_job(job_id, restaurant_id, session_id=session_id)
        assert updated is not None
        return updated

    def update_job_checkpoint(
        self,
        job_id: UUID,
        restaurant_id: UUID,
        *,
        last_checkpoint_row: int,
        processed_rows: int,
        inserted_rows: int,
        skipped_duplicate_rows: int,
        rejected_rows: int,
        blocked_fx_rows: int,
        session_id: UUID | None = None,
    ) -> None:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE RIP_OWNER.v_ingestion_jobs
                    SET last_checkpoint_row    = :cp,
                        processed_rows         = :proc,
                        inserted_rows          = :ins,
                        skipped_duplicate_rows = :skip,
                        rejected_rows          = :rej,
                        blocked_fx_rows        = :bfx,
                        updated_at             = SYSTIMESTAMP
                    WHERE id = :jid
                    """,
                    {
                        "jid": uuid_to_raw16(job_id),
                        "cp": last_checkpoint_row,
                        "proc": processed_rows,
                        "ins": inserted_rows,
                        "skip": skipped_duplicate_rows,
                        "rej": rejected_rows,
                        "bfx": blocked_fx_rows,
                    },
                )
            conn.commit()

    def request_job_cancellation(
        self,
        job_id: UUID,
        restaurant_id: UUID,
        *,
        session_id: UUID | None = None,
    ) -> bool:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE RIP_OWNER.v_ingestion_jobs
                    SET cancel_requested = 1,
                        updated_at       = SYSTIMESTAMP
                    WHERE id = :jid
                      AND status NOT IN ('completed', 'cancelled')
                    """,
                    {"jid": uuid_to_raw16(job_id)},
                )
                ok = bool(cur.rowcount and cur.rowcount > 0)
            conn.commit()
        return ok

    def is_cancel_requested(self, job_id: UUID, restaurant_id: UUID) -> bool:
        with self._conn(restaurant_id=restaurant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT cancel_requested FROM RIP_OWNER.v_ingestion_jobs WHERE id = :jid",
                    {"jid": uuid_to_raw16(job_id)},
                )
                row = cur.fetchone()
                return bool(row and int(row[0]) == 1)

    def insert_data_quality_issues(
        self,
        job_id: UUID,
        restaurant_id: UUID,
        issues: Sequence[DataQualityIssueRecord],
        *,
        session_id: UUID | None = None,
    ) -> int:
        if not issues:
            return 0
        payload = [
            {
                "iid": uuid_to_raw16(uuid7()),
                "rid": uuid_to_raw16(restaurant_id),
                "jid": uuid_to_raw16(job_id),
                "rnum": iss.row_number,
                "cname": iss.column_name,
                "icode": iss.issue_code,
                "sev": iss.severity,
                "mar": iss.message_ar[:500],
                "men": iss.message_en[:500],
                "rst": iss.resolution_status,
                "mcur": iss.missing_currency,
                "edate": iss.effective_date,
                "rref": iss.reprocess_ref,
            }
            for iss in issues
        ]
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO RIP_OWNER.v_data_quality_issues (
                        id, restaurant_id, ingestion_job_id, row_number, column_name,
                        issue_code, severity, message_ar, message_en, resolution_status,
                        missing_currency, effective_date, reprocess_ref
                    ) VALUES (
                        :iid, :rid, :jid, :rnum, :cname, :icode, :sev, :mar, :men, :rst,
                        :mcur, :edate, :rref
                    )
                    """,
                    payload,
                )
            conn.commit()
        return len(payload)

    def list_data_quality_issues(
        self,
        job_id: UUID,
        restaurant_id: UUID,
        *,
        issue_code: str | None = None,
        resolution_status: str | None = None,
        session_id: UUID | None = None,
    ) -> list[StoredIssueRecord]:
        sql = """
            SELECT id, restaurant_id, ingestion_job_id, row_number, column_name,
                   issue_code, severity, message_ar, message_en, resolution_status,
                   missing_currency, effective_date, reprocess_ref
            FROM RIP_OWNER.v_data_quality_issues
            WHERE ingestion_job_id = :jid
              AND (:icode IS NULL OR issue_code = :icode)
              AND (:rst IS NULL OR resolution_status = :rst)
            ORDER BY row_number ASC, created_at ASC
        """
        params: dict[str, Any] = {
            "jid": uuid_to_raw16(job_id),
            "icode": issue_code,
            "rst": resolution_status,
        }
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return [
                    StoredIssueRecord(
                        id=raw16_to_uuid(r[0]),
                        restaurant_id=raw16_to_uuid(r[1]),
                        ingestion_job_id=raw16_to_uuid(r[2]),
                        row_number=int(r[3]),
                        column_name=str(r[4]) if r[4] is not None else None,
                        issue_code=str(r[5]),
                        severity=str(r[6]),
                        message_ar=str(r[7]),
                        message_en=str(r[8]),
                        resolution_status=str(r[9]),
                        missing_currency=str(r[10]) if r[10] is not None else None,
                        effective_date=r[11].date() if isinstance(r[11], datetime) else r[11],
                        reprocess_ref=str(r[12]) if r[12] is not None else None,
                    )
                    for r in cur.fetchall()
                ]

    def mark_issues_resolution(
        self,
        issue_ids: Sequence[UUID],
        restaurant_id: UUID,
        resolution_status: IssueResolution,
        *,
        session_id: UUID | None = None,
    ) -> int:
        if not issue_ids:
            return 0
        resolved_at = datetime.now(UTC) if resolution_status == "resolved" else None
        payload = [
            {"iid": uuid_to_raw16(i), "rst": resolution_status, "rat": resolved_at}
            for i in issue_ids
        ]
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    UPDATE RIP_OWNER.v_data_quality_issues
                    SET resolution_status = :rst,
                        resolved_at       = :rat,
                        updated_at        = SYSTIMESTAMP
                    WHERE id = :iid
                    """,
                    payload,
                )
            conn.commit()
        return len(payload)

    def save_column_mapping(
        self,
        *,
        restaurant_id: UUID,
        dataset_type: str = "sales",
        profile_name: str,
        header_fingerprint: str,
        mapping_dict: dict[str, str],
        is_default: bool = False,
        session_id: UUID | None = None,
    ) -> ColumnMappingRecord:
        cm_id = uuid7()
        mapping_json = json.dumps(mapping_dict, ensure_ascii=False)
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_column_mappings (
                        id, restaurant_id, dataset_type, profile_name,
                        header_fingerprint, mapping_json, is_default
                    ) VALUES (
                        :cmid, :rid, :dtype, :pname, :hfp, :mjson, :isdef
                    )
                    """,
                    {
                        "cmid": uuid_to_raw16(cm_id),
                        "rid": uuid_to_raw16(restaurant_id),
                        "dtype": dataset_type,
                        "pname": profile_name,
                        "hfp": header_fingerprint,
                        "mjson": mapping_json,
                        "isdef": 1 if is_default else 0,
                    },
                )
            conn.commit()
        return ColumnMappingRecord(
            id=cm_id,
            restaurant_id=restaurant_id,
            dataset_type=dataset_type,
            profile_name=profile_name,
            header_fingerprint=header_fingerprint,
            mapping_json=mapping_json,
            is_default=is_default,
        )

    def get_column_mapping_by_fingerprint(
        self,
        restaurant_id: UUID,
        header_fingerprint: str,
        *,
        dataset_type: str = "sales",
        session_id: UUID | None = None,
    ) -> ColumnMappingRecord | None:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, dataset_type, profile_name,
                           header_fingerprint, mapping_json, is_default
                    FROM RIP_OWNER.v_column_mappings
                    WHERE dataset_type = :dtype
                      AND header_fingerprint = :hfp
                    ORDER BY is_default DESC, updated_at DESC
                    FETCH FIRST 1 ROWS ONLY
                    """,
                    {"dtype": dataset_type, "hfp": header_fingerprint},
                )
                r = cur.fetchone()
                if r is None:
                    return None
                return ColumnMappingRecord(
                    id=raw16_to_uuid(r[0]),
                    restaurant_id=raw16_to_uuid(r[1]),
                    dataset_type=str(r[2]),
                    profile_name=str(r[3]),
                    header_fingerprint=str(r[4]),
                    mapping_json=_read_clob(r[5]) or "{}",
                    is_default=int(r[6]) == 1,
                )

    def list_column_mappings(
        self,
        restaurant_id: UUID,
        *,
        dataset_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
        session_id: UUID | None = None,
    ) -> list[ColumnMappingRecord]:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, dataset_type, profile_name,
                           header_fingerprint, mapping_json, is_default
                    FROM RIP_OWNER.v_column_mappings
                    WHERE (:dtype IS NULL OR dataset_type = :dtype)
                    ORDER BY is_default DESC, updated_at DESC
                    OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                    """,
                    {"dtype": dataset_type, "off": offset, "lim": limit},
                )
                return [
                    ColumnMappingRecord(
                        id=raw16_to_uuid(r[0]),
                        restaurant_id=raw16_to_uuid(r[1]),
                        dataset_type=str(r[2]),
                        profile_name=str(r[3]),
                        header_fingerprint=str(r[4]),
                        mapping_json=_read_clob(r[5]) or "{}",
                        is_default=int(r[6]) == 1,
                    )
                    for r in cur.fetchall()
                ]

    def get_column_mapping_by_id(
        self,
        mapping_id: UUID,
        restaurant_id: UUID,
        *,
        session_id: UUID | None = None,
    ) -> ColumnMappingRecord | None:
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, dataset_type, profile_name,
                           header_fingerprint, mapping_json, is_default
                    FROM RIP_OWNER.v_column_mappings
                    WHERE id = :cmid
                    """,
                    {"cmid": uuid_to_raw16(mapping_id)},
                )
                r = cur.fetchone()
                if r is None:
                    return None
                return ColumnMappingRecord(
                    id=raw16_to_uuid(r[0]),
                    restaurant_id=raw16_to_uuid(r[1]),
                    dataset_type=str(r[2]),
                    profile_name=str(r[3]),
                    header_fingerprint=str(r[4]),
                    mapping_json=_read_clob(r[5]) or "{}",
                    is_default=int(r[6]) == 1,
                )

    def get_exchange_rates_for_restaurant(
        self,
        restaurant_id: UUID,
        base_currency: CurrencyCode,
        *,
        session_id: UUID | None = None,
    ) -> dict[tuple[str, date], Decimal]:
        """Return {(from_currency, effective_date): rate}; tenant override beats global (ARC-22)."""
        rates: dict[tuple[str, date], Decimal] = {}
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                # Global rows (restaurant_id IS NULL) ordered first so tenant overrides overwrite
                cur.execute(
                    """
                    SELECT from_currency, effective_date, rate
                    FROM RIP_OWNER.v_exchange_rates
                    WHERE to_currency = :to_cur
                    ORDER BY CASE WHEN restaurant_id IS NULL THEN 0 ELSE 1 END,
                             effective_date ASC
                    """,
                    {"to_cur": base_currency},
                )
                for row in cur.fetchall():
                    eff = row[1].date() if isinstance(row[1], datetime) else row[1]
                    rates[(str(row[0]).upper(), eff)] = _to_dec(row[2])
        return rates

    def upsert_tenant_exchange_rate(
        self,
        *,
        restaurant_id: UUID,
        from_currency: CurrencyCode,
        to_currency: CurrencyCode,
        rate: Decimal,
        effective_date: date,
        session_id: UUID | None = None,
    ) -> UUID:
        fx_id = uuid7()
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_tenant_exchange_rates (
                        id, restaurant_id, from_currency, to_currency, rate, effective_date
                    ) VALUES (:fid, :rid, :fc, :tc, :rt, :ed)
                    """,
                    {
                        "fid": uuid_to_raw16(fx_id),
                        "rid": uuid_to_raw16(restaurant_id),
                        "fc": from_currency,
                        "tc": to_currency,
                        "rt": rate,
                        "ed": effective_date,
                    },
                )
            conn.commit()
        return fx_id

    def get_existing_sales_hashes(
        self,
        restaurant_id: UUID,
        hashes: Sequence[str],
        *,
        session_id: UUID | None = None,
    ) -> set[str]:
        if not hashes:
            return set()
        found: set[str] = set()
        with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
            with conn.cursor() as cur:
                for start in range(0, len(hashes), 500):
                    batch = list(hashes[start : start + 500])
                    cur.execute(
                        """
                        SELECT s.deterministic_hash
                        FROM RIP_OWNER.v_sales_unified s
                        JOIN JSON_TABLE(
                            :batch_json, '$[*]'
                            COLUMNS (h VARCHAR2(64) PATH '$')
                        ) jt ON s.deterministic_hash = jt.h
                        """,
                        {"batch_json": json.dumps(batch)},
                    )
                    for row in cur.fetchall():
                        found.add(str(row[0]))
        return found

    def insert_sales_rows_idempotent(
        self,
        restaurant_id: UUID,
        rows: Sequence[CanonicalSalesRow],
        *,
        source_channel: str = "import",
        session_id: UUID | None = None,
    ) -> tuple[int, int]:
        """Insert cleaned sales rows idempotently via deterministic_hash (ETL-10)."""
        if not rows:
            return 0, 0
        hashes = [r.deterministic_hash for r in rows]
        existing = self.get_existing_sales_hashes(restaurant_id, hashes, session_id=session_id)
        to_insert: list[dict[str, Any]] = []
        skipped = 0
        for row in rows:
            if row.deterministic_hash in existing:
                skipped += 1
                continue
            existing.add(row.deterministic_hash)
            to_insert.append(
                {
                    "sid": uuid_to_raw16(uuid7()),
                    "rid": uuid_to_raw16(restaurant_id),
                    "bname": row.branch_name,
                    "dhash": row.deterministic_hash,
                    "bdate": row.business_date,
                    "sat": row.sold_at,
                    "iname": row.item_name,
                    "cat": row.category,
                    "qty": row.quantity,
                    "uprice": row.unit_price,
                    "tsales": row.total_sales,
                    "cost": row.cost,
                    "ocur": row.original_currency,
                    "fx": row.exchange_rate,
                    "buprice": row.base_unit_price,
                    "btsales": row.base_total_sales,
                    "bcost": row.base_cost,
                    "sname": row.staff_name,
                    "src": source_channel,
                    "extra": json.dumps(row.extra_data, ensure_ascii=False)
                    if row.extra_data
                    else None,
                }
            )
        if to_insert:
            with self._conn(restaurant_id=restaurant_id, session_id=session_id) as conn:
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO RIP_OWNER.v_sales_unified (
                            id, restaurant_id, branch_name, deterministic_hash,
                            business_date, sold_at, item_name, category, quantity,
                            unit_price, total_sales, cost, original_currency,
                            exchange_rate, base_unit_price, base_total_sales,
                            base_cost, staff_name, source_channel, extra_data
                        ) VALUES (
                            :sid, :rid, :bname, :dhash, :bdate, :sat, :iname, :cat,
                            :qty, :uprice, :tsales, :cost, :ocur, :fx, :buprice,
                            :btsales, :bcost, :sname, :src, :extra
                        )
                        """,
                        to_insert,
                    )
                conn.commit()
        return len(to_insert), skipped
