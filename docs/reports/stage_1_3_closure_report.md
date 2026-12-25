# تقرير إغلاق المراحل 1 و2 و3 — منصة ذكاء الأعمال والتحليل للمطاعم (RIP)

> **الحالة:** ✅ **مكتملة ومُختبَرة فعلياً على بيئة حية** (`3 / 10` = **30%**) — **توقّف كامل قبل المرحلة 4A** وفق `PRO-04`.  
> **المرجع الأعلى:** [docs/PROJECT_RULES.md](../PROJECT_RULES.md) (`2.0 FINAL`) · [ADR-0004](../adr/0004-login-identifier-email-open-01.md) (`OPEN-01` = RESOLVED) · [docs/PROGRESS.md](../PROGRESS.md) (مطابق تماماً لـ [progress_10_stages.md](../../progress_10_stages.md)).

---

## 1. ملخص ما بُني وعُدّل (مع الحفاظ على إصلاحات Docker المحلية)

### البيئة والحاويات الجارية (دون `build` أو `down -v` ودون تغيير وسم `redis:7-alpine`)

| الحاوية | الصورة | الحالة والمنفذ | ملاحظات |
|---|---|---|---|
| `rip-oracle` | `container-registry.oracle.com/database/free:latest` (`23.26.4.0.0`) | `healthy` — `1521` (`FREEPDB1`) | healthcheck: `["CMD", "/opt/oracle/checkDBStatus.sh"]` |
| `rip-ords-apex` | `container-registry.oracle.com/database/ords:latest` (`26.3`) | `healthy` — `8181->8080` | `CONN_STRING="oracle:1521/FREEPDB1"`، `ORACLE_USER_PWD=${ORACLE_SYS_PASSWORD}`، `plsql.gateway.mode=proxied` |
| `rip-redis` | `redis:7-alpine` | `healthy` — `127.0.0.1:6379` | `maxmemory 192mb`، `noeviction`، `appendonly yes` |
| `rip-fastapi` | `infra-api` (non-root) | `healthy` — `8001` | `/readyz` يعيد **`200 OK`** مع `{"status":"ready","checks":{"oracle":"ok","redis":"ok"}}` |

### تشخيص وإصلاح `/readyz` (`503` السابق)
- **السببان الجذريان:**
  1. حسابات Oracle (`RIP_OWNER`, `RIP_APP`, `RIP_APEX`, `RIP_ADMIN`, `RIP_JOBS`) لم تكن قد أُنشئت داخل `FREEPDB1` بعد (`ORA-01017`).
  2. دالة `_lifespan` في [main.py](../../ai_service_fastapi/app/main.py) لم تكن تستدعي `oracle_pool.init_pools()` عند بدء التشغيل، بينما `OraclePoolManager.ping()` يعيد `False` إذا كان `_app_pool` غير مهيأ.
- **الإصلاح:** تطبيق `00_schemas_and_roles.sql` وتشغيل الهجرات `001–009`، وتهيئة `oracle_pool.init_pools()` في `_lifespan` مع fallback آمن في [health.py](../../ai_service_fastapi/app/routers/health.py)، ومزامنة الملفات المعدّلة داخل `rip-fastapi` وإعادة تشغيلها.

### الملفات المُنشأة أو المُحدَّثة
- **المرحلة 1:**
  - التحقق من وجود [.env.example](../../.env.example) (وتحديث `ORDS_PORT=8181` بلا أي أسرار) و[.github/workflows/ci.yml](../../.github/workflows/ci.yml) وملفات `sample_data/` الثلاثة و`docs/{REQUIREMENTS,architecture,openapi.json}` و`docs/adr/0001..0004`.
  - تثبيت **Oracle APEX `26.2.0`** محلياً داخل `FREEPDB1` (`20 actions passed, 0 failed`, `dba_registry.status = VALID`) دون أي تنزيل من الإنترنت.
  - تطبيق والتحقق من [00_apex_ords_acl_check.sql](../../infra/oracle_init/00_apex_ords_acl_check.sql) (`DB-13`): `RIP_APEX` يملك `HTTP` حصرياً للمضيف `api` المنفذ `8001`.
  - التحقق من دعم `Arabic/RTL` (**17** لغة عربية في `wwv_flow_languages`) و`Dark Mode` (`DARK`, `DARK_AUTO`).
  - تحديث [README.md](../../README.md)، [infra/oracle_init/README.md](../../infra/oracle_init/README.md)، و[ADR-0003](../adr/0003-resource-limits-and-measurement-plan.md) بقياسات `docker stats` الفعلية (`INF-05`).
