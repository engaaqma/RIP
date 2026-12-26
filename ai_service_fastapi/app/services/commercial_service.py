"""Commercial subscription status, plan limits, receipt PDF/QR, and summary (COM-01..14)."""

from __future__ import annotations

import base64
import html
import io
import secrets
from datetime import date, timedelta
from decimal import Decimal

import qrcode

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.schemas.commercial import (
    EffectiveSubStatus,
    StoredSubStatus,
)


def derive_effective_subscription_status(
    *,
    stored_status: StoredSubStatus,
    end_date: date,
    grace_days: int = 0,
    today: date | None = None,
) -> EffectiveSubStatus:
    """Derive `expired` dynamically without storing it (COM-01, DEF-15)."""
    if stored_status == "suspended":
        return "suspended"
    if stored_status == "cancelled":
        return "cancelled"
    ref_today = today or date.today()
    if stored_status in {"trial", "active"} and ref_today > (
        end_date + timedelta(days=max(0, grace_days))
    ):
        return "expired"
    return stored_status


def check_plan_limit(
    *,
    limit_name_ar: str,
    limit_name_en: str,
    current_value: int,
    max_allowed: int,
) -> None:
    """Enforce backend subscription plan quotas (COM-06)."""
    if current_value >= max_allowed:
        raise AppError(
            status_code=403,
            code="PLAN_LIMIT_EXCEEDED",
            message_ar=f"تم بلوغ الحد الأقصى لـ {limit_name_ar} في خطتك الحالية ({max_allowed}).",
            message_en=f"Plan limit exceeded for {limit_name_en} (max {max_allowed}).",
            details={"current": current_value, "max_allowed": max_allowed},
        )


def format_receipt_number(year: int, sequence: int) -> str:
    """Format sequential yearly receipt label RIP-YYYY-NNNNNN (COM-11, ARC-23 exception)."""
    return f"RIP-{year:04d}-{sequence:06d}"


def generate_verify_token() -> str:
    """Generate >=128-bit cryptographic URL-safe verification token (COM-11)."""
    return secrets.token_urlsafe(24)


def make_qr_png_base64(payload: str) -> str:
    img = qrcode.make(payload)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def render_receipt_pdf(
    *,
    receipt_number: str,
    restaurant_name: str,
    plan_name: str,
    amount: Decimal,
    currency: str,
    payment_method: str,
    payment_reference: str,
    period_start: date,
    period_end: date,
    verify_url: str,
    status: str = "valid",
) -> bytes:
    """Render Arabic/English subscription receipt PDF with embedded QR via WeasyPrint (COM-10)."""
    from weasyprint import HTML

    qr_b64 = make_qr_png_base64(verify_url)
    esc_rest = html.escape(restaurant_name)
    esc_plan = html.escape(plan_name)
    esc_ref = html.escape(payment_reference)
    esc_method = html.escape(payment_method)
    status_label = "سند صالح" if status == "valid" else "سند ملغى (VOIDED)"

    html_doc = f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8" />
<style>
  body {{ font-family: "DejaVu Sans", sans-serif; color: #18231e; padding: 28px; }}
  .box {{ border: 2px solid #1f4e3d; border-radius: 10px; padding: 20px; }}
  h1 {{ color: #1f4e3d; margin-top: 0; font-size: 20px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 14px; }}
  td {{ padding: 8px; border-bottom: 1px solid #dce3de; font-size: 13px; }}
  .qr {{ margin-top: 18px; text-align: left; }}
</style>
</head>
<body>
  <div class="box">
    <h1>سند قبض اشتراك — منصة ذكاء المطاعم (RIP)</h1>
    <p><strong>رقم السند:</strong> {html.escape(receipt_number)} |
       <strong>الحالة:</strong> {status_label}</p>
    <table>
      <tr><td><strong>المطعم</strong></td><td>{esc_rest}</td></tr>
      <tr><td><strong>الخطة</strong></td><td>{esc_plan}</td></tr>
      <tr><td><strong>المبلغ</strong></td><td>{amount} {html.escape(currency)}</td></tr>
      <tr><td><strong>طريقة الدفع / المرجع</strong></td><td>{esc_method} — {esc_ref}</td></tr>
      <tr><td><strong>فترة الاشتراك</strong></td>
          <td>{period_start.isoformat()} إلى {period_end.isoformat()}</td></tr>
    </table>
    <div class="qr">
      <img src="data:image/png;base64,{qr_b64}" width="110" height="110" alt="QR" />
    </div>
  </div>
</body>
</html>"""
    return bytes(HTML(string=html_doc).write_pdf())
