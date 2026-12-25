-- =============================================================================
-- Stage 3: Auth, Memberships, Branches, Sessions, Audit Logs, Notifications,
--          and Integration Clients + Secured Views + Least-Privilege Grants
-- Rules: AUT-01..15, DB-03, DB-05, DB-07, DB-08, TEN-02, TEN-12, SEC-03
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

DECLARE
    PROCEDURE exec_if_missing_table(p_table IN VARCHAR2, p_ddl IN CLOB) IS
        v_cnt NUMBER;
    BEGIN
        SELECT COUNT(*) INTO v_cnt FROM user_tables WHERE table_name = UPPER(p_table);
        IF v_cnt = 0 THEN
            EXECUTE IMMEDIATE p_ddl;
        END IF;
    END exec_if_missing_table;

    PROCEDURE exec_if_missing_index(p_index IN VARCHAR2, p_ddl IN CLOB) IS
        v_cnt NUMBER;
    BEGIN
        SELECT COUNT(*) INTO v_cnt FROM user_indexes WHERE index_name = UPPER(p_index);
        IF v_cnt = 0 THEN
            EXECUTE IMMEDIATE p_ddl;
        END IF;
    END exec_if_missing_index;
BEGIN
    -- 1. users (email is canonical login identifier per D-08 / OPEN-01)
    exec_if_missing_table('USERS', q'[
        CREATE TABLE RIP_OWNER.users (
            id                    RAW(16) PRIMARY KEY,
            email                 VARCHAR2(320) NOT NULL,
            full_name             NVARCHAR2(150) NOT NULL,
            password_hash         VARCHAR2(255) NOT NULL,
            is_platform_admin     NUMBER(1) DEFAULT 0 NOT NULL,
            is_active             NUMBER(1) DEFAULT 1 NOT NULL,
            must_change_password  NUMBER(1) DEFAULT 0 NOT NULL,
            failed_login_attempts NUMBER(3) DEFAULT 0 NOT NULL,
            locked_until          TIMESTAMP WITH TIME ZONE,
            last_login_at         TIMESTAMP WITH TIME ZONE,
            created_at            TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at            TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at            TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_usr_admin CHECK (is_platform_admin IN (0, 1)),
            CONSTRAINT chk_usr_active CHECK (is_active IN (0, 1)),
            CONSTRAINT chk_usr_mcp CHECK (must_change_password IN (0, 1))
        )
    ]');

    -- 2. branches
    exec_if_missing_table('BRANCHES', q'[
        CREATE TABLE RIP_OWNER.branches (
            id            RAW(16) PRIMARY KEY,
            restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            name_ar       NVARCHAR2(150) NOT NULL,
            name_en       VARCHAR2(150),
            is_active     NUMBER(1) DEFAULT 1 NOT NULL,
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at    TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_br_active CHECK (is_active IN (0, 1))
        )
    ]');

    -- 3. restaurant_memberships
    exec_if_missing_table('RESTAURANT_MEMBERSHIPS', q'[
        CREATE TABLE RIP_OWNER.restaurant_memberships (
            id            RAW(16) PRIMARY KEY,
            restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            user_id       RAW(16) NOT NULL REFERENCES RIP_OWNER.users(id),
            role          VARCHAR2(20) NOT NULL,
            is_active     NUMBER(1) DEFAULT 1 NOT NULL,
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at    TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_rm_role CHECK (role IN ('owner', 'manager', 'viewer')),
            CONSTRAINT chk_rm_active CHECK (is_active IN (0, 1)),
            CONSTRAINT uq_rm_rest_user UNIQUE (restaurant_id, user_id)
        )
    ]');

    -- 4. sessions (AUT-04, AUT-05, TEN-02, TEN-06)
    exec_if_missing_table('SESSIONS', q'[
        CREATE TABLE RIP_OWNER.sessions (
            id                   RAW(16) PRIMARY KEY,
            user_id              RAW(16) NOT NULL REFERENCES RIP_OWNER.users(id),
            active_restaurant_id RAW(16) REFERENCES RIP_OWNER.restaurants(id),
            refresh_token_hash   VARCHAR2(64) NOT NULL,
            token_family_id      RAW(16) NOT NULL,
            is_rotated           NUMBER(1) DEFAULT 0 NOT NULL,
            revoked_at           TIMESTAMP WITH TIME ZONE,
            revoke_reason        VARCHAR2(32),
            expires_at           TIMESTAMP WITH TIME ZONE NOT NULL,
            created_at           TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at           TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at           TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_sess_rotated CHECK (is_rotated IN (0, 1)),
            CONSTRAINT chk_sess_reason CHECK (
                revoke_reason IS NULL OR revoke_reason IN ('logout', 'suspended', 'reuse_detected', 'admin_revoked', 'expired')
            )
        )
    ]');

    -- 5. audit_logs (DB-05: insert-only, no UPDATE/DELETE)
    exec_if_missing_table('AUDIT_LOGS', q'[
        CREATE TABLE RIP_OWNER.audit_logs (
            id            RAW(16) PRIMARY KEY,
            restaurant_id RAW(16) REFERENCES RIP_OWNER.restaurants(id),
            actor_user_id RAW(16),
            event_type    VARCHAR2(64) NOT NULL,
            target_type   VARCHAR2(64),
            target_id     VARCHAR2(64),
            metadata_json CLOB,
            request_id    VARCHAR2(64) NOT NULL,
            ip_address    VARCHAR2(64),
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at    TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_al_json CHECK (metadata_json IS NULL OR metadata_json IS JSON)
        )
    ]');

    -- 6. notifications (ARC-07, UX-06)
    exec_if_missing_table('NOTIFICATIONS', q'[
        CREATE TABLE RIP_OWNER.notifications (
            id            RAW(16) PRIMARY KEY,
            restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            user_id       RAW(16) REFERENCES RIP_OWNER.users(id),
            category      VARCHAR2(40) NOT NULL,
            title_ar      NVARCHAR2(200) NOT NULL,
            body_ar       NVARCHAR2(500) NOT NULL,
            title_en      VARCHAR2(200),
            body_en       VARCHAR2(500),
            read_at       TIMESTAMP WITH TIME ZONE,
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at    TIMESTAMP WITH TIME ZONE
        )
    ]');

    -- 7. integration_clients (AUT-15)
    exec_if_missing_table('INTEGRATION_CLIENTS', q'[
        CREATE TABLE RIP_OWNER.integration_clients (
            id            RAW(16) PRIMARY KEY,
            restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            name          NVARCHAR2(120) NOT NULL,
            key_prefix    VARCHAR2(16) NOT NULL,
            key_hash      VARCHAR2(64) NOT NULL,
            scopes_json   CLOB NOT NULL,
            is_active     NUMBER(1) DEFAULT 1 NOT NULL,
            revoked_at    TIMESTAMP WITH TIME ZONE,
            last_used_at  TIMESTAMP WITH TIME ZONE,
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at    TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_ic_scopes CHECK (scopes_json IS JSON),
            CONSTRAINT chk_ic_active CHECK (is_active IN (0, 1))
        )
    ]');

    -- Indexes
    exec_if_missing_index('UQ_USERS_EMAIL_ACTIVE',
        'CREATE UNIQUE INDEX RIP_OWNER.uq_users_email_active ON RIP_OWNER.users (CASE WHEN deleted_at IS NULL THEN LOWER(email) ELSE NULL END)');
    exec_if_missing_index('IDX_BR_REST',
        'CREATE INDEX RIP_OWNER.idx_br_rest ON RIP_OWNER.branches (restaurant_id)');
    exec_if_missing_index('IDX_RM_USER',
        'CREATE INDEX RIP_OWNER.idx_rm_user ON RIP_OWNER.restaurant_memberships (user_id, is_active)');
    exec_if_missing_index('IDX_SESS_USER',
        'CREATE INDEX RIP_OWNER.idx_sess_user ON RIP_OWNER.sessions (user_id, revoked_at)');
    exec_if_missing_index('IDX_SESS_FAMILY',
        'CREATE INDEX RIP_OWNER.idx_sess_family ON RIP_OWNER.sessions (token_family_id)');
    exec_if_missing_index('IDX_SESS_RHASH',
        'CREATE INDEX RIP_OWNER.idx_sess_rhash ON RIP_OWNER.sessions (refresh_token_hash)');
    exec_if_missing_index('IDX_AL_REST_CREATED',
        'CREATE INDEX RIP_OWNER.idx_al_rest_created ON RIP_OWNER.audit_logs (restaurant_id, created_at DESC)');
    exec_if_missing_index('IDX_NOTIF_REST_READ',
        'CREATE INDEX RIP_OWNER.idx_notif_rest_read ON RIP_OWNER.notifications (restaurant_id, read_at, created_at DESC)');
    exec_if_missing_index('IDX_IC_KEY_HASH',
        'CREATE UNIQUE INDEX RIP_OWNER.idx_ic_key_hash ON RIP_OWNER.integration_clients (key_hash)');
