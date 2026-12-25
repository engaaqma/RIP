-- =============================================================================
-- Stage 2: Application Context & Secured Views with WITH CHECK OPTION
-- Rules: DB-03, DB-07, DB-08, TEN-01, TEN-04, TEN-07, TEN-12, ARC-25
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

-- 1. Application Context bound exclusively to RIP_OWNER.pkg_ctx (TEN-01)
CREATE OR REPLACE CONTEXT RIP_CTX USING RIP_OWNER.pkg_ctx;

-- 2. Strictly tenant-scoped Secured Views (WITH CHECK OPTION, soft-delete filter)
CREATE OR REPLACE VIEW RIP_OWNER.v_column_mappings AS
SELECT id, restaurant_id, dataset_type, profile_name, header_fingerprint,
       mapping_json, is_default, created_at, updated_at, deleted_at
FROM RIP_OWNER.column_mappings
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_products AS
SELECT id, restaurant_id, canonical_name, normalized_name, category,
       min_margin_pct, is_active, created_at, updated_at, deleted_at
FROM RIP_OWNER.products
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_product_aliases AS
SELECT id, restaurant_id, product_id, alias_name, normalized_alias,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.product_aliases
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_sales_unified AS
SELECT id, restaurant_id, product_id, branch_name, order_ref, deterministic_hash,
       business_date, sold_at, item_name, category, quantity, unit_price, total_sales,
       cost, original_currency, exchange_rate, base_unit_price, base_total_sales,
       base_cost, staff_name, source_channel, extra_data,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.sales_unified
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_inventory AS
SELECT id, restaurant_id, product_id, item_name, unit, current_qty,
       reorder_threshold, last_cost, last_alerted_at, alert_active,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.inventory
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_expenses AS
SELECT id, restaurant_id, expense_date, category, description, amount,
       original_currency, exchange_rate, base_amount, source_channel, external_id,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.expenses
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_employees AS
SELECT id, restaurant_id, display_name, role_label, is_active,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.employees
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_ai_offers AS
SELECT id, restaurant_id, offer_type, dedup_key, title_ar, title_en,
       rationale_json, confidence_score, min_impact, max_impact,
       proposed_discount_pct, status, valid_from, valid_until, rule_version,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.ai_offers
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_product_costs AS
SELECT id, restaurant_id, product_id, unit_cost, effective_date, source_channel,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.product_costs
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_purchase_invoices AS
SELECT id, restaurant_id, invoice_number, supplier_name, invoice_date,
       total_amount, original_currency, exchange_rate, base_total_amount,
       status, posted_at, external_id, created_at, updated_at, deleted_at
FROM RIP_OWNER.purchase_invoices
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_purchase_invoice_items AS
SELECT id, restaurant_id, purchase_invoice_id, product_id, item_name,
       quantity, unit_cost, line_total, created_at, updated_at, deleted_at
FROM RIP_OWNER.purchase_invoice_items
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_inventory_movements AS
SELECT id, restaurant_id, inventory_id, product_id, movement_type,
       qty_delta, balance_after, unit_cost, source_channel, reference_id,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.inventory_movements
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

-- 3. Exchange rates: read includes global + tenant override; write is strictly tenant-scoped
CREATE OR REPLACE VIEW RIP_OWNER.v_exchange_rates AS
SELECT id, restaurant_id, from_currency, to_currency, rate, effective_date,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.exchange_rates
WHERE SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID') IS NOT NULL
  AND (restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID')) OR restaurant_id IS NULL)
  AND deleted_at IS NULL;

CREATE OR REPLACE VIEW RIP_OWNER.v_tenant_exchange_rates AS
SELECT id, restaurant_id, from_currency, to_currency, rate, effective_date,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.exchange_rates
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_admin_exchange_rates AS
SELECT id, restaurant_id, from_currency, to_currency, rate, effective_date,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.exchange_rates
WHERE restaurant_id IS NULL
  AND deleted_at IS NULL
WITH CHECK OPTION;

-- 4. Restaurant views: tenant self-view vs restricted platform admin view (TEN-12)
CREATE OR REPLACE VIEW RIP_OWNER.v_restaurants_self AS
SELECT id, name_ar, name_en, timezone, business_day_cutoff_hour, base_currency,
       status, min_margin_pct, max_daily_notifications, created_at, updated_at
FROM RIP_OWNER.restaurants
WHERE id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_admin_restaurants AS
SELECT id, name_ar, name_en, timezone, business_day_cutoff_hour, base_currency,
       status, suspended_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.restaurants
WHERE deleted_at IS NULL
WITH CHECK OPTION;

-- 5. Least-Privilege Grants on Views (DB-03, DB-07, TEN-07)
-- Notice: NO DELETE privilege (soft-delete only via UPDATE deleted_at), NO base table GRANTs,
-- and ZERO business grants to RIP_ADMIN.
BEGIN
    FOR v_rec IN (
        SELECT column_value AS view_name
        FROM TABLE(SYS.ODCIVARCHAR2LIST(
            'V_COLUMN_MAPPINGS',
            'V_PRODUCTS',
            'V_PRODUCT_ALIASES',
            'V_SALES_UNIFIED',
            'V_INVENTORY',
            'V_EXPENSES',
            'V_EMPLOYEES',
            'V_AI_OFFERS',
            'V_PRODUCT_COSTS',
            'V_PURCHASE_INVOICES',
            'V_PURCHASE_INVOICE_ITEMS',
            'V_INVENTORY_MOVEMENTS',
            'V_TENANT_EXCHANGE_RATES'
        ))
    ) LOOP
        EXECUTE IMMEDIATE 'GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.' || v_rec.view_name || ' TO RIP_APP';
        EXECUTE IMMEDIATE 'GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.' || v_rec.view_name || ' TO RIP_APEX';
        EXECUTE IMMEDIATE 'GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.' || v_rec.view_name || ' TO RIP_JOBS';
    END LOOP;
END;
/

GRANT SELECT ON RIP_OWNER.v_exchange_rates TO RIP_APP, RIP_APEX, RIP_JOBS;
GRANT SELECT, UPDATE ON RIP_OWNER.v_restaurants_self TO RIP_APP, RIP_APEX;
GRANT SELECT ON RIP_OWNER.v_restaurants_self TO RIP_JOBS;

-- Platform Admin gets ONLY platform views (TEN-07 / DB-08)
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_admin_restaurants TO RIP_ADMIN;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_admin_exchange_rates TO RIP_ADMIN;
