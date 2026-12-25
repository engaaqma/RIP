-- =============================================================================
-- Stage 2: pkg_platform — Narrow Platform Operations (No Business/Sales Data)
-- Rules: TEN-07, COM-22, DB-06, DB-07, DB-08, SEC-04
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_OWNER.pkg_platform
    AUTHID DEFINER
AS
    FUNCTION get_active_restaurant_ids RETURN SYS_REFCURSOR;
    PROCEDURE get_restaurant_summary(
        p_active_count    OUT NUMBER,
        p_suspended_count OUT NUMBER
    );
END pkg_platform;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_platform
AS
    FUNCTION get_active_restaurant_ids RETURN SYS_REFCURSOR
    IS
        v_cur SYS_REFCURSOR;
    BEGIN
        IF SYS_CONTEXT('USERENV', 'SESSION_USER') NOT IN ('RIP_JOBS', 'RIP_ADMIN', 'RIP_OWNER') THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: Restricted platform package.');
        END IF;

        OPEN v_cur FOR
            SELECT id
            FROM RIP_OWNER.restaurants
            WHERE status = 'active'
              AND deleted_at IS NULL
            ORDER BY created_at ASC;
        RETURN v_cur;
    END get_active_restaurant_ids;

    PROCEDURE get_restaurant_summary(
        p_active_count    OUT NUMBER,
        p_suspended_count OUT NUMBER
    )
    IS
    BEGIN
        IF SYS_CONTEXT('USERENV', 'SESSION_USER') NOT IN ('RIP_ADMIN', 'RIP_JOBS', 'RIP_OWNER') THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: Restricted platform package.');
        END IF;

        SELECT NVL(SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END), 0),
               NVL(SUM(CASE WHEN status = 'suspended' THEN 1 ELSE 0 END), 0)
        INTO p_active_count, p_suspended_count
        FROM RIP_OWNER.restaurants
        WHERE deleted_at IS NULL;
    END get_restaurant_summary;
END pkg_platform;
/

DECLARE
    e_not_granted EXCEPTION;
    PRAGMA EXCEPTION_INIT(e_not_granted, -1927);
BEGIN
    EXECUTE IMMEDIATE 'REVOKE EXECUTE ON RIP_OWNER.pkg_platform FROM PUBLIC';
EXCEPTION
    WHEN e_not_granted THEN NULL;
END;
/
GRANT EXECUTE ON RIP_OWNER.pkg_platform TO RIP_ADMIN, RIP_JOBS;
