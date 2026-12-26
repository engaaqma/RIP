"""Stage 5 tests: Pandas parity (>=5,000 rows), ETL-24 cost priority, PNG charts, and algorithms."""

from __future__ import annotations

import base64
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.db.etl_repository import ProductCostEntry, SaleAnalyticsRow
from ai_service_fastapi.app.schemas.etl import InventoryItemResponse
from ai_service_fastapi.app.services.algorithms_engine import (
    binary_search,
    bubble_sort,
    linear_search,
    merge_sort,
)
from ai_service_fastapi.app.services.analytics_service import compute_dashboard_analytics
from tests.unit.test_stage4_etl import _login_headers, build_stage4_test_client


def test_analytics_matches_pandas_reference_on_5500_rows() -> None:
    """ANA-04: Verify KPI numbers match independent Pandas calculation on >= 5,000 rows."""
    p_a = uuid7()
    p_b = uuid7()
    p_c = uuid7()
    start = date(2026, 11, 1)
    rows: list[SaleAnalyticsRow] = []
    raw_for_pd: list[dict[str, object]] = []

    for i in range(5500):
        bdate = start + timedelta(days=i % 30)
        mod = i % 3
        item, pid, qty, uprice, cost_val = (
            ("Chicken Shawarma", p_a, Decimal("2"), Decimal("1500.00"), Decimal("1400.00"))
            if mod == 0
            else (
                ("Beef Burger", p_b, Decimal("1"), Decimal("2500.00"), Decimal("1300.00"))
                if mod == 1
                else ("Mango Juice", p_c, Decimal("3"), Decimal("800.00"), None)
            )
        )
        total = to_money(qty * uprice)
        rows.append(
            SaleAnalyticsRow(
                business_date=bdate,
                sold_at=datetime(bdate.year, bdate.month, bdate.day, 13, 0, tzinfo=UTC),
                item_name=item,
                category="Food",
                quantity=qty,
                unit_price=uprice,
                total_sales=total,
                cost=cost_val,
                base_total_sales=total,
                base_cost=cost_val,
                product_id=pid,
            )
        )
        # Cost fallback via product_costs for p_c (300/unit * qty)
        ref_cost = float(cost_val if cost_val is not None else Decimal("300.00") * qty)
        raw_for_pd.append(
            {
                "business_date": bdate,
                "item_name": item,
                "quantity": float(qty),
                "revenue": float(total),
                "cost": ref_cost,
            }
        )

    costs = [
        ProductCostEntry(
            product_id=p_c, unit_cost=Decimal("250.00"), effective_date=date(2026, 10, 1)
        ),
        ProductCostEntry(
            product_id=p_c, unit_cost=Decimal("300.00"), effective_date=date(2026, 11, 1)
        ),
    ]
    inventory = [
        InventoryItemResponse(
            id=uuid7(),
            item_name="Mango",
            unit="kg",
            current_qty=Decimal("4"),
            reorder_threshold=Decimal("10"),
            alert_active=True,
        )
    ]

    dash = compute_dashboard_analytics(
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 30),
        base_currency="YER",
        current_sales=rows,
        previous_sales=[],
        product_costs=costs,
        inventory_items=inventory,
    )

    df = pd.DataFrame(raw_for_pd)
    pd_total_sales = to_money(str(round(df["revenue"].sum(), 2)))
    pd_total_cost = to_money(str(round(df["cost"].sum(), 2)))

    assert dash.total_sales == pd_total_sales
    assert dash.net_profit == to_money(pd_total_sales - pd_total_cost)
    assert dash.cost_coverage_status == "complete"
    assert dash.total_orders_count == 5500
    assert dash.comparison.comparison_status == "no_baseline"
    assert dash.comparison.sales_change_pct is None
    assert dash.inventory_status.low_stock_count == 1
    assert "no_baseline" in dash.what_happened_today_ar
    assert dash.top_items[0].item_name == "Chicken Shawarma"


