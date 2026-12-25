-- =============================================================================
-- Stage 2: pkg_inventory_alerts — Low-Stock Alert Engine & DBMS_SCHEDULER Job
-- Rules: DB-12, TEN-03, TEN-05, UX-06 (24h anti-spam cooldown), DB-06, DB-07
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_OWNER.pkg_inventory_alerts
    AUTHID DEFINER
AS
    PROCEDURE scan_tenant_alerts(
        p_restaurant_id IN RAW,
        p_triggered_cnt OUT NUMBER
    );

    PROCEDURE run_all_tenants;
END pkg_inventory_alerts;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_inventory_alerts
AS
    PROCEDURE scan_tenant_alerts(
        p_restaurant_id IN RAW,
        p_triggered_cnt OUT NUMBER
    )
    IS
        v_now TIMESTAMP WITH TIME ZONE := SYSTIMESTAMP AT TIME ZONE 'UTC';
    BEGIN
        p_triggered_cnt := 0;

        IF SYS_CONTEXT('USERENV', 'SESSION_USER') NOT IN ('RIP_JOBS', 'RIP_OWNER') THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: Restricted to RIP_JOBS.');
        END IF;

        RIP_OWNER.pkg_ctx.set_job_tenant(p_restaurant_id);

        -- Clear alert_active when stock rises above threshold (UX-06 reset rule)
        UPDATE RIP_OWNER.v_inventory
        SET alert_active = 0,
            updated_at   = v_now
        WHERE alert_active = 1
          AND current_qty > reorder_threshold;

        -- Trigger alerts when current_qty <= reorder_threshold and cooldown >= 24h (UX-06)
        UPDATE RIP_OWNER.v_inventory
        SET alert_active    = 1,
            last_alerted_at = v_now,
            updated_at      = v_now
        WHERE reorder_threshold > 0
          AND current_qty <= reorder_threshold
          AND (
              last_alerted_at IS NULL
              OR last_alerted_at <= v_now - INTERVAL '24' HOUR
          )
          AND alert_active = 0;

        p_triggered_cnt := SQL%ROWCOUNT;

        RIP_OWNER.pkg_ctx.clear_tenant;
    EXCEPTION
        WHEN OTHERS THEN
            RIP_OWNER.pkg_ctx.clear_tenant;
            RAISE;
    END scan_tenant_alerts;

    PROCEDURE run_all_tenants
    IS
        v_cur       SYS_REFCURSOR;
        v_rest_id   RAW(16);
        v_triggered NUMBER;
    BEGIN
        IF SYS_CONTEXT('USERENV', 'SESSION_USER') NOT IN ('RIP_JOBS', 'RIP_OWNER') THEN
            RAISE_APPLICATION_ERROR(-20403, 'FORBIDDEN: Restricted to RIP_JOBS.');
        END IF;

        v_cur := RIP_OWNER.pkg_platform.get_active_restaurant_ids;
        LOOP
            FETCH v_cur INTO v_rest_id;
            EXIT WHEN v_cur%NOTFOUND;
            scan_tenant_alerts(v_rest_id, v_triggered);
        END LOOP;
        CLOSE v_cur;
        COMMIT;
    EXCEPTION
        WHEN OTHERS THEN
            IF v_cur%ISOPEN THEN
                CLOSE v_cur;
            END IF;
            RIP_OWNER.pkg_ctx.clear_tenant;
            RAISE;
    END run_all_tenants;
END pkg_inventory_alerts;
/

DECLARE
    e_not_granted EXCEPTION;
    PRAGMA EXCEPTION_INIT(e_not_granted, -1927);
BEGIN
    EXECUTE IMMEDIATE 'REVOKE EXECUTE ON RIP_OWNER.pkg_inventory_alerts FROM PUBLIC';
EXCEPTION
    WHEN e_not_granted THEN NULL;
END;
/
GRANT EXECUTE ON RIP_OWNER.pkg_inventory_alerts TO RIP_JOBS;

-- Register DBMS_SCHEDULER job idempotently (DB-12)
DECLARE
    v_cnt NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_cnt
    FROM user_scheduler_jobs
    WHERE job_name = 'RIP_INVENTORY_ALERTS_JOB';

    IF v_cnt = 0 THEN
        DBMS_SCHEDULER.CREATE_JOB(
            job_name        => 'RIP_INVENTORY_ALERTS_JOB',
            job_type        => 'STORED_PROCEDURE',
            job_action      => 'RIP_OWNER.PKG_INVENTORY_ALERTS.RUN_ALL_TENANTS',
            repeat_interval => 'FREQ=MINUTELY;INTERVAL=15',
            enabled         => TRUE,
            comments        => 'DB-12: Scheduled tenant-isolated inventory low-stock scan'
        );
    END IF;
END;
/
