"""Stage 4 & 5 tenant-scoped ETL, inventory/expenses/purchases, and analytics repository."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import raw16_to_uuid, uuid7, uuid_to_raw16
from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.schemas.canonical_schema import DatasetType
from ai_service_fastapi.app.schemas.etl import (
    ColumnMappingProfileItem,
    DataQualityIssueItem,
    DateOrderPref,
    ExpenseResponse,
    InventoryItemResponse,
    JobStatusType,
    ProductAliasResponse,
    ProductCostResponse,
    PurchaseInvoiceLineInput,
    PurchaseInvoiceResponse,
)
from ai_service_fastapi.app.services.column_mapper import normalize_product_name
from ai_service_fastapi.app.services.data_cleaner import (
    CleanSalesRow,
    DataQualityIssueRecord,
)


@dataclass(frozen=True)
class RestaurantSettingsRecord:
    restaurant_id: UUID
    timezone: str
    cutoff_hour: int
    base_currency: str


@dataclass
class UploadedFileRecord:
    id: UUID
    restaurant_id: UUID
    dataset_type: DatasetType
    original_filename: str
    storage_key: str
    file_sha256: str
    file_size_bytes: int
    row_count: int
    expires_at: datetime | None
    purged_at: datetime | None


@dataclass
class IngestionJobRecord:
    id: UUID
    restaurant_id: UUID
    uploaded_file_id: UUID
    dataset_type: DatasetType
    status: JobStatusType
    total_rows: int
    processed_rows: int
    accepted_rows: int
    rejected_rows: int
    held_fx_rows: int
    duplicate_rows: int
    last_checkpoint_row: int
    cancel_requested: bool
    date_order_preference: DateOrderPref
    mapping_profile_id: UUID | None
    preview_json: str | None
    summary_json: str | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True)
class SaleAnalyticsRow:
    business_date: date
    sold_at: datetime
    item_name: str
    category: str | None
    quantity: Decimal
    unit_price: Decimal
    total_sales: Decimal
    cost: Decimal | None
    base_total_sales: Decimal
    base_cost: Decimal | None
    product_id: UUID | None


@dataclass(frozen=True)
class ProductCostEntry:
    product_id: UUID
    unit_cost: Decimal
    effective_date: date


class ETLRepository(Protocol):
    def get_restaurant_settings(self, session_id: UUID) -> RestaurantSettingsRecord: ...
    def get_restaurant_settings_for_job(self, restaurant_id: UUID) -> RestaurantSettingsRecord: ...
    def check_duplicate_file_sha256(self, session_id: UUID, file_sha256: str) -> bool: ...
    def create_upload_and_job(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        user_id: UUID,
        dataset_type: DatasetType,
        original_filename: str,
        storage_key: str,
        file_sha256: str,
        file_size_bytes: int,
        row_count: int,
        total_rows: int,
        expires_at: datetime,
        preview_rows_json: str,
        mapping_profile_id: UUID | None,
        status: JobStatusType,
    ) -> tuple[UUID, UUID]: ...
    def get_job(self, session_id: UUID, job_id: UUID) -> IngestionJobRecord | None: ...
    def get_job_for_worker(
        self, restaurant_id: UUID, job_id: UUID
    ) -> tuple[IngestionJobRecord, UploadedFileRecord] | None: ...
    def update_job_state(
        self,
        *,
        restaurant_id: UUID,
        job_id: UUID,
        status: JobStatusType,
        processed_rows: int | None = None,
        accepted_rows: int | None = None,
        rejected_rows: int | None = None,
        held_fx_rows: int | None = None,
        duplicate_rows: int | None = None,
        last_checkpoint_row: int | None = None,
        summary_json: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        completed_at: datetime | None = None,
    ) -> None: ...
    def confirm_job_mapping(
        self,
        *,
        session_id: UUID,
        job_id: UUID,
        date_order_preference: DateOrderPref,
        mapping_profile_id: UUID,
    ) -> None: ...
    def request_job_cancel(self, session_id: UUID, job_id: UUID) -> bool: ...
    def find_mapping_by_fingerprint(
        self, session_id: UUID, dataset_type: DatasetType, fingerprint: str
    ) -> ColumnMappingProfileItem | None: ...
    def get_mapping_by_id(
        self, restaurant_id: UUID, mapping_id: UUID, *, for_job: bool = False
    ) -> ColumnMappingProfileItem | None: ...
    def save_mapping_profile(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        dataset_type: DatasetType,
        profile_name: str,
        header_fingerprint: str,
        mapping: dict[str, str | None],
        is_default: bool,
    ) -> ColumnMappingProfileItem: ...
    def list_mapping_profiles(
        self, session_id: UUID, dataset_type: DatasetType | None, limit: int, offset: int
    ) -> list[ColumnMappingProfileItem]: ...
    def export_mapping_profile(
        self, session_id: UUID, mapping_id: UUID
    ) -> ColumnMappingProfileItem | None: ...
    def get_fx_rates_map(
        self, restaurant_id: UUID, *, session_id: UUID | None = None
    ) -> dict[tuple[str, str, date], Decimal]: ...
    def get_existing_sales_hashes(self, restaurant_id: UUID) -> set[str]: ...
    def resolve_or_create_product(
        self,
        restaurant_id: UUID,
        item_name: str,
        category: str | None = None,
        *,
        session_id: UUID | None = None,
    ) -> UUID: ...
    def create_product_alias(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        canonical_name: str,
        alias_name: str,
        category: str | None,
    ) -> ProductAliasResponse: ...
    def insert_sales_chunk(
        self, restaurant_id: UUID, rows: list[CleanSalesRow], *, session_id: UUID | None = None
    ) -> int: ...
    def insert_data_quality_issues(
        self,
        restaurant_id: UUID,
        job_id: UUID | None,
        issues: list[DataQualityIssueRecord],
        *,
        session_id: UUID | None = None,
    ) -> None: ...
    def list_data_quality_issues(
        self, session_id: UUID, job_id: UUID, limit: int, offset: int
    ) -> list[DataQualityIssueItem]: ...
    def get_unresolved_fx_issues(
        self, session_id: UUID, job_id: UUID
    ) -> list[DataQualityIssueItem]: ...
    def mark_issue_resolved(self, session_id: UUID, issue_id: UUID) -> None: ...
    # Stage 4B inventory, costs, expenses, purchases
    def upsert_inventory_item(
        self,
        *,
        session_id: UUID | None,
        restaurant_id: UUID,
        item_name: str,
        unit: str,
        current_qty: Decimal,
        reorder_threshold: Decimal,
        last_cost: Decimal | None,
        source_channel: str,
        reference_id: UUID | None = None,
    ) -> InventoryItemResponse: ...
    def list_inventory_items(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[InventoryItemResponse]: ...
    def add_product_cost(
        self,
        *,
        session_id: UUID | None,
        restaurant_id: UUID,
        item_name: str,
        unit_cost: Decimal,
        effective_date: date,
        source_channel: str,
    ) -> ProductCostResponse: ...
    def create_expense(
        self,
        *,
        session_id: UUID | None,
        restaurant_id: UUID,
        expense_date: date,
        category: str,
        description: str | None,
        amount: Decimal,
        currency: str,
        exchange_rate: Decimal,
        base_amount: Decimal,
        source_channel: str,
        external_id: str | None,
    ) -> ExpenseResponse | None: ...
    def create_purchase_invoice(
        self,
        *,
        session_id: UUID | None,
        restaurant_id: UUID,
        invoice_number: str,
        supplier_name: str | None,
        invoice_date: date,
        currency: str,
        exchange_rate: Decimal,
        items: list[PurchaseInvoiceLineInput],
        post_immediately: bool,
        source_channel: str,
        external_id: str | None,
    ) -> PurchaseInvoiceResponse | None: ...
    # Stage 5 analytics read methods
    def list_sales_for_period(
        self, session_id: UUID, start_date: date, end_date: date
    ) -> list[SaleAnalyticsRow]: ...
    def list_product_costs(self, session_id: UUID) -> list[ProductCostEntry]: ...


class OracleETLRepository:
    """Oracle implementation accessing only RIP_OWNER.v_* secured views (DB-03, TEN-04)."""

    def __init__(self, pool: OraclePoolManager) -> None:
        self._pool = pool

    def _ctx(self, restaurant_id: UUID, session_id: UUID | None) -> Any:
        if session_id is not None:
            return self._pool.acquire_tenant_connection(session_id)
        return self._pool.acquire_job_connection(restaurant_id)

    def get_restaurant_settings(self, session_id: UUID) -> RestaurantSettingsRecord:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, timezone, business_day_cutoff_hour, base_currency "
                    "FROM RIP_OWNER.v_restaurants_self"
                )
                row = cur.fetchone()
                if row is None:
                    raise AppError(
                        status_code=404,
                        code="RESTAURANT_NOT_FOUND",
                        message_ar="لم يتم العثور على إعدادات المطعم.",
                        message_en="Restaurant settings not found.",
                    )
                return RestaurantSettingsRecord(
                    restaurant_id=raw16_to_uuid(row[0]),
                    timezone=str(row[1]),
                    cutoff_hour=int(row[2]),
                    base_currency=str(row[3]),
                )

    def get_restaurant_settings_for_job(self, restaurant_id: UUID) -> RestaurantSettingsRecord:
        with self._pool.acquire_job_connection(restaurant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, timezone, business_day_cutoff_hour, base_currency "
                    "FROM RIP_OWNER.v_restaurants_self"
                )
                row = cur.fetchone()
                if row is None:
                    raise AppError(
                        status_code=404,
                        code="RESTAURANT_NOT_FOUND",
                        message_ar="لم يتم العثور على المطعم.",
                        message_en="Restaurant not found.",
                    )
                return RestaurantSettingsRecord(
                    restaurant_id=raw16_to_uuid(row[0]),
                    timezone=str(row[1]),
                    cutoff_hour=int(row[2]),
                    base_currency=str(row[3]),
                )

    def check_duplicate_file_sha256(self, session_id: UUID, file_sha256: str) -> bool:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM RIP_OWNER.v_uploaded_files WHERE file_sha256 = :sha",
                    {"sha": file_sha256},
                )
                return int(cur.fetchone()[0]) > 0

    def create_upload_and_job(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        user_id: UUID,
        dataset_type: DatasetType,
        original_filename: str,
        storage_key: str,
        file_sha256: str,
        file_size_bytes: int,
        row_count: int,
        total_rows: int,
        expires_at: datetime,
        preview_rows_json: str,
        mapping_profile_id: UUID | None,
        status: JobStatusType,
    ) -> tuple[UUID, UUID]:
        file_id = uuid7()
        job_id = uuid7()
        rest_raw = uuid_to_raw16(restaurant_id)
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_uploaded_files (
                        id, restaurant_id, uploaded_by_user_id, dataset_type,
                        original_filename, storage_key, file_sha256,
                        file_size_bytes, row_count, expires_at
                    ) VALUES (
                        :fid, :rid, :uid, :dtype, :fname, :skey, :sha, :fsize, :rcnt, :exp
                    )
                    """,
                    {
                        "fid": uuid_to_raw16(file_id),
                        "rid": rest_raw,
                        "uid": uuid_to_raw16(user_id),
                        "dtype": dataset_type,
                        "fname": original_filename[:255],
                        "skey": storage_key,
                        "sha": file_sha256,
                        "fsize": file_size_bytes,
                        "rcnt": row_count,
                        "exp": expires_at,
                    },
                )
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_ingestion_jobs (
                        id, restaurant_id, uploaded_file_id, dataset_type,
                        status, total_rows, mapping_profile_id, preview_json
                    ) VALUES (
                        :jid, :rid, :fid, :dtype, :st, :trows, :mpid, :pjson
                    )
                    """,
                    {
                        "jid": uuid_to_raw16(job_id),
                        "rid": rest_raw,
                        "fid": uuid_to_raw16(file_id),
                        "dtype": dataset_type,
                        "st": status,
                        "trows": total_rows,
                        "mpid": uuid_to_raw16(mapping_profile_id) if mapping_profile_id else None,
                        "pjson": preview_rows_json,
                    },
                )
            conn.commit()
        return file_id, job_id

    def get_job(self, session_id: UUID, job_id: UUID) -> IngestionJobRecord | None:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, restaurant_id, uploaded_file_id, dataset_type, status,
                           total_rows, processed_rows, accepted_rows, rejected_rows,
                           held_fx_rows, duplicate_rows, last_checkpoint_row,
                           cancel_requested, date_order_preference, mapping_profile_id,
                           preview_json, summary_json, error_code, error_message,
                           created_at, completed_at
                    FROM RIP_OWNER.v_ingestion_jobs
                    WHERE id = :jid
                    """,
                    {"jid": uuid_to_raw16(job_id)},
                )
                row = cur.fetchone()
                return self._map_job_row(row) if row else None

    def get_job_for_worker(
        self, restaurant_id: UUID, job_id: UUID
    ) -> tuple[IngestionJobRecord, UploadedFileRecord] | None:
        with self._pool.acquire_job_connection(restaurant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT j.id, j.restaurant_id, j.uploaded_file_id, j.dataset_type, j.status,
                           j.total_rows, j.processed_rows, j.accepted_rows, j.rejected_rows,
                           j.held_fx_rows, j.duplicate_rows, j.last_checkpoint_row,
                           j.cancel_requested, j.date_order_preference, j.mapping_profile_id,
                           j.preview_json, j.summary_json, j.error_code, j.error_message,
                           j.created_at, j.completed_at,
                           f.original_filename, f.storage_key, f.file_sha256,
                           f.file_size_bytes, f.row_count, f.expires_at, f.purged_at
                    FROM RIP_OWNER.v_ingestion_jobs j
                    JOIN RIP_OWNER.v_uploaded_files f ON f.id = j.uploaded_file_id
                    WHERE j.id = :jid
                    """,
                    {"jid": uuid_to_raw16(job_id)},
                )
                row = cur.fetchone()
                if row is None:
                    return None
                job = self._map_job_row(row[:21])
                uf = UploadedFileRecord(
                    id=raw16_to_uuid(row[2]),
                    restaurant_id=raw16_to_uuid(row[1]),
                    dataset_type=row[3],
                    original_filename=str(row[21]),
                    storage_key=str(row[22]),
                    file_sha256=str(row[23]),
                    file_size_bytes=int(row[24]),
                    row_count=int(row[25]),
                    expires_at=row[26],
                    purged_at=row[27],
                )
                return job, uf

    def _map_job_row(self, row: tuple[Any, ...]) -> IngestionJobRecord:
        def _clob(v: Any) -> str | None:
            if v is None:
                return None
            return str(v.read() if hasattr(v, "read") else v)

        return IngestionJobRecord(
            id=raw16_to_uuid(row[0]),
            restaurant_id=raw16_to_uuid(row[1]),
            uploaded_file_id=raw16_to_uuid(row[2]),
            dataset_type=row[3],
            status=row[4],
            total_rows=int(row[5]),
            processed_rows=int(row[6]),
            accepted_rows=int(row[7]),
            rejected_rows=int(row[8]),
            held_fx_rows=int(row[9]),
            duplicate_rows=int(row[10]),
            last_checkpoint_row=int(row[11]),
            cancel_requested=bool(row[12]),
            date_order_preference=row[13],
            mapping_profile_id=raw16_to_uuid(row[14]) if row[14] else None,
            preview_json=_clob(row[15]),
            summary_json=_clob(row[16]),
            error_code=row[17],
            error_message=row[18],
            created_at=row[19],
            completed_at=row[20],
        )

    def update_job_state(
        self,
        *,
        restaurant_id: UUID,
        job_id: UUID,
        status: JobStatusType,
        processed_rows: int | None = None,
        accepted_rows: int | None = None,
        rejected_rows: int | None = None,
        held_fx_rows: int | None = None,
        duplicate_rows: int | None = None,
        last_checkpoint_row: int | None = None,
        summary_json: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        completed_at: datetime | None = None,
    ) -> None:
        with self._pool.acquire_job_connection(restaurant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE RIP_OWNER.v_ingestion_jobs
                    SET status = :st,
                        processed_rows = COALESCE(:proc, processed_rows),
                        accepted_rows = COALESCE(:acc, accepted_rows),
                        rejected_rows = COALESCE(:rej, rejected_rows),
                        held_fx_rows = COALESCE(:hfx, held_fx_rows),
                        duplicate_rows = COALESCE(:dup, duplicate_rows),
                        last_checkpoint_row = COALESCE(:chk, last_checkpoint_row),
                        summary_json = COALESCE(:sjson, summary_json),
                        error_code = COALESCE(:ecode, error_code),
                        error_message = COALESCE(:emsg, error_message),
                        completed_at = COALESCE(:comp, completed_at),
                        updated_at = SYSTIMESTAMP
                    WHERE id = :jid
                    """,
                    {
                        "st": status,
                        "proc": processed_rows,
                        "acc": accepted_rows,
                        "rej": rejected_rows,
                        "hfx": held_fx_rows,
                        "dup": duplicate_rows,
                        "chk": last_checkpoint_row,
                        "sjson": summary_json,
                        "ecode": error_code,
                        "emsg": error_message,
                        "comp": completed_at,
                        "jid": uuid_to_raw16(job_id),
                    },
                )
            conn.commit()

    def confirm_job_mapping(
        self,
        *,
        session_id: UUID,
        job_id: UUID,
        date_order_preference: DateOrderPref,
        mapping_profile_id: UUID,
    ) -> None:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE RIP_OWNER.v_ingestion_jobs
                    SET status = 'validating',
                        date_order_preference = :dpref,
                        mapping_profile_id = :mpid,
                        updated_at = SYSTIMESTAMP
                    WHERE id = :jid
                    """,
                    {
                        "dpref": date_order_preference,
                        "mpid": uuid_to_raw16(mapping_profile_id),
                        "jid": uuid_to_raw16(job_id),
                    },
                )
            conn.commit()

    def request_job_cancel(self, session_id: UUID, job_id: UUID) -> bool:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE RIP_OWNER.v_ingestion_jobs
                    SET cancel_requested = 1,
                        updated_at = SYSTIMESTAMP
                    WHERE id = :jid
                      AND status NOT IN ('completed', 'failed', 'cancelled')
                    """,
                    {"jid": uuid_to_raw16(job_id)},
                )
                changed = int(cur.rowcount or 0) > 0
            conn.commit()
        return changed

    def find_mapping_by_fingerprint(
        self, session_id: UUID, dataset_type: DatasetType, fingerprint: str
    ) -> ColumnMappingProfileItem | None:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, dataset_type, profile_name, header_fingerprint,
                           mapping_json, is_default, created_at
                    FROM RIP_OWNER.v_column_mappings
                    WHERE dataset_type = :dtype
                      AND header_fingerprint = :fp
                    ORDER BY is_default DESC, updated_at DESC
                    FETCH FIRST 1 ROWS ONLY
                    """,
                    {"dtype": dataset_type, "fp": fingerprint},
                )
                row = cur.fetchone()
                return self._map_profile_row(row) if row else None

    def get_mapping_by_id(
        self, restaurant_id: UUID, mapping_id: UUID, *, for_job: bool = False
    ) -> ColumnMappingProfileItem | None:
        with self._pool.acquire_job_connection(restaurant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, dataset_type, profile_name, header_fingerprint,
                           mapping_json, is_default, created_at
                    FROM RIP_OWNER.v_column_mappings
                    WHERE id = :mid
                    """,
                    {"mid": uuid_to_raw16(mapping_id)},
                )
                row = cur.fetchone()
                return self._map_profile_row(row) if row else None

    def _map_profile_row(self, row: tuple[Any, ...]) -> ColumnMappingProfileItem:
        raw_json = row[4].read() if hasattr(row[4], "read") else str(row[4])
        return ColumnMappingProfileItem(
            id=raw16_to_uuid(row[0]),
            dataset_type=row[1],
            profile_name=str(row[2]),
            header_fingerprint=str(row[3]),
            mapping=json.loads(raw_json),
            is_default=bool(row[5]),
            created_at=row[6],
        )

    def save_mapping_profile(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        dataset_type: DatasetType,
        profile_name: str,
        header_fingerprint: str,
        mapping: dict[str, str | None],
        is_default: bool,
    ) -> ColumnMappingProfileItem:
        mid = uuid7()
        now = datetime.now(UTC)
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                if is_default:
                    cur.execute(
                        "UPDATE RIP_OWNER.v_column_mappings SET is_default = 0 "
                        "WHERE dataset_type = :dtype AND header_fingerprint = :fp",
                        {"dtype": dataset_type, "fp": header_fingerprint},
                    )
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_column_mappings (
                        id, restaurant_id, dataset_type, profile_name,
                        header_fingerprint, mapping_json, is_default
                    ) VALUES (
                        :mid, :rid, :dtype, :pname, :fp, :mjson, :isdef
                    )
                    """,
                    {
                        "mid": uuid_to_raw16(mid),
                        "rid": uuid_to_raw16(restaurant_id),
                        "dtype": dataset_type,
                        "pname": profile_name[:150],
                        "fp": header_fingerprint,
                        "mjson": json.dumps(mapping, ensure_ascii=False),
                        "isdef": 1 if is_default else 0,
                    },
                )
            conn.commit()
        return ColumnMappingProfileItem(
            id=mid,
            dataset_type=dataset_type,
            profile_name=profile_name,
            header_fingerprint=header_fingerprint,
            mapping=mapping,
            is_default=is_default,
            created_at=now,
        )

    def list_mapping_profiles(
        self, session_id: UUID, dataset_type: DatasetType | None, limit: int, offset: int
    ) -> list[ColumnMappingProfileItem]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                if dataset_type:
                    cur.execute(
                        """
                        SELECT id, dataset_type, profile_name, header_fingerprint,
                               mapping_json, is_default, created_at
                        FROM RIP_OWNER.v_column_mappings
                        WHERE dataset_type = :dtype
                        ORDER BY created_at DESC
                        OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                        """,
                        {"dtype": dataset_type, "off": offset, "lim": limit},
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, dataset_type, profile_name, header_fingerprint,
                               mapping_json, is_default, created_at
                        FROM RIP_OWNER.v_column_mappings
                        ORDER BY created_at DESC
                        OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                        """,
                        {"off": offset, "lim": limit},
                    )
                return [self._map_profile_row(r) for r in cur.fetchall()]

    def export_mapping_profile(
        self, session_id: UUID, mapping_id: UUID
    ) -> ColumnMappingProfileItem | None:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, dataset_type, profile_name, header_fingerprint,
                           mapping_json, is_default, created_at
                    FROM RIP_OWNER.v_column_mappings
                    WHERE id = :mid
                    """,
                    {"mid": uuid_to_raw16(mapping_id)},
                )
                row = cur.fetchone()
                return self._map_profile_row(row) if row else None

    def get_fx_rates_map(
        self, restaurant_id: UUID, *, session_id: UUID | None = None
    ) -> dict[tuple[str, str, date], Decimal]:
        with self._ctx(restaurant_id, session_id) as conn:
            with conn.cursor() as cur:
                # Tenant overrides ordered after global so restaurant-specific rate wins
                cur.execute(
                    """
                    SELECT restaurant_id, from_currency, to_currency, rate, effective_date
                    FROM RIP_OWNER.v_exchange_rates
                    ORDER BY CASE WHEN restaurant_id IS NULL THEN 0 ELSE 1 END, effective_date ASC
                    """
                )
                rates: dict[tuple[str, str, date], Decimal] = {}
                for _, from_cur, to_cur, rate, eff_date in cur.fetchall():
                    d = eff_date.date() if isinstance(eff_date, datetime) else eff_date
                    rates[(str(from_cur), str(to_cur), d)] = Decimal(str(rate))
                return rates

    def get_existing_sales_hashes(self, restaurant_id: UUID) -> set[str]:
        with self._pool.acquire_job_connection(restaurant_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT deterministic_hash FROM RIP_OWNER.v_sales_unified")
                return {str(r[0]) for r in cur.fetchall()}

    def resolve_or_create_product(
        self,
        restaurant_id: UUID,
        item_name: str,
        category: str | None = None,
        *,
        session_id: UUID | None = None,
    ) -> UUID:
        norm = normalize_product_name(item_name)
        with self._ctx(restaurant_id, session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT product_id FROM RIP_OWNER.v_product_aliases "
                    "WHERE normalized_alias = :norm FETCH FIRST 1 ROWS ONLY",
                    {"norm": norm},
                )
                alias_row = cur.fetchone()
                if alias_row:
                    return raw16_to_uuid(alias_row[0])

                cur.execute(
                    "SELECT id FROM RIP_OWNER.v_products "
                    "WHERE normalized_name = :norm FETCH FIRST 1 ROWS ONLY",
                    {"norm": norm},
                )
                prod_row = cur.fetchone()
                if prod_row:
                    return raw16_to_uuid(prod_row[0])

                pid = uuid7()
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_products (
                        id, restaurant_id, canonical_name, normalized_name, category
                    ) VALUES (:pid, :rid, :cname, :nname, :cat)
                    """,
                    {
                        "pid": uuid_to_raw16(pid),
                        "rid": uuid_to_raw16(restaurant_id),
                        "cname": item_name[:200],
                        "nname": norm[:200],
                        "cat": category[:120] if category else None,
                    },
                )
            conn.commit()
        return pid

    def create_product_alias(
        self,
        *,
        session_id: UUID,
        restaurant_id: UUID,
        canonical_name: str,
        alias_name: str,
        category: str | None,
    ) -> ProductAliasResponse:
        pid = self.resolve_or_create_product(
            restaurant_id, canonical_name, category, session_id=session_id
        )
        aid = uuid7()
        norm_alias = normalize_product_name(alias_name)
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_product_aliases (
                        id, restaurant_id, product_id, alias_name, normalized_alias
                    ) VALUES (:aid, :rid, :pid, :aname, :nalias)
                    """,
                    {
                        "aid": uuid_to_raw16(aid),
                        "rid": uuid_to_raw16(restaurant_id),
                        "pid": uuid_to_raw16(pid),
                        "aname": alias_name[:200],
                        "nalias": norm_alias[:200],
                    },
                )
            conn.commit()
        return ProductAliasResponse(
            id=aid,
            product_id=pid,
            canonical_name=canonical_name,
            alias_name=alias_name,
        )

    def insert_sales_chunk(
        self, restaurant_id: UUID, rows: list[CleanSalesRow], *, session_id: UUID | None = None
    ) -> int:
        if not rows:
            return 0
        rest_raw = uuid_to_raw16(restaurant_id)
        inserted = 0
        with self._ctx(restaurant_id, session_id) as conn:
            with conn.cursor() as cur:
                for row in rows:
                    cur.execute(
                        """
                        INSERT INTO RIP_OWNER.v_sales_unified (
                            id, restaurant_id, branch_name, order_ref, deterministic_hash,
                            business_date, sold_at, item_name, category, quantity,
                            unit_price, total_sales, cost, original_currency,
                            exchange_rate, base_unit_price, base_total_sales, base_cost,
                            staff_name, source_channel, extra_data
                        ) VALUES (
                            :sid, :rid, :bname, :oref, :dhash,
                            :bdate, :sat, :iname, :cat, :qty,
                            :up, :ts, :cost, :cur,
                            :fx, :bup, :bts, :bcost,
                            :staff, :src, :extra
                        )
                        """,
                        {
                            "sid": uuid_to_raw16(uuid7()),
                            "rid": rest_raw,
                            "bname": row.branch_name,
                            "oref": row.order_ref,
                            "dhash": row.deterministic_hash,
                            "bdate": row.business_date,
                            "sat": row.sold_at,
                            "iname": row.item_name,
                            "cat": row.category,
                            "qty": row.quantity,
                            "up": row.unit_price,
                            "ts": row.total_sales,
                            "cost": row.cost,
                            "cur": row.original_currency,
                            "fx": row.exchange_rate,
                            "bup": row.base_unit_price,
                            "bts": row.base_total_sales,
                            "bcost": row.base_cost,
                            "staff": row.staff_name,
                            "src": "import",
                            "extra": row.extra_data_json,
                        },
                    )
                    inserted += 1
            conn.commit()
        return inserted

    def insert_data_quality_issues(
        self,
        restaurant_id: UUID,
        job_id: UUID | None,
        issues: list[DataQualityIssueRecord],
        *,
        session_id: UUID | None = None,
    ) -> None:
        if not issues:
            return
        rest_raw = uuid_to_raw16(restaurant_id)
        job_raw = uuid_to_raw16(job_id) if job_id else None
        with self._ctx(restaurant_id, session_id) as conn:
            with conn.cursor() as cur:
                for iss in issues:
                    cur.execute(
                        """
                        INSERT INTO RIP_OWNER.v_data_quality_issues (
                            id, restaurant_id, ingestion_job_id, row_number,
                            issue_code, severity, raw_row_json, message_ar, message_en
                        ) VALUES (
                            :did, :rid, :jid, :rnum, :code, :sev, :rjson, :mar, :men
                        )
                        """,
                        {
                            "did": uuid_to_raw16(uuid7()),
                            "rid": rest_raw,
                            "jid": job_raw,
                            "rnum": iss.row_number,
                            "code": iss.issue_code,
                            "sev": iss.severity,
                            "rjson": json.dumps(iss.raw_row, ensure_ascii=False),
                            "mar": iss.message_ar[:500],
                            "men": iss.message_en[:500],
                        },
                    )
            conn.commit()

    def list_data_quality_issues(
        self, session_id: UUID, job_id: UUID, limit: int, offset: int
    ) -> list[DataQualityIssueItem]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, ingestion_job_id, row_number, issue_code, severity,
                           message_ar, message_en, raw_row_json, resolved_at, created_at
                    FROM RIP_OWNER.v_data_quality_issues
                    WHERE ingestion_job_id = :jid
                    ORDER BY row_number ASC
                    OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                    """,
                    {"jid": uuid_to_raw16(job_id), "off": offset, "lim": limit},
                )
                return [self._map_issue_row(r) for r in cur.fetchall()]

    def get_unresolved_fx_issues(
        self, session_id: UUID, job_id: UUID
    ) -> list[DataQualityIssueItem]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, ingestion_job_id, row_number, issue_code, severity,
                           message_ar, message_en, raw_row_json, resolved_at, created_at
                    FROM RIP_OWNER.v_data_quality_issues
                    WHERE ingestion_job_id = :jid
                      AND issue_code = 'MISSING_FX_RATE'
                      AND resolved_at IS NULL
                    ORDER BY row_number ASC
                    """,
                    {"jid": uuid_to_raw16(job_id)},
                )
                return [self._map_issue_row(r) for r in cur.fetchall()]

    def _map_issue_row(self, row: tuple[Any, ...]) -> DataQualityIssueItem:
        raw_json = row[7].read() if hasattr(row[7], "read") else row[7]
        return DataQualityIssueItem(
            id=raw16_to_uuid(row[0]),
            ingestion_job_id=raw16_to_uuid(row[1]) if row[1] else None,
            row_number=int(row[2]),
            issue_code=str(row[3]),
            severity=row[4],
            message_ar=str(row[5]),
            message_en=str(row[6]),
            raw_row=json.loads(str(raw_json)) if raw_json else None,
            resolved_at=row[8],
            created_at=row[9],
        )

    def mark_issue_resolved(self, session_id: UUID, issue_id: UUID) -> None:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE RIP_OWNER.v_data_quality_issues "
                    "SET resolved_at = SYSTIMESTAMP, updated_at = SYSTIMESTAMP "
                    "WHERE id = :iid",
                    {"iid": uuid_to_raw16(issue_id)},
                )
            conn.commit()

    # --- Stage 4B ---

    def upsert_inventory_item(
        self,
        *,
        session_id: UUID | None,
        restaurant_id: UUID,
        item_name: str,
        unit: str,
        current_qty: Decimal,
        reorder_threshold: Decimal,
        last_cost: Decimal | None,
        source_channel: str,
        reference_id: UUID | None = None,
    ) -> InventoryItemResponse:
        pid = self.resolve_or_create_product(restaurant_id, item_name, session_id=session_id)
        rest_raw = uuid_to_raw16(restaurant_id)
        with self._ctx(restaurant_id, session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, current_qty FROM RIP_OWNER.v_inventory "
                    "WHERE product_id = :pid FETCH FIRST 1 ROWS ONLY",
                    {"pid": uuid_to_raw16(pid)},
                )
                row = cur.fetchone()
                if row:
                    inv_id = raw16_to_uuid(row[0])
                    prev_qty = Decimal(str(row[1]))
                    delta = current_qty - prev_qty
                    cur.execute(
                        """
                        UPDATE RIP_OWNER.v_inventory
                        SET item_name = :iname, unit = :unit, current_qty = :qty,
                            reorder_threshold = :thr, last_cost = COALESCE(:lcost, last_cost),
                            updated_at = SYSTIMESTAMP
                        WHERE id = :iid
                        """,
                        {
                            "iname": item_name[:200],
                            "unit": unit[:50],
                            "qty": current_qty,
                            "thr": reorder_threshold,
                            "lcost": last_cost,
                            "iid": row[0],
                        },
                    )
                else:
                    inv_id = uuid7()
                    delta = current_qty
                    cur.execute(
                        """
                        INSERT INTO RIP_OWNER.v_inventory (
                            id, restaurant_id, product_id, item_name, unit,
                            current_qty, reorder_threshold, last_cost
                        ) VALUES (:iid, :rid, :pid, :iname, :unit, :qty, :thr, :lcost)
                        """,
                        {
                            "iid": uuid_to_raw16(inv_id),
                            "rid": rest_raw,
                            "pid": uuid_to_raw16(pid),
                            "iname": item_name[:200],
                            "unit": unit[:50],
                            "qty": current_qty,
                            "thr": reorder_threshold,
                            "lcost": last_cost,
                        },
                    )
                mov_type = (
                    "import"
                    if source_channel == "import"
                    else ("api_sync" if source_channel == "api" else "adjustment")
                )
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_inventory_movements (
                        id, restaurant_id, inventory_id, product_id, movement_type,
                        qty_delta, balance_after, unit_cost, source_channel, reference_id
                    ) VALUES (
                        :mid, :rid, :iid, :pid, :mtype, :delta, :bal, :ucost, :src, :ref
                    )
                    """,
                    {
                        "mid": uuid_to_raw16(uuid7()),
                        "rid": rest_raw,
                        "iid": uuid_to_raw16(inv_id),
                        "pid": uuid_to_raw16(pid),
                        "mtype": mov_type,
                        "delta": delta,
                        "bal": current_qty,
                        "ucost": last_cost,
                        "src": source_channel,
                        "ref": uuid_to_raw16(reference_id) if reference_id else None,
                    },
                )
            conn.commit()
        return InventoryItemResponse(
            id=inv_id,
            item_name=item_name,
            normalized_name=normalize_product_name(item_name),
            unit=unit,
            current_qty=current_qty,
            reorder_threshold=reorder_threshold,
            last_cost=last_cost,
            alert_active=reorder_threshold > 0 and current_qty <= reorder_threshold,
        )

    def list_inventory_items(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[InventoryItemResponse]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, item_name, unit, current_qty, reorder_threshold,
                           last_cost, alert_active
                    FROM RIP_OWNER.v_inventory
                    ORDER BY item_name ASC
                    OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
                    """,
                    {"off": offset, "lim": limit},
                )
                return [
                    InventoryItemResponse(
                        id=raw16_to_uuid(r[0]),
                        item_name=str(r[1]),
                        normalized_name=normalize_product_name(str(r[1])),
                        unit=str(r[2]),
                        current_qty=Decimal(str(r[3])),
                        reorder_threshold=Decimal(str(r[4])),
                        last_cost=to_money(Decimal(str(r[5]))) if r[5] is not None else None,
                        alert_active=bool(r[6]),
                    )
                    for r in cur.fetchall()
                ]

    def add_product_cost(
        self,
        *,
        session_id: UUID | None,
        restaurant_id: UUID,
        item_name: str,
        unit_cost: Decimal,
        effective_date: date,
        source_channel: str,
    ) -> ProductCostResponse:
        pid = self.resolve_or_create_product(restaurant_id, item_name, session_id=session_id)
        cid = uuid7()
        with self._ctx(restaurant_id, session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_product_costs (
                        id, restaurant_id, product_id, unit_cost, effective_date, source_channel
                    ) VALUES (:cid, :rid, :pid, :ucost, :edate, :src)
                    """,
                    {
                        "cid": uuid_to_raw16(cid),
                        "rid": uuid_to_raw16(restaurant_id),
                        "pid": uuid_to_raw16(pid),
                        "ucost": to_money(unit_cost),
                        "edate": effective_date,
                        "src": source_channel,
                    },
                )
            conn.commit()
        return ProductCostResponse(
            id=cid,
            product_id=pid,
            item_name=item_name,
            unit_cost=to_money(unit_cost),
            effective_date=effective_date,
            source_channel=source_channel,
        )

    def create_expense(
        self,
        *,
        session_id: UUID | None,
        restaurant_id: UUID,
        expense_date: date,
        category: str,
        description: str | None,
        amount: Decimal,
        currency: str,
        exchange_rate: Decimal,
        base_amount: Decimal,
        source_channel: str,
        external_id: str | None,
    ) -> ExpenseResponse | None:
        eid = uuid7()
        with self._ctx(restaurant_id, session_id) as conn:
            with conn.cursor() as cur:
                if external_id:
                    cur.execute(
                        "SELECT COUNT(*) FROM RIP_OWNER.v_expenses WHERE external_id = :ext",
                        {"ext": external_id},
                    )
                    if int(cur.fetchone()[0]) > 0:
                        return None
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_expenses (
                        id, restaurant_id, expense_date, category, description,
                        amount, original_currency, exchange_rate, base_amount,
                        source_channel, external_id
                    ) VALUES (
                        :eid, :rid, :edate, :cat, :descr,
                        :amt, :cur, :fx, :bamt, :src, :ext
                    )
                    """,
                    {
                        "eid": uuid_to_raw16(eid),
                        "rid": uuid_to_raw16(restaurant_id),
                        "edate": expense_date,
                        "cat": category[:120],
                        "descr": description[:500] if description else None,
                        "amt": to_money(amount),
                        "cur": currency,
                        "fx": exchange_rate,
                        "bamt": to_money(base_amount),
                        "src": source_channel,
                        "ext": external_id,
                    },
                )
            conn.commit()
        return ExpenseResponse(
            id=eid,
            expense_date=expense_date,
            category=category,
            description=description,
            amount=to_money(amount),
            original_currency=currency,
            exchange_rate=exchange_rate,
            base_amount=to_money(base_amount),
            source_channel=source_channel,
        )

    def create_purchase_invoice(
        self,
        *,
        session_id: UUID | None,
        restaurant_id: UUID,
        invoice_number: str,
        supplier_name: str | None,
        invoice_date: date,
        currency: str,
        exchange_rate: Decimal,
        items: list[PurchaseInvoiceLineInput],
        post_immediately: bool,
        source_channel: str,
        external_id: str | None,
    ) -> PurchaseInvoiceResponse | None:
        pi_id = uuid7()
        rest_raw = uuid_to_raw16(restaurant_id)
        total_amount = to_money(
            sum((to_money(it.quantity * it.unit_cost) for it in items), Decimal("0"))
        )
        base_total = to_money(total_amount * exchange_rate)
        status: str = "posted" if post_immediately else "draft"

        with self._ctx(restaurant_id, session_id) as conn:
            with conn.cursor() as cur:
                if external_id:
                    cur.execute(
                        "SELECT COUNT(*) FROM RIP_OWNER.v_purchase_invoices "
                        "WHERE external_id = :ext",
                        {"ext": external_id},
                    )
                    if int(cur.fetchone()[0]) > 0:
                        return None
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_purchase_invoices (
                        id, restaurant_id, invoice_number, supplier_name, invoice_date,
                        total_amount, original_currency, exchange_rate, base_total_amount,
                        status, posted_at, external_id
                    ) VALUES (
                        :piid, :rid, :inum, :sup, :idate,
                        :tot, :cur, :fx, :btot, :st, :pat, :ext
                    )
                    """,
                    {
                        "piid": uuid_to_raw16(pi_id),
                        "rid": rest_raw,
                        "inum": invoice_number[:100],
                        "sup": supplier_name[:200] if supplier_name else None,
                        "idate": invoice_date,
                        "tot": total_amount,
                        "cur": currency,
                        "fx": exchange_rate,
                        "btot": base_total,
                        "st": status,
                        "pat": datetime.now(UTC) if post_immediately else None,
                        "ext": external_id,
                    },
                )
                for line in items:
                    pid = self.resolve_or_create_product(
                        restaurant_id, line.item_name, session_id=session_id
                    )
                    line_total = to_money(line.quantity * line.unit_cost)
                    cur.execute(
                        """
                        INSERT INTO RIP_OWNER.v_purchase_invoice_items (
                            id, restaurant_id, purchase_invoice_id, product_id,
                            item_name, quantity, unit_cost, line_total
                        ) VALUES (:liid, :rid, :piid, :pid, :iname, :qty, :ucost, :ltot)
                        """,
                        {
                            "liid": uuid_to_raw16(uuid7()),
                            "rid": rest_raw,
                            "piid": uuid_to_raw16(pi_id),
                            "pid": uuid_to_raw16(pid),
                            "iname": line.item_name[:200],
                            "qty": line.quantity,
                            "ucost": to_money(line.unit_cost),
                            "ltot": line_total,
                        },
                    )
                    if post_immediately:
                        base_ucost = to_money(line.unit_cost * exchange_rate)
                        # Update inventory balance and log movement (ETL-20, ETL-23)
                        cur.execute(
                            "SELECT id, current_qty FROM RIP_OWNER.v_inventory "
                            "WHERE product_id = :pid FETCH FIRST 1 ROWS ONLY",
                            {"pid": uuid_to_raw16(pid)},
                        )
                        inv_row = cur.fetchone()
                        if inv_row:
                            inv_id = raw16_to_uuid(inv_row[0])
                            new_qty = Decimal(str(inv_row[1])) + line.quantity
                            cur.execute(
                                "UPDATE RIP_OWNER.v_inventory SET current_qty = :qty, "
                                "last_cost = :lcost, updated_at = SYSTIMESTAMP WHERE id = :iid",
                                {"qty": new_qty, "lcost": base_ucost, "iid": inv_row[0]},
                            )
                        else:
                            inv_id = uuid7()
                            new_qty = line.quantity
                            cur.execute(
                                """
                                INSERT INTO RIP_OWNER.v_inventory (
                                    id, restaurant_id, product_id, item_name, unit,
                                    current_qty, reorder_threshold, last_cost
                                ) VALUES (:iid, :rid, :pid, :iname, N'unit', :qty, 0, :lcost)
                                """,
                                {
                                    "iid": uuid_to_raw16(inv_id),
                                    "rid": rest_raw,
                                    "pid": uuid_to_raw16(pid),
                                    "iname": line.item_name[:200],
                                    "qty": new_qty,
                                    "lcost": base_ucost,
                                },
                            )
                        cur.execute(
                            """
                            INSERT INTO RIP_OWNER.v_inventory_movements (
                                id, restaurant_id, inventory_id, product_id, movement_type,
                                qty_delta, balance_after, unit_cost, source_channel, reference_id
                            ) VALUES (
                                :mid, :rid, :iid, :pid, 'purchase', :delta, :bal,
                                :ucost, 'purchase', :ref
                            )
                            """,
                            {
                                "mid": uuid_to_raw16(uuid7()),
                                "rid": rest_raw,
                                "iid": uuid_to_raw16(inv_id),
                                "pid": uuid_to_raw16(pid),
                                "delta": line.quantity,
                                "bal": new_qty,
                                "ucost": base_ucost,
                                "ref": uuid_to_raw16(pi_id),
                            },
                        )
                        cur.execute(
                            """
                            INSERT INTO RIP_OWNER.v_product_costs (
                                id, restaurant_id, product_id, unit_cost,
                                effective_date, source_channel
                            ) VALUES (:cid, :rid, :pid, :ucost, :edate, 'purchase')
                            """,
                            {
                                "cid": uuid_to_raw16(uuid7()),
                                "rid": rest_raw,
                                "pid": uuid_to_raw16(pid),
                                "ucost": base_ucost,
                                "edate": invoice_date,
                            },
                        )
            conn.commit()
        return PurchaseInvoiceResponse(
            id=pi_id,
            invoice_number=invoice_number,
            supplier_name=supplier_name,
            invoice_date=invoice_date,
            total_amount=total_amount,
            base_total_amount=base_total,
            original_currency=currency,
            status="posted" if post_immediately else "draft",
            items_count=len(items),
        )

    # --- Stage 5 ---

    def list_sales_for_period(
        self, session_id: UUID, start_date: date, end_date: date
    ) -> list[SaleAnalyticsRow]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT business_date, sold_at, item_name, category, quantity,
                           unit_price, total_sales, cost, base_total_sales, base_cost, product_id
                    FROM RIP_OWNER.v_sales_unified
                    WHERE business_date BETWEEN :sd AND :ed
                    ORDER BY business_date ASC, sold_at ASC
                    """,
                    {"sd": start_date, "ed": end_date},
                )
                out: list[SaleAnalyticsRow] = []
                for r in cur.fetchall():
                    bdate = r[0].date() if isinstance(r[0], datetime) else r[0]
                    out.append(
                        SaleAnalyticsRow(
                            business_date=bdate,
                            sold_at=r[1],
                            item_name=str(r[2]),
                            category=str(r[3]) if r[3] is not None else None,
                            quantity=Decimal(str(r[4])),
                            unit_price=to_money(Decimal(str(r[5]))),
                            total_sales=to_money(Decimal(str(r[6]))),
                            cost=to_money(Decimal(str(r[7]))) if r[7] is not None else None,
                            base_total_sales=to_money(Decimal(str(r[8]))),
                            base_cost=to_money(Decimal(str(r[9]))) if r[9] is not None else None,
                            product_id=raw16_to_uuid(r[10]) if r[10] else None,
                        )
                    )
                return out

    def list_product_costs(self, session_id: UUID) -> list[ProductCostEntry]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT product_id, unit_cost, effective_date
                    FROM RIP_OWNER.v_product_costs
                    ORDER BY effective_date DESC
                    """
                )
                return [
                    ProductCostEntry(
                        product_id=raw16_to_uuid(r[0]),
                        unit_cost=to_money(Decimal(str(r[1]))),
                        effective_date=r[2].date() if isinstance(r[2], datetime) else r[2],
                    )
                    for r in cur.fetchall()
                ]
