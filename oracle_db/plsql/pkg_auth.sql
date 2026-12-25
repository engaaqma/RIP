-- =============================================================================
-- Stage 3: pkg_auth — Complete FastAPI Identity, Session, Membership, and
--          Integration Key Package (AUTHID DEFINER, granted ONLY to RIP_APP)
-- Rules: DB-03, DB-06, DB-07, TEN-02, TEN-06, TEN-12, AUT-01..15
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_OWNER.pkg_auth
    AUTHID DEFINER
AS
    PROCEDURE get_login_candidate(
        p_email                 IN  VARCHAR2,
        p_user_id               OUT RAW,
        p_full_name             OUT NVARCHAR2,
        p_password_hash         OUT VARCHAR2,
        p_is_platform_admin     OUT NUMBER,
        p_is_active             OUT NUMBER,
        p_must_change_password  OUT NUMBER,
        p_failed_attempts       OUT NUMBER,
        p_locked_until          OUT TIMESTAMP WITH TIME ZONE,
        p_found                 OUT NUMBER
    );

    PROCEDURE record_login_failure(
        p_user_id         IN RAW,
        p_failed_attempts IN NUMBER,
        p_locked_until    IN TIMESTAMP WITH TIME ZONE
    );

    PROCEDURE record_login_success(
        p_user_id IN RAW
    );

    PROCEDURE update_password_hash(
        p_user_id       IN RAW,
        p_password_hash IN VARCHAR2
    );

    PROCEDURE get_user_memberships(
        p_user_id IN  RAW,
        p_cursor  OUT SYS_REFCURSOR
    );

    PROCEDURE create_session(
        p_session_id           IN RAW,
        p_user_id              IN RAW,
        p_active_restaurant_id IN RAW,
        p_refresh_hash         IN VARCHAR2,
        p_family_id            IN RAW,
        p_expires_at           IN TIMESTAMP WITH TIME ZONE
    );

    PROCEDURE get_refresh_session(
        p_refresh_hash      IN  VARCHAR2,
        p_session_id        OUT RAW,
        p_user_id           OUT RAW,
        p_active_rest_id    OUT RAW,
        p_family_id         OUT RAW,
        p_is_rotated        OUT NUMBER,
        p_revoked_at        OUT TIMESTAMP WITH TIME ZONE,
        p_revoke_reason     OUT VARCHAR2,
        p_expires_at        OUT TIMESTAMP WITH TIME ZONE,
        p_is_platform_admin OUT NUMBER,
        p_user_active       OUT NUMBER,
        p_rest_status       OUT VARCHAR2,
        p_found             OUT NUMBER
    );

    PROCEDURE rotate_session(
        p_old_session_id   IN RAW,
        p_new_session_id   IN RAW,
        p_user_id          IN RAW,
        p_active_rest_id   IN RAW,
        p_new_refresh_hash IN VARCHAR2,
        p_family_id        IN RAW,
        p_expires_at       IN TIMESTAMP WITH TIME ZONE
    );

    PROCEDURE revoke_session_by_id(
        p_session_id IN RAW,
        p_reason     IN VARCHAR2
    );

    PROCEDURE revoke_token_family(
        p_token_family_id IN RAW,
        p_reason          IN VARCHAR2
    );

    PROCEDURE switch_session_restaurant(
        p_session_id        IN  RAW,
        p_user_id           IN  RAW,
        p_new_restaurant_id IN  RAW,
        p_role              OUT VARCHAR2
    );

    PROCEDURE get_session_principal(
        p_session_id        IN  RAW,
        p_user_id           OUT RAW,
        p_email             OUT VARCHAR2,
        p_full_name         OUT NVARCHAR2,
        p_is_platform_admin OUT NUMBER,
        p_active_rest_id    OUT RAW,
        p_role              OUT VARCHAR2
    );

    PROCEDURE create_restaurant_with_owner(
        p_restaurant_id IN RAW,
        p_name_ar       IN NVARCHAR2,
        p_name_en       IN VARCHAR2,
        p_timezone      IN VARCHAR2,
        p_base_currency IN VARCHAR2,
        p_cutoff_hour   IN NUMBER,
        p_owner_user_id IN RAW,
        p_owner_email   IN VARCHAR2,
        p_owner_name    IN NVARCHAR2,
        p_owner_hash    IN VARCHAR2,
        p_membership_id IN RAW,
        p_actor_user_id IN RAW,
        p_request_id    IN VARCHAR2
    );

    PROCEDURE suspend_user_and_revoke_sessions(
        p_user_id       IN RAW,
        p_actor_user_id IN RAW,
        p_request_id    IN VARCHAR2
    );

    PROCEDURE suspend_restaurant_and_revoke(
        p_restaurant_id IN RAW,
        p_actor_user_id IN RAW,
        p_request_id    IN VARCHAR2
    );

    PROCEDURE verify_integration_key(
        p_key_hash      IN  VARCHAR2,
        p_client_id     OUT RAW,
        p_restaurant_id OUT RAW,
        p_scopes_json   OUT CLOB,
        p_is_active     OUT NUMBER,
        p_revoked_at    OUT TIMESTAMP WITH TIME ZONE,
        p_rest_status   OUT VARCHAR2,
        p_found         OUT NUMBER
    );

    PROCEDURE insert_audit_log(
        p_restaurant_id IN RAW,
        p_actor_user_id IN RAW,
        p_event_type    IN VARCHAR2,
        p_target_type   IN VARCHAR2,
        p_target_id     IN VARCHAR2,
        p_metadata_json IN CLOB,
        p_request_id    IN VARCHAR2,
        p_ip_address    IN VARCHAR2
    );

    PROCEDURE get_platform_audit_logs(
        p_limit  IN  NUMBER,
        p_offset IN  NUMBER,
        p_cursor OUT SYS_REFCURSOR
    );
