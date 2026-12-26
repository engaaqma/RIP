"""Arq chunked ETL worker with explicit state machine, resume, and cancellation (ETL-15, ETL-21)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

from arq.connections import RedisSettings

from ai_service_fastapi.app.config import get_settings
from ai_service_fastapi.app.core.logging import get_logger
from ai_service_fastapi.app.db.etl_repository import ETLRepository, OracleETLRepository
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.schemas.canonical_schema import evaluate_sales_feature_gating
from ai_service_fastapi.app.schemas.etl import (
    DateOrderPref,
    ExpenseCreateRequest,
    InventoryItemUpsertRequest,
    JobStatusType,
    PurchaseInvoiceCreateRequest,
    PurchaseInvoiceLineInput,
)
from ai_service_fastapi.app.services.column_mapper import parse_tabular_file
from ai_service_fastapi.app.services.data_cleaner import (
    DataQualityIssueRecord,
    analyze_date_order,
    clean_sales_chunk,
    parse_date_value,
    parse_decimal_string,
)
from ai_service_fastapi.app.services.storage_backend import LocalStorageBackend, StorageBackend

logger = get_logger(__name__)

# Explicit allowed state transitions per ETL-15
ALLOWED_JOB_TRANSITIONS: dict[JobStatusType, frozenset[JobStatusType]] = {
    "uploaded": frozenset({"parsing", "awaiting_mapping", "failed", "cancelled"}),
    "parsing": frozenset({"awaiting_mapping", "validating", "failed", "cancelled"}),
    "awaiting_mapping": frozenset({"validating", "failed", "cancelled"}),
    "validating": frozenset({"loading", "completed", "failed", "cancelled"}),
    "loading": frozenset({"loading", "completed", "failed", "cancelled"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}


def assert_valid_transition(current: JobStatusType, target: JobStatusType) -> None:
    if target not in ALLOWED_JOB_TRANSITIONS[current]:
        raise ValueError(f"Illegal ingestion job state transition: {current} -> {target}")


def run_ingestion_job_sync(
    *,
    repo: ETLRepository,
    storage: StorageBackend,
    restaurant_id: UUID,
    job_id: UUID,
    chunk_size: int = 500,
    max_chunks_before_stop: int | None = None,
) -> JobStatusType:
    """Process an ingestion job in bounded chunks, resuming from last_checkpoint_row (ETL-15).

    `max_chunks_before_stop` enables deterministic crash/resume tests without killing OS processes.
    """
    loaded = repo.get_job_for_worker(restaurant_id, job_id)
    if loaded is None:
        return "failed"
    job, uf = loaded
    if job.status in {"completed", "failed", "cancelled"}:
        return job.status

    assert_valid_transition(job.status, "loading" if job.status == "validating" else job.status)
    content = storage.read_upload(uf.storage_key)
    ext = Path(uf.original_filename).suffix.lower()
    table = parse_tabular_file(content, ext)

    if job.mapping_profile_id is None:
        repo.update_job_state(
            restaurant_id=restaurant_id,
            job_id=job_id,
            status="failed",
            error_code="MISSING_MAPPING",
            error_message="Mapping profile missing for ingestion job.",
            completed_at=datetime.now(UTC),
        )
        return "failed"

    profile = repo.get_mapping_by_id(restaurant_id, job.mapping_profile_id, for_job=True)
    if profile is None:
        repo.update_job_state(
            restaurant_id=restaurant_id,
            job_id=job_id,
            status="failed",
            error_code="MAPPING_PROFILE_NOT_FOUND",
            error_message="Column mapping profile not found.",
            completed_at=datetime.now(UTC),
        )
        return "failed"

    rest_cfg = repo.get_restaurant_settings_for_job(restaurant_id)
    fx_rates = repo.get_fx_rates_map(restaurant_id)

    repo.update_job_state(
        restaurant_id=restaurant_id,
        job_id=job_id,
        status="loading",
    )

    if job.dataset_type == "sales":
        return _process_sales_chunks(
            repo=repo,
            restaurant_id=restaurant_id,
            job_id=job_id,
            headers=table.headers,
            rows=table.rows,
            mapping=profile.mapping,
            timezone_name=rest_cfg.timezone,
            cutoff_hour=rest_cfg.cutoff_hour,
            base_currency=rest_cfg.base_currency,
            date_order_pref=job.date_order_preference,
            start_row=job.last_checkpoint_row,
            initial_processed=job.processed_rows,
            initial_accepted=job.accepted_rows,
            initial_rejected=job.rejected_rows,
            initial_held_fx=job.held_fx_rows,
            initial_duplicates=job.duplicate_rows,
            fx_rates=fx_rates,
            chunk_size=chunk_size,
            max_chunks_before_stop=max_chunks_before_stop,
        )

    return _process_channel_4b_dataset(
        repo=repo,
        restaurant_id=restaurant_id,
        job_id=job_id,
        dataset_type=job.dataset_type,
        headers=table.headers,
        rows=table.rows,
        mapping=profile.mapping,
        base_currency=rest_cfg.base_currency,
        fx_rates=fx_rates,
        date_order_pref=job.date_order_preference,
    )


def _process_sales_chunks(
    *,
    repo: ETLRepository,
    restaurant_id: UUID,
    job_id: UUID,
    headers: list[str],
    rows: list[list[Any]],
    mapping: dict[str, str | None],
    timezone_name: str,
    cutoff_hour: int,
    base_currency: str,
    date_order_pref: Any,
    start_row: int,
    initial_processed: int,
    initial_accepted: int,
    initial_rejected: int,
    initial_held_fx: int,
    initial_duplicates: int,
    fx_rates: dict[tuple[str, str, Any], Decimal],
    chunk_size: int,
    max_chunks_before_stop: int | None,
) -> JobStatusType:
    existing_hashes = repo.get_existing_sales_hashes(restaurant_id)
    processed = initial_processed
    accepted = initial_accepted
    rejected = initial_rejected
    held_fx = initial_held_fx
    duplicates = initial_duplicates

    date_col_idx = next((i for i, h in enumerate(headers) if mapping.get(h) == "date"), None)
    resolved_date_order = date_order_pref
    if date_order_pref == "AUTO" and date_col_idx is not None:
        res = analyze_date_order([r[date_col_idx] for r in rows], "AUTO")
        resolved_date_order = res.resolved_order if not res.ambiguous else "DMY"

    chunks_done = 0
    for offset in range(start_row, len(rows), chunk_size):
        # Poll cancel_requested at every chunk boundary (ETL-15)
        fresh = repo.get_job_for_worker(restaurant_id, job_id)
        if fresh and fresh[0].cancel_requested:
            repo.update_job_state(
                restaurant_id=restaurant_id,
                job_id=job_id,
                status="cancelled",
                processed_rows=processed,
                accepted_rows=accepted,
                rejected_rows=rejected,
                held_fx_rows=held_fx,
                duplicate_rows=duplicates,
                last_checkpoint_row=offset,
                completed_at=datetime.now(UTC),
            )
            return "cancelled"

        batch = [(idx + 1, rows[idx]) for idx in range(offset, min(offset + chunk_size, len(rows)))]
        cleaned = clean_sales_chunk(
            headers,
            batch,
            mapping=mapping,
            restaurant_id_hex=restaurant_id.hex,
            timezone_name=timezone_name,
            cutoff_hour=cutoff_hour,
            base_currency=base_currency,
            date_order=resolved_date_order,
            fx_lookup=fx_rates,
            existing_hashes=existing_hashes,
        )
        if cleaned.accepted:
            repo.insert_sales_chunk(restaurant_id, cleaned.accepted)
        if cleaned.issues:
            repo.insert_data_quality_issues(restaurant_id, job_id, cleaned.issues)

        processed += len(batch)
        accepted += len(cleaned.accepted)
        rejected += cleaned.rejected_count
        held_fx += cleaned.held_fx_count
        duplicates += cleaned.duplicate_count
        checkpoint = offset + len(batch)

        repo.update_job_state(
            restaurant_id=restaurant_id,
            job_id=job_id,
            status="loading",
            processed_rows=processed,
            accepted_rows=accepted,
            rejected_rows=rejected,
            held_fx_rows=held_fx,
            duplicate_rows=duplicates,
            last_checkpoint_row=checkpoint,
        )
        chunks_done += 1
        if max_chunks_before_stop is not None and chunks_done >= max_chunks_before_stop:
            return "loading"

    present_fields = {v for v in mapping.values() if v is not None}
    gating = [
        {
            "feature": f.feature,
            "available": f.available,
            "code": f.code,
            "reason_ar": f.reason_ar,
            "reason_en": f.reason_en,
        }
        for f in evaluate_sales_feature_gating(present_fields)
    ]
    repo.update_job_state(
        restaurant_id=restaurant_id,
        job_id=job_id,
        status="completed",
        processed_rows=processed,
        accepted_rows=accepted,
        rejected_rows=rejected,
        held_fx_rows=held_fx,
        duplicate_rows=duplicates,
        last_checkpoint_row=len(rows),
        summary_json=json.dumps({"unavailable_features": gating}, ensure_ascii=False),
        completed_at=datetime.now(UTC),
    )
    return "completed"


def _process_channel_4b_dataset(
    *,
    repo: ETLRepository,
    restaurant_id: UUID,
    job_id: UUID,
    dataset_type: Any,
    headers: list[str],
    rows: list[list[Any]],
    mapping: dict[str, str | None],
    base_currency: str,
    fx_rates: dict[tuple[str, str, Any], Decimal],
    date_order_pref: DateOrderPref,
) -> JobStatusType:
    """Import inventory, expenses, or purchases via file channel (ETL-21)."""
    rev = {target: src for src, target in mapping.items() if target}
    col_idx = {h: i for i, h in enumerate(headers)}
    date_ord: DateOrderPref = "DMY" if date_order_pref == "AUTO" else date_order_pref
    accepted = 0
    rejected = 0
    held_fx = 0
    duplicates = 0
    issues: list[DataQualityIssueRecord] = []

    def _val(row: list[Any], field: str) -> Any:
        src = rev.get(field)
        if not src or src not in col_idx:
            return None
        v = row[col_idx[src]]
        return None if v is None or str(v).strip() == "" else v

    if dataset_type == "inventory":
        for idx, row in enumerate(rows, start=1):
            raw_dict = dict(zip(headers, row, strict=False))
            name = _val(row, "item_name")
            qty_raw = _val(row, "current_qty")
            if name is None or qty_raw is None:
                rejected += 1
                issues.append(
                    DataQualityIssueRecord(
                        row_number=idx,
                        issue_code="MISSING_REQUIRED_FIELD",
                        severity="warning",
                        message_ar="اسم الصنف والكمية مطلوبان لاستيراد المخزون.",
                        message_en="item_name and current_qty are required for inventory import.",
                        raw_row=raw_dict,
                    )
                )
                continue
            try:
                qty = parse_decimal_string(qty_raw).quantize(Decimal("0.0001"))
                thr_raw = _val(row, "reorder_threshold")
                thr = (
                    parse_decimal_string(thr_raw).quantize(Decimal("0.0001"))
                    if thr_raw is not None
                    else Decimal("0")
                )
                cost_raw = _val(row, "last_cost")
                cost = parse_decimal_string(cost_raw) if cost_raw is not None else None
                item_obj = InventoryItemUpsertRequest(
                    item_name=str(name).strip(),
                    unit=str(_val(row, "unit") or "unit").strip(),
                    current_qty=qty,
                    reorder_threshold=thr,
                    last_cost=cost,
                )
            except Exception:
                rejected += 1
                issues.append(
                    DataQualityIssueRecord(
                        row_number=idx,
                        issue_code="INVALID_INVENTORY_ROW",
                        severity="warning",
                        message_ar="قيم المخزون غير صالحة.",
                        message_en="Invalid inventory values.",
                        raw_row=raw_dict,
                    )
                )
                continue
            repo.upsert_inventory_item(
                session_id=None,
                restaurant_id=restaurant_id,
                item_name=item_obj.item_name,
                unit=item_obj.unit,
                current_qty=item_obj.current_qty,
                reorder_threshold=item_obj.reorder_threshold,
                last_cost=item_obj.last_cost,
                source_channel="import",
                reference_id=job_id,
            )
            accepted += 1

    elif dataset_type == "expenses":
        for idx, row in enumerate(rows, start=1):
            raw_dict = dict(zip(headers, row, strict=False))
            d_raw, cat, amt_raw = (
                _val(row, "expense_date"),
                _val(row, "category"),
                _val(row, "amount"),
            )
            if d_raw is None or cat is None or amt_raw is None:
                rejected += 1
                issues.append(
                    DataQualityIssueRecord(
                        row_number=idx,
                        issue_code="MISSING_REQUIRED_FIELD",
                        severity="warning",
                        message_ar="التاريخ والتصنيف والمبلغ مطلوبة للمصروفات.",
                        message_en="expense_date, category, and amount are required.",
                        raw_row=raw_dict,
                    )
                )
                continue
            try:
                edate, _ = parse_date_value(d_raw, order=date_ord)
                amt = parse_decimal_string(amt_raw)
                cur = str(_val(row, "currency") or base_currency).strip().upper()
                if cur not in ("YER", "SAR", "USD"):
                    raise ValueError("Unsupported currency")
                exp_req = ExpenseCreateRequest(
                    expense_date=edate,
                    category=str(cat).strip(),
                    description=str(_val(row, "description")).strip()
                    if _val(row, "description")
                    else None,
                    amount=amt,
                    currency=cast(Literal["YER", "SAR", "USD"], cur),
                    external_id=str(_val(row, "external_id")).strip()
                    if _val(row, "external_id")
                    else None,
                )
            except Exception:
                rejected += 1
                issues.append(
                    DataQualityIssueRecord(
                        row_number=idx,
                        issue_code="INVALID_EXPENSE_ROW",
                        severity="warning",
                        message_ar="بيانات المصروف غير صالحة.",
                        message_en="Invalid expense row.",
                        raw_row=raw_dict,
                    )
                )
                continue
            fx = (
                Decimal("1")
                if cur == base_currency
                else fx_rates.get((cur, base_currency, edate), Decimal("0"))
            )
            if fx <= Decimal("0"):
                held_fx += 1
                issues.append(
                    DataQualityIssueRecord(
                        row_number=idx,
                        issue_code="MISSING_FX_RATE",
                        severity="blocking",
                        message_ar=f"سعر الصرف {cur}->{base_currency} مفقود لتاريخ {edate}.",
                        message_en=f"Missing FX rate {cur}->{base_currency} on {edate}.",
                        raw_row=raw_dict,
                    )
                )
                continue
            created = repo.create_expense(
                session_id=None,
                restaurant_id=restaurant_id,
                expense_date=exp_req.expense_date,
                category=exp_req.category,
                description=exp_req.description,
                amount=exp_req.amount,
                currency=exp_req.currency,
                exchange_rate=fx,
                base_amount=exp_req.amount * fx,
                source_channel="import",
                external_id=exp_req.external_id,
            )
            if created is None:
                duplicates += 1
            else:
                accepted += 1

    elif dataset_type == "purchases":
        # Group lines by invoice_number
        grouped: dict[str, tuple[Any, list[PurchaseInvoiceLineInput], dict[str, Any]]] = {}
        for idx, row in enumerate(rows, start=1):
            raw_dict = dict(zip(headers, row, strict=False))
            inum = _val(row, "invoice_number")
            idate_raw = _val(row, "invoice_date")
            iname = _val(row, "item_name")
            qty_raw = _val(row, "quantity")
            ucost_raw = _val(row, "unit_cost")
            if not all(v is not None for v in (inum, idate_raw, iname, qty_raw, ucost_raw)):
                rejected += 1
                issues.append(
                    DataQualityIssueRecord(
                        row_number=idx,
                        issue_code="MISSING_REQUIRED_FIELD",
                        severity="warning",
                        message_ar="حقول فاتورة المشتريات الإلزامية غير مكتملة.",
                        message_en="Missing required purchase invoice line fields.",
                        raw_row=raw_dict,
                    )
                )
                continue
            try:
                idate, _ = parse_date_value(idate_raw, order=date_ord)
                line = PurchaseInvoiceLineInput(
                    item_name=str(iname).strip(),
                    quantity=parse_decimal_string(qty_raw),
                    unit_cost=parse_decimal_string(ucost_raw),
                )
                inv_key = str(inum).strip()
                cur = str(_val(row, "currency") or base_currency).strip().upper()
                sup = (
                    str(_val(row, "supplier_name")).strip() if _val(row, "supplier_name") else None
                )
                ext_id = str(_val(row, "external_id")).strip() if _val(row, "external_id") else None
                if inv_key not in grouped:
                    grouped[inv_key] = (
                        (inv_key, idate, cur, sup, ext_id, idx),
                        [],
                        raw_dict,
                    )
                grouped[inv_key][1].append(line)
            except Exception:
                rejected += 1
                issues.append(
                    DataQualityIssueRecord(
                        row_number=idx,
                        issue_code="INVALID_PURCHASE_LINE",
                        severity="warning",
                        message_ar="بند فاتورة مشتريات غير صالح.",
                        message_en="Invalid purchase invoice line.",
                        raw_row=raw_dict,
                    )
                )

        for (inv_key, idate, cur, sup, ext_id, row_num), lines, raw_dict in grouped.values():
            fx = (
                Decimal("1")
                if cur == base_currency
                else fx_rates.get((cur, base_currency, idate), Decimal("0"))
            )
            if fx <= Decimal("0"):
                held_fx += len(lines)
                issues.append(
                    DataQualityIssueRecord(
                        row_number=row_num,
                        issue_code="MISSING_FX_RATE",
                        severity="blocking",
                        message_ar=f"سعر الصرف {cur}->{base_currency} مفقود للفاتورة {inv_key}.",
                        message_en=f"Missing FX rate {cur}->{base_currency} for invoice {inv_key}.",
                        raw_row=raw_dict,
                    )
                )
                continue
            inv_req = PurchaseInvoiceCreateRequest(
                invoice_number=inv_key,
                supplier_name=sup,
                invoice_date=idate,
                currency=cur,
                external_id=ext_id,
                post_immediately=True,
                items=lines,
            )
            created_inv = repo.create_purchase_invoice(
                session_id=None,
                restaurant_id=restaurant_id,
                invoice_number=inv_req.invoice_number,
                supplier_name=inv_req.supplier_name,
                invoice_date=inv_req.invoice_date,
                currency=inv_req.currency,
                exchange_rate=fx,
                items=inv_req.items,
                post_immediately=True,
                source_channel="import",
                external_id=inv_req.external_id,
            )
            if created_inv is None:
                duplicates += len(lines)
            else:
                accepted += len(lines)

    if issues:
        repo.insert_data_quality_issues(restaurant_id, job_id, issues)
    repo.update_job_state(
        restaurant_id=restaurant_id,
        job_id=job_id,
        status="completed",
        processed_rows=len(rows),
        accepted_rows=accepted,
        rejected_rows=rejected,
        held_fx_rows=held_fx,
        duplicate_rows=duplicates,
        last_checkpoint_row=len(rows),
        completed_at=datetime.now(UTC),
    )
    return "completed"


async def process_ingestion_job(
    ctx: dict[str, Any], restaurant_id_hex: str, job_id_hex: str
) -> str:
    """Arq background task entrypoint (ETL-15)."""
    repo: ETLRepository = ctx["etl_repo"]
    storage: StorageBackend = ctx["storage"]
    status = run_ingestion_job_sync(
        repo=repo,
        storage=storage,
        restaurant_id=UUID(restaurant_id_hex),
        job_id=UUID(job_id_hex),
    )
    logger.info("arq_ingestion_finished", job_id=job_id_hex, status=status)
    return status


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    pool = OraclePoolManager(settings)
    ctx["oracle_pool"] = pool
    ctx["etl_repo"] = OracleETLRepository(pool)
    ctx["storage"] = LocalStorageBackend(Path(settings.storage_dir))


async def shutdown(ctx: dict[str, Any]) -> None:
    pool: OraclePoolManager | None = ctx.get("oracle_pool")
    if pool is not None:
        pool.close()


class WorkerSettings:
    functions = [process_ingestion_job]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 4