def test_analytics_and_charts_endpoints(tmp_path: Path) -> None:
    """Verify /api/v1/analytics and PNG/Base64 chart endpoints (ANA-01..03, DEF-19)."""
    client, auth_repo, etl_repo, _, _ = build_stage4_test_client(tmp_path)
    viewer_h = _login_headers(client, "viewer@test.local", "ViewerStrong#2026!")
    admin_h = _login_headers(client, "admin@test.local", "AdminStrong#2026!")
    rest_id = next(iter(auth_repo.restaurants.keys()))

    # Platform admin blocked from tenant analytics
    assert client.get("/api/v1/analytics", headers=admin_h).status_code == 403

    etl_repo.sales[rest_id] = [
        SaleAnalyticsRow(
            business_date=date(2026, 11, 10),
            sold_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
            item_name="مندي دجاج",
            category="Main",
            quantity=Decimal("2"),
            unit_price=Decimal("3500.00"),
            total_sales=Decimal("7000.00"),
            cost=None,
            base_total_sales=Decimal("7000.00"),
            base_cost=None,
            product_id=None,
        ),
        SaleAnalyticsRow(
            business_date=date(2026, 12, 10),
            sold_at=datetime(2026, 12, 10, 14, 0, tzinfo=UTC),
            item_name="مندي دجاج",
            category="Main",
            quantity=Decimal("4"),
            unit_price=Decimal("3500.00"),
            total_sales=Decimal("14000.00"),
            cost=None,
            base_total_sales=Decimal("14000.00"),
            base_cost=None,
            product_id=None,
        ),
    ]

    dash_r = client.get(
        "/api/v1/analytics?start_date=2026-12-01&end_date=2026-12-30",
        headers=viewer_h,
    )
    assert dash_r.status_code == 200
    body = dash_r.json()
    assert Decimal(body["total_sales"]) == Decimal("14000.00")
    assert body["cost_coverage_status"] == "unavailable"
    assert body["cost_unavailable_code"] == "FEATURE_UNAVAILABLE"
    assert body["comparison"]["comparison_status"] == "ok"
    assert Decimal(body["comparison"]["sales_change_pct"]) == Decimal("100.00")

    # Charts return valid Base64 PNG bytes even with Arabic item names (DEF-19 fallback)
    c1 = client.get(
        "/api/v1/analytics/charts/daily-sales?start_date=2026-12-01&end_date=2026-12-30",
        headers=viewer_h,
    )
    assert c1.status_code == 200
    png1 = base64.b64decode(c1.json()["image_base64"])
    assert png1.startswith(b"\x89PNG\r\n\x1a\n")

    c2 = client.get(
        "/api/v1/analytics/charts/top-items?start_date=2026-12-01&end_date=2026-12-30",
        headers=viewer_h,
    )
    assert c2.status_code == 200
    png2 = base64.b64decode(c2.json()["image_base64"])
    assert png2.startswith(b"\x89PNG\r\n\x1a\n")


