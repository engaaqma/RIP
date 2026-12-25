# تقرير إغلاق المرحلة 4A — خط أنابيب المبيعات والمطابقة والتنظيف (RIP)

> **الحالة:** ✅ **مكتملة (بانتظار المرحلة 4B)** — `4A.1` + `4A.2` + `4A.3` + `4A.4`  
> **المرحلة 4B:** `⬜ لم تبدأ` — **توقّف تام قبل 4B** وفق `PRO-04` و`PRO-12`.  
> **التاريخ:** `2026-12-25`  
> **المرجع الأعلى:** [PROJECT_RULES.md](../PROJECT_RULES.md) · [PROGRESS.md](../PROGRESS.md) · [openapi.json](../openapi.json) · [ADR-0002](../adr/0002-approved-libraries-licenses.md) · [ADR-0003](../adr/0003-resource-limits-and-measurement-plan.md)

---

## 1. ملخص ما بُني وعُدّل (الأجزاء 4A.1 – 4A.4)

### 4A.1 — طبقة Oracle والهجرات والعزل (`DB-08`, `DB-14`, `TEN-08`)
- [04_stage4a_etl_tables.sql](../../oracle_db/schema/04_stage4a_etl_tables.sql) (الهجرة `010_stage4a_etl_tables`) + [04_stage4a_etl_tables_rollback.sql](../../oracle_db/schema/rollback/04_stage4a_etl_tables_rollback.sql):
  - 3 جداول فقط بلا صفوف خام (`Bronze`): `uploaded_files`، `ingestion_jobs`، `data_quality_issues`.
  - 3 Views مؤمَّنة بـ `SYS_CONTEXT('RIP_CTX','RESTAURANT_ID')` و`WITH CHECK OPTION`: `v_uploaded_files`، `v_ingestion_jobs`، `v_data_quality_issues`.
  - صلاحيات دنيا: `SELECT, INSERT, UPDATE` لـ `RIP_APP, RIP_JOBS` فقط (**0** لـ `RIP_ADMIN`, `RIP_APEX`, `PUBLIC`، و**0** على الجداول الأساسية).
- [ut_tenant_isolation.sql](../../oracle_db/tests/ut_tenant_isolation.sql): توسيع الحزمة باختبار `test_stage4a_etl_isolation_and_constraints`.
- تحديث [data_dictionary.md](../data_dictionary.md) و[permissions_matrix.md](../permissions_matrix.md).

### 4A.2 — قلب محرك Sales ETL وأمان الرفع
- [config.py](../../ai_service_fastapi/app/config.py): حدود الحجم والصفوف والاحتفاظ (30 يوماً) وعتبة الثقة (`0.6`) وحد حجم `extra_data`.
- [storage.py](../../ai_service_fastapi/app/services/storage.py): `StorageBackend` + `LocalStorageBackend` بمفاتيح UUID v7 عشوائية وحماية Path Traversal وحذف آمن.
- [upload_security.py](../../ai_service_fastapi/app/services/upload_security.py): `xlsx`/`csv` فقط، رفض `.xls` (وOLE2 المموّه) برسالة تحوي حرفياً `"احفظ الملف بصيغة xlsx"`، Magic Bytes، حماية Zip-bomb، تعقيم Formula Injection، و`SHA-256`.
- [canonical_schema.py](../../ai_service_fastapi/app/schemas/canonical_schema.py): المخطط الموحّد، آلة الحالات، وحذف البطاقات/الهويات/الجوازات من `extra_data` (`DB-09`).
- [column_mapper.py](../../ai_service_fastapi/app/services/column_mapper.py): `rapidfuzz==4.0.1` (`MIT`) + قاموس مرادفات عربي/إنجليزي، اكتشاف العناوين/الورقة/ترميز `windows-1256`/الفاصل، `Header Fingerprint`، استيراد/تصدير JSON، ومعاينة 10 صفوف (`ETL-08`).
- [data_cleaner.py](../../ai_service_fastapi/app/services/data_cleaner.py): تطبيع العربية والأرقام العربية-الهندية، كشف التباس `dd/mm` مقابل `mm/dd`، Excel Serial Dates، `Decimal` + `ROUND_HALF_UP`، UTC + يوم العمل المحلي (`Asia/Aden`, cutoff `4`)، مفتاح تكرار حتمي، `MISSING_FX_RATE` مع `reprocess_ref`، و`Graceful Feature Gating` (`FEATURE_UNAVAILABLE`).

