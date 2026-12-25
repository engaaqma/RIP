-- =============================================================================
-- Stage 1 / DB-13: Network ACL configuration & APEX capability verification
-- Run as SYSDBA on FREEPDB1 after APEX & ORDS installation.
-- Restricts outbound HTTP/HTTPS calls strictly to the FastAPI container host.
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

-- 1. Verify APEX version & RTL / Universal Theme availability (APX-09)
SELECT version_no,
       api_compatibility,
       patch_applied
FROM apex_release;

-- 2. Restrict Network ACL exclusively to FastAPI service host (DB-13)
-- Note: In production (INF-11), replace 'api' and port with internal TLS endpoint.
BEGIN
    BEGIN
        DBMS_NETWORK_ACL_ADMIN.DROP_ACL(acl => 'rip_fastapi_acl.xml');
    EXCEPTION
        WHEN OTHERS THEN
            NULL;
    END;

    DBMS_NETWORK_ACL_ADMIN.APPEND_HOST_ACE(
        host       => 'api',
        lower_port => 8001,
        upper_port => 8001,
        ace        => xs$ace_type(
            privilege_list => xs$name_list('http'),
            principal_name => 'RIP_APEX',
            principal_type => xs_acl.ptype_db
        )
    );
    COMMIT;
END;
/