- **المرحلة 2:**
  - [00_schemas_and_roles.sql](../../oracle_db/schema/00_schemas_and_roles.sql): إضافة `DROP ANY CONTEXT` لـ `RIP_OWNER` ليعمل سكربت التراجع `02_views_indexes_rollback.sql` بنجاح.
  - حزم PL/SQL ([pkg_ids.sql](../../oracle_db/plsql/pkg_ids.sql)، [pkg_ctx.sql](../../oracle_db/plsql/pkg_ctx.sql)، [pkg_platform.sql](../../oracle_db/plsql/pkg_platform.sql)، [pkg_inventory_alerts.sql](../../oracle_db/plsql/pkg_inventory_alerts.sql)، [pkg_auth.sql](../../oracle_db/plsql/pkg_auth.sql)): معالجة `ORA-01927` عند `REVOKE EXECUTE ... FROM PUBLIC` الأولي لجعل السكربتات **idempotent** بالكامل.
  - [pkg_ids.sql](../../oracle_db/plsql/pkg_ids.sql): إصلاح تصادم `SYS_GUID()` في `new_id()` عبر تمريرها بـ `STANDARD_HASH(..., 'SHA256')` مع `VARCHAR2(64)` — تم إثبات **1000/1000** معرّف UUID v7 فريد وصحيح (`VERSION: 7`).
  - تثبيت **`utPLSQL v3.2.4`** في المخطط `UT3` داخل `FREEPDB1` وتحديث [ut_tenant_isolation.sql](../../oracle_db/tests/ut_tenant_isolation.sql) لمطابقة الجداول الأساسية فقط وإزالة `ROLLBACK` الصريح.
  - تحديث [docs/definer_rights_audit.md](../definer_rights_audit.md) و[docs/data_dictionary.md](../data_dictionary.md) لتطابق المخطط الحي في Oracle.
- **المرحلة 3:**
  - [pkg_auth.sql](../../oracle_db/plsql/pkg_auth.sql) و[repository.py](../../ai_service_fastapi/app/db/repository.py): إضافة `get_platform_audit_logs` وتوجيه قراءة `/api/v1/audit-logs` لمدير المنصة (`restaurant_id IS NULL`) مع منع أي وصول لبيانات المطاعم.
  - [oracle_client.py](../../ai_service_fastapi/app/db/oracle_client.py): التفريق الدقيق بين `ACCOUNT_SUSPENDED` و`MEMBERSHIP_INACTIVE` و`FORBIDDEN` عند `ORA-20403`، وتغليف استدعاء `switch_session_restaurant` بمحوّل الأخطاء.
  - [scripts/bootstrap_admin.py](../../scripts/bootstrap_admin.py): إصلاح اسم bind variable المحجوز `:uid` ← `:user_id` (`ORA-01745`).
  - إنشاء حزمة الاختبارات التكاملية الحية: [tests/integration/conftest.py](../../tests/integration/conftest.py) و[tests/integration/test_live_oracle_and_redis.py](../../tests/integration/test_live_oracle_and_redis.py) (تستخدم حسابات التشغيل `RIP_APP`, `RIP_JOBS`, `RIP_ADMIN` فقط وفق `TEN-11`).
  - تحديث [tests/security/test_auth_and_rbac.py](../../tests/security/test_auth_and_rbac.py) لفحص `_IncludedRouter` في `fastapi 0.168.4` حتى يعمل تدقيق `API-12` فعلياً على جميع الـ routes.
  - تحديث [tests/security/test_oracle_pool_lifecycle.py](../../tests/security/test_oracle_pool_lifecycle.py) لتغطية محوّل الأخطاء ومسار fallback لـ `/readyz`.
  - تحديث [docs/PROGRESS.md](../PROGRESS.md) ومطابقته مع [progress_10_stages.md](../../progress_10_stages.md).

---

## 2. أوامر التشغيل والاختبار الدقيقة

