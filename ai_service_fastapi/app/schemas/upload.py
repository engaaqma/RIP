"""API request/response schemas for Stage 4A Sales Upload, Mapping, and Job Polling."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from ai_service_fastapi.app.schemas.canonical_schema import (
    ColumnMappingCandidate,
    DateOrderHint,
    FeatureGatingItem,
)


class UploadSalesResponse(BaseModel):
    """Returned after validating & storing a sales file prior to mapping confirmation."""

    job_id: UUID
    file_id: UUID
    status: str
    sanitized_filename: str
    file_ext: Literal["xlsx", "csv"]
    size_bytes: int
    sha256_hash: str
    sheet_name: str | None = None
    available_sheets: list[str] | None = None
    detected_encoding: str | None = None
    detected_delimiter: str | None = None
    header_row_index: int
    header_fingerprint: str
    detected_date_order: str | None = None
    needs_date_clarification: bool = False
    matched_profile_id: UUID | None = None
    matched_profile_name: str | None = None
    suggested_mappings: list[ColumnMappingCandidate]
    preview_rows: list[dict[str, Any]]
    feature_gating: list[FeatureGatingItem]


class ConfirmMappingRequest(BaseModel):
    """User-confirmed column mapping triggering background Arq processing."""

    mappings: dict[str, str] = Field(..., min_length=1)
    date_order_hint: DateOrderHint | None = None
    save_profile_name: str | None = Field(default=None, min_length=2, max_length=150)
    is_default_profile: bool = False


class JobEnqueueResponse(BaseModel):
    """Acknowledgement returned when a job is queued onto Arq."""

    job_id: UUID
    status: str
    arq_job_id: str | None = None
    saved_profile_id: UUID | None = None


class JobIssueItem(BaseModel):
    """Serialized row from data_quality_issues."""

    id: UUID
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


class IngestionJobStatusResponse(BaseModel):
    """Polling response for ETL job progress, issues, and feature gating (API-11, ETL-16)."""

    job_id: UUID
    uploaded_file_id: UUID
    dataset_type: str
    status: str
    total_rows: int
    processed_rows: int
    inserted_rows: int
    skipped_duplicate_rows: int
    rejected_rows: int
    blocked_fx_rows: int
    last_checkpoint_row: int
    cancel_requested: bool
    error_code: str | None = None
    error_message_ar: str | None = None
    error_message_en: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    feature_gating: list[FeatureGatingItem] = Field(default_factory=list)
    issues: list[JobIssueItem] = Field(default_factory=list)


class SavedMappingResponse(BaseModel):
    """Saved column_mappings profile summary for the active restaurant."""

    id: UUID
    dataset_type: str
    profile_name: str
    header_fingerprint: str
    mappings: dict[str, str]
    is_default: bool


class ImportMappingRequest(BaseModel):
    """Import an exported MappingProfile JSON into column_mappings (ETL-07)."""

    profile_name: str = Field(..., min_length=2, max_length=150)
    dataset_type: Literal["sales"] = "sales"
    header_fingerprint: str = Field(..., min_length=16, max_length=64)
    mappings: dict[str, str] = Field(..., min_length=1)
    is_default: bool = False
