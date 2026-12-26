-- =============================================================================
-- Stage 2: utPLSQL Tenant Isolation & Permanent Catalog Audit Suite
-- Rules: TEN-09, DB-01, DB-02, DB-03, DB-05, DB-07, DB-08, TEN-07
-- NOTE: Execute with an operational account / utPLSQL runner (NOT SYS/RIP_OWNER
--       for negative isolation checks per TEN-11).
-- =============================================================================

CREATE OR REPLACE PACKAGE RIP_OWNER.ut_tenant_isolation
    AUTHID CURRENT_USER
AS
    -- %suite(RIP Tenant Isolation & Catalog Audit)
    -- %suitepath(rip.security)

    -- %test(DB-08: Every table with restaurant_id has secured view and no float money)
    PROCEDURE test_permanent_catalog_audit;

    -- %test(TEN-04: Query without context returns zero rows)
    PROCEDURE test_no_context_returns_zero;

    -- %test(TEN-09: Context switches isolate Tenant A from Tenant B)
    PROCEDURE test_cross_tenant_isolation;

    -- %test(TEN-03: RIP_APP cannot invoke set_job_tenant)
    PROCEDURE test_set_job_tenant_restricted;

    -- %test(TEN-07 / DB-08: RIP_ADMIN has zero privileges on business views or tables)
    PROCEDURE test_admin_cannot_access_business_data;

    -- %test(TEN-08: Stage 4 ETL tables enforce tenant context isolation)
    PROCEDURE test_stage4_etl_isolation;
