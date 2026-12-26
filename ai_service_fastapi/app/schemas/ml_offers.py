"""Pydantic schemas for Stage 6 Classical ML (Forecasting/Clustering) & Smart Offers."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

DataGateStatus = Literal["ok", "insufficient_data", "low_quality"]
ClusterLabelType = Literal["star", "medium", "slow"]
OfferType = Literal["combo_clearance", "happy_hour", "bundle"]
OfferStatus = Literal["new", "viewed", "accepted", "rejected", "expired"]
FeedbackType = Literal["helpful", "not_helpful"]


class ForecastDayPoint(BaseModel):
    forecast_date: date
    min_sales: Decimal
    expected_sales: Decimal
    max_sales: Decimal
    is_slump_day: bool = False


class SlumpHourWindow(BaseModel):
    hour_of_day: int
    avg_orders: Decimal
    avg_sales: Decimal


class ForecastResponse(BaseModel):
    status: DataGateStatus
    rule_version: str
    base_currency: str
    business_days_count: int
    orders_count: int
    remaining_days: int = 0
    remaining_orders: int = 0
    message_ar: str
    message_en: str
    holdout_mae: Decimal | None = None
    holdout_nmae: Decimal | None = None
    confidence_score: Decimal | None = None
    trend_direction: Literal["up", "down", "flat"] | None = None
    predictions: list[ForecastDayPoint] = Field(default_factory=list)
    slump_hours: list[SlumpHourWindow] = Field(default_factory=list)


class ClusteredItemMetric(BaseModel):
    item_name: str
    cluster: ClusterLabelType
    cluster_label_ar: str
    quantity_sold: Decimal
    revenue: Decimal
    profit: Decimal | None = None
    used_cost_feature: bool


class ClusteringResponse(BaseModel):
    status: DataGateStatus
    rule_version: str
    base_currency: str
    business_days_count: int
    orders_count: int
    remaining_days: int = 0
    remaining_orders: int = 0
    random_state: int = 42
    features_used: list[str] = Field(default_factory=list)
    message_ar: str
    message_en: str
    items: list[ClusteredItemMetric] = Field(default_factory=list)


class OfferEvidence(BaseModel):
    summary_ar: str
    summary_en: str
    metrics: dict[str, Any] = Field(default_factory=dict)
    period_start: date
    period_end: date


class SmartOfferItem(BaseModel):
    id: UUID
    offer_type: OfferType
    dedup_key: str
    title_ar: str
    title_en: str | None = None
    rationale: OfferEvidence
    confidence_score: Decimal
    min_impact: Decimal | None = None
    max_impact: Decimal | None = None
    proposed_discount_pct: Decimal | None = None
    margin_protection_note_ar: str | None = None
    margin_protection_note_en: str | None = None
    status: OfferStatus
    valid_from: date
    valid_until: date
    rule_version: str
    feedback_score: int = 0
    created_at: datetime


class OffersListResponse(BaseModel):
    items: list[SmartOfferItem]
    total: int


class GenerateOffersResponse(BaseModel):
    rule_version: str
    generated_count: int
    skipped_duplicates_count: int
    margin_configured: bool
    margin_message_ar: str | None = None
    margin_message_en: str | None = None
    offers: list[SmartOfferItem] = Field(default_factory=list)


class UpdateOfferStatusRequest(BaseModel):
    status: Literal["viewed", "accepted", "rejected"]


class OfferFeedbackRequest(BaseModel):
    feedback: FeedbackType
    notes: str | None = Field(default=None, max_length=500)


class OfferFeedbackResponse(BaseModel):
    offer_id: UUID
    feedback: FeedbackType
    recorded_at: datetime


class MarginSettingsRequest(BaseModel):
    restaurant_min_margin_pct: Decimal | None = Field(
        default=None, ge=Decimal("0"), le=Decimal("95")
    )
    product_overrides: dict[str, Decimal | None] = Field(default_factory=dict)


class MarginSettingsResponse(BaseModel):
    restaurant_min_margin_pct: Decimal | None
    product_overrides: dict[str, Decimal]
