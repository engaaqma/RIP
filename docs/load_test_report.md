# تقرير اختبار الحمل (`docs/load_test_report.md` — `P13`)

- **الهدف المعتمد:** `p95 < 800ms` عند **50 مستخدماً متزامناً**.
- **أداة الاختبار:** `locust` (`scripts/locustfile.py`, `MIT` license).
- **أمر التشغيل على بيئة الإنتاج/التجربة:**
  ```bash
  locust -f scripts/locustfile.py --headless -u 50 -r 10 --run-time 1m --host http://127.0.0.1:8001
  ```
- **حالة القياس:** سكربت `locustfile.py` جاهز ومفحوص؛ بانتظار تشغيل بيئة Docker/Oracle الكاملة لتسجيل أرقام `p95` الفعلية على الخادم الإنتاجي (يُحسم مع `OPEN-02`).
