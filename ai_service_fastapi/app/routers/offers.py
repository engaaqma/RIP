"""Stage 6 Smart Offers Engine routes: generate, list, lifecycle, feedback, margin settings."""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from ai_service_fastapi.app.db.etl_repository import ETLRepository
from ai_service_fastapi.app.db.ml_offers_repository import MLOffersRepository
from ai_service_fastapi.app.db.repository import SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    get_etl_repo,
    get_ml_offers_repo,
    require_read_access,
    require_role,
    require_write_access,
)
from ai_service_fastapi.app.schemas.ml_offers import (
    GenerateOffersResponse,
    MarginSettingsRequest,
    MarginSettingsResponse,
    OfferFeedbackRequest,
    OfferFeedbackResponse,
    OffersListResponse,
    SmartOfferItem,
    UpdateOfferStatusRequest,
)
from ai_service_fastapi.app.services.clustering import compute_item_clusters
from ai_service_fastapi.app.services.forecasting import RULE_VERSION, compute_sales_forecast
from ai_service_fastapi.app.services.offers_engine import (
    MISSING_MARGIN_MSG_AR,
    MISSING_MARGIN_MSG_EN,
    generate_smart_offers,
)

router = APIRouter(prefix="/api/v1/offers", tags=["offers"])


@router.get("", response_model=OffersListResponse)
def list_smart_offers(
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    offers_repo: MLOffersRepository = Depends(get_ml_offers_repo),
) -> OffersListResponse:
    items = offers_repo.list_offers(principal.session_id)
    return OffersListResponse(items=items, total=len(items))


@router.post("/generate", response_model=GenerateOffersResponse)
def generate_offers_for_restaurant(
    lookback_days: int = Query(default=90, ge=30, le=365),
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    offers_repo: MLOffersRepository = Depends(get_ml_offers_repo),
) -> GenerateOffersResponse:
    end_d = date.today()
    start_d = end_d - timedelta(days=lookback_days - 1)
    cfg = etl_repo.get_restaurant_settings(principal.session_id)
    sales = etl_repo.list_sales_for_period(principal.session_id, start_d, end_d)
    costs = etl_repo.list_product_costs(principal.session_id)
    inventory = etl_repo.list_inventory_items(principal.session_id, limit=200, offset=0)
    margin_cfg = offers_repo.get_margin_settings(principal.session_id)

    forecast = compute_sales_forecast(sales=sales, base_currency=cfg.base_currency)
    clusters = compute_item_clusters(
        sales=sales, product_costs=costs, base_currency=cfg.base_currency
    )
    candidates = generate_smart_offers(
        sales=sales,
        forecast=forecast,
        clusters=clusters,
        inventory_items=inventory,
        product_costs=costs,
        restaurant_min_margin_pct=margin_cfg.restaurant_min_margin_pct,
        product_margin_overrides=margin_cfg.product_overrides,
        base_currency=cfg.base_currency,
        today=end_d,
    )
    inserted, skipped = offers_repo.save_offer_candidates(principal.session_id, candidates)

    margin_ok = margin_cfg.restaurant_min_margin_pct is not None
    return GenerateOffersResponse(
        rule_version=RULE_VERSION,
        generated_count=len(inserted),
        skipped_duplicates_count=skipped,
        margin_configured=margin_ok,
        margin_message_ar=None if margin_ok else MISSING_MARGIN_MSG_AR,
        margin_message_en=None if margin_ok else MISSING_MARGIN_MSG_EN,
        offers=inserted,
    )


@router.post("/{offer_id}/status", response_model=SmartOfferItem)
def update_offer_lifecycle_status(
    offer_id: UUID,
    payload: UpdateOfferStatusRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    offers_repo: MLOffersRepository = Depends(get_ml_offers_repo),
) -> SmartOfferItem:
    return offers_repo.update_offer_status(
        principal.session_id,
        offer_id=offer_id,
        new_status=payload.status,
    )


@router.post("/{offer_id}/feedback", response_model=OfferFeedbackResponse)
def submit_offer_feedback(
    offer_id: UUID,
    payload: OfferFeedbackRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    offers_repo: MLOffersRepository = Depends(get_ml_offers_repo),
) -> OfferFeedbackResponse:
    recorded_at = offers_repo.record_offer_feedback(
        principal.session_id,
        offer_id=offer_id,
        user_id=principal.user_id,
        feedback=payload.feedback,
        notes=payload.notes,
    )
    return OfferFeedbackResponse(
        offer_id=offer_id,
        feedback=payload.feedback,
        recorded_at=recorded_at,
    )


@router.put("/margin-settings", response_model=MarginSettingsResponse)
def configure_margin_settings(
    payload: MarginSettingsRequest,
    principal: SessionPrincipal = Depends(require_role("owner")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    offers_repo: MLOffersRepository = Depends(get_ml_offers_repo),
) -> MarginSettingsResponse:
    return offers_repo.update_margin_settings(
        principal.session_id,
        restaurant_min_margin_pct=payload.restaurant_min_margin_pct,
        product_overrides=payload.product_overrides,
    )
