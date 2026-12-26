-- =============================================================================
-- Stage 10: Commercial Layer Tables, Indexes, Secured Views & Trial Seeder
-- Tables: subscription_plans, subscriptions, subscription_receipts,
--         admin_totp_secrets, admin_recovery_codes, scheduler_locks
-- Rules: COM-01..23, TEN-08, DB-08, ARC-23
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
    -- 1. subscription_plans (COM-05)
    exec_if_missing_table('SUBSCRIPTION_PLANS', q'[
        CREATE TABLE RIP_OWNER.subscription_plans (
            id                  RAW(16) PRIMARY KEY,
            code                VARCHAR2(32) NOT NULL UNIQUE,
            name_ar             NVARCHAR2(150) NOT NULL,
            name_en             VARCHAR2(150) NOT NULL,
            price               NUMBER(14,2) NOT NULL,
            currency            VARCHAR2(3) DEFAULT 'YER' NOT NULL,
            period              VARCHAR2(16) NOT NULL,
            max_branches        NUMBER(6) NOT NULL,
            max_users           NUMBER(6) NOT NULL,
            max_upload_mb       NUMBER(6) NOT NULL,
            max_rows_per_upload NUMBER(10) NOT NULL,
            history_months      NUMBER(4) NOT NULL,
            features_json       CLOB DEFAULT '{}' NOT NULL,
            is_active           NUMBER(1) DEFAULT 1 NOT NULL,
            created_at          TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at          TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at          TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_sp_currency CHECK (currency IN ('YER', 'SAR', 'USD')),
            CONSTRAINT chk_sp_period CHECK (period IN ('trial', 'monthly', 'yearly')),
            CONSTRAINT chk_sp_active CHECK (is_active IN (0, 1)),
            CONSTRAINT chk_sp_json CHECK (features_json IS JSON)
        )
    ]');

    -- 2. subscriptions (COM-01..03)
    exec_if_missing_table('SUBSCRIPTIONS', q'[
        CREATE TABLE RIP_OWNER.subscriptions (
            id            RAW(16) PRIMARY KEY,
            restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            plan_id       RAW(16) NOT NULL REFERENCES RIP_OWNER.subscription_plans(id),
            status        VARCHAR2(20) DEFAULT 'trial' NOT NULL,
            start_date    DATE NOT NULL,
            end_date      DATE NOT NULL,
            grace_days    NUMBER(3) DEFAULT 0 NOT NULL,
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at    TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_sub_status CHECK (status IN ('trial', 'active', 'suspended', 'cancelled')),
            CONSTRAINT chk_sub_grace CHECK (grace_days >= 0)
        )
    ]');

    -- 3. subscription_receipts (COM-10..13)
    exec_if_missing_table('SUBSCRIPTION_RECEIPTS', q'[
        CREATE TABLE RIP_OWNER.subscription_receipts (
            id                RAW(16) PRIMARY KEY,
            restaurant_id     RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            subscription_id   RAW(16) NOT NULL REFERENCES RIP_OWNER.subscriptions(id),
            receipt_number    VARCHAR2(32) NOT NULL UNIQUE,
            payment_method    VARCHAR2(32) NOT NULL,
            payment_reference VARCHAR2(128) NOT NULL,
            amount            NUMBER(14,2) NOT NULL,
            currency          VARCHAR2(3) NOT NULL,
            period_start      DATE NOT NULL,
            period_end        DATE NOT NULL,
            verify_token_hash VARCHAR2(64) NOT NULL UNIQUE,
            status            VARCHAR2(16) DEFAULT 'valid' NOT NULL,
            void_reason       NVARCHAR2(300),
            voided_at         TIMESTAMP WITH TIME ZONE,
            anonymized_label  VARCHAR2(64),
            created_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at        TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_sr_currency CHECK (currency IN ('YER', 'SAR', 'USD')),
            CONSTRAINT chk_sr_status CHECK (status IN ('valid', 'voided'))
        )
    ]');

    -- 4. admin_totp_secrets & admin_recovery_codes (COM-23)
    exec_if_missing_table('ADMIN_TOTP_SECRETS', q'[
        CREATE TABLE RIP_OWNER.admin_totp_secrets (
            id           RAW(16) PRIMARY KEY,
            user_id      RAW(16) NOT NULL UNIQUE REFERENCES RIP_OWNER.users(id),
            totp_secret  VARCHAR2(64) NOT NULL,
            is_enabled   NUMBER(1) DEFAULT 0 NOT NULL,
            enrolled_at  TIMESTAMP WITH TIME ZONE,
            created_at   TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at   TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            CONSTRAINT chk_ats_enabled CHECK (is_enabled IN (0, 1))
        )
    ]');

    exec_if_missing_table('ADMIN_RECOVERY_CODES', q'[
        CREATE TABLE RIP_OWNER.admin_recovery_codes (
            id         RAW(16) PRIMARY KEY,
            user_id    RAW(16) NOT NULL REFERENCES RIP_OWNER.users(id),
            code_hash  VARCHAR2(64) NOT NULL,
            used_at    TIMESTAMP WITH TIME ZONE,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL
        )
    ]');

    -- 5. scheduler_locks (INF-06)
    exec_if_missing_table('SCHEDULER_LOCKS', q'[
        CREATE TABLE RIP_OWNER.scheduler_locks (
            lock_name   VARCHAR2(64) PRIMARY KEY,
            locked_by   VARCHAR2(128) NOT NULL,
            locked_at   TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            expires_at  TIMESTAMP WITH TIME ZONE NOT NULL,
            created_at  TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at  TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL
        )
    ]');

    exec_if_missing_index(
        'IX_SUBSCRIPTIONS_REST',
        'CREATE INDEX RIP_OWNER.ix_subscriptions_rest ON RIP_OWNER.subscriptions (restaurant_id, status, end_date)'
    );
    exec_if_missing_index(
        'IX_RECEIPTS_REST',
        'CREATE INDEX RIP_OWNER.ix_receipts_rest ON RIP_OWNER.subscription_receipts (restaurant_id, created_at)'
    );
