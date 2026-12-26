"""Data Retention Policy & Central Tenant Table Registry (COM-20, COM-21, COM-22)."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

# Central registry of ALL Oracle tables containing a `restaurant_id` column (COM-21)
CENTRAL_TENANT_TABLE_REGISTRY: frozenset[str] = frozenset(
    {
        "COLUMN_MAPPINGS",
        "PRODUCTS",
        "PRODUCT_ALIASES",
        "SALES_UNIFIED",
        "INVENTORY",
        "EXPENSES",
        "EMPLOYEES",
        "AI_OFFERS",
        "PRODUCT_COSTS",
        "PURCHASE_INVOICES",
        "PURCHASE_INVOICE_ITEMS",
        "INVENTORY_MOVEMENTS",
        "EXCHANGE_RATES",
        "BRANCHES",
        "RESTAURANT_MEMBERSHIPS",
        "AUDIT_LOGS",
        "NOTIFICATIONS",
        "INTEGRATION_CLIENTS",
        "UPLOADED_FILES",
        "INGESTION_JOBS",
        "DATA_QUALITY_ISSUES",
        "OFFER_FEEDBACK",
        "SUBSCRIPTIONS",
        "SUBSCRIPTION_RECEIPTS",
    }
)

RETENTION_DAYS = 90
PRE_NOTICE_DAYS = 7


@dataclass(frozen=True)
class RetentionCandidate:
    restaurant_id: UUID
    suspended_at: datetime
    storage_keys: list[str]


@dataclass(frozen=True)
class RetentionRunReport:
    dry_run: bool
    pre_notices_sent: list[UUID]
    purged_restaurants: list[UUID]
    deleted_storage_files: int


def is_retention_dry_run_default() -> bool:
    return os.environ.get("RIP_RETENTION_DRY_RUN", "true").strip().lower() != "false"


def evaluate_retention_candidates(
    *,
    candidates: list[RetentionCandidate],
    now_fn: Callable[[], datetime] | None = None,
    dry_run: bool | None = None,
    on_pre_notice: Callable[[UUID], None] | None = None,
    on_purge: Callable[[UUID, str, list[str]], int] | None = None,
) -> RetentionRunReport:
    """Evaluate 90-day post-suspension retention with 7-day pre-notice & clock injection."""
    now = (now_fn or (lambda: datetime.now(UTC)))()
    effective_dry_run = is_retention_dry_run_default() if dry_run is None else dry_run

    pre_notices: list[UUID] = []
    purged: list[UUID] = []
    deleted_files = 0

    for item in candidates:
        elapsed = now - item.suspended_at
        if elapsed >= timedelta(days=RETENTION_DAYS):
            purged.append(item.restaurant_id)
            if not effective_dry_run and on_purge is not None:
                anon_label = f"ANON-{item.restaurant_id.hex[:8].upper()}"
                deleted_files += on_purge(item.restaurant_id, anon_label, item.storage_keys)
        elif elapsed >= timedelta(days=RETENTION_DAYS - PRE_NOTICE_DAYS):
            pre_notices.append(item.restaurant_id)
            if not effective_dry_run and on_pre_notice is not None:
                on_pre_notice(item.restaurant_id)

    return RetentionRunReport(
        dry_run=effective_dry_run,
        pre_notices_sent=pre_notices,
        purged_restaurants=purged,
        deleted_storage_files=deleted_files,
    )


def find_unregistered_tenant_tables(schema_dir: Path) -> list[str]:
    """Verify COM-21: every table with `restaurant_id` in DDL is in the central registry."""
    import re

    missing: list[str] = []
    for sql_file in sorted(schema_dir.glob("*.sql")):
        text = sql_file.read_text(encoding="utf-8")
        blocks = re.findall(
            r"CREATE TABLE\s+RIP_OWNER\.(\w+)\s*\((.*?)\n\s*\)\s*\]'",
            text,
            flags=re.DOTALL | re.IGNORECASE,
        )
        for tbl_name, body in blocks:
            if re.search(r"\brestaurant_id\b", body, re.IGNORECASE):
                if tbl_name.upper() not in CENTRAL_TENANT_TABLE_REGISTRY:
                    missing.append(tbl_name.upper())
    return missing
