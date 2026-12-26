# RIP — Master Project & AI Continuation Handoff Guide (Stages 1–10)

> **Purpose:** This document is a complete technical handoff for an AI coding assistant continuing development of the **Restaurant Intelligence Platform (RIP)** from its current stopping point (**Stages 1–6 implemented in code/SQL with 38/38 unit/security/ML tests passing, pending live Docker/Oracle/Redis verification; Stages 7–10 not started**).

---

## 1. Repository Orientation & Source of Truth

* **Project Name:** Restaurant Intelligence Platform (**RIP**) — a commercial, multi-tenant B2B analytics and operational decision-support platform for restaurant owners and managers (Yemen & regional market focus: multi-currency `YER`/`SAR`/`USD`, Arabic RTL default + English, messy POS exports, offline-capable local deployment).
* **Authoritative Constitution:** `docs/PROJECT_RULES.md` (`2.0 FINAL`).
  * *Note:* Root `PROJECT_RULES_FINAL.md` is the pre-`OPEN-01` copy; `docs/PROJECT_RULES.md` adds Owner Decision **`D-08`** (`ADR-0004`) resolving `OPEN-01` (login identifier = `email` via FastAPI). Always treat `docs/PROJECT_RULES.md` as supreme.
* **Live Progress Tracker:** `docs/PROGRESS.md` (identical to root `progress_10_stages.md`).
* **Architecture & Specs:** `docs/architecture.md`, `docs/REQUIREMENTS.md`, `docs/openapi.json`, `docs/data_dictionary.md`, `docs/permissions_matrix.md`, `docs/definer_rights_audit.md`, `docs/insights_methodology.md`, and `docs/adr/0001`–`0004`.

### Reconciling the 10-Stage Tracker vs. 13 Constitutional Phases
`docs/PROJECT_RULES.md` §19 defines 13 granular phases (`P1`–`P13`), while `docs/PROGRESS.md` consolidates them into **10 execution stages**:

| `PROGRESS.md` Stage | Constitutional Phase (`PROJECT_RULES.md` §19) | Status |
|---|---|---|
| **Stage 1** | `P1` — Foundation & Infrastructure | 🟠 Under Review / 🟡 Testing (awaiting Docker) |
| **Stage 2** | `P2` — Oracle Database & Tenant Isolation | 🟠 Under Review / 🟡 Testing (static pass; live Oracle pending) |
| **Stage 3** | `P3` — FastAPI Security & Authentication | 🟠 Under Review / 🟡 Testing (unit/mock pass; live Oracle/Redis pending) |
| **Stage 4 (4A + 4B)** | `P4` — Data Pipeline & Reconciliation (ETL) | 🟠 Under Review / 🟡 Testing (unit/mock pass; live Oracle/Arq pending) |
| **Stage 5** | `P5` (Analytics & Charts) + `P11` (Algorithms Module) | 🟠 Under Review / 🟡 Testing (unit/Pandas/SQL-parity pass; live Oracle pending) |
| **Stage 6** | `P6` (ML Models) + `P7` (Smart Offers Engine) | 🟠 Under Review / 🟡 Testing (unit/ML/offers pass; API contract frozen `0.6.0`; live Oracle pending) |
| **Stage 7** | `P9` — Oracle APEX Web Dashboard (`RIP_APEX`) | 🟠 Under Review / 🟡 Testing (static/security pass; live Playwright E2E pending ORDS/APEX) |
| **Stage 8** | `P10` — Flutter Mobile App | 🟠 Under Review / 🟡 Testing (dart analyze + unit/widget pass; Android emulator integration pending) |
| **Stage 9** | `P8` (Temporary Laravel Gateway) + `P12` (Hardening & Demo) | 🟠 Under Review / 🟡 Testing (API-03 parity, API-10 removal & backup drill pass; live Data Pump pending) |
| **Stage 10** | `P13` — Commercial Layer (Subscriptions, PDF/QR, Retention, TOTP, `RIP_ADMIN`, Production Deploy) | 🟠 Under Review / 🟡 Testing (subscriptions, PDF/QR, Retention, TOTP & Caddy/deploy ready; live Docker/Locust pending) |

---

## 2. Non-Negotiable Constitutional Rules (Read Before Writing Any Code)

### 2.1 Execution Protocol (`PRO-01`–`PRO-12`)
1. **Strict Phase Ordering (`PRO-01`):** Never build tables, UI screens, or features belonging to a future stage unless explicitly instructed.
2. **Start-of-Stage Plan (`PRO-02`):** Before writing code for a stage, output a concise plan (≤ 30 lines) listing files, tables, endpoints, and tests.
3. **End-of-Stage Gate (`PRO-03`, `PRO-04`, `PRO-07`):**
   * Run all tests, linters, typechecks, and `scripts/ci_checks.py`.
   * Produce a **Stage Report** with: deliverables, exact run commands, numeric test results, **critical-file coverage table (≥ 85% required by `COD-07`)**, deviations + reasons, known limits, and a **complete 10-step manual verification checklist**.
   * **NEVER mark a stage `✅ مكتملة` without actually executing tests on a clean environment (`PRO-07`).**
   * Stop completely after the report until the owner says `"ابدأ المرحلة X"` / `"Start Stage X"` (`PRO-04`).