### 4A.3 — مستودع Oracle + عامل Arq الخلفي
- [etl_repository.py](../../ai_service_fastapi/app/db/etl_repository.py): تنفيذ كافة عمليات `4A` على Views المؤمَّنة فقط مع `409 DUPLICATE_FILE` و`JSON_TABLE` لمطابقة البصمات دون بناء SQL نصي.
- [sales_etl_worker.py](../../ai_service_fastapi/app/workers/sales_etl_worker.py): عامل `Arq` (`arq==0.28.0` `MIT`) يعمل بحساب `RIP_JOBS`، دفعات محدودة الذاكرة، checkpoint/resume، إلغاء نظيف عند حد الدفعة، وإعادة معالجة `MISSING_FX_RATE` دون إعادة رفع الملف.
- [docker-compose.yml](../../infra/docker-compose.yml): إضافة خدمة `worker` ومجلد `upload_data` المشترك بين `api` و`worker` دون المساس بإعدادات `oracle` أو `ords` (`8181`) أو `redis:7-alpine`.

### 4A.4 — مسارات API وعقد OpenAPI وتشغيل الحاويات
- [upload.py](../../ai_service_fastapi/app/schemas/upload.py) و[sales_upload.py](../../ai_service_fastapi/app/routers/sales_upload.py) (بلا قبول `restaurant_id` من المستخدم `TEN-06`، Polling فقط `API-11`، ومربوطة بالكامل بـ `require_role` + `require_read_access`/`require_write_access` `API-12/13`):
  - `GET /api/v1/upload/template`
  - `POST /api/v1/upload`
  - `POST /api/v1/upload/{job_id}/confirm-mapping`
  - `GET /api/v1/upload/jobs/{job_id}`
  - `POST /api/v1/upload/jobs/{job_id}/cancel`
  - `POST /api/v1/upload/jobs/{job_id}/resume`
  - `POST /api/v1/upload/jobs/{job_id}/reprocess-fx`
  - `GET /api/v1/upload/mappings`
  - `GET /api/v1/upload/mappings/{mapping_id}/export`
  - `POST /api/v1/upload/mappings/import`
- [dependencies.py](../../ai_service_fastapi/app/dependencies.py) و[main.py](../../ai_service_fastapi/app/main.py): حقن `get_etl_repo`، `get_storage_backend`، و`get_job_enqueuer`، ورفع إصدار العقد إلى `0.4.0`.
- [Dockerfile.api](../../infra/Dockerfile.api): تضمين `sample_data/standard_template.xlsx` وإنشاء `/app/storage/uploads` بملكية `ripuser`.
- [requirements.txt](../../ai_service_fastapi/requirements.txt): إضافة `rapidfuzz==4.0.1` (`MIT`)، `arq==0.28.0` (`MIT`)، `python-multipart==0.0.37` (`Apache-2.0`)، وتثبيت **`redis==5.3.1`** المتوافقة مع `arq==0.28.0`.
- تحديث [openapi.json](../openapi.json) والتحقق عبر `ci_checks.py`.

---

## 2. أوامر التشغيل والاختبار الدقيقة

```powershell
# 1. بناء وتشغيل api وworker فقط دون المساس بـ oracle / ords / redis
docker compose -f infra/docker-compose.yml --env-file .env build api
docker compose -f infra/docker-compose.yml --env-file .env up -d --no-deps api worker

# 2. التحقق من الصحة والموارد
docker ps --filter "name=rip-"
docker stats --no-stream
curl.exe -s http://localhost:8001/readyz

# 3. تصدير العقد وفحوص الجودة الثابتة
.\.venv\Scripts\python.exe scripts/export_openapi.py
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\mypy.exe ai_service_fastapi scripts
.\.venv\Scripts\python.exe scripts/ci_checks.py

# 4. جميع الاختبارات (وحدة + أمان + تكامل حي + E2E) مع قياس التغطية
.\.venv\Scripts\pytest.exe tests/unit tests/security tests/integration -v --cov=ai_service_fastapi --cov-report=term-missing

# 5. اختبارات Oracle utPLSQL
# EXEC UT3.ut.run('RIP_OWNER.ut_tenant_isolation');
```

---

## 3. نتائج الاختبارات والقياسات بالأرقام

| الفحص / الحزمة | النتيجة | التفاصيل |
|---|---|---|
| `ruff check .` | ✅ PASS (`exit 0`) | `All checks passed!` |
| `mypy ai_service_fastapi scripts` | ✅ PASS (`exit 0`) | `Success: no issues found in 39 source files` |
| `python scripts/ci_checks.py` | ✅ PASS (`exit 0`) | `COD-05`, `ARC-27`, `OpenAPI sync` مطابقة 100% |
| `pytest tests/unit tests/security tests/integration -v` | ✅ **44 passed, 0 failed, 0 skipped** | `10.66s` (تتضمن E2E حياً عبر `rip-fastapi` + `rip-worker` + `rip-redis` + `rip-oracle`) |
| `UT3.ut.run('RIP_OWNER.ut_tenant_isolation')` | ✅ **6 tests, 0 failed, 0 errored, 0 disabled** | `1.41s` |
| `http://localhost:8001/readyz` | ✅ **`200 OK`** | `{"status":"ready","checks":{"oracle":"ok","redis":"ok"}}` |
| حالة الحاويات (`rip-*`) | ✅ **5/5 تعمل** | `oracle`, `ords-apex`, `redis`, `fastapi` (`healthy`) + `worker` (`Up`, متصل بـ Redis) |

