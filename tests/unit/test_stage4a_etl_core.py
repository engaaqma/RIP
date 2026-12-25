"""Unit tests for Stage 4A.2 Sales ETL core: storage, security, schema, mapper, cleaner."""

from __future__ import annotations

import io
import zipfile
from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.schemas.canonical_schema import (
    ALLOWED_JOB_TRANSITIONS,
    MappingProfile,
    sanitize_extra_data,
)
from ai_service_fastapi.app.services.column_mapper import (
    build_mapping_preview,
    compute_header_fingerprint,
    detect_csv_encoding_and_delimiter,
    export_mapping_profile,
    import_mapping_profile,
    list_excel_sheets,
    map_columns,
    parse_tabular_file,
)
from ai_service_fastapi.app.services.data_cleaner import (
    clean_sales_rows,
    detect_date_ambiguity,
    evaluate_feature_gating,
    normalize_arabic_text,
    normalize_digits,
    parse_date_value,
    parse_decimal_number,
    parse_time_value,
)
from ai_service_fastapi.app.services.storage import LocalStorageBackend
from ai_service_fastapi.app.services.upload_security import (
    OLE2_MAGIC,
    sanitize_filename,
    sanitize_formula_cell,
    validate_and_inspect_upload,
)

ROOT = Path(__file__).resolve().parents[2]