END pkg_auth;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_auth
AS
    PROCEDURE assert_app_caller IS
    BEGIN
        IF SYS_CONTEXT('USERENV', 'SESSION_USER') NOT IN ('RIP_APP', 'RIP_OWNER') THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: Restricted to RIP_APP.');
        END IF;
    END assert_app_caller;

    PROCEDURE get_login_candidate(
        p_email                 IN  VARCHAR2,
        p_user_id               OUT RAW,
        p_full_name             OUT NVARCHAR2,
        p_password_hash         OUT VARCHAR2,
        p_is_platform_admin     OUT NUMBER,
        p_is_active             OUT NUMBER,
        p_must_change_password  OUT NUMBER,
        p_failed_attempts       OUT NUMBER,
        p_locked_until          OUT TIMESTAMP WITH TIME ZONE,
        p_found                 OUT NUMBER
    ) IS
    BEGIN
        assert_app_caller;
        p_found := 0;
        SELECT id, full_name, password_hash, is_platform_admin, is_active,
               must_change_password, failed_login_attempts, locked_until
        INTO p_user_id, p_full_name, p_password_hash, p_is_platform_admin, p_is_active,
             p_must_change_password, p_failed_attempts, p_locked_until
        FROM RIP_OWNER.users
        WHERE LOWER(email) = LOWER(TRIM(p_email))
          AND deleted_at IS NULL;
        p_found := 1;
    EXCEPTION
        WHEN NO_DATA_FOUND THEN
            p_found := 0;
    END get_login_candidate;

    PROCEDURE record_login_failure(
        p_user_id         IN RAW,
        p_failed_attempts IN NUMBER,
        p_locked_until    IN TIMESTAMP WITH TIME ZONE
    ) IS
    BEGIN
        assert_app_caller;
        UPDATE RIP_OWNER.users
        SET failed_login_attempts = p_failed_attempts,
            locked_until          = p_locked_until,
            updated_at            = SYSTIMESTAMP
        WHERE id = p_user_id;
    END record_login_failure;

    PROCEDURE record_login_success(p_user_id IN RAW) IS
    BEGIN
        assert_app_caller;
        UPDATE RIP_OWNER.users
        SET failed_login_attempts = 0,
            locked_until          = NULL,
            last_login_at         = SYSTIMESTAMP,
            updated_at            = SYSTIMESTAMP
        WHERE id = p_user_id;
    END record_login_success;

    PROCEDURE update_password_hash(
        p_user_id       IN RAW,
        p_password_hash IN VARCHAR2
    ) IS
    BEGIN
        assert_app_caller;
        UPDATE RIP_OWNER.users
        SET password_hash        = p_password_hash,
            must_change_password = 0,
            updated_at           = SYSTIMESTAMP
        WHERE id = p_user_id
          AND deleted_at IS NULL;
    END update_password_hash;

    PROCEDURE get_user_memberships(
        p_user_id IN  RAW,
        p_cursor  OUT SYS_REFCURSOR
    ) IS
    BEGIN
        assert_app_caller;
        OPEN p_cursor FOR
            SELECT m.restaurant_id, r.name_ar, r.name_en, m.role, r.status
            FROM RIP_OWNER.restaurant_memberships m
            JOIN RIP_OWNER.restaurants r ON r.id = m.restaurant_id
            WHERE m.user_id = p_user_id
              AND m.is_active = 1
              AND m.deleted_at IS NULL
              AND r.deleted_at IS NULL
            ORDER BY m.created_at ASC;
    END get_user_memberships;

    PROCEDURE create_session(
        p_session_id           IN RAW,
        p_user_id              IN RAW,
        p_active_restaurant_id IN RAW,
        p_refresh_hash         IN VARCHAR2,
        p_family_id            IN RAW,
        p_expires_at           IN TIMESTAMP WITH TIME ZONE
    ) IS
    BEGIN
        assert_app_caller;
        INSERT INTO RIP_OWNER.sessions (
            id, user_id, active_restaurant_id, refresh_token_hash,
            token_family_id, is_rotated, expires_at
        ) VALUES (
            p_session_id, p_user_id, p_active_restaurant_id, p_refresh_hash,
            p_family_id, 0, p_expires_at
        );
    END create_session;

    PROCEDURE get_refresh_session(
        p_refresh_hash      IN  VARCHAR2,
        p_session_id        OUT RAW,
        p_user_id           OUT RAW,
        p_active_rest_id    OUT RAW,
        p_family_id         OUT RAW,
        p_is_rotated        OUT NUMBER,
        p_revoked_at        OUT TIMESTAMP WITH TIME ZONE,
        p_revoke_reason     OUT VARCHAR2,
        p_expires_at        OUT TIMESTAMP WITH TIME ZONE,
        p_is_platform_admin OUT NUMBER,
        p_user_active       OUT NUMBER,
        p_rest_status       OUT VARCHAR2,
        p_found             OUT NUMBER
    ) IS
    BEGIN
        assert_app_caller;
        p_found := 0;
        SELECT s.id, s.user_id, s.active_restaurant_id, s.token_family_id,
               s.is_rotated, s.revoked_at, s.revoke_reason, s.expires_at,
               u.is_platform_admin, u.is_active, r.status
        INTO p_session_id, p_user_id, p_active_rest_id, p_family_id,
             p_is_rotated, p_revoked_at, p_revoke_reason, p_expires_at,
             p_is_platform_admin, p_user_active, p_rest_status
        FROM RIP_OWNER.sessions s
        JOIN RIP_OWNER.users u ON u.id = s.user_id
        LEFT JOIN RIP_OWNER.restaurants r ON r.id = s.active_restaurant_id
        WHERE s.refresh_token_hash = p_refresh_hash
          AND s.deleted_at IS NULL;
        p_found := 1;
    EXCEPTION
        WHEN NO_DATA_FOUND THEN
            p_found := 0;
    END get_refresh_session;

    PROCEDURE rotate_session(
        p_old_session_id   IN RAW,
        p_new_session_id   IN RAW,
        p_user_id          IN RAW,
        p_active_rest_id   IN RAW,
        p_new_refresh_hash IN VARCHAR2,
        p_family_id        IN RAW,
        p_expires_at       IN TIMESTAMP WITH TIME ZONE
    ) IS
    BEGIN
        assert_app_caller;
        UPDATE RIP_OWNER.sessions
        SET is_rotated = 1,
            revoked_at = SYSTIMESTAMP,
            revoke_reason = 'logout',
            updated_at = SYSTIMESTAMP
        WHERE id = p_old_session_id;

        INSERT INTO RIP_OWNER.sessions (
            id, user_id, active_restaurant_id, refresh_token_hash,
            token_family_id, is_rotated, expires_at
        ) VALUES (
            p_new_session_id, p_user_id, p_active_rest_id, p_new_refresh_hash,
            p_family_id, 0, p_expires_at
        );
    END rotate_session;

    PROCEDURE revoke_session_by_id(
        p_session_id IN RAW,
        p_reason     IN VARCHAR2
    ) IS
    BEGIN
        assert_app_caller;
        UPDATE RIP_OWNER.sessions
        SET revoked_at    = SYSTIMESTAMP,
            revoke_reason = p_reason,
            updated_at    = SYSTIMESTAMP
        WHERE id = p_session_id
          AND revoked_at IS NULL;
    END revoke_session_by_id;

    PROCEDURE revoke_token_family(
        p_token_family_id IN RAW,
        p_reason          IN VARCHAR2
    ) IS
    BEGIN
        assert_app_caller;
        UPDATE RIP_OWNER.sessions
        SET revoked_at    = SYSTIMESTAMP,
            revoke_reason = p_reason,
            updated_at    = SYSTIMESTAMP
        WHERE token_family_id = p_token_family_id
          AND revoked_at IS NULL;
    END revoke_token_family;

    PROCEDURE switch_session_restaurant(
        p_session_id        IN  RAW,
        p_user_id           IN  RAW,
        p_new_restaurant_id IN  RAW,
        p_role              OUT VARCHAR2
    ) IS
        v_status VARCHAR2(20);
    BEGIN
        assert_app_caller;
        SELECT m.role, r.status
        INTO p_role, v_status
        FROM RIP_OWNER.restaurant_memberships m
        JOIN RIP_OWNER.restaurants r ON r.id = m.restaurant_id
        WHERE m.user_id = p_user_id
          AND m.restaurant_id = p_new_restaurant_id
          AND m.is_active = 1
          AND m.deleted_at IS NULL
          AND r.deleted_at IS NULL;

        IF v_status = 'suspended' THEN
            RAISE_APPLICATION_ERROR(-20403, 'ACCOUNT_SUSPENDED: Restaurant is suspended.');
        END IF;

        UPDATE RIP_OWNER.sessions
        SET active_restaurant_id = p_new_restaurant_id,
            updated_at           = SYSTIMESTAMP
        WHERE id = p_session_id
          AND user_id = p_user_id
          AND revoked_at IS NULL;
    EXCEPTION
        WHEN NO_DATA_FOUND THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: No active membership for target restaurant.');
    END switch_session_restaurant;

    PROCEDURE get_session_principal(
        p_session_id        IN  RAW,
        p_user_id           OUT RAW,
        p_email             OUT VARCHAR2,
        p_full_name         OUT NVARCHAR2,
        p_is_platform_admin OUT NUMBER,
        p_active_rest_id    OUT RAW,
        p_role              OUT VARCHAR2
    ) IS
    BEGIN
        assert_app_caller;
        SELECT u.id, u.email, u.full_name, u.is_platform_admin, s.active_restaurant_id,
               CASE WHEN u.is_platform_admin = 1 THEN 'platform_admin' ELSE m.role END
        INTO p_user_id, p_email, p_full_name, p_is_platform_admin, p_active_rest_id, p_role
        FROM RIP_OWNER.sessions s
        JOIN RIP_OWNER.users u ON u.id = s.user_id
        LEFT JOIN RIP_OWNER.restaurant_memberships m
          ON m.user_id = u.id AND m.restaurant_id = s.active_restaurant_id AND m.deleted_at IS NULL
        WHERE s.id = p_session_id;
    END get_session_principal;

    PROCEDURE create_restaurant_with_owner(
        p_restaurant_id IN RAW,
        p_name_ar       IN NVARCHAR2,
        p_name_en       IN VARCHAR2,
        p_timezone      IN VARCHAR2,
        p_base_currency IN VARCHAR2,
        p_cutoff_hour   IN NUMBER,
        p_owner_user_id IN RAW,
        p_owner_email   IN VARCHAR2,
        p_owner_name    IN NVARCHAR2,
        p_owner_hash    IN VARCHAR2,
        p_membership_id IN RAW,
        p_actor_user_id IN RAW,
        p_request_id    IN VARCHAR2
    ) IS
    BEGIN
        assert_app_caller;
        INSERT INTO RIP_OWNER.restaurants (
            id, name_ar, name_en, timezone, business_day_cutoff_hour, base_currency, status
        ) VALUES (
            p_restaurant_id, p_name_ar, p_name_en, p_timezone, p_cutoff_hour, p_base_currency, 'active'
        );

        INSERT INTO RIP_OWNER.users (
            id, email, full_name, password_hash, is_platform_admin, is_active, must_change_password
        ) VALUES (
            p_owner_user_id, LOWER(TRIM(p_owner_email)), p_owner_name, p_owner_hash, 0, 1, 1
        );

        INSERT INTO RIP_OWNER.restaurant_memberships (
            id, restaurant_id, user_id, role, is_active
        ) VALUES (
            p_membership_id, p_restaurant_id, p_owner_user_id, 'owner', 1
        );

        INSERT INTO RIP_OWNER.audit_logs (
            id, restaurant_id, actor_user_id, event_type, target_type, target_id, request_id
        ) VALUES (
            RIP_OWNER.pkg_ids.new_id(), p_restaurant_id, p_actor_user_id, 'RESTAURANT_CREATED',
            'restaurant', RAWTOHEX(p_restaurant_id), p_request_id
        );
    END create_restaurant_with_owner;

    PROCEDURE suspend_user_and_revoke_sessions(
        p_user_id       IN RAW,
        p_actor_user_id IN RAW,
        p_request_id    IN VARCHAR2
    ) IS
    BEGIN
        assert_app_caller;
        UPDATE RIP_OWNER.users
        SET is_active  = 0,
            updated_at = SYSTIMESTAMP
        WHERE id = p_user_id
          AND deleted_at IS NULL;

        UPDATE RIP_OWNER.sessions
        SET revoked_at    = SYSTIMESTAMP,
            revoke_reason = 'suspended',
            updated_at    = SYSTIMESTAMP
        WHERE user_id = p_user_id
          AND revoked_at IS NULL;

        INSERT INTO RIP_OWNER.audit_logs (
            id, restaurant_id, actor_user_id, event_type, target_type, target_id, request_id
        ) VALUES (
            RIP_OWNER.pkg_ids.new_id(), NULL, p_actor_user_id, 'USER_SUSPENDED',
            'user', RAWTOHEX(p_user_id), p_request_id
        );
    END suspend_user_and_revoke_sessions;

    PROCEDURE suspend_restaurant_and_revoke(
        p_restaurant_id IN RAW,
        p_actor_user_id IN RAW,
        p_request_id    IN VARCHAR2
    ) IS
    BEGIN
        assert_app_caller;
        UPDATE RIP_OWNER.restaurants
        SET status       = 'suspended',
            suspended_at = SYSTIMESTAMP,
            updated_at   = SYSTIMESTAMP
        WHERE id = p_restaurant_id
          AND deleted_at IS NULL;

        UPDATE RIP_OWNER.sessions
        SET revoked_at    = SYSTIMESTAMP,
            revoke_reason = 'suspended',
            updated_at    = SYSTIMESTAMP
        WHERE active_restaurant_id = p_restaurant_id
          AND revoked_at IS NULL;

        INSERT INTO RIP_OWNER.audit_logs (
            id, restaurant_id, actor_user_id, event_type, target_type, target_id, request_id
        ) VALUES (
            RIP_OWNER.pkg_ids.new_id(), p_restaurant_id, p_actor_user_id, 'RESTAURANT_SUSPENDED',
            'restaurant', RAWTOHEX(p_restaurant_id), p_request_id
        );
    END suspend_restaurant_and_revoke;

    PROCEDURE verify_integration_key(
        p_key_hash      IN  VARCHAR2,
        p_client_id     OUT RAW,
        p_restaurant_id OUT RAW,
        p_scopes_json   OUT CLOB,
        p_is_active     OUT NUMBER,
        p_revoked_at    OUT TIMESTAMP WITH TIME ZONE,
        p_rest_status   OUT VARCHAR2,
        p_found         OUT NUMBER
    ) IS
    BEGIN
        assert_app_caller;
        p_found := 0;
        SELECT ic.id, ic.restaurant_id, ic.scopes_json, ic.is_active, ic.revoked_at, r.status
        INTO p_client_id, p_restaurant_id, p_scopes_json, p_is_active, p_revoked_at, p_rest_status
        FROM RIP_OWNER.integration_clients ic
        JOIN RIP_OWNER.restaurants r ON r.id = ic.restaurant_id
        WHERE ic.key_hash = p_key_hash
          AND ic.deleted_at IS NULL
          AND r.deleted_at IS NULL;
        UPDATE RIP_OWNER.integration_clients
        SET last_used_at = SYSTIMESTAMP,
            updated_at   = SYSTIMESTAMP
        WHERE id = p_client_id;
        p_found := 1;
    EXCEPTION
        WHEN NO_DATA_FOUND THEN
            p_found := 0;
    END verify_integration_key;

    PROCEDURE insert_audit_log(
        p_restaurant_id IN RAW,
        p_actor_user_id IN RAW,
        p_event_type    IN VARCHAR2,
        p_target_type   IN VARCHAR2,
        p_target_id     IN VARCHAR2,
        p_metadata_json IN CLOB,
        p_request_id    IN VARCHAR2,
        p_ip_address    IN VARCHAR2
    ) IS
    BEGIN
        assert_app_caller;
        INSERT INTO RIP_OWNER.audit_logs (
            id, restaurant_id, actor_user_id, event_type, target_type,
            target_id, metadata_json, request_id, ip_address
        ) VALUES (
            RIP_OWNER.pkg_ids.new_id(), p_restaurant_id, p_actor_user_id, p_event_type,
            p_target_type, p_target_id, p_metadata_json, p_request_id, p_ip_address
        );
    END insert_audit_log;

    PROCEDURE get_platform_audit_logs(
        p_limit  IN  NUMBER,
        p_offset IN  NUMBER,
        p_cursor OUT SYS_REFCURSOR
    ) IS
    BEGIN
        assert_app_caller;
        IF SYS_CONTEXT('RIP_CTX', 'ROLE') != 'platform_admin'
           OR SYS_CONTEXT('RIP_CTX', 'ROLE') IS NULL THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: Platform admin context required.');
        END IF;

        OPEN p_cursor FOR
            SELECT id, restaurant_id, actor_user_id, event_type,
                   target_type, target_id, request_id, created_at
            FROM RIP_OWNER.audit_logs
            WHERE restaurant_id IS NULL
            ORDER BY created_at DESC
            OFFSET p_offset ROWS FETCH NEXT p_limit ROWS ONLY;
    END get_platform_audit_logs;
END pkg_auth;
/

DECLARE
    e_not_granted EXCEPTION;
    PRAGMA EXCEPTION_INIT(e_not_granted, -1927);
BEGIN
    EXECUTE IMMEDIATE 'REVOKE EXECUTE ON RIP_OWNER.pkg_auth FROM PUBLIC';
EXCEPTION
    WHEN e_not_granted THEN NULL;
END;
/
GRANT EXECUTE ON RIP_OWNER.pkg_auth TO RIP_APP;
