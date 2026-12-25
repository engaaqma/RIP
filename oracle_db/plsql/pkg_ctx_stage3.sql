-- =============================================================================
-- Stage 3: pkg_ctx Session Validation Upgrade + pkg_auth (FastAPI Identity Bridge)
-- Rules: TEN-02, TEN-06, TEN-12, AUT-01, AUT-04, AUT-05, AUT-06, AUT-09, DB-06
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_ctx
AS
    PROCEDURE set_tenant(p_session_id IN RAW)
    IS
        v_user_id        RAW(16);
        v_rest_id        RAW(16);
        v_revoked_at     TIMESTAMP WITH TIME ZONE;
        v_revoke_reason  VARCHAR2(32);
        v_expires_at     TIMESTAMP WITH TIME ZONE;
        v_is_admin       NUMBER(1);
        v_user_active    NUMBER(1);
        v_user_deleted   TIMESTAMP WITH TIME ZONE;
        v_rest_status    VARCHAR2(20);
        v_rest_deleted   TIMESTAMP WITH TIME ZONE;
        v_role           VARCHAR2(20);
        v_mem_active     NUMBER(1);
        v_mem_deleted    TIMESTAMP WITH TIME ZONE;
    BEGIN
        clear_tenant;

        IF p_session_id IS NULL THEN
            RAISE_APPLICATION_ERROR(-20401, 'UNAUTHORIZED: Session ID is required.');
        END IF;

        SELECT s.user_id, s.active_restaurant_id, s.revoked_at, s.revoke_reason, s.expires_at,
               u.is_platform_admin, u.is_active, u.deleted_at
        INTO v_user_id, v_rest_id, v_revoked_at, v_revoke_reason, v_expires_at,
             v_is_admin, v_user_active, v_user_deleted
        FROM RIP_OWNER.sessions s
        JOIN RIP_OWNER.users u ON u.id = s.user_id
        WHERE s.id = p_session_id
          AND s.deleted_at IS NULL;

        IF v_revoked_at IS NOT NULL THEN
            IF v_revoke_reason = 'suspended' THEN
                RAISE_APPLICATION_ERROR(-20403, 'ACCOUNT_SUSPENDED: Account or restaurant suspended.');
            END IF;
            RAISE_APPLICATION_ERROR(-20401, 'SESSION_REVOKED: Session is no longer active.');
        END IF;

        IF v_expires_at <= SYSTIMESTAMP THEN
            RAISE_APPLICATION_ERROR(-20401, 'SESSION_EXPIRED: Session has expired.');
        END IF;

        IF v_user_deleted IS NOT NULL OR v_user_active != 1 THEN
            RAISE_APPLICATION_ERROR(-20403, 'ACCOUNT_SUSPENDED: User account is disabled.');
        END IF;

        -- Platform admin has no tenant restaurant context (TEN-07)
        IF v_is_admin = 1 THEN
            DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'USER_ID', RAWTOHEX(v_user_id));
            DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'ROLE', 'platform_admin');
            DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'SESSION_ID', RAWTOHEX(p_session_id));
            RETURN;
        END IF;

        IF v_rest_id IS NULL THEN
            RAISE_APPLICATION_ERROR(-20403, 'NO_ACTIVE_RESTAURANT: No active restaurant selected.');
        END IF;

        SELECT r.status, r.deleted_at, m.role, m.is_active, m.deleted_at
        INTO v_rest_status, v_rest_deleted, v_role, v_mem_active, v_mem_deleted
        FROM RIP_OWNER.restaurants r
        JOIN RIP_OWNER.restaurant_memberships m
          ON m.restaurant_id = r.id AND m.user_id = v_user_id
        WHERE r.id = v_rest_id;

        IF v_rest_deleted IS NOT NULL OR v_rest_status = 'suspended' THEN
            RAISE_APPLICATION_ERROR(-20403, 'ACCOUNT_SUSPENDED: Restaurant is suspended.');
        END IF;

        IF v_mem_deleted IS NOT NULL OR v_mem_active != 1 THEN
            RAISE_APPLICATION_ERROR(-20403, 'MEMBERSHIP_INACTIVE: Restaurant membership is inactive.');
        END IF;

        DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'RESTAURANT_ID', RAWTOHEX(v_rest_id));
        DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'USER_ID', RAWTOHEX(v_user_id));
        DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'ROLE', v_role);
        DBMS_SESSION.SET_CONTEXT('RIP_CTX', 'SESSION_ID', RAWTOHEX(p_session_id));
    EXCEPTION
        WHEN NO_DATA_FOUND THEN
            clear_tenant;
            RAISE_APPLICATION_ERROR(-20401, 'UNAUTHORIZED: Invalid session or membership.');
        WHEN OTHERS THEN
            clear_tenant;
            RAISE;
    END set_tenant;

    PROCEDURE set_job_tenant(p_restaurant_id IN RAW)
    IS
        v_status     VARCHAR2(20);
        v_deleted_at TIMESTAMP WITH TIME ZONE;
    BEGIN
        clear_tenant;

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
        IF v_hex IS NULL THEN RETURN NULL; END IF;
        RETURN HEXTORAW(v_hex);
    END get_restaurant_id;

    FUNCTION get_user_id RETURN RAW
    IS
        v_hex VARCHAR2(32) := SYS_CONTEXT('RIP_CTX', 'USER_ID');
    BEGIN
        IF v_hex IS NULL THEN RETURN NULL; END IF;
        RETURN HEXTORAW(v_hex);
    END get_user_id;

    FUNCTION get_role RETURN VARCHAR2
    IS
    BEGIN
        RETURN SYS_CONTEXT('RIP_CTX', 'ROLE');
    END get_role;
END pkg_ctx;
/
