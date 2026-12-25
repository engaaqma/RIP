"""Export FastAPI OpenAPI schema to docs/openapi.json (API-02 / COD-10)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_service_fastapi.app.main import create_app  # noqa: E402


def main() -> None:
    app = create_app()
    target = ROOT / "docs" / "openapi.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Exported OpenAPI schema to {target}")


if __name__ == "__main__":
    main()