4. **Stage 4 Two-Batch Split (`PRO-12`):** Deliver **4A** (sales ETL, mapping, cleaning, Arq) and stop for owner sign-off before **4B** (inventory/cost/expenses/purchases channels & integrations API).

### 2.2 Technical & Architectural Constraints
* **100% Free & Open Source (`ARC-01`, `ARC-04`):** Oracle Database Free (`FREEPDB1`) + ORDS/APEX, FastAPI, Redis/Arq, Flutter, temporary Laravel. Any new library outside the pre-approved list in `PROJECT_RULES.md` §1.3 requires an ADR verifying **MIT / BSD / Apache** license only (no GPL/LGPL).
* **Zero External AI / Cloud Calls (`ARC-02`, `ARC-05`, `ARC-07`, `SEC-08`):** Forbidden to call external LLMs, paid AI APIs, external CDNs (fonts must be self-hosted in APEX & Flutter), or external push services. System must run 100% offline once dependencies/images are downloaded.
* **Money & Precision (`ARC-20`):** Always `NUMBER(14,2)` in Oracle and `Decimal` with `ROUND_HALF_UP` in Python. Never use `float` for money.
* **Business Time & Multi-Currency (`ARC-21`, `ARC-22`, `ETL-11`, `ETL-12`):** Store timestamps as `TIMESTAMP WITH TIME ZONE` (UTC). Aggregate daily/hourly metrics on **local business day** using `restaurants.timezone` (default `Asia/Aden`) and `business_day_cutoff_hour` (default `4` — e.g., 02:30 belongs to previous day). Base currency defaults to `YER` (supports `SAR`, `USD`). Never guess missing FX rates; hold rows as `MISSING_FX_RATE` for later reprocessing.
* **Identifiers (`ARC-23`):** `RAW(16)` **UUID v7** generated compatibly in Python (`app/core/ids.py`) and PL/SQL (`pkg_ids.new_id`). Never expose sequential numeric IDs (only exception: receipt label `RIP-YYYY-NNNNNN` in Stage 10).
* **Single Source of `BASE_URL` (`ARC-27`, enforced by `scripts/ci_checks.py`):** The identifier `BASE_URL` may appear ONLY in `mobile_flutter/lib/core/api_config.dart` and `oracle_db/apex/api_endpoint_config.sql`.
* **Code Quality (`COD-01`–`COD-10`, `API-02`):**
  * Python: `ruff check .` and `mypy ai_service_fastapi scripts` (strict mode) with zero errors.
  * No `TODO`/`FIXME`, empty functions, mock prod data, secrets, or skipped tests (`COD-05`).
  * Bilingual error responses `{code, message, request_id, details?}` in clear Arabic + English explaining *what happened* and *what to do next* (`COD-06`, `API-04`).
  * Whenever FastAPI routes/schemas change, regenerate `docs/openapi.json` via `python scripts/export_openapi.py` and verify via `python scripts/ci_checks.py` (`API-02`, `COD-10`).
* **Tenant Isolation (`TEN-01`–`TEN-12`, `DB-01`–`DB-08`):**
  * Five Oracle accounts: `RIP_OWNER` (DDL/migrations only — NEVER used at runtime), `RIP_APP` (FastAPI runtime), `RIP_APEX` (APEX restaurant app), `RIP_ADMIN` (platform admin — ZERO access to sales/inventory/expenses), `RIP_JOBS` (Arq worker & `DBMS_SCHEDULER`).
  * No `VPD` required (`D-02`). Isolation = `RIP_CTX` Application Context + `WITH CHECK OPTION` secured views (`v_*`) + `AUTHID DEFINER` packages + least-privilege grants (`REVOKE ... FROM PUBLIC`).
  * `restaurant_id` is **NEVER** accepted from request body, URL, header, or APEX page items (`TEN-06`). Active tenant is derived inside Oracle from opaque `session_id` via `pkg_ctx.set_tenant(p_session_id)` and cleared in `finally` via `pkg_ctx.clear_tenant()`.

---

## 3. Detailed Breakdown of the 3 Implemented Stages (Current Stopping Point)

> **CRITICAL REALITY CHECK:** `docs/PROGRESS.md` shows **`0 / 10` stages closed**. Stages 1, 2, and 3 have all core source files written and static/unit/mocked-security tests passing, **but none of the three stages can be marked `✅ مكتملة` yet** because Docker (`Oracle Database Free`, `ORDS/APEX`, `Redis`) was not installed/started to run live integration, migration, and `utPLSQL` tests (`PRO-07`).

