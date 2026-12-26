# دليل إزالة بوابة Laravel المؤقتة (`API-10`)

بوابة `backend_laravel/` هي طبقة تمرير HTTP مؤقتة (`:8000` → `:8001`) صُمِّمت لتسهيل المناقشة الأكاديمية دون أي منطق أعمال أو جداول أو حالة مصادقة (`API-09`, `AUT-01`).

## خطوات الفصل النهائي
1. **حذف مجلد البوابة بالكامل:**
   ```bash
   rm -rf backend_laravel/
   ```
2. **تحديث `BASE_URL` في الموضعين المعتمدين فقط (`ARC-27`):**
   - [`oracle_db/apex/api_endpoint_config.sql`](../../oracle_db/apex/api_endpoint_config.sql): التأكد من أن `BASE_URL` يشير إلى `http://api:8001` (أو عنوان FastAPI الإنتاجي).
   - [`mobile_flutter/lib/core/api_config.dart`](../../mobile_flutter/lib/core/api_config.dart): التأكد من أن `BASE_URL` يشير مباشرة إلى منفذ FastAPI (`:8001` أو نطاق HTTPS عبر `Caddy` في المرحلة 10).
3. **التحقق الآلي:**
   - تشغيل اختبار `test_automated_laravel_removal_api_10` في `tests/unit/test_stage9_gateway_and_hardening.py`، ثم تشغيل `python scripts/ci_checks.py` و`pytest tests/unit tests/security -q`.
