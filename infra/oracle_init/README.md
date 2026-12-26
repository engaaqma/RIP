# تهيئة Oracle Free وORDS وAPEX والتحقق من الميزات (المرحلة 1)

## 1. المتطلبات المسبقة (`ARC-05` / `OPEN-02`)
- سحب الصور محلياً قبل العمل دون إنترنت:
  - `container-registry.oracle.com/database/free:latest`
  - `container-registry.oracle.com/database/ords:latest`
  - `redis:7.4-alpine`
- على Windows مع WSL2 يُنصح بوضع قرص Docker الافتراضي على قرص بمساحة حرة ≥ 30 GB (مثل `D:`).

## 2. خطوات التحقق المطلوبة بعد تشغيل `docker compose up -d`
1. التأكد من جاهزية `FREEPDB1`:
   ```bash
   docker exec -it rip-oracle sqlplus sys/$ORACLE_SYS_PASSWORD@FREEPDB1 as sysdba
   ```
2. تثبيت/ترقية APEX داخل `FREEPDB1` وربط ORDS، ثم التحقق من:
   - دعم اللغة العربية والاتجاه `RTL` في Universal Theme.
   - دعم الوضع الليلي (Dark Mode / Theme Style) في النسخة المثبتة (`APX-09`).
   - تنفيذ [00_apex_ords_acl_check.sql](file:///d:/Personal%20Projects/RIP/infra/oracle_init/00_apex_ords_acl_check.sql) لضبط `DBMS_NETWORK_ACL_ADMIN` نحو مضيف FastAPI الداخلي (`api:8001`) فقط (`DB-13`).
3. قياس استهلاك الموارد الفعلي (`INF-05` و`OPEN-02`):
   ```bash
   docker stats --no-stream
   ```
   وتحديث قيم `mem_limit` في `infra/docker-compose.yml` وتوثيق النتيجة في `docs/resource_measurement_report.md`.
