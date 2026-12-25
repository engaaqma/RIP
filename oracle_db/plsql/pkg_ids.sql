-- =============================================================================
-- Stage 2: pkg_ids — UUID v7 Generator (ARC-23)
-- Rules: ARC-23, COD-04, DB-06, DB-07
-- Generates RFC 9562 UUID v7 in RAW(16) matching Python's uuid7() layout:
--   48-bit Unix epoch milliseconds | 4-bit version (0x7) | 12-bit rand_a |
--   2-bit variant (10) | 62-bit rand_b
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_OWNER.pkg_ids
    AUTHID DEFINER
AS
    FUNCTION new_id RETURN RAW;
END pkg_ids;
/

CREATE OR REPLACE PACKAGE BODY RIP_OWNER.pkg_ids
AS
    FUNCTION new_id RETURN RAW
    IS
        v_now_utc   TIMESTAMP WITH TIME ZONE := SYSTIMESTAMP AT TIME ZONE 'UTC';
        v_epoch     TIMESTAMP WITH TIME ZONE := TIMESTAMP '1970-01-01 00:00:00.000 UTC';
        v_diff      INTERVAL DAY(9) TO SECOND(3);
        v_ms        NUMBER;
        v_ts_hex    VARCHAR2(12);
        v_rand_raw  RAW(16) := SYS_GUID();
        v_rand_hex  VARCHAR2(32);
        v_ver_nib   VARCHAR2(1) := '7';
        v_var_byte  NUMBER;
        v_var_hex   VARCHAR2(2);
    BEGIN
        v_diff := v_now_utc - v_epoch;
        v_ms := (
            EXTRACT(DAY FROM v_diff) * 86400
            + EXTRACT(HOUR FROM v_diff) * 3600
            + EXTRACT(MINUTE FROM v_diff) * 60
            + EXTRACT(SECOND FROM v_diff)
        ) * 1000;
        v_ms := TRUNC(v_ms);

        v_ts_hex := LPAD(TO_CHAR(v_ms, 'FM0XXXXXXXXXXX'), 12, '0');
        v_rand_hex := RAWTOHEX(v_rand_raw);

        -- Byte 8 (chars 17..18 of UUID): set top 2 bits to '10' (0x80..0xBF)
        v_var_byte := TO_NUMBER(SUBSTR(v_rand_hex, 17, 2), 'XX');
        v_var_byte := BITAND(v_var_byte, 63) + 128;
        v_var_hex  := LPAD(TO_CHAR(v_var_byte, 'FM0X'), 2, '0');

        RETURN HEXTORAW(
            v_ts_hex
            || v_ver_nib
            || SUBSTR(v_rand_hex, 14, 3)
            || v_var_hex
            || SUBSTR(v_rand_hex, 19, 14)
        );
    END new_id;
END pkg_ids;
/

REVOKE EXECUTE ON RIP_OWNER.pkg_ids FROM PUBLIC;
GRANT EXECUTE ON RIP_OWNER.pkg_ids TO RIP_APP, RIP_APEX, RIP_ADMIN, RIP_JOBS;
