"""Headless Matplotlib/Seaborn PNG chart generator (ANA-02, ARC-04, DEF-19, SEC-05).

Uses Agg backend with bounded data points, figure cleanup, and ASCII fallback labels
so LGPL BiDi dependencies are never needed (ADR-0002, DEF-19).
"""

from __future__ import annotations

import base64
import io

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import seaborn as sns  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from ai_service_fastapi.app.schemas.analytics import (  # noqa: E402
    DailyRevenuePoint,
    ItemPerformanceMetric,
)

MAX_CHART_POINTS = 90


def _fig_to_base64(fig: Figure) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
    buf.seek(0)
    return base64.b64encode(buf.read()).decode("ascii")


def render_daily_sales_chart(
    points: list[DailyRevenuePoint],
    *,
    base_currency: str,
) -> tuple[str, int]:
    """Render bounded daily revenue chart as Base64 PNG."""
    bounded = points[-MAX_CHART_POINTS:]
    sns.set_theme(style="whitegrid")
    fig, ax = plt.subplots(figsize=(8, 3.8))
    try:
        if not bounded:
            ax.text(0.5, 0.5, "No sales data in period", ha="center", va="center", fontsize=12)
            ax.set_axis_off()
        else:
            dates = [p.business_date.isoformat() for p in bounded]
            totals = [float(p.total_sales) for p in bounded]
            sns.barplot(x=dates, y=totals, color="#1F4E3D", ax=ax)
            ax.set_title(f"Daily Sales Revenue ({base_currency})")
            ax.set_xlabel("Business Date")
            ax.set_ylabel(f"Sales ({base_currency})")
            if len(dates) > 10:
                step = max(1, len(dates) // 8)
                for idx, label in enumerate(ax.get_xticklabels()):
                    if idx % step != 0:
                        label.set_visible(False)
            plt.setp(ax.get_xticklabels(), rotation=35, ha="right", fontsize=8)
        return _fig_to_base64(fig), len(bounded)
    finally:
        plt.close(fig)


def render_top_items_chart(
    items: list[ItemPerformanceMetric],
    *,
    base_currency: str,
) -> tuple[str, int]:
    """Render top items revenue horizontal bar chart as Base64 PNG (DEF-19)."""
    bounded = items[:10]
    sns.set_theme(style="whitegrid")
    fig, ax = plt.subplots(figsize=(8, 3.8))
    try:
        if not bounded:
            ax.text(0.5, 0.5, "No item metrics available", ha="center", va="center", fontsize=12)
            ax.set_axis_off()
        else:
            labels = [
                it.item_name if it.item_name.isascii() else f"Item #{idx + 1}"
                for idx, it in enumerate(bounded)
            ]
            revenues = [float(it.revenue) for it in bounded]
            sns.barplot(x=revenues, y=labels, color="#D4A24C", ax=ax)
            ax.set_title(f"Top Items by Revenue ({base_currency})")
            ax.set_xlabel(f"Revenue ({base_currency})")
            ax.set_ylabel("Item")
        return _fig_to_base64(fig), len(bounded)
    finally:
        plt.close(fig)
