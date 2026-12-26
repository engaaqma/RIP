"""Stage 4A & 4B comprehensive ETL, security, worker, and 3-channel tests."""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import openpyxl
import pytest
from fastapi.testclient import TestClient

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.core.security import PasswordService, hash_sha256
from ai_service_fastapi.app.db.etl_repository import (
    IngestionJobRecord,
    ProductCostEntry,
    RestaurantSettingsRecord,
    SaleAnalyticsRow,
    UploadedFileRecord,
)
from ai_service_fastapi.app.db.repository import IntegrationClientRecord, SessionPrincipal
from ai_service_fastapi.app.main import create_app
from ai_service_fastapi.app.schemas.canonical_schema import (
    DatasetType,
    evaluate_sales_feature_gating,
    sanitize_extra_data,
)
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
from ai_service_fastapi.app.services.column_mapper import (
    normalize_product_name,
    parse_tabular_file,
    suggest_column_mappings,
)
from ai_service_fastapi.app.services.data_cleaner import (
    DataQualityIssueRecord,
    analyze_date_order,
    clean_sales_chunk,
)
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore
from ai_service_fastapi.app.services.storage_backend import LocalStorageBackend
from ai_service_fastapi.app.services.upload_security import (
    sanitize_formula_injection,
    validate_upload_file,
)
from ai_service_fastapi.app.workers.ingestion_worker import (
    assert_valid_transition,
    run_ingestion_job_sync,
)
from tests.security.test_auth_and_rbac import (
    FakeRedis,
)
from tests.security.test_auth_and_rbac import (
    InMemoryAuthRepository as FakeAuthRepository,
)

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class _MovementRecord:
    inventory_id: UUID
    qty_delta: Decimal
    balance_after: Decimal
    source_channel: str


