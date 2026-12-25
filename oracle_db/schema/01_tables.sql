-- =============================================================================
-- Stage 2: Base Tables & Indexes (Idempotent, owned by RIP_OWNER)
-- Rules: ARC-20 (NUMBER(14,2)), ARC-21 (TIMESTAMP WITH TIME ZONE),
--        ARC-23 (RAW(16) UUID v7), ARC-24 (snake_case, plural, created_at/updated_at),
--        ARC-25 (deleted_at), DB-09 (extra_data JSON), DB-10 (indexes), DB-11
-- Tables created in Stage 2 (14 business tables + schema_versions):
--   schema_versions, restaurants, column_mappings, products, product_aliases,
--   sales_unified, inventory, expenses, employees, ai_offers, product_costs,
--   purchase_invoices, purchase_invoice_items, inventory_movements, exchange_rates
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

DECLARE
    PROCEDURE exec_if_missing_table(p_table IN VARCHAR2, p_ddl IN CLOB) IS
        v_cnt NUMBER;
    BEGIN
        SELECT COUNT(*) INTO v_cnt
        FROM user_tables
        WHERE table_name = UPPER(p_table);
        IF v_cnt = 0 THEN
            EXECUTE IMMEDIATE p_ddl;
        END IF;
    END exec_if_missing_table;

    PROCEDURE exec_if_missing_index(p_index IN VARCHAR2, p_ddl IN CLOB) IS
        v_cnt NUMBER;
    BEGIN
        SELECT COUNT(*) INTO v_cnt
        FROM user_indexes
        WHERE index_name = UPPER(p_index);
        IF v_cnt = 0 THEN
            EXECUTE IMMEDIATE p_ddl;
        END IF;
    END exec_if_missing_index;
