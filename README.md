# Restaurant Intelligence Platform (RIP)

منصة ذكاء أعمال وتحليل إدارية وتجارية لأصحاب المطاعم ومديريها مبنية بأدوات مجانية ومفتوحة المصدر (`Oracle Database Free` + `Oracle APEX` + `FastAPI` + `Redis` + `Flutter`).

> **حالة المشروع الحالية:** تم إعداد ملفات المراحل 1 و2 و3، وبانتظار تثبيت بيئة Docker (`Oracle Free` + `ORDS/APEX` + `Redis`) لتنفيذ اختبارات التكامل والعزل على بيئة نظيفة وفق `PRO-07`.

---

## 1. هيكل المستودع (`PROJECT_RULES.md` §1.5)
- `oracle_db/`: سكربتات الجداول، الـ Views المؤمّنة، الفهارس، حزم PL/SQL، وملفات APEX.
- `ai_service_fastapi/`: محرك FastAPI، عميل Oracle، المصادقة، الأمان، والاختبارات.
- `infra/`: ملفات `docker-compose.yml`، `Dockerfile.api`، وتهيئة بيئة Oracle/ORDS/APEX.
- `scripts/`: مشغّل الهجرة `db_migrate.py`، وسكربت Bootstrap لأول Platform Admin.
- `sample_data/`: ملفات المبيعات العربية والإنجليزية والقالب القياسي.
- `docs/`: الدستور [PROJECT_RULES.md](file:///d:/Personal%20Projects/RIP/docs/PROJECT_RULES.md)، المتابعة [PROGRESS.md](file:///d:/Personal%20Projects/RIP/docs/PROGRESS.md)، المعمارية، المتطلبات، وملفات ADR.
- `tests/`: اختبارات الوحدة والأمان والعزل والكتالوج.

## 2. المتطلبات المسبقة للتشغيل المحلي (`ARC-05`)
- **Docker** و**Docker Compose v2** (على Windows: WSL2 مع توجيه القرص الافتراضي إلى قرص بمساحة حرة ≥ 30 GB).
- **Python 3.12+** (تم الاختبار محلياً على Python 3.14).
- لاحقاً في المرحلة 8: Flutter SDK، وفي المرحلة 9: PHP/Composer.

## 3. من الصفر إلى التشغيل (`INF-02`)

### أ) تجهيز ملف البيئة
```bash
cp .env.example .env
# عدّل كلمات المرور ومفاتيح JWT_SECRET_V1 (>= 32 بايت) في .env
```

### ب) تشغيل البنية التحتية بالترتيب الموثّق
```bash
docker compose -f infra/docker-compose.yml up -d
```
> **ملاحظة حول Oracle APEX / ORDS:** راجع [infra/oracle_init/README.md](file:///d:/Personal%20Projects/RIP/infra/oracle_init/README.md) لتفاصيل تفعيل `FREEPDB1`، وتثبيت `ORDS`/`APEX`، وضبط `Network ACL` والتحقق من دعم `RTL / Dark Mode`.

### ج) ترحيل قاعدة البيانات وإنشاء أول مدير منصة
```bash
python scripts/db_migrate.py upgrade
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
pytest tests/unit tests/security -v
```
*(اختبارات Oracle وRedis التكاملية تُشغَّل عبر `pytest tests/integration -v` بعد تشغيل حاويات Docker).*

## 4. الوثائق المرجعية
- [الدستور النهائي PROJECT_RULES.md](file:///d:/Personal%20Projects/RIP/docs/PROJECT_RULES.md)
- [لوحة متابعة المراحل PROGRESS.md](file:///d:/Personal%20Projects/RIP/docs/PROGRESS.md)
- [المعمارية architecture.md](file:///d:/Personal%20Projects/RIP/docs/architecture.md)
- [المتطلبات REQUIREMENTS.md](file:///d:/Personal%20Projects/RIP/docs/REQUIREMENTS.md)
