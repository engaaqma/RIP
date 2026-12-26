"""Canonical schemas, PII scrubbing, and feature gating (Section 7.1, DB-09, ETL-16)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal

DatasetType = Literal["sales", "inventory", "expenses", "purchases"]

SALES_REQUIRED_FIELDS = ("date", "item_name", "quantity")
SALES_PRICE_OR_TOTAL_FIELDS = ("unit_price", "total_sales")
SALES_OPTIONAL_FIELDS = (
    "unit_price",
    "total_sales",
    "cost",
    "category",
    "stock_qty",
    "order_time",
    "branch",
    "staff_name",
    "order_ref",
    "currency",
)
SALES_ALL_FIELDS = SALES_REQUIRED_FIELDS + SALES_OPTIONAL_FIELDS

INVENTORY_REQUIRED_FIELDS = ("item_name", "current_qty")
INVENTORY_OPTIONAL_FIELDS = ("unit", "reorder_threshold", "last_cost")

EXPENSES_REQUIRED_FIELDS = ("expense_date", "category", "amount")
EXPENSES_OPTIONAL_FIELDS = ("description", "currency", "external_id")

PURCHASES_REQUIRED_FIELDS = ("invoice_number", "invoice_date", "item_name", "quantity", "unit_cost")
PURCHASES_OPTIONAL_FIELDS = ("supplier_name", "currency", "external_id")

DATASET_FIELDS: dict[DatasetType, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "sales": (SALES_REQUIRED_FIELDS, SALES_OPTIONAL_FIELDS),
    "inventory": (INVENTORY_REQUIRED_FIELDS, INVENTORY_OPTIONAL_FIELDS),
    "expenses": (EXPENSES_REQUIRED_FIELDS, EXPENSES_OPTIONAL_FIELDS),
    "purchases": (PURCHASES_REQUIRED_FIELDS, PURCHASES_OPTIONAL_FIELDS),
}

# Patterns matching payment card numbers (13-19 digits with optional spaces/dashes) or national IDs
_CARD_OR_ID_PATTERN = re.compile(r"^(?:\d[\s\-]?){11,19}$")
_PII_KEY_PATTERN = re.compile(
    r"(card|pan|cvv|cvc|ssn|national_id|passport|iban|رقم_بطاقة|بطاقة|هوية|جواز)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FeatureAvailabilityItem:
    feature: str
    available: bool
    code: str | None = None
    reason_ar: str | None = None
    reason_en: str | None = None


def evaluate_sales_feature_gating(present_fields: set[str]) -> list[FeatureAvailabilityItem]:
    """Evaluate ETL-16 graceful feature gating without throwing errors."""
    items: list[FeatureAvailabilityItem] = []
    if "cost" in present_fields:
        items.append(FeatureAvailabilityItem(feature="net_profit_and_margin", available=True))
    else:
        items.append(
            FeatureAvailabilityItem(
                feature="net_profit_and_margin",
                available=False,
                code="FEATURE_UNAVAILABLE",
                reason_ar=(
                    "أضف عمود التكلفة (cost) لتفعيل صافي الربح وحماية الهامش؛ "
                    "يتم عرض الإيرادات حالياً."
                ),
                reason_en=(
                    "Add a cost column to enable net profit and margin protection; "
                    "showing revenue only."
                ),
            )
        )

    if "order_time" in present_fields:
        items.append(FeatureAvailabilityItem(feature="hourly_slump_offers", available=True))
    else:
        items.append(
            FeatureAvailabilityItem(
                feature="hourly_slump_offers",
                available=False,
                code="FEATURE_UNAVAILABLE",
                reason_ar=(
                    "أضف وقت الطلب (order_time) لتوجيه العروض لساعات الركود؛ "
                    "يتم الاعتماد على أيام الهدوء."
                ),
                reason_en=(
                    "Add order_time to target slump hours; falling back to quiet business days."
                ),
            )
        )

    if "stock_qty" in present_fields:
        items.append(FeatureAvailabilityItem(feature="stock_clearance_offers", available=True))
    else:
        items.append(
            FeatureAvailabilityItem(
                feature="stock_clearance_offers",
                available=False,
                code="FEATURE_UNAVAILABLE",
                reason_ar="أضف كمية المخزون (stock_qty) لتفعيل عروض تصريف المخزون.",
                reason_en="Add stock_qty to enable slow-stock clearance offers.",
            )
        )
    return items


def sanitize_extra_data(
    raw_extra: dict[str, object],
    *,
    max_bytes: int = 2048,
) -> str | None:
    """Serialize extra_data JSON, dropping card/ID patterns and bounding size (DB-09)."""
    if not raw_extra:
        return None
    cleaned: dict[str, object] = {}
    for key, val in raw_extra.items():
        if val is None or str(val).strip() == "":
            continue
        if _PII_KEY_PATTERN.search(key):
            continue
        val_str = str(val).strip()
        if _CARD_OR_ID_PATTERN.match(val_str):
            continue
        cleaned[key[:64]] = val_str[:256]

    if not cleaned:
        return None

    encoded = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    while len(encoded.encode("utf-8")) > max_bytes and cleaned:
        last_key = next(reversed(cleaned))
        cleaned.pop(last_key)
        encoded = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    return encoded if cleaned else None