def test_algorithms_engine_correctness_stability_and_limits(tmp_path: Path) -> None:
    """Verify ALG-01..06: correctness, Merge Sort stability, Binary Sort check, limits, RBAC."""
    # Empty & 1-element edge cases
    assert bubble_sort([], lambda x: x).items == []
    assert merge_sort([42], lambda x: x).items == [42]

    # Stability check on Merge Sort with duplicate keys
    records = [
        {"id": 1, "price": 100},
        {"id": 2, "price": 50},
        {"id": 3, "price": 100},
        {"id": 4, "price": 50},
    ]
    ms = merge_sort(records, lambda r: r["price"])
    assert [r["id"] for r in ms.items] == [2, 4, 1, 3]
    bs = bubble_sort(records, lambda r: r["price"])
    assert [r["price"] for r in bs.items] == [50, 50, 100, 100]

    # Binary search precondition & boundary indices
    sorted_vals = [{"v": 10}, {"v": 20}, {"v": 20}, {"v": 30}]
    assert binary_search(sorted_vals, 10, lambda r: r["v"]).index == 0
    assert binary_search(sorted_vals, 30, lambda r: r["v"]).index == 3
    assert binary_search(sorted_vals, 99, lambda r: r["v"]).found is False
    assert linear_search(sorted_vals, 20, lambda r: r["v"]).index == 1

    with pytest.raises(AppError) as exc_unsorted:
        binary_search([{"v": 30}, {"v": 10}], 10, lambda r: r["v"])
    assert exc_unsorted.value.code == "UNSORTED_INPUT"

    # Bubble sort 5,000-item cap
    with pytest.raises(AppError) as exc_cap:
        bubble_sort(list(range(5001)), lambda x: x)
    assert exc_cap.value.code == "ALGORITHM_INPUT_LIMIT_EXCEEDED"

    # API tests: RBAC & synthetic vs restaurant data (ALG-05, ALG-06)
    client, auth_repo, etl_repo, _, _ = build_stage4_test_client(tmp_path)
    owner_h = _login_headers(client, "owner@test.local", "OwnerStrong#2026!")
    viewer_h = _login_headers(client, "viewer@test.local", "ViewerStrong#2026!")
    admin_h = _login_headers(client, "admin@test.local", "AdminStrong#2026!")

    assert (
        client.post(
            "/api/v1/algorithms/sort",
            headers=viewer_h,
            json={"algorithm": "merge_sort", "data_source": "synthetic", "synthetic_size": 10},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/algorithms/sort",
            headers=admin_h,
            json={"algorithm": "merge_sort", "data_source": "restaurant"},
        ).status_code
        == 403
    )
    adm_syn = client.post(
        "/api/v1/algorithms/sort",
        headers=admin_h,
        json={"algorithm": "merge_sort", "data_source": "synthetic", "synthetic_size": 25},
    )
    assert adm_syn.status_code == 200
    assert adm_syn.json()["item_count"] == 25

    too_big = client.post(
        "/api/v1/algorithms/sort",
        headers=owner_h,
        json={"algorithm": "bubble_sort", "data_source": "synthetic", "synthetic_size": 5001},
    )
    assert too_big.status_code == 422

    unsorted_search = client.post(
        "/api/v1/algorithms/search",
        headers=owner_h,
        json={
            "algorithm": "binary_search",
            "target_value": "200",
            "data_source": "synthetic",
            "custom_items": [
                {"item_name": "A", "price": "300", "quantity": "1", "revenue": "300"},
                {"item_name": "B", "price": "100", "quantity": "1", "revenue": "100"},
            ],
        },
    )
    assert unsorted_search.status_code == 422
    assert unsorted_search.json()["code"] == "UNSORTED_INPUT"


def test_business_day_cutoff_sql_python_parity() -> None:
    """Verify ARC-21 / ETL-12: PL/SQL pkg_etl_time logic matches Python compute_business_date."""
    from zoneinfo import ZoneInfo

    from ai_service_fastapi.app.core.business_time import compute_business_date

    root = Path(__file__).resolve().parents[2]
    sql_text = (root / "oracle_db" / "plsql" / "pkg_etl_time.sql").read_text(encoding="utf-8")

    # Static verification of exact Oracle SQL clauses in pkg_etl_time.sql
    assert "AT TIME ZONE p_timezone" in sql_text
    assert "EXTRACT(HOUR FROM v_local_ts)" in sql_text
    assert "TRUNC(CAST(v_local_ts AS DATE))" in sql_text
    assert "IF v_hour < p_cutoff_hour THEN" in sql_text
    assert "RETURN v_date - 1;" in sql_text
    assert "-20422" in sql_text

    def sql_equivalent(utc_dt: datetime, tz_name: str, cutoff: int) -> date:
        if cutoff < 0 or cutoff > 23:
            raise ValueError("INVALID_CUTOFF_HOUR")
        local_ts = utc_dt.astimezone(ZoneInfo(tz_name))
        v_hour = local_ts.hour
        v_date = local_ts.date()
        if v_hour < cutoff:
            return v_date - timedelta(days=1)
        return v_date

    # Test midnight / cutoff boundary cases in Asia/Aden (UTC+3) and DST timezone
    samples = [
        datetime(2026, 12, 1, 20, 59, tzinfo=UTC),  # 23:59 local
        datetime(2026, 12, 1, 21, 0, tzinfo=UTC),   # 00:00 local -> prev business day
        datetime(2026, 12, 1, 23, 30, tzinfo=UTC),  # 02:30 local -> prev business day
        datetime(2026, 12, 2, 0, 59, tzinfo=UTC),   # 03:59 local -> prev business day
        datetime(2026, 12, 2, 1, 0, tzinfo=UTC),    # 04:00 local -> current business day
        datetime(2026, 12, 2, 1, 1, tzinfo=UTC),    # 04:01 local -> current business day
    ]
    for ts in samples:
        for cutoff in (0, 4, 6, 23):
            assert compute_business_date(ts, "Asia/Aden", cutoff) == sql_equivalent(
                ts, "Asia/Aden", cutoff
            )
            assert compute_business_date(ts, "America/New_York", cutoff) == sql_equivalent(
                ts, "America/New_York", cutoff
            )

    with pytest.raises(ValueError):
        compute_business_date(samples[0], "Asia/Aden", 24)


