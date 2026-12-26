# ADR-0002: Approved Libraries & License Audit (`ARC-04`)

- **Status:** Accepted (verified for Stage 1–3 dependencies; remaining Stage 4–10 libraries tracked for verification upon installation)
- **Date:** 2026-12-25
- **Rules Referenced:** `ARC-04`, `Section 1.3`, `INF-10`

## Context
Rule `ARC-04` mandates that all libraries used in the platform must use permissive licenses (**MIT / BSD / Apache-2.0 / PSF / UPL**), explicitly excluding **GPL** and **LGPL** dependencies.

## Audit Table

| Component | Package | License | Stage | Status |
|---|---|---|---|---|
| FastAPI | `fastapi`, `python-multipart` | MIT / Apache-2.0 | S1/S3/S4 | Approved (`python-multipart==0.0.37`) |
| ASGI Server | `uvicorn` | BSD-3-Clause | S1/S3 | Approved |
| Validation | `pydantic`, `pydantic-settings` | MIT | S1/S3 | Approved |
| Oracle Driver | `oracledb` (`python-oracledb`) | UPL-1.0 / Apache-2.0 (dual) | S2/S3 | Approved |
| JWT | `PyJWT` | MIT | S3 | Approved |
| Passwords | `argon2-cffi` | MIT | S3 | Approved |
| Redis Client | `redis` | MIT | S3 | Approved |
| Structured Logs | `structlog` | MIT / Apache-2.0 (dual) | S1/S3 | Approved |
| HTTP Client/Test | `httpx` | BSD-3-Clause | S1/S3 | Approved |
| Excel I/O | `openpyxl` | MIT | S1/S4 | Approved |
| Timezone DB | `tzdata` | Apache-2.0 | S1/S3 | Approved |
| Testing | `pytest`, `pytest-cov` | MIT | S1–S10 | Approved |
| Linter/Types | `ruff`, `mypy` | MIT | S1–S10 | Approved |
| Fuzzy Match | `rapidfuzz` | MIT | S4 | Approved (verified `rapidfuzz==4.0.1`) |
| Data/Charts | `pandas`, `numpy`, `matplotlib`, `seaborn` | BSD-3-Clause / PSF-compatible | S4–S5 | Approved (verified `pandas==3.1.2`, `numpy==2.5.5`, `matplotlib==3.11.2`, `seaborn==0.13.2`) |
| ML | `scikit-learn` | BSD-3-Clause | S6 | Pre-approved (verify at install) |
| Queue | `arq`, `hiredis` | MIT | S4 | Approved (verified `arq==0.28.0`, `hiredis==3.5.0`, `redis==5.3.1`) |
| TOTP / QR | `pyotp`, `qrcode` | MIT / BSD-3-Clause | S10 | Pre-approved |
| PDF Receipt | `WeasyPrint` | BSD-3-Clause (note: system Pango/Cairo libs are runtime OS shared libs; audit in S10) | S10 | Conditional — verify in S10 |
| Load Test | `locust` | MIT | S10 | Pre-approved |
| Legacy `.xls` | `xlrd` / `pyexcel` | **Rejected** (`ETL-14`, `DEF-03`) | — | Excluded |

## Decision
1. Stage 1–3 Python dependencies are strictly MIT / BSD-3-Clause / Apache-2.0 / UPL-1.0.
2. Exact pinned versions are maintained in `ai_service_fastapi/requirements.txt` (`INF-10`).
3. Arabic text shaping in Matplotlib PNGs (`ANA-02`, `DEF-19`) will undergo a dedicated license check in Stage 5 (`arabic-reshaper`: MIT, `python-bidi`: LGPL — note LGPL conflict! If `python-bidi` is LGPL-3.0, fallback ASCII/English labels or a permissive pure-Python BiDi implementation must be used per `ARC-04` and `ANA-02`).
