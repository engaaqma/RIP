"""Bounded-memory Arq worker for Sales ETL with checkpointing, cancel, and FX reprocess.

Runs strictly as RIP_JOBS via OracleEtlRepository (pkg_ctx.set_job_tenant + clear_tenant).
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Generator, Sequence
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import openpyxl
from arq.connections import RedisSettings

from ai_service_fastapi.app.config import Settings, get_settings
from ai_service_fastapi.app.core.logging import configure_logging, get_logger
from ai_service_fastapi.app.db.etl_repository import OracleEtlRepository
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.schemas.canonical_schema import (
    DateOrderHint,
    FeatureGatingItem,
)
from ai_service_fastapi.app.services.column_mapper import (
    _choose_best_excel_sheet,
    compute_header_fingerprint,
    detect_csv_encoding_and_delimiter,
    detect_header_row,
    map_columns,
)
from ai_service_fastapi.app.services.data_cleaner import (
    clean_sales_rows,
    detect_date_ambiguity,
)
from ai_service_fastapi.app.services.storage import LocalStorageBackend, StorageBackend

logger = get_logger(__name__)


def _has_required_sales_mapping(mapping: dict[str, str]) -> bool:
    fields = set(mapping.values())
    has_base = {"date", "item_name", "quantity"}.issubset(fields)
    has_price = "unit_price" in fields or "total_sales" in fields
    return has_base and has_price


def inspect_file_headers_and_sample(
    raw_bytes: bytes,
    file_ext: str,
    *,
    requested_sheet: str | None = None,
    requested_header_row: int | None = None,
    sample_limit: int = 15,
) -> tuple[list[str], list[list[Any]], int, str | None, str | None, str | None]:
    """Read ONLY the leading rows to detect sheet, encoding, delimiter, headers, and sample."""
    ext = file_ext.strip().lower().lstrip(".")
    if ext == "csv":
        encoding, delimiter = detect_csv_encoding_and_delimiter(raw_bytes)
        text = raw_bytes.decode(encoding, errors="replace")
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        leading: list[list[Any]] = []
        for idx, row in enumerate(reader):
            if idx >= sample_limit + 15:
                break
            leading.append(list(row))
        hdr_idx = (
            requested_header_row if requested_header_row is not None else detect_header_row(leading)
        )
        headers = [
            str(c).strip() or f"column_{i + 1}"
            for i, c in enumerate(leading[hdr_idx] if leading else [])
        ]
        sample_rows = [
            r
            for r in leading[hdr_idx + 1 : hdr_idx + 1 + sample_limit]
            if any(str(c).strip() != "" for c in r)
        ]
        return headers, sample_rows, hdr_idx, None, encoding, delimiter

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        selected_sheet = _choose_best_excel_sheet(wb, requested_sheet)
        ws = wb[selected_sheet]
        leading = []
        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            if idx >= sample_limit + 15:
                break
            leading.append(list(row))
    finally:
        wb.close()

    hdr_idx = (
        requested_header_row if requested_header_row is not None else detect_header_row(leading)
    )
    headers = [
        str(c).strip() if c is not None and str(c).strip() != "" else f"column_{i + 1}"
        for i, c in enumerate(leading[hdr_idx] if leading else [])
    ]
    sample_rows = [
        r
        for r in leading[hdr_idx + 1 : hdr_idx + 1 + sample_limit]
        if any(c is not None and str(c).strip() != "" for c in r)
    ]
    return headers, sample_rows, hdr_idx, selected_sheet, None, None


def iter_tabular_chunks(
    raw_bytes: bytes,
    file_ext: str,
    *,
    header_row_index: int,
    chunk_size: int = 500,
    sheet_name: str | None = None,
    encoding: str | None = None,
    delimiter: str | None = None,
    max_rows: int = 100_000,
) -> Generator[tuple[int, int, list[list[Any]]], None, None]:
    """Yield (chunk_index, start_row_number, chunk_rows) in bounded memory (ETL-15)."""
    ext = file_ext.strip().lower().lstrip(".")
    chunk_index = 0
    row_number = 1
    total_yielded = 0
    buffer: list[list[Any]] = []

    if ext == "csv":
        det_enc, det_delim = (
            (encoding, delimiter)
            if encoding and delimiter
            else detect_csv_encoding_and_delimiter(raw_bytes)
        )
        text = raw_bytes.decode(det_enc, errors="replace")
        reader = csv.reader(io.StringIO(text), delimiter=det_delim)
        for idx, row in enumerate(reader):
            if idx <= header_row_index:
                continue
            if not any(str(c).strip() != "" for c in row):
                continue
            total_yielded += 1
            if total_yielded > max_rows:
                raise ValueError(f"Row count exceeds limit ({max_rows})")
            buffer.append(list(row))
            if len(buffer) >= chunk_size:
                yield chunk_index, row_number, buffer
                row_number += len(buffer)
                chunk_index += 1
                buffer = []
        if buffer:
            yield chunk_index, row_number, buffer
        return

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        selected = _choose_best_excel_sheet(wb, sheet_name)
        ws = wb[selected]
        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            if idx <= header_row_index:
                continue
            if not any(c is not None and str(c).strip() != "" for c in row):
                continue
            total_yielded += 1
            if total_yielded > max_rows:
                raise ValueError(f"Row count exceeds limit ({max_rows})")
            buffer.append(list(row))
            if len(buffer) >= chunk_size:
                yield chunk_index, row_number, buffer
                row_number += len(buffer)
                chunk_index += 1
                buffer = []
        if buffer:
            yield chunk_index, row_number, buffer
    finally:
        wb.close()


def _parse_row_numbers_from_issues(
    refs: Sequence[str | None], fallback_rows: Sequence[int]
) -> set[int]:
    targets: set[int] = set()
    for ref, row_num in zip(refs, fallback_rows, strict=False):
        if ref and ":row:" in ref:
            tail = ref.rsplit(":row:", 1)[-1]
            if tail.isdigit():
                targets.add(int(tail))
                continue
        if row_num > 0:
            targets.add(row_num)
    return targets


async def process_sales_ingestion_job(
    ctx: dict[str, Any],
    restaurant_id_hex: str,
    job_id_hex: str,
    *,
    stop_after_chunks: int | None = None,
) -> dict[str, Any]:
    """Process a Sales ETL ingestion job through the ETL-15 state machine."""
    repo: OracleEtlRepository = ctx["repo"]
    storage: StorageBackend = ctx["storage"]
    settings: Settings = ctx.get("settings") or get_settings()

    restaurant_id = UUID(restaurant_id_hex)
    job_id = UUID(job_id_hex)

    job = repo.get_ingestion_job(job_id, restaurant_id)
    if job is None:
        return {"status": "not_found", "job_id": str(job_id)}
    if job.status in ("completed", "cancelled"):
        return {"status": job.status, "job_id": str(job_id)}

    try:
        uploaded = repo.get_uploaded_file(job.uploaded_file_id, restaurant_id)
        if uploaded is None:
            repo.transition_job_status(
                job_id,
                restaurant_id,
                "failed",
                error_code="FILE_NOT_FOUND",
                error_message_ar="الملف الأصلي غير موجود في التخزين.",
                error_message_en="Original uploaded file was not found in storage.",
            )
            return {"status": "failed", "reason": "file_not_found"}

        raw_bytes = storage.read_bytes(uploaded.storage_key)
        rest_cfg = repo.get_restaurant_settings(restaurant_id)

        # Phase A: Parsing & header/mapping detection
        if job.status in ("uploaded", "failed"):
            job = repo.transition_job_status(
                job_id, restaurant_id, "parsing", increment_attempt=True
            )
            headers, sample_rows, hdr_idx, sheet_name, encoding, delimiter = (
                inspect_file_headers_and_sample(
                    raw_bytes,
                    uploaded.file_ext,
                    requested_sheet=uploaded.sheet_name,
                    requested_header_row=uploaded.header_row_index,
                )
            )
            fingerprint = compute_header_fingerprint(headers)
            repo.update_uploaded_file_metadata(
                uploaded.id,
                restaurant_id,
                sheet_name=sheet_name,
                detected_encoding=encoding,
                detected_delimiter=delimiter,
                header_row_index=hdr_idx,
                header_fingerprint=fingerprint,
                row_count_estimate=uploaded.row_count_estimate,
            )
            uploaded = repo.get_uploaded_file(uploaded.id, restaurant_id)
            assert uploaded is not None

            candidates = map_columns(
                headers,
                sample_rows,
                threshold=settings.etl_mapping_confidence_threshold,
            )
            headers_meta_json = json.dumps(
                [c.model_dump(mode="json") for c in candidates],
                ensure_ascii=False,
            )

            # Reuse confirmed mapping JSON on job, else lookup saved profile by fingerprint
            resolved_mapping: dict[str, str]
            if job.mapping_json:
                resolved_mapping = dict(json.loads(job.mapping_json))
            else:
                saved = repo.get_column_mapping_by_fingerprint(
                    restaurant_id, fingerprint, dataset_type=job.dataset_type
                )
                if saved is not None:
                    resolved_mapping = dict(json.loads(saved.mapping_json))
                else:
                    resolved_mapping = {
                        c.source_column: c.canonical_field
                        for c in candidates
                        if c.canonical_field is not None
                    }

            if not _has_required_sales_mapping(resolved_mapping):
                repo.transition_job_status(
                    job_id,
                    restaurant_id,
                    "awaiting_mapping",
                    detected_headers_json=headers_meta_json,
                )
                return {
                    "status": "awaiting_mapping",
                    "job_id": str(job_id),
                    "header_fingerprint": fingerprint,
                }

            # Ambiguous date check before loading (ETL-04)
            date_col = next((s for s, t in resolved_mapping.items() if t == "date"), None)
            if not job.date_order_hint and date_col in headers:
                d_idx = headers.index(date_col)
                sample_dates = [r[d_idx] for r in sample_rows if d_idx < len(r)]
                if detect_date_ambiguity(sample_dates) == "AMBIGUOUS":
                    repo.transition_job_status(
                        job_id,
                        restaurant_id,
                        "awaiting_mapping",
                        mapping_json=json.dumps(resolved_mapping, ensure_ascii=False),
                        detected_headers_json=headers_meta_json,
                    )
                    return {
                        "status": "awaiting_mapping",
                        "job_id": str(job_id),
                        "reason": "AMBIGUOUS_DATE",
                    }

            job = repo.transition_job_status(
                job_id,
                restaurant_id,
                "validating",
                mapping_json=json.dumps(resolved_mapping, ensure_ascii=False),
                detected_headers_json=headers_meta_json,
            )
        else:
            if job.status == "awaiting_mapping":
                if not job.mapping_json:
                    return {"status": "awaiting_mapping", "job_id": str(job_id)}
                job = repo.transition_job_status(
                    job_id, restaurant_id, "validating", increment_attempt=True
                )
            elif job.status == "parsing":
                if not job.mapping_json:
                    return {"status": "awaiting_mapping", "job_id": str(job_id)}
                job = repo.transition_job_status(job_id, restaurant_id, "validating")
            headers, _, hdr_idx, sheet_name, encoding, delimiter = inspect_file_headers_and_sample(
                raw_bytes,
                uploaded.file_ext,
                requested_sheet=uploaded.sheet_name,
                requested_header_row=uploaded.header_row_index,
            )
            resolved_mapping = dict(json.loads(job.mapping_json or "{}"))

        if not _has_required_sales_mapping(resolved_mapping):
            repo.transition_job_status(job_id, restaurant_id, "awaiting_mapping")
            return {"status": "awaiting_mapping", "job_id": str(job_id)}

        if job.status == "validating":
            job = repo.transition_job_status(job_id, restaurant_id, "loading")

        # Phase B: Chunked loading with resume checkpoint & cancellation check (ETL-15)
        fx_rates = repo.get_exchange_rates_for_restaurant(restaurant_id, rest_cfg.base_currency)
        checkpoint_row = job.last_checkpoint_row
        processed_rows = job.processed_rows
        inserted_rows = job.inserted_rows
        skipped_rows = job.skipped_duplicate_rows
        rejected_rows = job.rejected_rows
        blocked_fx_rows = job.blocked_fx_rows
        chunks_processed_now = 0
        final_gating: list[FeatureGatingItem] = []

        date_hint: DateOrderHint | None = (
            job.date_order_hint  # type: ignore[assignment]
            if job.date_order_hint in ("DMY", "MDY", "ISO")
            else None
        )

        for chunk_idx, start_row, chunk_rows in iter_tabular_chunks(
            raw_bytes,
            uploaded.file_ext,
            header_row_index=hdr_idx,
            chunk_size=job.chunk_size,
            sheet_name=sheet_name,
            encoding=encoding,
            delimiter=delimiter,
            max_rows=settings.upload_max_rows,
        ):
            # Cancellation checked cleanly at every chunk boundary (ETL-15)
            if repo.is_cancel_requested(job_id, restaurant_id):
                repo.transition_job_status(job_id, restaurant_id, "cancelled")
                return {
                    "status": "cancelled",
                    "job_id": str(job_id),
                    "last_checkpoint_row": checkpoint_row,
                    "inserted_rows": inserted_rows,
                }

            chunk_end_row = start_row + len(chunk_rows) - 1
            if chunk_end_row <= checkpoint_row:
                continue

            # Trim partial chunk if resuming mid-chunk
            effective_rows = chunk_rows
            effective_start = start_row
            if start_row <= checkpoint_row:
                skip_offset = checkpoint_row - start_row + 1
                effective_rows = chunk_rows[skip_offset:]
                effective_start = checkpoint_row + 1

            cleaned = clean_sales_rows(
                restaurant_id=restaurant_id,
                headers=headers,
                rows=effective_rows,
                column_mapping=resolved_mapping,
                timezone_name=rest_cfg.timezone,
                business_day_cutoff_hour=rest_cfg.business_day_cutoff_hour,
                base_currency=rest_cfg.base_currency,
                exchange_rates=fx_rates,
                date_order_hint=date_hint,
                extra_data_max_bytes=settings.etl_extra_data_max_bytes,
                chunk_index=chunk_idx,
                start_row_number=effective_start,
            )
            final_gating = cleaned.feature_gating

            ins_cnt, db_skip_cnt = repo.insert_sales_rows_idempotent(
                restaurant_id, cleaned.valid_rows, source_channel="import"
            )
            repo.insert_data_quality_issues(job_id, restaurant_id, cleaned.issues)

            checkpoint_row = chunk_end_row
            processed_rows += len(effective_rows)
            inserted_rows += ins_cnt
            skipped_rows += cleaned.skipped_duplicate_rows + db_skip_cnt
            rejected_rows += cleaned.rejected_rows
            blocked_fx_rows += cleaned.blocked_fx_rows

            repo.update_job_checkpoint(
                job_id,
                restaurant_id,
                last_checkpoint_row=checkpoint_row,
                processed_rows=processed_rows,
                inserted_rows=inserted_rows,
                skipped_duplicate_rows=skipped_rows,
                rejected_rows=rejected_rows,
                blocked_fx_rows=blocked_fx_rows,
            )

            chunks_processed_now += 1
            if stop_after_chunks is not None and chunks_processed_now >= stop_after_chunks:
                # Simulated mid-job worker crash/interruption hook for checkpoint-resume tests
                return {
                    "status": "interrupted",
                    "job_id": str(job_id),
                    "last_checkpoint_row": checkpoint_row,
                    "inserted_rows": inserted_rows,
                }

        gating_json = json.dumps(
            [g.model_dump(mode="json") for g in final_gating],
            ensure_ascii=False,
        )
        repo.transition_job_status(
            job_id,
            restaurant_id,
            "completed",
            total_rows=processed_rows,
            feature_gating_json=gating_json,
        )
        return {
            "status": "completed",
            "job_id": str(job_id),
            "processed_rows": processed_rows,
            "inserted_rows": inserted_rows,
            "skipped_duplicate_rows": skipped_rows,
            "rejected_rows": rejected_rows,
            "blocked_fx_rows": blocked_fx_rows,
        }
    except Exception as exc:
        logger.error("sales_etl_worker_failed", job_id=str(job_id), error_type=type(exc).__name__)
        try:
            repo.transition_job_status(
                job_id,
                restaurant_id,
                "failed",
                error_code="WORKER_ERROR",
                error_message_ar="حدث خطأ أثناء معالجة الملف. حاول استئناف المهمة أو راجع الملف.",
                error_message_en="An error occurred while processing the file. Retry or inspect.",
            )
        except Exception:
            logger.warning("sales_etl_failed_status_update_error", job_id=str(job_id))
        return {"status": "failed", "job_id": str(job_id), "error_type": type(exc).__name__}


async def reprocess_missing_fx_job(
    ctx: dict[str, Any],
    restaurant_id_hex: str,
    job_id_hex: str,
) -> dict[str, Any]:
    """Reprocess rows previously held for MISSING_FX_RATE without re-uploading (ETL-11, DB-14)."""
    repo: OracleEtlRepository = ctx["repo"]
    storage: StorageBackend = ctx["storage"]
    settings: Settings = ctx.get("settings") or get_settings()

    restaurant_id = UUID(restaurant_id_hex)
    job_id = UUID(job_id_hex)

    job = repo.get_ingestion_job(job_id, restaurant_id)
    if job is None:
        return {"status": "not_found", "job_id": str(job_id)}
    open_fx_issues = repo.list_data_quality_issues(
        job_id, restaurant_id, issue_code="MISSING_FX_RATE", resolution_status="open"
    )
    if not open_fx_issues:
        return {"status": "nothing_to_reprocess", "resolved": 0, "still_blocked": 0}

    uploaded = repo.get_uploaded_file(job.uploaded_file_id, restaurant_id)
    if uploaded is None:
        return {"status": "file_not_found", "resolved": 0, "still_blocked": len(open_fx_issues)}

    rest_cfg = repo.get_restaurant_settings(restaurant_id)
    fx_rates = repo.get_exchange_rates_for_restaurant(restaurant_id, rest_cfg.base_currency)
    raw_bytes = storage.read_bytes(uploaded.storage_key)
    headers, _, hdr_idx, sheet_name, encoding, delimiter = inspect_file_headers_and_sample(
        raw_bytes,
        uploaded.file_ext,
        requested_sheet=uploaded.sheet_name,
        requested_header_row=uploaded.header_row_index,
    )
    target_rows = _parse_row_numbers_from_issues(
        [i.reprocess_ref for i in open_fx_issues],
        [i.row_number for i in open_fx_issues],
    )
    issue_by_row: dict[int, UUID] = {i.row_number: i.id for i in open_fx_issues}
    mapping = dict(json.loads(job.mapping_json or "{}"))
    date_hint: DateOrderHint | None = (
        job.date_order_hint  # type: ignore[assignment]
        if job.date_order_hint in ("DMY", "MDY", "ISO")
        else None
    )

    resolved_ids: list[UUID] = []
    inserted_total = 0
    still_blocked = 0

    for chunk_idx, start_row, chunk_rows in iter_tabular_chunks(
        raw_bytes,
        uploaded.file_ext,
        header_row_index=hdr_idx,
        chunk_size=job.chunk_size,
        sheet_name=sheet_name,
        encoding=encoding,
        delimiter=delimiter,
        max_rows=settings.upload_max_rows,
    ):
        for offset, row in enumerate(chunk_rows):
            rnum = start_row + offset
            if rnum not in target_rows:
                continue
            cleaned = clean_sales_rows(
                restaurant_id=restaurant_id,
                headers=headers,
                rows=[row],
                column_mapping=mapping,
                timezone_name=rest_cfg.timezone,
                business_day_cutoff_hour=rest_cfg.business_day_cutoff_hour,
                base_currency=rest_cfg.base_currency,
                exchange_rates=fx_rates,
                date_order_hint=date_hint,
                extra_data_max_bytes=settings.etl_extra_data_max_bytes,
                chunk_index=chunk_idx,
                start_row_number=rnum,
            )
            if cleaned.blocked_fx_rows > 0:
                still_blocked += 1
                continue
            ins_cnt, _ = repo.insert_sales_rows_idempotent(
                restaurant_id, cleaned.valid_rows, source_channel="import"
            )
            inserted_total += ins_cnt
            if rnum in issue_by_row:
                resolved_ids.append(issue_by_row[rnum])

    if resolved_ids:
        repo.mark_issues_resolution(resolved_ids, restaurant_id, "resolved")
        repo.update_job_checkpoint(
            job_id,
            restaurant_id,
            last_checkpoint_row=job.last_checkpoint_row,
            processed_rows=job.processed_rows,
            inserted_rows=job.inserted_rows + inserted_total,
            skipped_duplicate_rows=job.skipped_duplicate_rows,
            rejected_rows=job.rejected_rows,
            blocked_fx_rows=max(0, job.blocked_fx_rows - len(resolved_ids)),
        )

    return {
        "status": "reprocessed",
        "resolved": len(resolved_ids),
        "inserted_rows": inserted_total,
        "still_blocked": still_blocked,
    }


def _redis_settings_from_url(redis_url: str) -> RedisSettings:
    parsed = urlparse(redis_url)
    db_num = 0
    if parsed.path and parsed.path.lstrip("/").isdigit():
        db_num = int(parsed.path.lstrip("/"))
    return RedisSettings(
        host=parsed.hostname or "localhost",
        port=parsed.port or 6379,
        password=parsed.password,
        database=db_num,
    )


async def _on_startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    pool = OraclePoolManager(settings)
    pool.init_jobs_pool()
    ctx["settings"] = settings
    ctx["oracle_pool"] = pool
    ctx["repo"] = OracleEtlRepository(pool)
    ctx["storage"] = LocalStorageBackend(settings.upload_storage_dir)


async def _on_shutdown(ctx: dict[str, Any]) -> None:
    pool: OraclePoolManager | None = ctx.get("oracle_pool")
    if pool is not None:
        pool.close()


class WorkerSettings:
    """Arq worker configuration connecting to rip-redis and Oracle RIP_JOBS."""

    functions = [process_sales_ingestion_job, reprocess_missing_fx_job]
    on_startup = _on_startup
    on_shutdown = _on_shutdown
    redis_settings = _redis_settings_from_url(get_settings().redis_url)
    max_jobs = 4
    job_timeout = 300
