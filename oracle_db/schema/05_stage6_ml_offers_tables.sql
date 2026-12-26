-- =============================================================================
-- Stage 6: Smart Offers Feedback Table, Index & Secured View (OFR-07, TEN-08, DB-08)
-- Table: offer_feedback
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
    exec_if_missing_table('OFFER_FEEDBACK', q'[
        CREATE TABLE RIP_OWNER.offer_feedback (
            id            RAW(16) PRIMARY KEY,
            restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            ai_offer_id   RAW(16) NOT NULL REFERENCES RIP_OWNER.ai_offers(id),
            user_id       RAW(16) NOT NULL REFERENCES RIP_OWNER.users(id),
            feedback      VARCHAR2(20) NOT NULL,
            notes         NVARCHAR2(500),
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at    TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_of_feedback CHECK (feedback IN ('helpful', 'not_helpful')),
            CONSTRAINT uq_of_user_offer UNIQUE (restaurant_id, ai_offer_id, user_id)
        )
    ]');

    exec_if_missing_index(
        'IX_OFFER_FEEDBACK_REST',
        'CREATE INDEX RIP_OWNER.ix_offer_feedback_rest ON RIP_OWNER.offer_feedback (restaurant_id, ai_offer_id, created_at)'
    );
END;
/

CREATE OR REPLACE VIEW RIP_OWNER.v_offer_feedback AS
SELECT
    id,
    restaurant_id,
    ai_offer_id,
    user_id,
    feedback,
    notes,
    created_at,
    updated_at,
    deleted_at
FROM RIP_OWNER.offer_feedback
WHERE restaurant_id = SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID')
  AND deleted_at IS NULL
WITH CHECK OPTION;

REVOKE ALL ON RIP_OWNER.v_offer_feedback FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_offer_feedback TO RIP_APP, RIP_APEX;
GRANT SELECT ON RIP_OWNER.v_offer_feedback TO RIP_JOBS;
