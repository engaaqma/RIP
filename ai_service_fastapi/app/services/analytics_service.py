"""Pure analytics KPI engine with ETL-24 cost priority & zero-division safety (ANA-01..04)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID

from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.db.etl_repository import ProductCostEntry, SaleAnalyticsRow
from ai_service_fastapi.app.schemas.analytics import (
    AnalyticsDashboardResponse,
    DailyRevenuePoint,
    InventoryStatusSummary,
    ItemPerformanceMetric,
    PeriodComparisonSummary,
)
from ai_service_fastapi.app.schemas.etl import InventoryItemResponse


def resolve_row_cost(
    row: SaleAnalyticsRow,
    cost_history_by_product: dict[UUID, list[ProductCostEntry]],
) -> Decimal | None:
    """Resolve cost following ETL-24 priority:
    1) sale row base_cost / cost
    2) latest product_costs entry with effective_date <= row.business_date (multiplied by quantity)
    3) None -> graceful gating
    """
    if row.base_cost is not None:
        return to_money(row.base_cost)
    if row.cost is not None:
        return to_money(row.cost)
    if row.product_id is not None and row.product_id in cost_history_by_product:
        for entry in cost_history_by_product[row.product_id]:
            if entry.effective_date <= row.business_date:
                return to_money(entry.unit_cost * row.quantity)
    return None


def compute_dashboard_analytics(
    *,
    start_date: date,
    end_date: date,
    base_currency: str,
    current_sales: list[SaleAnalyticsRow],
    previous_sales: list[SaleAnalyticsRow],
    product_costs: list[ProductCostEntry],
    inventory_items: list[InventoryItemResponse],
) -> AnalyticsDashboardResponse:
    """Compute exact Decimal KPIs, top/bottom items, comparison, and Arabic summary."""
    cost_by_prod: dict[UUID, list[ProductCostEntry]] = defaultdict(list)
    for entry in product_costs:
        cost_by_prod[entry.product_id].append(entry)
    for entries in cost_by_prod.values():
        entries.sort(key=lambda e: e.effective_date, reverse=True)

    total_sales = Decimal("0.00")
    total_units = Decimal("0.0000")
    total_cost_known = Decimal("0.00")
    rows_with_cost = 0

    item_qty: dict[str, Decimal] = defaultdict(Decimal)
    item_rev: dict[str, Decimal] = defaultdict(Decimal)
    item_cost: dict[str, Decimal] = defaultdict(Decimal)
    item_has_cost: dict[str, bool] = defaultdict(lambda: True)
    item_cat: dict[str, str | None] = {}

    daily_rev: dict[date, Decimal] = defaultdict(Decimal)
    daily_cnt: dict[date, int] = defaultdict(int)

    for row in current_sales:
        rev = to_money(row.base_total_sales)
        total_sales = to_money(total_sales + rev)
        total_units += row.quantity
        daily_rev[row.business_date] = to_money(daily_rev[row.business_date] + rev)
        daily_cnt[row.business_date] += 1

        item_qty[row.item_name] += row.quantity
        item_rev[row.item_name] = to_money(item_rev[row.item_name] + rev)
        if row.item_name not in item_cat:
            item_cat[row.item_name] = row.category

        resolved_cost = resolve_row_cost(row, cost_by_prod)
        if resolved_cost is not None:
            rows_with_cost += 1
            total_cost_known = to_money(total_cost_known + resolved_cost)
            item_cost[row.item_name] = to_money(item_cost[row.item_name] + resolved_cost)
        else:
            item_has_cost[row.item_name] = False

    orders_count = len(current_sales)
    avg_order = to_money(total_sales / Decimal(orders_count)) if orders_count > 0 else None

    cost_status: Literal["complete", "partial", "unavailable"]
    if orders_count == 0 or rows_with_cost == 0:
        cost_status = "unavailable"
        net_profit: Decimal | None = None
        cost_code: str | None = "FEATURE_UNAVAILABLE"
        cost_reason_ar: str | None = "أضف عمود التكلفة أو فواتير الشراء لتفعيل حساب صافي الربح."
        cost_reason_en: str | None = "Add product costs or purchase invoices to enable net profit."
    elif rows_with_cost < orders_count:
        cost_status = "partial"
        net_profit = to_money(total_sales - total_cost_known)
        cost_code = "PARTIAL_COST_DATA"
        cost_reason_ar = (
            "تتوفر التكلفة لجزء من المبيعات فقط؛ صافي الربح محسوب على البنود ذات التكلفة المتوفرة."
        )
        cost_reason_en = (
            "Cost data is available for part of sales only; profit reflects costed rows."
        )
    else:
        cost_status = "complete"
        net_profit = to_money(total_sales - total_cost_known)
        cost_code = None
        cost_reason_ar = None
        cost_reason_en = None

    metrics: list[ItemPerformanceMetric] = []
    for name in item_rev:
        rev_val = item_rev[name]
        c_val = item_cost[name] if item_has_cost[name] and name in item_cost else None
        p_val = to_money(rev_val - c_val) if c_val is not None else None
        metrics.append(
            ItemPerformanceMetric(
                item_name=name,
                category=item_cat.get(name),
                quantity_sold=item_qty[name].quantize(Decimal("0.0001")),
                revenue=rev_val,
                cost=c_val,
                profit=p_val,
            )
        )

    sorted_desc = sorted(metrics, key=lambda m: (-m.revenue, -m.quantity_sold, m.item_name))
    sorted_asc = sorted(metrics, key=lambda m: (m.revenue, m.quantity_sold, m.item_name))

    low_stock = [it.item_name for it in inventory_items if it.alert_active]
    inv_summary = InventoryStatusSummary(
        total_items=len(inventory_items),
        low_stock_count=len(low_stock),
        low_stock_items=low_stock[:10],
    )

    period_days = max(1, (end_date - start_date).days + 1)
    prev_end = start_date - timedelta(days=1)
    prev_start = prev_end - timedelta(days=period_days - 1)
    prev_total = to_money(
        sum((to_money(r.base_total_sales) for r in previous_sales), Decimal("0.00"))
    )
    delta = to_money(total_sales - prev_total)
    if prev_total <= Decimal("0.00"):
        comparison = PeriodComparisonSummary(
            comparison_status="no_baseline",
            previous_start_date=prev_start,
            previous_end_date=prev_end,
            previous_total_sales=prev_total,
            sales_delta=delta,
            sales_change_pct=None,
        )
    else:
        pct = ((delta / prev_total) * Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        comparison = PeriodComparisonSummary(
            comparison_status="ok",
            previous_start_date=prev_start,
            previous_end_date=prev_end,
            previous_total_sales=prev_total,
            sales_delta=delta,
            sales_change_pct=pct,
        )

    daily_series = [
        DailyRevenuePoint(
            business_date=bdate,
            total_sales=daily_rev[bdate],
            orders_count=daily_cnt[bdate],
        )
        for bdate in sorted(daily_rev.keys())
    ]

    summary_ar, summary_en = _build_what_happened_templates(
        total_sales=total_sales,
        base_currency=base_currency,
        orders_count=orders_count,
        top_item=sorted_desc[0].item_name if sorted_desc else None,
        comparison=comparison,
        low_stock_count=len(low_stock),
    )

    return AnalyticsDashboardResponse(
        start_date=start_date,
        end_date=end_date,
        base_currency=base_currency,
        total_sales=total_sales,
        total_orders_count=orders_count,
        total_units_sold=total_units.quantize(Decimal("0.0001")),
        average_order_value=avg_order,
        net_profit=net_profit,
        cost_coverage_status=cost_status,
        cost_unavailable_code=cost_code,
        cost_unavailable_reason_ar=cost_reason_ar,
        cost_unavailable_reason_en=cost_reason_en,
        top_items=sorted_desc[:5],
        bottom_items=sorted_asc[:5],
        inventory_status=inv_summary,
        comparison=comparison,
        daily_series=daily_series,
        what_happened_today_ar=summary_ar,
        what_happened_today_en=summary_en,
    )


def _build_what_happened_templates(
    *,
    total_sales: Decimal,
    base_currency: str,
    orders_count: int,
    top_item: str | None,
    comparison: PeriodComparisonSummary,
    low_stock_count: int,
) -> tuple[str, str]:
    if orders_count == 0:
        return (
            "لا توجد مبيعات مسجلة في هذه الفترة حتى الآن. ارفع ملف المبيعات لعرض المؤشرات.",
            "No sales recorded in this period yet. Upload a sales file to view insights.",
        )

    parts_ar = [f"بلغ إجمالي المبيعات {total_sales} {base_currency} عبر {orders_count} طلباً."]
    parts_en = [f"Total sales reached {total_sales} {base_currency} across {orders_count} orders."]

    if top_item:
        parts_ar.append(f"الصنف الأعلى مبيعاً هو «{top_item}».")
        parts_en.append(f"Top performing item is '{top_item}'.")

    if comparison.comparison_status == "ok" and comparison.sales_change_pct is not None:
        if comparison.sales_change_pct >= 0:
            parts_ar.append(
                f"المبيعات أعلى بنسبة {comparison.sales_change_pct}% مقارنة بالفترة السابقة."
            )
            parts_en.append(f"Sales are up {comparison.sales_change_pct}% vs the previous period.")
        else:
            parts_ar.append(
                f"المبيعات أقل بنسبة {abs(comparison.sales_change_pct)}% مقارنة بالفترة السابقة."
            )
            parts_en.append(
                f"Sales are down {abs(comparison.sales_change_pct)}% vs the previous period."
            )
    else:
        parts_ar.append("لا توجد بيانات مقارنة كافية للفترة السابقة بعد (no_baseline).")
        parts_en.append("No baseline data available for the previous period yet.")

    if low_stock_count > 0:
        parts_ar.append(f"يوجد {low_stock_count} صنفاً تحت حد إعادة الطلب.")
        parts_en.append(f"{low_stock_count} inventory items are below reorder threshold.")

    return " ".join(parts_ar), " ".join(parts_en)