```powershell
# 1. إعداد بيئة Python المعزولة وتشغيل الفحوص الثابتة
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\mypy.exe ai_service_fastapi scripts
.\.venv\Scripts\python.exe scripts/ci_checks.py

# 2. هجرة Oracle والتحقق من التراجع وإعادة الترقية (بمتغيرات بيئة .env)
.\.venv\Scripts\python.exe scripts/db_migrate.py status
.\.venv\Scripts\python.exe scripts/db_migrate.py upgrade
.\.venv\Scripts\python.exe scripts/db_migrate.py rollback 007_stage3_auth_tables
.\.venv\Scripts\python.exe scripts/db_migrate.py rollback 002_stage2_views_context
.\.venv\Scripts\python.exe scripts/db_migrate.py rollback 001_stage2_tables
.\.venv\Scripts\python.exe scripts/db_migrate.py upgrade

# 3. إنشاء أول Platform Admin (Idempotent)
.\.venv\Scripts\python.exe scripts/bootstrap_admin.py

# 4. تشغيل جميع اختبارات الوحدة والأمان والتكامل الحي مع قياس التغطية
.\.venv\Scripts\pytest.exe tests/unit tests/security tests/integration -v --cov=ai_service_fastapi --cov-report=term-missing

# 5. التحقق من الصحة والمنافذ والموارد
docker ps --filter "name=rip-"
docker stats --no-stream
curl.exe -s http://localhost:8001/readyz
curl.exe -s -L -o NUL -w "ORDS_ROOT=%{http_code} ORDS_APEX=%{http_code}\n" http://localhost:8181/ords/ http://localhost:8181/ords/apex
```

---

## 3. نتائج الاختبارات والقياسات بالأرقام

| الفحص / الحزمة | النتيجة | التفاصيل |
|---|---|---|
| `ruff check .` | ✅ PASS (`exit 0`) | `All checks passed!` |
| `mypy ai_service_fastapi scripts` | ✅ PASS (`exit 0`) | `Success: no issues found in 29 source files` |
| `python scripts/ci_checks.py` | ✅ PASS (`exit 0`) | `COD-05`, `ARC-27`, `docs/openapi.json` sync مطابقة 100% |
| `pytest tests/unit tests/security tests/integration` | ✅ **33 / 33 passed** (`0 failed, 0 skipped`) | 12 وحدة + 14 أمان/Pool + 7 تكامل حي مع Oracle وRedis |
| `utPLSQL` (`RIP_OWNER.ut_tenant_isolation`) | ✅ **5 / 5 passed** (`0 failed, 0 errored, 0 disabled`) | الزمن: `0.99s` (`DB-08`, `TEN-03/04/07/09`) |
| `DBMS_SCHEDULER` (`RIP_INVENTORY_ALERTS_JOB`) | ✅ PASS | تفعيل عند الهبوط ← `0` تكرار ← `0` بعد التعبئة ← `0` عند الهبوط خلال 24س ← `1` بعد 25س |
| كائنات Oracle في `RIP_OWNER` | ✅ **0 INVALID** | `22` جدولاً (15 م2 + 7 م3)، `24` View (17 م2 + 7 م3)، `5` Packages، `1` Trigger، `1` Job، `52` Index، `9` سجلات `schema_versions` |
| صلاحيات `RIP_OWNER` الحساسة | ✅ PASS | `0` grants على الجداول الأساسية للتشغيل · `0` grants لـ `PUBLIC` · `RIP_ADMIN` محصور في القائمة البيضاء (11 منحة فقط) |
| `bootstrap_admin.py` | ✅ PASS | تشغيل أول أنشأ حساب الأدمن بـ `must_change_password=1` · تشغيل ثانٍ تخطّى بأمان (`skipped`) |
| `/healthz` و`/readyz` | ✅ **`200 OK`** | `{"status":"ready","checks":{"oracle":"ok","redis":"ok"}}` |
| ORDS / APEX (`:8181`) | ✅ **`200 OK`** (عبر `302` redirect) | `http://localhost:8181/ords/` و`http://localhost:8181/ords/apex` |

### قياس الموارد الفعلي (`INF-05` — جهاز بذاكرة `15.79 GiB`)

