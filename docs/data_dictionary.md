# قاموس البيانات (`Data Dictionary`) — المراحل 2 و3

**المرجع:** `PROJECT_RULES.md` (`ARC-20..25`, `DB-09`, `DB-11`)

## قواعد عامة على جميع الجداول
- **المعرّفات (`ARC-23`):** `RAW(16)` بصيغة UUID v7.
- **المبالغ المالية (`ARC-20`):** `NUMBER(14,2)` فقط (ممنوع `FLOAT`).
- **الأزمنة (`ARC-21`):** `TIMESTAMP WITH TIME ZONE` (UTC).
- **الحذف (`ARC-25`):** حذف ناعم عبر `deleted_at`؛ لا حذف فيزيائي إلا في سياسة الاحتفاظ (`Retention` في المرحلة 10).
- **التدقيق الزمني (`ARC-24`):** `created_at` و`updated_at` إلزاميان في كل جدول.

## المرحلة 2 — الجداول الأساسية (14 جدولاً + `schema_versions`)

| الجدول | النطاق | الوصف | الأعمدة الحرجة |
|---|---|---|---|
| `schema_versions` | نظام الهجرة | تتبّع إصدارات السكربتات المطبقة وبصمتها | `version`, `checksum`, `applied_at` |
| `restaurants` | منصة / مستأجر | بيانات المطعم وإعدادات التوقيت والعملة وحالة التعليق | `timezone`, `business_day_cutoff_hour`, `base_currency`, `status`, `suspended_at`, `min_margin_pct` |
| `column_mappings` | مستأجر (`v_column_mappings`) | قوالب ربط الأعمدة المحفوظة لكل مطعم وبصمة الترويسة | `restaurant_id`, `dataset_type`, `header_fingerprint`, `mapping_json` (JSON) |
| `products` | مستأجر (`v_products`) | المنتجات الموحدة للمطعم | `restaurant_id`, `canonical_name`, `normalized_name`, `min_margin_pct` |
| `product_aliases` | مستأجر (`v_product_aliases`) | المرادفات المدمجة لأسماء المنتجات | `restaurant_id`, `product_id`, `alias_name`, `normalized_alias` |
| `sales_unified` | مستأجر (`v_sales_unified`) | المبيعات الموحّدة مع العملة الأصلية والمكافئ الأساسي و`extra_data` | `business_date`, `sold_at`, `unit_price`, `total_sales`, `cost`, `base_*`, `deterministic_hash`, `extra_data` (JSON) |
| `inventory` | مستأجر (`v_inventory`) | أرصدة المخزون وحد إعادة الطلب وحالة التنبيه | `current_qty`, `reorder_threshold`, `last_cost`, `last_alerted_at`, `alert_active` |
| `expenses` | مستأجر (`v_expenses`) | المصروفات التشغيلية عبر القنوات الثلاث | `expense_date`, `amount`, `original_currency`, `exchange_rate`, `base_amount`, `source_channel` |
| `employees` | مستأجر (`v_employees`) | الحد الأدنى لبيانات الموظفين (`SEC-06`) | `display_name`, `role_label`, `is_active` |
| `ai_offers` | مستأجر (`v_ai_offers`) | العروض المقترحة ودورة حياتها وأرقام الدليل | `offer_type`, `dedup_key`, `rationale_json`, `confidence_score`, `min_impact`, `max_impact`, `status` |
| `product_costs` | مستأجر (`v_product_costs`) | السجل التاريخي لتكلفة كل صنف (`ETL-24`) | `product_id`, `unit_cost`, `effective_date`, `source_channel` |
| `purchase_invoices` | مستأجر (`v_purchase_invoices`) | رؤوس فواتير المشتريات | `invoice_number`, `invoice_date`, `total_amount`, `base_total_amount`, `status`, `posted_at` |
| `purchase_invoice_items` | مستأجر (`v_purchase_invoice_items`) | بنود فواتير المشتريات | `purchase_invoice_id`, `product_id`, `quantity`, `unit_cost`, `line_total` |
| `inventory_movements` | مستأجر (`v_inventory_movements`) | حركات المخزون ومصدرها (`ETL-23`) | `inventory_id`, `movement_type`, `qty_delta`, `balance_after`, `source_channel`, `reference_id` |
| `exchange_rates` | عام / مستأجر (`v_exchange_rates`) | أسعار الصرف اليدوية العامة أو الخاصة بمطعم (`ARC-22`) | `restaurant_id` (NULL للعام), `from_currency`, `to_currency`, `rate`, `effective_date` |

