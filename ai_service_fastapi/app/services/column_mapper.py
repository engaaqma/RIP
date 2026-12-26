"""Bilingual column mapping, header detection, CSV encoding/delimiter sniffing, and normalization.

Rules: ETL-01, ETL-02, ETL-03, ETL-05, ETL-06, ETL-07, ETL-13, COD-08.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any

import openpyxl
from rapidfuzz import fuzz

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.schemas.canonical_schema import (
    DATASET_FIELDS,
    DatasetType,
)
from ai_service_fastapi.app.services.upload_security import sanitize_formula_injection

CONFIDENCE_THRESHOLD = 0.6

_ARABIC_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_PUNCT_RE = re.compile(r"[^\w\s\u0600-\u06FF]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# Comprehensive bilingual synonyms dictionary (ETL-01, ETL-13)
FIELD_SYNONYMS: dict[DatasetType, dict[str, tuple[str, ...]]] = {
    "sales": {
        "date": (
            "date",
            "order date",
            "sale date",
            "invoice date",
            "business date",
            "created at",
            "timestamp",
            "trans date",
            "تاريخ",
            "التاريخ",
            "تاريخ الفاتورة",
            "تاريخ الطلب",
            "تاريخ البيع",
            "يوم العمل",
        ),
        "order_time": (
            "order time",
            "time",
            "sale time",
            "invoice time",
            "clock",
            "hour",
            "الوقت",
            "وقت الطلب",
            "وقت الفاتورة",
            "الساعة",
        ),
        "item_name": (
            "item name",
            "item",
            "product",
            "product name",
            "menu item",
            "dish",
            "description",
            "الصنف",
            "اسم الصنف",
            "المنتج",
            "اسم المنتج",
            "الوجبة",
            "اسم الوجبة",
            "البند",
        ),
        "quantity": (
            "quantity",
            "qty",
            "count",
            "units",
            "sold qty",
            "الكمية",
            "العدد",
            "كمية",
            "الكمية المباعة",
        ),
        "unit_price": (
            "unit price",
            "price",
            "item price",
            "selling price",
            "rate",
            "السعر",
            "سعر الوحدة",
            "سعر الصنف",
            "سعر البيع",
            "السعر الإفرادي",
        ),
        "total_sales": (
            "total sales",
            "total",
            "net total",
            "amount",
            "line total",
            "gross sales",
            "revenue",
            "subtotal",
            "الإجمالي",
            "اجمالي",
            "المجموع",
            "إجمالي المبيعات",
            "صافي المبيعات",
            "المبلغ",
            "القيمة",
        ),
        "cost": (
            "cost",
            "unit cost",
            "cogs",
            "cost price",
            "التكلفة",
            "سعر التكلفة",
            "تكلفة الوحدة",
            "الكلفة",
        ),
        "category": (
            "category",
            "category name",
            "group",
            "department",
            "section",
            "التصنيف",
            "الفئة",
            "القسم",
            "المجموعة",
        ),
        "stock_qty": (
            "stock qty",
            "stock",
            "stock on hand",
            "inventory",
            "on hand",
            "available qty",
            "المخزون",
            "الرصيد",
            "الكمية المتاحة",
            "كمية المخزون",
        ),
        "branch": (
            "branch",
            "branch name",
            "store",
            "location",
            "outlet",
            "الفرع",
            "اسم الفرع",
            "الموقع",
        ),
        "staff_name": (
            "staff name",
            "cashier",
            "waiter",
            "employee",
            "server",
            "الموظف",
            "الكاشير",
            "اسم الموظف",
            "البائع",
        ),
        "order_ref": (
            "order ref",
            "order id",
            "order no",
            "invoice no",
            "receipt no",
            "bill no",
            "رقم الطلب",
            "رقم الفاتورة",
            "المرجع",
        ),
        "currency": (
            "currency",
            "curr",
            "العملة",
            "عملة",
        ),
    },
    "inventory": {
        "item_name": ("item name", "item", "product", "ingredient", "اسم الصنف", "الصنف", "المادة"),
        "current_qty": ("current qty", "qty", "quantity", "stock", "on hand", "الكمية", "الرصيد"),
        "unit": ("unit", "uom", "الوحدة", "وحدة القياس"),
        "reorder_threshold": (
            "reorder threshold",
            "min qty",
            "threshold",
            "reorder level",
            "حد الطلب",
            "حد إعادة الطلب",
            "الحد الأدنى",
        ),
        "last_cost": ("last cost", "unit cost", "cost", "التكلفة", "آخر تكلفة"),
    },
    "expenses": {
        "expense_date": ("expense date", "date", "تاريخ المصروف", "التاريخ"),
        "category": ("category", "expense type", "type", "التصنيف", "نوع المصروف", "البند"),
        "description": ("description", "notes", "memo", "details", "الوصف", "ملاحظات", "البيان"),
        "amount": ("amount", "total", "cost", "value", "المبلغ", "القيمة"),
        "currency": ("currency", "العملة"),
        "external_id": ("external id", "ref", "reference", "المرجع"),
    },
    "purchases": {
        "invoice_number": (
            "invoice number",
            "invoice no",
            "bill no",
            "رقم الفاتورة",
            "فاتورة رقم",
        ),
        "invoice_date": ("invoice date", "date", "تاريخ الفاتورة", "التاريخ"),
        "item_name": ("item name", "item", "product", "الصنف", "اسم الصنف"),
        "quantity": ("quantity", "qty", "الكمية"),
        "unit_cost": ("unit cost", "cost", "price", "تكلفة الوحدة", "سعر الشراء", "السعر"),
        "supplier_name": ("supplier", "supplier name", "vendor", "المورد", "اسم المورد"),
        "currency": ("currency", "العملة"),
        "external_id": ("external id", "ref", "المرجع"),
    },
}


@dataclass(frozen=True)
class ParsedTable:
    headers: list[str]
    rows: list[list[Any]]
    header_row_index: int  # 1-based row number in original file
    sheet_name: str | None
    encoding: str | None
    delimiter: str | None


@dataclass(frozen=True)
class ColumnMappingCandidate:
    source_column: str
    target_field: str | None
    confidence: float
    detected_type: str
    needs_confirmation: bool


def normalize_digits(text: str) -> str:
    return text.translate(_ARABIC_DIGITS)


def normalize_text(text: str) -> str:
    """Normalize Arabic/English text for matching & fingerprinting (ETL-03)."""
    cleaned = normalize_digits(text.strip())
    cleaned = _ARABIC_DIACRITICS.sub("", cleaned)
    cleaned = (
        cleaned.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ى", "ي")
        .replace("ة", "ه")
        .replace("ؤ", "و")
        .replace("ئ", "ي")
        .replace("_", " ")
    )
    cleaned = _PUNCT_RE.sub(" ", cleaned.lower())
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def normalize_product_name(name: str) -> str:
    """Canonical product normalization merging common Arabic spelling variants (ETL-13)."""
    norm = normalize_text(name)
    # Common regional consonant variants (e.g. برجر vs برغر, بيتزا vs بتزا)
    norm = norm.replace("غ", "ج") if "برغ" in norm else norm
    return norm


def compute_header_fingerprint(headers: list[str]) -> str:
    """Deterministic SHA-256 fingerprint of ordered normalized headers (ETL-07)."""
    normalized = "|".join(normalize_text(h) for h in headers)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _detect_csv_encoding_and_delimiter(content: bytes) -> tuple[str, str, str]:
    encodings = ("utf-8-sig", "utf-8", "cp1256", "cp1252")
    decoded: str | None = None
    used_encoding = "utf-8"
    for enc in encodings:
        try:
            decoded = content.decode(enc)
            used_encoding = enc
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        raise AppError(
            status_code=400,
            code="CSV_ENCODING_ERROR",
            message_ar="تعذر فك ترميز ملف CSV. احفظه بترميز UTF-8 أو Windows-1256 وأعد رفعه.",
            message_en="Could not decode CSV file. Save as UTF-8 or Windows-1256 and retry.",
        )

    sample_lines = [ln for ln in decoded.splitlines()[:10] if ln.strip()]
    sample_text = "\n".join(sample_lines)
    delimiter = ","
    best_count = -1
    for candidate in (",", ";", "\t"):
        cnt = sample_text.count(candidate)
        if cnt > best_count:
            best_count = cnt
            delimiter = candidate
    return decoded, used_encoding, delimiter


def _select_excel_sheet(wb: openpyxl.Workbook, requested_sheet: str | None) -> str:
    if requested_sheet:
        if requested_sheet not in wb.sheetnames:
            raise AppError(
                status_code=400,
                code="SHEET_NOT_FOUND",
                message_ar=f"ورقة العمل '{requested_sheet}' غير موجودة في الملف.",
                message_en=f"Worksheet '{requested_sheet}' was not found in the workbook.",
            )
        return requested_sheet

    non_instruction = [
        s for s in wb.sheetnames if normalize_text(s) not in {"instructions", "تعليمات", "readme"}
    ]
    return str(non_instruction[0] if non_instruction else wb.sheetnames[0])


def _detect_header_row(raw_rows: list[list[Any]]) -> tuple[int, list[str], list[list[Any]]]:
    """Scan top rows to locate the true table header row (ETL-05)."""
    best_idx = -1
    best_score = -1.0
    scan_limit = min(15, len(raw_rows))

    for idx in range(scan_limit):
        row = raw_rows[idx]
        non_empty = [str(c).strip() for c in row if c is not None and str(c).strip() != ""]
        if len(non_empty) < 3:
            continue
        text_cells = sum(1 for c in non_empty if not _is_pure_number(c))
        # Prefer rows with multiple distinct text headers and a following non-empty data row
        has_data_below = idx + 1 < len(raw_rows) and any(
            c is not None and str(c).strip() != "" for c in raw_rows[idx + 1]
        )
        score = len(non_empty) * 2.0 + text_cells * 1.5 + (3.0 if has_data_below else 0.0)
        if score > best_score:
            best_score = score
            best_idx = idx

    if best_idx < 0:
        raise AppError(
            status_code=400,
            code="NO_HEADER_ROW",
            message_ar="تعذر العثور على صف ترويسة صالح في الملف المرفوع.",
            message_en="Could not detect a valid header row in the uploaded file.",
        )

    raw_header = raw_rows[best_idx]
    # Trim trailing empty header columns
    last_non_empty = max(
        i for i, c in enumerate(raw_header) if c is not None and str(c).strip() != ""
    )
    headers: list[str] = []
    seen_headers: dict[str, int] = {}
    for col_idx in range(last_non_empty + 1):
        cell_val = raw_header[col_idx]
        label = sanitize_formula_injection(
            str(cell_val).strip() if cell_val is not None else f"column_{col_idx + 1}"
        )
        if not label:
            label = f"column_{col_idx + 1}"
        if label in seen_headers:
            seen_headers[label] += 1
            label = f"{label}_{seen_headers[label]}"
        else:
            seen_headers[label] = 1
        headers.append(label)

    data_rows: list[list[Any]] = []
    for row in raw_rows[best_idx + 1 :]:
        padded = list(row[: len(headers)]) + [None] * max(0, len(headers) - len(row))
        if all(c is None or str(c).strip() == "" for c in padded):
            continue
        data_rows.append(padded)

    return best_idx + 1, headers, data_rows


def _is_pure_number(text: str) -> bool:
    cleaned = normalize_digits(text).replace(",", "").strip()
    try:
        float(cleaned)
        return True
    except ValueError:
        return False


def parse_tabular_file(
    content: bytes,
    ext: str,
    *,
    sheet_name: str | None = None,
    max_rows: int = 100_000,
) -> ParsedTable:
    """Read .xlsx or .csv into a normalized ParsedTable (ETL-05, ETL-06)."""
    if ext == ".csv":
        decoded, enc, delim = _detect_csv_encoding_and_delimiter(content)
        reader = csv.reader(io.StringIO(decoded), delimiter=delim)
        raw_rows = [list(r) for r in reader]
        if len(raw_rows) > max_rows + 15:
            raise AppError(
                status_code=413,
                code="ROW_LIMIT_EXCEEDED",
                message_ar=f"عدد الصفوف يتجاوز الحد المسموح ({max_rows} صف).",
                message_en=f"Row count exceeds maximum allowed ({max_rows} rows).",
            )
        header_row_index, headers, data_rows = _detect_header_row(raw_rows)
        return ParsedTable(
            headers=headers,
            rows=data_rows,
            header_row_index=header_row_index,
            sheet_name=None,
            encoding=enc,
            delimiter=delim,
        )

    # .xlsx via openpyxl read_only
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        chosen_sheet = _select_excel_sheet(wb, sheet_name)
        ws = wb[chosen_sheet]
        raw_rows = []
        for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if idx > max_rows + 15:
                raise AppError(
                    status_code=413,
                    code="ROW_LIMIT_EXCEEDED",
                    message_ar=f"عدد الصفوف يتجاوز الحد المسموح ({max_rows} صف).",
                    message_en=f"Row count exceeds maximum allowed ({max_rows} rows).",
                )
            raw_rows.append(list(row))
    finally:
        wb.close()

    header_row_index, headers, data_rows = _detect_header_row(raw_rows)
    return ParsedTable(
        headers=headers,
        rows=data_rows,
        header_row_index=header_row_index,
        sheet_name=chosen_sheet,
        encoding=None,
        delimiter=None,
    )


def infer_column_type(sample_values: list[Any]) -> str:
    """Detect dominant data type in the first 5 non-empty sample rows (ETL-01)."""
    non_empty = [v for v in sample_values if v is not None and str(v).strip() != ""][:5]
    if not non_empty:
        return "text"
    date_hits = 0
    time_hits = 0
    num_hits = 0
    for val in non_empty:
        if isinstance(val, datetime | date):
            date_hits += 1
            continue
        if isinstance(val, time):
            time_hits += 1
            continue
        s = normalize_digits(str(val).strip())
        if re.match(r"^\d{1,2}:\d{2}(:\d{2})?(\s*[AaPp][Mm]|\s*[صم])?$", s):
            time_hits += 1
        elif re.match(r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})$", s):
            date_hits += 1
        elif _is_pure_number(s):
            num_hits += 1
    n = len(non_empty)
    if time_hits >= max(1, n // 2 + n % 2):
        return "time"
    if date_hits >= max(1, n // 2 + n % 2):
        return "date"
    if num_hits >= max(1, n // 2 + n % 2):
        return "numeric"
    return "text"


def _type_compatibility_bonus(target_field: str, detected_type: str) -> float:
    if target_field in {"date", "expense_date", "invoice_date"}:
        return 0.08 if detected_type == "date" else (-0.15 if detected_type == "text" else 0.0)
    if target_field == "order_time":
        return 0.08 if detected_type == "time" else 0.0
    if target_field in {
        "quantity",
        "unit_price",
        "total_sales",
        "cost",
        "stock_qty",
        "amount",
        "unit_cost",
        "current_qty",
        "reorder_threshold",
        "last_cost",
    }:
        return 0.06 if detected_type == "numeric" else (-0.2 if detected_type == "date" else 0.0)
    if target_field in {"item_name", "category", "branch", "staff_name", "supplier_name"}:
        return 0.05 if detected_type == "text" else 0.0
    return 0.0


def suggest_column_mappings(
    headers: list[str],
    sample_rows: list[list[Any]],
    *,
    dataset_type: DatasetType = "sales",
    saved_mapping: dict[str, str | None] | None = None,
) -> list[ColumnMappingCandidate]:
    """Map source headers to canonical fields using saved profile or bilingual fuzzy match."""
    req, opt = DATASET_FIELDS[dataset_type]
    valid_targets = set(req) | set(opt)
    synonyms = FIELD_SYNONYMS[dataset_type]

    # Pre-normalize synonym dictionary
    norm_synonyms: dict[str, list[str]] = {
        field: [normalize_text(alias) for alias in aliases] for field, aliases in synonyms.items()
    }

    candidates: list[ColumnMappingCandidate] = []
    # First pass: score every (source_col, target_field)
    scored_pairs: list[tuple[float, int, str, str | None, str]] = []

    for col_idx, header in enumerate(headers):
        col_samples = [row[col_idx] if col_idx < len(row) else None for row in sample_rows[:5]]
        detected_type = infer_column_type(col_samples)

        if saved_mapping and header in saved_mapping:
            saved_target = saved_mapping[header]
            if saved_target in valid_targets or saved_target is None:
                scored_pairs.append((1.0, col_idx, header, saved_target, detected_type))
                continue

        norm_header = normalize_text(header)
        best_field: str | None = None
        best_score = 0.0

        for field, alias_list in norm_synonyms.items():
            field_score = 0.0
            for alias in alias_list:
                if norm_header == alias:
                    field_score = 1.0
                    break
                token_score = fuzz.token_sort_ratio(norm_header, alias) / 100.0
                seq_score = fuzz.ratio(norm_header, alias) / 100.0
                token_set = fuzz.token_set_ratio(norm_header, alias) / 100.0
                combined = max(token_score, seq_score, token_set * 0.88)
                if combined > field_score:
                    field_score = combined
            adjusted = max(
                0.0, min(1.0, field_score + _type_compatibility_bonus(field, detected_type))
            )
            if adjusted > best_score:
                best_score = adjusted
                best_field = field

        scored_pairs.append((round(best_score, 4), col_idx, header, best_field, detected_type))

    # Deduplicate target fields greedily by confidence so two columns don't claim the same field
    assigned_targets: set[str] = set()
    ordered_by_score = sorted(scored_pairs, key=lambda x: (-x[0], x[1]))
    final_by_idx: dict[int, ColumnMappingCandidate] = {}

    for score, col_idx, header, target_fld, detected_type in ordered_by_score:
        if (
            target_fld is not None
            and score >= CONFIDENCE_THRESHOLD
            and target_fld not in assigned_targets
        ):
            assigned_targets.add(target_fld)
            final_by_idx[col_idx] = ColumnMappingCandidate(
                source_column=header,
                target_field=target_fld,
                confidence=score,
                detected_type=detected_type,
                needs_confirmation=score < 0.85,
            )
        else:
            final_by_idx[col_idx] = ColumnMappingCandidate(
                source_column=header,
                target_field=None,
                confidence=score if target_fld is not None else 0.0,
                detected_type=detected_type,
                needs_confirmation=True,
            )

    for idx in range(len(headers)):
        candidates.append(final_by_idx[idx])
    return candidates