### Stage 1: Foundation & Infrastructure (`P1`)
* **Current State:** `🟠 Under Review` / `🟡 Testing` (awaiting Docker).
* **What Is Done:**
  * Mandatory repository layout created (`oracle_db/`, `ai_service_fastapi/`, `infra/`, `scripts/`, `sample_data/`, `docs/`, `tests/`).
  * `infra/docker-compose.yml`: defines 4 services (`oracle` `database/free:latest` on `:1521` with `FREEPDB1` and `mem_limit: 4g`; `ords` `database/ords:latest` on `:8080` with `mem_limit: 1536m`; `redis` `7.4-alpine` on `:6379` with `--requirepass` and `noeviction`; `api` built from `infra/Dockerfile.api` on `:8001` with `mem_limit: 512m`).
  * `infra/oracle_init/00_apex_ords_acl_check.sql` & `README.md`: verification/setup guide for `FREEPDB1`, ORDS/APEX, Network ACL, and RTL/Dark Mode check.
  * `sample_data/`: `restaurant_a_arabic.xlsx`, `restaurant_b_english.csv`, `standard_template.xlsx`.
  * `docs/`: `REQUIREMENTS.md`, `architecture.md`, `openapi.json`, `PROJECT_RULES.md`, `PROGRESS.md`, plus ADRs:
    * `0001-oracle-free-license-and-limits.md`
    * `0002-approved-libraries-licenses.md`
    * `0003-resource-limits-and-measurement-plan.md`
    * `0004-login-identifier-email-open-01.md`
  * Tooling config: `pyproject.toml` (`ruff`, `mypy` strict, `pytest`), `ai_service_fastapi/requirements.txt` (pinned versions).
* **What Is Incomplete / Missing in Stage 1:**
  1. **`.env.example` & CI workflow (`.github/workflows/ci.yml`):** Already present in the repository (`INF-03` & `INF-07` static files complete).
  2. **Pending Live Checks (`PRO-07`, `INF-05`, `OPEN-02`) — *[DEFERRED BY OWNER]*:** Booting Docker Compose cleanly offline, confirming `APEX RTL / Dark Mode` + Network ACL, and recording idle/loaded memory & CPU measurements (`docs/resource_measurement_report.md`) to resolve `OPEN-02`. Owner directed on 2026-12-26 to defer Docker/live-container verification for now and proceed with code implementation.

---

### Stage 2: Oracle Database Schema, PL/SQL & Tenant Isolation (`P2`)
* **Current State:** `🟠 Under Review` / `🟡 Testing` (static catalog/SQL checks pass; live Oracle execution & `utPLSQL` pending).
* **What Is Done:**
  * **Accounts & Least Privilege:** `oracle_db/schema/00_schemas_and_roles.sql` creates `RIP_PWD_PROFILE` and the 5 accounts (`RIP_OWNER`, `RIP_APP`, `RIP_APEX`, `RIP_ADMIN`, `RIP_JOBS`) with `QUOTA 0` and only `CREATE SESSION` on operational accounts (`DB-01`–`DB-04`).
  * **Base Tables (`oracle_db/schema/01_tables.sql` — 15 tables):**
    * `schema_versions` (migration tracking)
    * Core tenant/business tables: `restaurants`, `column_mappings`, `products`, `product_aliases`, `sales_unified`, `inventory`, `expenses`, `employees`, `ai_offers`, `product_costs`, `purchase_invoices`, `purchase_invoice_items`, `inventory_movements`, `exchange_rates`.
  * **Secured Views, Context & Grants (`oracle_db/schema/02_views_indexes.sql`):**
    * Creates `RIP_CTX` context bound to `RIP_OWNER.pkg_ctx`.
    * 17 views (`v_column_mappings`, `v_products`, `v_product_aliases`, `v_sales_unified`, `v_inventory`, `v_expenses`, `v_employees`, `v_ai_offers`, `v_product_costs`, `v_purchase_invoices`, `v_purchase_invoice_items`, `v_inventory_movements`, `v_exchange_rates`, `v_tenant_exchange_rates`, `v_admin_exchange_rates`, `v_restaurants_self`, `v_admin_restaurants`) with `WHERE restaurant_id = SYS_CONTEXT('RIP_CTX','RESTAURANT_ID')` and `WITH CHECK OPTION`.
    * Enforces `RIP_ADMIN` isolation (no grants on sales/inventory/expenses/purchases views).
  * **Templates & Rollbacks:** `oracle_db/schema/templates/secured_table_template.sql` (`TEN-08`) and `oracle_db/schema/rollback/01_tables_rollback.sql`, `02_views_indexes_rollback.sql`.
  * **PL/SQL Packages (`oracle_db/plsql/`):**
    * `pkg_ids.sql` — `RAW(16)` UUID v7 generator matching Python (`ARC-23`).
    * `pkg_ctx.sql` — `set_tenant`, `set_job_tenant`, `clear_tenant` (`TEN-01`–`TEN-03`).
    * `pkg_platform.sql` — narrow cross-tenant enumeration for `RIP_ADMIN` / `RIP_JOBS` without business data (`COM-22`).
    * `pkg_inventory_alerts.sql` — stock threshold alerts with 24h deduplication (`UX-06`) & `DBMS_SCHEDULER` job (`DB-12`).
  * **Migration Runner & Audits:** `scripts/db_migrate.py` (migrations `001`–`006` for Stage 2 + `007`–`009` for Stage 3, SHA-256 checksums, `upgrade`/`rollback`/`status`), `docs/definer_rights_audit.md`, `docs/permissions_matrix.md`, `docs/data_dictionary.md`.
  * **Tests:** `oracle_db/tests/ut_tenant_isolation.sql` (`utPLSQL`) and static checks in `tests/unit/test_sql_catalog_static.py` + `tests/unit/test_stage1_and_core.py`.
