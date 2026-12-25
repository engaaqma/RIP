-- =============================================================================
-- Stage 2: pkg_ctx — Tenant Application Context Manager
-- Rules: TEN-01, TEN-02, TEN-03, TEN-05, COD-04, DB-06, DB-07
-- NOTE: Stage 3 migration upgrades pkg_ctx.set_tenant(p_session_id) once the
--       users, restaurant_memberships, and sessions tables are created.
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_OWNER.pkg_ctx
    AUTHID DEFINER
AS
    PROCEDURE set_tenant(p_session_id IN RAW);
    PROCEDURE set_job_tenant(p_restaurant_id IN RAW);
    PROCEDURE clear_tenant;
    FUNCTION get_restaurant_id RETURN RAW;
    FUNCTION get_user_id RETURN RAW;
    FUNCTION get_role RETURN VARCHAR2;
END pkg_ctx;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_ctx
AS
    PROCEDURE set_tenant(p_session_id IN RAW)
    IS
    BEGIN
        -- Stage 2 placeholder: sessions table is introduced in Stage 3 (PRO-01).
        -- Always clears context before failing closed.
        clear_tenant;
        RAISE_APPLICATION_ERROR(-20401, 'Session authentication tables not yet migrated (Stage 3).');
    END set_tenant;

    PROCEDURE set_job_tenant(p_restaurant_id IN RAW)
    IS
        v_status     VARCHAR2(20);
        v_deleted_at TIMESTAMP WITH TIME ZONE;
    BEGIN
        clear_tenant;

        -- Enforce TEN-03: ONLY RIP_JOBS (or RIP_OWNER internal scheduler) may set job context
        IF SYS_CONTEXT('USERENV', 'SESSION_USER') NOT IN ('RIP_JOBS', 'RIP_OWNER') THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: set_job_tenant is restricted to RIP_JOBS.');
        END IF;

        IF p_restaurant_id IS NULL THEN
            RAISE_APPLICATION_ERROR(-20400, 'INVALID_TENANT: p_restaurant_id cannot be null.');
        END IF;

        SELECT status, deleted_at
        INTO v_status, v_deleted_at
        FROM RIP_OWNER.restaurants
        WHERE id = p_restaurant_id;

        IF v_deleted_at IS NOT NULL OR v_status = 'suspended' THEN
            RAISE_APPLICATION_ERROR(-20403, 'ACCOUNT_SUSPENDED: Restaurant is suspended or deleted.');
        END IF;

        DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'RESTAURANT_ID', RAWTOHEX(p_restaurant_id));
        DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'ROLE', 'JOB_WORKER');
    EXCEPTION
        WHEN NO_DATA_FOUND THEN
            clear_tenant;
            RAISE_APPLICATION_ERROR(-20404, 'TENANT_NOT_FOUND: Restaurant does not exist.');
    END set_job_tenant;

    PROCEDURE clear_tenant
    IS
    BEGIN
        DBMS_SESSION.CLEAR_ALL_CONTEXT('RIP_CTX');
    END clear_tenant;

    FUNCTION get_restaurant_id RETURN RAW
    IS
        v_hex VARCHAR2(32) := SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID');
    BEGIN
        IF v_hex IS NULL THEN
            RETURN NULL;
        END IF;
        RETURN HEXTORAW(v_hex);
    END get_restaurant_id;

    FUNCTION get_user_id RETURN RAW
    IS
        v_hex VARCHAR2(32) := SYS_CONTEXT('RIP_CTX', 'USER_ID');
    BEGIN
        IF v_hex IS NULL THEN
            RETURN NULL;
        END IF;
        RETURN HEXTORAW(v_hex);
    END get_user_id;

    FUNCTION get_role RETURN VARCHAR2
    IS
    BEGIN
        RETURN SYS_CONTEXT('RIP_CTX', 'ROLE');
    END get_role;
END pkg_ctx;
/

DECLARE
    e_not_granted EXCEPTION;
    PRAGMA EXCEPTION_INIT(e_not_granted, -1927);
BEGIN
    EXECUTE IMMEDIATE 'REVOKE EXECUTE ON RIP_OWNER.pkg_ctx FROM PUBLIC';
EXCEPTION
    WHEN e_not_granted THEN NULL;
END;
/
GRANT EXECUTE ON RIP_OWNER.pkg_ctx TO RIP_APP, RIP_APEX, RIP_JOBS;
