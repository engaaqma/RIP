"""Canonical Sales Schema, extra_data PII scrubbing (DB-09), and ETL contracts."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from ai_service_fastapi.app.services.upload_security import sanitize_formula_cell

REQUIRED_BASE_FIELDS: tuple[str, ...] = ("date", "item_name", "quantity")
PRICE_OR_TOTAL_FIELDS: tuple[str, ...] = ("unit_price", "total_sales")
OPTIONAL_FIELDS: tuple[str, ...] = (
    "cost",
    "category",
    "stock_qty",
    "order_time",
    "branch",
    "staff_name",
)
ALL_CANONICAL_FIELDS: tuple[str, ...] = (
    REQUIRED_BASE_FIELDS + PRICE_OR_TOTAL_FIELDS + OPTIONAL_FIELDS
)

CurrencyCode = Literal["YER", "SAR", "USD"]
IssueSeverity = Literal["info", "warning", "error", "blocking"]
IssueResolution = Literal["open", "reprocessing", "resolved", "ignored"]
MappingStatus = Literal["mapped", "unmapped"]
DateOrderHint = Literal["DMY", "MDY", "ISO"]

ALLOWED_JOB_TRANSITIONS: dict[str, frozenset[str]] = {
    "uploaded": frozenset({"parsing", "failed", "cancelled"}),
    "parsing": frozenset({"awaiting_mapping", "validating", "failed", "cancelled"}),
    "awaiting_mapping": frozenset({"validating", "failed", "cancelled"}),
    "validating": frozenset({"loading", "awaiting_mapping", "failed", "cancelled"}),
    "loading": frozenset({"completed", "failed", "cancelled"}),
    "completed": frozenset(),
    "failed": frozenset({"parsing", "validating"}),
    "cancelled": frozenset(),
}

_SENSITIVE_KEY_TOKENS = (
    "card",
    "pan",
    "cvv",
    "cvc",
    "iban",
    "visa",
    "mastercard",
    "passport",
    "national_id",
    "nationalid",
    "identity",
    "id_number",
    "ssn",
    "بطاقه",
    "بطاقة",
    "هويه",
    "هوية",
    "جواز",
    "ايبان",
    "رقم وطني",
    "رقم_وطني",
)
_CARD_LIKE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_PASSPORT_RE = re.compile(r"^(?:[A-Z]{1,2}\d{6,9}|\d{9,14})$", re.IGNORECASE)
_NATIONAL_ID_RE = re.compile(r"(?<!\d)\d{10,14}(?!\d)")


def _passes_luhn(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _is_sensitive_key(key: str) -> bool:
    lower = key.strip().lower()
    return any(tok in lower for tok in _SENSITIVE_KEY_TOKENS)


def _looks_like_card_or_id(key: str, value: Any) -> bool:
    if _is_sensitive_key(key):
        return True
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    for match in _CARD_LIKE_RE.findall(text):
        digits_only = re.sub(r"\D", "", match)
        if _passes_luhn(digits_only):
            return True
    if _NATIONAL_ID_RE.fullmatch(text):
        return True
    if _PASSPORT_RE.fullmatch(text) and any(ch.isalpha() for ch in text):
        return True
    return False


def sanitize_extra_data(
    raw_extra: dict[str, Any],
    *,
    max_bytes: int = 8192,
) -> tuple[dict[str, Any], list[str]]:
    """Drop payment-card/national-ID/passport values and enforce JSON size cap (DB-09)."""
    cleaned: dict[str, Any] = {}
    dropped_keys: list[str] = []

    for raw_key, raw_val in raw_extra.items():
        key = str(raw_key).strip()
        if not key:
            continue
        if _looks_like_card_or_id(key, raw_val):
            dropped_keys.append(key)
            continue
        safe_val = sanitize_formula_cell(raw_val)
        if isinstance(safe_val, Decimal):
            cleaned[key] = str(safe_val)
        else:
            cleaned[key] = safe_val

    while (
        cleaned
        and len(json.dumps(cleaned, ensure_ascii=False, default=str).encode("utf-8")) > max_bytes
    ):
        last_key = next(reversed(cleaned))
        cleaned.pop(last_key)
        dropped_keys.append(f"{last_key}:size_limit")

    return cleaned, dropped_keys


class DataQualityIssueRecord(BaseModel):
    """Row-level diagnostic record persisted in data_quality_issues (ETL-09, ETL-11)."""

    row_number: int = Field(..., ge=0)
    column_name: str | None = None
    issue_code: str
    severity: IssueSeverity = "error"
    message_ar: str
    message_en: str
    resolution_status: IssueResolution = "open"
    missing_currency: CurrencyCode | None = None
    effective_date: date | None = None
    reprocess_ref: str | None = None


class ColumnMappingCandidate(BaseModel):
    """Auto-detected mapping result for a single source header (ETL-01, ETL-02)."""

    source_column: str
    source_index: int
    canonical_field: str | None = None
    confidence: float = Field(..., ge=0.0, le=1.0)
    match_method: str
    detected_type: str = "string"
    status: MappingStatus = "unmapped"


class MappingProfile(BaseModel):
    """Exportable/importable mapping template linked to header fingerprint (ETL-07)."""

    dataset_type: str = "sales"
    header_fingerprint: str
    mappings: dict[str, str]
    sheet_name: str | None = None
    header_row_index: int = 0
    encoding: str | None = None
    delimiter: str | None = None
    date_order_hint: DateOrderHint | None = None


class FeatureGatingItem(BaseModel):
    """Graceful feature availability descriptor (ETL-16)."""

    feature: str
    available: bool
    reason_code: str | None = None
    message_ar: str | None = None
    message_en: str | None = None


class CanonicalSalesRow(BaseModel):
    """Validated, normalized sales record ready for sales_unified persistence."""

    row_number: int
    deterministic_hash: str
    business_date: date
    sold_at: datetime
    item_name: str
    normalized_item_name: str
    category: str | None = None
    quantity: Decimal
    unit_price: Decimal
    total_sales: Decimal
    cost: Decimal | None = None
    stock_qty: Decimal | None = None
    original_currency: CurrencyCode
    exchange_rate: Decimal
    base_unit_price: Decimal
    base_total_sales: Decimal
    base_cost: Decimal | None = None
    branch_name: str | None = None
    staff_name: str | None = None
    extra_data: dict[str, Any] = Field(default_factory=dict)
