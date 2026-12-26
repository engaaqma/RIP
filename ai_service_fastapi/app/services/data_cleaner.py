"""Pandas & NumPy cleaning, date disambiguation, Decimal money, FX hold, and dedup engine.

Rules: ARC-20, ARC-21, ARC-22, DB-09, ETL-03, ETL-04, ETL-08..14, ETL-16.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ai_service_fastapi.app.core.business_time import compute_business_date
from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.schemas.canonical_schema import (
    SALES_ALL_FIELDS,
    sanitize_extra_data,
)
from ai_service_fastapi.app.schemas.etl import DateOrderPref, PreviewRowPair
from ai_service_fastapi.app.services.column_mapper import (
    normalize_digits,
    normalize_product_name,
)
from ai_service_fastapi.app.services.upload_security import sanitize_formula_injection

_EXCEL_EPOCH = datetime(1899, 12, 30, tzinfo=UTC)
_SLASH_DATE_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})(?:\s+.*)?$")
_ISO_DATE_RE = re.compile(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:[T\s](.*))?$")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm]|[صم])?$")
_VALID_CURRENCIES = frozenset({"YER", "SAR", "USD"})


@dataclass(frozen=True)
class DateDisambiguationResult:
    resolved_order: DateOrderPref
    ambiguous: bool
    question: str | None = None


@dataclass(frozen=True)
class CleanSalesRow:
    row_number: int
    business_date: date
    sold_at: datetime
    item_name: str
    normalized_item_name: str
    category: str | None
    quantity: Decimal
    unit_price: Decimal
    total_sales: Decimal
    cost: Decimal | None
    original_currency: str
    exchange_rate: Decimal
    base_unit_price: Decimal
    base_total_sales: Decimal
    base_cost: Decimal | None
    branch_name: str | None
    staff_name: str | None
    order_ref: str | None
    stock_qty: Decimal | None
    deterministic_hash: str
    extra_data_json: str | None


@dataclass(frozen=True)
class DataQualityIssueRecord:
    row_number: int
    issue_code: str
    severity: str  # "warning" | "blocking"
    message_ar: str
    message_en: str
    raw_row: dict[str, Any]


@dataclass
class ChunkCleanResult:
    accepted: list[CleanSalesRow] = field(default_factory=list)
    issues: list[DataQualityIssueRecord] = field(default_factory=list)
    duplicate_count: int = 0
    held_fx_count: int = 0
    rejected_count: int = 0


def analyze_date_order(
    raw_values: list[Any],
    preference: DateOrderPref = "AUTO",
) -> DateDisambiguationResult:
    """Statistically resolve dd/mm vs mm/dd or ask user when all samples <= 12 (ETL-04)."""
    if preference in {"DMY", "MDY"}:
        return DateDisambiguationResult(resolved_order=preference, ambiguous=False)

    saw_first_gt_12 = False
    saw_second_gt_12 = False
    ambiguous_example: str | None = None

    for val in raw_values[:200]:
        if val is None or isinstance(val, datetime | date | int | float):
            continue
        s = normalize_digits(str(val).strip())
        m = _SLASH_DATE_RE.match(s)
        if not m:
            continue
        first, second, _ = int(m.group(1)), int(m.group(2)), m.group(3)
        if first > 12:
            saw_first_gt_12 = True
        elif second > 12:
            saw_second_gt_12 = True
        elif first != second and ambiguous_example is None:
            ambiguous_example = f"{first:02d}/{second:02d}"

    if saw_first_gt_12 and not saw_second_gt_12:
        return DateDisambiguationResult(resolved_order="DMY", ambiguous=False)
    if saw_second_gt_12 and not saw_first_gt_12:
        return DateDisambiguationResult(resolved_order="MDY", ambiguous=False)
    if ambiguous_example is not None:
        return DateDisambiguationResult(
            resolved_order="AUTO",
            ambiguous=True,
            question=(
                f"هل {ambiguous_example} تعني اليوم/الشهر (DMY) أم الشهر/اليوم (MDY)؟ | "
                f"Does {ambiguous_example} mean Day/Month (DMY) or Month/Day (MDY)?"
            ),
        )
    return DateDisambiguationResult(resolved_order="DMY", ambiguous=False)


def parse_date_value(raw: Any, order: DateOrderPref = "DMY") -> tuple[date, time | None]:
    """Parse ISO, Excel serial, or DMY/MDY strings including Arabic digits (ETL-03, ETL-04)."""
    if isinstance(raw, datetime):
        return raw.date(), raw.time()
    if isinstance(raw, date):
        return raw, None
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        if np.isnan(float(raw)):
            raise ValueError("Empty Excel serial date")
        dt = _EXCEL_EPOCH + timedelta(days=float(raw))
        return dt.date(), dt.time() if abs(float(raw) % 1) > 1e-6 else None

    s = normalize_digits(str(raw or "").strip())
    if not s:
        raise ValueError("Empty date")

    # Numeric Excel serial as string
    if re.match(r"^\d{5}(?:\.\d+)?$", s):
        serial = float(s)
        dt = _EXCEL_EPOCH + timedelta(days=serial)
        return dt.date(), dt.time() if abs(serial % 1) > 1e-6 else None

    m_iso = _ISO_DATE_RE.match(s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        parsed_time = parse_time_value(m_iso.group(4)) if m_iso.group(4) else None
        return date(y, mo, d), parsed_time

    m_slash = _SLASH_DATE_RE.match(s)
    if m_slash:
        a, b, yr_str = int(m_slash.group(1)), int(m_slash.group(2)), m_slash.group(3)
        yr = int(yr_str) + 2000 if len(yr_str) == 2 else int(yr_str)
        if order == "MDY":
            mo, d = a, b
        elif order == "DMY":
            d, mo = a, b
        else:
            # AUTO fallback: infer when unambiguous, else reject as ambiguous
            if a > 12:
                d, mo = a, b
            elif b > 12:
                mo, d = a, b
            elif a == b:
                d, mo = a, b
            else:
                raise ValueError(f"AMBIGUOUS_DATE:{s}")
        return date(yr, mo, d), None

    raise ValueError(f"Unrecognized date format: {s!r}")


def parse_time_value(raw: Any) -> time | None:
    if raw is None or (isinstance(raw, float) and np.isnan(raw)):
        return None
    if isinstance(raw, time):
        return raw
    if isinstance(raw, datetime):
        return raw.time()
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        frac = float(raw) % 1.0
        total_seconds = int(round(frac * 86400)) % 86400
        return time(total_seconds // 3600, (total_seconds % 3600) // 60, total_seconds % 60)
    s = normalize_digits(str(raw).strip())
    if not s:
        return None
    m = _TIME_RE.match(s)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2))
    second = int(m.group(3) or 0)
    meridiem = (m.group(4) or "").lower()
    if meridiem in {"pm", "م"} and hour < 12:
        hour += 12
    elif meridiem in {"am", "ص"} and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    return time(hour, minute, second)


def parse_decimal_string(raw: Any) -> Decimal:
    """Parse numeric values with Arabic-Indic digits and thousands commas without float."""
    if raw is None:
        raise ValueError("Missing numeric value")
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, int) and not isinstance(raw, bool):
        return Decimal(raw)
    if isinstance(raw, float):
        if np.isnan(raw) or np.isinf(raw):
            raise ValueError("Non-finite number")
        return Decimal(str(raw))
    s = normalize_digits(str(raw).strip())
    if not s:
        raise ValueError("Empty numeric value")
    # Remove spaces and currency suffixes
    s = re.sub(r"[^\d.,\-]", "", s)
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            # European 1.234,56
            s = s.replace(".", "").replace(",", ".")
        else:
            # Standard 1,234.56
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) == 3 and len(parts) > 1:
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    try:
        dec = Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric string: {raw!r}") from exc
    if not dec.is_finite():
        raise ValueError("Non-finite Decimal")
    return dec


def compute_deterministic_hash(
    *,
    restaurant_id_hex: str,
    branch_name: str | None,
    order_ref: str | None,
    sold_at_utc: datetime,
    normalized_item: str,
    quantity: Decimal,
    total_sales: Decimal,
    occurrence: int,
) -> str:
    """Generate deterministic dedup key per ETL-10."""
    if order_ref:
        payload = (
            f"REF|{restaurant_id_hex}|{(branch_name or '').strip().lower()}|"
            f"{order_ref.strip()}|{normalized_item}"
        )
    else:
        payload = (
            f"ROW|{restaurant_id_hex}|{(branch_name or '').strip().lower()}|"
            f"{sold_at_utc.isoformat()}|{normalized_item}|{quantity}|{total_sales}|{occurrence}"
        )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def clean_sales_chunk(
    headers: list[str],
    chunk_rows: list[tuple[int, list[Any]]],
    *,
    mapping: dict[str, str | None],
    restaurant_id_hex: str,
    timezone_name: str = "Asia/Aden",
    cutoff_hour: int = 4,
    base_currency: str = "YER",
    date_order: DateOrderPref = "DMY",
    fx_lookup: dict[tuple[str, str, date], Decimal] | None = None,
    existing_hashes: set[str] | None = None,
    extra_data_max_bytes: int = 2048,
) -> ChunkCleanResult:
    """Clean a bounded chunk of sales rows with Pandas/NumPy + Decimal money (ETL-09..14)."""
    result = ChunkCleanResult()
    if not chunk_rows:
        return result

    row_numbers = [rn for rn, _ in chunk_rows]
    raw_records = [dict(zip(headers, vals, strict=False)) for _, vals in chunk_rows]
    # Use Pandas & NumPy for structured vector cleaning / missing-row detection (ETL-09)
    df = pd.DataFrame(raw_records)
    df.replace(to_replace=r"^\s*$", value=np.nan, regex=True, inplace=True)

    reverse_map: dict[str, str] = {}
    extra_cols: list[str] = []
    for src_col in headers:
        target = mapping.get(src_col)
        if target and target in SALES_ALL_FIELDS:
            reverse_map[target] = src_col
        else:
            extra_cols.append(src_col)

    seen_in_chunk = existing_hashes if existing_hashes is not None else set()
    occurrence_counter: dict[str, int] = {}
    tz = ZoneInfo(timezone_name)
    rates = fx_lookup or {}

    for idx, row_series in df.iterrows():
        row_num = row_numbers[int(idx)]
        raw_dict = {
            k: (None if pd.isna(v) else sanitize_formula_injection(str(v)))
            for k, v in row_series.items()
        }

        def _get(field_name: str, _s: pd.Series = row_series) -> Any:
            col = reverse_map.get(field_name)
            if not col or col not in _s:
                return None
            val = _s[col]
            return None if pd.isna(val) else val

        raw_date = _get("date")
        raw_item = _get("item_name")
        raw_qty = _get("quantity")
        if raw_date is None or raw_item is None or raw_qty is None:
            result.rejected_count += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    issue_code="MISSING_REQUIRED_FIELD",
                    severity="warning",
                    message_ar="صف مرفوض لغياب حقل إلزامي (التاريخ أو اسم الصنف أو الكمية).",
                    message_en=(
                        "Row rejected due to missing required field "
                        "(date, item_name, or quantity)."
                    ),
                    raw_row=raw_dict,
                )
            )
            continue

        try:
            parsed_date, embedded_time = parse_date_value(raw_date, order=date_order)
        except ValueError as exc:
            is_ambig = str(exc).startswith("AMBIGUOUS_DATE:")
            result.rejected_count += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    issue_code="AMBIGUOUS_DATE" if is_ambig else "INVALID_DATE",
                    severity="blocking" if is_ambig else "warning",
                    message_ar="صيغة التاريخ غير صالحة أو غامضة (يوم/شهر مقابل شهر/يوم).",
                    message_en="Date value is invalid or ambiguous (DMY vs MDY).",
                    raw_row=raw_dict,
                )
            )
            continue

        parsed_time = parse_time_value(_get("order_time")) or embedded_time or time(12, 0, 0)
        local_dt = datetime.combine(parsed_date, parsed_time, tzinfo=tz)
        sold_at_utc = local_dt.astimezone(UTC)
        business_dt = compute_business_date(sold_at_utc, timezone_name, cutoff_hour)

        try:
            qty = parse_decimal_string(raw_qty).quantize(Decimal("0.0001"))
            if qty <= Decimal("0"):
                raise ValueError("Quantity must be positive")
        except ValueError:
            result.rejected_count += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    issue_code="INVALID_QUANTITY",
                    severity="warning",
                    message_ar="الكمية غير صالحة أو أقل من أو تساوي صفراً.",
                    message_en="Quantity is invalid or non-positive.",
                    raw_row=raw_dict,
                )
            )
            continue

        raw_unit_price = _get("unit_price")
        raw_total = _get("total_sales")
        try:
            if raw_unit_price is not None and raw_total is not None:
                unit_price = to_money(parse_decimal_string(raw_unit_price))
                total_sales = to_money(parse_decimal_string(raw_total))
            elif raw_unit_price is not None:
                unit_price = to_money(parse_decimal_string(raw_unit_price))
                total_sales = to_money(unit_price * qty)
            elif raw_total is not None:
                total_sales = to_money(parse_decimal_string(raw_total))
                unit_price = to_money(total_sales / qty)
            else:
                raise ValueError("Missing price and total")
            if unit_price < Decimal("0") or total_sales < Decimal("0"):
                raise ValueError("Negative price")
        except ValueError:
            result.rejected_count += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    issue_code="INVALID_PRICE_OR_TOTAL",
                    severity="warning",
                    message_ar="سعر الوحدة أو إجمالي المبيعات مفقود أو غير صالح.",
                    message_en="Unit price or total sales is missing or invalid.",
                    raw_row=raw_dict,
                )
            )
            continue

        cost_val: Decimal | None = None
        raw_cost = _get("cost")
        if raw_cost is not None:
            try:
                cost_val = to_money(parse_decimal_string(raw_cost))
                if cost_val < Decimal("0"):
                    raise ValueError("Negative cost")
            except ValueError:
                result.rejected_count += 1
                result.issues.append(
                    DataQualityIssueRecord(
                        row_number=row_num,
                        issue_code="INVALID_COST",
                        severity="warning",
                        message_ar="قيمة التكلفة غير صالحة.",
                        message_en="Cost value is invalid.",
                        raw_row=raw_dict,
                    )
                )
                continue

        stock_val: Decimal | None = None
        raw_stock = _get("stock_qty")
        if raw_stock is not None:
            try:
                stock_val = parse_decimal_string(raw_stock).quantize(Decimal("0.0001"))
            except ValueError:
                stock_val = None

        raw_cur = str(_get("currency") or base_currency).strip().upper()
        if raw_cur not in _VALID_CURRENCIES:
            result.rejected_count += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    issue_code="INVALID_CURRENCY",
                    severity="warning",
                    message_ar=f"العملة '{raw_cur}' غير مدعومة (المدعوم: YER, SAR, USD).",
                    message_en=f"Currency '{raw_cur}' is unsupported (supported: YER, SAR, USD).",
                    raw_row=raw_dict,
                )
            )
            continue

        # Multi-currency FX resolution without guessing (ARC-22, ETL-11)
        if raw_cur == base_currency:
            fx_rate = Decimal("1")
        else:
            looked_up = rates.get((raw_cur, base_currency, business_dt))
            if looked_up is None or looked_up <= Decimal("0"):
                result.held_fx_count += 1
                result.issues.append(
                    DataQualityIssueRecord(
                        row_number=row_num,
                        issue_code="MISSING_FX_RATE",
                        severity="blocking",
                        message_ar=(
                            f"سعر الصرف من {raw_cur} إلى {base_currency} غير متوفر "
                            f"لتاريخ {business_dt}. تم حجز الصف لإعادة المعالجة."
                        ),
                        message_en=(
                            f"Missing FX rate {raw_cur}->{base_currency} on {business_dt}. "
                            "Row held for reprocessing once FX rate is configured."
                        ),
                        raw_row=raw_dict,
                    )
                )
                continue
            fx_rate = looked_up

        item_name = sanitize_formula_injection(str(raw_item).strip())[:200]
        norm_item = normalize_product_name(item_name)
        branch_name = (
            sanitize_formula_injection(str(_get("branch")).strip())[:150]
            if _get("branch") is not None
            else None
        )
        staff_name = (
            sanitize_formula_injection(str(_get("staff_name")).strip())[:150]
            if _get("staff_name") is not None
            else None
        )
        category = (
            sanitize_formula_injection(str(_get("category")).strip())[:120]
            if _get("category") is not None
            else None
        )
        order_ref = str(_get("order_ref")).strip()[:128] if _get("order_ref") is not None else None

        base_sig = f"{branch_name or ''}|{sold_at_utc.isoformat()}|{norm_item}|{qty}|{total_sales}"
        occ = occurrence_counter.get(base_sig, 0) + 1
        occurrence_counter[base_sig] = occ

        det_hash = compute_deterministic_hash(
            restaurant_id_hex=restaurant_id_hex,
            branch_name=branch_name,
            order_ref=order_ref,
            sold_at_utc=sold_at_utc,
            normalized_item=norm_item,
            quantity=qty,
            total_sales=total_sales,
            occurrence=occ,
        )
        if det_hash in seen_in_chunk:
            result.duplicate_count += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    issue_code="DUPLICATE_ROW",
                    severity="warning",
                    message_ar="تم تخطي صف مكرر مطابق لسجل موجود مسبقاً.",
                    message_en="Skipped duplicate row matching an existing record.",
                    raw_row=raw_dict,
                )
            )
            continue
        seen_in_chunk.add(det_hash)

        extra_dict: dict[str, object] = {
            col: raw_dict[col] for col in extra_cols if raw_dict.get(col) is not None
        }
        extra_json = sanitize_extra_data(extra_dict, max_bytes=extra_data_max_bytes)

        base_unit = to_money(unit_price * fx_rate)
        base_total = to_money(total_sales * fx_rate)
        base_cost = to_money(cost_val * fx_rate) if cost_val is not None else None

        result.accepted.append(
            CleanSalesRow(
                row_number=row_num,
                business_date=business_dt,
                sold_at=sold_at_utc,
                item_name=item_name,
                normalized_item_name=norm_item,
                category=category,
                quantity=qty,
                unit_price=unit_price,
                total_sales=total_sales,
                cost=cost_val,
                original_currency=raw_cur,
                exchange_rate=fx_rate,
                base_unit_price=base_unit,
                base_total_sales=base_total,
                base_cost=base_cost,
                branch_name=branch_name,
                staff_name=staff_name,
                order_ref=order_ref,
                stock_qty=stock_val,
                deterministic_hash=det_hash,
                extra_data_json=extra_json,
            )
        )

    return result


def build_preview_rows(
    headers: list[str],
    raw_rows: list[list[Any]],
    *,
    mapping: dict[str, str | None],
    restaurant_id_hex: str,
    timezone_name: str = "Asia/Aden",
    cutoff_hour: int = 4,
    base_currency: str = "YER",
    date_order: DateOrderPref = "DMY",
    fx_lookup: dict[tuple[str, str, date], Decimal] | None = None,
) -> list[PreviewRowPair]:
    """Generate up to 10 before/after preview rows for APEX mapping review (ETL-08)."""
    sample = [(idx + 1, row) for idx, row in enumerate(raw_rows[:10])]
    cleaned = clean_sales_chunk(
        headers,
        sample,
        mapping=mapping,
        restaurant_id_hex=restaurant_id_hex,
        timezone_name=timezone_name,
        cutoff_hour=cutoff_hour,
        base_currency=base_currency,
        date_order=date_order,
        fx_lookup=fx_lookup,
    )
    accepted_by_row = {r.row_number: r for r in cleaned.accepted}
    issues_by_row = {iss.row_number: iss for iss in cleaned.issues}

    previews: list[PreviewRowPair] = []
    for row_num, vals in sample:
        before = {
            h: (
                None
                if idx >= len(vals) or vals[idx] is None
                else sanitize_formula_injection(str(vals[idx]))
            )
            for idx, h in enumerate(headers)
        }
        if row_num in accepted_by_row:
            c = accepted_by_row[row_num]
            after: dict[str, Any] = {
                "business_date": c.business_date.isoformat(),
                "item_name": c.item_name,
                "quantity": str(c.quantity),
                "unit_price": str(c.unit_price),
                "total_sales": str(c.total_sales),
                "cost": str(c.cost) if c.cost is not None else None,
                "currency": c.original_currency,
                "base_total_sales": str(c.base_total_sales),
                "branch": c.branch_name,
            }
        elif row_num in issues_by_row:
            iss = issues_by_row[row_num]
            after = {"issue_code": iss.issue_code, "message": iss.message_ar}
        else:
            after = {}
        previews.append(PreviewRowPair(row_number=row_num, before=before, after=after))
    return previews
