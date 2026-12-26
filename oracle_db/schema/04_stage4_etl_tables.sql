-- =============================================================================
-- Stage 4: ETL Pipeline Tables, Indexes & Secured Views (TEN-08, DB-08, DB-11)
-- Tables: uploaded_files, ingestion_jobs, data_quality_issues
-- Rules: No Bronze/raw sale rows stored permanently (DB-14); 30-day purge window.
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
    -- 1. uploaded_files (DB-14, ETL-10, ETL-14)
    exec_if_missing_table('UPLOADED_FILES', q'[
        CREATE TABLE RIP_OWNER.uploaded_files (
            id                  RAW(16) PRIMARY KEY,
            restaurant_id       RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            uploaded_by_user_id RAW(16) REFERENCES RIP_OWNER.users(id),
            dataset_type        VARCHAR2(32) NOT NULL,
            original_filename   NVARCHAR2(255) NOT NULL,
            storage_key         VARCHAR2(255) NOT NULL,
            file_sha256         VARCHAR2(64) NOT NULL,
            file_size_bytes     NUMBER(14) NOT NULL,
            row_count           NUMBER(12) DEFAULT 0 NOT NULL,
            expires_at          TIMESTAMP WITH TIME ZONE,
            purged_at           TIMESTAMP WITH TIME ZONE,
            created_at          TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at          TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at          TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_uf_type CHECK (dataset_type IN ('sales', 'inventory', 'expenses', 'purchases')),
            CONSTRAINT chk_uf_size CHECK (file_size_bytes > 0)
        )
    ]');

    -- 2. ingestion_jobs (ETL-15)
    exec_if_missing_table('INGESTION_JOBS', q'[
        CREATE TABLE RIP_OWNER.ingestion_jobs (
            id                    RAW(16) PRIMARY KEY,
            restaurant_id         RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            uploaded_file_id      RAW(16) NOT NULL REFERENCES RIP_OWNER.uploaded_files(id),
            dataset_type          VARCHAR2(32) NOT NULL,
            status                VARCHAR2(32) DEFAULT 'uploaded' NOT NULL,
            total_rows            NUMBER(12) DEFAULT 0 NOT NULL,
            processed_rows        NUMBER(12) DEFAULT 0 NOT NULL,
            accepted_rows         NUMBER(12) DEFAULT 0 NOT NULL,
            rejected_rows         NUMBER(12) DEFAULT 0 NOT NULL,
            held_fx_rows          NUMBER(12) DEFAULT 0 NOT NULL,
            duplicate_rows        NUMBER(12) DEFAULT 0 NOT NULL,
            last_checkpoint_row   NUMBER(12) DEFAULT 0 NOT NULL,
            cancel_requested      NUMBER(1) DEFAULT 0 NOT NULL,
            date_order_preference VARCHAR2(10) DEFAULT 'AUTO' NOT NULL,
            mapping_profile_id    RAW(16) REFERENCES RIP_OWNER.column_mappings(id),
            preview_json          CLOB,
            summary_json          CLOB,
            error_code            VARCHAR2(64),
            error_message         NVARCHAR2(500),
            started_at            TIMESTAMP WITH TIME ZONE,
            completed_at          TIMESTAMP WITH TIME ZONE,
            created_at            TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at            TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at            TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_ij_type CHECK (dataset_type IN ('sales', 'inventory', 'expenses', 'purchases')),
            CONSTRAINT chk_ij_status CHECK (status IN (
                'uploaded', 'parsing', 'awaiting_mapping', 'validating',
                'loading', 'completed', 'failed', 'cancelled'
            )),
            CONSTRAINT chk_ij_cancel CHECK (cancel_requested IN (0, 1)),
            CONSTRAINT chk_ij_date_ord CHECK (date_order_preference IN ('AUTO', 'DMY', 'MDY')),
            CONSTRAINT chk_ij_preview_json CHECK (preview_json IS NULL OR preview_json IS JSON),
            CONSTRAINT chk_ij_summary_json CHECK (summary_json IS NULL OR summary_json IS JSON)
        )
    ]');

    -- 3. data_quality_issues (ETL-09, ETL-11, ETL-22)
    exec_if_missing_table('DATA_QUALITY_ISSUES', q'[
        CREATE TABLE RIP_OWNER.data_quality_issues (
            id               RAW(16) PRIMARY KEY,
            restaurant_id    RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            ingestion_job_id RAW(16) REFERENCES RIP_OWNER.ingestion_jobs(id),
            row_number       NUMBER(12) NOT NULL,
            issue_code       VARCHAR2(64) NOT NULL,
            severity         VARCHAR2(20) DEFAULT 'warning' NOT NULL,
            raw_row_json     CLOB,
            message_ar       NVARCHAR2(500) NOT NULL,
            message_en       VARCHAR2(500) NOT NULL,
            resolved_at      TIMESTAMP WITH TIME ZONE,
            created_at       TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at       TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at       TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_dqi_sev CHECK (severity IN ('warning', 'blocking')),
            CONSTRAINT chk_dqi_json CHECK (raw_row_json IS NULL OR raw_row_json IS JSON)
        )
    ]');

    -- Indexes (DB-10, ETL-10)
    exec_if_missing_index('UQ_UF_REST_SHA256',
        'CREATE UNIQUE INDEX RIP_OWNER.uq_uf_rest_sha256 ON RIP_OWNER.uploaded_files (CASE WHEN deleted_at IS NULL THEN RAWTOHEX(restaurant_id) || '':'' || file_sha256 ELSE NULL END)');
    exec_if_missing_index('IDX_UF_REST_EXPIRES',
        'CREATE INDEX RIP_OWNER.idx_uf_rest_expires ON RIP_OWNER.uploaded_files (restaurant_id, expires_at, purged_at)');
    exec_if_missing_index('IDX_IJ_REST_STATUS',
        'CREATE INDEX RIP_OWNER.idx_ij_rest_status ON RIP_OWNER.ingestion_jobs (restaurant_id, status, created_at DESC)');
    exec_if_missing_index('IDX_DQI_JOB_CODE',
        'CREATE INDEX RIP_OWNER.idx_dqi_job_code ON RIP_OWNER.data_quality_issues (restaurant_id, ingestion_job_id, issue_code, resolved_at)');
