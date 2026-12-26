-- =============================================================================
-- Stage 7: Oracle APEX API Endpoint Configuration (ARC-27, APX-13)
-- THIS IS THE ONLY SQL/APEX FILE ALLOWED TO DEFINE THE BASE_URL IDENTIFIER.
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_APEX.pkg_api_config
    AUTHID DEFINER
AS
    -- Internal Docker service URL for server-side APEX_WEB_SERVICE calls (AUT-13)
    BASE_URL CONSTANT VARCHAR2(255) := 'http://api:8001';
    REQUEST_TIMEOUT_SECONDS CONSTANT NUMBER := 15;

    FUNCTION get_base_url RETURN VARCHAR2;
    FUNCTION get_timeout_seconds RETURN NUMBER;
END pkg_api_config;
/

CREATE OR REPLACE PACKAGE BODY RIP_APEX.pkg_api_config
AS
    FUNCTION get_base_url RETURN VARCHAR2 IS
    BEGIN
        RETURN BASE_URL;
    END get_base_url;

    FUNCTION get_timeout_seconds RETURN NUMBER IS
    BEGIN
        RETURN REQUEST_TIMEOUT_SECONDS;
    END get_timeout_seconds;
END pkg_api_config;
/

REVOKE EXECUTE ON RIP_APEX.pkg_api_config FROM PUBLIC;
GRANT EXECUTE ON RIP_APEX.pkg_api_config TO RIP_APEX;
