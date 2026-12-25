"""Sales ETL normalization, date disambiguation, Decimal money, FX gating, and cleaning."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_service_fastapi.app.core.business_time import compute_business_date
from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.schemas.canonical_schema import (
    CanonicalSalesRow,
    CurrencyCode,
    DataQualityIssueRecord,
    DateOrderHint,
    FeatureGatingItem,
    sanitize_extra_data,
)
from ai_service_fastapi.app.services.upload_security import sanitize_formula_cell

_ARABIC_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")
_TATWEEL = "\u0640"
_NON_WORD_RE = re.compile(r"[^\w\u0600-\u06ff\s]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

_DIGIT_TRANS = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬٫",
    "01234567890123456789,.",
)

_CURRENCY_CLEAN_RE = re.compile(
    r"(?:YER|SAR|USD|ر\.ي\.?|ر\.س\.?|ريال يمني|ريال سعودي|ريال|دولار|\$|٬)",
    re.IGNORECASE,
)

_SLASH_DATE_RE = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})(?:\s+.*)?$")
_ISO_DATE_RE = re.compile(r"^(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})(?:[T\s]+(.*))?$")
_TIME_RE = re.compile(
    r"^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM|ص|م)?$",
    re.IGNORECASE,
)

_EXCEL_EPOCH = date(1899, 12, 30)
_VALID_CURRENCIES = frozenset({"YER", "SAR", "USD"})


def normalize_digits(text: str) -> str:
    """Convert Arabic-Indic and Persian digits/separators to Western ASCII forms (ETL-03)."""
    return text.translate(_DIGIT_TRANS)


def normalize_arabic_text(text: str) -> str:
    """Normalize Arabic & Latin text for matching and product deduplication (ETL-03, ETL-13)."""
    cleaned = normalize_digits(text)
    cleaned = _ARABIC_DIACRITICS_RE.sub("", cleaned)
    cleaned = cleaned.replace(_TATWEEL, "")
    cleaned = (
        cleaned.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ٱ", "ا")
        .replace("ؤ", "و")
        .replace("ئ", "ي")
        .replace("ى", "ي")
        .replace("ة", "ه")
    )
    cleaned = cleaned.lower()
    cleaned = _NON_WORD_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("_", " ")
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def parse_decimal_number(raw: Any) -> Decimal:
    """Parse numeric cell into exact Decimal without float arithmetic (ARC-20, ETL-03)."""
    if raw is None or isinstance(raw, bool):
        raise ValueError("Missing numeric value")
    if isinstance(raw, Decimal):
        dec = raw
    elif isinstance(raw, int):
        dec = Decimal(raw)
    elif isinstance(raw, float):
        # openpyxl yields float for Excel numeric cells; convert via repr-safe str first
        dec = Decimal(str(raw))
    else:
        text = normalize_digits(str(raw)).strip()
        text = _CURRENCY_CLEAN_RE.sub("", text).replace(" ", "")
        if not text:
            raise ValueError("Empty numeric string")
        # Handle European comma-decimal if single comma and no dot (e.g. "12,50")
        if "," in text and "." not in text:
            parts = text.split(",")
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                text = f"{parts[0]}.{parts[1]}"
            else:
                text = text.replace(",", "")
        else:
            text = text.replace(",", "")
        try:
            dec = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid numeric value: {raw!r}") from exc
    if not dec.is_finite():
        raise ValueError("Numeric value must be finite")
    return dec


def detect_date_ambiguity(values: Sequence[Any]) -> DateOrderHint | Literal["AMBIGUOUS"] | None:
    """Analyze dd/mm vs mm/dd statistically without guessing (ETL-04)."""
    has_first_gt_12 = False
    has_second_gt_12 = False
    has_ambiguous_pair = False

    for raw in values:
        if raw is None or isinstance(raw, (date, datetime, int, float)):
            continue
        text = normalize_digits(str(raw)).strip()
        if not text:
            continue
        if _ISO_DATE_RE.match(text):
            continue
        m = _SLASH_DATE_RE.match(text)
        if not m:
            continue
        p1, p2 = int(m.group(1)), int(m.group(2))
        if p1 > 12 and p2 <= 12:
            has_first_gt_12 = True
        elif p2 > 12 and p1 <= 12:
            has_second_gt_12 = True
        elif 1 <= p1 <= 12 and 1 <= p2 <= 12 and p1 != p2:
            has_ambiguous_pair = True

    if has_first_gt_12 and not has_second_gt_12:
        return "DMY"
    if has_second_gt_12 and not has_first_gt_12:
        return "MDY"
    if has_first_gt_12 and has_second_gt_12:
        return "AMBIGUOUS"
    if has_ambiguous_pair:
        return "AMBIGUOUS"
    return None


def parse_time_value(raw: Any) -> time | None:
    """Parse clock time from text, time/datetime objects, or Excel day fraction."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, datetime):
        return raw.timetz().replace(tzinfo=None)
    if isinstance(raw, time):
        return raw.replace(tzinfo=None)
    if isinstance(raw, (int, float, Decimal)):
        frac = Decimal(str(raw)) % Decimal(1)
        total_seconds = int(frac * Decimal(86400))
        hours = (total_seconds // 3600) % 24
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        return time(hours, minutes, seconds)

    text = normalize_digits(str(raw)).strip()
    if not text:
        return None
    m = _TIME_RE.match(text)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2))
    second = int(m.group(3) or 0)
    meridiem = (m.group(4) or "").upper()
    if meridiem in ("PM", "م") and hour < 12:
        hour += 12
    elif meridiem in ("AM", "ص") and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    return time(hour, minute, second)


