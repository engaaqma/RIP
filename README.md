# Restaurant Intelligence Platform (RIP)

منصة ذكاء أعمال وتحليل إدارية وتجارية لأصحاب المطاعم ومديريها مبنية بأدوات مجانية ومفتوحة المصدر (`Oracle Database Free` + `Oracle APEX` + `FastAPI` + `Redis` + `Flutter`).

> **حالة المشروع الحالية:** تم تشغيل حاويات البنية التحتية (`Oracle Free FREEPDB1` + `ORDS` + `Redis 7` + `FastAPI`) وتُوثَّق نتائج التحقق والاختبارات الحية للمراحل 1–3 في [docs/PROGRESS.md](docs/PROGRESS.md) وفق `PRO-07`.

---

## 1. هيكل المستودع (`PROJECT_RULES.md` §1.5)
- `oracle_db/`: سكربتات الجداول، الـ Views المؤمّنة، الفهارس، حزم PL/SQL، وملفات APEX.
- `ai_service_fastapi/`: محرك FastAPI، عميل Oracle، المصادقة، الأمان، والاختبارات.
- `infra/`: ملفات `docker-compose.yml`، `Dockerfile.api`، وتهيئة بيئة Oracle/ORDS/APEX.
- `scripts/`: مشغّل الهجرة `db_migrate.py`، وفحوص CI، وتصدير OpenAPI، وسكربت Bootstrap لأول Platform Admin.
- `sample_data/`: ملفات المبيعات العربية والإنجليزية والقالب القياسي.
- `docs/`: الدستور [PROJECT_RULES.md](docs/PROJECT_RULES.md)، المتابعة [PROGRESS.md](docs/PROGRESS.md)، المعمارية، المتطلبات، وملفات ADR.
- `tests/`: اختبارات الوحدة والأمان والعزل والتكامل الحي والكتالوج.

## 2. المتطلبات المسبقة للتشغيل المحلي (`ARC-05`)
- **Docker** و**Docker Compose v2** (على Windows: WSL2 مع توجيه القرص الافتراضي إلى قرص بمساحة حرة ≥ 30 GB).
- **Python 3.12+** (محلياً على Windows مع `.venv` معزولة).
- لاحقاً في المرحلة 8: Flutter SDK، وفي المرحلة 9: PHP/Composer.

## 3. من الصفر إلى التشغيل (`INF-02`)

### أ) تجهيز ملف البيئة
```bash
cp .env.example .env
# عدّل كلمات المرور ومفاتيح JWT_SECRET_V1 (>= 32 بايت) في .env
# تأكد من ضبط ORDS_PORT=8181 على Windows لأن المنفذ 8080 قد يكون محجوزاً
```

### ب) تشغيل البنية التحتية بالترتيب الموثّق
```bash
docker compose -f infra/docker-compose.yml up -d
```
**إعدادات Docker Compose المعتمدة محلياً:**
- **`oracle` (`rip-oracle`):** صورة `container-registry.oracle.com/database/free:latest`، منفذ `1521` (`FREEPDB1`)، `healthcheck`: `["CMD", "/opt/oracle/checkDBStatus.sh"]`، حد ذاكرة `4g`.
- **`ords` (`rip-ords-apex`):** صورة `container-registry.oracle.com/database/ords:latest`، منفذ `${ORDS_PORT:-8181}:8080` (الرابط المحلي `http://localhost:8181/ords/`)، `CONN_STRING: "oracle:1521/FREEPDB1"`، `ORACLE_USER_PWD: ${ORACLE_SYS_PASSWORD}` بجانب `ORACLE_PWD`، حد ذاكرة `1536m`.
- **`redis` (`rip-redis`):** صورة `redis:7-alpine`، منفذ `127.0.0.1:6379`، حد ذاكرة `256m` (`maxmemory 192mb` مع `noeviction`).
- **`api` (`rip-fastapi`):** منفذ `${API_PORT:-8001}:8001` (`/healthz` و`/readyz`)، حد ذاكرة `512m`.

> **ملاحظة حول Oracle APEX / ORDS:** راجع [infra/oracle_init/README.md](infra/oracle_init/README.md) لتفاصيل تفعيل `FREEPDB1`، وتثبيت `ORDS`/`APEX`، وضبط `Network ACL` والتحقق من دعم `RTL / Dark Mode`.

### ج) إنشاء الحسابات وترحيل قاعدة البيانات وإنشاء أول مدير منصة
```bash
# 1. تشغيل oracle_db/schema/00_schemas_and_roles.sql كـ SYSDBA على FREEPDB1 بكلمات مرور .env
# 2. ترحيل المخطط وحزم PL/SQL:
python scripts/db_migrate.py status
python scripts/db_migrate.py upgrade
# 3. إنشاء أول Platform Admin من متغيرات البيئة (مرة واحدة):
python scripts/bootstrap_admin.py
```

### د) تشغيل خادم FastAPI محلياً للتطوير والاختبار
```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
pip install -r ai_service_fastapi/requirements.txt
uvicorn ai_service_fastapi.app.main:app --host 0.0.0.0 --port 8001 --reload
```

### هـ) تشغيل الاختبارات وأدوات الفحص
```bash
ruff check .
mypy ai_service_fastapi scripts
python scripts/ci_checks.py
pytest tests/unit tests/security -v
pytest tests/integration -v
```
*(اختبارات Oracle وRedis التكاملية تُشغَّل ضد الحاويات الجارية بحسابات التشغيل `RIP_APP`/`RIP_JOBS`/`RIP_ADMIN` فقط وفق `TEN-11`).*

## 4. الوثائق المرجعية
- [الدستور النهائي PROJECT_RULES.md](docs/PROJECT_RULES.md)
- [لوحة متابعة المراحل PROGRESS.md](docs/PROGRESS.md)
- [المعمارية architecture.md](docs/architecture.md)
- [المتطلبات REQUIREMENTS.md](docs/REQUIREMENTS.md)