def _make_minimal_xlsx_bytes(extra_entries: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
        if extra_entries:
            for name, data in extra_entries.items():
                zf.writestr(name, data)
    return buf.getvalue()


def test_local_storage_backend_save_read_delete_and_traversal_guard(tmp_path: Path) -> None:
    backend = LocalStorageBackend(tmp_path / "uploads")
    rest_id = uuid7()
    payload = b"order_date,item_name,quantity,unit_price\n2026-12-01,Tea,2,500\n"
    stored = backend.save(restaurant_id=rest_id, file_ext="csv", content=payload)

    assert stored.size_bytes == len(payload)
    assert len(stored.sha256_hash) == 64
    assert backend.exists(stored.storage_key)
    assert backend.read_bytes(stored.storage_key) == payload

    assert backend.delete(stored.storage_key) is True
    assert backend.delete(stored.storage_key) is False
    assert not backend.exists(stored.storage_key)

    for bad_key in ("../secret.txt", "/etc/passwd", "a/../../b", "C:\\win\\x", "a\x00b"):
        with pytest.raises(ValueError):
            backend.read_bytes(bad_key)
    with pytest.raises(ValueError):
        backend.save(restaurant_id=rest_id, file_ext="csv;rm", content=b"x")
    with pytest.raises(FileNotFoundError):
        backend.read_bytes(f"{rest_id.hex}/missing.csv")


def test_upload_security_formats_xls_magic_zip_bomb_and_formulas() -> None:
    cfg = Settings(
        upload_max_bytes=2 * 1024 * 1024,
        upload_max_xlsx_uncompressed_bytes=2 * 1024 * 1024,
        upload_max_xlsx_compression_ratio=20,
        upload_max_xlsx_entries=10,
    )

    # Legacy .xls MUST include literal phrase "احفظ الملف بصيغة xlsx" (ETL-14)
    with pytest.raises(AppError) as xls_exc:
        validate_and_inspect_upload("sales.xls", b"anything", cfg)
    assert xls_exc.value.status_code == 422
    assert "احفظ الملف بصيغة xlsx" in xls_exc.value.message_ar

    # OLE2 binary disguised as .xlsx also rejected with same guidance
    with pytest.raises(AppError) as fake_xlsx:
        validate_and_inspect_upload("sales.xlsx", OLE2_MAGIC + b"\x00" * 32, cfg)
    assert "احفظ الملف بصيغة xlsx" in fake_xlsx.value.message_ar

    # Empty, oversized, unsupported extension, corrupt xlsx, fake csv
    with pytest.raises(AppError) as empty_exc:
        validate_and_inspect_upload("a.csv", b"", cfg)
    assert empty_exc.value.code == "EMPTY_FILE"

    with pytest.raises(AppError) as big_exc:
        validate_and_inspect_upload("a.csv", b"x" * (cfg.upload_max_bytes + 1), cfg)
    assert big_exc.value.status_code == 413

    with pytest.raises(AppError):
        validate_and_inspect_upload("malware.exe", b"MZ1234", cfg)

    with pytest.raises(AppError) as corrupt_exc:
        validate_and_inspect_upload("bad.xlsx", b"not-a-zip-archive", cfg)
    assert corrupt_exc.value.code == "CORRUPT_FILE"

    with pytest.raises(AppError) as bad_zip_exc:
        validate_and_inspect_upload("bad2.xlsx", b"PK\x03\x04broken", cfg)
    assert bad_zip_exc.value.code == "CORRUPT_FILE"

    with pytest.raises(AppError) as fake_csv:
        validate_and_inspect_upload("fake.csv", b"PK\x03\x04binary", cfg)
    assert fake_csv.value.code == "INVALID_FILE_SIGNATURE"

    with pytest.raises(AppError) as bin_csv:
        validate_and_inspect_upload("bin.csv", b"col1,col2\n\x00\x01", cfg)
    assert bin_csv.value.code == "CORRUPT_FILE"

    # Zip-bomb detection: excessive uncompressed size / compression ratio
    bomb_data = _make_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": b"0" * (3 * 1024 * 1024)})
    with pytest.raises(AppError) as bomb_exc:
        validate_and_inspect_upload("bomb.xlsx", bomb_data, cfg)
    assert bomb_exc.value.code == "ZIP_BOMB_DETECTED"

    # High entry count zip-bomb
    many_entries = {f"xl/s{i}.xml": b"<x/>" for i in range(15)}
    with pytest.raises(AppError) as many_exc:
        validate_and_inspect_upload("many.xlsx", _make_minimal_xlsx_bytes(many_entries), cfg)
    assert many_exc.value.code == "ZIP_BOMB_DETECTED"

    # Valid sample xlsx passes
    ar_bytes = (ROOT / "sample_data" / "restaurant_a_arabic.xlsx").read_bytes()
    v_ok = validate_and_inspect_upload("../../dir/restaurant_a_arabic.xlsx", ar_bytes, cfg)
    assert v_ok.sanitized_filename == "restaurant_a_arabic.xlsx"
    assert v_ok.file_ext == "xlsx"
    assert len(v_ok.sha256_hash) == 64

    # Formula Injection neutralization
    assert sanitize_formula_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_formula_cell("+SUM(A1:A2)") == "'+SUM(A1:A2)"
    assert sanitize_formula_cell("@IMPORTXML('x')") == "'@IMPORTXML('x')"
    assert sanitize_formula_cell("-1+2") == "'-1+2"
    assert sanitize_formula_cell("-125.50") == "-125.50"
    assert sanitize_filename("..\\..\\evil\x00name.csv") == "evilname.csv"


def test_canonical_extra_data_pii_scrubbing_and_size_cap() -> None:
    cleaned, dropped = sanitize_extra_data(
        {
            "notes": "No onions",
            "card_pan": "4532-0151-1283-0366",
            "customer_comment": "paid via 4532 0151 1283 0366",
            "رقم_الهوية": "1234567890",
            "passport": "A1234567",
            "ref_code": "A9876543",
            "national_val": "010203040506",
            "formula_note": "=1+1",
            "amount_dec": Decimal("12.50"),
        },
        max_bytes=512,
    )
    assert "notes" in cleaned
    assert cleaned["formula_note"] == "'=1+1"
    assert cleaned["amount_dec"] == "12.50"
    for secret_key in (
        "card_pan",
        "customer_comment",
        "رقم_الهوية",
        "passport",
        "ref_code",
        "national_val",
    ):
        assert secret_key not in cleaned
        assert secret_key in dropped

    # Oversized extra_data trims safely
    big_cleaned, big_dropped = sanitize_extra_data(
        {f"k{i}": "x" * 100 for i in range(10)}, max_bytes=250
    )
    assert len(big_cleaned) < 10
    assert any(":size_limit" in d for d in big_dropped)
    assert "awaiting_mapping" in ALLOWED_JOB_TRANSITIONS["parsing"]


def test_column_mapper_40_plus_pos_headers_accuracy_and_threshold() -> None:
    # 44 realistic Arabic & English POS column names (expected canonical field)
    cases: list[tuple[str, str]] = [
        ("date", "date"),
        ("order_date", "date"),
        ("invoice date", "date"),
        ("sale_date", "date"),
        ("تاريخ الفاتورة", "date"),
        ("تاريخ الطلب", "date"),
        ("التاريخ", "date"),
        ("تاريخ البيع", "date"),
        ("item_name", "item_name"),
        ("product", "item_name"),
        ("dish_name", "item_name"),
        ("اسم الصنف", "item_name"),
        ("المنتج", "item_name"),
        ("اسم الوجبة", "item_name"),
        ("المادة", "item_name"),
        ("quantity", "quantity"),
        ("qty", "quantity"),
        ("units_sold", "quantity"),
        ("الكمية", "quantity"),
        ("العدد", "quantity"),
        ("unit_price", "unit_price"),
        ("price", "unit_price"),
        ("selling price", "unit_price"),
        ("سعر الوحدة", "unit_price"),
        ("السعر", "unit_price"),
        ("total_sales", "total_sales"),
        ("net_total", "total_sales"),
        ("grand total", "total_sales"),
        ("الإجمالي", "total_sales"),
        ("صافي المبيعات", "total_sales"),
        ("cost", "cost"),
        ("unit_cost", "cost"),
        ("التكلفة", "cost"),
        ("سعر التكلفة", "cost"),
        ("category", "category"),
        ("category_name", "category"),
        ("التصنيف", "category"),
        ("الفئة", "category"),
        ("stock_qty", "stock_qty"),
        ("stock_on_hand", "stock_qty"),
        ("المخزون", "stock_qty"),
        ("order_time", "order_time"),
        ("وقت الطلب", "order_time"),
        ("branch_name", "branch"),
        ("الفرع", "branch"),
        ("cashier", "staff_name"),
        ("اسم الكاشير", "staff_name"),
    ]
    assert len(cases) >= 40

    correct = 0
    for header, expected in cases:
        mapped = map_columns([header], threshold=0.6)
        if mapped[0].status == "mapped" and mapped[0].canonical_field == expected:
            correct += 1
    accuracy = correct / len(cases)
    assert accuracy >= 0.90, f"Expected >=90% accuracy on POS headers, got {accuracy:.2%}"

    # Unrelated header stays unmapped below 0.6 threshold (ETL-02)
    unmapped = map_columns(["xyz_random_internal_flag_99"], threshold=0.6)
    assert unmapped[0].status == "unmapped"
    assert unmapped[0].canonical_field is None
    assert unmapped[0].confidence < 0.6


def test_csv_windows1256_semicolon_fingerprint_profile_and_preview() -> None:
    # Arabic CSV encoded in windows-1256 with semicolon delimiter and banner row
    text = (
        "تقرير مبيعات المطعم\n"
        "التاريخ;اسم الصنف;الكمية;السعر;ملاحظات\n"
        "2026-12-01;شاورما دجاج;2;1500;=SUM(1,2)\n"
        "2026-12-01;برغر لحم;1;2500;عادي\n"
    )
    raw = text.encode("windows-1256")
    enc, delim = detect_csv_encoding_and_delimiter(raw)
    assert enc == "windows-1256"
    assert delim == ";"

    parsed = parse_tabular_file(raw, "csv")
    assert parsed.header_row_index == 1
    assert parsed.headers[1] == "اسم الصنف"
    assert len(parsed.rows) == 2

    fp1 = compute_header_fingerprint(parsed.headers)
    fp2 = compute_header_fingerprint(["تاريخ", "اسم الصنف", "الكمية", "السعر", "ملاحظات"])
    assert len(fp1) == 64
    assert fp1 != fp2

    profile = MappingProfile(
        header_fingerprint=fp1,
        mappings={
            "التاريخ": "date",
            "اسم الصنف": "item_name",
            "الكمية": "quantity",
            "السعر": "unit_price",
        },
        header_row_index=parsed.header_row_index,
        encoding=parsed.encoding,
        delimiter=parsed.delimiter,
    )
    restored = import_mapping_profile(export_mapping_profile(profile))
    assert restored == profile

    preview = build_mapping_preview(parsed.rows, parsed.headers, profile.mappings, limit=10)
    assert len(preview) == 2
    assert preview[0]["before"]["ملاحظات"] == "'=SUM(1,2)"
    assert preview[0]["after"]["item_name"] == "شاورما دجاج"


def test_arabic_normalization_digits_dates_ambiguity_and_excel_serial() -> None:
    assert normalize_digits("١٢٣٫٤٥") == "123.45"
    assert normalize_arabic_text("بُرْغـرٌ أَحْمَدُ / ى") == normalize_arabic_text("برغر احمد ي")
    assert parse_decimal_number("١٬٥٠٠٫٥٠ ر.ي") == Decimal("1500.50")
    assert parse_decimal_number("12,50") == Decimal("12.50")
    assert parse_time_value("02:30 م") == time(14, 30)
    assert parse_time_value(0.5) == time(12, 0)

    # Excel serial date 46357 -> 2026-12-01
    d_ser, _, err_ser = parse_date_value(46357)
    assert err_ser is None
    assert d_ser == date(2026, 12, 1)

    # Ambiguous dd/mm vs mm/dd MUST NOT guess (ETL-04)
    assert detect_date_ambiguity(["03/04/2026", "05/06/2026"]) == "AMBIGUOUS"
    assert detect_date_ambiguity(["25/12/2026", "03/04/2026"]) == "DMY"
    assert detect_date_ambiguity(["12/25/2026", "03/04/2026"]) == "MDY"

    d_amb, _, err_amb = parse_date_value("03/04/2026", date_order=None)
    assert d_amb is None
    assert err_amb == "AMBIGUOUS_DATE"

    d_dmy, _, err_dmy = parse_date_value("03/04/2026", date_order="DMY")
    assert err_dmy is None
    assert d_dmy == date(2026, 4, 3)

    d_mdy, _, err_mdy = parse_date_value("03/04/2026", date_order="MDY")
    assert err_mdy is None
    assert d_mdy == date(2026, 3, 4)


def test_clean_sales_rows_sample_files_fx_gating_dedup_and_feature_gating() -> None:
    rest_id = uuid7()

    # 1. Sample Arabic xlsx (header on row index 3, includes 01:30 order -> previous business day!)
    ar_bytes = (ROOT / "sample_data" / "restaurant_a_arabic.xlsx").read_bytes()
    sheets = list_excel_sheets(ar_bytes)
    assert "مبيعات الكاشير" in sheets
    ar_table = parse_tabular_file(ar_bytes, "xlsx")
    assert ar_table.header_row_index == 3
    ar_cands = map_columns(ar_table.headers, ar_table.rows)
    ar_map = {c.source_column: c.canonical_field for c in ar_cands if c.canonical_field}
    assert {"date", "item_name", "quantity", "unit_price", "total_sales"}.issubset(ar_map.values())

    ar_clean = clean_sales_rows(
        restaurant_id=rest_id,
        headers=ar_table.headers,
        rows=ar_table.rows,
        column_mapping=ar_map,
        timezone_name="Asia/Aden",
        business_day_cutoff_hour=4,
        base_currency="YER",
        date_order_hint="DMY",
    )
    assert ar_clean.inserted_ready_rows == len(ar_table.rows)
    assert all(isinstance(r.total_sales, Decimal) for r in ar_clean.valid_rows)
    # 02/12/2026 01:30 AM local (< 04:00 cutoff) belongs to 2026-12-01 (ARC-21 / ETL-12)
    late_night = next(r for r in ar_clean.valid_rows if "معصوب" in r.item_name)
    assert late_night.business_date == date(2026, 12, 1)
    assert all(g.available for g in ar_clean.feature_gating)

    # 2. Sample English CSV
    en_bytes = (ROOT / "sample_data" / "restaurant_b_english.csv").read_bytes()
    en_table = parse_tabular_file(en_bytes, "csv")
    en_cands = map_columns(en_table.headers, en_table.rows)
    en_map = {c.source_column: c.canonical_field for c in en_cands if c.canonical_field}
    en_clean = clean_sales_rows(
        restaurant_id=rest_id,
        headers=en_table.headers,
        rows=en_table.rows,
        column_mapping=en_map,
    )
    assert en_clean.inserted_ready_rows == 5
    spicy = next(r for r in en_clean.valid_rows if r.item_name == "Spicy Fries")
    assert spicy.business_date == date(2026, 12, 1)

    # 3. Ambiguous dates halt cleaning cleanly without guessing
    amb_res = clean_sales_rows(
        restaurant_id=rest_id,
        headers=["date", "item_name", "quantity", "unit_price"],
        rows=[["03/04/2026", "Tea", "1", "500"]],
        column_mapping={
            "date": "date",
            "item_name": "item_name",
            "quantity": "quantity",
            "unit_price": "unit_price",
        },
    )
    assert amb_res.needs_date_clarification is True
    assert amb_res.issues[0].issue_code == "AMBIGUOUS_DATE"

    # 4. MISSING_FX_RATE holds rows as blocking with reprocess_ref; never guesses (ETL-11)
    fx_res = clean_sales_rows(
        restaurant_id=rest_id,
        headers=["date", "item_name", "quantity", "unit_price", "currency"],
        rows=[
            ["2026-12-01", "Steak", "2", "10", "USD"],
            ["2026-12-01", "Juice", "1", "500", "YER"],
            ["2026-12-01", "Juice", "1", "500", "YER"],
            ["bad-date", "Soup", "1", "300", "YER"],
            ["2026-12-01", "Salad", "-1", "300", "YER"],
        ],
        column_mapping={
            "date": "date",
            "item_name": "item_name",
            "quantity": "quantity",
            "unit_price": "unit_price",
        },
        base_currency="YER",
        exchange_rates={},
    )
    assert fx_res.blocked_fx_rows == 1
    assert fx_res.rejected_rows == 2
    assert fx_res.inserted_ready_rows == 2  # Distinct occurrence indices for identical POS lines
    fx_issue = next(i for i in fx_res.issues if i.issue_code == "MISSING_FX_RATE")
    assert fx_issue.severity == "blocking"
    assert fx_issue.missing_currency == "USD"
    assert fx_issue.effective_date == date(2026, 12, 1)
    assert fx_issue.reprocess_ref == "chunk:0:row:1"

    # Providing FX rate resolves held row accurately with Decimal HALF_UP
    fx_resolved = clean_sales_rows(
        restaurant_id=rest_id,
        headers=["date", "item_name", "quantity", "unit_price", "currency"],
        rows=[["2026-12-01", "Steak", "2", "10.00", "USD"]],
        column_mapping={
            "date": "date",
            "item_name": "item_name",
            "quantity": "quantity",
            "unit_price": "unit_price",
        },
        base_currency="YER",
        exchange_rates={("USD", date(2026, 12, 1)): Decimal("530.50")},
    )
    assert fx_resolved.blocked_fx_rows == 0
    assert fx_resolved.valid_rows[0].base_total_sales == Decimal("10610.00")

    # 5. Graceful Feature Gating when cost, order_time, stock_qty missing (ETL-16)
    gating = evaluate_feature_gating(mapped_fields={"date", "item_name", "quantity", "unit_price"})
    assert all(not g.available and g.reason_code == "FEATURE_UNAVAILABLE" for g in gating)
    assert any("التكلفة" in (g.message_ar or "") for g in gating)

    # 6. Pre-seeded seen_hashes triggers DUPLICATE_ROW skipping
    first_hash = fx_resolved.valid_rows[0].deterministic_hash
    dup_res = clean_sales_rows(
        restaurant_id=rest_id,
        headers=["date", "item_name", "quantity", "unit_price", "currency"],
        rows=[["2026-12-01", "Steak", "2", "10.00", "USD"]],
        column_mapping={
            "date": "date",
            "item_name": "item_name",
            "quantity": "quantity",
            "unit_price": "unit_price",
        },
        base_currency="YER",
        exchange_rates={("USD", date(2026, 12, 1)): Decimal("530.50")},
        seen_hashes={first_hash},
    )
    assert dup_res.skipped_duplicate_rows == 1
    assert any(i.issue_code == "DUPLICATE_ROW" for i in dup_res.issues)

    # 7. Missing required mapping, formula-injected item, total->unit_price, unsupported currency
    miss_map = clean_sales_rows(
        restaurant_id=rest_id,
        headers=["date", "item_name"],
        rows=[["2026-12-01", "Tea"]],
        column_mapping={"date": "date", "item_name": "item_name"},
    )
    assert miss_map.issues[0].issue_code == "MISSING_REQUIRED_MAPPING"

    edge_res = clean_sales_rows(
        restaurant_id=rest_id,
        headers=["date", "item_name", "quantity", "total_sales", "cost", "stock_qty", "currency"],
        rows=[
            ["2026-12-01", "=EVIL()", "2", "1000", "bad", "bad", "YER"],
            ["2026-12-01", "", "1", "500", "100", "5", "YER"],
            ["2026-12-01", "Tea", "1", "bad", "100", "5", "YER"],
            ["2026-12-01", "Coffee", "1", "500", "100", "5", "EUR"],
        ],
        column_mapping={
            "date": "date",
            "item_name": "item_name",
            "quantity": "quantity",
            "total_sales": "total_sales",
            "cost": "cost",
            "stock_qty": "stock_qty",
        },
        base_currency="YER",
    )
    assert edge_res.valid_rows[0].item_name == "'=EVIL()"
    assert edge_res.valid_rows[0].unit_price == Decimal("500.00")
    codes = {i.issue_code for i in edge_res.issues}
    assert {
        "FORMULA_SANITIZED",
        "INVALID_COST",
        "INVALID_STOCK",
        "MISSING_ITEM_NAME",
        "INVALID_MONEY",
        "UNSUPPORTED_CURRENCY",
    }.issubset(codes)