* **What Is Pending in Stage 2 *(Deferred with Docker)*:**
  1. **Pre-migration prerequisite:** Run `oracle_db/schema/00_schemas_and_roles.sql` manually as `SYSDBA` (passing the 5 passwords as `&1`..`&5`) before running `scripts/db_migrate.py`, because `db_migrate.py` connects as `RIP_OWNER` and starts at `01_tables.sql`.
  2. Run `python scripts/db_migrate.py upgrade` → `rollback` → `upgrade` against a clean Oracle `FREEPDB1` container (verifying idempotency).
  3. Execute `oracle_db/tests/ut_tenant_isolation.sql` via `utPLSQL` (`TEN-09`, `DB-08` live catalog verification). *(Note: `test_cross_tenant_isolation` inserts directly into `RIP_OWNER.restaurants` so it requires `RIP_OWNER`, whereas `test_set_job_tenant_restricted` asserts when `SESSION_USER IN ('RIP_APP', 'RIP_APEX')`; test `RIP_APP` restriction separately.)*
  4. Verify `DBMS_SCHEDULER` triggers `pkg_inventory_alerts` automatically when stock drops below reorder threshold.

---

### Stage 3: FastAPI Security, Auth & RBAC (`P3`)
* **Current State:** `🟠 Under Review` / `🟡 Testing` (unit & FastAPI security tests pass with mocked repository/pool; live Oracle + Redis integration tests pending).
* **Open Decision Resolved:** `OPEN-01` resolved via **`D-08` / `ADR-0004`** — login identifier is normalized `email`, verified solely by FastAPI (`argon2id`).
* **What Is Done:**
  * **Oracle Stage 3 Schema & PL/SQL:**
    * `oracle_db/schema/03_stage3_auth_tables.sql` (+ `rollback/03_stage3_auth_tables_rollback.sql`): adds 7 tables (`users`, `branches`, `restaurant_memberships`, `sessions`, `audit_logs`, `notifications`, `integration_clients`) and 7 views (`v_branches`, `v_restaurant_memberships`, `v_notifications`, `v_integration_clients`, `v_audit_logs`, `v_admin_users`, `v_admin_audit_logs`).
    * `oracle_db/plsql/pkg_ctx_stage3.sql`: replaces `pkg_ctx` body to validate live `sessions`, active `users`, active `restaurant_memberships`, and non-suspended `restaurants` inside `set_tenant(p_session_id)`.
    * `oracle_db/plsql/pkg_auth.sql`: `AUTHID DEFINER` package for login lookup, session creation, refresh-token rotation + reuse family revocation, logout, password change, restaurant switching, admin provisioning/suspension, and integration API key verification.
  * **FastAPI Application (`ai_service_fastapi/app/`):**
    * `config.py`: Pydantic `Settings` enforcing `jwt_secret_v1 >= 32 bytes`, `kid` keyring rotation, Argon2id params, rate limit & lockout thresholds.
    * `main.py`: `create_app()`, strict CORS allowlist (`API-07`, no APEX origin), `X-Request-ID`, security headers (`X-Content-Type-Options`, `Referrer-Policy`, `HSTS`), unified bilingual `AppError`/`RequestValidationError`/500 handlers (`SEC-09`: no leaked traces/SQL).
    * `core/`: `security.py` (Argon2id, common password rejection, JWT `kid`, SHA-256 refresh/key hashing, ≥256-bit integration keys), `ids.py` (UUID v7), `money.py` (`Decimal` `ROUND_HALF_UP`), `business_time.py` (cutoff hour logic), `errors.py`, `logging.py` (`structlog` JSON + `request_id`).
    * `db/oracle_client.py`: `OraclePoolManager` forbidding `SYS`/`SYSTEM`/`RIP_OWNER` (`TEN-11`), binding `pkg_ctx.set_tenant` / `set_job_tenant` on acquire and always calling `pkg_ctx.clear_tenant` in `finally` (`TEN-05`).
    * `db/repository.py`: `AuthRepository` protocol + `OracleAuthRepository`.
    * `services/auth_service.py`: login, progressive lockout (`AUT-07`), refresh rotation & reuse-vs-suspension distinction (`AUT-04`, `AUT-05`), logout, `switch_restaurant`, `change_password`, `create_restaurant_with_owner` (one-time temp password).
    * `services/rate_limiter.py`: Redis rate limiting (`fail-closed` with 503 if Redis unavailable, `AUT-08`), trusted proxy IP extraction, 24h `Idempotency-Key` storage.
    * `dependencies.py`: `get_current_principal`, `require_role(*roles)` (tagged for `API-12` route-audit), `require_read_access`, `require_write_access` (stubbed pass-through in Stage 3 for Stage 10 central enforcement per `API-13`), `require_integration_scope(scope)`.
    * **Implemented Endpoints:**
      * `GET /healthz`, `GET /readyz` (`routers/health.py`)
      * `POST /api/v1/auth/login`, `/refresh`, `/logout`, `/switch-restaurant`, `/change-password`, `GET /api/v1/auth/me` (`routers/auth.py`)
      * `POST /api/v1/admin/restaurants` (`Idempotency-Key` required), `POST /api/v1/admin/restaurants/{id}/suspend`, `POST /api/v1/admin/users/{id}/suspend` (`routers/admin.py`)
      * `GET/POST /api/v1/branches`, `GET /api/v1/memberships`, `GET/POST /api/v1/integration-keys`, `DELETE /api/v1/integration-keys/{key_id}`, `GET /api/v1/audit-logs`, `GET /api/v1/integrations/auth-verify` (`routers/restaurant_security.py`)
  * **Scripts & Tests:**
    * `scripts/bootstrap_admin.py` (one-time Platform Admin bootstrap from env vars with `must_change_password`).
    * `scripts/export_openapi.py` & `scripts/ci_checks.py` (`COD-05`, `ARC-27`, `API-02` OpenAPI sync).
    * `tests/security/test_auth_and_rbac.py` & `tests/security/test_oracle_pool_lifecycle.py` (covering JWT rotation, reuse vs. suspended distinction, route coverage `API-12`, RBAC, `RIP_ADMIN` business-route blocking, and mocked pool `clear_tenant` lifecycle).