END;
/

-- Immutable audit_logs trigger (DB-05)
CREATE OR REPLACE TRIGGER RIP_OWNER.trg_audit_logs_immutable
BEFORE UPDATE OR DELETE ON RIP_OWNER.audit_logs
FOR EACH ROW
BEGIN
    RAISE_APPLICATION_ERROR(-20405, 'IMMUTABLE_AUDIT_LOG: audit_logs is insert-only (DB-05).');
END;
/

-- Secured Views for Stage 3 tenant tables (DB-08, TEN-04)
CREATE OR REPLACE VIEW RIP_OWNER.v_branches AS
SELECT id, restaurant_id, name_ar, name_en, is_active, created_at, updated_at, deleted_at
FROM RIP_OWNER.branches
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_restaurant_memberships AS
SELECT id, restaurant_id, user_id, role, is_active, created_at, updated_at, deleted_at
FROM RIP_OWNER.restaurant_memberships
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_notifications AS
SELECT id, restaurant_id, user_id, category, title_ar, body_ar, title_en, body_en,
       read_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.notifications
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_integration_clients AS
SELECT id, restaurant_id, name, key_prefix, key_hash, scopes_json, is_active,
       revoked_at, last_used_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.integration_clients
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_audit_logs AS
SELECT id, restaurant_id, actor_user_id, event_type, target_type, target_id,
       metadata_json, request_id, ip_address, created_at, updated_at, deleted_at
