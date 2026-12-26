"""Pydantic schemas for Stage 10 Commercial Layer (Plans, Subscriptions, Receipts, TOTP)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

CurrencyCode = Literal["YER", "SAR", "USD"]
PlanPeriod = Literal["trial", "monthly", "yearly"]
StoredSubStatus = Literal["trial", "active", "suspended", "cancelled"]
EffectiveSubStatus = Literal["trial", "active", "expired", "suspended", "cancelled"]


class PlanCreateRequest(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    name_ar: str = Field(min_length=2, max_length=150)
    name_en: str = Field(min_length=2, max_length=150)
    price: Decimal = Field(ge=Decimal("0"))
    currency: CurrencyCode = "YER"
    period: PlanPeriod = "monthly"
    max_branches: int = Field(ge=1, le=1000)
    max_users: int = Field(ge=1, le=10000)
    max_upload_mb: int = Field(ge=1, le=500)
    max_rows_per_upload: int = Field(ge=100, le=1000000)
    history_months: int = Field(ge=1, le=120)
    features: dict[str, Any] = Field(default_factory=dict)


class PlanResponse(BaseModel):
    id: UUID
    code: str
    name_ar: str
    name_en: str
    price: Decimal
    currency: CurrencyCode
    period: PlanPeriod
    max_branches: int
    max_users: int
    max_upload_mb: int
    max_rows_per_upload: int
    history_months: int
    features: dict[str, Any]
    is_active: bool


class SubscriptionSnapshot(BaseModel):
    subscription_id: UUID
    restaurant_id: UUID
    plan_id: UUID
    plan_code: str
    plan_name_ar: str
    stored_status: StoredSubStatus
    effective_status: EffectiveSubStatus
    start_date: date
    end_date: date
    grace_days: int
    max_branches: int
    max_users: int
    max_upload_mb: int
    max_rows_per_upload: int
    history_months: int
    read_only_banner_ar: str | None = None


class ManualPaymentRequest(BaseModel):
    restaurant_id: UUID
    plan_id: UUID
    payment_method: str = Field(min_length=2, max_length=32)
    payment_reference: str = Field(min_length=2, max_length=128)
    amount: Decimal = Field(ge=Decimal("0"))
    currency: CurrencyCode = "YER"
    period_months: int = Field(default=1, ge=1, le=24)


class ReceiptResponse(BaseModel):
    id: UUID
    restaurant_id: UUID
    subscription_id: UUID
    receipt_number: str
    payment_method: str
    payment_reference: str
    amount: Decimal
    currency: CurrencyCode
    period_start: date
    period_end: date
    status: Literal["valid", "voided"]
    verify_url: str
    created_at: datetime


class VoidReceiptRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class PublicVerifyReceiptResponse(BaseModel):
    valid: bool
    receipt_number: str
    restaurant_short_name: str
    amount: Decimal
    currency: CurrencyCode
    period_start: date
    period_end: date
    status: Literal["valid", "voided"]


class PlatformSummaryResponse(BaseModel):
    active_count: int
    trial_count: int
    expired_count: int
    suspended_count: int
    income_by_currency: dict[str, Decimal]


class TotpEnrollResponse(BaseModel):
    secret: str
    provisioning_uri: str
    qr_png_base64: str
    recovery_codes: list[str]


class TotpVerifyRequest(BaseModel):
    code: str = Field(min_length=6, max_length=16)


class TotpVerifyResponse(BaseModel):
    verified: bool
    used_recovery_code: bool = False
