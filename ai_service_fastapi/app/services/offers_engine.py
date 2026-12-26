"""Smart Offers Engine with strict margin protection & evidence (OFR-01..07)."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal

from ai_service_fastapi.app.core.money import to_money
from ai_service_fastapi.app.db.etl_repository import ProductCostEntry, SaleAnalyticsRow
from ai_service_fastapi.app.schemas.etl import InventoryItemResponse
from ai_service_fastapi.app.schemas.ml_offers import (
    ClusteringResponse,
    ForecastResponse,
    OfferEvidence,
    OfferType,
)
from ai_service_fastapi.app.services.forecasting import RULE_VERSION

MISSING_MARGIN_MSG_AR = "أدخل التكلفة وحدّد الهامش الأدنى لتفعيل الخصومات."
MISSING_MARGIN_MSG_EN = "Enter item cost and configure minimum margin to enable discounts."


@dataclass(frozen=True)
class OfferCandidate:
    offer_type: OfferType
    dedup_key: str
    title_ar: str
    title_en: str
    rationale: OfferEvidence
    confidence_score: Decimal
    min_impact: Decimal | None
    max_impact: Decimal | None
    proposed_discount_pct: Decimal | None
    margin_protection_note_ar: str | None
    margin_protection_note_en: str | None
    valid_from: date
    valid_until: date
    rule_version: str


def compute_safe_discount_pct(
    *,
    unit_price: Decimal,
    unit_cost: Decimal | None,
    min_margin_pct: Decimal | None,
    desired_discount_pct: Decimal,
) -> tuple[Decimal | None, str | None, str | None]:
    """Enforce OFR-03: no default margin; never suggest a discount below min_margin_pct."""
    if unit_cost is None or min_margin_pct is None:
        return None, MISSING_MARGIN_MSG_AR, MISSING_MARGIN_MSG_EN

    if unit_price <= Decimal("0.00") or unit_cost < Decimal("0.00"):
        return None, MISSING_MARGIN_MSG_AR, MISSING_MARGIN_MSG_EN

    margin_ratio = min_margin_pct / Decimal("100")
    if margin_ratio >= Decimal("1"):
        return (
            Decimal("0.00"),
            "الهامش الأدنى لا يسمح بأي خصم.",
            "Minimum margin allows 0% discount.",
        )

    min_allowed_price = unit_cost / (Decimal("1") - margin_ratio)
    if unit_price <= min_allowed_price:
        return (
            Decimal("0.00"),
            "السعر الحالي عند الحد الأدنى للهامش؛ لا يُقترح خصم.",
            "Current price is already at minimum margin; 0% discount suggested.",
        )

    raw_max_disc = (Decimal("1") - (min_allowed_price / unit_price)) * Decimal("100")
    max_discount_pct = raw_max_disc.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    safe_discount = min(desired_discount_pct, max(Decimal("0.00"), max_discount_pct))
    note_ar = (
        f"محمي بهامش أدنى {min_margin_pct}% (أقصى خصم آمن: {max_discount_pct}%)."
    )
    note_en = (
        f"Protected by {min_margin_pct}% minimum margin (max safe discount: {max_discount_pct}%)."
    )
    return safe_discount, note_ar, note_en


def _make_dedup_key(offer_type: OfferType, subject: str, period_end: date) -> str:
    digest = hashlib.sha256(f"{offer_type}:{subject}:{period_end.isoformat()}".encode()).hexdigest()
    return f"{offer_type}:{digest[:24]}"


def _find_basket_pairs(
    sales: list[SaleAnalyticsRow],
) -> list[tuple[str, str, int, Decimal, Decimal]]:
    """Optional Market Basket X+Y (OFR-04): support >= 3%, co_count >= 20, lift >= 1.2."""
    baskets: dict[tuple[date, str], set[str]] = defaultdict(set)
    for idx, row in enumerate(sales):
        # Group by explicit order_ref if available in extra/item, else timestamp bucket
        bucket_key = (row.business_date, f"{row.sold_at.hour}:{row.sold_at.minute // 5}:{idx // 3}")
        baskets[bucket_key].add(row.item_name)

    total_baskets = len(baskets)
    if total_baskets < 20:
        return []

    item_counts: dict[str, int] = defaultdict(int)
    pair_counts: dict[tuple[str, str], int] = defaultdict(int)
    for items in baskets.values():
        sorted_it = sorted(items)
        for it in sorted_it:
            item_counts[it] += 1
        for i in range(len(sorted_it)):
            for j in range(i + 1, len(sorted_it)):
                pair_counts[(sorted_it[i], sorted_it[j])] += 1

    results: list[tuple[str, str, int, Decimal, Decimal]] = []
    for (a, b), co_cnt in pair_counts.items():
        if co_cnt < 20:
            continue
        support = Decimal(co_cnt) / Decimal(total_baskets)
        if support < Decimal("0.03"):
            continue
        p_a = Decimal(item_counts[a]) / Decimal(total_baskets)
        p_b = Decimal(item_counts[b]) / Decimal(total_baskets)
        lift = support / (p_a * p_b)
        if lift >= Decimal("1.20"):
            results.append(
                (a, b, co_cnt, support.quantize(Decimal("0.0001")), lift.quantize(Decimal("0.01")))
            )
    results.sort(key=lambda x: (-x[4], -x[2]))
    return results[:2]


def generate_smart_offers(
    *,
    sales: list[SaleAnalyticsRow],
    forecast: ForecastResponse,
    clusters: ClusteringResponse,
    inventory_items: list[InventoryItemResponse],
    product_costs: list[ProductCostEntry],
    restaurant_min_margin_pct: Decimal | None,
    product_margin_overrides: dict[str, Decimal],
    base_currency: str,
    today: date | None = None,
) -> list[OfferCandidate]:
    """Generate evidence-backed, margin-protected Smart Offers (OFR-01..07)."""
    if forecast.status != "ok" or clusters.status != "ok" or not sales:
        return []

    ref_today = today or max(r.business_date for r in sales)
    period_start = min(r.business_date for r in sales)
    period_end = max(r.business_date for r in sales)
    valid_from = ref_today
    valid_until = ref_today + timedelta(days=7)

    # Latest unit cost & average unit price per item
    latest_cost_by_item: dict[str, Decimal] = {}
    avg_price_by_item: dict[str, Decimal] = {}
    price_sum: dict[str, Decimal] = defaultdict(Decimal)
    price_cnt: dict[str, int] = defaultdict(int)

    cost_by_prod: dict[str, Decimal] = {}
    for pc in sorted(product_costs, key=lambda c: c.effective_date, reverse=True):
        pid_hex = pc.product_id.hex
        if pid_hex not in cost_by_prod:
            cost_by_prod[pid_hex] = pc.unit_cost

    for row in sales:
        price_sum[row.item_name] = to_money(price_sum[row.item_name] + row.unit_price)
        price_cnt[row.item_name] += 1
        if row.base_cost is not None and row.quantity > 0:
            latest_cost_by_item[row.item_name] = to_money(row.base_cost / row.quantity)
        elif row.cost is not None and row.quantity > 0:
            latest_cost_by_item[row.item_name] = to_money(row.cost / row.quantity)
        elif row.product_id is not None and row.product_id.hex in cost_by_prod:
            latest_cost_by_item[row.item_name] = cost_by_prod[row.product_id.hex]

    for name, total_p in price_sum.items():
        avg_price_by_item[name] = to_money(total_p / Decimal(price_cnt[name]))

    inv_by_name = {it.item_name.lower(): it for it in inventory_items}
    star_items = [it for it in clusters.items if it.cluster == "star"]
    slow_items = [it for it in clusters.items if it.cluster == "slow"]

    candidates: list[OfferCandidate] = []

    # 1. Combo / Slow-Stock Clearance (OFR-01) — requires inventory stock_qty
    if star_items and slow_items and inventory_items:
        top_star = star_items[0]
        for slow in slow_items:
            inv_match = inv_by_name.get(slow.item_name.lower())
            if inv_match is None:
                continue
            high_stock = inv_match.current_qty > max(
                Decimal("10"), inv_match.reorder_threshold * Decimal("2")
            )
            if not high_stock:
                continue
            margin_pct = product_margin_overrides.get(slow.item_name, restaurant_min_margin_pct)
            disc, note_ar, note_en = compute_safe_discount_pct(
                unit_price=avg_price_by_item.get(slow.item_name, Decimal("0.00")),
                unit_cost=latest_cost_by_item.get(slow.item_name),
                min_margin_pct=margin_pct,
                desired_discount_pct=Decimal("15.00"),
            )
            min_imp = to_money(slow.revenue * Decimal("0.08"))
            max_imp = to_money(slow.revenue * Decimal("0.20"))
            candidates.append(
                OfferCandidate(
                    offer_type="combo_clearance",
                    dedup_key=_make_dedup_key(
                        "combo_clearance", f"{top_star.item_name}+{slow.item_name}", period_end
                    ),
                    title_ar=f"كومبو تصريف: «{top_star.item_name}» + «{slow.item_name}»",
                    title_en=f"Clearance Combo: '{top_star.item_name}' + '{slow.item_name}'",
                    rationale=OfferEvidence(
                        summary_ar=(
                            f"الصنف «{slow.item_name}» بطيء الحركة (إيراد {slow.revenue} "
                            f"{base_currency}) مع مخزون مرتفع ({inv_match.current_qty})؛ "
                            f"دمجه مع الصنف النجم «{top_star.item_name}» يسرّع التصريف."
                        ),
                        summary_en=(
                            f"'{slow.item_name}' is slow-moving (revenue {slow.revenue} "
                            f"{base_currency}) with high stock ({inv_match.current_qty}); "
                            f"bundling with star item '{top_star.item_name}' accelerates turnover."
                        ),
                        metrics={
                            "slow_item": slow.item_name,
                            "star_item": top_star.item_name,
                            "current_qty": str(inv_match.current_qty),
                            "slow_revenue": str(slow.revenue),
                        },
                        period_start=period_start,
                        period_end=period_end,
                    ),
                    confidence_score=Decimal("0.7800"),
                    min_impact=min_imp,
                    max_impact=max_imp,
                    proposed_discount_pct=disc,
                    margin_protection_note_ar=note_ar,
                    margin_protection_note_en=note_en,
                    valid_from=valid_from,
                    valid_until=valid_until,
                    rule_version=RULE_VERSION,
                )
            )
            break

    # 2. Happy Hour / Slump-Hour Offer (OFR-02)
    if forecast.slump_hours and star_items:
        slump_hr = forecast.slump_hours[0]
        target_item = star_items[0]
        margin_pct = product_margin_overrides.get(target_item.item_name, restaurant_min_margin_pct)
        disc, note_ar, note_en = compute_safe_discount_pct(
            unit_price=avg_price_by_item.get(target_item.item_name, Decimal("0.00")),
            unit_cost=latest_cost_by_item.get(target_item.item_name),
            min_margin_pct=margin_pct,
            desired_discount_pct=Decimal("10.00"),
        )
        candidates.append(
            OfferCandidate(
                offer_type="happy_hour",
                dedup_key=_make_dedup_key(
                    "happy_hour", f"h{slump_hr.hour_of_day}:{target_item.item_name}", period_end
                ),
                title_ar=(
                    f"عرض ساعات الركود ({slump_hr.hour_of_day:02d}:00) "
                    f"على «{target_item.item_name}»"
                ),
                title_en=(
                    f"Happy Hour ({slump_hr.hour_of_day:02d}:00) on '{target_item.item_name}'"
                ),
                rationale=OfferEvidence(
                    summary_ar=(
                        f"الساعة {slump_hr.hour_of_day:02d}:00 تسجل متوسط طلب منخفض "
                        f"({slump_hr.avg_orders} طلب/يوم بمتوسط {slump_hr.avg_sales} "
                        f"{base_currency})."
                    ),
                    summary_en=(
                        f"Hour {slump_hr.hour_of_day:02d}:00 shows low average demand "
                        f"({slump_hr.avg_orders} orders/day, avg {slump_hr.avg_sales} "
                        f"{base_currency})."
                    ),
                    metrics={
                        "hour_of_day": slump_hr.hour_of_day,
                        "avg_orders": str(slump_hr.avg_orders),
                        "avg_sales": str(slump_hr.avg_sales),
                    },
                    period_start=period_start,
                    period_end=period_end,
                ),
                confidence_score=forecast.confidence_score or Decimal("0.7000"),
                min_impact=to_money(slump_hr.avg_sales * Decimal("0.15")),
                max_impact=to_money(slump_hr.avg_sales * Decimal("0.35")),
                proposed_discount_pct=disc,
                margin_protection_note_ar=note_ar,
                margin_protection_note_en=note_en,
                valid_from=valid_from,
                valid_until=valid_until,
                rule_version=RULE_VERSION,
            )
        )

    # 3. Optional Market Basket X+Y (OFR-04)
    for item_a, item_b, co_cnt, support, lift in _find_basket_pairs(sales):
        margin_pct = product_margin_overrides.get(item_b, restaurant_min_margin_pct)
        disc, note_ar, note_en = compute_safe_discount_pct(
            unit_price=avg_price_by_item.get(item_b, Decimal("0.00")),
            unit_cost=latest_cost_by_item.get(item_b),
            min_margin_pct=margin_pct,
            desired_discount_pct=Decimal("8.00"),
        )
        candidates.append(
            OfferCandidate(
                offer_type="bundle",
                dedup_key=_make_dedup_key("bundle", f"{item_a}+{item_b}", period_end),
                title_ar=f"باقة مترابطة: «{item_a}» + «{item_b}»",
                title_en=f"Basket Bundle: '{item_a}' + '{item_b}'",
                rationale=OfferEvidence(
                    summary_ar=(
                        f"تكرر شراء الصنفين معاً {co_cnt} مرة (Support={support}, Lift={lift})."
                    ),
                    summary_en=(
                        f"Items purchased together {co_cnt} times (Support={support}, Lift={lift})."
                    ),
                    metrics={"co_count": co_cnt, "support": str(support), "lift": str(lift)},
                    period_start=period_start,
                    period_end=period_end,
                ),
                confidence_score=Decimal("0.7500"),
                min_impact=Decimal("0.00"),
                max_impact=to_money(avg_price_by_item.get(item_b, Decimal("0.00")) * Decimal("10")),
                proposed_discount_pct=disc,
                margin_protection_note_ar=note_ar,
                margin_protection_note_en=note_en,
                valid_from=valid_from,
                valid_until=valid_until,
                rule_version=RULE_VERSION,
            )
        )

    return candidates