### قياس الموارد بعد إضافة `rip-worker` (`INF-05` — جهاز `15.79 GiB`)
| الخدمة | `mem_limit` | الاستهلاك الفعلي | النسبة من الحد | CPU | PIDs |
|---|---:|---:|---:|---:|---:|
| `rip-oracle` | `4g` | `2.444 GiB` | `61.11%` | `3.86%` | 101 |
| `rip-ords-apex` | `1536m` | `704.6 MiB` | `45.87%` | `0.11%` | 53 |
| `rip-fastapi` | `512m` | `62.75 MiB` | `12.26%` | `0.25%` | 5 |
| `rip-worker` | `512m` | `47.95 MiB` | `9.37%` | `0.20%` | 4 |
| `rip-redis` | `256m` | `20.91 MiB` | `8.17%` | `0.74%` | 7 |
| **الإجمالي** | **`6.75 GiB` (`42.7%`)** | **`~3.26 GiB` (`20.6%`)** | — | — | — |

> **الهامش الحر:** مجموع `mem_limit` يبقي **`57.3%` (`9.04 GiB`)** حراً من الذاكرة (`≥ 20%`).

---

## 4. جدول تغطية الكود لكل ملف حرج (`COD-07 ≥ 85%`)

| الملف | العبارات | غير المغطّاة | التغطية |
|---|---:|---:|---:|
| `ai_service_fastapi/app/config.py` | 79 | 2 | **97%** |
| `ai_service_fastapi/app/core/business_time.py` | 11 | 0 | **100%** |
| `ai_service_fastapi/app/core/errors.py` | 18 | 0 | **100%** |
| `ai_service_fastapi/app/core/ids.py` | 21 | 2 | **90%** |
| `ai_service_fastapi/app/core/logging.py` | 28 | 0 | **100%** |
| `ai_service_fastapi/app/core/money.py` | 13 | 0 | **100%** |
| `ai_service_fastapi/app/core/security.py` | 81 | 11 | **86%** |
| `ai_service_fastapi/app/db/etl_repository.py` | 294 | 12 | **96%** |
| `ai_service_fastapi/app/db/oracle_client.py` | 111 | 12 | **89%** |
| `ai_service_fastapi/app/db/repository.py` | 246 | 4 | **98%** |
| `ai_service_fastapi/app/dependencies.py` | 95 | 13 | **86%** |
| `ai_service_fastapi/app/main.py` | 81 | 10 | **88%** |
| `ai_service_fastapi/app/routers/admin.py` | 30 | 0 | **100%** |
| `ai_service_fastapi/app/routers/auth.py` | 39 | 0 | **100%** |
| `ai_service_fastapi/app/routers/health.py` | 23 | 2 | **91%** |
| `ai_service_fastapi/app/routers/restaurant_security.py` | 46 | 1 | **98%** |
| `ai_service_fastapi/app/routers/sales_upload.py` | 170 | 6 | **96%** |
| `ai_service_fastapi/app/schemas/auth.py` | 108 | 0 | **100%** |
| `ai_service_fastapi/app/schemas/canonical_schema.py` | 129 | 4 | **97%** |
| `ai_service_fastapi/app/schemas/upload.py` | 82 | 0 | **100%** |
| `ai_service_fastapi/app/services/auth_service.py` | 116 | 5 | **96%** |
| `ai_service_fastapi/app/services/column_mapper.py` | 235 | 11 | **95%** |
| `ai_service_fastapi/app/services/data_cleaner.py` | 359 | 29 | **92%** |
| `ai_service_fastapi/app/services/rate_limiter.py` | 82 | 9 | **89%** |
| `ai_service_fastapi/app/services/storage.py` | 67 | 3 | **96%** |
| `ai_service_fastapi/app/services/upload_security.py` | 87 | 4 | **95%** |
| `ai_service_fastapi/app/workers/sales_etl_worker.py` | 287 | 38 | **87%** |
| **الإجمالي (`TOTAL`)** | **2938** | **178** | **94%** |

---

