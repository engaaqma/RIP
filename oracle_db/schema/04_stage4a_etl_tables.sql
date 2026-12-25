-- =============================================================================
-- Stage 4A.1: ETL Metadata, Ingestion Jobs, and Data Quality Issues
-- Rules: ARC-21 (TIMESTAMP WITH TIME ZONE), ARC-23 (RAW(16) UUID v7),
--        ARC-24 (snake_case, plural, created_at/updated_at), ARC-25 (deleted_at),
--        DB-03, DB-07, DB-08, DB-10, DB-14 (NO Bronze/raw rows in DB),
--        ETL-04..11, ETL-14..16, TEN-04, TEN-07, TEN-08
-- Tables (3 ONLY): uploaded_files, ingestion_jobs, data_quality_issues
-- Secured Views (3): v_uploaded_files, v_ingestion_jobs, v_data_quality_issues
-- Grants: SELECT, INSERT, UPDATE strictly to RIP_APP and RIP_JOBS ONLY.
--         ZERO grants to RIP_ADMIN, RIP_APEX, or PUBLIC; ZERO base table grants.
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
    -- 1. uploaded_files (metadata only; original binary lives in StorageBackend — DB-14)
    exec_if_missing_table('UPLOADED_FILES', q'[
        CREATE TABLE RIP_OWNER.uploaded_files (
            id                  RAW(16) PRIMARY KEY,
            restaurant_id       RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            uploaded_by_user_id RAW(16) REFERENCES RIP_OWNER.users(id),
            dataset_type        VARCHAR2(32) DEFAULT 'sales' NOT NULL,
            original_filename   NVARCHAR2(255) NOT NULL,
            file_ext            VARCHAR2(10) NOT NULL,
            mime_type           VARCHAR2(128),
            size_bytes          NUMBER(14,0) NOT NULL,
            sha256_hash         VARCHAR2(64) NOT NULL,
            storage_key         VARCHAR2(255) NOT NULL,
            sheet_name          NVARCHAR2(128),
            detected_encoding   VARCHAR2(32),
            detected_delimiter  VARCHAR2(8),
            header_row_index    NUMBER(5,0),
            header_fingerprint  VARCHAR2(64),
            row_count_estimate  NUMBER(12,0),
            expires_at          TIMESTAMP WITH TIME ZONE NOT NULL,
            purged_at           TIMESTAMP WITH TIME ZONE,
            created_at          TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at          TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at          TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_uf_type CHECK (dataset_type IN ('sales', 'inventory', 'expenses', 'purchases')),
            CONSTRAINT chk_uf_ext CHECK (file_ext IN ('xlsx', 'csv')),
            CONSTRAINT chk_uf_size CHECK (size_bytes > 0),
            CONSTRAINT chk_uf_hdr_row CHECK (header_row_index IS NULL OR header_row_index >= 0),
            CONSTRAINT chk_uf_rows CHECK (row_count_estimate IS NULL OR row_count_estimate >= 0)
        )
    ]');

    -- 2. ingestion_jobs (state machine, chunk checkpointing, feature gating — ETL-15/16)
    exec_if_missing_table('INGESTION_JOBS', q'[
        CREATE TABLE RIP_OWNER.ingestion_jobs (
            id                     RAW(16) PRIMARY KEY,
            restaurant_id          RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            uploaded_file_id       RAW(16) NOT NULL REFERENCES RIP_OWNER.uploaded_files(id),
            column_mapping_id      RAW(16) REFERENCES RIP_OWNER.column_mappings(id),
            dataset_type           VARCHAR2(32) DEFAULT 'sales' NOT NULL,
            status                 VARCHAR2(32) DEFAULT 'uploaded' NOT NULL,
            mapping_json           CLOB,
            detected_headers_json  CLOB,
            feature_gating_json    CLOB,
            date_order_hint        VARCHAR2(10),
            total_rows             NUMBER(12,0) DEFAULT 0 NOT NULL,
            processed_rows         NUMBER(12,0) DEFAULT 0 NOT NULL,
            inserted_rows          NUMBER(12,0) DEFAULT 0 NOT NULL,
            skipped_duplicate_rows NUMBER(12,0) DEFAULT 0 NOT NULL,
            rejected_rows          NUMBER(12,0) DEFAULT 0 NOT NULL,
            blocked_fx_rows        NUMBER(12,0) DEFAULT 0 NOT NULL,
            last_checkpoint_row    NUMBER(12,0) DEFAULT 0 NOT NULL,
            chunk_size             NUMBER(6,0) DEFAULT 500 NOT NULL,
            current_attempt        NUMBER(3,0) DEFAULT 0 NOT NULL,
            cancel_requested       NUMBER(1) DEFAULT 0 NOT NULL,
            error_code             VARCHAR2(64),
            error_message_ar       NVARCHAR2(500),
            error_message_en       VARCHAR2(500),
            started_at             TIMESTAMP WITH TIME ZONE,
            completed_at           TIMESTAMP WITH TIME ZONE,
            created_at             TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at             TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at             TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_ij_type CHECK (dataset_type IN ('sales', 'inventory', 'expenses', 'purchases')),
            CONSTRAINT chk_ij_status CHECK (
                status IN (
                    'uploaded', 'parsing', 'awaiting_mapping', 'validating',
                    'loading', 'completed', 'failed', 'cancelled'
                )
            ),
            CONSTRAINT chk_ij_map_json CHECK (mapping_json IS NULL OR mapping_json IS JSON),
            CONSTRAINT chk_ij_hdr_json CHECK (detected_headers_json IS NULL OR detected_headers_json IS JSON),
            CONSTRAINT chk_ij_gate_json CHECK (feature_gating_json IS NULL OR feature_gating_json IS JSON),
            CONSTRAINT chk_ij_date_hint CHECK (date_order_hint IS NULL OR date_order_hint IN ('DMY', 'MDY', 'ISO')),
            CONSTRAINT chk_ij_counts CHECK (
                total_rows >= 0 AND processed_rows >= 0 AND inserted_rows >= 0
                AND skipped_duplicate_rows >= 0 AND rejected_rows >= 0
                AND blocked_fx_rows >= 0 AND last_checkpoint_row >= 0
            ),
            CONSTRAINT chk_ij_chunk CHECK (chunk_size > 0),
            CONSTRAINT chk_ij_attempt CHECK (current_attempt >= 0),
            CONSTRAINT chk_ij_cancel CHECK (cancel_requested IN (0, 1))
        )
    ]');

    -- 3. data_quality_issues (row-level diagnostics & MISSING_FX_RATE reprocessing ref — ETL-09/11)
    exec_if_missing_table('DATA_QUALITY_ISSUES', q'[
        CREATE TABLE RIP_OWNER.data_quality_issues (
            id                RAW(16) PRIMARY KEY,
            restaurant_id     RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
            ingestion_job_id  RAW(16) NOT NULL REFERENCES RIP_OWNER.ingestion_jobs(id),
            row_number        NUMBER(12,0) NOT NULL,
            column_name       VARCHAR2(128),
            issue_code        VARCHAR2(64) NOT NULL,
            severity          VARCHAR2(16) DEFAULT 'error' NOT NULL,
            message_ar        NVARCHAR2(500) NOT NULL,
            message_en        VARCHAR2(500) NOT NULL,
            resolution_status VARCHAR2(20) DEFAULT 'open' NOT NULL,
            missing_currency  VARCHAR2(3),
            effective_date    DATE,
            reprocess_ref     VARCHAR2(128),
            resolved_at       TIMESTAMP WITH TIME ZONE,
            created_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at        TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            deleted_at        TIMESTAMP WITH TIME ZONE,
            CONSTRAINT chk_dqi_row CHECK (row_number >= 0),
            CONSTRAINT chk_dqi_sev CHECK (severity IN ('info', 'warning', 'error', 'blocking')),
            CONSTRAINT chk_dqi_res CHECK (resolution_status IN ('open', 'reprocessing', 'resolved', 'ignored')),
            CONSTRAINT chk_dqi_cur CHECK (missing_currency IS NULL OR missing_currency IN ('YER', 'SAR', 'USD'))
        )
    ]');

    -- Indexes (DB-10, ETL-10, ETL-11, DB-14)
    exec_if_missing_index('UQ_UF_REST_SHA256',
        'CREATE UNIQUE INDEX RIP_OWNER.uq_uf_rest_sha256 ON RIP_OWNER.uploaded_files (CASE WHEN deleted_at IS NULL THEN RAWTOHEX(restaurant_id) || '':'' || LOWER(sha256_hash) ELSE NULL END)');
    exec_if_missing_index('IDX_UF_REST_CREATED',
        'CREATE INDEX RIP_OWNER.idx_uf_rest_created ON RIP_OWNER.uploaded_files (restaurant_id, created_at DESC)');
    exec_if_missing_index('IDX_UF_EXPIRES_PURGED',
        'CREATE INDEX RIP_OWNER.idx_uf_expires_purged ON RIP_OWNER.uploaded_files (expires_at, purged_at)');

    exec_if_missing_index('IDX_IJ_REST_STATUS',
        'CREATE INDEX RIP_OWNER.idx_ij_rest_status ON RIP_OWNER.ingestion_jobs (restaurant_id, status, created_at DESC)');
    exec_if_missing_index('IDX_IJ_REST_FILE',
        'CREATE INDEX RIP_OWNER.idx_ij_rest_file ON RIP_OWNER.ingestion_jobs (restaurant_id, uploaded_file_id)');

    exec_if_missing_index('IDX_DQI_REST_JOB_SEV',
        'CREATE INDEX RIP_OWNER.idx_dqi_rest_job_sev ON RIP_OWNER.data_quality_issues (restaurant_id, ingestion_job_id, severity)');
    exec_if_missing_index('IDX_DQI_FX_REPROC',
        'CREATE INDEX RIP_OWNER.idx_dqi_fx_reproc ON RIP_OWNER.data_quality_issues (restaurant_id, issue_code, resolution_status, missing_currency, effective_date)');