* **What Is Pending in Stage 3:**
  1. Live integration tests against real Oracle + Redis (`tests/integration/` does not exist yet): real `pkg_ctx.set_tenant`, concurrent pooled requests proving zero context bleed, Redis shutdown proving fail-closed `503`, `RIP_ADMIN` blocked at DB level, and `scripts/bootstrap_admin.py` end-to-end.

---

## 4. Complete Roadmap of All 10 Stages (Reference Blueprint)

### Stage 1 (`P1`): Foundation & Infrastructure — *[Implemented, Pending Docker Verification]*
* **Deliverables:** Repo structure, `docker-compose.yml` (Oracle Free, ORDS/APEX, Redis, FastAPI), `sample_data/` (3 files), `docs/` (`REQUIREMENTS.md`, `architecture.md`, `openapi.json`, `PROGRESS.md`, `PROJECT_RULES.md`, ADRs), `.env.example` *(needs creation)*, CI workflow *(needs creation)*.
* **Gate:** Full offline local startup (`ARC-05`), APEX RTL/Dark Mode & Network ACL verified, resource measurement report (`INF-05`, informs `OPEN-02`).

### Stage 2 (`P2`): Oracle DB & Tenant Isolation — *[Implemented, Pending Live Oracle]*
* **New Tables (15):** `schema_versions`, `restaurants`, `column_mappings`, `products`, `product_aliases`, `sales_unified`, `inventory`, `expenses`, `employees`, `ai_offers`, `product_costs`, `purchase_invoices`, `purchase_invoice_items`, `inventory_movements`, `exchange_rates`.
* **Gate:** Idempotent `db_migrate.py` upgrade/rollback/upgrade, `utPLSQL` (`ut_tenant_isolation.sql`), `DB-08` catalog test, `DBMS_SCHEDULER` stock alert verification.

### Stage 3 (`P3`): FastAPI Security & Auth — *[Implemented, Pending Live Oracle/Redis]*
* **New Tables (7):** `users`, `branches`, `restaurant_memberships`, `sessions`, `audit_logs`, `notifications`, `integration_clients`.
* **Gate:** All auth/RBAC/rotation/lockout/rate-limit/pool-isolation tests green against live Oracle & Redis; `API-12` route guard audit green; `docs/openapi.json` synced.

---

### Stage 4 (`P4`): Data Pipeline & Reconciliation — *[Implemented (4A + 4B), Pending Live Oracle/Arq]*
> **Mandatory Split (`PRO-12`):** Complete **4A**, run tests + Stage Report, and **STOP** for owner approval before **4B**.

* **Dependencies:** Stage 3 closed.
* **New Tables (3 — use `secured_table_template.sql` + `TEN-08` tests):** `uploaded_files`, `ingestion_jobs`, `data_quality_issues` (remember `DB-14`: **no Bronze/raw rows in DB**; store original files via `StorageBackend` and purge after 30 days).

#### Batch 4A — Sales ETL, Column Mapping & Arq Worker
* **Files/Modules to Build:**
  * `ai_service_fastapi/app/schemas/canonical_schema.py` (required: `date`, `item_name`, `quantity`, `unit_price` or `total_sales`; optional: `cost`, `category`, `stock_qty`, `order_time`, `branch`, `staff_name`; extra: `extra_data` JSON dropping card/ID-like patterns per `DB-09`).
  * `column_mapper.py` (`rapidfuzz` + bilingual Arabic/English synonyms dictionary; confidence score `< 0.6` ⇒ unmapped; header-row detection, sheet selection, CSV encoding `utf-8-sig`/`windows-1256` & delimiter `,`/`;`/`\t`; header fingerprint saved in `column_mappings` JSON with export/import).
  * `data_cleaner.py` (Arabic normalization: diacritics, alef/hamza/yaa/taa marbuta; Arabic-Indic digits `٠–٩`; ambiguous `dd/mm` vs `mm/dd` prompt; Excel serial dates; dedup; invalid rows logged to `data_quality_issues` never silently dropped).
  * Upload security (`ETL-14`): `.xlsx`/`.csv` only (reject `.xls` with *"احفظ الملف بصيغة xlsx"*), magic-byte signature check, plan size/row limits, random non-public storage path (`StorageBackend`), Zip-bomb protection, Formula Injection sanitization (`= + - @`).
  * Idempotency & FX (`ETL-10`, `ETL-11`): per-restaurant file `SHA-256` (duplicate ⇒ `409`), deterministic order key dedup, hold rows missing FX rate as `MISSING_FX_RATE` with reprocess endpoint without re-upload.
  * `Graceful Feature Gating` (`ETL-16`): missing `cost` / `order_time` / `stock_qty` disables dependent features cleanly with `FEATURE_UNAVAILABLE` + actionable reason.
  * `Arq` worker (`workers/`) processing in bounded-memory chunks with state machine `uploaded -> parsing -> awaiting_mapping -> validating -> loading -> completed | failed | cancelled`, resumable on crash, cancellable at chunk boundary (`ETL-15`).
  * Endpoints: `/api/v1/upload`, mapping confirmation/profiles, job status polling (`API-11`, no WebSockets), template download (`standard_template.xlsx`), reprocess blocked FX rows.