## المرحلة 3 — جداول الهوية والأمان (7 جداول)

| الجدول | النطاق | الوصف | الأعمدة الحرجة |
|---|---|---|---|
| `users` | هوية (`v_admin_users` / عبر `pkg_auth`) | حسابات المستخدمين (`email` معرّف الدخول `D-08`) | `email`, `password_hash` (Argon2id), `is_platform_admin`, `is_active`, `must_change_password`, `failed_login_attempts`, `locked_until` |
| `branches` | مستأجر (`v_branches`) | فروع المطعم | `restaurant_id`, `name_ar`, `name_en`, `is_active` |
| `restaurant_memberships` | مستأجر + مستخدم (`v_restaurant_memberships`) | ربط المستخدم بالمطعم والدور | `restaurant_id`, `user_id`, `role` (`owner/manager/viewer`), `is_active` |
| `sessions` | هوية (عبر `pkg_auth` / `pkg_ctx` فقط) | جلسات المستخدمين وتدوير Refresh Token وكشف السرقة (`AUT-04/05`) | `id` (`sid`), `user_id`, `active_restaurant_id`, `refresh_token_hash`, `token_family_id`, `revoked_at`, `revoke_reason` |
| `audit_logs` | تدقيق إدراج فقط (`v_audit_logs` / `v_admin_audit_logs`، `DB-05`, `SEC-03`) | سجل الأحداث الأمنية والتشغيلية (بلا تعديل أو حذف، محمي بـ `trg_audit_logs_immutable`) | `restaurant_id`, `actor_user_id`, `event_type`, `target_type`, `target_id`, `metadata_json`, `request_id` |
| `notifications` | مستأجر (`v_notifications`) | الإشعارات داخل التطبيق (`ARC-07`, `UX-06`) | `restaurant_id`, `user_id`, `category`, `title_ar`, `body_ar`, `read_at` |
| `integration_clients` | مستأجر (`v_integration_clients`) | مفاتيح التكامل الخارجية (`AUT-15`) | `restaurant_id`, `name`, `key_prefix`, `key_hash`, `scopes_json`, `revoked_at` |

## المرحلة 4A.1 — جداول بيانات الرفع وجودة البيانات (3 جداول — بلا صفوف خام `DB-14`)

| الجدول | النطاق | الوصف | الأعمدة الحرجة |
|---|---|---|---|
| `uploaded_files` | مستأجر (`v_uploaded_files`) | بيانات الملفات المرفوعة دون تخزين المحتوى الخام (`DB-14`, `ETL-10/14`) | `restaurant_id`, `dataset_type`, `file_ext` (`xlsx`/`csv`), `sha256_hash` (فريد لكل مطعم غير محذوف), `storage_key`, `header_fingerprint`, `expires_at` (+30 يوماً), `purged_at` |
| `ingestion_jobs` | مستأجر (`v_ingestion_jobs`) | تتبّع مهام المعالجة وآلة الحالات ومؤشرات التوقف والاستئناف و`Feature Gating` (`ETL-15/16`) | `restaurant_id`, `uploaded_file_id`, `column_mapping_id`, `status` (`uploaded/parsing/awaiting_mapping/validating/loading/completed/failed/cancelled`), `last_checkpoint_row`, `chunk_size`, `cancel_requested`, `detected_headers_json`, `feature_gating_json` |
| `data_quality_issues` | مستأجر (`v_data_quality_issues`) | أخطاء وملاحظات جودة البيانات ومرجع إعادة معالجة صفوف `MISSING_FX_RATE` (`ETL-09/11`) | `restaurant_id`, `ingestion_job_id`, `row_number`, `issue_code`, `severity`, `message_ar`, `message_en`, `resolution_status`, `missing_currency`, `effective_date`, `reprocess_ref` |
