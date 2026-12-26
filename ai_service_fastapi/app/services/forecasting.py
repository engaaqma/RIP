"""Classical Linear Regression daily sales forecasting with Hold-out MAE (AI-01, AI-03..07)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import numpy as np

from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.db.etl_repository import SaleAnalyticsRow
from ai_service_fastapi.app.schemas.ml_offers import (
    ForecastDayPoint,
    ForecastResponse,
    SlumpHourWindow,
)

RULE_VERSION = "v1.0.0"
MIN_BUSINESS_DAYS = 30
MIN_ORDERS = 200
MAX_HOLDOUT_NMAE = Decimal("0.3500")
MIN_PATTERN_CORRELATION = 0.25


def _check_data_gate(
    sales: list[SaleAnalyticsRow],
) -> tuple[int, int, int, int]:
    unique_days = {r.business_date for r in sales}
    days_cnt = len(unique_days)
    orders_cnt = len(sales)
    rem_days = max(0, MIN_BUSINESS_DAYS - days_cnt)
    rem_orders = max(0, MIN_ORDERS - orders_cnt)
    return days_cnt, orders_cnt, rem_days, rem_orders


def compute_sales_forecast(
    *,
    sales: list[SaleAnalyticsRow],
    base_currency: str,
    horizon_days: int = 7,
) -> ForecastResponse:
    """Train Linear Regression on daily sales, evaluate Hold-out MAE, and emit range."""
    days_cnt, orders_cnt, rem_days, rem_orders = _check_data_gate(sales)
    if rem_days > 0 or rem_orders > 0:
        return ForecastResponse(
            status="insufficient_data",
            rule_version=RULE_VERSION,
            base_currency=base_currency,
            business_days_count=days_cnt,
            orders_count=orders_cnt,
            remaining_days=rem_days,
            remaining_orders=rem_orders,
            message_ar=(
                f"نحتاج مزيداً من البيانات (متبقٍ {rem_days} يوماً و{rem_orders} طلباً) "
                "لتفعيل التنبؤ."
            ),
            message_en=(
                f"More data needed ({rem_days} days and {rem_orders} orders remaining) "
                "to enable forecasting."
            ),
        )

    daily_totals: dict[date, Decimal] = defaultdict(Decimal)
    hourly_totals: dict[int, Decimal] = defaultdict(Decimal)
    hourly_counts: dict[int, int] = defaultdict(int)

    for row in sales:
        daily_totals[row.business_date] = to_money(
            daily_totals[row.business_date] + to_money(row.base_total_sales)
        )
        hr = row.sold_at.hour
        hourly_totals[hr] = to_money(hourly_totals[hr] + to_money(row.base_total_sales))
        hourly_counts[hr] += 1

    sorted_dates = sorted(daily_totals.keys())
    y_vals = np.array([float(daily_totals[d]) for d in sorted_dates], dtype=np.float64)
    x_vals = np.arange(len(sorted_dates), dtype=np.float64)

    # Hold-out split: last 20% of days (at least 5 days)
    holdout_n = max(5, len(sorted_dates) // 5)
    train_x = x_vals[:-holdout_n]
    train_y = y_vals[:-holdout_n]
    test_x = x_vals[-holdout_n:]
    test_y = y_vals[-holdout_n:]

    # Ordinary Least Squares Linear Regression: y = slope * x + intercept
    x_mean = float(np.mean(train_x))
    y_mean = float(np.mean(train_y))
    denom = float(np.sum((train_x - x_mean) ** 2))
    slope = float(np.sum((train_x - x_mean) * (train_y - y_mean)) / denom) if denom > 0 else 0.0
    intercept = y_mean - slope * x_mean

    test_preds = np.maximum(0.0, slope * test_x + intercept)
    mae_val = float(np.mean(np.abs(test_y - test_preds)))
    mean_test_y = float(np.mean(test_y))
    nmae_val = (mae_val / mean_test_y) if mean_test_y > 0 else 1.0

    # Random-noise / pattern guard (AI-06):
    # Check Pearson correlation on full series AND day-of-week signal strength
    full_std_y = float(np.std(y_vals))
    if full_std_y > 0 and len(x_vals) > 1:
        corr = abs(float(np.corrcoef(x_vals, y_vals)[0, 1]))
    else:
        corr = 0.0

    # Day-of-week seasonality signal (ratio of between-weekday std to total std)
    dow_groups: dict[int, list[float]] = defaultdict(list)
    for d, val in zip(sorted_dates, y_vals, strict=True):
        dow_groups[d.weekday()].append(float(val))
    dow_means = [float(np.mean(v)) for v in dow_groups.values() if v]
    dow_signal = (float(np.std(dow_means)) / full_std_y) if full_std_y > 0 else 0.0

    holdout_mae = Decimal(str(round(mae_val, 2))).quantize(Decimal("0.01"))
    holdout_nmae = Decimal(str(round(nmae_val, 4))).quantize(Decimal("0.0001"))

    if holdout_nmae > MAX_HOLDOUT_NMAE or (
        corr < MIN_PATTERN_CORRELATION and dow_signal < 0.55
    ):
        return ForecastResponse(
            status="low_quality",
            rule_version=RULE_VERSION,
            base_currency=base_currency,
            business_days_count=days_cnt,
            orders_count=orders_cnt,
            holdout_mae=holdout_mae,
            holdout_nmae=holdout_nmae,
            confidence_score=Decimal("0.0000"),
            message_ar=(
                "تذبذب المبيعات مرتفع ولا يوجد نمط مستقر للتنبؤ الموثوق حالياً (AI-04/AI-06)."
            ),
            message_en=(
                "Sales variance is too high or random; no reliable pattern for forecasting."
            ),
        )

    # Fit final model on all available days for forward horizon
    fx_mean = float(np.mean(x_vals))
    fy_mean = float(np.mean(y_vals))
    f_denom = float(np.sum((x_vals - fx_mean) ** 2))
    f_slope = (
        float(np.sum((x_vals - fx_mean) * (y_vals - fy_mean)) / f_denom) if f_denom > 0 else 0.0
    )
    f_intercept = fy_mean - f_slope * fx_mean

    # Confidence in [0.50, 0.95] inversely proportional to nMAE
    conf_float = max(0.50, min(0.95, 1.0 - nmae_val))
    confidence = Decimal(str(round(conf_float, 4))).quantize(Decimal("0.0001"))
    trend: str = "up" if f_slope > 5.0 else ("down" if f_slope < -5.0 else "flat")

    # Compute forecast range using hold-out MAE band (+/- 1.25 * MAE)
    band = to_money(Decimal(str(round(mae_val * 1.25, 2))))
    last_date = sorted_dates[-1]
    raw_preds: list[tuple[date, Decimal]] = []
    for step in range(1, horizon_days + 1):
        target_d = last_date + timedelta(days=step)
        idx = len(sorted_dates) - 1 + step
        pred = max(Decimal("0.00"), to_money(Decimal(str(round(f_slope * idx + f_intercept, 2)))))
        raw_preds.append((target_d, pred))

    avg_pred = sum((p for _, p in raw_preds), Decimal("0.00")) / Decimal(len(raw_preds))
    predictions = [
        ForecastDayPoint(
            forecast_date=d,
            min_sales=max(Decimal("0.00"), to_money(p - band)),
            expected_sales=p,
            max_sales=to_money(p + band),
            is_slump_day=(p < to_money(avg_pred * Decimal("0.92"))),
        )
        for d, p in raw_preds
    ]

    # Identify up to 3 lowest-demand operating hours (OFR-02)
    slump_hours: list[SlumpHourWindow] = []
    if len(hourly_counts) >= 4:
        hour_avgs = [
            (
                hr,
                (Decimal(hourly_counts[hr]) / Decimal(days_cnt)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
                to_money(hourly_totals[hr] / Decimal(days_cnt)),
            )
            for hr in sorted(hourly_counts.keys())
        ]
        hour_avgs.sort(key=lambda item: (item[2], item[1], item[0]))
        for hr, avg_ord, avg_rev in hour_avgs[:3]:
            slump_hours.append(
                SlumpHourWindow(hour_of_day=hr, avg_orders=avg_ord, avg_sales=avg_rev)
            )

    return ForecastResponse(
        status="ok",
        rule_version=RULE_VERSION,
        base_currency=base_currency,
        business_days_count=days_cnt,
        orders_count=orders_cnt,
        holdout_mae=holdout_mae,
        holdout_nmae=holdout_nmae,
        confidence_score=confidence,
        trend_direction=trend,  # type: ignore[arg-type]
        predictions=predictions,
        slump_hours=slump_hours,
        message_ar="تم توليد توقعات المبيعات بنطاق ثقة محسوب على فترة اختبار مستقلة.",
        message_en="Sales forecast generated with hold-out validated confidence range.",
    )
