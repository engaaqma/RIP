-- =============================================================================
-- Stage 10: pkg_commercial & pkg_retention (COM-12, COM-20..22, DB-06, DB-07)
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_OWNER.pkg_commercial
    AUTHID DEFINER
AS
    -- Narrow public receipt verification returning minimal non-PII fields (COM-12)
    PROCEDURE verify_receipt_public(
        p_token_hash     IN  VARCHAR2,
        o_found          OUT NUMBER,
        o_receipt_number OUT VARCHAR2,
        o_rest_short     OUT NVARCHAR2,
        o_amount         OUT NUMBER,
        o_currency       OUT VARCHAR2,
        o_period_start   OUT DATE,
        o_period_end     OUT DATE,
        o_status         OUT VARCHAR2
    );
END pkg_commercial;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_commercial
AS
    PROCEDURE verify_receipt_public(
        p_token_hash     IN  VARCHAR2,
        o_found          OUT NUMBER,
        o_receipt_number OUT VARCHAR2,
        o_rest_short     OUT NVARCHAR2,
        o_amount         OUT NUMBER,
        o_currency       OUT VARCHAR2,
        o_period_start   OUT DATE,
        o_period_end     OUT DATE,
        o_status         OUT VARCHAR2
    ) IS
    BEGIN
        SELECT 1, r.receipt_number,
               SUBSTR(NVL(r.anonymized_label, rest.name_ar), 1, 24),
               r.amount, r.currency, r.period_start, r.period_end, r.status
        INTO o_found, o_receipt_number, o_rest_short,
             o_amount, o_currency, o_period_start, o_period_end, o_status
        FROM RIP_OWNER.subscription_receipts r
        JOIN RIP_OWNER.restaurants rest ON rest.id = r.restaurant_id
        WHERE r.verify_token_hash = p_token_hash
          AND r.deleted_at IS NULL;
    EXCEPTION
        WHEN NO_DATA_FOUND THEN
            o_found := 0;
            o_receipt_number := NULL;
            o_rest_short := NULL;
            o_amount := NULL;
            o_currency := NULL;
            o_period_start := NULL;
            o_period_end := NULL;
            o_status := NULL;
    END verify_receipt_public;
END pkg_commercial;
/

REVOKE EXECUTE ON RIP_OWNER.pkg_commercial FROM PUBLIC;
GRANT EXECUTE ON RIP_OWNER.pkg_commercial TO RIP_APP;

CREATE OR REPLACE PACKAGE RIP_OWNER.pkg_retention
    AUTHID DEFINER
AS
    -- Executes 90-day post-suspension purge & anonymization for RIP_JOBS only (COM-20..22)
    PROCEDURE purge_suspended_restaurant(
        p_restaurant_id IN RAW,
        p_anon_label    IN VARCHAR2
    );
END pkg_retention;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_retention
AS
    PROCEDURE purge_suspended_restaurant(
        p_restaurant_id IN RAW,
        p_anon_label    IN VARCHAR2
    ) IS
    BEGIN
        IF SYS_CONTEXT('USERENV', 'SESSION_USER') NOT IN ('RIP_JOBS', 'RIP_OWNER') THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: pkg_retention restricted to RIP_JOBS.');
        END IF;

        DELETE FROM RIP_OWNER.offer_feedback WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.ai_offers WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.data_quality_issues WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.ingestion_jobs WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.uploaded_files WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.inventory_movements WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.purchase_invoice_items WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.purchase_invoices WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.product_costs WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.sales_unified WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.product_aliases WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.products WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.inventory WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.expenses WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.employees WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.column_mappings WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.exchange_rates WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.notifications WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.integration_clients WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.restaurant_memberships WHERE restaurant_id = p_restaurant_id;
        DELETE FROM RIP_OWNER.branches WHERE restaurant_id = p_restaurant_id;

        UPDATE RIP_OWNER.subscription_receipts
           SET anonymized_label = p_anon_label,
               updated_at = SYSTIMESTAMP
         WHERE restaurant_id = p_restaurant_id;

        UPDATE RIP_OWNER.restaurants
           SET name_ar = TO_NCHAR(p_anon_label),
               name_en = p_anon_label,
               deleted_at = SYSTIMESTAMP,
               updated_at = SYSTIMESTAMP
         WHERE id = p_restaurant_id;

        COMMIT;
    END purge_suspended_restaurant;
END pkg_retention;
/

REVOKE EXECUTE ON RIP_OWNER.pkg_retention FROM PUBLIC;
GRANT EXECUTE ON RIP_OWNER.pkg_retention TO RIP_JOBS;
