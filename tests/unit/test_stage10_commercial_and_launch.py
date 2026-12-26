"""Stage 10 tests: Commercial subscriptions, PDF/QR receipts, Retention, TOTP & Registry."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pyotp
import pytest

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.core.security import hash_sha256
from ai_service_fastapi.app.schemas.commercial import (
    ManualPaymentRequest,
    PlanCreateRequest,
    PlanResponse,
    PlatformSummaryResponse,
    PublicVerifyReceiptResponse,
    ReceiptResponse,
    SubscriptionSnapshot,
    TotpEnrollResponse,
)
from ai_service_fastapi.app.services.commercial_service import (
    check_plan_limit,
    derive_effective_subscription_status,
    format_receipt_number,
    generate_verify_token,
)
from ai_service_fastapi.app.services.retention_service import (
    RetentionCandidate,
    evaluate_retention_candidates,
    find_unregistered_tenant_tables,
)
from ai_service_fastapi.app.services.totp_service import (
    generate_totp_enrollment,
    verify_totp_code,
)
from tests.unit.test_stage4_etl import _login_headers, build_stage4_test_client

ROOT = Path(__file__).resolve().parents[2]


class FakeCommercialRepository:
    """In-memory Stage 10 repository for deterministic tests."""

    def __init__(self) -> None:
        self.plans: dict[UUID, PlanResponse] = {}
        self.subs_by_rest: dict[UUID, SubscriptionSnapshot] = {}
        self.receipts: dict[UUID, ReceiptResponse] = {}
        self.receipts_by_hash: dict[str, ReceiptResponse] = {}
        self.rest_names: dict[UUID, str] = {}
        self.totp_secrets: dict[UUID, str] = {}
        self.recovery_hashes: dict[UUID, set[str]] = {}

    def get_active_subscription_for_restaurant(
        self, restaurant_id: UUID
    ) -> SubscriptionSnapshot | None:
        sub = self.subs_by_rest.get(restaurant_id)
        if sub is None:
            return None
        eff = derive_effective_subscription_status(
            stored_status=sub.stored_status,
            end_date=sub.end_date,
            grace_days=sub.grace_days,
        )
        return sub.model_copy(update={"effective_status": eff})

    def list_plans(self) -> list[PlanResponse]:
        return list(self.plans.values())

    def create_plan(self, payload: PlanCreateRequest) -> PlanResponse:
        pid = uuid7()
        plan = PlanResponse(
            id=pid,
            code=payload.code,
            name_ar=payload.name_ar,
            name_en=payload.name_en,
            price=payload.price,
            currency=payload.currency,
            period=payload.period,
            max_branches=payload.max_branches,
            max_users=payload.max_users,
            max_upload_mb=payload.max_upload_mb,
            max_rows_per_upload=payload.max_rows_per_upload,
            history_months=payload.history_months,
            features=payload.features,
            is_active=True,
        )
        self.plans[pid] = plan
        return plan

    def record_manual_payment_and_extend(
        self,
        payload: ManualPaymentRequest,
        *,
        public_base_url: str,
    ) -> ReceiptResponse:
        plan = self.plans[payload.plan_id]
        today = date.today()
        p_end = today + timedelta(days=30 * payload.period_months)
        sub_id = uuid7()
        self.subs_by_rest[payload.restaurant_id] = SubscriptionSnapshot(
            subscription_id=sub_id,
            restaurant_id=payload.restaurant_id,
            plan_id=plan.id,
            plan_code=plan.code,
            plan_name_ar=plan.name_ar,
            stored_status="active",
            effective_status="active",
            start_date=today,
            end_date=p_end,
            grace_days=0,
            max_branches=plan.max_branches,
            max_users=plan.max_users,
            max_upload_mb=plan.max_upload_mb,
            max_rows_per_upload=plan.max_rows_per_upload,
            history_months=plan.history_months,
        )
        rid = uuid7()
        token = generate_verify_token()
        th = hash_sha256(token)
        rec = ReceiptResponse(
            id=rid,
            restaurant_id=payload.restaurant_id,
            subscription_id=sub_id,
            receipt_number=format_receipt_number(today.year, len(self.receipts) + 1),
            payment_method=payload.payment_method,
            payment_reference=payload.payment_reference,
            amount=payload.amount,
            currency=payload.currency,
            period_start=today,
            period_end=p_end,
            status="valid",
            verify_url=f"{public_base_url}/verify/{token}",
            created_at=datetime.now(UTC),
        )
        self.receipts[rid] = rec
        self.receipts_by_hash[th] = rec
        return rec

    def void_receipt(self, receipt_id: UUID, *, reason: str) -> ReceiptResponse:
        rec = self.receipts.get(receipt_id)
        if not rec:
            raise AppError(
                status_code=404,
                code="RECEIPT_NOT_FOUND",
                message_ar="السند المطلوب غير موجود.",
                message_en="Receipt not found.",
            )
        voided = rec.model_copy(update={"status": "voided"})
        self.receipts[receipt_id] = voided
        for h, r in list(self.receipts_by_hash.items()):
            if r.id == receipt_id:
                self.receipts_by_hash[h] = voided
        return voided

    def list_restaurant_receipts(self, session_id: UUID) -> list[ReceiptResponse]:
        return list(self.receipts.values())

    def get_receipt_for_pdf(
        self, session_id: UUID, receipt_id: UUID
    ) -> tuple[ReceiptResponse, str, str]:
        rec = self.receipts[receipt_id]
        return rec, self.rest_names.get(rec.restaurant_id, "مطعم الأصالة"), "Pro Plan"

    def verify_receipt_public(self, token: str) -> PublicVerifyReceiptResponse:
        rec = self.receipts_by_hash.get(hash_sha256(token))
        if not rec:
            raise AppError(
                status_code=404,
                code="RECEIPT_NOT_FOUND",
                message_ar="رمز التحقق غير صالح أو السند غير موجود.",
                message_en="Invalid verification token.",
            )
        return PublicVerifyReceiptResponse(
            valid=(rec.status == "valid"),
            receipt_number=rec.receipt_number,
            restaurant_short_name=self.rest_names.get(rec.restaurant_id, "مطعم")[:24],
            amount=rec.amount,
            currency=rec.currency,
            period_start=rec.period_start,
            period_end=rec.period_end,
            status=rec.status,
        )

    def get_platform_summary(self) -> PlatformSummaryResponse:
        active = trial = expired = suspended = 0
        for sub in self.subs_by_rest.values():
            eff = derive_effective_subscription_status(
                stored_status=sub.stored_status,
                end_date=sub.end_date,
                grace_days=sub.grace_days,
            )
            if eff == "active":
                active += 1
            elif eff == "trial":
                trial += 1
            elif eff == "expired":
                expired += 1
            elif eff == "suspended":
                suspended += 1
        income: dict[str, Decimal] = {}
        for rec in self.receipts.values():
            if rec.status == "valid":
                income[rec.currency] = income.get(rec.currency, Decimal("0.00")) + rec.amount
        return PlatformSummaryResponse(
            active_count=active,
            trial_count=trial,
            expired_count=expired,
            suspended_count=suspended,
            income_by_currency=income,
        )

    def enroll_admin_totp(self, user_id: UUID, email: str) -> TotpEnrollResponse:
        secret, uri, qr_b64, raw_codes, hashed_codes = generate_totp_enrollment(email)
        self.totp_secrets[user_id] = secret
        self.recovery_hashes[user_id] = set(hashed_codes)
        return TotpEnrollResponse(
            secret=secret,
            provisioning_uri=uri,
            qr_png_base64=qr_b64,
            recovery_codes=raw_codes,
        )

    def verify_admin_totp(self, user_id: UUID, code: str) -> tuple[bool, bool]:
        sec = self.totp_secrets.get(user_id)
        if sec and verify_totp_code(sec, code):
            return True, False
        ch = hash_sha256(code.strip().upper())
        hashes = self.recovery_hashes.get(user_id, set())
        if ch in hashes:
            hashes.remove(ch)
            return True, True
        return False, False


def test_subscription_enforcement_expired_grace_suspended_and_limits(tmp_path: Path) -> None:
    """Verify COM-01..06 & API-13: expired read-only, grace_days, suspended, plan limits."""
    today = date(2026, 12, 26)
    assert (
        derive_effective_subscription_status(
            stored_status="active", end_date=today - timedelta(days=1), grace_days=0, today=today
        )
        == "expired"
    )
    assert (
        derive_effective_subscription_status(
            stored_status="active", end_date=today - timedelta(days=1), grace_days=2, today=today
        )
        == "active"
    )
    with pytest.raises(AppError) as exc_lim:
        check_plan_limit(
            limit_name_ar="الفروع", limit_name_en="branches", current_value=1, max_allowed=1
        )
    assert exc_lim.value.code == "PLAN_LIMIT_EXCEEDED"

    client, auth_repo, _, _, _ = build_stage4_test_client(tmp_path)
    comm_repo = FakeCommercialRepository()
    client.app.state.commercial_repo = comm_repo  # type: ignore[attr-defined]
    rest_id = next(iter(auth_repo.restaurants.keys()))
    owner_h = _login_headers(client, "owner@test.local", "OwnerStrong#2026!")

    # Set expired subscription
    comm_repo.subs_by_rest[rest_id] = SubscriptionSnapshot(
        subscription_id=uuid7(),
        restaurant_id=rest_id,
        plan_id=uuid7(),
        plan_code="PRO",
        plan_name_ar="احترافية",
        stored_status="active",
        effective_status="expired",
        start_date=date.today() - timedelta(days=40),
        end_date=date.today() - timedelta(days=5),
        grace_days=0,
        max_branches=2,
        max_users=5,
        max_upload_mb=10,
        max_rows_per_upload=50000,
        history_months=12,
    )

    # Expired: reads allowed (200), writes blocked (403 SUBSCRIPTION_EXPIRED)
    assert client.get("/api/v1/analytics", headers=owner_h).status_code == 200
    assert client.get("/api/v1/subscription/me", headers=owner_h).status_code == 200
    w_resp = client.post(
        "/api/v1/inventory", headers=owner_h, json={"item_name": "Tomato", "current_qty": 10}
    )
    assert w_resp.status_code == 403
    assert w_resp.json()["code"] == "SUBSCRIPTION_EXPIRED"

    # Suspended: both reads and writes blocked (403 ACCOUNT_SUSPENDED)
    comm_repo.subs_by_rest[rest_id] = comm_repo.subs_by_rest[rest_id].model_copy(
        update={"stored_status": "suspended"}
    )
    r_susp = client.get("/api/v1/analytics", headers=owner_h)
    assert r_susp.status_code == 403
    assert r_susp.json()["code"] == "ACCOUNT_SUSPENDED"


def test_receipts_pdf_qr_public_verify_and_admin_totp(tmp_path: Path) -> None:
    """Verify COM-10..14 & COM-23: payment, PDF+QR, verify, voiding, summary, TOTP."""
    client, auth_repo, _, _, _ = build_stage4_test_client(tmp_path)
    comm_repo = FakeCommercialRepository()
    client.app.state.commercial_repo = comm_repo  # type: ignore[attr-defined]
    rest_id = next(iter(auth_repo.restaurants.keys()))
    comm_repo.rest_names[rest_id] = "مطعم الأصالة"

    owner_h = _login_headers(client, "owner@test.local", "OwnerStrong#2026!")
    admin_h = _login_headers(client, "admin@test.local", "AdminStrong#2026!")

    # Admin creates plan & records manual payment with Idempotency-Key
    p_resp = client.post(
        "/api/v1/admin/plans",
        headers=admin_h,
        json={
            "code": "PRO_M",
            "name_ar": "خطة شهرية",
            "name_en": "Monthly Pro",
            "price": "25000.00",
            "currency": "YER",
            "period": "monthly",
            "max_branches": 3,
            "max_users": 10,
            "max_upload_mb": 20,
            "max_rows_per_upload": 50000,
            "history_months": 12,
        },
    )
    assert p_resp.status_code == 201
    plan_id = p_resp.json()["id"]

    pay_resp = client.post(
        "/api/v1/admin/payments",
        headers={**admin_h, "Idempotency-Key": "pay-idem-001"},
        json={
            "restaurant_id": str(rest_id),
            "plan_id": plan_id,
            "payment_method": "cash",
            "payment_reference": "CASH-991",
            "amount": "25000.00",
            "currency": "YER",
            "period_months": 1,
        },
    )
    assert pay_resp.status_code == 201
    rec_data = pay_resp.json()
    assert rec_data["receipt_number"].startswith("RIP-")
    token = rec_data["verify_url"].split("/verify/")[-1]

    # Restaurant downloads PDF receipt
    pdf_resp = client.get(f"/api/v1/receipts/{rec_data['id']}/pdf", headers=owner_h)
    assert pdf_resp.status_code == 200
    assert pdf_resp.content.startswith(b"%PDF-")

    # Public verify works; forged token returns 404
    ver_ok = client.get(f"/verify/{token}")
    assert ver_ok.status_code == 200
    assert ver_ok.json()["valid"] is True
    assert client.get("/verify/forged-token-123").status_code == 404

    # Platform summary separates currencies & voiding reflects in /verify
    summary = client.get("/api/v1/admin/platform-summary", headers=admin_h)
    assert summary.status_code == 200
    assert Decimal(summary.json()["income_by_currency"]["YER"]) == Decimal("25000.00")

    void_r = client.post(
        f"/api/v1/admin/receipts/{rec_data['id']}/void",
        headers=admin_h,
        json={"reason": "Entered wrong amount"},
    )
    assert void_r.status_code == 200
    assert client.get(f"/verify/{token}").json()["valid"] is False

    # Mandatory Admin TOTP (COM-23)
    enroll = client.post("/api/v1/admin/totp/enroll", headers=admin_h)
    assert enroll.status_code == 200
    secret = enroll.json()["secret"]
    rec_code = enroll.json()["recovery_codes"][0]

    totp_now = pyotp.TOTP(secret).now()
    assert (
        client.post(
            "/api/v1/admin/totp/verify", headers=admin_h, json={"code": totp_now}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/admin/totp/verify", headers=admin_h, json={"code": "000000"}
        ).status_code
        == 401
    )
    # Recovery code works once then is consumed
    r1 = client.post("/api/v1/admin/totp/verify", headers=admin_h, json={"code": rec_code})
    assert r1.status_code == 200 and r1.json()["used_recovery_code"] is True
    assert (
        client.post(
            "/api/v1/admin/totp/verify", headers=admin_h, json={"code": rec_code}
        ).status_code
        == 401
    )


def test_retention_central_registry_and_clock_injection() -> None:
    """Verify COM-20 & COM-21: all restaurant_id DDL tables registered; dry-run & 90d clock."""
    missing = find_unregistered_tenant_tables(ROOT / "oracle_db" / "schema")
    assert missing == [], f"Unregistered tenant tables: {missing}"

    r_notice = uuid7()
    r_purge = uuid7()
    base_now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    candidates = [
        RetentionCandidate(
            restaurant_id=r_notice,
            suspended_at=base_now - timedelta(days=84),
            storage_keys=[],
        ),
        RetentionCandidate(
            restaurant_id=r_purge,
            suspended_at=base_now - timedelta(days=91),
            storage_keys=["a/b.csv"],
        ),
    ]

    noticed: list[UUID] = []
    purged: list[UUID] = []

    dry_rep = evaluate_retention_candidates(
        candidates=candidates,
        now_fn=lambda: base_now,
        dry_run=True,
        on_pre_notice=noticed.append,
        on_purge=lambda rid, _lbl, keys: (purged.append(rid), len(keys))[1],
    )
    assert dry_rep.dry_run is True
    assert r_notice in dry_rep.pre_notices_sent
    assert r_purge in dry_rep.purged_restaurants
    assert noticed == [] and purged == []

    live_rep = evaluate_retention_candidates(
        candidates=candidates,
        now_fn=lambda: base_now,
        dry_run=False,
        on_pre_notice=noticed.append,
        on_purge=lambda rid, _lbl, keys: (purged.append(rid), len(keys))[1],
    )
    assert live_rep.deleted_storage_files == 1
    assert noticed == [r_notice]
    assert purged == [r_purge]
