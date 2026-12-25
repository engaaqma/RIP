"""Local restaurant business day calculation matching Oracle SQL logic (ARC-21, ETL-12)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo


def compute_business_date(
    sold_at_utc: datetime,
    timezone_name: str = "Asia/Aden",
    cutoff_hour: int = 4,
) -> date:
    """Convert a UTC timestamp into the restaurant's local business date.

    Orders placed before `cutoff_hour` (e.g. 02:30 AM when cutoff is 4) belong
    to the previous local calendar day.
    """
    if not 0 <= cutoff_hour <= 23:
        raise ValueError("cutoff_hour must be between 0 and 23")
    aware_utc = (
        sold_at_utc.replace(tzinfo=UTC)
        if sold_at_utc.tzinfo is None
        else sold_at_utc.astimezone(UTC)
    )
    local_dt = aware_utc.astimezone(ZoneInfo(timezone_name))
    if local_dt.hour < cutoff_hour:
        return (local_dt - timedelta(days=1)).date()
    return local_dt.date()