def test_analytics_partial_cost_empty_period_and_date_validation(tmp_path: Path) -> None:
    """Verify ANA-01..03: partial cost gating, empty period, negative comparison, and charts."""
    from ai_service_fastapi.app.services.charts_generator import (
        render_daily_sales_chart,
        render_top_items_chart,
    )

    client, auth_repo, etl_repo, _, _ = build_stage4_test_client(tmp_path)
    viewer_h = _login_headers(client, "viewer@test.local", "ViewerStrong#2026!")
    rest_id = next(iter(auth_repo.restaurants.keys()))

    # 1. Invalid date range -> 422
    bad_range = client.get(
        "/api/v1/analytics?start_date=2026-12-15&end_date=2026-12-01",
        headers=viewer_h,
    )
    assert bad_range.status_code == 422
    assert bad_range.json()["code"] == "INVALID_DATE_RANGE"

    # 2. Empty period -> graceful message & empty PNG charts
    empty_dash = client.get(
        "/api/v1/analytics?start_date=2026-01-01&end_date=2026-01-10",
        headers=viewer_h,
    )
    assert empty_dash.status_code == 200
    assert empty_dash.json()["total_orders_count"] == 0
    assert empty_dash.json()["cost_coverage_status"] == "unavailable"
    assert "لا توجد مبيعات" in empty_dash.json()["what_happened_today_ar"]

    empty_b64_1, pts1 = render_daily_sales_chart([], base_currency="YER")
    empty_b64_2, pts2 = render_top_items_chart([], base_currency="YER")
    assert pts1 == 0 and pts2 == 0
    assert base64.b64decode(empty_b64_1).startswith(b"\x89PNG\r\n\x1a\n")
    assert base64.b64decode(empty_b64_2).startswith(b"\x89PNG\r\n\x1a\n")

    # 3. Partial cost + sales drop vs previous period + >10 days chart rendering
    etl_repo.sales[rest_id] = [
        SaleAnalyticsRow(
            business_date=date(2026, 11, 5),
            sold_at=datetime(2026, 11, 5, 12, 0, tzinfo=UTC),
            item_name="Shawarma",
            category="Food",
            quantity=Decimal("10"),
            unit_price=Decimal("1000.00"),
            total_sales=Decimal("10000.00"),
            cost=Decimal("5000.00"),
            base_total_sales=Decimal("10000.00"),
            base_cost=Decimal("5000.00"),
            product_id=None,
        )
    ]
    for day_offset in range(12):
        bdate = date(2026, 12, 1) + timedelta(days=day_offset)
        etl_repo.sales[rest_id].append(
            SaleAnalyticsRow(
                business_date=bdate,
                sold_at=datetime(bdate.year, bdate.month, bdate.day, 12, 0, tzinfo=UTC),
                item_name="Shawarma",
                category="Food",
                quantity=Decimal("1"),
                unit_price=Decimal("500.00"),
                total_sales=Decimal("500.00"),
                cost=Decimal("200.00") if day_offset % 2 == 0 else None,
                base_total_sales=Decimal("500.00"),
                base_cost=None,
                product_id=None,
            )
        )

    partial_dash = client.get(
        "/api/v1/analytics?start_date=2026-12-01&end_date=2026-12-30",
        headers=viewer_h,
    )
    assert partial_dash.status_code == 200
    pdata = partial_dash.json()
    assert pdata["cost_coverage_status"] == "partial"
    assert pdata["cost_unavailable_code"] == "PARTIAL_COST_DATA"
    assert Decimal(pdata["comparison"]["sales_change_pct"]) < Decimal("0")
    assert "أقل بنسبة" in pdata["what_happened_today_ar"]

    chart_12d = client.get(
        "/api/v1/analytics/charts/daily-sales?start_date=2026-12-01&end_date=2026-12-30",
        headers=viewer_h,
    )
    assert chart_12d.status_code == 200
    assert chart_12d.json()["points_count"] == 12


