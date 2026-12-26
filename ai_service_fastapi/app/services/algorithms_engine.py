"""Pure academic Sort & Search algorithms with instrumentation & DoS bounds (ALG-01..07).

NEVER used in production analytics/DB query paths (ALG-07).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ai_service_fastapi.app.core.errors import AppError

BUBBLE_SORT_MAX_ITEMS = 5000
DEFAULT_ALGO_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class SortResult[T]:
    items: list[T]
    comparisons: int
    duration_ms: float


@dataclass(frozen=True)
class SearchResult[T]:
    found: bool
    index: int | None
    item: T | None
    comparisons: int
    duration_ms: float


def _check_timeout(started: float, timeout_seconds: float) -> None:
    if (time.perf_counter() - started) > timeout_seconds:
        raise AppError(
            status_code=422,
            code="ALGORITHM_TIMEOUT",
            message_ar="تجاوز تنفيذ الخوارزمية المهلة القصوى المسموحة (10 ثوانٍ).",
            message_en="Algorithm execution exceeded the maximum allowed timeout (10s).",
        )


def bubble_sort[T](
    items: list[T],
    key_fn: Callable[[T], Any],
    *,
    reverse: bool = False,
    max_items: int = BUBBLE_SORT_MAX_ITEMS,
    timeout_seconds: float = DEFAULT_ALGO_TIMEOUT_SECONDS,
) -> SortResult[T]:
    """Bubble Sort with 5,000-item cap, comparison count, and timeout guard (ALG-01..05)."""
    if len(items) > max_items:
        raise AppError(
            status_code=422,
            code="ALGORITHM_INPUT_LIMIT_EXCEEDED",
            message_ar=f"الحد الأقصى لخوارزمية Bubble Sort هو {max_items} عنصراً.",
            message_en=f"Bubble Sort input exceeds maximum limit of {max_items} items.",
            details={"max_items": max_items, "actual_items": len(items)},
        )

    started = time.perf_counter()
    arr = list(items)
    n = len(arr)
    comparisons = 0

    for i in range(n):
        swapped = False
        _check_timeout(started, timeout_seconds)
        for j in range(0, n - i - 1):
            comparisons += 1
            left_k = key_fn(arr[j])
            right_k = key_fn(arr[j + 1])
            should_swap = (left_k < right_k) if reverse else (left_k > right_k)
            if should_swap:
                arr[j], arr[j + 1] = arr[j + 1], arr[j]
                swapped = True
        if not swapped:
            break

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 4)
    return SortResult(items=arr, comparisons=comparisons, duration_ms=elapsed_ms)


def merge_sort[T](
    items: list[T],
    key_fn: Callable[[T], Any],
    *,
    reverse: bool = False,
    timeout_seconds: float = DEFAULT_ALGO_TIMEOUT_SECONDS,
) -> SortResult[T]:
    """Stable Merge Sort with comparison counting and timeout guard (ALG-01, ALG-02, ALG-05)."""
    started = time.perf_counter()
    comparisons = 0

    def _merge(left: list[T], right: list[T]) -> list[T]:
        nonlocal comparisons
        merged: list[T] = []
        i = 0
        j = 0
        while i < len(left) and j < len(right):
            comparisons += 1
            lk = key_fn(left[i])
            rk = key_fn(right[j])
            # <= / >= preserves stability when keys are equal (ALG-02)
            take_left = (lk >= rk) if reverse else (lk <= rk)
            if take_left:
                merged.append(left[i])
                i += 1
            else:
                merged.append(right[j])
                j += 1
        if i < len(left):
            merged.extend(left[i:])
        if j < len(right):
            merged.extend(right[j:])
        return merged

    def _sort(seq: list[T]) -> list[T]:
        _check_timeout(started, timeout_seconds)
        if len(seq) <= 1:
            return seq
        mid = len(seq) // 2
        return _merge(_sort(seq[:mid]), _sort(seq[mid:]))

    sorted_arr = _sort(list(items))
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 4)
    return SortResult(items=sorted_arr, comparisons=comparisons, duration_ms=elapsed_ms)


def linear_search[T](
    items: list[T],
    target: Any,
    key_fn: Callable[[T], Any],
    *,
    timeout_seconds: float = DEFAULT_ALGO_TIMEOUT_SECONDS,
) -> SearchResult[T]:
    """Linear Search returning first matching index and comparison count (ALG-01, ALG-04)."""
    started = time.perf_counter()
    comparisons = 0
    for idx, item in enumerate(items):
        if idx % 500 == 0:
            _check_timeout(started, timeout_seconds)
        comparisons += 1
        if key_fn(item) == target:
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 4)
            return SearchResult(
                found=True, index=idx, item=item, comparisons=comparisons, duration_ms=elapsed_ms
            )
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 4)
    return SearchResult(
        found=False, index=None, item=None, comparisons=comparisons, duration_ms=elapsed_ms
    )


def binary_search[T](
    items: list[T],
    target: Any,
    key_fn: Callable[[T], Any],
    *,
    presort: bool = False,
    timeout_seconds: float = DEFAULT_ALGO_TIMEOUT_SECONDS,
) -> SearchResult[T]:
    """Binary Search enforcing ascending sorted precondition (ALG-03)."""
    started = time.perf_counter()
    arr = sorted(items, key=key_fn) if presort else list(items)

    # Verify ascending order precondition when presort is False
    if not presort and len(arr) > 1:
        for i in range(len(arr) - 1):
            if key_fn(arr[i]) > key_fn(arr[i + 1]):
                raise AppError(
                    status_code=422,
                    code="UNSORTED_INPUT",
                    message_ar="يتطلب البحث الثنائي (Binary Search) قائمة مرتبة تصاعدياً مسبقاً.",
                    message_en=(
                        "Binary Search requires an ascending sorted list (or enable presort)."
                    ),
                )

    low = 0
    high = len(arr) - 1
    comparisons = 0
    while low <= high:
        _check_timeout(started, timeout_seconds)
        mid = (low + high) // 2
        comparisons += 1
        mid_val = key_fn(arr[mid])
        if mid_val == target:
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 4)
            return SearchResult(
                found=True,
                index=mid,
                item=arr[mid],
                comparisons=comparisons,
                duration_ms=elapsed_ms,
            )
        if mid_val < target:
            low = mid + 1
        else:
            high = mid - 1

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 4)
    return SearchResult(
        found=False, index=None, item=None, comparisons=comparisons, duration_ms=elapsed_ms
    )


def generate_synthetic_dataset(size: int) -> list[dict[str, Any]]:
    """Generate deterministic synthetic dataset for algorithm benchmarking (ALG-06)."""
    return [
        {
            "item_name": f"Synthetic Item {(i % 97) + 1}",
            "price": Decimal(str(((i * 37) % 5000) + 100)),
            "quantity": Decimal(str(((i * 13) % 50) + 1)),
            "revenue": Decimal(str((((i * 37) % 5000) + 100) * (((i * 13) % 50) + 1))),
        }
        for i in range(size)
    ]
