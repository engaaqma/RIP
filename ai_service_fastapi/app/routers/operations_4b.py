"""Stage 4B routes: manual inventory/cost/expenses/purchases & scoped integration batch APIs."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Header, Query

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.logging import request_id_ctx
from ai_service_fastapi.app.db.etl_repository import ETLRepository
from ai_service_fastapi.app.db.repository import AuthRepository, SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    IntegrationPrincipal,
    get_app_settings,
    get_auth_repo,
    get_etl_repo,
    get_redis_store,
    require_integration_scope,
    require_read_access,
    require_role,
    require_write_access,
)
from ai_service_fastapi.app.schemas.etl import (
    ExpenseCreateRequest,
    ExpenseResponse,
    IntegrationBatchResponse,
    IntegrationSalesRecord,
    InventoryItemResponse,
    InventoryItemUpsertRequest,
    ProductCostCreateRequest,
    ProductCostResponse,
    PurchaseInvoiceCreateRequest,
    PurchaseInvoiceResponse,
)
from ai_service_fastapi.app.services.data_cleaner import (
    DataQualityIssueRecord,
    clean_sales_chunk,
)
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore

router = APIRouter(prefix="/api/v1", tags=["operations-4b"])


def _require_idempotency_key(idempotency_key: str | None) -> str:
    if not idempotency_key or not idempotency_key.strip():
        raise AppError(
            status_code=400,
            code="IDEMPOTENCY_KEY_REQUIRED",
            message_ar="رأس Idempotency-Key مطلوب لعمليات التكامل لمنع التكرار.",
            message_en="Idempotency-Key header is required for integration batches.",
        )
    return idempotency_key.strip()


def _resolve_fx_or_fail(
    etl_repo: ETLRepository,
    *,
    restaurant_id: object,
    session_id: object | None,
    currency: str,
    base_currency: str,
    eff_date: object,
) -> Decimal:
    if currency == base_currency:
        return Decimal("1")
    rates = etl_repo.get_fx_rates_map(restaurant_id, session_id=session_id)  # type: ignore[arg-type]
    rate = rates.get((currency, base_currency, eff_date))  # type: ignore[arg-type]
    if rate is None or rate <= Decimal("0"):
        raise AppError(
            status_code=422,
            code="MISSING_FX_RATE",
            message_ar=f"سعر الصرف من {currency} إلى {base_currency} غير معرف لهذا التاريخ.",
            message_en=f"Missing FX rate {currency}->{base_currency} for the given date.",
        )
    return rate


@router.get("/inventory", response_model=list[InventoryItemResponse])
def list_inventory(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> list[InventoryItemResponse]:
    return etl_repo.list_inventory_items(principal.session_id, limit, offset)


@router.post("/inventory", response_model=InventoryItemResponse, status_code=201)
def upsert_inventory_manual(
    payload: InventoryItemUpsertRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> InventoryItemResponse:
    assert principal.active_restaurant_id is not None
    item = etl_repo.upsert_inventory_item(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        item_name=payload.item_name,
        unit=payload.unit,
        current_qty=payload.current_qty,
        reorder_threshold=payload.reorder_threshold,
        last_cost=payload.last_cost,
        source_channel="manual",
    )
    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="INVENTORY_UPDATED",
        target_type="inventory",
        target_id=str(item.id),
        metadata={"item_name": payload.item_name, "source": "manual"},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return item


@router.post("/product-costs", response_model=ProductCostResponse, status_code=201)
def create_product_cost_manual(
    payload: ProductCostCreateRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> ProductCostResponse:
    assert principal.active_restaurant_id is not None
    res = etl_repo.add_product_cost(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        item_name=payload.item_name,
        unit_cost=payload.unit_cost,
        effective_date=payload.effective_date,
        source_channel="manual",
    )
    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="PRODUCT_COST_UPDATED",
        target_type="product_cost",
        target_id=str(res.id),
        metadata={"item_name": payload.item_name},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return res


@router.post("/expenses", response_model=ExpenseResponse, status_code=201)
def create_expense_manual(
    payload: ExpenseCreateRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> ExpenseResponse:
    assert principal.active_restaurant_id is not None
    cfg = etl_repo.get_restaurant_settings(principal.session_id)
    fx = _resolve_fx_or_fail(
        etl_repo,
        restaurant_id=principal.active_restaurant_id,
        session_id=principal.session_id,
        currency=payload.currency,
        base_currency=cfg.base_currency,
        eff_date=payload.expense_date,
    )
    created = etl_repo.create_expense(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        expense_date=payload.expense_date,
        category=payload.category,
        description=payload.description,
        amount=payload.amount,
        currency=payload.currency,
        exchange_rate=fx,
        base_amount=payload.amount * fx,
        source_channel="manual",
        external_id=payload.external_id,
    )
    if created is None:
        raise AppError(
            status_code=409,
            code="DUPLICATE_EXPENSE",
            message_ar="تم تسجيل هذا المصروف مسبقاً بنفس المعرّف الخارجي.",
            message_en="Expense with this external_id already exists.",
        )
    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="EXPENSE_CREATED",
        target_type="expense",
        target_id=str(created.id),
        metadata={"category": payload.category, "source": "manual"},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return created


@router.post("/purchase-invoices", response_model=PurchaseInvoiceResponse, status_code=201)
def create_purchase_invoice_manual(
    payload: PurchaseInvoiceCreateRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> PurchaseInvoiceResponse:
    assert principal.active_restaurant_id is not None
    cfg = etl_repo.get_restaurant_settings(principal.session_id)
    fx = _resolve_fx_or_fail(
        etl_repo,
        restaurant_id=principal.active_restaurant_id,
        session_id=principal.session_id,
        currency=payload.currency,
        base_currency=cfg.base_currency,
        eff_date=payload.invoice_date,
    )
    inv = etl_repo.create_purchase_invoice(
        session_id=principal.session_id,
        restaurant_id=principal.active_restaurant_id,
        invoice_number=payload.invoice_number,
        supplier_name=payload.supplier_name,
        invoice_date=payload.invoice_date,
        currency=payload.currency,
        exchange_rate=fx,
        items=payload.items,
        post_immediately=payload.post_immediately,
        source_channel="manual",
        external_id=payload.external_id,
    )
    if inv is None:
        raise AppError(
            status_code=409,
            code="DUPLICATE_PURCHASE_INVOICE",
            message_ar="فاتورة المشتريات مسجلة مسبقاً بنفس المعرّف الخارجي.",
            message_en="Purchase invoice with this external_id already exists.",
        )
    auth_repo.insert_audit_log(
        restaurant_id=principal.active_restaurant_id,
        actor_user_id=principal.user_id,
        event_type="PURCHASE_INVOICE_CREATED",
        target_type="purchase_invoice",
        target_id=str(inv.id),
        metadata={"invoice_number": payload.invoice_number, "posted": payload.post_immediately},
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return inv


# --- External Integration Endpoints (AUT-15, ETL-22, API-14) ---


@router.post("/integrations/sales", response_model=IntegrationBatchResponse)
def ingest_integration_sales(
    records: list[IntegrationSalesRecord],
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    integration: IntegrationPrincipal = Depends(require_integration_scope("sales")),
    settings: Settings = Depends(get_app_settings),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> IntegrationBatchResponse:
    idem = _require_idempotency_key(idempotency_key)
    redis_store.check_rate_limit(
        bucket="integration",
        subject=f"{integration.restaurant_id.hex}:sales",
        max_requests=settings.rate_limit_upload_max,
        window_seconds=settings.rate_limit_upload_window_seconds,
    )
    scope = f"int_sales:{integration.restaurant_id.hex}"
    cached = redis_store.get_idempotent_response(scope, idem)
    if cached is not None:
        return IntegrationBatchResponse(**cached)

    cfg = etl_repo.get_restaurant_settings_for_job(integration.restaurant_id)
    fx_rates = etl_repo.get_fx_rates_map(integration.restaurant_id)
    existing_hashes = etl_repo.get_existing_sales_hashes(integration.restaurant_id)

    headers = [
        "date",
        "order_time",
        "item_name",
        "quantity",
        "unit_price",
        "total_sales",
        "cost",
        "category",
        "branch",
        "currency",
        "order_ref",
    ]
    mapping: dict[str, str | None] = {h: h for h in headers}
    batch_rows = [
        (
            idx,
            [
                r.date,
                r.order_time,
                r.item_name,
                str(r.quantity),
                str(r.unit_price) if r.unit_price is not None else None,
                str(r.total_sales) if r.total_sales is not None else None,
                str(r.cost) if r.cost is not None else None,
                r.category,
                r.branch,
                r.currency,
                r.external_id,
            ],
        )
        for idx, r in enumerate(records, start=1)
    ]
    cleaned = clean_sales_chunk(
        headers,
        batch_rows,
        mapping=mapping,
        restaurant_id_hex=integration.restaurant_id.hex,
        timezone_name=cfg.timezone,
        cutoff_hour=cfg.cutoff_hour,
        base_currency=cfg.base_currency,
        date_order="DMY",
        fx_lookup=fx_rates,
        existing_hashes=existing_hashes,
    )
    if cleaned.accepted:
        etl_repo.insert_sales_chunk(integration.restaurant_id, cleaned.accepted)
    if cleaned.issues:
        etl_repo.insert_data_quality_issues(integration.restaurant_id, None, cleaned.issues)

    resp = IntegrationBatchResponse(
        dataset_type="sales",
        accepted=len(cleaned.accepted),
        duplicates=cleaned.duplicate_count,
        rejected=cleaned.rejected_count,
        held_fx=cleaned.held_fx_count,
    )
    redis_store.save_idempotent_response(scope, idem, resp.model_dump())
    auth_repo.insert_audit_log(
        restaurant_id=integration.restaurant_id,
        actor_user_id=None,
        event_type="INTEGRATION_SALES_BATCH",
        target_type="integration_client",
        target_id=str(integration.client_id),
        metadata=resp.model_dump(),
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return resp


@router.post("/integrations/inventory", response_model=IntegrationBatchResponse)
def ingest_integration_inventory(
    records: list[InventoryItemUpsertRequest],
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    integration: IntegrationPrincipal = Depends(require_integration_scope("inventory")),
    settings: Settings = Depends(get_app_settings),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> IntegrationBatchResponse:
    idem = _require_idempotency_key(idempotency_key)
    redis_store.check_rate_limit(
        bucket="integration",
        subject=f"{integration.restaurant_id.hex}:inventory",
        max_requests=settings.rate_limit_upload_max,
        window_seconds=settings.rate_limit_upload_window_seconds,
    )
    scope = f"int_inv:{integration.restaurant_id.hex}"
    cached = redis_store.get_idempotent_response(scope, idem)
    if cached is not None:
        return IntegrationBatchResponse(**cached)

    for rec in records:
        etl_repo.upsert_inventory_item(
            session_id=None,
            restaurant_id=integration.restaurant_id,
            item_name=rec.item_name,
            unit=rec.unit,
            current_qty=rec.current_qty,
            reorder_threshold=rec.reorder_threshold,
            last_cost=rec.last_cost,
            source_channel="api",
            reference_id=integration.client_id,
        )
    resp = IntegrationBatchResponse(
        dataset_type="inventory",
        accepted=len(records),
        duplicates=0,
        rejected=0,
        held_fx=0,
    )
    redis_store.save_idempotent_response(scope, idem, resp.model_dump())
    auth_repo.insert_audit_log(
        restaurant_id=integration.restaurant_id,
        actor_user_id=None,
        event_type="INTEGRATION_INVENTORY_BATCH",
        target_type="integration_client",
        target_id=str(integration.client_id),
        metadata=resp.model_dump(),
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return resp


@router.post("/integrations/expenses", response_model=IntegrationBatchResponse)
def ingest_integration_expenses(
    records: list[ExpenseCreateRequest],
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    integration: IntegrationPrincipal = Depends(require_integration_scope("expenses")),
    settings: Settings = Depends(get_app_settings),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> IntegrationBatchResponse:
    idem = _require_idempotency_key(idempotency_key)
    redis_store.check_rate_limit(
        bucket="integration",
        subject=f"{integration.restaurant_id.hex}:expenses",
        max_requests=settings.rate_limit_upload_max,
        window_seconds=settings.rate_limit_upload_window_seconds,
    )
    scope = f"int_exp:{integration.restaurant_id.hex}"
    cached = redis_store.get_idempotent_response(scope, idem)
    if cached is not None:
        return IntegrationBatchResponse(**cached)

    cfg = etl_repo.get_restaurant_settings_for_job(integration.restaurant_id)
    fx_rates = etl_repo.get_fx_rates_map(integration.restaurant_id)
    accepted = 0
    dups = 0
    held_fx = 0
    issues: list[DataQualityIssueRecord] = []

    for idx, rec in enumerate(records, start=1):
        fx = (
            Decimal("1")
            if rec.currency == cfg.base_currency
            else fx_rates.get((rec.currency, cfg.base_currency, rec.expense_date), Decimal("0"))
        )
        if fx <= Decimal("0"):
            held_fx += 1
            issues.append(
                DataQualityIssueRecord(
                    row_number=idx,
                    issue_code="MISSING_FX_RATE",
                    severity="blocking",
                    message_ar=f"سعر الصرف {rec.currency}->{cfg.base_currency} مفقود.",
                    message_en=f"Missing FX rate {rec.currency}->{cfg.base_currency}.",
                    raw_row=rec.model_dump(mode="json"),
                )
            )
            continue
        created = etl_repo.create_expense(
            session_id=None,
            restaurant_id=integration.restaurant_id,
            expense_date=rec.expense_date,
            category=rec.category,
            description=rec.description,
            amount=rec.amount,
            currency=rec.currency,
            exchange_rate=fx,
            base_amount=rec.amount * fx,
            source_channel="api",
            external_id=rec.external_id,
        )
        if created is None:
            dups += 1
        else:
            accepted += 1

    if issues:
        etl_repo.insert_data_quality_issues(integration.restaurant_id, None, issues)
    resp = IntegrationBatchResponse(
        dataset_type="expenses",
        accepted=accepted,
        duplicates=dups,
        rejected=0,
        held_fx=held_fx,
    )
    redis_store.save_idempotent_response(scope, idem, resp.model_dump())
    auth_repo.insert_audit_log(
        restaurant_id=integration.restaurant_id,
        actor_user_id=None,
        event_type="INTEGRATION_EXPENSES_BATCH",
        target_type="integration_client",
        target_id=str(integration.client_id),
        metadata=resp.model_dump(),
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return resp


@router.post("/integrations/purchases", response_model=IntegrationBatchResponse)
def ingest_integration_purchases(
    records: list[PurchaseInvoiceCreateRequest],
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    integration: IntegrationPrincipal = Depends(require_integration_scope("purchases")),
    settings: Settings = Depends(get_app_settings),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    etl_repo: ETLRepository = Depends(get_etl_repo),
    auth_repo: AuthRepository = Depends(get_auth_repo),
) -> IntegrationBatchResponse:
    idem = _require_idempotency_key(idempotency_key)
    redis_store.check_rate_limit(
        bucket="integration",
        subject=f"{integration.restaurant_id.hex}:purchases",
        max_requests=settings.rate_limit_upload_max,
        window_seconds=settings.rate_limit_upload_window_seconds,
    )
    scope = f"int_pur:{integration.restaurant_id.hex}"
    cached = redis_store.get_idempotent_response(scope, idem)
    if cached is not None:
        return IntegrationBatchResponse(**cached)

    cfg = etl_repo.get_restaurant_settings_for_job(integration.restaurant_id)
    fx_rates = etl_repo.get_fx_rates_map(integration.restaurant_id)
    accepted = 0
    dups = 0
    held_fx = 0
    issues: list[DataQualityIssueRecord] = []

    for idx, rec in enumerate(records, start=1):
        fx = (
            Decimal("1")
            if rec.currency == cfg.base_currency
            else fx_rates.get((rec.currency, cfg.base_currency, rec.invoice_date), Decimal("0"))
        )
        if fx <= Decimal("0"):
            held_fx += 1
            issues.append(
                DataQualityIssueRecord(
                    row_number=idx,
                    issue_code="MISSING_FX_RATE",
                    severity="blocking",
                    message_ar=f"سعر الصرف {rec.currency}->{cfg.base_currency} مفقود.",
                    message_en=f"Missing FX rate {rec.currency}->{cfg.base_currency}.",
                    raw_row=rec.model_dump(mode="json"),
                )
            )
            continue
        inv = etl_repo.create_purchase_invoice(
            session_id=None,
            restaurant_id=integration.restaurant_id,
            invoice_number=rec.invoice_number,
            supplier_name=rec.supplier_name,
            invoice_date=rec.invoice_date,
            currency=rec.currency,
            exchange_rate=fx,
            items=rec.items,
            post_immediately=rec.post_immediately,
            source_channel="api",
            external_id=rec.external_id,
        )
        if inv is None:
            dups += 1
        else:
            accepted += 1

    if issues:
        etl_repo.insert_data_quality_issues(integration.restaurant_id, None, issues)
    resp = IntegrationBatchResponse(
        dataset_type="purchases",
        accepted=accepted,
        duplicates=dups,
        rejected=0,
        held_fx=held_fx,
    )
    redis_store.save_idempotent_response(scope, idem, resp.model_dump())
    auth_repo.insert_audit_log(
        restaurant_id=integration.restaurant_id,
        actor_user_id=None,
        event_type="INTEGRATION_PURCHASES_BATCH",
        target_type="integration_client",
        target_id=str(integration.client_id),
        metadata=resp.model_dump(),
        request_id=request_id_ctx.get(),
        ip_address=None,
    )
    return resp