| الخدمة | `mem_limit` | خمول (RAM / CPU) | حمل خفيف (RAM / CPU) | PIDs |
|---|---|---|---|---|
| `rip-oracle` | `4g` | `2.032 GiB` (`50.80%`) / `4.05%` | `2.101 GiB` (`52.52%`) / `3.58%` | 96–98 |
| `rip-ords-apex` | `1536m` | `867.2 MiB` (`56.46%`) / `0.16%` | `879.7 MiB` (`57.27%`) / `0.39%` | 52 |
| `rip-fastapi` | `512m` | `58.21 MiB` (`11.37%`) / `0.25%` | `56.38 MiB` (`11.01%`) / `0.24%` | 2–4 |
| `rip-redis` | `256m` | `4.535 MiB` (`1.77%`) / `3.92%` | `5.242 MiB` (`2.05%`) / `0.72%` | 6–7 |
| **المجموع** | **`6.25 GiB` (`39.6%`)** | **`~2.94 GiB`** | **`~3.02 GiB` (`19.1%`)** | — |

> **الهامش الحر:** مجموع حدود `mem_limit` يبقي **`60.4%` (`9.54 GiB`)** من الذاكرة حراً (يتجاوز شرط `≥ 20%`).

---

## 4. جدول تغطية الكود لكل ملف حرج (`COD-07 ≥ 85%`)

| الملف الحرج | العبارات | غير المغطّاة | نسبة التغطية |
|---|---:|---:|---:|
| `ai_service_fastapi/app/config.py` | 67 | 2 | **97%** |
| `ai_service_fastapi/app/core/business_time.py` | 11 | 0 | **100%** |
| `ai_service_fastapi/app/core/errors.py` | 18 | 0 | **100%** |
| `ai_service_fastapi/app/core/ids.py` | 21 | 2 | **90%** |
| `ai_service_fastapi/app/core/logging.py` | 28 | 0 | **100%** |
| `ai_service_fastapi/app/core/money.py` | 13 | 0 | **100%** |
| `ai_service_fastapi/app/core/security.py` | 81 | 11 | **86%** |
| `ai_service_fastapi/app/db/oracle_client.py` | 111 | 12 | **89%** |
| `ai_service_fastapi/app/db/repository.py` | 246 | 4 | **98%** |
| `ai_service_fastapi/app/dependencies.py` | 67 | 3 | **96%** |
| `ai_service_fastapi/app/main.py` | 74 | 8 | **89%** |
| `ai_service_fastapi/app/routers/admin.py` | 30 | 0 | **100%** |
| `ai_service_fastapi/app/routers/auth.py` | 39 | 0 | **100%** |
| `ai_service_fastapi/app/routers/health.py` | 23 | 2 | **91%** |
| `ai_service_fastapi/app/routers/restaurant_security.py` | 46 | 1 | **98%** |
| `ai_service_fastapi/app/schemas/auth.py` | 108 | 0 | **100%** |
| `ai_service_fastapi/app/services/auth_service.py` | 116 | 5 | **96%** |
| `ai_service_fastapi/app/services/rate_limiter.py` | 82 | 9 | **89%** |
| **الإجمالي (`TOTAL`)** | **1181** | **59** | **95%** |

---

## 5. الانحرافات وأسبابها وحالة Git و`OPEN-02`
- **انحرافات مبرَّرة وموثّقة:**
  1. الاحتفاظ بوسم `redis:7-alpine` بدل `7.4-alpine` تجنباً لتنزيل صورة جديدة (`ARC-05`).
  2. استخدام المنفذ الخارجي `8181` لخدمة `ords` (`ORDS_PORT=8181`) لأن `8080` محجوز على Windows.
  3. استخدام `STANDARD_HASH(SYS_GUID(), 'SHA256')` داخل `pkg_ids.new_id()` لمنع تكرار المعرّفات على Oracle Linux (أثبتت بـ 1000 معرّف فريد).
  4. تثبيت `APEX 26.2.0` من النسخة المحلية وتعيين `plsql.gateway.mode=proxied`.
- **حالة Git:** يُقترح إنشاء الوسوم `phase-1-closed`, `phase-2-closed`, `phase-3-closed` مع إبقاء `.env` خارج Git (مدرج بالفعل في `.gitignore`).
- **حالة `OPEN-01`:** ✅ `RESOLVED` (`D-08` / [ADR-0004](../adr/0004-login-identifier-email-open-01.md)).
- **حالة `OPEN-02`:** 🟡 **تم القياس المحلي** وتحديث [ADR-0003](../adr/0003-resource-limits-and-measurement-plan.md) (يوصى لخادم الإنتاج بـ ≥ 4 vCPU / 12–16 GB RAM / ≥ 60 GB SSD)؛ يبقى اختيار مزوّد الاستضافة النهائي مفتوحاً قبل المرحلة 10.