FROM RIP_OWNER.audit_logs
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
WITH CHECK OPTION;

-- Restricted platform views (TEN-12: NEVER expose password_hash; platform audit only)
CREATE OR REPLACE VIEW RIP_OWNER.v_admin_users AS
SELECT id, email, full_name, is_platform_admin, is_active, must_change_password,
       last_login_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.users
WHERE deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_admin_audit_logs AS
SELECT id, restaurant_id, actor_user_id, event_type, target_type, target_id,
       metadata_json, request_id, ip_address, created_at, updated_at, deleted_at
FROM RIP_OWNER.audit_logs
WHERE restaurant_id IS NULL
WITH CHECK OPTION;

-- Least-Privilege Grants
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_branches TO RIP_APP, RIP_APEX, RIP_JOBS;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_restaurant_memberships TO RIP_APP, RIP_APEX, RIP_JOBS;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_notifications TO RIP_APP, RIP_APEX, RIP_JOBS;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_integration_clients TO RIP_APP, RIP_APEX, RIP_JOBS;
GRANT SELECT, INSERT ON RIP_OWNER.v_audit_logs TO RIP_APP, RIP_APEX, RIP_JOBS;

GRANT SELECT ON RIP_OWNER.v_admin_users TO RIP_ADMIN;
GRANT SELECT, INSERT ON RIP_OWNER.v_admin_audit_logs TO RIP_ADMIN;