class FakeETLRepository:
    """In-memory tenant-isolated ETL & Stage 4B repository for deterministic tests."""

    def __init__(self, auth_repo: FakeAuthRepository) -> None:
        self.auth_repo = auth_repo
        self.settings_by_rest: dict[UUID, RestaurantSettingsRecord] = {}
        self.files: dict[UUID, UploadedFileRecord] = {}
        self.jobs: dict[UUID, IngestionJobRecord] = {}
        self.mappings: dict[UUID, ColumnMappingProfileItem] = {}
        self.mapping_rest: dict[UUID, UUID] = {}
        self.fx_rates: dict[UUID, dict[tuple[str, str, date], Decimal]] = {}
        self.sales: dict[UUID, list[SaleAnalyticsRow]] = {}
        self.sales_hashes: dict[UUID, set[str]] = {}
        self.issues: dict[UUID, list[DataQualityIssueItem]] = {}
        self.products: dict[tuple[UUID, str], UUID] = {}
        self.aliases: dict[tuple[UUID, str], UUID] = {}
        self.inventory: dict[tuple[UUID, str], InventoryItemResponse] = {}
        self.movements: dict[UUID, list[_MovementRecord]] = {}
        self.product_costs: dict[UUID, list[ProductCostEntry]] = {}
        self.expenses: dict[UUID, list[ExpenseResponse]] = {}
        self.expense_ext_ids: set[tuple[UUID, str]] = set()
        self.invoices: dict[UUID, list[PurchaseInvoiceResponse]] = {}
        self.invoice_ext_ids: set[tuple[UUID, str]] = set()
        self._rest_currency_defaults: dict[UUID, str] = {}

    def _p(self, session_id: UUID) -> SessionPrincipal:
        return self.auth_repo.validate_session_and_get_principal(session_id)

    def get_restaurant_settings(self, session_id: UUID) -> RestaurantSettingsRecord:
        p = self._p(session_id)
        assert p.active_restaurant_id is not None
        return self.get_restaurant_settings_for_job(p.active_restaurant_id)

    def get_restaurant_settings_for_job(self, restaurant_id: UUID) -> RestaurantSettingsRecord:
        return self.settings_by_rest.get(
            restaurant_id,
            RestaurantSettingsRecord(
                restaurant_id=restaurant_id,
                timezone="Asia/Aden",
                cutoff_hour=4,
                base_currency=self._rest_currency_defaults.get(restaurant_id, "YER"),
            ),
        )

    def check_duplicate_file_sha256(self, session_id: UUID, file_sha256: str) -> bool:
        p = self._p(session_id)
        return any(
            f.restaurant_id == p.active_restaurant_id and f.file_sha256 == file_sha256
            for f in self.files.values()
        )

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
        fid = uuid7()
        jid = uuid7()
        self.files[fid] = UploadedFileRecord(
            id=fid,
            restaurant_id=restaurant_id,
            dataset_type=dataset_type,
            original_filename=original_filename,
            storage_key=storage_key,
            file_sha256=file_sha256,
            file_size_bytes=file_size_bytes,
            row_count=row_count,
            expires_at=expires_at,
            purged_at=None,
        )
        self.jobs[jid] = IngestionJobRecord(
            id=jid,
            restaurant_id=restaurant_id,
            uploaded_file_id=fid,
            dataset_type=dataset_type,
            status=status,
            total_rows=total_rows,
            processed_rows=0,
            accepted_rows=0,
            rejected_rows=0,
            held_fx_rows=0,
            duplicate_rows=0,
            last_checkpoint_row=0,
            cancel_requested=False,
            date_order_preference="AUTO",
            mapping_profile_id=mapping_profile_id,
            preview_json=preview_rows_json,
            summary_json=None,
            error_code=None,
            error_message=None,
            created_at=datetime.now(UTC),
            completed_at=None,
        )
        return fid, jid

    def get_job(self, session_id: UUID, job_id: UUID) -> IngestionJobRecord | None:
        p = self._p(session_id)
        job = self.jobs.get(job_id)
        if job is None or job.restaurant_id != p.active_restaurant_id:
            return None
        return job

    def get_job_for_worker(
        self, restaurant_id: UUID, job_id: UUID
    ) -> tuple[IngestionJobRecord, UploadedFileRecord] | None:
        job = self.jobs.get(job_id)
        if job is None or job.restaurant_id != restaurant_id:
            return None
        return job, self.files[job.uploaded_file_id]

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
        job = self.jobs[job_id]
        assert job.restaurant_id == restaurant_id
        job.status = status
        if processed_rows is not None:
            job.processed_rows = processed_rows
        if accepted_rows is not None:
            job.accepted_rows = accepted_rows
        if rejected_rows is not None:
            job.rejected_rows = rejected_rows
        if held_fx_rows is not None:
            job.held_fx_rows = held_fx_rows
        if duplicate_rows is not None:
            job.duplicate_rows = duplicate_rows
        if last_checkpoint_row is not None:
            job.last_checkpoint_row = last_checkpoint_row
        if summary_json is not None:
            job.summary_json = summary_json
        if error_code is not None:
            job.error_code = error_code
        if error_message is not None:
            job.error_message = error_message
        if completed_at is not None:
            job.completed_at = completed_at

    def confirm_job_mapping(
        self,
        *,
        session_id: UUID,
        job_id: UUID,
        date_order_preference: DateOrderPref,
        mapping_profile_id: UUID,
    ) -> None:
        job = self.get_job(session_id, job_id)
        assert job is not None
        job.status = "validating"
        job.date_order_preference = date_order_preference
        job.mapping_profile_id = mapping_profile_id

    def request_job_cancel(self, session_id: UUID, job_id: UUID) -> bool:
        job = self.get_job(session_id, job_id)
        if job is None or job.status in {"completed", "failed", "cancelled"}:
            return False
        job.cancel_requested = True
        return True

    def find_mapping_by_fingerprint(
        self, session_id: UUID, dataset_type: DatasetType, fingerprint: str
    ) -> ColumnMappingProfileItem | None:
        p = self._p(session_id)
        for mid, prof in self.mappings.items():
            if (
                self.mapping_rest[mid] == p.active_restaurant_id
                and prof.dataset_type == dataset_type
                and prof.header_fingerprint == fingerprint
            ):
                return prof
        return None

    def get_mapping_by_id(
        self, restaurant_id: UUID, mapping_id: UUID, *, for_job: bool = False
    ) -> ColumnMappingProfileItem | None:
        if self.mapping_rest.get(mapping_id) != restaurant_id:
            return None
        return self.mappings.get(mapping_id)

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
        self._p(session_id)
        mid = uuid7()
        item = ColumnMappingProfileItem(
            id=mid,
            dataset_type=dataset_type,
            profile_name=profile_name,
            header_fingerprint=header_fingerprint,
            mapping=mapping,
            is_default=is_default,
            created_at=datetime.now(UTC),
        )
        self.mappings[mid] = item
        self.mapping_rest[mid] = restaurant_id
        return item

    def list_mapping_profiles(
        self, session_id: UUID, dataset_type: DatasetType | None, limit: int, offset: int
    ) -> list[ColumnMappingProfileItem]:
        p = self._p(session_id)
        items = [
            prof
            for mid, prof in self.mappings.items()
            if self.mapping_rest[mid] == p.active_restaurant_id
            and (dataset_type is None or prof.dataset_type == dataset_type)
        ]
        return items[offset : offset + limit]

    def export_mapping_profile(
        self, session_id: UUID, mapping_id: UUID
    ) -> ColumnMappingProfileItem | None:
        p = self._p(session_id)
        if self.mapping_rest.get(mapping_id) != p.active_restaurant_id:
            return None
        return self.mappings.get(mapping_id)

    def get_fx_rates_map(
        self, restaurant_id: UUID, *, session_id: UUID | None = None
    ) -> dict[tuple[str, str, date], Decimal]:
        return dict(self.fx_rates.get(restaurant_id, {}))

    def get_existing_sales_hashes(self, restaurant_id: UUID) -> set[str]:
        return set(self.sales_hashes.get(restaurant_id, set()))

    def resolve_or_create_product(
        self,
        restaurant_id: UUID,
        item_name: str,
        category: str | None = None,
        *,
        session_id: UUID | None = None,
    ) -> UUID:
        norm = normalize_product_name(item_name)
        if (restaurant_id, norm) in self.aliases:
            return self.aliases[(restaurant_id, norm)]
        if (restaurant_id, norm) in self.products:
            return self.products[(restaurant_id, norm)]
        pid = uuid7()
        self.products[(restaurant_id, norm)] = pid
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
        pid = self.resolve_or_create_product(restaurant_id, canonical_name, category)
        self.aliases[(restaurant_id, normalize_product_name(alias_name))] = pid
        return ProductAliasResponse(
            id=uuid7(),
            product_id=pid,
            canonical_name=canonical_name,
            alias_name=alias_name,
        )

    def insert_sales_chunk(
        self, restaurant_id: UUID, rows: list[Any], *, session_id: UUID | None = None
    ) -> int:
        bucket = self.sales.setdefault(restaurant_id, [])
        hashes = self.sales_hashes.setdefault(restaurant_id, set())
        for r in rows:
            pid = self.resolve_or_create_product(restaurant_id, r.item_name, r.category)
            bucket.append(
                SaleAnalyticsRow(
                    business_date=r.business_date,
                    sold_at=r.sold_at,
                    item_name=r.item_name,
                    category=r.category,
                    quantity=r.quantity,
                    unit_price=r.unit_price,
                    total_sales=r.total_sales,
                    cost=r.cost,
                    base_total_sales=r.base_total_sales,
                    base_cost=r.base_cost,
                    product_id=pid,
                )
            )
            hashes.add(r.deterministic_hash)
        return len(rows)

    def insert_data_quality_issues(
        self,
        restaurant_id: UUID,
        job_id: UUID | None,
        issues: list[DataQualityIssueRecord],
        *,
        session_id: UUID | None = None,
    ) -> None:
        bucket = self.issues.setdefault(restaurant_id, [])
        for iss in issues:
            bucket.append(
                DataQualityIssueItem(
                    id=uuid7(),
                    ingestion_job_id=job_id,
                    row_number=iss.row_number,
                    issue_code=iss.issue_code,
                    severity=iss.severity,  # type: ignore[arg-type]
                    message_ar=iss.message_ar,
                    message_en=iss.message_en,
                    raw_row=iss.raw_row,
                    resolved_at=None,
                    created_at=datetime.now(UTC),
                )
            )

    def list_data_quality_issues(
        self, session_id: UUID, job_id: UUID, limit: int, offset: int
    ) -> list[DataQualityIssueItem]:
        p = self._p(session_id)
        assert p.active_restaurant_id is not None
        items = [
            i for i in self.issues.get(p.active_restaurant_id, []) if i.ingestion_job_id == job_id
        ]
        return items[offset : offset + limit]

    def get_unresolved_fx_issues(
        self, session_id: UUID, job_id: UUID
    ) -> list[DataQualityIssueItem]:
        p = self._p(session_id)
        assert p.active_restaurant_id is not None
        return [
            i
            for i in self.issues.get(p.active_restaurant_id, [])
            if i.ingestion_job_id == job_id
            and i.issue_code == "MISSING_FX_RATE"
            and i.resolved_at is None
        ]

    def mark_issue_resolved(self, session_id: UUID, issue_id: UUID) -> None:
        p = self._p(session_id)
        assert p.active_restaurant_id is not None
        for i in self.issues.get(p.active_restaurant_id, []):
            if i.id == issue_id:
                i.resolved_at = datetime.now(UTC)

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
        norm = normalize_product_name(item_name)
        existing = self.inventory.get((restaurant_id, norm))
        prev_qty = existing.current_qty if existing else Decimal("0")
        inv_id = existing.id if existing else uuid7()
        item = InventoryItemResponse(
            id=inv_id,
            item_name=item_name,
            normalized_name=norm,
            unit=unit,
            current_qty=current_qty,
            reorder_threshold=reorder_threshold,
            last_cost=last_cost,
            alert_active=reorder_threshold > 0 and current_qty <= reorder_threshold,
        )
        self.inventory[(restaurant_id, norm)] = item
        self.movements.setdefault(restaurant_id, []).append(
            _MovementRecord(
                inventory_id=inv_id,
                qty_delta=current_qty - prev_qty,
                balance_after=current_qty,
                source_channel=source_channel,
            )
        )
        return item

    def list_inventory_items(
        self, session_id: UUID, limit: int, offset: int
    ) -> list[InventoryItemResponse]:
        p = self._p(session_id)
        items = [v for (rid, _), v in self.inventory.items() if rid == p.active_restaurant_id]
        return items[offset : offset + limit]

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
        pid = self.resolve_or_create_product(restaurant_id, item_name)
        uc = to_money(unit_cost)
        self.product_costs.setdefault(restaurant_id, []).append(
            ProductCostEntry(product_id=pid, unit_cost=uc, effective_date=effective_date)
        )
        return ProductCostResponse(
            id=uuid7(),
            product_id=pid,
            item_name=item_name,
            unit_cost=uc,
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
        if external_id:
            if (restaurant_id, external_id) in self.expense_ext_ids:
                return None
            self.expense_ext_ids.add((restaurant_id, external_id))
        exp = ExpenseResponse(
            id=uuid7(),
            expense_date=expense_date,
            category=category,
            description=description,
            amount=to_money(amount),
            original_currency=currency,
            exchange_rate=exchange_rate,
            base_amount=to_money(base_amount),
            source_channel=source_channel,
        )
        self.expenses.setdefault(restaurant_id, []).append(exp)
        return exp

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
        if external_id:
            if (restaurant_id, external_id) in self.invoice_ext_ids:
                return None
            self.invoice_ext_ids.add((restaurant_id, external_id))
        total = to_money(sum((to_money(i.quantity * i.unit_cost) for i in items), Decimal("0")))
        inv = PurchaseInvoiceResponse(
            id=uuid7(),
            invoice_number=invoice_number,
            supplier_name=supplier_name,
            invoice_date=invoice_date,
            total_amount=total,
            base_total_amount=to_money(total * exchange_rate),
            original_currency=currency,
            status="posted" if post_immediately else "draft",
            items_count=len(items),
        )
        self.invoices.setdefault(restaurant_id, []).append(inv)
        if post_immediately:
            for line in items:
                norm = normalize_product_name(line.item_name)
                cur_item = self.inventory.get((restaurant_id, norm))
                new_qty = (cur_item.current_qty if cur_item else Decimal("0")) + line.quantity
                base_ucost = to_money(line.unit_cost * exchange_rate)
                self.upsert_inventory_item(
                    session_id=None,
                    restaurant_id=restaurant_id,
                    item_name=line.item_name,
                    unit=cur_item.unit if cur_item else "unit",
                    current_qty=new_qty,
                    reorder_threshold=cur_item.reorder_threshold if cur_item else Decimal("0"),
                    last_cost=base_ucost,
                    source_channel="purchase",
                    reference_id=inv.id,
                )
                self.add_product_cost(
                    session_id=None,
                    restaurant_id=restaurant_id,
                    item_name=line.item_name,
                    unit_cost=base_ucost,
                    effective_date=invoice_date,
                    source_channel="purchase",
                )
        return inv

    def list_sales_for_period(
        self, session_id: UUID, start_date: date, end_date: date
    ) -> list[SaleAnalyticsRow]:
        p = self._p(session_id)
        assert p.active_restaurant_id is not None
        return [
            r
            for r in self.sales.get(p.active_restaurant_id, [])
            if start_date <= r.business_date <= end_date
        ]

    def list_product_costs(self, session_id: UUID) -> list[ProductCostEntry]:
        p = self._p(session_id)
        assert p.active_restaurant_id is not None
        return list(self.product_costs.get(p.active_restaurant_id, []))


def build_stage4_test_client(
    tmp_path: Path,
) -> tuple[
    TestClient,
    FakeAuthRepository,
    FakeETLRepository,
    LocalStorageBackend,
    list[tuple[UUID, UUID]],
]:
    from tests.security.test_auth_and_rbac import _MembershipRow, _RestaurantRow, _UserRow

    settings = Settings(
        jwt_current_kid="v1",
        jwt_secret_v1="test-secret-key-at-least-32-bytes-long!!",
        argon2_time_cost=1,
        argon2_memory_cost=8192,
        argon2_parallelism=1,
        storage_dir=str(tmp_path / "uploads"),
    )
    pwd = PasswordService(settings)
    auth_repo = FakeAuthRepository()
    etl_repo = FakeETLRepository(auth_repo)
    storage = LocalStorageBackend(tmp_path / "uploads")
    dispatched: list[tuple[UUID, UUID]] = []

    rest_id = uuid7()
    auth_repo.restaurants[rest_id] = _RestaurantRow(
        id=rest_id, name_ar="مطعم الأصالة", name_en="AlAsala"
    )

    owner_id = uuid7()
    viewer_id = uuid7()
    admin_id = uuid7()
    auth_repo.users[owner_id] = _UserRow(
        id=owner_id,
        email="owner@test.local",
        full_name="Owner",
        password_hash=pwd.hash_password("OwnerStrong#2026!"),
        is_platform_admin=False,
    )
    auth_repo.users[viewer_id] = _UserRow(
        id=viewer_id,
        email="viewer@test.local",
        full_name="Viewer",
        password_hash=pwd.hash_password("ViewerStrong#2026!"),
        is_platform_admin=False,
    )
    auth_repo.users[admin_id] = _UserRow(
        id=admin_id,
        email="admin@test.local",
        full_name="Admin",
        password_hash=pwd.hash_password("AdminStrong#2026!"),
        is_platform_admin=True,
    )
    auth_repo.memberships.append(
        _MembershipRow(id=uuid7(), restaurant_id=rest_id, user_id=owner_id, role="owner")
    )
    auth_repo.memberships.append(
        _MembershipRow(id=uuid7(), restaurant_id=rest_id, user_id=viewer_id, role="viewer")
    )

    async def _dispatcher(rid: UUID, jid: UUID) -> None:
        dispatched.append((rid, jid))
        run_ingestion_job_sync(repo=etl_repo, storage=storage, restaurant_id=rid, job_id=jid)

    app = create_app(
        settings=settings,
        redis_store=RedisSecurityStore(FakeRedis()),
        auth_repo=auth_repo,
        etl_repo=etl_repo,
        storage_backend=storage,
        job_dispatcher=_dispatcher,
    )
    return TestClient(app), auth_repo, etl_repo, storage, dispatched


def _login_headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200
    tok = r.json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


def test_bilingual_mapper_40_plus_realistic_headers_accuracy() -> None:
    """Verify >= 90% mapping accuracy across 44 realistic Arabic & English POS headers."""
    cases: list[tuple[str, str]] = [
        ("تاريخ الفاتورة", "date"),
        ("التاريخ", "date"),
        ("order_date", "date"),
        ("Sale Date", "date"),
        ("Invoice Date", "date"),
        ("وقت الطلب", "order_time"),
        ("الساعة", "order_time"),
        ("order_time", "order_time"),
        ("اسم الصنف", "item_name"),
        ("اسم المنتج", "item_name"),
        ("product", "item_name"),
        ("Menu Item", "item_name"),
        ("Dish", "item_name"),
        ("الكمية", "quantity"),
        ("العدد", "quantity"),
        ("qty", "quantity"),
        ("Sold Qty", "quantity"),
        ("سعر الوحدة", "unit_price"),
        ("سعر البيع", "unit_price"),
        ("unit_price", "unit_price"),
        ("Selling Price", "unit_price"),
        ("الإجمالي", "total_sales"),
        ("صافي المبيعات", "total_sales"),
        ("net_total", "total_sales"),
        ("Gross Sales", "total_sales"),
        ("التكلفة", "cost"),
        ("سعر التكلفة", "cost"),
        ("unit_cost", "cost"),
        ("COGS", "cost"),
        ("التصنيف", "category"),
        ("القسم", "category"),
        ("category_name", "category"),
        ("المخزون", "stock_qty"),
        ("الرصيد", "stock_qty"),
        ("stock_on_hand", "stock_qty"),
        ("الفرع", "branch"),
        ("اسم الفرع", "branch"),
        ("branch_name", "branch"),
        ("الكاشير", "staff_name"),
        ("اسم الموظف", "staff_name"),
        ("Cashier", "staff_name"),
        ("رقم الفاتورة", "order_ref"),
        ("Order No", "order_ref"),
        ("العملة", "currency"),
    ]
    assert len(cases) >= 40
    correct = 0
    for header, expected in cases:
        sample_val: Any = (
            "2026-12-01"
            if expected == "date"
            else ("13:15" if expected == "order_time" else 10)
        )
        if expected in {"item_name", "category", "branch", "staff_name", "order_ref", "currency"}:
            sample_val = "Test Text"
        mapped = suggest_column_mappings([header], [[sample_val]], dataset_type="sales")
        if mapped[0].target_field == expected:
            correct += 1
    accuracy = correct / len(cases)
    assert accuracy >= 0.90, f"Mapping accuracy {accuracy:.2%} < 90%"

    # Low confidence (< 0.6) stays unmapped
    unknown = suggest_column_mappings(["xyz_random_internal_col"], [["abc"]], dataset_type="sales")
    assert unknown[0].target_field is None
    assert unknown[0].needs_confirmation is True


def test_upload_arabic_xlsx_and_english_csv_end_to_end(tmp_path: Path) -> None:
    """Ingest sample_data Arabic Excel (header at row 4) and English CSV cleanly."""
    client, auth_repo, etl_repo, _, _ = build_stage4_test_client(tmp_path)
    headers = _login_headers(client, "owner@test.local", "OwnerStrong#2026!")

    # 1. Template download (ETL-17)
    tpl = client.get("/api/v1/upload/template", headers=headers)
    assert tpl.status_code == 200
    assert tpl.content[:2] == b"PK"

    # 2. Arabic Excel upload
    ar_bytes = (ROOT / "sample_data" / "restaurant_a_arabic.xlsx").read_bytes()
    xlsx_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    up_ar = client.post(
        "/api/v1/upload?dataset_type=sales",
        headers=headers,
        files={"file": ("restaurant_a_arabic.xlsx", ar_bytes, xlsx_mime)},
    )
    assert up_ar.status_code == 201
    ar_data = up_ar.json()
    assert ar_data["header_row_index"] == 4
    assert len(ar_data["preview_rows"]) == 6

    ar_map = {s["source_column"]: s["target_field"] for s in ar_data["mapping_suggestions"]}
    conf_ar = client.post(
        f"/api/v1/upload/jobs/{ar_data['job_id']}/confirm-mapping",
        headers=headers,
        json={"mapping": ar_map, "date_order_preference": "DMY", "save_profile_name": "POS Arabic"},
    )
    assert conf_ar.status_code == 200
    assert conf_ar.json()["status"] == "completed"
    assert conf_ar.json()["accepted_rows"] == 6

    # Duplicate SHA-256 rejected with 409 (ETL-10)
    dup = client.post(
        "/api/v1/upload?dataset_type=sales",
        headers=headers,
        files={"file": ("restaurant_a_arabic.xlsx", ar_bytes, "application/octet-stream")},
    )
    assert dup.status_code == 409
    assert dup.json()["code"] == "DUPLICATE_FILE"

    # 3. English CSV upload
    en_bytes = (ROOT / "sample_data" / "restaurant_b_english.csv").read_bytes()
    up_en = client.post(
        "/api/v1/upload?dataset_type=sales",
        headers=headers,
        files={"file": ("restaurant_b_english.csv", en_bytes, "text/csv")},
    )
    assert up_en.status_code == 201
    en_data = up_en.json()
    en_map = {s["source_column"]: s["target_field"] for s in en_data["mapping_suggestions"]}
    conf_en = client.post(
        f"/api/v1/upload/jobs/{en_data['job_id']}/confirm-mapping",
        headers=headers,
        json={"mapping": en_map, "date_order_preference": "DMY", "set_as_default": True},
    )
    assert conf_en.status_code == 200
    assert conf_en.json()["accepted_rows"] == 5

    # Verify business day cutoff for 01:30 & 02:15 AM (ETL-12)
    rest_id = next(iter(auth_repo.restaurants.keys()))
    all_sales = etl_repo.sales[rest_id]
    assert len(all_sales) == 11
    maasoub = next(s for s in all_sales if s.item_name == "معصوب ملكي")
    assert maasoub.business_date == date(2026, 12, 1)  # 01:30 belongs to 2026-12-01!
    fries = next(s for s in all_sales if s.item_name == "Spicy Fries")
    assert fries.business_date == date(2026, 12, 1)  # 02:15 belongs to 2026-12-01!

    # Export / import mapping profile (ETL-07)
    profs = client.get("/api/v1/column-mappings", headers=headers).json()
    assert len(profs) >= 2
    exported = client.get(f"/api/v1/column-mappings/{profs[0]['id']}/export", headers=headers)
    assert exported.status_code == 200
    imported = client.post(
        "/api/v1/column-mappings/import",
        headers=headers,
        json={
            "dataset_type": "sales",
            "profile_name": "Imported Profile",
            "header_fingerprint": "f" * 64,
            "mapping": ar_map,
        },
    )
    assert imported.status_code == 201


def test_upload_security_xls_zipbomb_corrupt_formula_and_pii(tmp_path: Path) -> None:
    """Verify ETL-14 upload defenses and DB-09 PII stripping."""
    # Legacy .xls rejected with clear Arabic instruction
    with pytest.raises(AppError) as exc_xls:
        validate_upload_file("old_report.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1payload")
    assert exc_xls.value.code == "UNSUPPORTED_XLS_FORMAT"
    assert "xlsx" in exc_xls.value.message_ar

    # Corrupt xlsx rejected
    with pytest.raises(AppError) as exc_corrupt:
        validate_upload_file("bad.xlsx", b"PK\x03\x04not_a_real_zip")
    assert exc_corrupt.value.code == "CORRUPT_FILE"

    # Fake CSV (executable MZ signature) rejected
    with pytest.raises(AppError) as exc_fake:
        validate_upload_file("evil.csv", b"MZ\x90\x00binary_exe")
    assert exc_fake.value.code == "INVALID_FILE_SIGNATURE"

    # Zip-bomb detection (high compression ratio on large entry)
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/big.xml", b"0" * (2 * 1024 * 1024))
    with pytest.raises(AppError) as exc_bomb:
        validate_upload_file("bomb.xlsx", zbuf.getvalue(), max_compression_ratio=5.0)
    assert exc_bomb.value.code == "ZIP_BOMB_DETECTED"

    # Formula injection neutralization
    assert sanitize_formula_injection("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_formula_injection("+SUM(A1)") == "'+SUM(A1)"
    assert sanitize_formula_injection("Normal Shawarma") == "Normal Shawarma"

    # DB-09 extra_data PII scrubbing & size bound
    scrubbed = sanitize_extra_data(
        {"card_number": "4111222233334444", "notes": "VIP", "id_num": "1234567890123"},
        max_bytes=120,
    )
    assert scrubbed is not None
    parsed = json.loads(scrubbed)
    assert "card_number" not in parsed
    assert "id_num" not in parsed
    assert parsed["notes"] == "VIP"

    # Path traversal blocked in LocalStorageBackend
    storage = LocalStorageBackend(tmp_path / "vault")
    with pytest.raises(ValueError):
        storage.read_upload("../../etc/passwd")


def test_csv_windows1256_semicolon_arabic_digits_and_ambiguous_dates() -> None:
    """Verify ETL-03, ETL-04, ETL-06, and ETL-13 product alias unification."""
    csv_text = "تاريخ;الصنف;الكمية;السعر\n03/04/2026;برغر لحم;2;1,500\n"
    raw_bytes = csv_text.encode("cp1256")
    table = parse_tabular_file(raw_bytes, ".csv")
    assert table.encoding == "cp1256"
    assert table.delimiter == ";"

    disambig = analyze_date_order([r[0] for r in table.rows], "AUTO")
    assert disambig.ambiguous is True
    assert "03/04" in (disambig.question or "")

    # Clean with explicit DMY and Arabic-Indic digits (٢, ١,٥٠٠)
    cleaned = clean_sales_chunk(
        table.headers,
        [(1, ["03/04/2026", "برغر لحم", "٢", "١,٥٠٠"])],
        mapping={
            "تاريخ": "date",
            "الصنف": "item_name",
            "الكمية": "quantity",
            "السعر": "unit_price",
        },
        restaurant_id_hex="a" * 32,
        date_order="DMY",
    )
    assert len(cleaned.accepted) == 1
    row = cleaned.accepted[0]
    assert row.business_date == date(2026, 4, 3)
    assert row.quantity == Decimal("2.0000")
    assert row.unit_price == Decimal("1500.00")
    assert row.total_sales == Decimal("3000.00")

    # Product normalization merges برجر and برغر (ETL-13)
    assert normalize_product_name("برجر لحم") == normalize_product_name("برغر لحم")


def test_missing_fx_hold_reprocess_feature_gating_and_worker_resume_cancel(tmp_path: Path) -> None:
    """Verify ETL-11 (FX hold + reprocess), ETL-15 (crash resume & cancel), and ETL-16 (gating)."""
    client, auth_repo, etl_repo, storage, _ = build_stage4_test_client(tmp_path)
    headers = _login_headers(client, "owner@test.local", "OwnerStrong#2026!")
    rest_id = next(iter(auth_repo.restaurants.keys()))

    # Feature gating when cost, order_time, stock_qty are missing (ETL-16)
    gating = evaluate_sales_feature_gating({"date", "item_name", "quantity", "total_sales"})
    unavailable = {g.feature: g for g in gating if not g.available}
    assert set(unavailable.keys()) == {
        "net_profit_and_margin",
        "hourly_slump_offers",
        "stock_clearance_offers",
    }
    assert all(g.code == "FEATURE_UNAVAILABLE" for g in unavailable.values())

    # Upload CSV with USD row (missing FX) + YER row (accepted)
    csv_data = (
        b"date,item_name,quantity,unit_price,currency\n"
        b"2026-12-01,Shawarma,2,1500,YER\n"
        b"2026-12-01,Kebab,1,10,USD\n"
    )
    up = client.post(
        "/api/v1/upload?dataset_type=sales",
        headers=headers,
        files={"file": ("fx_test.csv", csv_data, "text/csv")},
    )
    assert up.status_code == 201
    jid = up.json()["job_id"]
    mapping = {s["source_column"]: s["target_field"] for s in up.json()["mapping_suggestions"]}
    conf = client.post(
        f"/api/v1/upload/jobs/{jid}/confirm-mapping",
        headers=headers,
        json={"mapping": mapping, "date_order_preference": "DMY"},
    )
    assert conf.status_code == 200
    assert conf.json()["accepted_rows"] == 1
    assert conf.json()["held_fx_rows"] == 1

    issues = client.get(f"/api/v1/upload/jobs/{jid}/issues", headers=headers).json()
    assert issues[0]["issue_code"] == "MISSING_FX_RATE"
    assert issues[0]["severity"] == "blocking"

    # Provide FX rate and reprocess without re-uploading (ETL-11)
    etl_repo.fx_rates[rest_id] = {("USD", "YER", date(2026, 12, 1)): Decimal("530")}
    reproc = client.post(f"/api/v1/upload/jobs/{jid}/reprocess-fx", headers=headers)
    assert reproc.status_code == 200
    assert reproc.json()["reprocessed_rows"] == 1
    assert reproc.json()["still_blocked_rows"] == 0
    assert len(etl_repo.sales[rest_id]) == 2

    # Worker crash/resume and cancellation (ETL-15)
    with pytest.raises(ValueError):
        assert_valid_transition("completed", "loading")

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["date", "item_name", "quantity", "unit_price"])
    for idx in range(5):
        ws.append(["2026-12-03", f"Item {idx}", 1, 500])
    buf = io.BytesIO()
    wb.save(buf)

    # Disable auto-dispatcher by calling worker directly in 2-row chunks
    async def _noop(_rid: UUID, _jid: UUID) -> None:
        return None

    client.app.state.job_dispatcher = _noop  # type: ignore[union-attr]
    up2 = client.post(
        "/api/v1/upload?dataset_type=sales",
        headers=headers,
        files={"file": ("resume.xlsx", buf.getvalue(), "application/octet-stream")},
    )
    jid2 = UUID(up2.json()["job_id"])
    map2 = {s["source_column"]: s["target_field"] for s in up2.json()["mapping_suggestions"]}
    client.post(
        f"/api/v1/upload/jobs/{jid2}/confirm-mapping", headers=headers, json={"mapping": map2}
    )

    # Simulate crash after 1 chunk (2 rows)
    st1 = run_ingestion_job_sync(
        repo=etl_repo,
        storage=storage,
        restaurant_id=rest_id,
        job_id=jid2,
        chunk_size=2,
        max_chunks_before_stop=1,
    )
    assert st1 == "loading"
    assert etl_repo.jobs[jid2].last_checkpoint_row == 2

    # Resume and finish remaining 3 rows without duplicating first 2
    st2 = run_ingestion_job_sync(
        repo=etl_repo, storage=storage, restaurant_id=rest_id, job_id=jid2, chunk_size=2
    )
    assert st2 == "completed"
    assert etl_repo.jobs[jid2].accepted_rows == 5
    assert len(etl_repo.sales[rest_id]) == 7

    # Cancel at chunk boundary
    cancel_csv = b"date,item_name,quantity,unit_price\n2026-12-04,Tea,1,200\n"
    up3 = client.post(
        "/api/v1/upload?dataset_type=sales",
        headers=headers,
        files={"file": ("cancel.csv", cancel_csv, "text/csv")},
    )
    jid3 = UUID(up3.json()["job_id"])
    map3 = {s["source_column"]: s["target_field"] for s in up3.json()["mapping_suggestions"]}
    client.post(
        f"/api/v1/upload/jobs/{jid3}/confirm-mapping", headers=headers, json={"mapping": map3}
    )
    c_resp = client.post(f"/api/v1/upload/jobs/{jid3}/cancel", headers=headers)
    assert c_resp.status_code == 200
    st3 = run_ingestion_job_sync(repo=etl_repo, storage=storage, restaurant_id=rest_id, job_id=jid3)
    assert st3 == "cancelled"


def test_stage4b_three_channel_parity_and_rbac(tmp_path: Path) -> None:
    """Verify ETL-20..23 parity across manual, file import, and scoped integration API."""
    client, auth_repo, etl_repo, _, _ = build_stage4_test_client(tmp_path)
    owner_h = _login_headers(client, "owner@test.local", "OwnerStrong#2026!")
    viewer_h = _login_headers(client, "viewer@test.local", "ViewerStrong#2026!")
    admin_h = _login_headers(client, "admin@test.local", "AdminStrong#2026!")
    rest_id = next(iter(auth_repo.restaurants.keys()))

    # Viewer and Platform Admin cannot upload or mutate inventory
    inv_payload = {"item_name": "Tomato", "current_qty": 10}
    assert client.post("/api/v1/inventory", headers=viewer_h, json=inv_payload).status_code == 403
    assert client.post("/api/v1/inventory", headers=admin_h, json=inv_payload).status_code == 403

    # Manual purchase invoice posting updates inventory, movements, and latest cost (ETL-20, ETL-23)
    pi = client.post(
        "/api/v1/purchase-invoices",
        headers=owner_h,
        json={
            "invoice_number": "INV-1001",
            "supplier_name": "Al-Wadi",
            "invoice_date": "2026-12-05",
            "currency": "YER",
            "items": [{"item_name": "Chicken Breast", "quantity": "25", "unit_cost": "1200"}],
        },
    )
    assert pi.status_code == 201
    assert pi.json()["status"] == "posted"
    inv_list = client.get("/api/v1/inventory", headers=viewer_h).json()
    assert len(inv_list) == 1
    assert Decimal(inv_list[0]["current_qty"]) == Decimal("25")
    assert Decimal(inv_list[0]["last_cost"]) == Decimal("1200.00")
    assert len(etl_repo.movements[rest_id]) == 1
    assert etl_repo.movements[rest_id][0].source_channel == "purchase"
    assert len(etl_repo.product_costs[rest_id]) == 1

    # Scoped Integration API Key for inventory + sales + expenses + purchases (AUT-15, ETL-22)
    api_key = "rip_live_test_integration_key_stage4b_123456"
    auth_repo.integration_keys[uuid7()] = IntegrationClientRecord(  # type: ignore[assignment]
        client_id=uuid7(),
        restaurant_id=rest_id,
        scopes=["sales", "inventory", "expenses", "purchases"],
        is_active=True,
        revoked_at=None,
        restaurant_status="active",
    )
    # Register exact hash matching IntegrationClientRecord in FakeAuthRepository
    key_id = uuid7()
    from tests.security.test_auth_and_rbac import _IntegrationKeyRow

    auth_repo.integration_keys = {
        key_id: _IntegrationKeyRow(
            id=key_id,
            restaurant_id=rest_id,
            name="POS Sync",
            key_prefix=api_key[:12],
            key_hash=hash_sha256(api_key),
            scopes=["sales", "inventory", "expenses"],
        )
    }

    # Missing Idempotency-Key fails 400
    assert (
        client.post(
            "/api/v1/integrations/sales",
            headers={"X-API-Key": api_key},
            json=[{"date": "2026-12-06", "item_name": "Kebab", "quantity": 2, "unit_price": 3000}],
        ).status_code
        == 400
    )

    # Valid batch with Idempotency-Key succeeds & replays cached result on retry
    idem_headers = {"X-API-Key": api_key, "Idempotency-Key": "batch-sales-001"}
    b1 = client.post(
        "/api/v1/integrations/sales",
        headers=idem_headers,
        json=[{"date": "2026-12-06", "item_name": "Kebab", "quantity": 2, "unit_price": 3000}],
    )
    assert b1.status_code == 200
    assert b1.json()["accepted"] == 1
    b2 = client.post(
        "/api/v1/integrations/sales",
        headers=idem_headers,
        json=[{"date": "2026-12-06", "item_name": "Kebab", "quantity": 2, "unit_price": 3000}],
    )
    assert b2.status_code == 200
    assert b2.json() == b1.json()
    assert len(etl_repo.sales[rest_id]) == 1

    # Out-of-scope 'purchases' rejected 403
    assert (
        client.post(
            "/api/v1/integrations/purchases",
            headers={"X-API-Key": api_key, "Idempotency-Key": "p-1"},
            json=[],
        ).status_code
        == 403
    )

    # File import of expenses (ETL-21)
    exp_csv = b"expense_date,category,amount,currency\n2026-12-06,Electricity,45000,YER\n"
    up_exp = client.post(
        "/api/v1/upload?dataset_type=expenses",
        headers=owner_h,
        files={"file": ("expenses.csv", exp_csv, "text/csv")},
    )
    assert up_exp.status_code == 201
    exp_map = {s["source_column"]: s["target_field"] for s in up_exp.json()["mapping_suggestions"]}
    conf_exp = client.post(
        f"/api/v1/upload/jobs/{up_exp.json()['job_id']}/confirm-mapping",
        headers=owner_h,
        json={"mapping": exp_map},
    )
    assert conf_exp.status_code == 200
    assert conf_exp.json()["accepted_rows"] == 1
    assert len(etl_repo.expenses[rest_id]) == 1
