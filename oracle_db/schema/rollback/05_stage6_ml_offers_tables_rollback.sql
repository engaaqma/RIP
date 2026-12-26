-- =============================================================================
-- Rollback for Stage 6: offer_feedback table & v_offer_feedback view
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
    drop_if_exists('VIEW', 'v_offer_feedback');
    drop_if_exists('TABLE', 'offer_feedback');
END;
/
