"""Stage 4A Sales Upload, Column Mapping, Job Polling, and FX Reprocess Router.

Strictly adheres to API-02/04/11/12/13, TEN-06 (never accepts restaurant_id from user),
ETL-01..17, and DB-14 (Polling only — no WebSockets).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.logging import request_id_ctx
from ai_service_fastapi.app.db.etl_repository import OracleEtlRepository
from ai_service_fastapi.app.db.repository import AuthRepository, SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    get_app_settings,
    get_auth_repo,
    get_etl_repo,
    get_job_enqueuer,
    get_redis_store,
    get_storage_backend,
    require_read_access,
    require_role,
    require_write_access,
)
from ai_service_fastapi.app.schemas.canonical_schema import (
    ALL_CANONICAL_FIELDS,
    FeatureGatingItem,
    MappingProfile,
)
from ai_service_fastapi.app.schemas.upload import (
    ConfirmMappingRequest,
    ImportMappingRequest,
    IngestionJobStatusResponse,
    JobEnqueueResponse,
    JobIssueItem,
    SavedMappingResponse,
    UploadSalesResponse,
)
from ai_service_fastapi.app.services.column_mapper import (
    build_mapping_preview,
    compute_header_fingerprint,
    export_mapping_profile,
    list_excel_sheets,
    map_columns,
)
from ai_service_fastapi.app.services.data_cleaner import (
    detect_date_ambiguity,
    evaluate_feature_gating,
)
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore, extract_client_ip
from ai_service_fastapi.app.services.storage import StorageBackend
from ai_service_fastapi.app.services.upload_security import validate_and_inspect_upload
from ai_service_fastapi.app.workers.sales_etl_worker import inspect_file_headers_and_sample

router = APIRouter(prefix="/api/v1/upload", tags=["sales-upload-etl"])

_TEMPLATE_PATH = Path(__file__).resolve().parents[3] / "sample_data" / "standard_template.xlsx"


def _validate_sales_mapping(mappings: dict[str, str]) -> dict[str, str]:
    valid_targets = set(ALL_CANONICAL_FIELDS)
    cleaned: dict[str, str] = {}
    for src, target in mappings.items():
        s = src.strip()
        t = target.strip()
        if not s or not t:
            continue
        if t not in valid_targets:
            raise AppError(
                status_code=422,
                code="INVALID_CANONICAL_FIELD",
                message_ar=f"الحقل القياسي '{t}' غير معروف. اختر حقلاً صالحاً من القائمة.",
                message_en=f"Unknown canonical field '{t}'.",
            )
        cleaned[s] = t

    values = set(cleaned.values())
    missing = [f for f in ("date", "item_name", "quantity") if f not in values]
    if "unit_price" not in values and "total_sales" not in values:
        missing.append("unit_price|total_sales")
    if missing:
        raise AppError(
            status_code=422,
            code="MISSING_REQUIRED_MAPPING",
            message_ar=(f"يجب ربط الحقول الأساسية قبل المعالجة: {', '.join(missing)}."),
            message_en=f"Required canonical fields must be mapped: {', '.join(missing)}.",
        )
    return cleaned


@router.get("/template")
def download_standard_template(
    _principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
) -> FileResponse:
    """Download the canonical Excel template (ETL-17)."""
    if not _TEMPLATE_PATH.is_file():
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="القالب القياسي غير متوفر حالياً.",
            message_en="Standard template file is not available.",
        )
    return FileResponse(
        path=str(_TEMPLATE_PATH),
        filename="standard_template.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("", response_model=UploadSalesResponse, status_code=201)
async def upload_sales_file(
    request: Request,
    file: UploadFile = File(...),
    sheet_name: str | None = Form(default=None),
    header_row_index: int | None = Form(default=None, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    settings: Settings = Depends(get_app_settings),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
    storage: StorageBackend = Depends(get_storage_backend),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
) -> UploadSalesResponse:
    """Validate, store, detect headers/mappings, and return 10-row preview (ETL-01..14)."""
    assert principal.active_restaurant_id is not None
    client_ip = extract_client_ip(request, settings)
    redis_store.check_rate_limit(
        bucket="upload",
        subject=str(principal.active_restaurant_id),
        max_requests=30,
        window_seconds=300,
    )

    content = await file.read(settings.upload_max_bytes + 1)
    validated = validate_and_inspect_upload(file.filename or "upload", content, settings)

    stored = storage.save(
        restaurant_id=principal.active_restaurant_id,
        file_ext=validated.file_ext,
        content=content,
    )
    try:
        uploaded = etl_repo.create_uploaded_file(
            restaurant_id=principal.active_restaurant_id,
            uploaded_by_user_id=principal.user_id,
            dataset_type="sales",
            original_filename=validated.sanitized_filename,
            file_ext=validated.file_ext,
            mime_type=validated.mime_type,
            size_bytes=validated.size_bytes,
            sha256_hash=validated.sha256_hash,
            storage_key=stored.storage_key,
            retention_days=settings.upload_retention_days,
            session_id=principal.session_id,
        )
    except Exception:
        storage.delete(stored.storage_key)
        raise

    try:
        available_sheets = list_excel_sheets(content) if validated.file_ext == "xlsx" else None
        headers, sample_rows, hdr_idx, sel_sheet, encoding, delimiter = (
            inspect_file_headers_and_sample(
                content,
                validated.file_ext,
                requested_sheet=sheet_name,
                requested_header_row=header_row_index,
                sample_limit=10,
            )
        )
    except Exception as exc:
        storage.delete(stored.storage_key)
        raise AppError(
            status_code=422,
            code="PARSE_ERROR",
            message_ar="تعذر قراءة محتوى الملف. تأكد أن الملف صالح وغير تالف.",
            message_en="Could not parse file contents. Verify it is valid and retry.",
        ) from exc

    fingerprint = compute_header_fingerprint(headers)
    etl_repo.update_uploaded_file_metadata(
        uploaded.id,
        principal.active_restaurant_id,
        sheet_name=sel_sheet,
        detected_encoding=encoding,
        detected_delimiter=delimiter,
        header_row_index=hdr_idx,
        header_fingerprint=fingerprint,
        row_count_estimate=len(sample_rows),
        session_id=principal.session_id,
    )

    candidates = map_columns(
        headers,
        sample_rows,
        threshold=settings.etl_mapping_confidence_threshold,
    )
    matched_profile = etl_repo.get_column_mapping_by_fingerprint(
        principal.active_restaurant_id,
        fingerprint,
        dataset_type="sales",
        session_id=principal.session_id,
    )
    preview_map: dict[str, str]
    if matched_profile is not None:
        preview_map = dict(json.loads(matched_profile.mapping_json))
    else:
        preview_map = {
            c.source_column: c.canonical_field for c in candidates if c.canonical_field is not None
        }

    # Check date ambiguity on sample rows (ETL-04)
    date_col = next((s for s, t in preview_map.items() if t == "date"), None)
    detected_order: str | None = None
    needs_clarification = False
    if date_col in headers:
        d_idx = headers.index(date_col)
        date_vals = [r[d_idx] for r in sample_rows if d_idx < len(r)]
        detected_order = detect_date_ambiguity(date_vals)
        needs_clarification = detected_order == "AMBIGUOUS"

    gating = evaluate_feature_gating(mapped_fields=set(preview_map.values()))
    preview = build_mapping_preview(sample_rows, headers, preview_map, limit=10)

    job = etl_repo.create_ingestion_job(
        restaurant_id=principal.active_restaurant_id,
        uploaded_file_id=uploaded.id,
        dataset_type="sales",
        column_mapping_id=matched_profile.id if matched_profile else None,
        session_id=principal.session_id,
    )
    etl_repo.transition_job_status(
        job.id,
        principal.active_restaurant_id,
        "parsing",
        increment_attempt=True,
        session_id=principal.session_id,
    )
    etl_repo.transition_job_status(
        job.id,
        principal.active_restaurant_id,
        "awaiting_mapping",
        detected_headers_json=json.dumps(
            [c.model_dump(mode="json") for c in candidates], ensure_ascii=False
        ),
        feature_gating_json=json.dumps(
            [g.model_dump(mode="json") for g in gating], ensure_ascii=False
        ),
        session_id=principal.session_id,
    )

    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="SALES_FILE_UPLOADED",
        target_type="ingestion_job",
        target_id=str(job.id),
        metadata={"filename": validated.sanitized_filename, "sha256": validated.sha256_hash},
        request_id=request_id_ctx.get(),
        ip_address=client_ip,
    )

    return UploadSalesResponse(
        job_id=job.id,
        file_id=uploaded.id,
        status="awaiting_mapping",
        sanitized_filename=validated.sanitized_filename,
        file_ext=validated.file_ext,  # type: ignore[arg-type]
        size_bytes=validated.size_bytes,
        sha256_hash=validated.sha256_hash,
        sheet_name=sel_sheet,
        available_sheets=available_sheets,
        detected_encoding=encoding,
        detected_delimiter=delimiter,
        header_row_index=hdr_idx,
        header_fingerprint=fingerprint,
        detected_date_order=detected_order,
        needs_date_clarification=needs_clarification,
        matched_profile_id=matched_profile.id if matched_profile else None,
        matched_profile_name=matched_profile.profile_name if matched_profile else None,
        suggested_mappings=candidates,
        preview_rows=preview,
        feature_gating=gating,
    )


@router.post("/{job_id}/confirm-mapping", response_model=JobEnqueueResponse)
async def confirm_mapping_and_enqueue(
    job_id: UUID,
    payload: ConfirmMappingRequest,
    request: Request,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    settings: Settings = Depends(get_app_settings),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
    enqueuer: Any = Depends(get_job_enqueuer),
) -> JobEnqueueResponse:
    """Confirm/adjust column mapping, optionally save profile, and enqueue Arq job."""
    assert principal.active_restaurant_id is not None
    job = etl_repo.get_ingestion_job(
        job_id, principal.active_restaurant_id, session_id=principal.session_id
    )
    if job is None:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="مهمة الاستيراد غير موجودة.",
            message_en="Ingestion job not found.",
        )
    if job.status not in ("awaiting_mapping", "failed"):
        raise AppError(
            status_code=409,
            code="INVALID_JOB_STATE",
            message_ar="لا يمكن تعديل الربط لهذه المهمة في حالتها الحالية.",
            message_en=f"Cannot confirm mapping when job status is '{job.status}'.",
        )

    cleaned_map = _validate_sales_mapping(payload.mappings)
    saved_profile_id: UUID | None = None
    if payload.save_profile_name:
        uploaded = etl_repo.get_uploaded_file(
            job.uploaded_file_id, principal.active_restaurant_id, session_id=principal.session_id
        )
        if uploaded and uploaded.header_fingerprint:
            saved = etl_repo.save_column_mapping(
                restaurant_id=principal.active_restaurant_id,
                dataset_type=job.dataset_type,
                profile_name=payload.save_profile_name,
                header_fingerprint=uploaded.header_fingerprint,
                mapping_dict=cleaned_map,
                is_default=payload.is_default_profile,
                session_id=principal.session_id,
            )
            saved_profile_id = saved.id

    gating = evaluate_feature_gating(mapped_fields=set(cleaned_map.values()))
    etl_repo.transition_job_status(
        job_id,
        principal.active_restaurant_id,
        "validating",
        mapping_json=json.dumps(cleaned_map, ensure_ascii=False),
        feature_gating_json=json.dumps(
            [g.model_dump(mode="json") for g in gating], ensure_ascii=False
        ),
        date_order_hint=payload.date_order_hint,
        session_id=principal.session_id,
    )

    arq_job_id = await enqueuer(
        "process_sales_ingestion_job",
        str(principal.active_restaurant_id),
        str(job_id),
    )

    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="SALES_MAPPING_CONFIRMED",
        target_type="ingestion_job",
        target_id=str(job_id),
        metadata={"saved_profile_id": str(saved_profile_id) if saved_profile_id else None},
        request_id=request_id_ctx.get(),
        ip_address=extract_client_ip(request, settings),
    )
    return JobEnqueueResponse(
        job_id=job_id,
        status="validating",
        arq_job_id=arq_job_id,
        saved_profile_id=saved_profile_id,
    )


@router.get("/jobs/{job_id}", response_model=IngestionJobStatusResponse)
def get_job_status(
    job_id: UUID,
    include_issues: bool = Query(default=True),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
) -> IngestionJobStatusResponse:
    """Poll ingestion job progress, issues, and feature gating (API-11)."""
    assert principal.active_restaurant_id is not None
    job = etl_repo.get_ingestion_job(
        job_id, principal.active_restaurant_id, session_id=principal.session_id
    )
    if job is None:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="مهمة الاستيراد غير موجودة.",
            message_en="Ingestion job not found.",
        )

    gating_items: list[FeatureGatingItem] = []
    if job.feature_gating_json:
        gating_items = [
            FeatureGatingItem.model_validate(item) for item in json.loads(job.feature_gating_json)
        ]

    issues: list[JobIssueItem] = []
    if include_issues:
        stored_issues = etl_repo.list_data_quality_issues(
            job_id, principal.active_restaurant_id, session_id=principal.session_id
        )
        issues = [
            JobIssueItem(
                id=i.id,
                row_number=i.row_number,
                column_name=i.column_name,
                issue_code=i.issue_code,
                severity=i.severity,
                message_ar=i.message_ar,
                message_en=i.message_en,
                resolution_status=i.resolution_status,
                missing_currency=i.missing_currency,
                effective_date=i.effective_date,
                reprocess_ref=i.reprocess_ref,
            )
            for i in stored_issues
        ]

    return IngestionJobStatusResponse(
        job_id=job.id,
        uploaded_file_id=job.uploaded_file_id,
        dataset_type=job.dataset_type,
        status=job.status,
        total_rows=job.total_rows,
        processed_rows=job.processed_rows,
        inserted_rows=job.inserted_rows,
        skipped_duplicate_rows=job.skipped_duplicate_rows,
        rejected_rows=job.rejected_rows,
        blocked_fx_rows=job.blocked_fx_rows,
        last_checkpoint_row=job.last_checkpoint_row,
        cancel_requested=job.cancel_requested,
        error_code=job.error_code,
        error_message_ar=job.error_message_ar,
        error_message_en=job.error_message_en,
        started_at=job.started_at,
        completed_at=job.completed_at,
        feature_gating=gating_items,
        issues=issues,
    )


@router.post("/jobs/{job_id}/cancel", response_model=JobEnqueueResponse)
def cancel_job(
    job_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
) -> JobEnqueueResponse:
    """Request clean job cancellation at the next chunk boundary (ETL-15)."""
    assert principal.active_restaurant_id is not None
    ok = etl_repo.request_job_cancellation(
        job_id, principal.active_restaurant_id, session_id=principal.session_id
    )
    if not ok:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="المهمة غير موجودة أو أنها مكتملة/ملغاة مسبقاً.",
            message_en="Job not found or already completed/cancelled.",
        )
    job = etl_repo.get_ingestion_job(
        job_id, principal.active_restaurant_id, session_id=principal.session_id
    )
    if job and job.status in ("uploaded", "awaiting_mapping"):
        etl_repo.transition_job_status(
            job_id,
            principal.active_restaurant_id,
            "cancelled",
            session_id=principal.session_id,
        )
        return JobEnqueueResponse(job_id=job_id, status="cancelled")
    return JobEnqueueResponse(job_id=job_id, status=job.status if job else "cancelling")


@router.post("/jobs/{job_id}/resume", response_model=JobEnqueueResponse)
async def resume_job(
    job_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
    enqueuer: Any = Depends(get_job_enqueuer),
) -> JobEnqueueResponse:
    """Resume a failed or interrupted ingestion job from its last checkpoint (ETL-15)."""
    assert principal.active_restaurant_id is not None
    job = etl_repo.get_ingestion_job(
        job_id, principal.active_restaurant_id, session_id=principal.session_id
    )
    if job is None:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="مهمة الاستيراد غير موجودة.",
            message_en="Ingestion job not found.",
        )
    if job.status in ("completed", "cancelled"):
        raise AppError(
            status_code=409,
            code="INVALID_JOB_STATE",
            message_ar="لا يمكن استئناف مهمة مكتملة أو ملغاة.",
            message_en=f"Cannot resume job in status '{job.status}'.",
        )
    arq_job_id = await enqueuer(
        "process_sales_ingestion_job",
        str(principal.active_restaurant_id),
        str(job_id),
    )
    return JobEnqueueResponse(job_id=job_id, status=job.status, arq_job_id=arq_job_id)


@router.post("/jobs/{job_id}/reprocess-fx", response_model=JobEnqueueResponse)
async def reprocess_missing_fx(
    job_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
    enqueuer: Any = Depends(get_job_enqueuer),
) -> JobEnqueueResponse:
    """Trigger background reprocessing of held MISSING_FX_RATE rows without re-upload (ETL-11)."""
    assert principal.active_restaurant_id is not None
    job = etl_repo.get_ingestion_job(
        job_id, principal.active_restaurant_id, session_id=principal.session_id
    )
    if job is None:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="مهمة الاستيراد غير موجودة.",
            message_en="Ingestion job not found.",
        )
    arq_job_id = await enqueuer(
        "reprocess_missing_fx_job",
        str(principal.active_restaurant_id),
        str(job_id),
    )
    return JobEnqueueResponse(job_id=job_id, status="reprocessing_fx", arq_job_id=arq_job_id)


@router.get("/mappings", response_model=list[SavedMappingResponse])
def list_saved_mappings(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
) -> list[SavedMappingResponse]:
    """List saved column mapping profiles for the active restaurant (ETL-07)."""
    assert principal.active_restaurant_id is not None
    rows = etl_repo.list_column_mappings(
        principal.active_restaurant_id,
        dataset_type="sales",
        limit=limit,
        offset=offset,
        session_id=principal.session_id,
    )
    return [
        SavedMappingResponse(
            id=r.id,
            dataset_type=r.dataset_type,
            profile_name=r.profile_name,
            header_fingerprint=r.header_fingerprint,
            mappings=dict(json.loads(r.mapping_json)),
            is_default=r.is_default,
        )
        for r in rows
    ]


@router.get("/mappings/{mapping_id}/export")
def export_saved_mapping(
    mapping_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
) -> JSONResponse:
    """Export a saved mapping profile as portable JSON (ETL-07)."""
    assert principal.active_restaurant_id is not None
    rec = etl_repo.get_column_mapping_by_id(
        mapping_id, principal.active_restaurant_id, session_id=principal.session_id
    )
    if rec is None:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="قالب ربط الأعمدة غير موجود.",
            message_en="Mapping profile not found.",
        )
    profile = MappingProfile(
        dataset_type=rec.dataset_type,
        header_fingerprint=rec.header_fingerprint,
        mappings=dict(json.loads(rec.mapping_json)),
    )
    exported = json.loads(export_mapping_profile(profile))
    return JSONResponse(content=exported)


@router.post("/mappings/import", response_model=SavedMappingResponse, status_code=201)
def import_saved_mapping(
    payload: ImportMappingRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: OracleEtlRepository = Depends(get_etl_repo),
) -> SavedMappingResponse:
    """Import a mapping profile JSON into the active restaurant (ETL-07)."""
    assert principal.active_restaurant_id is not None
    cleaned = _validate_sales_mapping(payload.mappings)
    saved = etl_repo.save_column_mapping(
        restaurant_id=principal.active_restaurant_id,
        dataset_type=payload.dataset_type,
        profile_name=payload.profile_name,
        header_fingerprint=payload.header_fingerprint,
        mapping_dict=cleaned,
        is_default=payload.is_default,
        session_id=principal.session_id,
    )
    return SavedMappingResponse(
        id=saved.id,
        dataset_type=saved.dataset_type,
        profile_name=saved.profile_name,
        header_fingerprint=saved.header_fingerprint,
        mappings=cleaned,
        is_default=saved.is_default,
    )
