"""Upload security validation: extension, magic bytes, Zip-bomb, formula neutralization."""

from __future__ import annotations

import hashlib
import io
import ntpath
import re
import zipfile
from dataclasses import dataclass
from typing import Any

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError

ALLOWED_EXTENSIONS = frozenset({"xlsx", "csv"})
ZIP_MAGIC = b"PK\x03\x04"
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
PDF_MAGIC = b"%PDF"
EXE_MAGIC = b"MZ"
ELF_MAGIC = b"\x7fELF"

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

MIME_BY_EXT = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
}


@dataclass(frozen=True)
class ValidatedUpload:
    """Result of passing all ETL-14 upload security checks."""

    sanitized_filename: str
    file_ext: str
    mime_type: str
    size_bytes: int
    sha256_hash: str


def sanitize_filename(raw_filename: str) -> str:
    """Strip directory paths and control characters from an uploaded filename."""
    base = ntpath.basename(raw_filename.replace("\\", "/"))
    cleaned = _CONTROL_CHARS_RE.sub("", base).strip()
    if not cleaned:
        return "upload"
    return cleaned[:255]


def sanitize_formula_cell(value: Any) -> Any:
    """Prevent CSV/Excel Formula Injection on untrusted text values (ETL-14)."""
    if isinstance(value, str) and value and value.startswith(_FORMULA_PREFIXES):
        # Preserve negative plain numeric strings like "-12.50" only if strictly numeric
        stripped = value.strip()
        if stripped.startswith(("-", "+")) and re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", stripped):
            return value
        return f"'{value}"
    return value


def _validate_xlsx_archive(content: bytes, settings: Settings) -> None:
    if content.startswith(OLE2_MAGIC):
        raise AppError(
            status_code=422,
            code="UNSUPPORTED_FILE_FORMAT",
            message_ar=(
                "هذا الملف بصيغة Excel القديمة (.xls) حتى لو غُيّر امتداده. "
                "احفظ الملف بصيغة xlsx ثم أعد رفعه."
            ),
            message_en="Legacy Excel (.xls) detected. Save the file as xlsx and re-upload.",
        )
    if not content.startswith(ZIP_MAGIC):
        raise AppError(
            status_code=422,
            code="CORRUPT_FILE",
            message_ar="الملف المرفوع ليس ملف xlsx صالحاً أو أنه تالف. تحقق من الملف وأعد المحاولة.",
            message_en="Uploaded file is not a valid xlsx archive or is corrupted.",
        )

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            infos = zf.infolist()
            if not infos:
                raise AppError(
                    status_code=422,
                    code="CORRUPT_FILE",
                    message_ar="ملف xlsx فارغ أو تالف. تأكد من الملف وأعد رفعه.",
                    message_en="The xlsx archive is empty or corrupted.",
                )
            if len(infos) > settings.upload_max_xlsx_entries:
                raise AppError(
                    status_code=422,
                    code="ZIP_BOMB_DETECTED",
                    message_ar=(
                        "يحتوي الملف على عدد غير طبيعي من العناصر الداخلية "
                        "وتم رفضه للحماية."
                    ),
                    message_en="xlsx archive rejected: excessive internal entry count.",
                )

            names = {info.filename for info in infos}
            if "[Content_Types].xml" not in names or not any(n.startswith("xl/") for n in names):
                raise AppError(
                    status_code=422,
                    code="CORRUPT_FILE",
                    message_ar="بنية ملف xlsx غير مكتملة أو تالفة. أعد حفظه من Excel بصيغة xlsx.",
                    message_en="Invalid xlsx internal structure; re-save as xlsx.",
                )

            total_uncompressed = 0
            for info in infos:
                total_uncompressed += info.file_size
                if total_uncompressed > settings.upload_max_xlsx_uncompressed_bytes:
                    raise AppError(
                        status_code=422,
                        code="ZIP_BOMB_DETECTED",
                        message_ar=(
                            "حجم الملف بعد فك الضغط يتجاوز الحد الأمني المسموح وتم رفضه "
                            "(حماية من Zip bomb)."
                        ),
                        message_en="xlsx archive rejected: uncompressed size exceeds safety limit.",
                    )
                compressed = max(info.compress_size, 1)
                ratio = info.file_size / compressed
                if (
                    info.file_size > 1024 * 1024
                    and ratio > settings.upload_max_xlsx_compression_ratio
                ):
                    raise AppError(
                        status_code=422,
                        code="ZIP_BOMB_DETECTED",
                        message_ar=("نسبة ضغط الملف غير آمنة وتم رفضه للحماية من هجوم Zip bomb."),
                        message_en="xlsx archive rejected: suspicious compression ratio.",
                    )
    except zipfile.BadZipFile as exc:
        raise AppError(
            status_code=422,
            code="CORRUPT_FILE",
            message_ar="ملف xlsx تالف ولا يمكن قراءته. أعد تصديره وحاول مجدداً.",
            message_en="Corrupted xlsx file; export it again and retry.",
        ) from exc