END ut_tenant_isolation;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.ut_tenant_isolation
AS
    PROCEDURE test_permanent_catalog_audit
    IS
        v_missing_views  NUMBER;
        v_float_columns  NUMBER;
        v_missing_audit  NUMBER;
        v_admin_bad_priv NUMBER;
        v_oper_base_priv NUMBER;
    BEGIN
        -- 1. Every table with restaurant_id (except exchange_rates which has v_exchange_rates) must have v_<table>
        SELECT COUNT(*) INTO v_missing_views
        FROM all_tab_columns c
        WHERE c.owner = 'RIP_OWNER'
          AND c.column_name = 'RESTAURANT_ID'
          AND NOT EXISTS (
              SELECT 1 FROM all_views v
              WHERE v.owner = 'RIP_OWNER'
                AND v.view_name = 'V_' || c.table_name
          );
        ut.expect(v_missing_views).to_equal(0);

        -- 2. No monetary/numeric columns with FLOAT, BINARY_FLOAT, or BINARY_DOUBLE
        SELECT COUNT(*) INTO v_float_columns
        FROM all_tab_columns
        WHERE owner = 'RIP_OWNER'
          AND data_type IN ('FLOAT', 'BINARY_FLOAT', 'BINARY_DOUBLE');
        ut.expect(v_float_columns).to_equal(0);

        -- 3. Every table in RIP_OWNER must have created_at and updated_at
        SELECT COUNT(*) INTO v_missing_audit
        FROM all_tables t
        WHERE t.owner = 'RIP_OWNER'
          AND (
              NOT EXISTS (
                  SELECT 1 FROM all_tab_columns c
                  WHERE c.owner = 'RIP_OWNER' AND c.table_name = t.table_name AND c.column_name = 'CREATED_AT'
              )
              OR NOT EXISTS (
                  SELECT 1 FROM all_tab_columns c
                  WHERE c.owner = 'RIP_OWNER' AND c.table_name = t.table_name AND c.column_name = 'UPDATED_AT'
              )
          );
        ut.expect(v_missing_audit).to_equal(0);

        -- 4. RIP_ADMIN must have zero grants outside allowlisted platform objects
        SELECT COUNT(*) INTO v_admin_bad_priv
        FROM all_tab_privs
        WHERE grantor = 'RIP_OWNER'
          AND grantee = 'RIP_ADMIN'
          AND table_name NOT IN (
              'V_ADMIN_RESTAURANTS', 'V_ADMIN_EXCHANGE_RATES',
              'PKG_IDS', 'PKG_PLATFORM',
              'V_ADMIN_USERS', 'V_ADMIN_AUDIT_LOGS'
          );
        ut.expect(v_admin_bad_priv).to_equal(0);

        -- 5. Operational accounts must have ZERO grants on base tables
        SELECT COUNT(*) INTO v_oper_base_priv
        FROM all_tab_privs p
        JOIN all_tables t ON t.owner = p.table_schema AND t.table_name = p.table_name
        WHERE p.table_schema = 'RIP_OWNER'
          AND p.grantee IN ('RIP_APP', 'RIP_APEX', 'RIP_ADMIN', 'RIP_JOBS');
        ut.expect(v_oper_base_priv).to_equal(0);
    END test_permanent_catalog_audit;

    PROCEDURE test_no_context_returns_zero
    IS
        v_cnt NUMBER;
    BEGIN
        RIP_OWNER.pkg_ctx.clear_tenant;
        SELECT COUNT(*) INTO v_cnt FROM RIP_OWNER.v_inventory;
        ut.expect(v_cnt).to_equal(0);
    END test_no_context_returns_zero;

    PROCEDURE test_cross_tenant_isolation
    IS
        v_rest_a RAW(16) := RIP_OWNER.pkg_ids.new_id();
        v_rest_b RAW(16) := RIP_OWNER.pkg_ids.new_id();
        v_inv_a  RAW(16) := RIP_OWNER.pkg_ids.new_id();
        v_cnt_b  NUMBER;
        v_cross_insert_failed NUMBER := 0;
    BEGIN
        INSERT INTO RIP_OWNER.restaurants (id, name_ar) VALUES (v_rest_a, N'مطعم أ');
        INSERT INTO RIP_OWNER.restaurants (id, name_ar) VALUES (v_rest_b, N'مطعم ب');

        RIP_OWNER.pkg_ctx.set_job_tenant(v_rest_a);
        INSERT INTO RIP_OWNER.v_inventory (id, restaurant_id, item_name, current_qty, reorder_threshold)
        VALUES (v_inv_a, v_rest_a, N'دجاج', 10, 5);

        -- Switch to Tenant B: Tenant B must see 0 rows of Tenant A
        RIP_OWNER.pkg_ctx.set_job_tenant(v_rest_b);
        SELECT COUNT(*) INTO v_cnt_b FROM RIP_OWNER.v_inventory WHERE id = v_inv_a;
        ut.expect(v_cnt_b).to_equal(0);

        -- Attempt to insert a row belonging to Tenant A while context is Tenant B (WITH CHECK OPTION must block)
        BEGIN
            INSERT INTO RIP_OWNER.v_inventory (id, restaurant_id, item_name, current_qty, reorder_threshold)
            VALUES (RIP_OWNER.pkg_ids.new_id(), v_rest_a, N'تجاوز', 1, 1);
        EXCEPTION
            WHEN OTHERS THEN
                v_cross_insert_failed := 1;
        END;
        ut.expect(v_cross_insert_failed).to_equal(1);

        RIP_OWNER.pkg_ctx.clear_tenant;
        ROLLBACK;
    END test_cross_tenant_isolation;

    PROCEDURE test_set_job_tenant_restricted
    IS
        v_session_user VARCHAR2(128) := SYS_CONTEXT('USERENV', 'SESSION_USER');
        v_failed       NUMBER := 0;
    BEGIN
        IF v_session_user IN ('RIP_APP', 'RIP_APEX') THEN
            BEGIN
                RIP_OWNER.pkg_ctx.set_job_tenant(RIP_OWNER.pkg_ids.new_id());
            EXCEPTION
                WHEN OTHERS THEN
                    v_failed := 1;
            END;
            ut.expect(v_failed).to_equal(1);
        END IF;
    END test_set_job_tenant_restricted;

    PROCEDURE test_admin_cannot_access_business_data
    IS
        v_privs NUMBER;
    BEGIN
        SELECT COUNT(*) INTO v_privs
        FROM all_tab_privs
        WHERE table_schema = 'RIP_OWNER'
          AND grantee = 'RIP_ADMIN'
          AND table_name IN (
              'V_SALES_UNIFIED', 'V_INVENTORY', 'V_EXPENSES',
              'SALES_UNIFIED', 'INVENTORY', 'EXPENSES',
              'V_UPLOADED_FILES', 'V_INGESTION_JOBS', 'V_DATA_QUALITY_ISSUES',
              'UPLOADED_FILES', 'INGESTION_JOBS', 'DATA_QUALITY_ISSUES'
          );
        ut.expect(v_privs).to_equal(0);
    END test_admin_cannot_access_business_data;

    PROCEDURE test_stage4_etl_isolation
    IS
        v_rest_a RAW(16) := RIP_OWNER.pkg_ids.new_id();
        v_rest_b RAW(16) := RIP_OWNER.pkg_ids.new_id();
        v_file_a RAW(16) := RIP_OWNER.pkg_ids.new_id();
        v_cnt_b  NUMBER;
    BEGIN
        INSERT INTO RIP_OWNER.restaurants (id, name_ar) VALUES (v_rest_a, N'مطعم أ');
        INSERT INTO RIP_OWNER.restaurants (id, name_ar) VALUES (v_rest_b, N'مطعم ب');

        RIP_OWNER.pkg_ctx.set_job_tenant(v_rest_a);
        INSERT INTO RIP_OWNER.v_uploaded_files (
            id, restaurant_id, dataset_type, original_filename,
            storage_key, file_sha256, file_size_bytes
        ) VALUES (
            v_file_a, v_rest_a, 'sales', N'sales.xlsx', 'k1', 'abc123', 1024
        );

        RIP_OWNER.pkg_ctx.set_job_tenant(v_rest_b);
        SELECT COUNT(*) INTO v_cnt_b FROM RIP_OWNER.v_uploaded_files WHERE id = v_file_a;
        ut.expect(v_cnt_b).to_equal(0);

        RIP_OWNER.pkg_ctx.clear_tenant;
        ROLLBACK;
    END test_stage4_etl_isolation;
END ut_tenant_isolation;
/
