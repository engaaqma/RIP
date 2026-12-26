"""Stage 5 Algorithms Module routes (ALG-01..07): Bubble/Merge Sort & Linear/Binary Search."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Request

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.db.etl_repository import ETLRepository
from ai_service_fastapi.app.db.repository import SessionPrincipal
from ai_service_fastapi.app.dependencies import (
    get_app_settings,
    get_etl_repo,
    get_redis_store,
    require_role,
    require_write_access,
)
from ai_service_fastapi.app.schemas.analytics import (
    AlgorithmBenchmarkItem,
    AlgorithmSearchRequest,
    AlgorithmSearchResponse,
    AlgorithmSortRequest,
    SortKeyType,
)
from ai_service_fastapi.app.services.algorithms_engine import (
    binary_search,
    bubble_sort,
    generate_synthetic_dataset,
    linear_search,
    merge_sort,
)
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore, extract_client_ip

router = APIRouter(prefix="/api/v1/algorithms", tags=["algorithms"])


def _load_dataset(
    *,
    principal: SessionPrincipal,
    etl_repo: ETLRepository,
    data_source: str,
    synthetic_size: int,
    custom_items: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if principal.is_platform_admin and data_source != "synthetic":
        raise AppError(
            status_code=403,
            code="FORBIDDEN",
            message_ar="مدير المنصة يمكنه تشغيل الخوارزميات على البيانات الاصطناعية فقط.",
            message_en="Platform admin may run algorithms on synthetic datasets only (ALG-06).",
        )
    if custom_items is not None:
        return [
            {
                "item_name": str(it.get("item_name", "")),
                "price": Decimal(str(it.get("price", 0))),
                "quantity": Decimal(str(it.get("quantity", 0))),
                "revenue": Decimal(str(it.get("revenue", 0))),
            }
            for it in custom_items
        ]
    if data_source == "synthetic":
        return generate_synthetic_dataset(synthetic_size)

    end_d = date.today()
    start_d = end_d - timedelta(days=90)
    sales = etl_repo.list_sales_for_period(principal.session_id, start_d, end_d)
    return [
        {
            "item_name": s.item_name,
            "price": s.unit_price,
            "quantity": s.quantity,
            "revenue": s.base_total_sales,
        }
        for s in sales
    ]


def _make_key(field: SortKeyType) -> Any:
    return lambda row: row[field]


@router.post("/sort", response_model=AlgorithmBenchmarkItem)
def run_sort_algorithm(
    request: Request,
    payload: AlgorithmSortRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "platform_admin")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    settings: Settings = Depends(get_app_settings),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> AlgorithmBenchmarkItem:
    ip = extract_client_ip(request, settings)
    redis_store.check_rate_limit(
        bucket="algorithms",
        subject=f"{principal.user_id.hex}:{ip}",
        max_requests=settings.rate_limit_algorithms_max,
        window_seconds=settings.rate_limit_algorithms_window_seconds,
    )

    items = _load_dataset(
        principal=principal,
        etl_repo=etl_repo,
        data_source=payload.data_source,
        synthetic_size=payload.synthetic_size,
        custom_items=payload.custom_items,
    )
    key_fn = _make_key(payload.sort_by)
    if payload.algorithm == "bubble_sort":
        res = bubble_sort(
            items,
            key_fn,
            reverse=payload.descending,
            max_items=settings.algorithms_bubble_max_items,
            timeout_seconds=settings.algorithms_timeout_seconds,
        )
    else:
        res = merge_sort(
            items,
            key_fn,
            reverse=payload.descending,
            timeout_seconds=settings.algorithms_timeout_seconds,
        )
    return AlgorithmBenchmarkItem(
        algorithm=payload.algorithm,
        item_count=len(items),
        comparisons=res.comparisons,
        duration_ms=res.duration_ms,
        preview_top5=res.items[:5],
    )


@router.post("/search", response_model=AlgorithmSearchResponse)
def run_search_algorithm(
    request: Request,
    payload: AlgorithmSearchRequest,
    principal: SessionPrincipal = Depends(require_role("owner", "manager", "platform_admin")),
    _write_guard: SessionPrincipal = Depends(require_write_access),
    settings: Settings = Depends(get_app_settings),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    etl_repo: ETLRepository = Depends(get_etl_repo),
) -> AlgorithmSearchResponse:
    ip = extract_client_ip(request, settings)
    redis_store.check_rate_limit(
        bucket="algorithms",
        subject=f"{principal.user_id.hex}:{ip}",
        max_requests=settings.rate_limit_algorithms_max,
        window_seconds=settings.rate_limit_algorithms_window_seconds,
    )

    items = _load_dataset(
        principal=principal,
        etl_repo=etl_repo,
        data_source=payload.data_source,
        synthetic_size=payload.synthetic_size,
        custom_items=payload.custom_items,
    )
    key_fn = _make_key(payload.search_by)
    if payload.algorithm == "linear_search":
        res = linear_search(
            items,
            payload.target_value,
            key_fn,
            timeout_seconds=settings.algorithms_timeout_seconds,
        )
    else:
        res = binary_search(
            items,
            payload.target_value,
            key_fn,
            presort=payload.presort_for_binary,
            timeout_seconds=settings.algorithms_timeout_seconds,
        )
    return AlgorithmSearchResponse(
        algorithm=payload.algorithm,
        found=res.found,
        found_index=res.index,
        matched_item=res.item,
        item_count=len(items),
        comparisons=res.comparisons,
        duration_ms=res.duration_ms,
    )
