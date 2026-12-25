"""Automatic column mapping, header detection, CSV/Excel parsing, and profiles (ETL-01..08)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import openpyxl
from rapidfuzz import fuzz

from ai_service_fastapi.app.schemas.canonical_schema import (
    ColumnMappingCandidate,
    MappingProfile,
)
from ai_service_fastapi.app.services.data_cleaner import (
    normalize_arabic_text,
    parse_date_value,
    parse_decimal_number,
    parse_time_value,
)
from ai_service_fastapi.app.services.upload_security import sanitize_formula_cell

# Arabic & English POS synonym dictionary tailored for Yemen & regional restaurants (ETL-01)
CANONICAL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "date": (
        "date",
        "order date",
        "invoice date",
        "sale date",
        "sales date",
        "bill date",
        "txn date",
        "transaction date",
        "created date",
        "تاريخ",
        "التاريخ",
        "تاريخ الفاتورة",
        "تاريخ الطلب",
        "تاريخ البيع",
        "تاريخ العملية",
        "يوم البيع",
        "تاريخ السند",
    ),
    "item_name": (
        "item name",
        "item",
        "product",
        "product name",
        "dish",
        "dish name",
        "menu item",
        "description",
        "sku name",
        "اسم الصنف",
        "الصنف",
        "اسم المنتج",
        "المنتج",
        "اسم الوجبة",
        "الوجبة",
        "المادة",
        "اسم المادة",
        "البيان",
        "الطبق",
    ),
    "quantity": (
        "quantity",
        "qty",
        "count",
        "units",
        "units sold",
        "sold qty",
        "order qty",
        "pcs",
        "الكمية",
        "كمية",
        "العدد",
        "عدد",
        "عدد القطع",
        "الكمية المباعة",
        "مقدار",
    ),
    "unit_price": (
        "unit price",
        "price",
        "item price",
        "selling price",
        "sale price",
        "rate",
        "unit rate",
        "سعر الوحدة",
        "السعر",
        "سعر البيع",
        "سعر الصنف",
        "سعر القطعة",
        "سعر الحبة",
        "القيمة المفردة",
    ),
    "total_sales": (
        "total sales",
        "total",
        "net total",
        "grand total",
        "line total",
        "total price",
        "amount",
        "net amount",
        "revenue",
        "sales amount",
        "subtotal",
        "الإجمالي",
        "الاجمالي",
        "المجموع",
        "صافي المبيعات",
        "إجمالي المبيعات",
        "القيمة الإجمالية",
        "المبلغ",
        "صافي الفاتورة",
        "الإجمالي النهائي",
        "اجمالي السطر",
    ),
    "cost": (
        "cost",
        "unit cost",
        "item cost",
        "cogs",
        "purchase price",
        "cost price",
        "التكلفة",
        "تكلفة",
        "تكلفة الوحدة",
        "تكلفة الصنف",
        "سعر التكلفة",
        "سعر الشراء",
        "الكلفة",
    ),
    "category": (
        "category",
        "category name",
        "group",
        "product group",
        "department",
        "section",
        "type",
        "التصنيف",
        "الفئة",
        "المجموعة",
        "القسم",
        "تصنيف الصنف",
        "نوع الصنف",
        "نوع الوجبة",
    ),
    "stock_qty": (
        "stock qty",
        "stock",
        "stock on hand",
        "on hand",
        "inventory",
        "inventory qty",
        "available qty",
        "balance qty",
        "remaining qty",
        "المخزون",
        "الرصيد",
        "كمية المخزون",
        "المتوفر",
        "الكمية المتوفرة",
        "رصيد المخزون",
        "المتبقي",
        "كمية متاحة",
    ),
    "order_time": (
        "order time",
        "time",
        "sale time",
        "invoice time",
        "hour",
        "created time",
        "وقت الطلب",
        "الوقت",
        "وقت الفاتورة",
        "وقت البيع",
        "الساعة",
        "زمن الطلب",
        "توقيت الطلب",
    ),
    "branch": (
        "branch",
        "branch name",
        "store",
        "store name",
        "location",
        "outlet",
        "shop",
        "الفرع",
        "اسم الفرع",
        "الموقع",
        "المحل",
        "نقطة البيع",
        "الصالة",
    ),
    "staff_name": (
        "staff name",
        "staff",
        "cashier",
        "cashier name",
        "employee",
        "employee name",
        "waiter",
        "server",
        "user",
        "اسم الموظف",
        "الموظف",
        "الكاشير",
        "اسم الكاشير",
        "النادل",
        "البائع",
        "المستخدم",
        "المسؤول",
    ),
}

_NORMALIZED_SYNONYMS: dict[str, tuple[str, ...]] = {
    field: tuple(dict.fromkeys(normalize_arabic_text(s) for s in syns))
    for field, syns in CANONICAL_SYNONYMS.items()
}


@dataclass(frozen=True)
class ParsedTable:
    """Tabular data extracted from CSV or Excel after sheet/header/encoding detection."""

    headers: list[str]
    rows: list[list[Any]]
    header_row_index: int
    sheet_name: str | None = None
    available_sheets: list[str] | None = None
    encoding: str | None = None
    delimiter: str | None = None


def compute_header_fingerprint(headers: Sequence[str]) -> str:
    """Deterministic SHA-256 fingerprint of normalized header names (ETL-07)."""
    normalized = [normalize_arabic_text(str(h or "")) for h in headers]
    canonical_joined = "|".join(h for h in normalized if h)
    return hashlib.sha256(canonical_joined.encode("utf-8")).hexdigest()


def detect_csv_encoding_and_delimiter(raw_bytes: bytes) -> tuple[str, str]:
    """Detect CSV encoding (UTF-8 BOM, UTF-8, Windows-1256) and delimiter (, ; tab) (ETL-06)."""
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        try:
            raw_bytes.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            encoding = "windows-1256"

    sample_text = raw_bytes.decode(encoding, errors="replace")[:8192]
    lines = [ln for ln in sample_text.splitlines() if ln.strip()][:10]
    if not lines:
        return encoding, ","

    scores: dict[str, int] = {}
    for delim in (",", ";", "\t"):
        pos_counts = [ln.count(delim) for ln in lines if ln.count(delim) > 0]
        if not pos_counts:
            scores[delim] = 0
            continue
        mode_count = max(set(pos_counts), key=pos_counts.count)
        consistent = sum(1 for c in pos_counts if c == mode_count)
        scores[delim] = mode_count * consistent

    best = max(scores, key=lambda d: scores[d])
    return encoding, (best if scores[best] > 0 else ",")


def _synonym_hit(cell_text: str) -> bool:
    norm = normalize_arabic_text(cell_text)
    if not norm:
        return False
    for syns in _NORMALIZED_SYNONYMS.values():
        if norm in syns:
            return True
    return False


def detect_header_row(rows: Sequence[Sequence[Any]], *, scan_limit: int = 15) -> int:
    """Identify the true header row index, skipping title/banner/empty rows (ETL-05)."""
    best_idx = 0
    best_score = -1.0

    for idx, row in enumerate(rows[:scan_limit]):
        non_empty = [str(c).strip() for c in row if c is not None and str(c).strip() != ""]
        if len(non_empty) < 2:
            continue
        text_cells = sum(1 for v in non_empty if not v.replace(".", "", 1).isdigit())
        unique_ratio = len(set(non_empty)) / len(non_empty)
        synonym_hits = sum(1 for v in non_empty if _synonym_hit(v))
        score = (synonym_hits * 5.0) + (text_cells * 1.2) + unique_ratio
        if score > best_score:
            best_score = score
            best_idx = idx

    return best_idx


def list_excel_sheets(raw_bytes: bytes) -> list[str]:
    """Return worksheet names from an xlsx archive."""
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def _choose_best_excel_sheet(wb: openpyxl.Workbook, requested: str | None) -> str:
    names = list(wb.sheetnames)
    if not names:
        raise ValueError("Workbook contains no worksheets")
    if requested:
        if requested not in names:
            raise ValueError(f"Requested sheet '{requested}' not found")
        return requested

    best_name = names[0]
    best_score = -1
    for name in names:
        lower = name.strip().lower()
        penalty = -100 if lower in ("instructions", "readme", "تعليمات", "الشرح") else 0
        ws = wb[name]
        hits = 0
        non_empty_rows = 0
        for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
            if r_idx >= 15:
                break
            if any(c is not None and str(c).strip() != "" for c in row):
                non_empty_rows += 1
                hits += sum(1 for c in row if c is not None and _synonym_hit(str(c)))
        score = penalty + hits * 10 + non_empty_rows
        if score > best_score:
            best_score = score
            best_name = name
    return str(best_name)


def parse_tabular_file(
    raw_bytes: bytes,
    file_ext: str,
    *,
    sheet_name: str | None = None,
    header_row_index: int | None = None,
    max_rows: int = 100_000,
) -> ParsedTable:
    """Parse validated CSV or xlsx bytes into headers + data rows (ETL-05, ETL-06)."""
    ext = file_ext.strip().lower().lstrip(".")
    if ext == "csv":
        encoding, delimiter = detect_csv_encoding_and_delimiter(raw_bytes)
        text = raw_bytes.decode(encoding, errors="replace")
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        raw_rows: list[list[Any]] = []
        for idx, row in enumerate(reader):
            if idx > max_rows + 20:
                raise ValueError(f"Row count exceeds limit ({max_rows})")
            raw_rows.append(list(row))
        hdr_idx = header_row_index if header_row_index is not None else detect_header_row(raw_rows)
        headers = [
            str(c).strip() or f"column_{i + 1}"
            for i, c in enumerate(raw_rows[hdr_idx] if raw_rows else [])
        ]
        data_rows = [r for r in raw_rows[hdr_idx + 1 :] if any(str(c).strip() != "" for c in r)]
        if len(data_rows) > max_rows:
            raise ValueError(f"Row count exceeds limit ({max_rows})")
        return ParsedTable(
            headers=headers,
            rows=data_rows,
            header_row_index=hdr_idx,
            encoding=encoding,
            delimiter=delimiter,
        )

    if ext == "xlsx":
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        try:
            available = list(wb.sheetnames)
            selected = _choose_best_excel_sheet(wb, sheet_name)
            ws = wb[selected]
            raw_rows = []
            for idx, r in enumerate(ws.iter_rows(values_only=True)):
                if idx > max_rows + 20:
                    raise ValueError(f"Row count exceeds limit ({max_rows})")
                raw_rows.append(list(r))
        finally:
            wb.close()

        hdr_idx = header_row_index if header_row_index is not None else detect_header_row(raw_rows)
        headers = [
            str(c).strip() if c is not None and str(c).strip() != "" else f"column_{i + 1}"
            for i, c in enumerate(raw_rows[hdr_idx] if raw_rows else [])
        ]
        data_rows = [
            r
            for r in raw_rows[hdr_idx + 1 :]
            if any(c is not None and str(c).strip() != "" for c in r)
        ]
        if len(data_rows) > max_rows:
            raise ValueError(f"Row count exceeds limit ({max_rows})")
        return ParsedTable(
            headers=headers,
            rows=data_rows,
            header_row_index=hdr_idx,
            sheet_name=selected,
            available_sheets=available,
        )

    raise ValueError(f"Unsupported extension for parsing: {ext!r}")


def infer_column_type(values: Sequence[Any]) -> str:
    """Infer coarse data type from first non-empty sample values (ETL-01)."""
    non_empty = [v for v in values if v is not None and str(v).strip() != ""][:5]
    if not non_empty:
        return "empty"

    date_hits = sum(1 for v in non_empty if parse_date_value(v)[2] in (None, "AMBIGUOUS_DATE"))
    if date_hits >= max(1, len(non_empty) - 1) and any(
        not isinstance(v, (int, float)) or 30000 <= float(v) <= 70000 for v in non_empty
    ):
        if not all(isinstance(v, (int, float)) and v < 30000 for v in non_empty):
            return "date"

    time_hits = sum(1 for v in non_empty if parse_time_value(v) is not None)
    if time_hits >= len(non_empty):
        return "time"

    num_hits = 0
    for v in non_empty:
        try:
            parse_decimal_number(v)
            num_hits += 1
        except ValueError:
            pass
    if num_hits == len(non_empty):
        return "number"
    return "string"


def _score_header_against_field(norm_header: str, field_name: str) -> tuple[float, str]:
    if not norm_header:
        return 0.0, "empty"
    if norm_header == normalize_arabic_text(field_name):
        return 1.0, "exact"

    synonyms = _NORMALIZED_SYNONYMS[field_name]
    if norm_header in synonyms:
        return 1.0, "synonym_exact"

    best_score = 0.0
    best_method = "fuzzy"
    for syn in synonyms:
        ratio = fuzz.ratio(norm_header, syn) / 100.0
        token_ratio = fuzz.token_set_ratio(norm_header, syn) / 100.0
        score = max(ratio, token_ratio * 0.92)
        if score > best_score:
            best_score = score
            best_method = "fuzzy" if ratio >= token_ratio * 0.92 else "token_fuzzy"
    return round(best_score, 4), best_method


def map_columns(
    headers: Sequence[str],
    sample_rows: Sequence[Sequence[Any]] = (),
    *,
    threshold: float = 0.6,
) -> list[ColumnMappingCandidate]:
    """Map source headers to canonical sales fields using synonyms + rapidfuzz (ETL-01/02)."""
    scored_pairs: list[tuple[float, int, str, str]] = []
    detected_types: list[str] = []

    for idx, header in enumerate(headers):
        col_samples = [r[idx] for r in sample_rows[:5] if idx < len(r)]
        col_type = infer_column_type(col_samples)
        detected_types.append(col_type)
        norm_hdr = normalize_arabic_text(str(header or ""))

        for field_name in CANONICAL_SYNONYMS:
            score, method = _score_header_against_field(norm_hdr, field_name)
            # Mild type alignment boost/penalty prevents mis-mapping obvious columns
            if field_name in ("quantity", "unit_price", "total_sales", "cost", "stock_qty"):
                if col_type == "date":
                    score *= 0.4
            elif field_name == "date" and col_type == "date":
                score = min(1.0, score + 0.05)
            elif field_name == "order_time" and col_type == "time":
                score = min(1.0, score + 0.05)
            scored_pairs.append((round(score, 4), idx, field_name, method))

    # Greedy assignment: highest confidence wins; each source col and canonical field used once
    scored_pairs.sort(key=lambda item: item[0], reverse=True)
    assigned_by_col: dict[int, tuple[str, float, str]] = {}
    used_fields: set[str] = set()

    for score, col_idx, field_name, method in scored_pairs:
        if score < threshold:
            break
        if col_idx in assigned_by_col or field_name in used_fields:
            continue
        assigned_by_col[col_idx] = (field_name, score, method)
        used_fields.add(field_name)

    results: list[ColumnMappingCandidate] = []
    for idx, header in enumerate(headers):
        if idx in assigned_by_col:
            field_name, conf, method = assigned_by_col[idx]
            results.append(
                ColumnMappingCandidate(
                    source_column=str(header),
                    source_index=idx,
                    canonical_field=field_name,
                    confidence=conf,
                    match_method=method,
                    detected_type=detected_types[idx],
                    status="mapped",
                )
            )
        else:
            # Find highest raw score even if below threshold for transparency
            best_below = max(
                (s for s, ci, _, _ in scored_pairs if ci == idx),
                default=0.0,
            )
            results.append(
                ColumnMappingCandidate(
                    source_column=str(header),
                    source_index=idx,
                    canonical_field=None,
                    confidence=best_below,
                    match_method="below_threshold",
                    detected_type=detected_types[idx],
                    status="unmapped",
                )
            )
    return results


def export_mapping_profile(profile: MappingProfile) -> str:
    """Serialize MappingProfile as deterministic UTF-8 JSON (ETL-07)."""
    return json.dumps(profile.model_dump(mode="json"), ensure_ascii=False, indent=2)


def import_mapping_profile(raw_json: str) -> MappingProfile:
    """Validate and deserialize a MappingProfile JSON payload (ETL-07)."""
    parsed = json.loads(raw_json)
    return MappingProfile.model_validate(parsed)


def build_mapping_preview(
    rows: Sequence[Sequence[Any]],
    headers: Sequence[str],
    mapping: dict[str, str],
    *,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Build before/after preview for up to 10 sample rows (ETL-08)."""
    header_index = {h: i for i, h in enumerate(headers)}
    preview: list[dict[str, Any]] = []
    capped = max(0, min(limit, 10))
    for row in rows[:capped]:
        before: dict[str, Any] = {
            headers[i]: sanitize_formula_cell(row[i] if i < len(row) else None)
            for i in range(len(headers))
        }
        after: dict[str, Any] = {}
        for src_col, canonical in mapping.items():
            idx = header_index.get(src_col)
            val = row[idx] if idx is not None and idx < len(row) else None
            after[canonical] = sanitize_formula_cell(val)
        preview.append({"before": before, "after": after})
    return preview