END;
/

-- Seeder: 14-day Trial plan ONLY (COM-05)
MERGE INTO RIP_OWNER.subscription_plans dst
USING (SELECT 'TRIAL_14D' AS code FROM dual) src
ON (dst.code = src.code)
WHEN NOT MATCHED THEN
    INSERT (
        id, code, name_ar, name_en, price, currency, period,
        max_branches, max_users, max_upload_mb, max_rows_per_upload,
        history_months, features_json, is_active
    ) VALUES (
        RIP_OWNER.pkg_ids.new_id(), 'TRIAL_14D', N'تجربة مجانية 14 يوماً', '14-Day Free Trial',
        0, 'YER', 'trial', 1, 3, 10, 50000, 6, '{"forecasts":true,"offers":true}', 1
    );

-- Secured tenant views (TEN-08, DB-08)
CREATE OR REPLACE VIEW RIP_OWNER.v_subscriptions AS
SELECT
    id, restaurant_id, plan_id, status, start_date, end_date, grace_days,
    created_at, updated_at, deleted_at
FROM RIP_OWNER.subscriptions
WHERE restaurant_id = SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID')
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_subscription_receipts AS
SELECT
    id, restaurant_id, subscription_id, receipt_number, payment_method,
    payment_reference, amount, currency, period_start, period_end,
    status, void_reason, voided_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.subscription_receipts
WHERE restaurant_id = SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID')
  AND deleted_at IS NULL
WITH CHECK OPTION;

-- Admin views (NO business/sales data)
CREATE OR REPLACE VIEW RIP_OWNER.v_admin_subscription_plans AS
SELECT
    id, code, name_ar, name_en, price, currency, period,
    max_branches, max_users, max_upload_mb, max_rows_per_upload,
    history_months, features_json, is_active, created_at, updated_at
FROM RIP_OWNER.subscription_plans
WHERE deleted_at IS NULL;

CREATE OR REPLACE VIEW RIP_OWNER.v_admin_subscriptions AS
SELECT
    id, restaurant_id, plan_id, status, start_date, end_date, grace_days,
    created_at, updated_at
FROM RIP_OWNER.subscriptions
WHERE deleted_at IS NULL;

CREATE OR REPLACE VIEW RIP_OWNER.v_admin_receipts AS
SELECT
    id, restaurant_id, subscription_id, receipt_number, payment_method,
    payment_reference, amount, currency, period_start, period_end,
    status, void_reason, voided_at, anonymized_label, created_at, updated_at
FROM RIP_OWNER.subscription_receipts
WHERE deleted_at IS NULL;

REVOKE ALL ON RIP_OWNER.v_subscriptions FROM PUBLIC;
REVOKE ALL ON RIP_OWNER.v_subscription_receipts FROM PUBLIC;
REVOKE ALL ON RIP_OWNER.v_admin_subscription_plans FROM PUBLIC;
REVOKE ALL ON RIP_OWNER.v_admin_subscriptions FROM PUBLIC;
REVOKE ALL ON RIP_OWNER.v_admin_receipts FROM PUBLIC;

GRANT SELECT ON RIP_OWNER.v_subscriptions TO RIP_APP, RIP_APEX;
GRANT SELECT ON RIP_OWNER.v_subscription_receipts TO RIP_APP, RIP_APEX;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_admin_subscription_plans TO RIP_ADMIN, RIP_APP;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_admin_subscriptions TO RIP_ADMIN, RIP_APP;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_admin_receipts TO RIP_ADMIN, RIP_APP;