def _validate_csv_content(content: bytes) -> None:
    if content.startswith((ZIP_MAGIC, OLE2_MAGIC, PDF_MAGIC, EXE_MAGIC, ELF_MAGIC)):
        raise AppError(
            status_code=422,
            code="INVALID_FILE_SIGNATURE",
            message_ar="محتوى الملف لا يطابق صيغة CSV نصية. تأكد من الملف أو احفظه بصيغة xlsx.",
            message_en="File signature does not match a plain-text CSV file.",
        )
    if b"\x00" in content[:4096]:
        raise AppError(
            status_code=422,
            code="CORRUPT_FILE",
            message_ar="ملف CSV يحتوي على بيانات ثنائية غير صالحة أو تالف.",
            message_en="CSV file contains invalid binary bytes or is corrupted.",
        )


def validate_and_inspect_upload(
    filename: str,
    content: bytes,
    settings: Settings | None = None,
) -> ValidatedUpload:
    """Validate extension, size, magic bytes, Zip-bomb guards, and compute SHA-256 (ETL-14)."""
    cfg = settings or Settings()
    cleaned_name = sanitize_filename(filename)

    if not content:
        raise AppError(
            status_code=422,
            code="EMPTY_FILE",
            message_ar="الملف المرفوع فارغ. اختر ملفاً يحتوي على بيانات مبيعات.",
            message_en="Uploaded file is empty. Select a file containing sales data.",
        )

    if len(content) > cfg.upload_max_bytes:
        max_mb = cfg.upload_max_bytes // (1024 * 1024)
        raise AppError(
            status_code=413,
            code="FILE_TOO_LARGE",
            message_ar=f"حجم الملف يتجاوز الحد المسموح ({max_mb} ميجابايت). قسّم الملف وأعد رفعه.",
            message_en=f"File exceeds the maximum allowed size ({max_mb} MB).",
        )

    ext = cleaned_name.rsplit(".", 1)[-1].lower() if "." in cleaned_name else ""
    if ext == "xls":
        raise AppError(
            status_code=422,
            code="UNSUPPORTED_FILE_FORMAT",
            message_ar="صيغة Excel القديمة (.xls) غير مدعومة. احفظ الملف بصيغة xlsx ثم أعد رفعه.",
            message_en="Legacy Excel (.xls) is not supported. Save the file as xlsx and re-upload.",
        )
    if ext not in ALLOWED_EXTENSIONS:
        raise AppError(
            status_code=422,
            code="UNSUPPORTED_FILE_FORMAT",
            message_ar="نوع الملف غير مدعوم. ارفع ملفاً بصيغة xlsx أو csv فقط.",
            message_en="Unsupported file format. Only xlsx and csv files are accepted.",
        )

    if ext == "xlsx":
        _validate_xlsx_archive(content, cfg)
    else:
        _validate_csv_content(content)

    return ValidatedUpload(
        sanitized_filename=cleaned_name,
        file_ext=ext,
        mime_type=MIME_BY_EXT[ext],
        size_bytes=len(content),
        sha256_hash=hashlib.sha256(content).hexdigest(),
    )