---

## 6. القيود المعروفة
1. مسار ملفات APEX الثابتة (`/i/`) لم يُربط كـ volume داخل `rip-ords-apex` حالياً؛ سيتم ربطه عند بناء تطبيق APEX الفعلي في المرحلة 7.
2. أُضيفت `pytest-cov` و`ruff` و`mypy` داخل `.venv` المحلية فقط؛ لم يُضف أي حزمة تخص المراحل 4–10 (`PRO-01`).
3. التحذير الوحيد في `pytest`: `StarletteDeprecationWarning` من `fastapi.testclient` (توافق `httpx`).
4. بعد انتهاء الاختبارات التكاملية نُظّفت صفوف الاختبار الاصطناعية (`@rip.test`) من Oracle وبقي حساب الأدمن الأولي فقط (`USERS_CNT=1`, `RESTAURANTS_CNT=0`, `INVALID_OBJS=0`).

---

## 7. قائمة الفحص اليدوي الكاملة (10 خطوات)
1. **حالة الحاويات:** نفّذ `docker ps --filter "name=rip-"` وتأكد أن `rip-oracle`, `rip-ords-apex`, `rip-redis`, `rip-fastapi` جميعها `(healthy)`.
2. **فحص جاهزية FastAPI:** افتح `http://localhost:8001/readyz` وتأكد من ظهور HTTP `200 OK` والنص `{"status":"ready","checks":{"oracle":"ok","redis":"ok"}}`.
3. **فحص Swagger/OpenAPI:** افتح `http://localhost:8001/docs` وتحقق من ظهور مسارات `/api/v1/auth/*`, `/api/v1/admin/*`, `/api/v1/branches`, `/api/v1/memberships`, `/api/v1/integration-keys`, `/api/v1/audit-logs`, `/api/v1/integrations/auth-verify` دون أي مسار من المراحل 4–10.
4. **فحص ORDS وAPEX:** افتح `http://localhost:8181/ords/` و`http://localhost:8181/ords/apex` وتأكد من استجابتهما (`200 OK` بعد التحويل إلى صفحة دخول APEX).
5. **فحص الموارد:** نفّذ `docker stats --no-stream` وتأكد أن مجموع الذاكرة المستخدمة ~`3 GiB` وأن ≥ `20%` من ذاكرة الجهاز حرة.
6. **فحص الهجرات:** نفّذ `.\.venv\Scripts\python.exe scripts/db_migrate.py status` (مع متغيرات `ORACLE_DSN`, `ORACLE_OWNER_USER`, `ORACLE_OWNER_PASSWORD`) وتأكد أن الهجرات `001` إلى `009` جميعها `APPLIED`.
7. **فحص سلامة Oracle:** اتصل كـ `SYSDBA` على `FREEPDB1` وتأكد من `SELECT COUNT(*) FROM dba_objects WHERE owner='RIP_OWNER' AND status<>'VALID'` = `0`، و`APEX_RELEASE` = `26.2.0`، و`dba_host_aces` يحوي `api:8001` فقط لـ `RIP_APEX`.
8. **فحص عزل الأدمن في Oracle:** حاول الاتصال بـ `RIP_ADMIN` وتنفيذ `SELECT * FROM RIP_OWNER.v_sales_unified` وتأكد من رفضه بخطأ صلاحيات (`ORA-00942` / `ORA-01031`).
9. **فحص `utPLSQL`:** شغّل `EXEC UT3.ut.run('RIP_OWNER.ut_tenant_isolation');` وتأكد من `5 tests, 0 failed, 0 errored, 0 disabled`.
10. **فحص CI والجودة المحلي:** شغّل `ruff check .` و`mypy ai_service_fastapi scripts` و`python scripts/ci_checks.py` و`pytest tests/unit tests/security tests/integration -v` وتأكد من خروجها جميعاً بالكود `0` و`33 passed, 0 skipped`.

---

> **توقّف تام (`PRO-04`):** المراحل 1 و2 و3 مغلقة الآن ولم يُبنَ أي كود أو جدول أو endpoint يخص المراحل 4–10. بانتظار الإذن الصريح لبدء **المرحلة 4A**.