END;
/

-- Secured Views with WITH CHECK OPTION (TEN-04, TEN-08, DB-08)
CREATE OR REPLACE VIEW RIP_OWNER.v_uploaded_files AS
SELECT id, restaurant_id, uploaded_by_user_id, dataset_type, original_filename,
       storage_key, file_sha256, file_size_bytes, row_count, expires_at, purged_at,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.uploaded_files
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_ingestion_jobs AS
SELECT id, restaurant_id, uploaded_file_id, dataset_type, status, total_rows,
       processed_rows, accepted_rows, rejected_rows, held_fx_rows, duplicate_rows,
       last_checkpoint_row, cancel_requested, date_order_preference,
       mapping_profile_id, preview_json, summary_json, error_code, error_message,
       started_at, completed_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.ingestion_jobs
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_data_quality_issues AS
SELECT id, restaurant_id, ingestion_job_id, row_number, issue_code, severity,
       raw_row_json, message_ar, message_en, resolved_at,
       created_at, updated_at, deleted_at
FROM RIP_OWNER.data_quality_issues
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

-- Least-Privilege Grants (NEVER to RIP_ADMIN or PUBLIC)
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_uploaded_files TO RIP_APP, RIP_APEX, RIP_JOBS;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_ingestion_jobs TO RIP_APP, RIP_APEX, RIP_JOBS;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_data_quality_issues TO RIP_APP, RIP_APEX, RIP_JOBS;