def test_algorithms_random_parity_timeout_rate_limit_and_isolation(tmp_path: Path) -> None:
    """Verify ALG-02..07: random parity, presort, timeout, rate limit, restaurant isolation."""
    import random

    rng = random.Random(42)  # noqa: S311
    rand_items = [{"id": i, "val": rng.randint(1, 50)} for i in range(120)]
    expected_asc = [r["val"] for r in sorted(rand_items, key=lambda x: x["val"])]
    expected_desc = [r["val"] for r in sorted(rand_items, key=lambda x: x["val"], reverse=True)]

    assert [r["val"] for r in bubble_sort(rand_items, lambda x: x["val"]).items] == expected_asc
    assert [
        r["val"] for r in bubble_sort(rand_items, lambda x: x["val"], reverse=True).items
    ] == expected_desc
    assert [r["val"] for r in merge_sort(rand_items, lambda x: x["val"]).items] == expected_asc
    assert [
        r["val"] for r in merge_sort(rand_items, lambda x: x["val"], reverse=True).items
    ] == expected_desc

    # Empty & presort binary search + linear not found
    assert binary_search([], 10, lambda x: x).found is False
    assert linear_search(rand_items, 9999, lambda x: x["val"]).found is False
    presorted = binary_search([{"v": 30}, {"v": 10}, {"v": 20}], 20, lambda r: r["v"], presort=True)
    assert presorted.found is True
    assert presorted.index == 1

    # Timeout guard (ALG-05)
    with pytest.raises(AppError) as exc_to:
        merge_sort(rand_items, lambda x: x["val"], timeout_seconds=-1.0)
    assert exc_to.value.code == "ALGORITHM_TIMEOUT"

    # ALG-07: Production analytics/DB modules never import algorithms_engine
    root = Path(__file__).resolve().parents[2]
    for prod_file in [
        root / "ai_service_fastapi" / "app" / "services" / "analytics_service.py",
        root / "ai_service_fastapi" / "app" / "routers" / "analytics.py",
        root / "ai_service_fastapi" / "app" / "db" / "etl_repository.py",
    ]:
        assert "algorithms_engine" not in prod_file.read_text(encoding="utf-8")

    # Owner restaurant dataset + linear search + rate limit (ALG-05, ALG-06)
    client, auth_repo, etl_repo, _, _ = build_stage4_test_client(tmp_path)
    owner_h = _login_headers(client, "owner@test.local", "OwnerStrong#2026!")
    rest_id = next(iter(auth_repo.restaurants.keys()))
    etl_repo.sales[rest_id] = [
        SaleAnalyticsRow(
            business_date=date.today(),
            sold_at=datetime.now(UTC),
            item_name="Kabsa",
            category="Main",
            quantity=Decimal("3"),
            unit_price=Decimal("2000.00"),
            total_sales=Decimal("6000.00"),
            cost=None,
            base_total_sales=Decimal("6000.00"),
            base_cost=None,
            product_id=None,
        )
    ]

    rest_sort = client.post(
        "/api/v1/algorithms/sort",
        headers=owner_h,
        json={"algorithm": "bubble_sort", "data_source": "restaurant", "sort_by": "revenue"},
    )
    assert rest_sort.status_code == 200
    assert rest_sort.json()["item_count"] == 1

    lin_res = client.post(
        "/api/v1/algorithms/search",
        headers=owner_h,
        json={
            "algorithm": "linear_search",
            "target_value": "2000.00",
            "search_by": "price",
            "data_source": "restaurant",
        },
    )
    assert lin_res.status_code == 200
    assert lin_res.json()["found"] is True

    # Trigger rate limit (default 30 requests per window)
    statuses: list[int] = []
    for _ in range(35):
        r = client.post(
            "/api/v1/algorithms/sort",
            headers=owner_h,
            json={"algorithm": "merge_sort", "data_source": "synthetic", "synthetic_size": 5},
        )
        statuses.append(r.status_code)
    assert 429 in statuses
