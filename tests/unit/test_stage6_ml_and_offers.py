"""Stage 6 tests: ML data gate, Hold-out MAE, random-noise guard, K-Means, margin & offers."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.db.etl_repository import ProductCostEntry, SaleAnalyticsRow
from ai_service_fastapi.app.schemas.etl import InventoryItemResponse
from ai_service_fastapi.app.schemas.ml_offers import (
    FeedbackType,
    MarginSettingsResponse,
    OfferStatus,
    SmartOfferItem,
)
from ai_service_fastapi.app.services.clustering import compute_item_clusters
from ai_service_fastapi.app.services.forecasting import compute_sales_forecast
from ai_service_fastapi.app.services.offers_engine import (
    MISSING_MARGIN_MSG_AR,
    OfferCandidate,
    compute_safe_discount_pct,
    generate_smart_offers,
)
from tests.unit.test_stage4_etl import _login_headers, build_stage4_test_client


class FakeMLOffersRepository:
    """In-memory tenant-isolated repository for Stage 6 AI Offers & Feedback."""

    def __init__(self, auth_repo: object) -> None:
        self.auth_repo = auth_repo
        self.rest_margins: dict[UUID, Decimal | None] = {}
        self.prod_margins: dict[UUID, dict[str, Decimal]] = {}
        self.offers: dict[UUID, list[SmartOfferItem]] = {}
        self.feedback: dict[tuple[UUID, UUID, UUID], FeedbackType] = {}

    def _rest_id(self, session_id: UUID) -> UUID:
        p = self.auth_repo.validate_session_and_get_principal(session_id)  # type: ignore[attr-defined]
        assert p.active_restaurant_id is not None
        return p.active_restaurant_id

    def get_margin_settings(self, session_id: UUID) -> MarginSettingsResponse:
        rid = self._rest_id(session_id)
        return MarginSettingsResponse(
            restaurant_min_margin_pct=self.rest_margins.get(rid),
            product_overrides=dict(self.prod_margins.get(rid, {})),
        )

    def update_margin_settings(
        self,
        session_id: UUID,
        *,
        restaurant_min_margin_pct: Decimal | None,
        product_overrides: dict[str, Decimal | None],
    ) -> MarginSettingsResponse:
        rid = self._rest_id(session_id)
        self.rest_margins[rid] = restaurant_min_margin_pct
        cur = self.prod_margins.setdefault(rid, {})
        for k, v in product_overrides.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        return self.get_margin_settings(session_id)

    def save_offer_candidates(
        self,
        session_id: UUID,
        candidates: list[OfferCandidate],
    ) -> tuple[list[SmartOfferItem], int]:
        rid = self._rest_id(session_id)
        existing = self.offers.setdefault(rid, [])
        seen_keys = {o.dedup_key for o in existing}
        inserted: list[SmartOfferItem] = []
        skipped = 0
        for c in candidates:
            if c.dedup_key in seen_keys:
                skipped += 1
                continue
            seen_keys.add(c.dedup_key)
            item = SmartOfferItem(
                id=uuid7(),
                offer_type=c.offer_type,
                dedup_key=c.dedup_key,
                title_ar=c.title_ar,
                title_en=c.title_en,
                rationale=c.rationale,
                confidence_score=c.confidence_score,
                min_impact=c.min_impact,
                max_impact=c.max_impact,
                proposed_discount_pct=c.proposed_discount_pct,
                margin_protection_note_ar=c.margin_protection_note_ar,
                margin_protection_note_en=c.margin_protection_note_en,
                status="new",
                valid_from=c.valid_from,
                valid_until=c.valid_until,
                rule_version=c.rule_version,
                feedback_score=0,
                created_at=datetime.now(UTC),
            )
            existing.append(item)
            inserted.append(item)
        return inserted, skipped

    def list_offers(self, session_id: UUID) -> list[SmartOfferItem]:
        rid = self._rest_id(session_id)
        items = list(self.offers.get(rid, []))
        items.sort(key=lambda o: (-o.feedback_score, -o.confidence_score))
        return items

    def update_offer_status(
        self,
        session_id: UUID,
        *,
        offer_id: UUID,
        new_status: OfferStatus,
    ) -> SmartOfferItem:
        rid = self._rest_id(session_id)
        items = self.offers.get(rid, [])
        for idx, it in enumerate(items):
            if it.id == offer_id:
                if it.status in {"accepted", "rejected", "expired"}:
                    raise AppError(
                        status_code=409,
                        code="INVALID_OFFER_TRANSITION",
                        message_ar="لا يمكن تغيير حالة عرض منتهي أو مقبول أو مرفوض.",
                        message_en="Cannot transition offer from terminal status.",
                    )
                updated = it.model_copy(update={"status": new_status})
                items[idx] = updated
                return updated
        raise AppError(
            status_code=404,
            code="OFFER_NOT_FOUND",
            message_ar="العرض المطلوب غير موجود.",
            message_en="Offer not found.",
        )

    def record_offer_feedback(
        self,
        session_id: UUID,
        *,
        offer_id: UUID,
        user_id: UUID,
        feedback: FeedbackType,
        notes: str | None,
    ) -> datetime:
        rid = self._rest_id(session_id)
        items = self.offers.get(rid, [])
        for idx, it in enumerate(items):
            if it.id == offer_id:
                self.feedback[(rid, offer_id, user_id)] = feedback
                score = sum(
                    1 if fb == "helpful" else -1
                    for (r, oid, _), fb in self.feedback.items()
                    if r == rid and oid == offer_id
                )
                items[idx] = it.model_copy(update={"feedback_score": score})
                return datetime.now(UTC)
        raise AppError(
            status_code=404,
            code="OFFER_NOT_FOUND",
            message_ar="العرض المطلوب غير موجود.",
            message_en="Offer not found.",
        )


def _build_realistic_sales(days: int = 35) -> tuple[list[SaleAnalyticsRow], list[ProductCostEntry]]:
    """Build deterministic trending multi-item dataset meeting >=30 days & >=200 orders."""
    p_star = uuid7()
    p_med = uuid7()
    p_slow = uuid7()
    start = date(2026, 11, 1)
    rows: list[SaleAnalyticsRow] = []

    for d_idx in range(days):
        bdate = start + timedelta(days=d_idx)
        # 8 orders per day across 4 distinct hours (280 total orders)
        hours = [10, 13, 14, 20]
        # Linear upward trend on star item
        star_qty = Decimal("2") + Decimal(d_idx // 5)
        for h_idx, hr in enumerate(hours):
            rows.append(
                SaleAnalyticsRow(
                    business_date=bdate,
                    sold_at=datetime(bdate.year, bdate.month, bdate.day, hr, 15, tzinfo=UTC),
                    item_name="Chicken Shawarma",
                    category="Main",
                    quantity=star_qty,
                    unit_price=Decimal("1500.00"),
                    total_sales=to_money(star_qty * Decimal("1500.00")),
                    cost=to_money(star_qty * Decimal("700.00")),
                    base_total_sales=to_money(star_qty * Decimal("1500.00")),
                    base_cost=to_money(star_qty * Decimal("700.00")),
                    product_id=p_star,
                )
            )
            if h_idx in {1, 3}:
                rows.append(
                    SaleAnalyticsRow(
                        business_date=bdate,
                        sold_at=datetime(bdate.year, bdate.month, bdate.day, hr, 30, tzinfo=UTC),
                        item_name="Beef Burger",
                        category="Main",
                        quantity=Decimal("2"),
                        unit_price=Decimal("2000.00"),
                        total_sales=Decimal("4000.00"),
                        cost=Decimal("2200.00"),
                        base_total_sales=Decimal("4000.00"),
                        base_cost=Decimal("2200.00"),
                        product_id=p_med,
                    )
                )
        # Slow item: 1 order per day at 20:00
        rows.append(
            SaleAnalyticsRow(
                business_date=bdate,
                sold_at=datetime(bdate.year, bdate.month, bdate.day, 20, 45, tzinfo=UTC),
                item_name="Dates Cake",
                category="Dessert",
                quantity=Decimal("1"),
                unit_price=Decimal("1000.00"),
                total_sales=Decimal("1000.00"),
                cost=Decimal("500.00"),
                base_total_sales=Decimal("1000.00"),
                base_cost=Decimal("500.00"),
                product_id=p_slow,
            )
        )
    costs = [
        ProductCostEntry(product_id=p_star, unit_cost=Decimal("700.00"), effective_date=start),
        ProductCostEntry(product_id=p_med, unit_cost=Decimal("1100.00"), effective_date=start),
        ProductCostEntry(product_id=p_slow, unit_cost=Decimal("500.00"), effective_date=start),
    ]
    return rows, costs


def test_ml_data_gate_and_holdout_mae_and_random_noise_suppression() -> None:
    """Verify AI-01..06: >=30d & >=200 orders gate, Hold-out MAE, and zero false positives."""
    sales, costs = _build_realistic_sales(35)

    # 1. Data gate (< 30 days)
    short_res = compute_sales_forecast(sales=sales[:60], base_currency="YER")
    assert short_res.status == "insufficient_data"
    assert short_res.remaining_days > 0
    assert "متبقٍ" in short_res.message_ar

    # 2. Valid trending data -> holdout MAE + range + confidence
    fc = compute_sales_forecast(sales=sales, base_currency="YER", horizon_days=7)
    assert fc.status == "ok"
    assert fc.holdout_mae is not None
    assert fc.holdout_nmae is not None and fc.holdout_nmae <= Decimal("0.3500")
    assert fc.confidence_score is not None and fc.confidence_score >= Decimal("0.5000")
    assert len(fc.predictions) == 7
    assert all(p.min_sales <= p.expected_sales <= p.max_sales for p in fc.predictions)
    assert len(fc.slump_hours) >= 1

    # 3. Pure random noise -> ZERO false positives (AI-06)
    rng = random.Random(12345)  # noqa: S311
    noise_rows: list[SaleAnalyticsRow] = []
    start = date(2026, 10, 1)
    for d in range(40):
        bdate = start + timedelta(days=d)
        for o in range(6):
            val = Decimal(str(rng.randint(100, 10000)))
            noise_rows.append(
                SaleAnalyticsRow(
                    business_date=bdate,
                    sold_at=datetime(bdate.year, bdate.month, bdate.day, 12 + o, 0, tzinfo=UTC),
                    item_name=f"Item {o % 4}",
                    category="Food",
                    quantity=Decimal("1"),
                    unit_price=val,
                    total_sales=val,
                    cost=None,
                    base_total_sales=val,
                    base_cost=None,
                    product_id=None,
                )
            )
    noise_fc = compute_sales_forecast(sales=noise_rows, base_currency="YER")
    assert noise_fc.status == "low_quality"
    assert noise_fc.predictions == []

    # 4. K-Means determinism & cost-missing fallback (AI-02)
    cl1 = compute_item_clusters(sales=sales, product_costs=costs, base_currency="YER")
    cl2 = compute_item_clusters(sales=sales, product_costs=costs, base_currency="YER")
    assert cl1.status == "ok"
    assert cl1.random_state == 42
    assert cl1.features_used == ["revenue_zscore", "quantity_zscore", "profit_zscore"]
    assert [(i.item_name, i.cluster) for i in cl1.items] == [
        (i.item_name, i.cluster) for i in cl2.items
    ]

    no_cost_sales = [
        SaleAnalyticsRow(
            business_date=r.business_date,
            sold_at=r.sold_at,
            item_name=r.item_name,
            category=r.category,
            quantity=r.quantity,
            unit_price=r.unit_price,
            total_sales=r.total_sales,
            cost=None,
            base_total_sales=r.base_total_sales,
            base_cost=None,
            product_id=None,
        )
        for r in sales
    ]
    cl_nocost = compute_item_clusters(sales=no_cost_sales, product_costs=[], base_currency="YER")
    assert cl_nocost.status == "ok"
    assert cl_nocost.features_used == ["revenue_zscore", "quantity_zscore"]


def test_strict_margin_protection_and_offers_lifecycle_api(tmp_path: Path) -> None:
    """Verify OFR-01..07: no default margin, safe discount cap, lifecycle, dedup, feedback."""
    # Margin math: price=1000, cost=600, min_margin=30% -> min_price=857.14 -> max_disc=14.28%
    disc_ok, _, _ = compute_safe_discount_pct(
        unit_price=Decimal("1000.00"),
        unit_cost=Decimal("600.00"),
        min_margin_pct=Decimal("30.00"),
        desired_discount_pct=Decimal("25.00"),
    )
    assert disc_ok is not None and disc_ok <= Decimal("14.28")

    # Missing min_margin_pct -> None + Arabic prompt (OFR-03)
    disc_none, msg_ar, _ = compute_safe_discount_pct(
        unit_price=Decimal("1000.00"),
        unit_cost=Decimal("600.00"),
        min_margin_pct=None,
        desired_discount_pct=Decimal("15.00"),
    )
    assert disc_none is None
    assert msg_ar == MISSING_MARGIN_MSG_AR

    # Random noise produces 0 offers
    sales, costs = _build_realistic_sales(35)
    noise_fc = compute_sales_forecast(sales=sales[:10], base_currency="YER")
    cl = compute_item_clusters(sales=sales, product_costs=costs, base_currency="YER")
    assert (
        generate_smart_offers(
            sales=sales,
            forecast=noise_fc,
            clusters=cl,
            inventory_items=[],
            product_costs=costs,
            restaurant_min_margin_pct=Decimal("25"),
            product_margin_overrides={},
            base_currency="YER",
        )
        == []
    )

    # Full API test with FakeMLOffersRepository wired into app.state
    client, auth_repo, etl_repo, _, _ = build_stage4_test_client(tmp_path)
    app_obj = client.app  # type: ignore[attr-defined]
    offers_repo = FakeMLOffersRepository(auth_repo)
    app_obj.state.ml_offers_repo = offers_repo

    owner_h = _login_headers(client, "owner@test.local", "OwnerStrong#2026!")
    viewer_h = _login_headers(client, "viewer@test.local", "ViewerStrong#2026!")
    admin_h = _login_headers(client, "admin@test.local", "AdminStrong#2026!")
    rest_id = next(iter(auth_repo.restaurants.keys()))

    # Shift sales dates so they fall inside default lookback window (today - 90..today)
    shift_days = (date.today() - date(2026, 12, 5)).days
    shifted_sales = [
        SaleAnalyticsRow(
            business_date=r.business_date + timedelta(days=shift_days),
            sold_at=r.sold_at + timedelta(days=shift_days),
            item_name=r.item_name,
            category=r.category,
            quantity=r.quantity,
            unit_price=r.unit_price,
            total_sales=r.total_sales,
            cost=r.cost,
            base_total_sales=r.base_total_sales,
            base_cost=r.base_cost,
            product_id=r.product_id,
        )
        for r in sales
    ]
    etl_repo.sales[rest_id] = shifted_sales
    etl_repo.product_costs[rest_id] = costs
    etl_repo.inventory[(rest_id, "dates cake")] = InventoryItemResponse(
        id=uuid7(),
        item_name="Dates Cake",
        unit="pcs",
        current_qty=Decimal("50"),
        reorder_threshold=Decimal("5"),
        alert_active=False,
    )

    # Admin blocked from ML/offers
    assert client.get("/api/v1/ml/forecast", headers=admin_h).status_code == 403
    assert client.get("/api/v1/offers", headers=admin_h).status_code == 403

    # Viewer can read ML & offers, but cannot generate, accept/reject, or set margin
    assert client.get("/api/v1/ml/forecast", headers=viewer_h).status_code == 200
    assert client.get("/api/v1/ml/clusters", headers=viewer_h).status_code == 200
    assert client.post("/api/v1/offers/generate", headers=viewer_h).status_code == 403
    assert (
        client.put(
            "/api/v1/offers/margin-settings",
            headers=viewer_h,
            json={"restaurant_min_margin_pct": "25.00"},
        ).status_code
        == 403
    )

    # Generate BEFORE setting min_margin_pct -> proposed_discount_pct MUST be None
    gen1 = client.post("/api/v1/offers/generate", headers=owner_h)
    assert gen1.status_code == 200
    g1_body = gen1.json()
    assert g1_body["margin_configured"] is False
    assert g1_body["generated_count"] >= 2
    assert all(o["proposed_discount_pct"] is None for o in g1_body["offers"])

    # Regenerating immediately skips duplicates (OFR-07)
    gen_dup = client.post("/api/v1/offers/generate", headers=owner_h)
    assert gen_dup.status_code == 200
    assert gen_dup.json()["generated_count"] == 0
    assert gen_dup.json()["skipped_duplicates_count"] >= 2

    # Offer lifecycle & feedback (OFR-06, OFR-07)
    offer_id = g1_body["offers"][0]["id"]
    assert (
        client.post(
            f"/api/v1/offers/{offer_id}/status", headers=owner_h, json={"status": "viewed"}
        ).json()["status"]
        == "viewed"
    )
    assert (
        client.post(
            f"/api/v1/offers/{offer_id}/status", headers=owner_h, json={"status": "accepted"}
        ).json()["status"]
        == "accepted"
    )
    # Terminal status cannot transition again
    assert (
        client.post(
            f"/api/v1/offers/{offer_id}/status", headers=owner_h, json={"status": "rejected"}
        ).status_code
        == 409
    )

    fb = client.post(
        f"/api/v1/offers/{offer_id}/feedback",
        headers=owner_h,
        json={"feedback": "helpful", "notes": "Clear rationale"},
    )
    assert fb.status_code == 200
    listed = client.get("/api/v1/offers", headers=viewer_h).json()["items"]
    assert any(o["id"] == offer_id and o["feedback_score"] == 1 for o in listed)

    # Configure margin settings as owner -> safe discounts enabled
    m_set = client.put(
        "/api/v1/offers/margin-settings",
        headers=owner_h,
        json={"restaurant_min_margin_pct": "25.00"},
    )
    assert m_set.status_code == 200
    assert Decimal(m_set.json()["restaurant_min_margin_pct"]) == Decimal("25.00")

    # Clear offers & regenerate with margin configured -> proposed_discount_pct populated
    offers_repo.offers[rest_id] = []
    gen2 = client.post("/api/v1/offers/generate", headers=owner_h)
    assert gen2.status_code == 200
    assert gen2.json()["margin_configured"] is True
    assert all(o["proposed_discount_pct"] is not None for o in gen2.json()["offers"])

    # Price already at minimum margin -> 0.00% discount (OFR-03)
    disc_zero, _, _ = compute_safe_discount_pct(
        unit_price=Decimal("800.00"),
        unit_cost=Decimal("600.00"),
        min_margin_pct=Decimal("25.00"),
        desired_discount_pct=Decimal("10.00"),
    )
    assert disc_zero == Decimal("0.00")

    # Market Basket X+Y (OFR-04): >=20 co-occurrences with lift >= 1.2
    from ai_service_fastapi.app.services.offers_engine import _find_basket_pairs

    basket_sales: list[SaleAnalyticsRow] = []
    base_d = date(2026, 11, 1)
    for idx in range(30):
        bdate = base_d + timedelta(days=idx % 10)
        ts = datetime(bdate.year, bdate.month, bdate.day, 12, (idx % 10) * 5, tzinfo=UTC)
        basket_sales.append(
            SaleAnalyticsRow(
                business_date=bdate,
                sold_at=ts,
                item_name="Burger",
                category="Main",
                quantity=Decimal("1"),
                unit_price=Decimal("2000.00"),
                total_sales=Decimal("2000.00"),
                cost=Decimal("1000.00"),
                base_total_sales=Decimal("2000.00"),
                base_cost=Decimal("1000.00"),
                product_id=None,
            )
        )
        basket_sales.append(
            SaleAnalyticsRow(
                business_date=bdate,
                sold_at=ts,
                item_name="Fries",
                category="Sides",
                quantity=Decimal("1"),
                unit_price=Decimal("500.00"),
                total_sales=Decimal("500.00"),
                cost=Decimal("200.00"),
                base_total_sales=Decimal("500.00"),
                base_cost=Decimal("200.00"),
                product_id=None,
            )
        )
    # Add unrelated solo orders so P(A)*P(B) < P(A,B) => lift >= 1.2
    for idx in range(40):
        bdate = base_d + timedelta(days=20 + (idx % 10))
        ts = datetime(bdate.year, bdate.month, bdate.day, 15, (idx % 10) * 5, tzinfo=UTC)
        basket_sales.append(
            SaleAnalyticsRow(
                business_date=bdate,
                sold_at=ts,
                item_name="Tea",
                category="Drinks",
                quantity=Decimal("1"),
                unit_price=Decimal("200.00"),
                total_sales=Decimal("200.00"),
                cost=Decimal("50.00"),
                base_total_sales=Decimal("200.00"),
                base_cost=Decimal("50.00"),
                product_id=None,
            )
        )
    pairs = _find_basket_pairs(basket_sales)
    assert len(pairs) >= 1
    assert pairs[0][4] >= Decimal("1.20")