END;
/

-- Secured Views with strict RIP_CTX isolation & WITH CHECK OPTION (TEN-04, DB-08)
CREATE OR REPLACE VIEW RIP_OWNER.v_uploaded_files AS
SELECT id, restaurant_id, uploaded_by_user_id, dataset_type, original_filename,
       file_ext, mime_type, size_bytes, sha256_hash, storage_key, sheet_name,
       detected_encoding, detected_delimiter, header_row_index, header_fingerprint,
       row_count_estimate, expires_at, purged_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.uploaded_files
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_ingestion_jobs AS
SELECT id, restaurant_id, uploaded_file_id, column_mapping_id, dataset_type, status,
       mapping_json, detected_headers_json, feature_gating_json, date_order_hint,
       total_rows, processed_rows, inserted_rows, skipped_duplicate_rows,
       rejected_rows, blocked_fx_rows, last_checkpoint_row, chunk_size,
       current_attempt, cancel_requested, error_code, error_message_ar,
       error_message_en, started_at, completed_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.ingestion_jobs
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

CREATE OR REPLACE VIEW RIP_OWNER.v_data_quality_issues AS
SELECT id, restaurant_id, ingestion_job_id, row_number, column_name, issue_code,
       severity, message_ar, message_en, resolution_status, missing_currency,
       effective_date, reprocess_ref, resolved_at, created_at, updated_at, deleted_at
FROM RIP_OWNER.data_quality_issues
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

-- Least-Privilege Grants: RIP_APP and RIP_JOBS ONLY (NO DELETE, NO RIP_ADMIN, NO PUBLIC)
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_uploaded_files TO RIP_APP, RIP_JOBS;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_ingestion_jobs TO RIP_APP, RIP_JOBS;
GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_data_quality_issues TO RIP_APP, RIP_JOBS;