## 5. الانحرافات والأخطاء المُصلحة وADRs المحدّثة
1. **تثبيت `redis==5.3.1` بدل `redis==8.2.1`:** `arq==0.28.0` يشترط `redis<6,>=4.2.0`؛ رُصد التعارض أثناء بناء صورة Docker وتم تثبيت النسخة المتوافقة.
2. **تحديث [ADR-0002](../adr/0002-approved-libraries-licenses.md):** توثيق وتدقيق تراخيص `rapidfuzz==4.0.1` (`MIT`), `arq==0.28.0` (`MIT`), `python-multipart==0.0.37` (`Apache-2.0`).
3. **تحديث [ADR-0003](../adr/0003-resource-limits-and-measurement-plan.md):** إضافة قياسات `docker stats` بعد تشغيل `rip-worker` (هامش حر `57.3%`).
4. **إصلاحات جذرية في `4A`:** `ORA-01745` (`:uid` ← `:user_id`)، `ORA-00932` (`COALESCE` على `None` في Oracle)، `S608` (`JSON_TABLE` بدل بناء `IN (...)` نصياً)، واكتشاف فاصل CSV بالمنوال الموجب (`mode_count`) لدعم أسطر الشعارات قبل الترويسة.

---

## 6. القيود المعروفة
1. **الدفعة `4B` لم تبدأ بعد** (`PRO-01`, `PRO-12`): استيراد `inventory/expenses/purchases`، شاشات الإدخال اليدوي، ونقاط `/api/v1/integrations/{sales|inventory|expenses|purchases}`.
2. خدمة `rip-worker` لا تملك `healthcheck` منفصل لأن `arq` عملية CLI بلا منفذ HTTP؛ يتم التحقق من جاهزيتها عبر `docker logs rip-worker` وتنفيذ المهام الحية.
3. سياسة حذف الملفات الأصلية بعد 30 يوماً (`expires_at`/`purged_at`) ستُفعَّل آلياً ضمن خدمة `Retention` في المرحلة 10 (`COM-20`).
4. تحذير واحد غير مؤثر في `pytest`: `StarletteDeprecationWarning` (`httpx` / `TestClient`).
5. تم تنظيف جميع صفوف وملفات الاختبار الاصطناعية من Oracle ومن `/app/storage/uploads`.

---

## 7. قائمة الفحص اليدوي الكاملة (10 خطوات)
1. **الحاويات:** شغّل `docker ps --filter "name=rip-"` وتأكد أن `oracle`, `ords-apex`, `redis`, `fastapi` بحالة `healthy` و`worker` بحالة `Up`.
2. **سجلات العامل:** شغّل `docker logs --tail 10 rip-worker` وتأكد من ظهور `Starting worker for 2 functions: process_sales_ingestion_job, reprocess_missing_fx_job`.
3. **الجاهزية:** افتح `http://localhost:8001/readyz` وتأكد من HTTP `200 OK` و`{"status":"ready","checks":{"oracle":"ok","redis":"ok"}}`.
4. **Swagger:** افتح `http://localhost:8001/docs` وتحقق من ظهور مسارات `/api/v1/upload/*` فقط دون أي مسار من `4B` أو المراحل `5–10`.
5. **تنزيل القالب:** بحساب `owner` نفّذ `GET /api/v1/upload/template` وتأكد من تنزيل ملف `standard_template.xlsx` صالح.
6. **أمان الرفع:** ارفع ملفاً بامتداد `.xls` إلى `POST /api/v1/upload` وتأكد من HTTP `422` ووجود عبارة `"احفظ الملف بصيغة xlsx"` في الرسالة.
7. **رحلة الرفع كاملة:** ارفع `sample_data/restaurant_a_arabic.xlsx`، تحقق من `header_row_index=3` ومعاينة الصفوف، ثم أكّد الربط عبر `POST /api/v1/upload/{job_id}/confirm-mapping` بـ `date_order_hint="DMY"`، ثم استطلع `GET /api/v1/upload/jobs/{job_id}` حتى `completed` و`inserted_rows=6`.
8. **منع التكرار:** أعد رفع نفس الملف لنفس المطعم وتأكد من HTTP `409` وكود `DUPLICATE_FILE`.
9. **العزل ومنع الأدمن:** حاول الوصول إلى `GET /api/v1/upload/jobs/{job_id}` بحساب مطعم آخر (توقع `404`) وبحساب `platform_admin` (توقع `403`).
10. **الجودة و`utPLSQL`:** شغّل `ruff check .`، `mypy ai_service_fastapi scripts`، `python scripts/ci_checks.py`، `pytest tests/unit tests/security tests/integration -v` (`44 passed, 0 skipped`)، و`EXEC UT3.ut.run('RIP_OWNER.ut_tenant_isolation');` (`6 tests, 0 failed`).

---

> **توقّف تام (`PRO-04` / `PRO-12`):** أُغلقت الدفعة **4A** رسمياً. بانتظار إذنك الصريح لبدء **المرحلة 4B**.