* **4A Gate:** Clean ingestion of `restaurant_a_arabic.xlsx` & `restaurant_b_english.csv` into `sales_unified`; ≥ 40 realistic headers mapped at ≥ 90% accuracy; corrupt/duplicate/`.xls`/zip-bomb/formula-injection/missing-FX/worker-kill-resume tests all pass.

#### Batch 4B — Cost, Inventory, Expenses & Purchases (3 Channels)
* **Deliverables (`ETL-20`–`ETL-24`):**
  * File import for `inventory`, `expenses`, `purchases` reusing the ETL mapping engine.
  * Manual API endpoints (for APEX Stage 7 screens): inventory items, product costs, expenses, and purchase invoices (header + items; posting a purchase invoice increases `inventory` and updates latest `product_costs` + logs `inventory_movements` with source `purchase`/`manual`/`import`/`api`). Remember `ETL-23`: inventory is **never** deduced from sales (no BOM).
  * External POS/ERP integration endpoints: `POST /api/v1/integrations/{sales|inventory|expenses|purchases}` authenticated by `require_integration_scope(...)` + `Idempotency-Key` + `data_quality_issues` logging.
* **4B Gate:** Proven parity across all 3 channels (manual, file, API); purchase invoice posting updates stock and latest cost; `inventory_movements` matches balances.

---

### Stage 5 (`P5` + `P11`): Analytics, Charts & Algorithms Module — *[Implemented, Pending Live Oracle]*
* **Dependencies:** Stage 4 closed. New Tables: None (`DB-15`: calculate KPIs directly from indexed `sales_unified`).
* **Deliverables:**
  * Analytics service + `/api/v1/analytics` (`ANA-01`–`ANA-04`): total sales, net profit (using `ETL-24` cost priority: sale row `cost` → latest `product_costs` ≤ sale date → gating `ETL-16`), top/bottom items, inventory status, period-over-period comparison (`no_baseline` when missing, zero-division safe), Arabic *"ماذا حدث اليوم؟"* summary templates.
  * `charts_generator.py`: `Matplotlib`/`Seaborn` with `Agg` backend, time/memory bounds, returning PNG/Base64 (Arabic PNG rendering only if shaping/bidi libs pass `ARC-04` license check; otherwise English/fallback labels per `ANA-02`).
  * `algorithms_engine.py` + `/api/v1/algorithms` (`ALG-01`–`ALG-07`): `Bubble Sort`, `Merge Sort` (stable), `Linear Search`, `Binary Search` (enforcing sorted input) on restaurant data (`owner`/`manager` tenant-isolated) or synthetic data (`admin` synthetic only), measuring `perf_counter` ms, item count, and comparison count. Enforce `5,000`-item cap for Bubble Sort, `10s` timeout, rate limit, `422` on excess. Never use these in production paths.
* **Gate:** KPI numbers match independent Pandas reference on ≥ 5,000 rows; SQL == Python `business_day_cutoff_hour` parity test passes; `ALG-02..06` edge/limit tests pass.

---

### Stage 6 (`P6` + `P7`): Classical ML Models & Smart Offers Engine — *[Implemented, Pending Live Oracle]*
* **Dependencies:** Stage 5 (+ 4B) closed.
* **New Table (1):** `offer_feedback` (`oracle_db/schema/05_stage6_ml_offers_tables.sql`, migration `012`).
* **Deliverables:**
  * `forecasting.py` (`Linear Regression` daily sales forecast) & `clustering.py` (`K-Means` 3 clusters: star/medium/slow with documented features, normalization, fixed `random_state=42`; fallback to revenue+qty when cost missing).
  * Data gate (`AI-03`): require ≥ 30 business days AND ≥ 200 orders (else return remaining days message). Hold-out evaluation logging `MAE` (`AI-04`); suppress low-quality forecasts; return ranges + confidence (`AI-05`).
  * Document methodology + `rule_version` (`v1.0.0`) in `docs/insights_methodology.md` (`AI-07`).
  * `offers_engine.py` + `/api/v1/offers` + `/api/v1/ml/*` (`OFR-01`–`OFR-07`):
    * Combo/slow-stock clearance (requires `stock_qty`) & slump-hour/day offers (`Happy Hour`).
    * **Strict Margin Protection (`OFR-03`):** compute minimum price from cost + `min_margin_pct` (owner-configured, **NO default value**; if cost or `min_margin_pct` is missing, do not suggest discounts).
    * Optional Market Basket (`X+Y`: support ≥ 3%, co_count ≥ 20, lift ≥ 1.2).
    * Every offer stored in `ai_offers` (`new -> viewed -> accepted | rejected | expired`) with computed numeric evidence, confidence, impact range, deduplication key, and `offer_feedback` ("helpful/not helpful").
  * **Freeze `/api/v1` contract** and finalize `docs/openapi.json` (`0.6.0`) before Stages 7 & 8.
