"""Stage 10 Commercial, Receipt PDF/QR, Public Verify, and Admin TOTP routes (COM-01..23)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.db.commercial_repository import CommercialRepository
from ai_service_fastapi.app.db.repository import SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    get_app_settings,
    get_commercial_repo,
    get_redis_store,
    require_read_access,
    require_role,
)
from ai_service_fastapi.app.schemas.commercial import (
    ManualPaymentRequest,
    PlanCreateRequest,
    PlanResponse,
    PlatformSummaryResponse,
    PublicVerifyReceiptResponse,
    ReceiptResponse,
    SubscriptionSnapshot,
    TotpEnrollResponse,
    TotpVerifyRequest,
    TotpVerifyResponse,
    VoidReceiptRequest,
)
from ai_service_fastapi.app.services.commercial_service import render_receipt_pdf
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore, extract_client_ip

router = APIRouter(tags=["commercial"])


@router.get("/api/v1/subscription/me", response_model=SubscriptionSnapshot)
def get_my_subscription(
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> SubscriptionSnapshot:
    assert principal.active_restaurant_id is not None
    sub = commercial_repo.get_active_subscription_for_restaurant(principal.active_restaurant_id)
    if sub is None:
        raise AppError(
            status_code=404,
            code="SUBSCRIPTION_NOT_FOUND",
            message_ar="لا يوجد اشتراك مسجل لهذا المطعم.",
            message_en="No subscription found for this restaurant.",
        )
    return sub


@router.get("/api/v1/receipts", response_model=list[ReceiptResponse])
def list_my_receipts(
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> list[ReceiptResponse]:
    return commercial_repo.list_restaurant_receipts(principal.session_id)


@router.get("/api/v1/receipts/{receipt_id}/pdf")
def download_receipt_pdf(
    receipt_id: UUID,
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "viewer")),
    _read_guard: SessionPrincipal = Depends(require_read_access),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> Response:
    rec, rest_name, plan_name = commercial_repo.get_receipt_for_pdf(
        principal.session_id, receipt_id
    )
    pdf_bytes = render_receipt_pdf(
        receipt_number=rec.receipt_number,
        restaurant_name=rest_name,
        plan_name=plan_name,
        amount=rec.amount,
        currency=rec.currency,
        payment_method=rec.payment_method,
        payment_reference=rec.payment_reference,
        period_start=rec.period_start,
        period_end=rec.period_end,
        verify_url=rec.verify_url or f"https://rip.local/verify/{rec.receipt_number}",
        status=rec.status,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{rec.receipt_number}.pdf"'},
    )


@router.get("/verify/{token}", response_model=PublicVerifyReceiptResponse)
def public_verify_receipt(
    token: str,
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> PublicVerifyReceiptResponse:
    ip = extract_client_ip(request, settings)
    redis_store.check_rate_limit(
        bucket="public_verify",
        subject=ip,
        max_requests=20,
        window_seconds=60,
    )
    return commercial_repo.verify_receipt_public(token)


@router.get("/api/v1/admin/plans", response_model=list[PlanResponse])
def admin_list_plans(
    _principal: SessionPrincipal = Depends(require_role("platform_admin")),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> list[PlanResponse]:
    return commercial_repo.list_plans()


@router.post("/api/v1/admin/plans", response_model=PlanResponse, status_code=201)
def admin_create_plan(
    payload: PlanCreateRequest,
    _principal: SessionPrincipal = Depends(require_role("platform_admin")),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> PlanResponse:
    return commercial_repo.create_plan(payload)


@router.post("/api/v1/admin/payments", response_model=ReceiptResponse, status_code=201)
def admin_record_manual_payment(
    request: Request,
    payload: ManualPaymentRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _principal: SessionPrincipal = Depends(require_role("platform_admin")),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> ReceiptResponse:
    if not idempotency_key:
        raise AppError(
            status_code=400,
            code="MISSING_IDEMPOTENCY_KEY",
            message_ar="مطلوب ترويسة Idempotency-Key لتسجيل الدفعة اليدوية.",
            message_en="Idempotency-Key header is required for manual payment recording.",
        )
    cached = redis_store.get_idempotent_response("admin_manual_payment", idempotency_key.strip())
    if cached is not None:
        return ReceiptResponse.model_validate(cached)
    pub_url = str(request.base_url).rstrip("/")
    created = commercial_repo.record_manual_payment_and_extend(payload, public_base_url=pub_url)
    redis_store.save_idempotent_response(
        "admin_manual_payment", idempotency_key.strip(), created.model_dump(mode="json")
    )
    return created


@router.post("/api/v1/admin/receipts/{receipt_id}/void", response_model=ReceiptResponse)
def admin_void_receipt(
    receipt_id: UUID,
    payload: VoidReceiptRequest,
    _principal: SessionPrincipal = Depends(require_role("platform_admin")),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> ReceiptResponse:
    return commercial_repo.void_receipt(receipt_id, reason=payload.reason)


@router.get("/api/v1/admin/platform-summary", response_model=PlatformSummaryResponse)
def admin_platform_summary(
    _principal: SessionPrincipal = Depends(require_role("platform_admin")),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> PlatformSummaryResponse:
    return commercial_repo.get_platform_summary()


@router.post("/api/v1/admin/totp/enroll", response_model=TotpEnrollResponse)
def admin_enroll_totp(
    principal: SessionPrincipal = Depends(require_role("platform_admin")),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> TotpEnrollResponse:
    return commercial_repo.enroll_admin_totp(principal.user_id, principal.email)


@router.post("/api/v1/admin/totp/verify", response_model=TotpVerifyResponse)
def admin_verify_totp(
    payload: TotpVerifyRequest,
    principal: SessionPrincipal = Depends(require_role("platform_admin")),
    commercial_repo: CommercialRepository = Depends(get_commercial_repo),
) -> TotpVerifyResponse:
    ok, used_rec = commercial_repo.verify_admin_totp(principal.user_id, payload.code)
    if not ok:
        raise AppError(
            status_code=401,
            code="INVALID_TOTP_CODE",
            message_ar="رمز التحقق الثنائي (TOTP) غير صحيح.",
            message_en="Invalid TOTP or recovery code.",
        )
    return TotpVerifyResponse(verified=True, used_recovery_code=used_rec)
