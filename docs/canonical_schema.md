# الهيكل القياسي للبيانات (`Canonical Schema` — المرحلة 4)

**المرجع:** `docs/PROJECT_RULES.md` (القسم 7.1، `DB-09`, `ETL-13`, `ETL-16`, `ETL-20..24`)

## 1. مجموعة المبيعات (`sales`)
- **الحقول الإلزامية:** `date`، `item_name`، `quantity`، وأحد `unit_price` أو `total_sales` (يُشتق الآخر تلقائياً بدقة `Decimal`).
- **الحقول الاختيارية:** `cost`, `category`, `stock_qty`, `order_time`, `branch`, `staff_name`, `order_ref`, `currency`.
- **الحقول غير القياسية (`extra_data`):** تُحفظ كـ JSON في `sales_unified.extra_data` بحد افتراضي `2048` بايت للصف، مع حذف تلقائي لأي مفاتيح أو قيم تشبه أرقام البطاقات/الهويات (`DB-09`).

## 2. بوابة الميزات التدرّجية (`Graceful Feature Gating — ETL-16`)
| العمود الغائب | الأثر | رمز الحالة |
|---|---|---|
| `cost` | تُعرض الإيرادات بدل صافي الربح وتُعطَّل نسب الخصم في العروض | `FEATURE_UNAVAILABLE` |
| `order_time` | تُوجَّه عروض الركود لأيام الهدوء بدل الساعات | `FEATURE_UNAVAILABLE` |
| `stock_qty` | تُعطَّل عروض تصريف المخزون | `FEATURE_UNAVAILABLE` |

## 3. مجموعات القنوات الإضافية (`4B`)
- **المخزون (`inventory`):** `item_name`, `current_qty` *(إلزامي)* · `unit`, `reorder_threshold`, `last_cost` *(اختياري)*.
- **المصروفات (`expenses`):** `expense_date`, `category`, `amount` *(إلزامي)* · `description`, `currency`, `external_id` *(اختياري)*.
- **المشتريات (`purchases`):** `invoice_number`, `invoice_date`, `item_name`, `quantity`, `unit_cost` *(إلزامي)* · `supplier_name`, `currency`, `external_id` *(اختياري)*.