* **Gate:** Documented hold-out `MAE`; zero false positives on random noise (`AI-06`); zero margin-violating discounts; offer lifecycle & feedback tests pass.

---

### Stage 7 (`P9`): Oracle APEX Web Dashboard (`RIP_APEX`) — **NEXT TO IMPLEMENT**
* **Dependencies:** Stage 6 closed (API contract frozen). Strictly separated from Flutter.
* **Deliverables:**
  * Restaurant APEX App (`RIP_APEX` parsing schema ONLY; `RIP_ADMIN` app is Stage 10).
  * `oracle_db/apex/api_endpoint_config.sql` (ONLY SQL/APEX file containing `BASE_URL`) & `pkg_api_bridge.sql` (`APEX_WEB_SERVICE` calling FastAPI server-side only, `AUT-13`).
  * Custom Authentication Scheme (`AUT-12`, `ADR-0004`): login page posts email/password server-side to `/api/v1/auth/login`, stores `rip_session_id` + tokens in **Restricted** session items with Session State Protection (`APX-05`).
  * `Initialization/Cleanup PL/SQL` calling `pkg_ctx.set_tenant` / `clear_tenant` (`TEN-05`, `APX-08`).
  * Role-based Authorization Schemes (`APX-04`), bind variables everywhere (`APX-06`), HttpOnly/Secure/SameSite cookies + CSP (`APX-07`), self-hosted fonts (`APX-10`), `custom_assets/dashboard.css` & `dashboard.js` with zero tokens/API calls (`APX-11`).
  * Pages (`APX-02`, `UX-01`–`UX-10`): Login, Dashboard (human business language—never expose "K-Means"/"Linear Regression"), Upload & Column Mapping (`ETL-08` 10-row before/after preview), Inventory/Alerts/Manual Entry/Purchase Invoices, Forecasts, Smart Offers, Arabic RTL + Dark Mode, loading/empty/error states.
* **Gate:** Full `Playwright` E2E manager journey passes; restricted session-item tampering fails; RTL + Dark Mode verified.

---

### Stage 8 (`P10`): Flutter Mobile App
* **Dependencies:** Stage 6 closed (independent of APEX).
* **Deliverables (`mobile_flutter/`):**
  * `lib/core/api_config.dart` (ONLY Dart file containing `BASE_URL`) & `api_client.dart` (injects Bearer token, single-retry refresh on `401`, maps errors to Arabic).
  * Token storage (`AUT-11`): Access Token in memory only; Refresh Token in `flutter_secure_storage` (Keychain/Keystore).
  * Theme & UX (`FLT-05`–`FLT-08`): `Riverpod`, Arabic RTL default + English, bundled Arabic font (`ARC-03`), `Sage & Saffron` palette (Light `#1F4E3D`/`#D4A24C`/`#FAF7F2`; Dark `#0F1512`/`#17201B`/`#4FA383`/`#E0B563`), WCAG AA contrast, readable on `375px` width, Android API 26+ target (iOS out of scope).
  * 5 Screens (`lib/features/`): `auth`, `dashboard`, `inventory`, `forecasts`, `smart_offers`. **Read-only monitoring** except accepting/rejecting offers and submitting helpful/not-helpful feedback (`FLT-02`).
* **Gate:** `dart format` + `dart analyze` clean; `flutter_test` unit + widget tests pass; Android emulator integration test (login → live dashboard) passes (`FLT-09`).

---

### Stage 9 (`P8` + `P12`): Temporary Laravel Gateway, Hardening & Defense Readiness
* **Dependencies:** Stages 1–8 closed.
* **Deliverables:**
  * `backend_laravel/` (`routes/api.php`, Controllers, `FastApiBridgeService.php`): pure stateless HTTP passthrough on `:8000` → FastAPI `:8001` forwarding `Authorization` and `X-Request-ID` (`API-09`). Zero business logic, zero DB tables, zero auth state (`AUT-01`). (`/integrations/*` hits FastAPI directly.)
  * Realistic demo restaurant dataset + `docs/demo_script.md` (`UX-10`).
  * `docs/security_review.md` (OWASP Top 10 item-by-item covering FastAPI, APEX, PL/SQL), `docs/runbooks/restore.md`, `docs/runbooks/laravel_removal.md`, `docs/user_guide_ar.md`, `docs/security_exceptions.md`.
  * Scheduled Oracle Data Pump + StorageBackend backup/restore drill (`INF-08`) with documented restore time.
* **Gate:** Contract parity test (`API-03`) produces identical responses on `:8000` and `:8001`; **automated Laravel removal test (`API-10`)** deletes `backend_laravel/` in a temp copy, switches `BASE_URL` in the 2 config files, and passes E2E; backup restore verified.

