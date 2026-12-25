# مصفوفة الصلاحيات (`Section 5.2` + `DB-08`)

## 1. مصفوفة أدوار المستخدمين (FastAPI RBAC)

| المورد | `platform_admin` | `owner` | `manager` | `viewer` | مفتاح تكامل (`api_key`) |
|---|---|---|---|---|---|
| `restaurants / plans / subscriptions / receipts` | CRUD | قراءة (الخاص) | — | — | — |
| `users / memberships / branches` | إنشاء المالك + تعليق | إدارة فريقه وفروعه | قراءة | — | — |
| رفع الملفات ومطابقة الأعمدة | **ممنوع** | ✔ | ✔ | — | — |
| إدخال المخزون/التكلفة/المصروفات/فواتير المشتريات | **ممنوع** | ✔ | ✔ | — | حسب النطاق (`scopes`) |
| المبيعات / المخزون / المصروفات / التحليلات | **ممنوع** | ✔ | ✔ | قراءة | — |
| التوقعات والعروض (عرض) | **ممنوع** | ✔ | ✔ | قراءة | — |
| قبول/رفض العرض والتغذية الراجعة | **ممنوع** | ✔ | ✔ | — | — |
| الهامش الأدنى وإعدادات المطعم | **ممنوع** | ✔ | — | — | — |
| تشغيل الخوارزميات على بيانات المطعم | **ممنوع** | ✔ | ✔ | — | — |
| إدارة مفاتيح التكامل | **ممنوع** | ✔ | — | — | — |
| `audit_logs` | أحداث المنصة فقط | سجلات مطعمه | — | — | — |

## 2. القائمة البيضاء لصلاحيات Oracle Schema (`DB-08`)

| الحساب | الكائنات المسموحة فقط | الممنوعات الصريحة |
|---|---|---|
| `RIP_OWNER` | مالك الجداول والـ Views والـ Packages والهجرة | لا يُستخدم وقت تشغيل التطبيق |
| `RIP_APP` | `DML (SELECT/INSERT/UPDATE)` على `v_*` المؤمَّنة، و`EXECUTE` على `pkg_ctx`, `pkg_ids`, `pkg_auth`؛ وتشمل `4A.1`: `v_uploaded_files`, `v_ingestion_jobs`, `v_data_quality_issues` | لا `GRANT` على الجداول الأساسية، لا `DELETE` فيزيائي، لا DDL |
| `RIP_APEX` | نفس `RIP_APP` للمراحل 2–3 لتطبيق المطعم في APEX *(بلا وصول مباشر لجداول/Views المرحلة `4A.1`)* | نفس قيود `RIP_APP` |
| `RIP_ADMIN` | `v_admin_restaurants`, `v_admin_exchange_rates`, `v_admin_users`, `v_admin_audit_logs`, `pkg_ids`, `pkg_platform` | **ممنوع نهائياً** أي وصول لـ `sales_unified`, `inventory`, `expenses`, `purchase_invoices`, `uploaded_files`, `ingestion_jobs`, `data_quality_issues`, أو أي `v_*` تجارية/ETL |
| `RIP_JOBS` | `v_*` المؤمَّنة (بما فيها `4A.1`: `v_uploaded_files`, `v_ingestion_jobs`, `v_data_quality_issues`)، `pkg_ctx`, `pkg_ids`, `pkg_platform`, `pkg_inventory_alerts` | لا يُستخدم لطلبات المستخدمين |
