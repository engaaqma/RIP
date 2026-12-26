-- =============================================================================
-- Rollback for Stage 10 Commercial Tables & Views
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

DECLARE
    PROCEDURE drop_if_exists(p_kind IN VARCHAR2, p_name IN VARCHAR2) IS
    BEGIN
        EXECUTE IMMEDIATE 'DROP ' || p_kind || ' RIP_OWNER.' || p_name
            || CASE WHEN UPPER(p_kind) = 'TABLE' THEN ' CASCADE CONSTRAINTS PURGE' ELSE '' END;
    EXCEPTION
        WHEN OTHERS THEN
            IF SQLCODE NOT IN (-942, -4043, -1418) THEN
                RAISE;
            END IF;
    END drop_if_exists;
BEGIN
    drop_if_exists('VIEW', 'v_admin_receipts');
    drop_if_exists('VIEW', 'v_admin_subscriptions');
    drop_if_exists('VIEW', 'v_admin_subscription_plans');
    drop_if_exists('VIEW', 'v_subscription_receipts');
    drop_if_exists('VIEW', 'v_subscriptions');
    drop_if_exists('TABLE', 'scheduler_locks');
    drop_if_exists('TABLE', 'admin_recovery_codes');
    drop_if_exists('TABLE', 'admin_totp_secrets');
    drop_if_exists('TABLE', 'subscription_receipts');
    drop_if_exists('TABLE', 'subscriptions');
    drop_if_exists('TABLE', 'subscription_plans');
END;
/