BEGIN
    -- 0. Migration tracking table (COD-09)
    exec_if_missing_table('SCHEMA_VERSIONS', q'[
        CREATE TABLE RIP_OWNER.schema_versions (
            version         VARCHAR2(64) PRIMARY KEY,
            description     VARCHAR2(255) NOT NULL,
            checksum        VARCHAR2(64) NOT NULL,
            applied_at      TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            created_at      TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at      TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL
        )
    ]');

    -- 1. restaurants
    exec_if_missing_table('RESTAURANTS', q'[
        CREATE TABLE RIP_OWNER.restaurants (
            id                       RAW(16) PRIMARY KEY,
            name_ar                  NVARCHAR2(200) NOT NULL,
            name_en                  VARCHAR2(200),
            timezone                 VARCHAR2(64) DEFAULT 'Asia/Aden' NOT NULL,
            business_day_cutoff_hour NUMBER(2) DEFAULT 4 NOT NULL,
            base_currency            VARCHAR2(3) DEFAULT 'YER' NOT NULL,
            status                   VARCHAR2(20) DEFAULT 'active' NOT NULL,
            suspended_at             TIMESTAMP WITH TIME ZONE,
            min_margin_pct           NUMBER(5,2),
            max_daily_notifications  NUMBER(4) DEFAULT 20 NOT NULL,
            created_at               TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at               TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at               TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_rest_cutoff CHECK (business_day_cutoff_hour BETWEEN 0 AND 23),
            CONSTRAINT chk_rest_currency CHECK (base_currency IN ('YER', 'SAR', 'USD')),
            CONSTRAINT chk_rest_status CHECK (status IN ('active', 'suspended')),
            CONSTRAINT chk_rest_margin CHECK (min_margin_pct IS NULL OR (min_margin_pct >= 0 AND min_margin_pct <= 95))
        )
    ]');

    -- 2. column_mappings (ETL-07)
    exec_if_missing_table('COLUMN_MAPPINGS', q'[
        CREATE TABLE RIP_OWNER.column_mappings (
            id                 RAW(16) PRIMARY KEY,
            restaurant_id      RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            dataset_type       VARCHAR2(32) NOT NULL,
            profile_name       NVARCHAR2(150) NOT NULL,
            header_fingerprint VARCHAR2(64) NOT NULL,
            mapping_json       CLOB NOT NULL,
            is_default         NUMBER(1) DEFAULT 0 NOT NULL,
            created_at         TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at         TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at         TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_cm_type CHECK (dataset_type IN ('sales', 'inventory', 'expenses', 'purchases')),
            CONSTRAINT chk_cm_json CHECK (mapping_json IS JSON),
            CONSTRAINT chk_cm_default CHECK (is_default IN (0, 1))
        )
    ]');

    -- 3. products (ETL-13)
    exec_if_missing_table('PRODUCTS', q'[
        CREATE TABLE RIP_OWNER.products (
            id              RAW(16) PRIMARY KEY,
            restaurant_id   RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            canonical_name  NVARCHAR2(200) NOT NULL,
            normalized_name NVARCHAR2(200) NOT NULL,
            category        NVARCHAR2(120),
            min_margin_pct  NUMBER(5,2),
            is_active       NUMBER(1) DEFAULT 1 NOT NULL,
            created_at      TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at      TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at      TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_prod_active CHECK (is_active IN (0, 1)),
            CONSTRAINT chk_prod_margin CHECK (min_margin_pct IS NULL OR (min_margin_pct >= 0 AND min_margin_pct <= 95))
        )
    ]');

    -- 4. product_aliases (ETL-13)
    exec_if_missing_table('PRODUCT_ALIASES', q'[
        CREATE TABLE RIP_OWNER.product_aliases (
            id               RAW(16) PRIMARY KEY,
            restaurant_id    RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            product_id       RAW(16) NOT NULL REFERENCES RIP_OWNER.products(id),
            alias_name       NVARCHAR2(200) NOT NULL,
            normalized_alias NVARCHAR2(200) NOT NULL,
            created_at       TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at       TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at       TIMESTAMP WITH TIME ZONE
        )
    ]');

    -- 5. sales_unified (ARC-20, ARC-21, ARC-22, DB-09, ETL-10)
    exec_if_missing_table('SALES_UNIFIED', q'[
        CREATE TABLE RIP_OWNER.sales_unified (
            id                 RAW(16) PRIMARY KEY,
            restaurant_id      RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            product_id         RAW(16) REFERENCES RIP_OWNER.products(id),
            branch_name        NVARCHAR2(150),
            order_ref          VARCHAR2(128),
            deterministic_hash VARCHAR2(64) NOT NULL,
            business_date      DATE NOT NULL,
            sold_at            TIMESTAMP WITH TIME ZONE NOT NULL,
            item_name          NVARCHAR2(200) NOT NULL,
            category           NVARCHAR2(120),
            quantity           NUMBER(14,4) NOT NULL,
            unit_price         NUMBER(14,2) NOT NULL,
            total_sales        NUMBER(14,2) NOT NULL,
            cost               NUMBER(14,2),
            original_currency  VARCHAR2(3) DEFAULT 'YER' NOT NULL,
            exchange_rate      NUMBER(18,8) DEFAULT 1 NOT NULL,
            base_unit_price    NUMBER(14,2) NOT NULL,
            base_total_sales   NUMBER(14,2) NOT NULL,
            base_cost          NUMBER(14,2),
            staff_name         NVARCHAR2(150),
            source_channel     VARCHAR2(20) DEFAULT 'import' NOT NULL,
            extra_data         CLOB,
            created_at         TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at         TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at         TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_sales_qty CHECK (quantity > 0),
            CONSTRAINT chk_sales_cur CHECK (original_currency IN ('YER', 'SAR', 'USD')),
            CONSTRAINT chk_sales_src CHECK (source_channel IN ('import', 'api', 'manual')),
            CONSTRAINT chk_sales_extra_json CHECK (extra_data IS NULL OR extra_data IS JSON)
        )
    ]');

    -- 6. inventory
    exec_if_missing_table('INVENTORY', q'[
        CREATE TABLE RIP_OWNER.inventory (
            id                RAW(16) PRIMARY KEY,
            restaurant_id     RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            product_id        RAW(16) REFERENCES RIP_OWNER.products(id),
            item_name         NVARCHAR2(200) NOT NULL,
            unit              NVARCHAR2(50) DEFAULT N'unit' NOT NULL,
            current_qty       NUMBER(14,4) DEFAULT 0 NOT NULL,
            reorder_threshold NUMBER(14,4) DEFAULT 0 NOT NULL,
            last_cost         NUMBER(14,2),
            last_alerted_at   TIMESTAMP WITH TIME ZONE,
            alert_active      NUMBER(1) DEFAULT 0 NOT NULL,
            created_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at        TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_inv_alert_active CHECK (alert_active IN (0, 1))
        )
    ]');

    -- 7. expenses
    exec_if_missing_table('EXPENSES', q'[
        CREATE TABLE RIP_OWNER.expenses (
            id                RAW(16) PRIMARY KEY,
            restaurant_id     RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            expense_date      DATE NOT NULL,
            category          NVARCHAR2(120) NOT NULL,
            description       NVARCHAR2(500),
            amount            NUMBER(14,2) NOT NULL,
            original_currency VARCHAR2(3) DEFAULT 'YER' NOT NULL,
            exchange_rate     NUMBER(18,8) DEFAULT 1 NOT NULL,
            base_amount       NUMBER(14,2) NOT NULL,
            source_channel    VARCHAR2(20) DEFAULT 'manual' NOT NULL,
            external_id       VARCHAR2(128),
            created_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at        TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_exp_amt CHECK (amount >= 0),
            CONSTRAINT chk_exp_cur CHECK (original_currency IN ('YER', 'SAR', 'USD')),
            CONSTRAINT chk_exp_src CHECK (source_channel IN ('manual', 'import', 'api'))
        )
    ]');

    -- 8. employees (minimal per SEC-06 / DEF-05)
    exec_if_missing_table('EMPLOYEES', q'[
        CREATE TABLE RIP_OWNER.employees (
            id            RAW(16) PRIMARY KEY,
            restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            display_name  NVARCHAR2(150) NOT NULL,
            role_label    NVARCHAR2(100),
            is_active     NUMBER(1) DEFAULT 1 NOT NULL,
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at    TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_emp_active CHECK (is_active IN (0, 1))
        )
    ]');

    -- 9. ai_offers (OFR-06, OFR-07)
    exec_if_missing_table('AI_OFFERS', q'[
        CREATE TABLE RIP_OWNER.ai_offers (
            id                    RAW(16) PRIMARY KEY,
            restaurant_id         RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            offer_type            VARCHAR2(32) NOT NULL,
            dedup_key             VARCHAR2(128) NOT NULL,
            title_ar              NVARCHAR2(250) NOT NULL,
            title_en              VARCHAR2(250),
            rationale_json        CLOB NOT NULL,
            confidence_score      NUMBER(5,4) NOT NULL,
            min_impact            NUMBER(14,2),
            max_impact            NUMBER(14,2),
            proposed_discount_pct NUMBER(5,2),
            status                VARCHAR2(20) DEFAULT 'new' NOT NULL,
            valid_from            DATE NOT NULL,
            valid_until           DATE NOT NULL,
            rule_version          VARCHAR2(32) NOT NULL,
            created_at            TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at            TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at            TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_offer_type CHECK (offer_type IN ('combo_clearance', 'happy_hour', 'bundle')),
            CONSTRAINT chk_offer_status CHECK (status IN ('new', 'viewed', 'accepted', 'rejected', 'expired')),
            CONSTRAINT chk_offer_json CHECK (rationale_json IS JSON),
            CONSTRAINT uq_offer_dedup UNIQUE (restaurant_id, dedup_key)
        )
    ]');

    -- 10. product_costs (ETL-24)
    exec_if_missing_table('PRODUCT_COSTS', q'[
        CREATE TABLE RIP_OWNER.product_costs (
            id             RAW(16) PRIMARY KEY,
            restaurant_id  RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            product_id     RAW(16) NOT NULL REFERENCES RIP_OWNER.products(id),
            unit_cost      NUMBER(14,2) NOT NULL,
            effective_date DATE NOT NULL,
            source_channel VARCHAR2(20) DEFAULT 'manual' NOT NULL,
            created_at     TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at     TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at     TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_pc_cost CHECK (unit_cost >= 0),
            CONSTRAINT chk_pc_src CHECK (source_channel IN ('manual', 'import', 'api', 'purchase'))
        )
    ]');

    -- 11. purchase_invoices (ETL-20)
    exec_if_missing_table('PURCHASE_INVOICES', q'[
        CREATE TABLE RIP_OWNER.purchase_invoices (
            id                RAW(16) PRIMARY KEY,
            restaurant_id     RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            invoice_number    VARCHAR2(100) NOT NULL,
            supplier_name     NVARCHAR2(200),
            invoice_date      DATE NOT NULL,
            total_amount      NUMBER(14,2) NOT NULL,
            original_currency VARCHAR2(3) DEFAULT 'YER' NOT NULL,
            exchange_rate     NUMBER(18,8) DEFAULT 1 NOT NULL,
            base_total_amount NUMBER(14,2) NOT NULL,
            status            VARCHAR2(20) DEFAULT 'draft' NOT NULL,
            posted_at         TIMESTAMP WITH TIME ZONE,
            external_id       VARCHAR2(128),
            created_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at        TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_pi_status CHECK (status IN ('draft', 'posted', 'voided')),
            CONSTRAINT chk_pi_cur CHECK (original_currency IN ('YER', 'SAR', 'USD')),
            CONSTRAINT chk_pi_amt CHECK (total_amount >= 0)
        )
    ]');

    -- 12. purchase_invoice_items (ETL-20)
    exec_if_missing_table('PURCHASE_INVOICE_ITEMS', q'[
        CREATE TABLE RIP_OWNER.purchase_invoice_items (
            id                  RAW(16) PRIMARY KEY,
            restaurant_id       RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            purchase_invoice_id RAW(16) NOT NULL REFERENCES RIP_OWNER.purchase_invoices(id),
            product_id          RAW(16) REFERENCES RIP_OWNER.products(id),
            item_name           NVARCHAR2(200) NOT NULL,
            quantity            NUMBER(14,4) NOT NULL,
            unit_cost           NUMBER(14,2) NOT NULL,
            line_total          NUMBER(14,2) NOT NULL,
            created_at          TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at          TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at          TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_pii_qty CHECK (quantity > 0),
            CONSTRAINT chk_pii_cost CHECK (unit_cost >= 0)
        )
    ]');

    -- 13. inventory_movements (ETL-23)
    exec_if_missing_table('INVENTORY_MOVEMENTS', q'[
        CREATE TABLE RIP_OWNER.inventory_movements (
            id             RAW(16) PRIMARY KEY,
            restaurant_id  RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            inventory_id   RAW(16) NOT NULL REFERENCES RIP_OWNER.inventory(id),
            product_id     RAW(16) REFERENCES RIP_OWNER.products(id),
            movement_type  VARCHAR2(20) NOT NULL,
            qty_delta      NUMBER(14,4) NOT NULL,
            balance_after  NUMBER(14,4) NOT NULL,
            unit_cost      NUMBER(14,2),
            source_channel VARCHAR2(20) NOT NULL,
            reference_id   RAW(16),
            created_at     TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at     TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at     TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_im_type CHECK (movement_type IN ('purchase', 'adjustment', 'import', 'api_sync')),
            CONSTRAINT chk_im_src CHECK (source_channel IN ('purchase', 'manual', 'import', 'api'))
        )
    ]');

    -- 14. exchange_rates (ARC-22: global rates have NULL restaurant_id; restaurant overrides set restaurant_id)
    exec_if_missing_table('EXCHANGE_RATES', q'[
        CREATE TABLE RIP_OWNER.exchange_rates (
            id             RAW(16) PRIMARY KEY,
            restaurant_id  RAW(16) REFERENCES RIP_OWNER.restaurants(id),
            from_currency  VARCHAR2(3) NOT NULL,
            to_currency    VARCHAR2(3) NOT NULL,
            rate           NUMBER(18,8) NOT NULL,
            effective_date DATE NOT NULL,
            created_at     TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at     TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at     TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_fx_from CHECK (from_currency IN ('YER', 'SAR', 'USD')),
            CONSTRAINT chk_fx_to CHECK (to_currency IN ('YER', 'SAR', 'USD')),
            CONSTRAINT chk_fx_rate CHECK (rate > 0)
        )
    ]');

    -- Indexes (DB-10)
    exec_if_missing_index('IDX_CM_REST_FP',
        'CREATE INDEX RIP_OWNER.idx_cm_rest_fp ON RIP_OWNER.column_mappings (restaurant_id, dataset_type, header_fingerprint)');
    exec_if_missing_index('IDX_PROD_REST_NORM',
        'CREATE INDEX RIP_OWNER.idx_prod_rest_norm ON RIP_OWNER.products (restaurant_id, normalized_name)');
    exec_if_missing_index('IDX_PA_REST_ALIAS',
        'CREATE INDEX RIP_OWNER.idx_pa_rest_alias ON RIP_OWNER.product_aliases (restaurant_id, normalized_alias)');
    exec_if_missing_index('IDX_SALES_REST_BDATE',
        'CREATE INDEX RIP_OWNER.idx_sales_rest_bdate ON RIP_OWNER.sales_unified (restaurant_id, business_date)');
    exec_if_missing_index('IDX_SALES_REST_HASH',
        'CREATE INDEX RIP_OWNER.idx_sales_rest_hash ON RIP_OWNER.sales_unified (restaurant_id, deterministic_hash)');
    exec_if_missing_index('IDX_INV_REST_PROD',
        'CREATE INDEX RIP_OWNER.idx_inv_rest_prod ON RIP_OWNER.inventory (restaurant_id, product_id)');
    exec_if_missing_index('IDX_EXP_REST_DATE',
        'CREATE INDEX RIP_OWNER.idx_exp_rest_date ON RIP_OWNER.expenses (restaurant_id, expense_date)');
    exec_if_missing_index('IDX_EMP_REST',
        'CREATE INDEX RIP_OWNER.idx_emp_rest ON RIP_OWNER.employees (restaurant_id)');
    exec_if_missing_index('IDX_OFFERS_REST_STATUS',
        'CREATE INDEX RIP_OWNER.idx_offers_rest_status ON RIP_OWNER.ai_offers (restaurant_id, status, valid_until)');
    exec_if_missing_index('IDX_PC_REST_PROD_DATE',
        'CREATE INDEX RIP_OWNER.idx_pc_rest_prod_date ON RIP_OWNER.product_costs (restaurant_id, product_id, effective_date DESC)');
    exec_if_missing_index('IDX_PI_REST_DATE',
        'CREATE INDEX RIP_OWNER.idx_pi_rest_date ON RIP_OWNER.purchase_invoices (restaurant_id, invoice_date)');
    exec_if_missing_index('IDX_PII_INV',
        'CREATE INDEX RIP_OWNER.idx_pii_inv ON RIP_OWNER.purchase_invoice_items (restaurant_id, purchase_invoice_id)');
    exec_if_missing_index('IDX_IM_REST_INV',
        'CREATE INDEX RIP_OWNER.idx_im_rest_inv ON RIP_OWNER.inventory_movements (restaurant_id, inventory_id, created_at DESC)');
    exec_if_missing_index('IDX_FX_LOOKUP',
        'CREATE INDEX RIP_OWNER.idx_fx_lookup ON RIP_OWNER.exchange_rates (restaurant_id, from_currency, to_currency, effective_date DESC)');
END;
/
