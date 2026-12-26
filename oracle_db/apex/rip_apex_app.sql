-- =============================================================================
-- Stage 7: RIP_APEX Restaurant Web Dashboard Definition & Security Policy
-- Rules: APX-01..12, AUT-12, AUT-13, TEN-05, UX-01..07
-- Parsing Schema: RIP_APEX ONLY (RIP_ADMIN platform app is Stage 10).
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

-- 1. Application Security & Theme Configuration (APX-05, APX-07, APX-08, APX-09, APX-10)
--    - Application ID: 100 (RIP_APEX), Alias: RIP_RESTAURANT
--    - Default Language: ar (RTL = YES)
--    - Universal Theme: Dark Mode (Vita - Dark / Sage & Saffron custom_assets/dashboard.css)
--    - Session State Protection: ENABLED (Restricted items for P_RIP_SESSION_ID, P_RIP_ACCESS_TOKEN,
--      P_RIP_REFRESH_TOKEN, P_RIP_ROLE — never settable from browser URL/POST)
--    - Cookies: HttpOnly = YES, Secure = YES, SameSite = Lax
--    - Frame Embedding: DENY (Browser Security -> Embed in Frames = DENY)
--    - Content Security Policy (CSP):
--        default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self';
--        font-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none';
--    - Initialization PL/SQL Code:
--        RIP_APEX.pkg_api_bridge.init_tenant_session;
--    - Cleanup PL/SQL Code:
--        RIP_APEX.pkg_api_bridge.cleanup_tenant_session;

-- 2. Custom Authentication Scheme: RIP_FASTAPI_CUSTOM_AUTH (AUT-12, D-08)
--    - Authentication Function Name: RIP_APEX.pkg_api_bridge.authenticate_user
--    - Login Page: 9999 (Email + Password; no local password check in APEX)
--    - Post-Logout Procedure: RIP_APEX.pkg_api_bridge.logout_session

-- 3. Authorization Schemes (APX-04)
CREATE OR REPLACE PACKAGE RIP_APEX.pkg_apex_authz
    AUTHID DEFINER
AS
    FUNCTION is_any_tenant_role RETURN BOOLEAN;
    FUNCTION is_manager_or_owner RETURN BOOLEAN;
    FUNCTION is_owner_only RETURN BOOLEAN;
END pkg_apex_authz;
/

CREATE OR REPLACE PACKAGE BODY RIP_APEX.pkg_apex_authz
AS
    FUNCTION current_role RETURN VARCHAR2 IS
    BEGIN
        RETURN LOWER(NVL(APEX_UTIL.GET_SESSION_STATE('P_RIP_ROLE'), ''));
    END current_role;

    FUNCTION is_any_tenant_role RETURN BOOLEAN IS
    BEGIN
        RETURN current_role() IN ('owner', 'manager', 'viewer');
    END is_any_tenant_role;

    FUNCTION is_manager_or_owner RETURN BOOLEAN IS
    BEGIN
        RETURN current_role() IN ('owner', 'manager');
    END is_manager_or_owner;

    FUNCTION is_owner_only RETURN BOOLEAN IS
    BEGIN
        RETURN current_role() = 'owner';
    END is_owner_only;
END pkg_apex_authz;
/

REVOKE EXECUTE ON RIP_APEX.pkg_apex_authz FROM PUBLIC;
GRANT EXECUTE ON RIP_APEX.pkg_apex_authz TO RIP_APEX;

-- 4. Application Pages & Bind-Variable Queries (APX-02, APX-06, UX-01..07)
--    All SQL regions use bind variables ONLY (zero string concatenation) and
--    read exclusively from RIP_OWNER.v_* tenant-isolated views after init_tenant_session.
--
--    Page 9999: Login (Email + Password, Arabic RTL, Sage & Saffron branding)
--    Page 1:    Home / Executive Dashboard
--               - 3-Step Onboarding Banner (UX-05): 1. أضف فرعك -> 2. ارفع أول ملف -> 3. شاهد لوحتك
--               - KPI Cards via server-side pkg_api_bridge.call_api_get('/api/v1/analytics')
--               - Native APEX Charts (ANA-02) + "ماذا حدث اليوم؟" Arabic summary
--               - Empty State (UX-03): "ارفع أول ملف مبيعات" + زر تحميل القالب
--    Page 2:    Upload & Column Mapping (ETL-08, APX-12)
--               - File upload (.xlsx / .csv) -> server-side multipart forward to /api/v1/upload
--               - 10-row before/after mapping preview + date order disambiguation (DMY/MDY)
--               - Job status polling region (API-11) + Data Quality Issues report
--    Page 3:    Inventory, Alerts, Manual Entry & Purchase Invoices (ETL-20..23)
--               - Low-stock alerts from RIP_OWNER.v_notifications (24h dedup UX-06)
--               - Inventory grid: SELECT item_name, unit, current_qty, reorder_threshold
--                               FROM RIP_OWNER.v_inventory WHERE (:P3_SEARCH IS NULL OR UPPER(item_name) LIKE '%' || UPPER(:P3_SEARCH) || '%')
--               - Manual Inventory / Cost / Expense forms & Purchase Invoice posting (IS_MANAGER_OR_OWNER)
--    Page 4:    Sales Forecasts ("المتوقع لأسبوعك القادم" — UX-01: NO "Linear Regression" / "K-Means" jargon)
--               - Server-side call to /api/v1/ml/forecast & /api/v1/ml/clusters
--               - Displays range [min_sales .. max_sales], confidence %, and "أصناف تربحك أكثر" / "أصناف بطيئة"
--               - Data Gate empty state: "نحتاج مزيداً من البيانات (متبقٍ X يوماً)"
--    Page 5:    Smart Offers ("عروض ذكية مقترحة" — OFR-05..07, UX-04)
--               - Evidence ("لماذا اقتُرح؟"), confidence, expected impact range, margin note
--               - Accept / Reject buttons (IS_MANAGER_OR_OWNER) + Helpful / Not Helpful feedback
--               - Margin Settings modal (IS_OWNER_ONLY -> PUT /api/v1/offers/margin-settings)
--    Page 6:    Notifications & "كيف يعمل النظام؟" (UX-01 technical explanation page)
--               - In-app notifications list from RIP_OWNER.v_notifications (mark read)
--               - Clear Arabic explanation of how forecasts & margin protection work

-- 5. Sample Bind-Variable Read-Only View Helpers for APEX Regions (APX-06)
CREATE OR REPLACE VIEW RIP_APEX.v_apex_inventory_alerts AS
SELECT
    id,
    item_name,
    unit,
    current_qty,
    reorder_threshold,
    CASE
        WHEN current_qty <= reorder_threshold THEN 'LOW_STOCK'
        ELSE 'OK'
    END AS stock_status,
    updated_at
FROM RIP_OWNER.v_inventory;

REVOKE ALL ON RIP_APEX.v_apex_inventory_alerts FROM PUBLIC;
GRANT SELECT ON RIP_APEX.v_apex_inventory_alerts TO RIP_APEX;
