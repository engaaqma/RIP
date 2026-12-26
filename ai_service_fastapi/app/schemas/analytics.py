"""Pydantic schemas for Stage 5 Analytics, Charts, and Algorithms endpoints."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field


class ItemPerformanceMetric(BaseModel):
    item_name: str
    category: str | None = None
    quantity_sold: Decimal
    revenue: Decimal
    cost: Decimal | None = None
    profit: Decimal | None = None


class InventoryStatusSummary(BaseModel):
    total_items: int
    low_stock_count: int
    low_stock_items: list[str]


class PeriodComparisonSummary(BaseModel):
    comparison_status: Literal["ok", "no_baseline"]
    previous_start_date: date
    previous_end_date: date
    previous_total_sales: Decimal
    sales_delta: Decimal
    sales_change_pct: Decimal | None = None


class DailyRevenuePoint(BaseModel):
    business_date: date
    total_sales: Decimal
    orders_count: int


class AnalyticsDashboardResponse(BaseModel):
    start_date: date
    end_date: date
    base_currency: str
    total_sales: Decimal
    total_orders_count: int
    total_units_sold: Decimal
    average_order_value: Decimal | None
    net_profit: Decimal | None
    cost_coverage_status: Literal["complete", "partial", "unavailable"]
    cost_unavailable_code: str | None = None
    cost_unavailable_reason_ar: str | None = None
    cost_unavailable_reason_en: str | None = None
    top_items: list[ItemPerformanceMetric]
    bottom_items: list[ItemPerformanceMetric]
    inventory_status: InventoryStatusSummary
    comparison: PeriodComparisonSummary
    daily_series: list[DailyRevenuePoint]
    what_happened_today_ar: str
    what_happened_today_en: str


class ChartImageResponse(BaseModel):
    chart_type: Literal["daily_sales", "top_items"]
    mime_type: Literal["image/png"] = "image/png"
    image_base64: str
    points_count: int


SortAlgorithmType = Literal["bubble_sort", "merge_sort"]
SearchAlgorithmType = Literal["linear_search", "binary_search"]
SortKeyType = Literal["price", "quantity", "revenue"]
DataSourceType = Literal["restaurant", "synthetic"]


class AlgorithmSortRequest(BaseModel):
    algorithm: SortAlgorithmType
    sort_by: SortKeyType = "revenue"
    descending: bool = True
    data_source: DataSourceType = "restaurant"
    synthetic_size: int = Field(default=100, ge=0, le=20000)
    custom_items: list[dict[str, Any]] | None = None


class AlgorithmBenchmarkItem(BaseModel):
    algorithm: str
    item_count: int
    comparisons: int
    duration_ms: float
    preview_top5: list[dict[str, Any]]


class AlgorithmSearchRequest(BaseModel):
    algorithm: SearchAlgorithmType
    target_value: Decimal
    search_by: SortKeyType = "price"
    data_source: DataSourceType = "restaurant"
    synthetic_size: int = Field(default=100, ge=0, le=20000)
    presort_for_binary: bool = False
    custom_items: list[dict[str, Any]] | None = None


class AlgorithmSearchResponse(BaseModel):
    algorithm: str
    found: bool
    found_index: int | None
    matched_item: dict[str, Any] | None
    item_count: int
    comparisons: int
    duration_ms: float
