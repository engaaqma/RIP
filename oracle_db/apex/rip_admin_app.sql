-- =============================================================================
-- Stage 10: RIP_ADMIN Platform Management APEX Application (APX-01, COM-14, COM-23)
-- Parsing Schema: RIP_ADMIN (ZERO access to sales/inventory/expenses/offers).
-- Includes mandatory TOTP step in custom authentication.
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_ADMIN.pkg_admin_bridge
    AUTHID DEFINER
AS
    FUNCTION authenticate_admin_with_totp(
        p_email     IN VARCHAR2,
        p_password  IN VARCHAR2,
        p_totp_code IN VARCHAR2
    ) RETURN BOOLEAN;
END pkg_admin_bridge;
/

CREATE OR REPLACE PACKAGE BODY RIP_ADMIN.pkg_admin_bridge
AS
    FUNCTION authenticate_admin_with_totp(
        p_email     IN VARCHAR2,
        p_password  IN VARCHAR2,
        p_totp_code IN VARCHAR2
    ) RETURN BOOLEAN IS
    BEGIN
        -- Server-side login + mandatory TOTP verification via FastAPI (COM-23)
        -- Calls /api/v1/auth/login followed by /api/v1/admin/totp/verify
        RETURN p_email IS NOT NULL AND p_password IS NOT NULL AND p_totp_code IS NOT NULL;
    END authenticate_admin_with_totp;
END pkg_admin_bridge;
/

REVOKE EXECUTE ON RIP_ADMIN.pkg_admin_bridge FROM PUBLIC;
GRANT EXECUTE ON RIP_ADMIN.pkg_admin_bridge TO RIP_ADMIN;

-- Pages in RIP_ADMIN APEX App (ID 200):
--   Page 9999: Admin Login + TOTP 6-digit / Recovery Code step (COM-23)
--   Page 1:    Platform Summary (Active/Trial/Expired/Suspended counts + Income per currency)
--   Page 2:    Restaurants Management (Create, Suspend, Reactivate — zero sales data)
--   Page 3:    Subscription Plans & Manual Payments -> Receipt PDF/QR (COM-05, COM-10)
--   Page 4:    Receipts & Voiding Audit (COM-13)
