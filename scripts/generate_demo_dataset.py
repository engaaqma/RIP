"""Generate realistic 35-day Yemeni restaurant demo dataset for defense (UX-10).

Story embedded in the data:
- Star item: شاورما دجاج (Chicken Shawarma) — strong upward trend
- Declining/slow item with high stock: كيكة التمر (Dates Cake) — combo clearance candidate
- Slump hour: 15:00 (3 PM) — Happy Hour candidate
- Low-stock alert item: طماطم طازجة (qty 3 <= reorder_threshold 10)
"""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_CSV = ROOT / "sample_data" / "demo_restaurant_sales.csv"


def generate_demo_csv(out_path: Path = OUT_CSV, days: int = 35) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    start = date.today() - timedelta(days=days - 1)
    rows: list[list[str]] = []

    for d_idx in range(days):
        bdate = start + timedelta(days=d_idx)
        star_qty = 2 + (d_idx // 5)
        for hr, is_slump in [(10, False), (13, False), (15, True), (20, False)]:
            sold_at = datetime(bdate.year, bdate.month, bdate.day, hr, 15, tzinfo=UTC)
            qty = 1 if is_slump else star_qty
            unit_price = Decimal("1500.00")
            unit_cost = Decimal("700.00")
            rows.append(
                [
                    bdate.isoformat(),
                    sold_at.strftime("%H:%M"),
                    "شاورما دجاج",
                    "مشويات وسندويتشات",
                    str(qty),
                    str(unit_price),
                    str(unit_price * qty),
                    str(unit_cost * qty),
                    "YER",
                ]
            )
            if not is_slump:
                rows.append(
                    [
                        bdate.isoformat(),
                        sold_at.strftime("%H:%M"),
                        "برغر لحم",
                        "برغر",
                        "2",
                        "2000.00",
                        "4000.00",
                        "2200.00",
                        "YER",
                    ]
                )
        # Slow item once a day at 20:45
        rows.append(
            [
                bdate.isoformat(),
                "20:45",
                "كيكة التمر",
                "حلويات",
                "1",
                "1000.00",
                "1000.00",
                "500.00",
                "YER",
            ]
        )

    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "تاريخ الطلب",
                "وقت الطلب",
                "اسم الصنف",
                "التصنيف",
                "الكمية",
                "سعر الوحدة",
                "الإجمالي",
                "التكلفة",
                "العملة",
            ]
        )
        writer.writerows(rows)
    return out_path


if __name__ == "__main__":
    dest = generate_demo_csv()
    print(f"Generated demo dataset at {dest}")
