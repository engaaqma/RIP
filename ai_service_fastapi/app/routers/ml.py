"""Stage 6 Classical ML endpoints: Linear Regression Forecast & K-Means Clustering."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query

from ai_service_fastapi.app.db.etl_repository import ETLRepository
from ai_service_fastapi.app.db.repository import SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    get_etl_repo,
    require_read_access,
    require_role,
)
from ai_service_fastapi.app.schemas.ml_offers import ClusteringResponse, ForecastResponse
from ai_service_fastapi.app.services.clustering import compute_item_clusters
from ai_service_fastapi.app.services.forecasting import compute_sales_forecast

router = APIRouter(prefix="/api/v1/ml", tags=["ml"])


@router.get("/forecast", response_model=ForecastResponse)
def get_sales_forecast(
    horizon_days: int = Query(default=7, ge=1, le=30),
    lookback_days: int = Query(default=90, ge=30, le=365),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> ForecastResponse:
    end_d = date.today()
    start_d = end_d - timedelta(days=lookback_days - 1)
    cfg = etl_repo.get_restaurant_settings(principal.session_id)
    sales = etl_repo.list_sales_for_period(principal.session_id, start_d, end_d)
    return compute_sales_forecast(
        sales=sales,
        base_currency=cfg.base_currency,
        horizon_days=horizon_days,
    )


@router.get("/clusters", response_model=ClusteringResponse)
def get_item_clusters(
    lookback_days: int = Query(default=90, ge=30, le=365),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> ClusteringResponse:
    end_d = date.today()
    start_d = end_d - timedelta(days=lookback_days - 1)
    cfg = etl_repo.get_restaurant_settings(principal.session_id)
    sales = etl_repo.list_sales_for_period(principal.session_id, start_d, end_d)
    costs = etl_repo.list_product_costs(principal.session_id)
    return compute_item_clusters(
        sales=sales,
        product_costs=costs,
        base_currency=cfg.base_currency,
    )
