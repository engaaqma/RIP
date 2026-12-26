"""Upload security controls: extension, magic bytes, Zip-bomb, and Formula Injection (ETL-14)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from ai_service_fastapi.app.core.errors import AppError

ALLOWED_EXTENSIONS = frozenset({".xlsx", ".csv"})
MAX_UPLOAD_BYTES_DEFAULT = 15 * 1024 * 1024  # 15 MB
MAX_XLSX_UNCOMPRESSED_BYTES = 60 * 1024 * 1024  # 60 MB
MAX_XLSX_COMPRESSION_RATIO = 100.0
MAX_XLSX_ENTRIES = 512
MAX_ROWS_DEFAULT = 100_000

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF-"
_PE_MAGIC = b"MZ"
_ELF_MAGIC = b"\x7fELF"


def sanitize_formula_injection(value: str) -> str:
    """Neutralize spreadsheet formula injection payloads on import/export (ETL-14)."""
    if not value:
        return value
    if value[0] in _FORMULA_PREFIXES:
        return f"'{value}"
    return value


def validate_upload_file(
    filename: str,
    content: bytes,
    *,
    max_bytes: int = MAX_UPLOAD_BYTES_DEFAULT,
    max_uncompressed_bytes: int = MAX_XLSX_UNCOMPRESSED_BYTES,
    max_compression_ratio: float = MAX_XLSX_COMPRESSION_RATIO,
) -> str:
    """Validate upload filename, size, magic signature, and Zip-bomb safety.

    Returns the normalized lowercase extension ('.xlsx' or '.csv').
    """
    if not content:
        raise AppError(
            status_code=400,
            code="EMPTY_UPLOAD",
            message_ar="الملف المرفوع فارغ. اختر ملف بيانات صالحاً ثم أعد المحاولة.",
            message_en="Uploaded file is empty. Select a valid data file and retry.",
        )

    if len(content) > max_bytes:
        raise AppError(
            status_code=413,
            code="FILE_TOO_LARGE",
            message_ar="حجم الملف يتجاوز الحد المسموح به في خطتك الحالية.",
            message_en="Uploaded file exceeds your plan size limit.",
            details={"max_bytes": max_bytes, "actual_bytes": len(content)},
        )

    ext = Path(filename or "").suffix.lower()
    if ext == ".xls":
        raise AppError(
            status_code=400,
            code="UNSUPPORTED_XLS_FORMAT",
            message_ar="احفظ الملف بصيغة xlsx ثم أعد رفعه؛ صيغة .xls القديمة غير مدعومة.",
            message_en="Legacy .xls format is not supported. Save the file as .xlsx and re-upload.",
        )
    if ext not in ALLOWED_EXTENSIONS:
        raise AppError(
            status_code=400,
            code="INVALID_FILE_EXTENSION",
            message_ar="يُسمح فقط بملفات .xlsx أو .csv.",
            message_en="Only .xlsx and .csv files are allowed.",
        )

    if ext == ".xlsx":
        _validate_xlsx_bytes(
            content,
            max_uncompressed_bytes=max_uncompressed_bytes,
            max_compression_ratio=max_compression_ratio,
        )
    else:
        _validate_csv_bytes(content)

    return ext


def _validate_xlsx_bytes(
    content: bytes,
    *,
    max_uncompressed_bytes: int,
    max_compression_ratio: float,
) -> None:
    if not content.startswith(_ZIP_MAGIC):
        raise AppError(
            status_code=400,
            code="INVALID_FILE_SIGNATURE",
            message_ar="محتوى الملف لا يطابق صيغة Excel (.xlsx) صالحة.",
            message_en="File content does not match a valid .xlsx archive signature.",
        )
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_XLSX_ENTRIES:
                raise AppError(
                    status_code=400,
                    code="ZIP_BOMB_DETECTED",
                    message_ar="الملف المضغوط يحتوي عدداً مفرطاً من العناصر وتم رفضه لأسباب أمنية.",
                    message_en="Archive contains too many entries and was rejected for safety.",
                )
            names = {info.filename for info in infos}
            if "[Content_Types].xml" not in names:
                raise AppError(
                    status_code=400,
                    code="INVALID_XLSX_STRUCTURE",
                    message_ar="ملف Excel تالف أو يفتقر إلى بنية xlsx القياسية.",
                    message_en="Excel file is corrupt or missing standard xlsx structure.",
                )
            total_uncompressed = 0
            for info in infos:
                total_uncompressed += info.file_size
                if info.compress_size > 0:
                    ratio = info.file_size / info.compress_size
                    if ratio > max_compression_ratio and info.file_size > 1024 * 1024:
                        raise AppError(
                            status_code=400,
                            code="ZIP_BOMB_DETECTED",
                            message_ar="تم رصد نسبة ضغط غير طبيعية (Zip Bomb) وتم رفض الملف.",
                            message_en="Suspicious compression ratio (Zip Bomb) detected.",
                        )
                if total_uncompressed > max_uncompressed_bytes:
                    raise AppError(
                        status_code=400,
                        code="ZIP_BOMB_DETECTED",
                        message_ar="الحجم غير المضغوط للملف يتجاوز الحد الآمن المسموح.",
                        message_en="Uncompressed xlsx size exceeds safety threshold.",
                    )
    except zipfile.BadZipFile as exc:
        raise AppError(
            status_code=400,
            code="CORRUPT_FILE",
            message_ar="تعذر قراءة ملف Excel لأنه تالف. أعد حفظه بصيغة xlsx ثم ارفعه.",
            message_en="Excel file is corrupt. Re-save as .xlsx and try again.",
        ) from exc


def _validate_csv_bytes(content: bytes) -> None:
    if (
        content.startswith(_ZIP_MAGIC)
        or content.startswith(_OLE2_MAGIC)
        or content.startswith(_PDF_MAGIC)
        or content.startswith(_PE_MAGIC)
        or content.startswith(_ELF_MAGIC)
        or b"\x00" in content[:4096]
    ):
        raise AppError(
            status_code=400,
            code="INVALID_FILE_SIGNATURE",
            message_ar="محتوى الملف لا يطابق ملف نصي CSV صالح.",
            message_en="File content does not match a valid text CSV file.",
        )
