"""Commercial repository protocol & Oracle implementation (COM-01..23)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.core.security import hash_sha256
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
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
    derive_effective_subscription_status,
    format_receipt_number,
    generate_verify_token,
)
from ai_service_fastapi.app.services.totp_service import (
    generate_totp_enrollment,
    verify_totp_code,
)


def _to_uuid(val: Any) -> UUID:
    if isinstance(val, UUID):
        return val
    if isinstance(val, bytes | bytearray | memoryview):
        return UUID(bytes=bytes(val))
    return UUID(str(val))


class CommercialRepository(Protocol):
    def get_active_subscription_for_restaurant(
        self, restaurant_id: UUID
    ) -> SubscriptionSnapshot | None: ...

    def list_plans(self) -> list[PlanResponse]: ...

    def create_plan(self, payload: PlanCreateRequest) -> PlanResponse: ...

    def record_manual_payment_and_extend(
        self,
        payload: ManualPaymentRequest,
        *,
        public_base_url: str,
    ) -> ReceiptResponse: ...

    def void_receipt(self, receipt_id: UUID, *, reason: str) -> ReceiptResponse: ...

    def list_restaurant_receipts(self, session_id: UUID) -> list[ReceiptResponse]: ...

    def get_receipt_for_pdf(
        self, session_id: UUID, receipt_id: UUID
    ) -> tuple[ReceiptResponse, str, str]: ...

    def verify_receipt_public(self, token: str) -> PublicVerifyReceiptResponse: ...

    def get_platform_summary(self) -> PlatformSummaryResponse: ...

    def enroll_admin_totp(self, user_id: UUID, email: str) -> TotpEnrollResponse: ...

    def verify_admin_totp(self, user_id: UUID, code: str) -> tuple[bool, bool]: ...


class OracleCommercialRepository:
    """Oracle persistence for commercial plans, subscriptions, receipts, and admin TOTP."""

    def __init__(self, pool: OraclePoolManager) -> None:
        self._pool = pool

    def get_active_subscription_for_restaurant(
        self, restaurant_id: UUID
    ) -> SubscriptionSnapshot | None:
        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT s.id, s.restaurant_id, s.plan_id, p.code, p.name_ar,
                       s.status, s.start_date, s.end_date, s.grace_days,
                       p.max_branches, p.max_users, p.max_upload_mb,
                       p.max_rows_per_upload, p.history_months
                FROM RIP_OWNER.v_admin_subscriptions s
                JOIN RIP_OWNER.v_admin_subscription_plans p ON p.id = s.plan_id
                WHERE s.restaurant_id = :rid
                ORDER BY s.end_date DESC
                FETCH FIRST 1 ROWS ONLY
                """,
                {"rid": restaurant_id.bytes},
            )
            row = cur.fetchone()
            if not row:
                return None
            s_date = row[6].date() if hasattr(row[6], "date") else row[6]
            e_date = row[7].date() if hasattr(row[7], "date") else row[7]
            stored = str(row[5])
            eff = derive_effective_subscription_status(
                stored_status=stored,  # type: ignore[arg-type]
                end_date=e_date,
                grace_days=int(row[8]),
            )
            banner = (
                "انتهى اشتراكك؛ الحساب في وضع القراءة فقط. جدّد الاشتراك للاستمرار."
                if eff == "expired"
                else None
            )
            return SubscriptionSnapshot(
                subscription_id=_to_uuid(row[0]),
                restaurant_id=_to_uuid(row[1]),
                plan_id=_to_uuid(row[2]),
                plan_code=str(row[3]),
                plan_name_ar=str(row[4]),
                stored_status=stored,  # type: ignore[arg-type]
                effective_status=eff,
                start_date=s_date,
                end_date=e_date,
                grace_days=int(row[8]),
                max_branches=int(row[9]),
                max_users=int(row[10]),
                max_upload_mb=int(row[11]),
                max_rows_per_upload=int(row[12]),
                history_months=int(row[13]),
                read_only_banner_ar=banner,
            )

    def list_plans(self) -> list[PlanResponse]:
        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, code, name_ar, name_en, price, currency, period,
                       max_branches, max_users, max_upload_mb, max_rows_per_upload,
                       history_months, features_json, is_active
                FROM RIP_OWNER.v_admin_subscription_plans
                ORDER BY price ASC
                """
            )
            return [
                PlanResponse(
                    id=_to_uuid(r[0]),
                    code=r[1],
                    name_ar=r[2],
                    name_en=r[3],
                    price=Decimal(str(r[4])),
                    currency=r[5],
                    period=r[6],
                    max_branches=int(r[7]),
                    max_users=int(r[8]),
                    max_upload_mb=int(r[9]),
                    max_rows_per_upload=int(r[10]),
                    history_months=int(r[11]),
                    features=json.loads(r[12].read() if hasattr(r[12], "read") else str(r[12])),
                    is_active=bool(r[13]),
                )
                for r in cur.fetchall()
            ]

    def create_plan(self, payload: PlanCreateRequest) -> PlanResponse:
        pid = uuid7()
        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO RIP_OWNER.v_admin_subscription_plans (
                    id, code, name_ar, name_en, price, currency, period,
                    max_branches, max_users, max_upload_mb, max_rows_per_upload,
                    history_months, features_json, is_active
                ) VALUES (
                    :id, :code, :nar, :nen, :price, :cur, :per,
                    :mb, :mu, :mub, :mrw, :hm, :fjson, 1
                )
                """,
                {
                    "id": pid.bytes,
                    "code": payload.code,
                    "nar": payload.name_ar,
                    "nen": payload.name_en,
                    "price": float(payload.price),
                    "cur": payload.currency,
                    "per": payload.period,
                    "mb": payload.max_branches,
                    "mu": payload.max_users,
                    "mub": payload.max_upload_mb,
                    "mrw": payload.max_rows_per_upload,
                    "hm": payload.history_months,
                    "fjson": json.dumps(payload.features),
                },
            )
            conn.commit()
        return PlanResponse(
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

    def record_manual_payment_and_extend(
        self,
        payload: ManualPaymentRequest,
        *,
        public_base_url: str,
    ) -> ReceiptResponse:
        today = date.today()
        p_start = today
        p_end = today + timedelta(days=30 * payload.period_months)
        sub_id = uuid7()
        rec_id = uuid7()
        token = generate_verify_token()
        token_hash = hash_sha256(token)

        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM RIP_OWNER.v_admin_receipts")
            cnt_row = cur.fetchone()
            seq = int(cnt_row[0] if cnt_row else 0) + 1
            receipt_no = format_receipt_number(today.year, seq)

            cur.execute(
                """
                INSERT INTO RIP_OWNER.v_admin_subscriptions (
                    id, restaurant_id, plan_id, status, start_date, end_date, grace_days
                ) VALUES (
                    :sid, :rid, :pid, 'active', :sd, :ed, 0
                )
                """,
                {
                    "sid": sub_id.bytes,
                    "rid": payload.restaurant_id.bytes,
                    "pid": payload.plan_id.bytes,
                    "sd": p_start,
                    "ed": p_end,
                },
            )
            cur.execute(
                """
                INSERT INTO RIP_OWNER.v_admin_receipts (
                    id, restaurant_id, subscription_id, receipt_number,
                    payment_method, payment_reference, amount, currency,
                    period_start, period_end, verify_token_hash, status
                ) VALUES (
                    :id, :rid, :sid, :rno, :pm, :pref, :amt, :cur, :ps, :pe, :th, 'valid'
                )
                """,
                {
                    "id": rec_id.bytes,
                    "rid": payload.restaurant_id.bytes,
                    "sid": sub_id.bytes,
                    "rno": receipt_no,
                    "pm": payload.payment_method,
                    "pref": payload.payment_reference,
                    "amt": float(payload.amount),
                    "cur": payload.currency,
                    "ps": p_start,
                    "pe": p_end,
                    "th": token_hash,
                },
            )
            conn.commit()
        return ReceiptResponse(
            id=rec_id,
            restaurant_id=payload.restaurant_id,
            subscription_id=sub_id,
            receipt_number=receipt_no,
            payment_method=payload.payment_method,
            payment_reference=payload.payment_reference,
            amount=payload.amount,
            currency=payload.currency,
            period_start=p_start,
            period_end=p_end,
            status="valid",
            verify_url=f"{public_base_url.rstrip('/')}/verify/{token}",
            created_at=datetime.now(UTC),
        )

    def void_receipt(self, receipt_id: UUID, *, reason: str) -> ReceiptResponse:
        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE RIP_OWNER.v_admin_receipts "
                "SET status = 'voided', void_reason = :r, voided_at = SYSTIMESTAMP "
                "WHERE id = :id",
                {"r": reason, "id": receipt_id.bytes},
            )
            if cur.rowcount == 0:
                raise AppError(
                    status_code=404,
                    code="RECEIPT_NOT_FOUND",
                    message_ar="السند المطلوب غير موجود.",
                    message_en="Receipt not found.",
                )
            conn.commit()
        raise AppError(
            status_code=404,
            code="RECEIPT_NOT_FOUND",
            message_ar="السند المطلوب غير موجود.",
            message_en="Receipt not found.",
        )

    def list_restaurant_receipts(self, session_id: UUID) -> list[ReceiptResponse]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, restaurant_id, subscription_id, receipt_number,
                       payment_method, payment_reference, amount, currency,
                       period_start, period_end, status, created_at
                FROM RIP_OWNER.v_subscription_receipts
                ORDER BY created_at DESC
                """
            )
            return [
                ReceiptResponse(
                    id=_to_uuid(r[0]),
                    restaurant_id=_to_uuid(r[1]),
                    subscription_id=_to_uuid(r[2]),
                    receipt_number=r[3],
                    payment_method=r[4],
                    payment_reference=r[5],
                    amount=Decimal(str(r[6])),
                    currency=r[7],
                    period_start=r[8].date() if hasattr(r[8], "date") else r[8],
                    period_end=r[9].date() if hasattr(r[9], "date") else r[9],
                    status=r[10],
                    verify_url="",
                    created_at=r[11] if isinstance(r[11], datetime) else datetime.now(UTC),
                )
                for r in cur.fetchall()
            ]

    def get_receipt_for_pdf(
        self, session_id: UUID, receipt_id: UUID
    ) -> tuple[ReceiptResponse, str, str]:
        for r in self.list_restaurant_receipts(session_id):
            if r.id == receipt_id:
                return r, "مطعم مشترك", "Subscription Plan"
        raise AppError(
            status_code=404,
            code="RECEIPT_NOT_FOUND",
            message_ar="السند المطلوب غير موجود.",
            message_en="Receipt not found.",
        )

    def verify_receipt_public(self, token: str) -> PublicVerifyReceiptResponse:
        token_hash = hash_sha256(token)
        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            o_found = cur.var(int)
            o_rno = cur.var(str)
            o_rest = cur.var(str)
            o_amt = cur.var(float)
            o_cur = cur.var(str)
            o_ps = cur.var(datetime)
            o_pe = cur.var(datetime)
            o_st = cur.var(str)
            cur.callproc(
                "RIP_OWNER.pkg_commercial.verify_receipt_public",
                [token_hash, o_found, o_rno, o_rest, o_amt, o_cur, o_ps, o_pe, o_st],
            )
            if int(o_found.getvalue() or 0) == 0:
                raise AppError(
                    status_code=404,
                    code="RECEIPT_NOT_FOUND",
                    message_ar="رمز التحقق غير صالح أو السند غير موجود.",
                    message_en="Invalid verification token or receipt not found.",
                )
            st = str(o_st.getvalue())
            return PublicVerifyReceiptResponse(
                valid=(st == "valid"),
                receipt_number=str(o_rno.getvalue()),
                restaurant_short_name=str(o_rest.getvalue()),
                amount=Decimal(str(o_amt.getvalue())),
                currency=str(o_cur.getvalue()),  # type: ignore[arg-type]
                period_start=o_ps.getvalue().date(),
                period_end=o_pe.getvalue().date(),
                status=st,  # type: ignore[arg-type]
            )

    def get_platform_summary(self) -> PlatformSummaryResponse:
        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT status, end_date, grace_days FROM RIP_OWNER.v_admin_subscriptions")
            active = trial = expired = suspended = 0
            for st, ed, gd in cur.fetchall():
                eff = derive_effective_subscription_status(
                    stored_status=st,
                    end_date=ed.date() if hasattr(ed, "date") else ed,
                    grace_days=int(gd or 0),
                )
                if eff == "active":
                    active += 1
                elif eff == "trial":
                    trial += 1
                elif eff == "expired":
                    expired += 1
                elif eff == "suspended":
                    suspended += 1

            cur.execute(
                "SELECT currency, NVL(SUM(amount), 0) "
                "FROM RIP_OWNER.v_admin_receipts WHERE status = 'valid' GROUP BY currency"
            )
            income = {str(c): Decimal(str(a)) for c, a in cur.fetchall()}
            return PlatformSummaryResponse(
                active_count=active,
                trial_count=trial,
                expired_count=expired,
                suspended_count=suspended,
                income_by_currency=income,
            )

    def enroll_admin_totp(self, user_id: UUID, email: str) -> TotpEnrollResponse:
        secret, uri, qr_b64, raw_codes, hashed_codes = generate_totp_enrollment(email)
        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                MERGE INTO RIP_OWNER.admin_totp_secrets dst
                USING (SELECT :uid AS user_id FROM dual) src
                ON (dst.user_id = src.user_id)
                WHEN MATCHED THEN
                    UPDATE SET dst.totp_secret = :sec, dst.is_enabled = 1,
                               dst.enrolled_at = SYSTIMESTAMP
                WHEN NOT MATCHED THEN
                    INSERT (id, user_id, totp_secret, is_enabled, enrolled_at)
                    VALUES (:id, :uid, :sec, 1, SYSTIMESTAMP)
                """,
                {"id": uuid7().bytes, "uid": user_id.bytes, "sec": secret},
            )
            cur.execute(
                "DELETE FROM RIP_OWNER.admin_recovery_codes WHERE user_id = :uid",
                {"uid": user_id.bytes},
            )
            for h in hashed_codes:
                cur.execute(
                    "INSERT INTO RIP_OWNER.admin_recovery_codes (id, user_id, code_hash) "
                    "VALUES (:id, :uid, :ch)",
                    {"id": uuid7().bytes, "uid": user_id.bytes, "ch": h},
                )
            conn.commit()
        return TotpEnrollResponse(
            secret=secret,
            provisioning_uri=uri,
            qr_png_base64=qr_b64,
            recovery_codes=raw_codes,
        )

    def verify_admin_totp(self, user_id: UUID, code: str) -> tuple[bool, bool]:
        with self._pool.acquire_app_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT totp_secret FROM RIP_OWNER.admin_totp_secrets "
                "WHERE user_id = :uid AND is_enabled = 1",
                {"uid": user_id.bytes},
            )
            row = cur.fetchone()
            if row and verify_totp_code(str(row[0]), code):
                return True, False
            ch = hash_sha256(code.strip().upper())
            cur.execute(
                "UPDATE RIP_OWNER.admin_recovery_codes SET used_at = SYSTIMESTAMP "
                "WHERE user_id = :uid AND code_hash = :ch AND used_at IS NULL",
                {"uid": user_id.bytes, "ch": ch},
            )
            if cur.rowcount and cur.rowcount > 0:
                conn.commit()
                return True, True
            return False, False