def parse_date_value(
    raw: Any,
    *,
    date_order: DateOrderHint | None = None,
) -> tuple[date | None, time | None, str | None]:
    """Parse date (+ optional embedded time), Excel serial, or return error code (ETL-04)."""
    if raw is None or isinstance(raw, bool):
        return None, None, "MISSING_DATE"
    if isinstance(raw, datetime):
        return raw.date(), raw.time().replace(tzinfo=None), None
    if isinstance(raw, date):
        return raw, None, None
    if isinstance(raw, (int, float, Decimal)):
        serial = Decimal(str(raw))
        days = int(serial)
        if not (1 <= days <= 100_000):
            return None, None, "INVALID_DATE"
        parsed_date = _EXCEL_EPOCH + timedelta(days=days)
        frac = serial - Decimal(days)
        embedded_time = parse_time_value(frac) if frac > 0 else None
        return parsed_date, embedded_time, None

    text = normalize_digits(str(raw)).strip()
    if not text:
        return None, None, "MISSING_DATE"

    # Excel serial encoded as numeric string
    if re.fullmatch(r"\d{4,6}(?:\.\d+)?", text):
        return parse_date_value(Decimal(text), date_order=date_order)

    iso_m = _ISO_DATE_RE.match(text)
    if iso_m:
        try:
            d = date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
            t = parse_time_value(iso_m.group(4)) if iso_m.group(4) else None
            return d, t, None
        except ValueError:
            return None, None, "INVALID_DATE"

    slash_m = _SLASH_DATE_RE.match(text)
    if slash_m:
        p1, p2, year = int(slash_m.group(1)), int(slash_m.group(2)), int(slash_m.group(3))
        if p1 > 12 and p2 <= 12:
            day, month = p1, p2
        elif p2 > 12 and p1 <= 12:
            month, day = p1, p2
        elif p1 == p2 and 1 <= p1 <= 12:
            day, month = p1, p2
        elif date_order == "DMY":
            day, month = p1, p2
        elif date_order == "MDY":
            month, day = p1, p2
        else:
            return None, None, "AMBIGUOUS_DATE"
        try:
            return date(year, month, day), None, None
        except ValueError:
            return None, None, "INVALID_DATE"

    return None, None, "INVALID_DATE"


