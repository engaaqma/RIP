-- =============================================================================
-- Stage 4: pkg_etl_time — Local Business Day Calculation Matching Python (ARC-21, ETL-12)
-- Rules: COD-04 (AUTHID DEFINER), DB-06, DB-07 (REVOKE FROM PUBLIC)
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_OWNER.pkg_etl_time
    AUTHID DEFINER
AS
    FUNCTION compute_business_date(
        p_sold_at_utc IN TIMESTAMP WITH TIME ZONE,
        p_timezone    IN VARCHAR2 DEFAULT 'Asia/Aden',
        p_cutoff_hour IN NUMBER   DEFAULT 4
    ) RETURN DATE;
END pkg_etl_time;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_etl_time
AS
    FUNCTION compute_business_date(
        p_sold_at_utc IN TIMESTAMP WITH TIME ZONE,
        p_timezone    IN VARCHAR2 DEFAULT 'Asia/Aden',
        p_cutoff_hour IN NUMBER   DEFAULT 4
    ) RETURN DATE
    IS
        v_local_ts TIMESTAMP WITH TIME ZONE;
        v_hour     NUMBER;
        v_date     DATE;
    BEGIN
        IF p_cutoff_hour < 0 OR p_cutoff_hour > 23 THEN
            RAISE_APPLICATION_ERROR(-20422, 'INVALID_CUTOFF_HOUR: must be between 0 and 23.');
        END IF;

        v_local_ts := p_sold_at_utc AT TIME ZONE p_timezone;
        v_hour := EXTRACT(HOUR FROM v_local_ts);
        v_date := TRUNC(CAST(v_local_ts AS DATE));

        IF v_hour < p_cutoff_hour THEN
            RETURN v_date - 1;
        END IF;
        RETURN v_date;
    END compute_business_date;
END pkg_etl_time;
/

REVOKE EXECUTE ON RIP_OWNER.pkg_etl_time FROM PUBLIC;
GRANT EXECUTE ON RIP_OWNER.pkg_etl_time TO RIP_APP, RIP_APEX, RIP_JOBS;
