"""Deterministic K-Means (k=3) menu item clustering with Z-score normalization (AI-02, AI-03)."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from uuid import UUID

import numpy as np

from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.db.etl_repository import ProductCostEntry, SaleAnalyticsRow
from ai_service_fastapi.app.schemas.ml_offers import (
    ClusteredItemMetric,
    ClusteringResponse,
    ClusterLabelType,
)
from ai_service_fastapi.app.services.analytics_service import resolve_row_cost
from ai_service_fastapi.app.services.forecasting import (
    MIN_BUSINESS_DAYS,
    MIN_ORDERS,
    RULE_VERSION,
)

FIXED_RANDOM_STATE = 42

CLUSTER_LABELS_AR: dict[ClusterLabelType, str] = {
    "star": "نجمة (عالية الطلب والإيراد)",
    "medium": "متوسطة الحركة",
    "slow": "بطيئة الحركة",
}


def _kmeans_3(features: np.ndarray, *, random_state: int = FIXED_RANDOM_STATE) -> np.ndarray:
    """Deterministic Lloyd's K-Means (k=3) using numpy with fixed seed."""
    n = features.shape[0]
    rng = np.random.default_rng(random_state)

    # K-Means++ style deterministic initialization
    centroids = np.empty((3, features.shape[1]), dtype=np.float64)
    first_idx = int(rng.integers(0, n))
    centroids[0] = features[first_idx]
    for c_idx in range(1, 3):
        dists = np.min(
            np.linalg.norm(features[:, None, :] - centroids[None, :c_idx, :], axis=2) ** 2,
            axis=1,
        )
        total = float(np.sum(dists))
        if total <= 0.0:
            centroids[c_idx] = features[c_idx % n]
        else:
            probs = dists / total
            chosen = int(rng.choice(n, p=probs))
            centroids[c_idx] = features[chosen]

    labels = np.zeros(n, dtype=np.int64)
    for _ in range(50):
        distances = np.linalg.norm(features[:, None, :] - centroids[None, :, :], axis=2)
        new_labels = np.argmin(distances, axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        for k in range(3):
            members = features[labels == k]
            if len(members) > 0:
                centroids[k] = np.mean(members, axis=0)
    return labels


def compute_item_clusters(
    *,
    sales: list[SaleAnalyticsRow],
    product_costs: list[ProductCostEntry],
    base_currency: str,
) -> ClusteringResponse:
    """Classify menu items into star / medium / slow clusters with fixed random_state=42."""
    unique_days = {r.business_date for r in sales}
    days_cnt = len(unique_days)
    orders_cnt = len(sales)
    rem_days = max(0, MIN_BUSINESS_DAYS - days_cnt)
    rem_orders = max(0, MIN_ORDERS - orders_cnt)

    if rem_days > 0 or rem_orders > 0:
        return ClusteringResponse(
            status="insufficient_data",
            rule_version=RULE_VERSION,
            base_currency=base_currency,
            business_days_count=days_cnt,
            orders_count=orders_cnt,
            remaining_days=rem_days,
            remaining_orders=rem_orders,
            random_state=FIXED_RANDOM_STATE,
            message_ar=(
                f"نحتاج مزيداً من البيانات (متبقٍ {rem_days} يوماً و{rem_orders} طلباً) "
                "لتصنيف الأصناف."
            ),
            message_en=(
                f"More data needed ({rem_days} days and {rem_orders} orders remaining) "
                "for item clustering."
            ),
        )

    cost_by_prod: dict[UUID, list[ProductCostEntry]] = defaultdict(list)
    for entry in product_costs:
        cost_by_prod[entry.product_id].append(entry)
    for entries in cost_by_prod.values():
        entries.sort(key=lambda e: e.effective_date, reverse=True)

    qty_by_item: dict[str, Decimal] = defaultdict(Decimal)
    rev_by_item: dict[str, Decimal] = defaultdict(Decimal)
    cost_by_item: dict[str, Decimal] = defaultdict(Decimal)
    has_full_cost: dict[str, bool] = defaultdict(lambda: True)

    for row in sales:
        qty_by_item[row.item_name] += row.quantity
        rev_by_item[row.item_name] = to_money(
            rev_by_item[row.item_name] + to_money(row.base_total_sales)
        )
        rc = resolve_row_cost(row, cost_by_prod)
        if rc is not None:
            cost_by_item[row.item_name] = to_money(cost_by_item[row.item_name] + rc)
        else:
            has_full_cost[row.item_name] = False

    item_names = sorted(rev_by_item.keys())
    if len(item_names) < 3:
        return ClusteringResponse(
            status="low_quality",
            rule_version=RULE_VERSION,
            base_currency=base_currency,
            business_days_count=days_cnt,
            orders_count=orders_cnt,
            random_state=FIXED_RANDOM_STATE,
            message_ar="عدد الأصناف أقل من 3؛ لا يمكن تقسيمها إلى 3 مجموعات.",
            message_en="Fewer than 3 distinct items; cannot form 3 clusters.",
        )

    all_have_cost = all(has_full_cost[name] and name in cost_by_item for name in item_names)
    features_used = (
        ["revenue_zscore", "quantity_zscore", "profit_zscore"]
        if all_have_cost
        else ["revenue_zscore", "quantity_zscore"]
    )

    raw_rows: list[list[float]] = []
    profits: dict[str, Decimal | None] = {}
    for name in item_names:
        rev = rev_by_item[name]
        qty = qty_by_item[name]
        if all_have_cost:
            prof = to_money(rev - cost_by_item[name])
            profits[name] = prof
            raw_rows.append([float(rev), float(qty), float(prof)])
        else:
            profits[name] = (
                to_money(rev - cost_by_item[name])
                if has_full_cost[name] and name in cost_by_item
                else None
            )
            raw_rows.append([float(rev), float(qty)])

    mat = np.array(raw_rows, dtype=np.float64)
    means = np.mean(mat, axis=0)
    stds = np.std(mat, axis=0)
    stds_safe = np.where(stds > 1e-9, stds, 1.0)
    norm_mat = (mat - means) / stds_safe

    raw_labels = _kmeans_3(norm_mat, random_state=FIXED_RANDOM_STATE)

    # Order clusters by mean composite z-score descending -> star, medium, slow
    cluster_scores: list[tuple[float, int]] = []
    for k in range(3):
        mask = raw_labels == k
        score = float(np.mean(norm_mat[mask])) if np.any(mask) else -999.0
        cluster_scores.append((score, k))
    cluster_scores.sort(reverse=True)
    rank_names: list[ClusterLabelType] = ["star", "medium", "slow"]
    k_to_semantic: dict[int, ClusterLabelType] = {
        k: rank_names[idx] for idx, (_, k) in enumerate(cluster_scores)
    }

    clustered: list[ClusteredItemMetric] = []
    for idx, name in enumerate(item_names):
        sem_label = k_to_semantic[int(raw_labels[idx])]
        clustered.append(
            ClusteredItemMetric(
                item_name=name,
                cluster=sem_label,
                cluster_label_ar=CLUSTER_LABELS_AR[sem_label],
                quantity_sold=qty_by_item[name].quantize(Decimal("0.0001")),
                revenue=rev_by_item[name],
                profit=profits[name],
                used_cost_feature=all_have_cost,
            )
        )

    clustered.sort(key=lambda it: (-it.revenue, -it.quantity_sold, it.item_name))
    return ClusteringResponse(
        status="ok",
        rule_version=RULE_VERSION,
        base_currency=base_currency,
        business_days_count=days_cnt,
        orders_count=orders_cnt,
        random_state=FIXED_RANDOM_STATE,
        features_used=features_used,
        message_ar="تم تصنيف الأصناف إلى ثلاث مجموعات باستخدام K-Means (random_state=42).",
        message_en="Menu items clustered into 3 groups using K-Means (random_state=42).",
        items=clustered,
    )
