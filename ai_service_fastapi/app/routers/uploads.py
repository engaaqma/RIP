"""Stage 4A/4B ETL upload, column mapping, Arq dispatch, FX reprocessing, and alias routes."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import FileResponse

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.logging import request_id_ctx
from ai_service_fastapi.app.db.etl_repository import ETLRepository
from ai_service_fastapi.app.db.repository import AuthRepository, SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    JobDispatcher,
    get_app_settings,
    get_auth_repo,
    get_etl_repo,
    get_job_dispatcher,
    get_redis_store,
    get_storage_backend,
    require_read_access,
    require_role,
    require_write_access,
)
from ai_service_fastapi.app.schemas.canonical_schema import (
    DATASET_FIELDS,
    SALES_PRICE_OR_TOTAL_FIELDS,
    DatasetType,
    evaluate_sales_feature_gating,
)
from ai_service_fastapi.app.schemas.etl import (
    ColumnMappingImportRequest,
    ColumnMappingProfileItem,
    ConfirmMappingRequest,
    DataQualityIssueItem,
    FeatureStatusSchema,
    IngestionJobStatusResponse,
    MappingSuggestionItem,
    PreviewRowPair,
    ProductAliasCreateRequest,
    ProductAliasResponse,
    ReprocessFxResponse,
    UploadInitResponse,
)
from ai_service_fastapi.app.services.column_mapper import (
    compute_header_fingerprint,
    parse_tabular_file,
    suggest_column_mappings,
)
from ai_service_fastapi.app.services.data_cleaner import (
    analyze_date_order,
    build_preview_rows,
    clean_sales_chunk,
)
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore, extract_client_ip
from ai_service_fastapi.app.services.storage_backend import StorageBackend
from ai_service_fastapi.app.services.upload_security import validate_upload_file

router = APIRouter(prefix="/api/v1", tags=["etl-uploads"])

_TEMPLATE_PATH = Path(__file__).resolve().parents[3] / "sample_data" / "standard_template.xlsx"


def _to_feature_schemas(present: set[str], dataset_type: DatasetType) -> list[FeatureStatusSchema]:
    if dataset_type != "sales":
        return []
    return [
        FeatureStatusSchema(
            feature=f.feature,
            available=f.available,
            code=f.code,
            reason_ar=f.reason_ar,
            reason_en=f.reason_en,
        )
        for f in evaluate_sales_feature_gating(present)
    ]


@router.get("/upload/template")
def download_standard_template(
    _principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
) -> FileResponse:
    """Download standard_template.xlsx (ETL-17)."""
    if not _TEMPLATE_PATH.exists():
        raise AppError(
            status_code=404,
            code="TEMPLATE_NOT_FOUND",
            message_ar="ملف القالب القياسي غير متوفر حالياً.",
            message_en="Standard template workbook is unavailable.",
        )
    return FileResponse(
        path=str(_TEMPLATE_PATH),
        filename="standard_template.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/upload", response_model=UploadInitResponse, status_code=201)
async def upload_dataset_file(
    request: Request,
    file: UploadFile = File(...),
    dataset_type: DatasetType = Query(default="sales"),
    sheet_name: str | None = Query(default=None),
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    settings: Settings = Depends(get_app_settings),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
    storage: StorageBackend = Depends(get_storage_backend),
) -> UploadInitResponse:
    """Upload .xlsx/.csv file, inspect headers, detect mappings & 10-row preview (ETL-01..17)."""
    assert principal.active_restaurant_id is not None
    ip = extract_client_ip(request, settings)
    redis_store.check_rate_limit(
        bucket="upload",
        subject=f"{principal.active_restaurant_id.hex}:{ip}",
        max_requests=settings.rate_limit_upload_max,
        window_seconds=settings.rate_limit_upload_window_seconds,
    )

    content = await file.read()
    ext = validate_upload_file(
        file.filename or "upload",
        content,
        max_bytes=settings.upload_max_bytes,
    )
    file_sha256 = hashlib.sha256(content).hexdigest()
    if etl_repo.check_duplicate_file_sha256(principal.session_id, file_sha256):
        raise AppError(
            status_code=409,
            code="DUPLICATE_FILE",
            message_ar="تم رفع هذا الملف مسبقاً لنفس المطعم. لا يمكن تكرار نفس الملف.",
            message_en="This exact file was already uploaded for this restaurant.",
        )

    table = parse_tabular_file(
        content,
        ext,
        sheet_name=sheet_name,
        max_rows=settings.upload_max_rows,
    )
    fingerprint = compute_header_fingerprint(table.headers)
    matched_profile = etl_repo.find_mapping_by_fingerprint(
        principal.session_id, dataset_type, fingerprint
    )
    suggestions = suggest_column_mappings(
        table.headers,
        table.rows,
        dataset_type=dataset_type,
        saved_mapping=matched_profile.mapping if matched_profile else None,
    )
    suggested_map = {s.source_column: s.target_field for s in suggestions}

    rest_cfg = etl_repo.get_restaurant_settings(principal.session_id)
    fx_rates = etl_repo.get_fx_rates_map(
        principal.active_restaurant_id, session_id=principal.session_id
    )

    date_col = next((s.source_column for s in suggestions if s.target_field == "date"), None)
    ambiguous_date = False
    date_question: str | None = None
    resolved_order = "DMY"
    if date_col is not None:
        date_idx = table.headers.index(date_col)
        disambig = analyze_date_order([r[date_idx] for r in table.rows], "AUTO")
        ambiguous_date = disambig.ambiguous
        date_question = disambig.question
        if not disambig.ambiguous:
            resolved_order = disambig.resolved_order

    preview_rows: list[PreviewRowPair] = []
    if dataset_type == "sales":
        preview_rows = build_preview_rows(
            table.headers,
            table.rows,
            mapping=suggested_map,
            restaurant_id_hex=principal.active_restaurant_id.hex,
            timezone_name=rest_cfg.timezone,
            cutoff_hour=rest_cfg.cutoff_hour,
            base_currency=rest_cfg.base_currency,
            date_order=resolved_order,  # type: ignore[arg-type]
            fx_lookup=fx_rates,
        )

    storage_key = storage.save_upload(principal.active_restaurant_id, ext, content)
    expires_at = datetime.now(UTC) + timedelta(days=settings.upload_retention_days)
    file_id, job_id = etl_repo.create_upload_and_job(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        user_id=principal.user_id,
        dataset_type=dataset_type,
        original_filename=file.filename or f"upload{ext}",
        storage_key=storage_key,
        file_sha256=file_sha256,
        file_size_bytes=len(content),
        row_count=len(table.rows),
        total_rows=len(table.rows),
        expires_at=expires_at,
        preview_rows_json=json.dumps([p.model_dump() for p in preview_rows], ensure_ascii=False),
        mapping_profile_id=matched_profile.id if matched_profile else None,
        status="awaiting_mapping",
    )

    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="FILE_UPLOADED",
        target_type="ingestion_job",
        target_id=str(job_id),
        metadata={
            "dataset_type": dataset_type,
            "rows": len(table.rows),
            "sha256": file_sha256[:16],
        },
        request_id=request_id_ctx.get(),
        ip_address=ip,
    )

    present_fields = {s.target_field for s in suggestions if s.target_field is not None}
    return UploadInitResponse(
        job_id=job_id,
        uploaded_file_id=file_id,
        dataset_type=dataset_type,
        status="awaiting_mapping",
        header_row_index=table.header_row_index,
        sheet_name=table.sheet_name,
        header_fingerprint=fingerprint,
        matched_profile_id=matched_profile.id if matched_profile else None,
        ambiguous_date_order=ambiguous_date,
        date_disambiguation_question=date_question,
        mapping_suggestions=[
            MappingSuggestionItem(
                source_column=s.source_column,
                target_field=s.target_field,
                confidence=s.confidence,
                detected_type=s.detected_type,
                needs_confirmation=s.needs_confirmation,
            )
            for s in suggestions
        ],
        preview_rows=preview_rows,
        unavailable_features=_to_feature_schemas(present_fields, dataset_type),
    )


@router.post("/upload/jobs/{job_id}/confirm-mapping", response_model=IngestionJobStatusResponse)
async def confirm_mapping_and_enqueue(
    job_id: UUID,
    payload: ConfirmMappingRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    settings: Settings = Depends(get_app_settings),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
    dispatcher: JobDispatcher | None = Depends(get_job_dispatcher),
) -> IngestionJobStatusResponse:
    """Confirm column mapping, persist profile, and enqueue Arq worker (ETL-07, ETL-15)."""
    assert principal.active_restaurant_id is not None
    job = etl_repo.get_job(principal.session_id, job_id)
    if job is None:
        raise AppError(
            status_code=404,
            code="JOB_NOT_FOUND",
            message_ar="مهمة الاستيراد غير موجودة.",
            message_en="Ingestion job not found.",
        )

    req_fields, _ = DATASET_FIELDS[job.dataset_type]
    mapped_targets = {v for v in payload.mapping.values() if v is not None}
    missing_req = [f for f in req_fields if f not in mapped_targets]
    if job.dataset_type == "sales" and not any(
        f in mapped_targets for f in SALES_PRICE_OR_TOTAL_FIELDS
    ):
        missing_req.append("unit_price|total_sales")
    if missing_req:
        raise AppError(
            status_code=422,
            code="MISSING_REQUIRED_MAPPING",
            message_ar=f"يرجى ربط الحقول الإلزامية قبل المتابعة: {', '.join(missing_req)}.",
            message_en=(
                f"Required fields must be mapped before processing: {', '.join(missing_req)}."
            ),
            details={"missing_fields": missing_req},
        )

    fingerprint = compute_header_fingerprint(list(payload.mapping.keys()))
    profile = etl_repo.save_mapping_profile(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        dataset_type=job.dataset_type,
        profile_name=payload.save_profile_name
        or f"Profile {datetime.now(UTC).strftime('%Y-%m-%d %H:%M')}",
        header_fingerprint=fingerprint,
        mapping=payload.mapping,
        is_default=payload.set_as_default,
    )
    etl_repo.confirm_job_mapping(
        session_id=principal.session_id,
        job_id=job_id,
        date_order_preference=payload.date_order_preference,
        mapping_profile_id=profile.id,
    )

    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="COLUMN_MAPPING_CONFIRMED",
        target_type="ingestion_job",
        target_id=str(job_id),
        metadata={"profile_id": str(profile.id), "date_order": payload.date_order_preference},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )

    if dispatcher is not None:
        await dispatcher(principal.active_restaurant_id, job_id)
    else:
        arq_pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
        try:
            await arq_pool.enqueue_job(
                "process_ingestion_job",
                principal.active_restaurant_id.hex,
                job_id.hex,
            )
        finally:
            await arq_pool.aclose()

    updated = etl_repo.get_job(principal.session_id, job_id)
    assert updated is not None
    return _job_to_response(updated, mapped_targets)


def _job_to_response(
    job: Any, present_fields: set[str] | None = None
) -> IngestionJobStatusResponse:
    gating_items: list[FeatureStatusSchema] = []
    if job.summary_json:
        summary_data = json.loads(job.summary_json)
        for item in summary_data.get("unavailable_features", []):
            gating_items.append(FeatureStatusSchema(**item))
    elif present_fields is not None:
        gating_items = _to_feature_schemas(present_fields, job.dataset_type)

    previews: list[PreviewRowPair] = []
    if job.preview_json:
        previews = [PreviewRowPair(**p) for p in json.loads(job.preview_json)]

    return IngestionJobStatusResponse(
        job_id=job.id,
        uploaded_file_id=job.uploaded_file_id,
        dataset_type=job.dataset_type,
        status=job.status,
        total_rows=job.total_rows,
        processed_rows=job.processed_rows,
        accepted_rows=job.accepted_rows,
        rejected_rows=job.rejected_rows,
        held_fx_rows=job.held_fx_rows,
        duplicate_rows=job.duplicate_rows,
        last_checkpoint_row=job.last_checkpoint_row,
        cancel_requested=job.cancel_requested,
        error_code=job.error_code,
        error_message=job.error_message,
        unavailable_features=gating_items,
        preview_rows=previews,
        created_at=job.created_at,
        completed_at=job.completed_at,
    )


@router.get("/upload/jobs/{job_id}", response_model=IngestionJobStatusResponse)
def get_ingestion_job_status(
    job_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> IngestionJobStatusResponse:
    """Poll ingestion job progress (API-11)."""
    job = etl_repo.get_job(principal.session_id, job_id)
    if job is None:
        raise AppError(
            status_code=404,
            code="JOB_NOT_FOUND",
            message_ar="مهمة الاستيراد غير موجودة.",
            message_en="Ingestion job not found.",
        )
    return _job_to_response(job)


@router.post("/upload/jobs/{job_id}/cancel")
def cancel_ingestion_job(
    job_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> dict[str, str]:
    """Request graceful chunk-boundary cancellation (ETL-15)."""
    ok = etl_repo.request_job_cancel(principal.session_id, job_id)
    if not ok:
        raise AppError(
            status_code=404,
            code="JOB_NOT_CANCELLABLE",
            message_ar="المهمة غير موجودة أو انتهت بالفعل.",
            message_en="Ingestion job not found or already finished.",
        )
    return {"status": "cancel_requested"}


@router.get("/upload/jobs/{job_id}/issues", response_model=list[DataQualityIssueItem])
def list_job_quality_issues(
    job_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> list[DataQualityIssueItem]:
    return etl_repo.list_data_quality_issues(principal.session_id, job_id, limit, offset)


@router.post("/upload/jobs/{job_id}/reprocess-fx", response_model=ReprocessFxResponse)
def reprocess_held_fx_rows(
    job_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> ReprocessFxResponse:
    """Reprocess MISSING_FX_RATE held rows without re-uploading the file (ETL-11)."""
    assert principal.active_restaurant_id is not None
    job = etl_repo.get_job(principal.session_id, job_id)
    if job is None:
        raise AppError(
            status_code=404,
            code="JOB_NOT_FOUND",
            message_ar="مهمة الاستيراد غير موجودة.",
            message_en="Ingestion job not found.",
        )
    unresolved = etl_repo.get_unresolved_fx_issues(principal.session_id, job_id)
    if not unresolved:
        return ReprocessFxResponse(job_id=job_id, reprocessed_rows=0, still_blocked_rows=0)

    if job.mapping_profile_id is None:
        raise AppError(
            status_code=422,
            code="MISSING_MAPPING",
            message_ar="لا يوجد قالب ربط مرتبط بهذه المهمة.",
            message_en="No mapping profile linked to this job.",
        )
    profile = etl_repo.get_mapping_by_id(principal.active_restaurant_id, job.mapping_profile_id)
    if profile is None:
        raise AppError(
            status_code=404,
            code="MAPPING_NOT_FOUND",
            message_ar="قالب الربط غير موجود.",
            message_en="Mapping profile not found.",
        )

    rest_cfg = etl_repo.get_restaurant_settings(principal.session_id)
    fx_rates = etl_repo.get_fx_rates_map(
        principal.active_restaurant_id, session_id=principal.session_id
    )
    reprocessed = 0
    still_blocked = 0
    for iss in unresolved:
        if not iss.raw_row:
            still_blocked += 1
            continue
        headers = list(iss.raw_row.keys())
        vals = [iss.raw_row[h] for h in headers]
        cleaned = clean_sales_chunk(
            headers,
            [(iss.row_number, vals)],
            mapping=profile.mapping,
            restaurant_id_hex=principal.active_restaurant_id.hex,
            timezone_name=rest_cfg.timezone,
            cutoff_hour=rest_cfg.cutoff_hour,
            base_currency=rest_cfg.base_currency,
            date_order="DMY" if job.date_order_preference == "AUTO" else job.date_order_preference,
            fx_lookup=fx_rates,
        )
        if cleaned.accepted:
            etl_repo.insert_sales_chunk(
                principal.active_restaurant_id, cleaned.accepted, session_id=principal.session_id
            )
            etl_repo.mark_issue_resolved(principal.session_id, iss.id)
            reprocessed += len(cleaned.accepted)
        else:
            still_blocked += 1

    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="FX_REPROCESSED",
        target_type="ingestion_job",
        target_id=str(job_id),
        metadata={"reprocessed": reprocessed, "still_blocked": still_blocked},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return ReprocessFxResponse(
        job_id=job_id,
        reprocessed_rows=reprocessed,
        still_blocked_rows=still_blocked,
    )


@router.get("/column-mappings", response_model=list[ColumnMappingProfileItem])
def list_column_mappings(
    dataset_type: DatasetType | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> list[ColumnMappingProfileItem]:
    return etl_repo.list_mapping_profiles(principal.session_id, dataset_type, limit, offset)


@router.post("/column-mappings/import", response_model=ColumnMappingProfileItem, status_code=201)
def import_column_mapping_profile(
    payload: ColumnMappingImportRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> ColumnMappingProfileItem:
    assert principal.active_restaurant_id is not None
    return etl_repo.save_mapping_profile(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        dataset_type=payload.dataset_type,
        profile_name=payload.profile_name,
        header_fingerprint=payload.header_fingerprint,
        mapping=payload.mapping,
        is_default=payload.is_default,
    )


@router.get("/column-mappings/{mapping_id}/export", response_model=ColumnMappingProfileItem)
def export_column_mapping_profile(
    mapping_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> ColumnMappingProfileItem:
    prof = etl_repo.export_mapping_profile(principal.session_id, mapping_id)
    if prof is None:
        raise AppError(
            status_code=404,
            code="MAPPING_NOT_FOUND",
            message_ar="قالب ربط الأعمدة غير موجود.",
            message_en="Column mapping profile not found.",
        )
    return prof


@router.post("/products/aliases", response_model=ProductAliasResponse, status_code=201)
def create_product_alias(
    payload: ProductAliasCreateRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> ProductAliasResponse:
    """Merge synonymous product names (ETL-13)."""
    assert principal.active_restaurant_id is not None
    res = etl_repo.create_product_alias(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        canonical_name=payload.canonical_name,
        alias_name=payload.alias_name,
        category=payload.category,
    )
    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="PRODUCT_ALIAS_CREATED",
        target_type="product_alias",
        target_id=str(res.id),
        metadata={"canonical": payload.canonical_name, "alias": payload.alias_name},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return res
