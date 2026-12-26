"""Stage 5 Analytics & PNG/Base64 Charts endpoints (ANA-01..04)."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.db.etl_repository import ETLRepository
from ai_service_fastapi.app.db.repository import SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    get_etl_repo,
    require_read_access,
    require_role,
)
from ai_service_fastapi.app.schemas.analytics import (
    AnalyticsDashboardResponse,
    ChartImageResponse,
)
from ai_service_fastapi.app.services.analytics_service import compute_dashboard_analytics
from ai_service_fastapi.app.services.charts_generator import (
    render_daily_sales_chart,
    render_top_items_chart,
)

router = APIRouter(prefix="/api/v1/analytics", tags=["analytics"])


def _resolve_date_range(start_date: date | None, end_date: date | None) -> tuple[date, date]:
    ed = end_date or date.today()
    sd = start_date or (ed - timedelta(days=29))
    if sd > ed:
        raise AppError(
            status_code=422,
            code="INVALID_DATE_RANGE",
            message_ar="تاريخ البداية يجب أن يكون قبل أو يساوي تاريخ النهاية.",
            message_en="start_date must be on or before end_date.",
        )
    return sd, ed


@router.get("", response_model=AnalyticsDashboardResponse)
def get_analytics_dashboard(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> AnalyticsDashboardResponse:
    sd, ed = _resolve_date_range(start_date, end_date)
    period_days = max(1, (ed - sd).days + 1)
    prev_end = sd - timedelta(days=1)
    prev_start = prev_end - timedelta(days=period_days - 1)

    cfg = etl_repo.get_restaurant_settings(principal.session_id)
    current_sales = etl_repo.list_sales_for_period(principal.session_id, sd, ed)
    previous_sales = etl_repo.list_sales_for_period(principal.session_id, prev_start, prev_end)
    costs = etl_repo.list_product_costs(principal.session_id)
    inventory = etl_repo.list_inventory_items(principal.session_id, limit=100, offset=0)

    return compute_dashboard_analytics(
        start_date=sd,
        end_date=ed,
        base_currency=cfg.base_currency,
        current_sales=current_sales,
        previous_sales=previous_sales,
        product_costs=costs,
        inventory_items=inventory,
    )


@router.get("/charts/daily-sales", response_model=ChartImageResponse)
def get_daily_sales_chart(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> ChartImageResponse:
    dashboard = get_analytics_dashboard(
        start_date=start_date,
        end_date=end_date,
        principal=principal,
        _read_guard=principal,
        etl_repo=etl_repo,
    )
    img_b64, pts = render_daily_sales_chart(
        dashboard.daily_series, base_currency=dashboard.base_currency
    )
    return ChartImageResponse(
        chart_type="daily_sales",
        image_base64=img_b64,
        points_count=pts,
    )


@router.get("/charts/top-items", response_model=ChartImageResponse)
def get_top_items_chart(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> ChartImageResponse:
    dashboard = get_analytics_dashboard(
        start_date=start_date,
        end_date=end_date,
        principal=principal,
        _read_guard=principal,
        etl_repo=etl_repo,
    )
    img_b64, pts = render_top_items_chart(
        dashboard.top_items, base_currency=dashboard.base_currency
    )
    return ChartImageResponse(
        chart_type="top_items",
        image_base64=img_b64,
        points_count=pts,
    )