def compute_deterministic_order_hash(
    *,
    restaurant_id: UUID,
    branch: str | None,
    business_date: date,
    order_time: time | None,
    row_signature: str,
    occurrence_index: int,
) -> str:
    """Deterministic SHA-256 order identity hash for deduplication (ETL-10)."""
    payload = "|".join(
        [
            restaurant_id.hex,
            normalize_arabic_text(branch or ""),
            business_date.isoformat(),
            order_time.strftime("%H:%M:%S") if order_time else "",
            normalize_arabic_text(row_signature),
            str(occurrence_index),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def evaluate_feature_gating(
    *,
    mapped_fields: set[str],
    has_cost_values: bool = True,
    has_time_values: bool = True,
    has_stock_values: bool = True,
) -> list[FeatureGatingItem]:
    """Compute graceful feature gating descriptors per ETL-16."""
    cost_ok = "cost" in mapped_fields and has_cost_values
    time_ok = "order_time" in mapped_fields and has_time_values
    stock_ok = "stock_qty" in mapped_fields and has_stock_values

    return [
        FeatureGatingItem(
            feature="net_profit",
            available=cost_ok,
            reason_code=None if cost_ok else "FEATURE_UNAVAILABLE",
            message_ar=(
                None
                if cost_ok
                else "أضف عمود التكلفة لتفعيل حساب صافي الربح؛ سيتم عرض الإيرادات فقط."
            ),
            message_en=(
                None
                if cost_ok
                else "Add the cost column to enable net profit; showing revenue only."
            ),
        ),
        FeatureGatingItem(
            feature="hourly_offers",
            available=time_ok,
            reason_code=None if time_ok else "FEATURE_UNAVAILABLE",
            message_ar=(
                None
                if time_ok
                else "أضف عمود وقت الطلب لتفعيل عروض ساعات الركود؛ سيتم التوجيه حسب أيام الهدوء."
            ),
            message_en=(
                None
                if time_ok
                else (
                    "Add order_time to enable hourly happy-hour offers; "
                    "falling back to quiet days."
                )
            ),
        ),
        FeatureGatingItem(
            feature="stock_clearance_offers",
            available=stock_ok,
            reason_code=None if stock_ok else "FEATURE_UNAVAILABLE",
            message_ar=(None if stock_ok else "أضف عمود كمية المخزون لتفعيل عروض تصريف المخزون."),
            message_en=(
                None if stock_ok else "Add stock_qty to enable inventory clearance offers."
            ),
        ),
    ]


@dataclass
class CleaningResult:
    """Output of pure Sales ETL cleaning pass (no database side effects — COD-08)."""

    valid_rows: list[CanonicalSalesRow] = field(default_factory=list)
    issues: list[DataQualityIssueRecord] = field(default_factory=list)
    feature_gating: list[FeatureGatingItem] = field(default_factory=list)
    needs_date_clarification: bool = False
    detected_date_order: DateOrderHint | None = None
    total_rows: int = 0
    inserted_ready_rows: int = 0
    skipped_duplicate_rows: int = 0
    rejected_rows: int = 0
    blocked_fx_rows: int = 0


def _resolve_currency(raw: Any, fallback: str) -> str:
    if raw is None or not str(raw).strip():
        return fallback.upper()
    candidate = str(raw).strip().upper()
    if "USD" in candidate or "$" in candidate or "دولار" in candidate:
        return "USD"
    if "SAR" in candidate or "سعودي" in candidate or "ر.س" in candidate:
        return "SAR"
    if "YER" in candidate or "يمني" in candidate or "ر.ي" in candidate:
        return "YER"
    return candidate


def _get_mapped_value(
    row: Sequence[Any],
    col_index_by_field: dict[str, int],
    field_name: str,
) -> Any:
    idx = col_index_by_field.get(field_name)
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def clean_sales_rows(
    *,
    restaurant_id: UUID,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    column_mapping: Mapping[str, str],
    timezone_name: str = "Asia/Aden",
    business_day_cutoff_hour: int = 4,
    base_currency: CurrencyCode = "YER",
    file_currency: CurrencyCode | None = None,
    exchange_rates: Mapping[tuple[str, date], Decimal] | None = None,
    date_order_hint: DateOrderHint | None = None,
    extra_data_max_bytes: int = 8192,
    chunk_index: int = 0,
    start_row_number: int = 1,
    seen_hashes: set[str] | None = None,
) -> CleaningResult:
    """Clean, normalize, deduplicate, and FX-gate sales rows purely in memory (COD-08)."""
    result = CleaningResult(total_rows=len(rows))
    rates = exchange_rates or {}
    dedup_seen = seen_hashes if seen_hashes is not None else set()

    header_index = {h: i for i, h in enumerate(headers)}
    col_index_by_field: dict[str, int] = {}
    mapped_source_indices: set[int] = set()
    for src_col, canonical in column_mapping.items():
        if src_col in header_index and canonical not in col_index_by_field:
            idx = header_index[src_col]
            col_index_by_field[canonical] = idx
            mapped_source_indices.add(idx)

    mapped_fields = set(col_index_by_field.keys())

    # Validate required canonical fields before processing rows
    missing_req = [f for f in ("date", "item_name", "quantity") if f not in mapped_fields]
    has_price_or_total = "unit_price" in mapped_fields or "total_sales" in mapped_fields
    if missing_req or not has_price_or_total:
        missing_all = list(missing_req)
        if not has_price_or_total:
            missing_all.append("unit_price|total_sales")
        result.issues.append(
            DataQualityIssueRecord(
                row_number=0,
                issue_code="MISSING_REQUIRED_MAPPING",
                severity="blocking",
                message_ar=(
                    f"بعض الأعمدة الأساسية غير مربوطة: {', '.join(missing_all)}. "
                    "اربطها قبل المتابعة."
                ),
                message_en=f"Required columns are unmapped: {', '.join(missing_all)}.",
            )
        )
        result.feature_gating = evaluate_feature_gating(mapped_fields=mapped_fields)
        return result

    # Detect dd/mm vs mm/dd ambiguity across date column (ETL-04)
    date_values = [_get_mapped_value(r, col_index_by_field, "date") for r in rows]
    detected_order = detect_date_ambiguity(date_values)
    effective_order: DateOrderHint | None = date_order_hint
    if effective_order is None:
        if detected_order == "AMBIGUOUS":
            result.needs_date_clarification = True
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=0,
                    column_name="date",
                    issue_code="AMBIGUOUS_DATE",
                    severity="blocking",
                    message_ar=(
                        "تنسيق التاريخ غامض (مثل 03/04 هل يعني 3 أبريل أم 4 مارس؟). "
                        "حدد ترتيب اليوم/الشهر ثم أعد المتابعة."
                    ),
                    message_en=(
                        "Date format is ambiguous (dd/mm vs mm/dd). "
                        "Confirm date order before continuing."
                    ),
                )
            )
            result.feature_gating = evaluate_feature_gating(mapped_fields=mapped_fields)
            return result
        effective_order = detected_order
    result.detected_date_order = effective_order

    local_tz = ZoneInfo(timezone_name)
    default_currency = (file_currency or base_currency).upper()
    row_occurrences: dict[str, int] = {}
    has_cost_val = False
    has_time_val = False
    has_stock_val = False

    for offset, row in enumerate(rows):
        row_num = start_row_number + offset
        reprocess_ref = f"chunk:{chunk_index}:row:{row_num}"
        if not any(cell is not None and str(cell).strip() != "" for cell in row):
            continue

        # 1. Date & time parsing + UTC / local business date (ARC-21, ETL-12)
        raw_date = _get_mapped_value(row, col_index_by_field, "date")
        parsed_date, embedded_time, date_err = parse_date_value(
            raw_date, date_order=effective_order
        )
        if date_err or parsed_date is None:
            result.rejected_rows += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    column_name="date",
                    issue_code=date_err or "INVALID_DATE",
                    severity="error",
                    message_ar=f"تاريخ غير صالح في الصف {row_num}. صحّح التاريخ وأعد الرفع.",
                    message_en=f"Invalid date at row {row_num}. Fix the date and re-upload.",
                    reprocess_ref=reprocess_ref,
                )
            )
            continue

        raw_time = _get_mapped_value(row, col_index_by_field, "order_time")
        parsed_time = parse_time_value(raw_time) or embedded_time
        if parsed_time is not None:
            has_time_val = True
        effective_time = parsed_time or time(12, 0, 0)
        sold_at_local = datetime.combine(parsed_date, effective_time, tzinfo=local_tz)
        sold_at_utc = sold_at_local.astimezone(UTC)
        business_date = compute_business_date(sold_at_utc, timezone_name, business_day_cutoff_hour)

        # 2. Item name & formula injection neutralization (ETL-13, ETL-14)
        raw_item = _get_mapped_value(row, col_index_by_field, "item_name")
        item_name = str(raw_item).strip() if raw_item is not None else ""
        if not item_name:
            result.rejected_rows += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    column_name="item_name",
                    issue_code="MISSING_ITEM_NAME",
                    severity="error",
                    message_ar=f"اسم الصنف مفقود في الصف {row_num}. أكمل الاسم ثم أعد المحاولة.",
                    message_en=f"Missing item_name at row {row_num}.",
                    reprocess_ref=reprocess_ref,
                )
            )
            continue
        safe_item = str(sanitize_formula_cell(item_name))
        if safe_item != item_name:
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    column_name="item_name",
                    issue_code="FORMULA_SANITIZED",
                    severity="warning",
                    message_ar=f"تم تعقيم صيغة محتملة في اسم الصنف بالصف {row_num} للحماية.",
                    message_en=f"Potential formula neutralized in item_name at row {row_num}.",
                )
            )

        # 3. Quantity & money parsing with strict Decimal HALF_UP (ARC-20)
        try:
            qty = parse_decimal_number(_get_mapped_value(row, col_index_by_field, "quantity"))
            if qty <= 0:
                raise ValueError("Quantity must be > 0")
        except ValueError:
            result.rejected_rows += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    column_name="quantity",
                    issue_code="INVALID_QUANTITY",
                    severity="error",
                    message_ar=f"الكمية غير صالحة أو ≤ 0 في الصف {row_num}.",
                    message_en=f"Invalid or non-positive quantity at row {row_num}.",
                    reprocess_ref=reprocess_ref,
                )
            )
            continue

        raw_unit = _get_mapped_value(row, col_index_by_field, "unit_price")
        raw_total = _get_mapped_value(row, col_index_by_field, "total_sales")
        try:
            unit_price = (
                to_money(parse_decimal_number(raw_unit))
                if raw_unit is not None and str(raw_unit).strip() != ""
                else None
            )
            total_sales = (
                to_money(parse_decimal_number(raw_total))
                if raw_total is not None and str(raw_total).strip() != ""
                else None
            )
            if unit_price is None and total_sales is None:
                raise ValueError("Both unit_price and total_sales missing")
            if unit_price is None and total_sales is not None:
                unit_price = to_money(total_sales / qty)
            elif total_sales is None and unit_price is not None:
                total_sales = to_money(unit_price * qty)
            assert unit_price is not None and total_sales is not None
        except ValueError:
            result.rejected_rows += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    column_name="unit_price",
                    issue_code="INVALID_MONEY",
                    severity="error",
                    message_ar=f"السعر أو الإجمالي غير صالح في الصف {row_num}.",
                    message_en=f"Invalid unit_price or total_sales at row {row_num}.",
                    reprocess_ref=reprocess_ref,
                )
            )
            continue

        # 4. Optional fields
        cost: Decimal | None = None
        raw_cost = _get_mapped_value(row, col_index_by_field, "cost")
        if raw_cost is not None and str(raw_cost).strip() != "":
            try:
                cost = to_money(parse_decimal_number(raw_cost))
                has_cost_val = True
            except ValueError:
                result.issues.append(
                    DataQualityIssueRecord(
                        row_number=row_num,
                        column_name="cost",
                        issue_code="INVALID_COST",
                        severity="warning",
                        message_ar=f"قيمة التكلفة غير صالحة في الصف {row_num} وتم تجاهلها.",
                        message_en=f"Invalid cost ignored at row {row_num}.",
                    )
                )

        stock_qty: Decimal | None = None
        raw_stock = _get_mapped_value(row, col_index_by_field, "stock_qty")
        if raw_stock is not None and str(raw_stock).strip() != "":
            try:
                stock_qty = parse_decimal_number(raw_stock)
                has_stock_val = True
            except ValueError:
                result.issues.append(
                    DataQualityIssueRecord(
                        row_number=row_num,
                        column_name="stock_qty",
                        issue_code="INVALID_STOCK",
                        severity="warning",
                        message_ar=f"قيمة المخزون غير صالحة في الصف {row_num} وتم تجاهلها.",
                        message_en=f"Invalid stock_qty ignored at row {row_num}.",
                    )
                )

        raw_cat = _get_mapped_value(row, col_index_by_field, "category")
        raw_branch = _get_mapped_value(row, col_index_by_field, "branch")
        raw_staff = _get_mapped_value(row, col_index_by_field, "staff_name")
        category = str(sanitize_formula_cell(str(raw_cat).strip())) if raw_cat else None
        branch_name = str(sanitize_formula_cell(str(raw_branch).strip())) if raw_branch else None
        staff_name = str(sanitize_formula_cell(str(raw_staff).strip())) if raw_staff else None

        # 5. Extra data + PII scrubbing (DB-09)
        raw_extra: dict[str, Any] = {}
        for idx, h in enumerate(headers):
            if idx not in mapped_source_indices and idx < len(row):
                raw_extra[h] = row[idx]
        extra_data, dropped_keys = sanitize_extra_data(raw_extra, max_bytes=extra_data_max_bytes)
        if dropped_keys:
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    issue_code="PII_DROPPED",
                    severity="warning",
                    message_ar=(
                        f"تم حذف حقول حساسة أو متجاوزة للحجم من extra_data بالصف {row_num}: "
                        f"{', '.join(dropped_keys)}."
                    ),
                    message_en=(
                        f"Sensitive or oversized extra_data fields dropped at row {row_num}: "
                        f"{', '.join(dropped_keys)}."
                    ),
                )
            )

        # 6. Currency & FX rate validation — NEVER guess missing rate (ARC-22, ETL-11)
        row_cur_str = _resolve_currency(raw_extra.get("currency"), default_currency)
        if row_cur_str not in _VALID_CURRENCIES:
            result.rejected_rows += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    column_name="currency",
                    issue_code="UNSUPPORTED_CURRENCY",
                    severity="error",
                    message_ar=f"العملة '{row_cur_str}' غير مدعومة في الصف {row_num}.",
                    message_en=f"Unsupported currency '{row_cur_str}' at row {row_num}.",
                    reprocess_ref=reprocess_ref,
                )
            )
            continue
        row_currency: CurrencyCode = row_cur_str  # type: ignore[assignment]

        if row_currency == base_currency:
            fx_rate = Decimal("1")
        else:
            found_rate = rates.get((row_currency, business_date))
            if found_rate is None or found_rate <= 0:
                result.blocked_fx_rows += 1
                result.issues.append(
                    DataQualityIssueRecord(
                        row_number=row_num,
                        column_name="currency",
                        issue_code="MISSING_FX_RATE",
                        severity="blocking",
                        message_ar=(
                            f"سعر صرف {row_currency} إلى {base_currency} مفقود لتاريخ "
                            f"{business_date.isoformat()} (الصف {row_num}). "
                            "أدخل سعر الصرف ثم اختر إعادة معالجة المحجوز."
                        ),
                        message_en=(
                            f"Missing FX rate for {row_currency}->{base_currency} on "
                            f"{business_date.isoformat()} (row {row_num}). "
                            "Add the rate and reprocess held rows."
                        ),
                        missing_currency=row_currency,
                        effective_date=business_date,
                        reprocess_ref=reprocess_ref,
                    )
                )
                continue
            fx_rate = found_rate

        # 7. Deterministic deduplication hash (ETL-10)
        row_sig = f"{safe_item}|{qty}|{unit_price}|{total_sales}|{row_currency}"
        occ_key = f"{business_date}|{parsed_time}|{branch_name or ''}|{row_sig}"
        occ_idx = row_occurrences.get(occ_key, 0)
        row_occurrences[occ_key] = occ_idx + 1
        det_hash = compute_deterministic_order_hash(
            restaurant_id=restaurant_id,
            branch=branch_name,
            business_date=business_date,
            order_time=parsed_time,
            row_signature=row_sig,
            occurrence_index=occ_idx,
        )
        if det_hash in dedup_seen:
            result.skipped_duplicate_rows += 1
            result.issues.append(
                DataQualityIssueRecord(
                    row_number=row_num,
                    issue_code="DUPLICATE_ROW",
                    severity="info",
                    message_ar=f"تم تخطي صف مكرر في الصف {row_num}.",
                    message_en=f"Skipped duplicate row at line {row_num}.",
                )
            )
            continue
        dedup_seen.add(det_hash)

        base_unit = to_money(unit_price * fx_rate)
        base_total = to_money(total_sales * fx_rate)
        base_cost = to_money(cost * fx_rate) if cost is not None else None

        result.valid_rows.append(
            CanonicalSalesRow(
                row_number=row_num,
                deterministic_hash=det_hash,
                business_date=business_date,
                sold_at=sold_at_utc,
                item_name=safe_item,
                normalized_item_name=normalize_arabic_text(safe_item),
                category=category,
                quantity=qty,
                unit_price=unit_price,
                total_sales=total_sales,
                cost=cost,
                stock_qty=stock_qty,
                original_currency=row_currency,
                exchange_rate=fx_rate,
                base_unit_price=base_unit,
                base_total_sales=base_total,
                base_cost=base_cost,
                branch_name=branch_name,
                staff_name=staff_name,
                extra_data=extra_data,
            )
        )
        result.inserted_ready_rows += 1

    result.feature_gating = evaluate_feature_gating(
        mapped_fields=mapped_fields,
        has_cost_values=has_cost_val,
        has_time_values=has_time_val,
        has_stock_values=has_stock_val,
    )
    return result
