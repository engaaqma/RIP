# Definer Rights Audit (`DB-06`)

كل Package في Oracle يُعرَّف بـ `AUTHID` صريح (`COD-04`)، وتُوثَّق حزم `AUTHID DEFINER` هنا مع المعاملات ومن يملك صلاحية `EXECUTE`.

| Package | `AUTHID` | الغرض | المعاملات الحرجة | التحقق الداخلي من المستأجر/الهوية | من يملك `EXECUTE` |
|---|---|---|---|---|---|
| `RIP_OWNER.pkg_ids` | `DEFINER` | توليد معرّفات UUID v7 بصيغة `RAW(16)` متوافقة مع Python (`ARC-23`) | لا يوجد | دالة نقية لا تقرأ جداول | `RIP_APP`, `RIP_APEX`, `RIP_ADMIN`, `RIP_JOBS` |
| `RIP_OWNER.pkg_ctx` | `DEFINER` | ضبط ومسح سياق التطبيق `RIP_CTX` (`TEN-01..03`) | `set_tenant(p_session_id RAW)` · `set_job_tenant(p_restaurant_id RAW)` | `set_tenant` يستنتج المستخدم والمطعم والدور من جدول `sessions` دون قبول `restaurant_id` من الوسيط؛ و`set_job_tenant` يتحقق أن `SESSION_USER IN ('RIP_JOBS','RIP_OWNER')` وأن المطعم نشط | `RIP_APP`, `RIP_APEX`, `RIP_JOBS` (`clear_tenant`/`set_tenant` للاستخدام التطبيقي، و`set_job_tenant` لـ `RIP_JOBS` فقط) |
| `RIP_OWNER.pkg_platform` | `DEFINER` | إرجاع معرّفات المطاعم النشطة وإجمالي عدد المطاعم النشطة/المعلّقة (`COM-22`) | لا يقبل `restaurant_id` من المستخدم | يتحقق أن `SESSION_USER IN ('RIP_ADMIN','RIP_JOBS','RIP_OWNER')` ولا يقرأ أي جداول مبيعات/مخزون/مصروفات | `RIP_ADMIN`, `RIP_JOBS` |
| `RIP_OWNER.pkg_inventory_alerts` | `DEFINER` | فحص هبوط المخزون دون حد إعادة الطلب وتحديث حالة التنبيه مع مهلة 24 ساعة (`DB-12`, `UX-06`) | `scan_tenant_alerts(p_restaurant_id RAW)` | يتحقق أن `SESSION_USER IN ('RIP_JOBS','RIP_OWNER')` ويضبط السياق عبر `pkg_ctx.set_job_tenant` قبل تحديث `v_inventory` ويمسحه في `EXCEPTION` | `RIP_JOBS` فقط |
| `RIP_OWNER.pkg_auth` | `DEFINER` | استعلام المصادقة، إدارة الجلسات وتدوير Refresh Token، إنشاء/تعليق المطاعم والمستخدمين، التحقق من مفاتيح التكامل، وإدراج/قراءة سجلات التدقيق للمنصة (`AUT-01..15`, `TEN-02`, `DB-05`) | `p_email`, `p_session_id`, `p_refresh_hash`, `p_key_hash`, `p_restaurant_id` (للإجراءات الإدارية وسجلات التدقيق) | يتحقق داخلياً عبر `assert_app_caller` (`SESSION_USER IN ('RIP_APP','RIP_OWNER')`)، و`get_platform_audit_logs` تتحقق من `RIP_CTX.ROLE = 'platform_admin'` ولا تكشف `password_hash` إلا لعملية التحقق داخل FastAPI | `RIP_APP` فقط |

> **سياسة المنع (`DB-07`):** تُنفَّذ `REVOKE EXECUTE ... FROM PUBLIC` على كل الحزم المذكورة أعلاه، وتُختبر آلياً عبر `ut_tenant_isolation` واختبارات الكتالوج الحي في Oracle (`DB-08`).
