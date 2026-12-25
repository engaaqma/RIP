"""Stage 1 & Core unit tests: sample_data, Decimal money, business_date, UUID v7, migrations."""

from __future__ import annotations

import csv
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from ai_service_fastapi.app.core.business_time import compute_business_date
from ai_service_fastapi.app.core.ids import raw16_to_uuid, uuid7, uuid_to_raw16
from ai_service_fastapi.app.core.money import to_money
from scripts.db_migrate import MIGRATIONS, compute_checksum, split_oracle_script

ROOT = Path(__file__).resolve().parents[2]


def test_sample_data_files_exist_and_parse() -> None:
    ar_path = ROOT / "sample_data" / "restaurant_a_arabic.xlsx"
    en_path = ROOT / "sample_data" / "restaurant_b_english.csv"
    tpl_path = ROOT / "sample_data" / "standard_template.xlsx"

    assert ar_path.exists()
    assert en_path.exists()
    assert tpl_path.exists()

    wb_ar = openpyxl.load_workbook(ar_path, read_only=True)
    ws_ar = wb_ar.active
    assert ws_ar is not None
    rows_ar = list(ws_ar.iter_rows(values_only=True))
    assert len(rows_ar) >= 10
    assert rows_ar[3][0] == "تاريخ الفاتورة"

    wb_tpl = openpyxl.load_workbook(tpl_path, read_only=True)
    assert "sales_data" in wb_tpl.sheetnames
    assert "instructions" in wb_tpl.sheetnames

    with en_path.open("r", encoding="utf-8-sig", newline="") as f:
        csv_rows = list(csv.reader(f))
    assert csv_rows[0][:3] == ["order_date", "order_time", "product"]
    assert len(csv_rows) >= 6


def test_money_decimal_half_up_and_no_float() -> None:
    assert to_money("10.005") == Decimal("10.01")
    assert to_money("10.004") == Decimal("10.00")
    assert to_money(Decimal("1500.125")) == Decimal("1500.13")
    assert to_money(42) == Decimal("42.00")
    with pytest.raises(TypeError):
        to_money(12.34)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        to_money("not-a-number")
    with pytest.raises(ValueError):
        to_money(Decimal("NaN"))


def test_business_date_cutoff_logic() -> None:
    # Asia/Aden is UTC+3: 23:30 UTC = 02:30 local (< 04:00 cutoff -> 2026-12-01)
    dt_before_cutoff = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
    assert compute_business_date(dt_before_cutoff, "Asia/Aden", 4).isoformat() == "2026-12-01"

    # 2026-12-02 01:00 UTC = 2026-12-02 04:00 local (>= 04:00 cutoff -> 2026-12-02)
    dt_at_cutoff = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)
    assert compute_business_date(dt_at_cutoff, "Asia/Aden", 4).isoformat() == "2026-12-02"

    with pytest.raises(ValueError):
        compute_business_date(dt_at_cutoff, "Asia/Aden", 24)


def test_logging_redacts_secrets() -> None:
    from ai_service_fastapi.app.core.logging import _add_request_id, configure_logging

    configure_logging("INFO")
    cleaned = _add_request_id(
        None,
        "info",
        {
            "event": "test",
            "password": "my-secret-password",
            "nested": [{"refresh_token": "abc", "ok": 1}],
        },
    )
    assert cleaned["password"] == "[REDACTED]"
    assert cleaned["nested"][0]["refresh_token"] == "[REDACTED]"
    assert cleaned["nested"][0]["ok"] == 1
    assert "request_id" in cleaned


def test_uuid7_format_and_raw16_roundtrip() -> None:
    u1 = uuid7(1_700_000_000_000)
    u2 = uuid7(1_700_000_000_001)
    assert u1.version == 7
    assert u2.version == 7
    assert u1 < u2
    raw = uuid_to_raw16(u1)
    assert len(raw) == 16
    assert raw16_to_uuid(raw) == u1


def test_migrations_manifest_and_script_splitter() -> None:
    assert len(MIGRATIONS) == 10
    for step in MIGRATIONS:
        assert step.sql_path.exists(), f"Missing migration {step.sql_path}"
        checksum = compute_checksum(step.sql_path)
        assert len(checksum) == 64
        stmts = split_oracle_script(step.sql_path.read_text(encoding="utf-8"))
        assert len(stmts) >= 1
        if step.rollback_path is not None:
            assert step.rollback_path.exists()
