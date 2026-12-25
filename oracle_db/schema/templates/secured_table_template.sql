-- =============================================================================
-- TEN-08: Unified Secured Table Template
-- Copy and replace <table_name> for every new tenant-scoped business table.
-- Requirements:
--   1. id RAW(16) PRIMARY KEY (UUID v7)
--   2. restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id)
--   3. created_at, updated_at, deleted_at (TIMESTAMP WITH TIME ZONE)
--   4. No FLOAT/BINARY_FLOAT/BINARY_DOUBLE for monetary values (NUMBER(14,2))
--   5. Secured view v_<table_name> with SYS_CONTEXT('RIP_CTX','RESTAURANT_ID') + WITH CHECK OPTION
--   6. Grants ONLY on view to RIP_APP, RIP_APEX, RIP_JOBS — NEVER to RIP_ADMIN or PUBLIC
--   7. Add isolation test in oracle_db/tests/ut_tenant_isolation.sql
-- =============================================================================

/*
CREATE TABLE RIP_OWNER.<table_name> (
    id            RAW(16) PRIMARY KEY,
    restaurant_id RAW(16) NOT NULL REFERENCES RIP_OWNER.restaurants(id),
    -- domain columns here --
    created_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    updated_at    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    deleted_at    TIMESTAMP WITH TIME ZONE
);

CREATE INDEX RIP_OWNER.idx_<abbr>_rest ON RIP_OWNER.<table_name> (restaurant_id);

CREATE OR REPLACE VIEW RIP_OWNER.v_<table_name> AS
SELECT *
FROM RIP_OWNER.<table_name>
WHERE restaurant_id = HEXTORAW(SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID'))
  AND deleted_at IS NULL
WITH CHECK OPTION;

GRANT SELECT, INSERT, UPDATE ON RIP_OWNER.v_<table_name> TO RIP_APP, RIP_APEX, RIP_JOBS;
*/
