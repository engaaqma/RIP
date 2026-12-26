"""Pydantic schemas for Stage 4 ETL uploads, column mapping, jobs, and Stage 4B channels."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from ai_service_fastapi.app.schemas.canonical_schema import DatasetType

DateOrderPref = Literal["AUTO", "DMY", "MDY"]
JobStatusType = Literal[
    "uploaded",
    "parsing",
    "awaiting_mapping",
    "validating",
    "loading",
    "completed",
    "failed",
    "cancelled",
]


class MappingSuggestionItem(BaseModel):
    source_column: str
    target_field: str | None
    confidence: float = Field(ge=0.0, le=1.0)
    detected_type: str
    needs_confirmation: bool


class PreviewRowPair(BaseModel):
    row_number: int
    before: dict[str, Any]
    after: dict[str, Any]


class FeatureStatusSchema(BaseModel):
    feature: str
    available: bool
    code: str | None = None
    reason_ar: str | None = None
    reason_en: str | None = None


class UploadInitResponse(BaseModel):
    job_id: UUID
    uploaded_file_id: UUID
    dataset_type: DatasetType
    status: JobStatusType
    header_row_index: int
    sheet_name: str | None = None
    header_fingerprint: str
    matched_profile_id: UUID | None = None
    ambiguous_date_order: bool = False
    date_disambiguation_question: str | None = None
    mapping_suggestions: list[MappingSuggestionItem]
    preview_rows: list[PreviewRowPair]
    unavailable_features: list[FeatureStatusSchema] = Field(default_factory=list)


class ConfirmMappingRequest(BaseModel):
    mapping: dict[str, str | None]
    date_order_preference: DateOrderPref = "AUTO"
    save_profile_name: str | None = Field(default=None, max_length=150)
    set_as_default: bool = False


class IngestionJobStatusResponse(BaseModel):
    job_id: UUID
    uploaded_file_id: UUID
    dataset_type: DatasetType
    status: JobStatusType
    total_rows: int
    processed_rows: int
    accepted_rows: int
    rejected_rows: int
    held_fx_rows: int
    duplicate_rows: int
    last_checkpoint_row: int
    cancel_requested: bool
    error_code: str | None = None
    error_message: str | None = None
    unavailable_features: list[FeatureStatusSchema] = Field(default_factory=list)
    preview_rows: list[PreviewRowPair] = Field(default_factory=list)
    created_at: datetime
    completed_at: datetime | None = None


class DataQualityIssueItem(BaseModel):
    id: UUID
    ingestion_job_id: UUID | None
    row_number: int
    issue_code: str
    severity: Literal["warning", "blocking"]
    message_ar: str
    message_en: str
    raw_row: dict[str, Any] | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class ColumnMappingProfileItem(BaseModel):
    id: UUID
    dataset_type: DatasetType
    profile_name: str
    header_fingerprint: str
    mapping: dict[str, str | None]
    is_default: bool
    created_at: datetime


class ColumnMappingImportRequest(BaseModel):
    dataset_type: DatasetType
    profile_name: str = Field(min_length=2, max_length=150)
    header_fingerprint: str = Field(min_length=8, max_length=64)
    mapping: dict[str, str | None]
    is_default: bool = False


class ProductAliasCreateRequest(BaseModel):
    canonical_name: str = Field(min_length=1, max_length=200)
    alias_name: str = Field(min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=120)


class ProductAliasResponse(BaseModel):
    id: UUID
    product_id: UUID
    canonical_name: str
    alias_name: str


class ReprocessFxResponse(BaseModel):
    job_id: UUID
    reprocessed_rows: int
    still_blocked_rows: int


# --- Stage 4B Manual & Integration Channel Schemas (ETL-20..24) ---


class InventoryItemUpsertRequest(BaseModel):
    item_name: str = Field(min_length=1, max_length=200)
    unit: str = Field(default="unit", min_length=1, max_length=50)
    current_qty: Decimal = Field(ge=Decimal("0"))
    reorder_threshold: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    last_cost: Decimal | None = Field(default=None, ge=Decimal("0"))


class InventoryItemResponse(BaseModel):
    id: UUID
    item_name: str
    normalized_name: str | None = None
    unit: str
    current_qty: Decimal
    reorder_threshold: Decimal
    last_cost: Decimal | None = None
    alert_active: bool = False


class ProductCostCreateRequest(BaseModel):
    item_name: str = Field(min_length=1, max_length=200)
    unit_cost: Decimal = Field(ge=Decimal("0"))
    effective_date: date


class ProductCostResponse(BaseModel):
    id: UUID
    product_id: UUID
    item_name: str
    unit_cost: Decimal
    effective_date: date
    source_channel: str


class ExpenseCreateRequest(BaseModel):
    expense_date: date
    category: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    amount: Decimal = Field(ge=Decimal("0"))
    currency: Literal["YER", "SAR", "USD"] = "YER"
    external_id: str | None = Field(default=None, max_length=128)


class ExpenseResponse(BaseModel):
    id: UUID
    expense_date: date
    category: str
    description: str | None
    amount: Decimal
    original_currency: str
    exchange_rate: Decimal
    base_amount: Decimal
    source_channel: str


class PurchaseInvoiceLineInput(BaseModel):
    item_name: str = Field(min_length=1, max_length=200)
    quantity: Decimal = Field(gt=Decimal("0"))
    unit_cost: Decimal = Field(ge=Decimal("0"))


class PurchaseInvoiceCreateRequest(BaseModel):
    invoice_number: str = Field(min_length=1, max_length=100)
    supplier_name: str | None = Field(default=None, max_length=200)
    invoice_date: date
    currency: Literal["YER", "SAR", "USD"] = "YER"
    external_id: str | None = Field(default=None, max_length=128)
    post_immediately: bool = True
    items: list[PurchaseInvoiceLineInput] = Field(min_length=1)


class PurchaseInvoiceResponse(BaseModel):
    id: UUID
    invoice_number: str
    supplier_name: str | None
    invoice_date: date
    total_amount: Decimal
    base_total_amount: Decimal
    original_currency: str
    status: Literal["draft", "posted", "voided"]
    items_count: int


class IntegrationSalesRecord(BaseModel):
    external_id: str | None = Field(default=None, max_length=128)
    date: str
    order_time: str | None = None
    item_name: str = Field(min_length=1, max_length=200)
    quantity: Decimal = Field(gt=Decimal("0"))
    unit_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    total_sales: Decimal | None = Field(default=None, ge=Decimal("0"))
    cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    category: str | None = None
    branch: str | None = None
    currency: Literal["YER", "SAR", "USD"] = "YER"


class IntegrationBatchResponse(BaseModel):
    dataset_type: DatasetType
    accepted: int
    duplicates: int
    rejected: int
    held_fx: int
