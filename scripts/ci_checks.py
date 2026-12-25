"""Static CI checks enforcing COD-05, ARC-27, and OpenAPI contract sync (API-02)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("TODO marker (COD-05)", re.compile(r"\bTODO\b")),
    ("FIXME marker (COD-05)", re.compile(r"\bFIXME\b")),
]

CODE_DIRS = [
    ROOT / "ai_service_fastapi",
    ROOT / "oracle_db",
    ROOT / "scripts",
]

ALLOWED_BASE_URL_FILES = {
    (ROOT / "mobile_flutter" / "lib" / "core" / "api_config.dart").resolve(),
    (ROOT / "oracle_db" / "apex" / "api_endpoint_config.sql").resolve(),
}


def check_forbidden_markers() -> list[str]:
    errors: list[str] = []
    for base_dir in CODE_DIRS:
        if not base_dir.exists():
            continue
        for path in base_dir.rglob("*"):
            if path.resolve() == Path(__file__).resolve():
                continue
            if not path.is_file() or path.suffix not in {
                ".py",
                ".sql",
                ".js",
                ".css",
                ".dart",
                ".php",
            }:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for label, pattern in FORBIDDEN_PATTERNS:
                if pattern.search(text):
                    errors.append(f"{path.relative_to(ROOT)}: contains forbidden {label}")
            if "BASE_URL" in text and path.resolve() not in ALLOWED_BASE_URL_FILES:
                # Allow env var name references in config/infra only if explicitly named *_BASE_URL?
                # ARC-27 says literal BASE_URL identifier only in the two allowed config files.
                for idx, line in enumerate(text.splitlines(), start=1):
                    if re.search(r"\bBASE_URL\b", line):
                        errors.append(
                            f"{path.relative_to(ROOT)}:{idx}: "
                            "BASE_URL forbidden outside ARC-27 files"
                        )
    return errors


def check_openapi_sync() -> list[str]:
    openapi_path = ROOT / "docs" / "openapi.json"
    if not openapi_path.exists():
        return ["docs/openapi.json is missing (API-02 / COD-10)"]
    try:
        from ai_service_fastapi.app.main import create_app
    except Exception as exc:
        return [f"Could not import FastAPI app to verify OpenAPI sync: {exc}"]

    app = create_app()
    generated = app.openapi()
    committed = json.loads(openapi_path.read_text(encoding="utf-8"))
    if generated != committed:
        return [
            "docs/openapi.json is out of sync with FastAPI app.openapi(). "
            "Run: python scripts/export_openapi.py"
        ]
    return []


def main() -> int:
    errors = check_forbidden_markers() + check_openapi_sync()
    if errors:
        for err in errors:
            print(f"CI CHECK FAILED: {err}", file=sys.stderr)
        return 1
    print("All CI static checks passed (COD-05, ARC-27, OpenAPI sync).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
