# دليل النشر الإنتاجي على خادم نظيف (`docs/deploy.md`)

1. **المتطلبات:** خادم Linux (Ubuntu 24.04) مع Docker وDocker Compose وCaddy (منافذ `80`/`443` فقط مفتوحة خارجياً؛ حجب `1521` و`6379` و`8001` و`8080` في جدار الحماية).
2. **تهيئة البيئة:**
   - انسخ `.env.example` إلى `.env` واضبط كلمات المرور القوية ومفاتيح JWT (`>= 32` بايت) و`RIP_RETENTION_DRY_RUN=false` بعد المراجعة.
   - شغّل `make release` للتأكد من مرور كل الاختبارات وفحوصات الجودة.
3. **تشغيل الحاويات والهجرة:**
   - `docker compose -f infra/docker-compose.yml up -d`
   - نفّذ `oracle_db/schema/00_schemas_and_roles.sql` بصلاحية `SYSDBA`، ثم `python scripts/db_migrate.py upgrade`، ثم `python scripts/bootstrap_admin.py` (وإعداد `TOTP` عند أول دخول).
4. **مراقبة السعة (`ARC-06`):**
   - ضبط تنبيهات القرص وOracle Free عند **70% تحذير** و**85% حرج** (راجع `OPEN-02`).
