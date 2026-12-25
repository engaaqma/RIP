-- =============================================================================
-- Stage 2: Oracle Accounts, Password Profile, and Least-Privilege Grants
-- Rules: DB-01, DB-02, DB-03, DB-04, DB-07, Section 3.1
-- Run as SYSDBA on FREEPDB1. Passwords MUST be supplied via environment/defines,
-- never hardcoded defaults (DB-04).
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

DEFINE P_OWNER_PWD = "&1"
DEFINE P_APP_PWD   = "&2"
DEFINE P_APEX_PWD  = "&3"
DEFINE P_ADMIN_PWD = "&4"
DEFINE P_JOBS_PWD  = "&5"

-- 1. Password Profile (DB-04)
DECLARE
    v_cnt NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_cnt FROM dba_profiles WHERE profile = 'RIP_PWD_PROFILE';
    IF v_cnt = 0 THEN
        EXECUTE IMMEDIATE '
            CREATE PROFILE RIP_PWD_PROFILE LIMIT
                FAILED_LOGIN_ATTEMPTS 5
                PASSWORD_LOCK_TIME 1/24
                PASSWORD_LIFE_TIME 90
                PASSWORD_GRACE_TIME 7
                PASSWORD_REUSE_TIME 365
                PASSWORD_REUSE_MAX 5
        ';
    END IF;
END;
/

-- 2. Helper block to create schemas idempotently
DECLARE
    PROCEDURE ensure_user(
        p_username IN VARCHAR2,
        p_password IN VARCHAR2,
        p_quota    IN VARCHAR2
    ) IS
        v_cnt NUMBER;
    BEGIN
        SELECT COUNT(*) INTO v_cnt FROM dba_users WHERE username = UPPER(p_username);
        IF v_cnt = 0 THEN
            EXECUTE IMMEDIATE
                'CREATE USER ' || DBMS_ASSERT.SIMPLE_SQL_NAME(p_username) ||
                ' IDENTIFIED BY "' || REPLACE(p_password, '"', '') || '"' ||
                ' DEFAULT TABLESPACE USERS TEMPORARY TABLESPACE TEMP' ||
                ' QUOTA ' || p_quota || ' ON USERS' ||
                ' PROFILE RIP_PWD_PROFILE';
        END IF;
    END ensure_user;
BEGIN
    ensure_user('RIP_OWNER', '&P_OWNER_PWD', 'UNLIMITED');
    ensure_user('RIP_APP',   '&P_APP_PWD',   '0');
    ensure_user('RIP_APEX',  '&P_APEX_PWD',  '0');
    ensure_user('RIP_ADMIN', '&P_ADMIN_PWD', '0');
    ensure_user('RIP_JOBS',  '&P_JOBS_PWD',  '0');
END;
/

-- 3. RIP_OWNER privileges (Migration & DDL owner ONLY — never used at runtime)
GRANT CREATE SESSION, CREATE TABLE, CREATE VIEW, CREATE PROCEDURE,
      CREATE SEQUENCE, CREATE TRIGGER, CREATE ANY CONTEXT, DROP ANY CONTEXT, CREATE JOB
    TO RIP_OWNER;

-- 4. Operational accounts: ONLY CREATE SESSION (DB-01, DB-02, DB-03)
-- Explicitly NO DBA, NO EXEMPT ACCESS POLICY, NO CREATE/DROP/ALTER ANY, NO CREATE TABLE.
GRANT CREATE SESSION TO RIP_APP;
GRANT CREATE SESSION TO RIP_APEX;
GRANT CREATE SESSION TO RIP_ADMIN;
GRANT CREATE SESSION TO RIP_JOBS;

-- Note: Object-level GRANTs (EXECUTE on Packages, DML on Secured Views)
-- are applied by RIP_OWNER in 02_views_indexes.sql and PL/SQL scripts.
UNDEFINE P_OWNER_PWD P_APP_PWD P_APEX_PWD P_ADMIN_PWD P_JOBS_PWD