---

### Stage 10 (`P13`): Commercial Layer & Production Launch
* **Dependencies:** Stage 9 closed (**zero dependency on Laravel — Laravel may be deleted**).
* **New Tables (3):** `subscription_plans`, `subscriptions`, `subscription_receipts` (plus `scheduler_locks` if not already created for `INF-06`).
* **Deliverables (Section 13 & 14):**
  * **Central Subscription Enforcement (`COM-01`–`COM-06`, `API-13`):** activate `require_read_access` / `require_write_access` without changing endpoint signatures. `expired` (derived via `now > end_date + grace_days`) ⇒ read/export only (`403 SUBSCRIPTION_EXPIRED` on writes). `suspended` ⇒ login blocked (`ACCOUNT_SUSPENDED`), sessions revoked, 90-day clock from `restaurants.suspended_at`. Plan limits enforced in backend; seeder creates 14-day Trial plan only.
  * **Manual Billing & QR/PDF Receipts (`COM-07`, `COM-10`–`COM-14`):** admin logs manual payment (`Idempotency-Key`), creates receipt `RIP-YYYY-NNNNNN`, extends subscription atomically, generates Arabic `WeasyPrint` PDF + QR pointing to rate-limited `/verify/{token}` (≥128-bit random token stored hashed). Platform income summary per currency without conversion and zero restaurant sales access.
  * **Data Retention (`COM-20`–`COM-22`):** `pkg_retention` (`RIP_JOBS` only) + central table registry check; 7-day pre-notice before day 90; hard-delete business data + anonymize receipts/audit logs; `dry-run` default env flag + clock injection for testing.
  * **Mandatory Admin TOTP (`COM-23`):** `pyotp` QR enrollment + 10 hashed recovery codes; admin sessions 10m access / 3d refresh; stricter rate limit; APEX admin auth supports TOTP step.
  * **Platform Admin APEX App (`RIP_ADMIN`):** Manage restaurants, plans, subscriptions, manual payments, receipts (zero sales/inventory/expenses access).
  * **Production Deploy & Load Testing:** `Caddy` HTTPS (only 80/443 exposed), `make release`, `docs/deploy.md`, `locust` load test (`p95 < 800ms` at 50 concurrent users → `docs/load_test_report.md`), disk & Oracle Free capacity alerts (70% warn / 85% critical per `ARC-06`), editable privacy/terms templates (`COM-24`).
* **Gate:** Clean server install from `docs/deploy.md` only; all commercial/TOTP/receipt/retention tests pass; load test report passes.

---

## 5. Immediate Action Checklist for the Continuing AI

When resuming work from this repository, execute in this exact order:

1. **Read Authority Files First:** Read `docs/PROJECT_RULES.md`, `docs/PROGRESS.md`, `docs/adr/0004-login-identifier-email-open-01.md`, and `scripts/ci_checks.py`.
2. **Verify Local Baseline Immediately:**
   ```bash
   ruff check .
   mypy ai_service_fastapi scripts
   python scripts/ci_checks.py
   pytest tests/unit tests/security -v
   ```
3. **Owner Directive (2026-12-26) — Defer Docker & Focus on Building:**
   * The owner explicitly instructed to **defer Docker / live Oracle & Redis verification for now** and proceed with building the remaining stages using local Python/unit/security/mocked tests, `ruff`, `mypy`, and `scripts/ci_checks.py`.
   * Keep Stages 1–6 marked `🟠 قيد المراجعة` / `🟡 جاري الاختبار` in `docs/PROGRESS.md` (do **not** mark `✅ مكتملة` until live Docker integration + `utPLSQL` + ≥85% coverage pass per `PRO-07`).
   * Baseline coverage check (`2026-12-26`): **38/38** unit & security tests pass (0 `ruff` errors, 0 `mypy` errors across 52 source files, `ci_checks.py` green); Stage 5 & Stage 6 critical modules are at 90%–100% coverage, while Oracle repository adapters (`repository.py`, `etl_repository.py`, `ml_offers_repository.py`) await live Oracle integration tests.
4. **Proceed to Stage 7 (`RIP_APEX`):** Follow `PRO-02` (≤30-line plan first) and build the Oracle APEX restaurant application (`oracle_db/apex/`, `api_endpoint_config.sql`, `pkg_api_bridge.sql`, custom server-side auth, RTL + Dark Mode).
5. **When Docker Is Later Available (to close Stages 1–3):**
   * Run `docker compose -f infra/docker-compose.yml up -d`.
   * Complete `infra/oracle_init/README.md` steps (`FREEPDB1`, ORDS/APEX, ACL, RTL/Dark check) and record resource usage (`INF-05`, resolving `OPEN-02`).
   * Execute `00_schemas_and_roles.sql` as `SYSDBA`, then run `python scripts/db_migrate.py upgrade` (plus rollback & re-upgrade), `ut_tenant_isolation.sql`, and `python scripts/bootstrap_admin.py`.
   * Add and run live `tests/integration/` tests (real Oracle Pool isolation, Redis fail-closed `503`, `RIP_ADMIN` denial, `DBMS_SCHEDULER` stock alerts) and issue formal Stage 1–3 closure reports (`PRO-03`, `PRO-07`).
