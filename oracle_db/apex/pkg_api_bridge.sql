-- =============================================================================
-- Stage 7: RIP_APEX Server-Side FastAPI Bridge (AUT-12, AUT-13, APX-03, APX-06)
-- All FastAPI calls execute server-side via APEX_WEB_SERVICE; browser JS never
-- sees tokens or calls FastAPI directly.
-- =============================================================================

WHENEVER SQLERROR EXIT SQL.SQLCODE

CREATE OR REPLACE PACKAGE RIP_APEX.pkg_api_bridge
    AUTHID DEFINER
AS
    -- Custom Authentication Scheme (AUT-12, ADR-0004: email + password)
    FUNCTION authenticate_user(
        p_username IN VARCHAR2,
        p_password IN VARCHAR2
    ) RETURN BOOLEAN;

    -- Session Initialization & Cleanup PL/SQL (TEN-05, APX-08)
    PROCEDURE init_tenant_session;
    PROCEDURE cleanup_tenant_session;

    -- Server-side REST call helpers (auto-attach Bearer token & X-Request-ID)
    FUNCTION call_api_get(
        p_path IN VARCHAR2
    ) RETURN CLOB;

    FUNCTION call_api_post_json(
        p_path      IN VARCHAR2,
        p_body_json IN CLOB,
        p_method    IN VARCHAR2 DEFAULT 'POST'
    ) RETURN CLOB;

    PROCEDURE logout_session;
END pkg_api_bridge;
/

CREATE OR REPLACE PACKAGE BODY RIP_APEX.pkg_api_bridge
AS
    FUNCTION build_url(p_path IN VARCHAR2) RETURN VARCHAR2 IS
    BEGIN
        RETURN RTRIM(RIP_APEX.pkg_api_config.get_base_url(), '/') || '/' || LTRIM(p_path, '/');
    END build_url;

    PROCEDURE set_standard_headers(p_bearer_token IN VARCHAR2 DEFAULT NULL) IS
    BEGIN
        APEX_WEB_SERVICE.g_request_headers.DELETE;
        APEX_WEB_SERVICE.g_request_headers(1).name  := 'Content-Type';
        APEX_WEB_SERVICE.g_request_headers(1).value := 'application/json';
        APEX_WEB_SERVICE.g_request_headers(2).name  := 'X-Request-ID';
        APEX_WEB_SERVICE.g_request_headers(2).value := RAWTOHEX(RIP_OWNER.pkg_ids.new_id());
        IF p_bearer_token IS NOT NULL THEN
            APEX_WEB_SERVICE.g_request_headers(3).name  := 'Authorization';
            APEX_WEB_SERVICE.g_request_headers(3).value := 'Bearer ' || p_bearer_token;
        END IF;
    END set_standard_headers;

    FUNCTION try_refresh_access_token RETURN BOOLEAN IS
        v_refresh  VARCHAR2(4000);
        v_payload  CLOB;
        v_resp     CLOB;
        v_status   NUMBER;
        v_new_acc  VARCHAR2(4000);
        v_new_ref  VARCHAR2(4000);
    BEGIN
        v_refresh := APEX_UTIL.GET_SESSION_STATE('P_RIP_REFRESH_TOKEN');
        IF v_refresh IS NULL THEN
            RETURN FALSE;
        END IF;

        set_standard_headers(NULL);
        APEX_JSON.INITIALIZE_CLOB_OUTPUT;
        APEX_JSON.OPEN_OBJECT;
        APEX_JSON.WRITE('refresh_token', v_refresh);
        APEX_JSON.CLOSE_OBJECT;
        v_payload := APEX_JSON.GET_CLOB_OUTPUT;
        APEX_JSON.FREE_OUTPUT;

        v_resp := APEX_WEB_SERVICE.MAKE_REST_REQUEST(
            p_url              => build_url('/api/v1/auth/refresh'),
            p_http_method      => 'POST',
            p_body             => v_payload,
            p_transfer_timeout => RIP_APEX.pkg_api_config.get_timeout_seconds()
        );
        v_status := APEX_WEB_SERVICE.g_status_code;
        IF v_status = 200 THEN
            APEX_JSON.PARSE(v_resp);
            v_new_acc := APEX_JSON.GET_VARCHAR2('access_token');
            v_new_ref := APEX_JSON.GET_VARCHAR2('refresh_token');
            APEX_UTIL.SET_SESSION_STATE('P_RIP_ACCESS_TOKEN', v_new_acc);
            APEX_UTIL.SET_SESSION_STATE('P_RIP_REFRESH_TOKEN', v_new_ref);
            RETURN TRUE;
        END IF;
        RETURN FALSE;
    EXCEPTION
        WHEN OTHERS THEN
            RETURN FALSE;
    END try_refresh_access_token;

    FUNCTION extract_sid_from_jwt(p_jwt IN VARCHAR2) RETURN VARCHAR2 IS
        v_dot1    PLS_INTEGER;
        v_dot2    PLS_INTEGER;
        v_b64     VARCHAR2(4000);
        v_pad     PLS_INTEGER;
        v_payload VARCHAR2(4000);
    BEGIN
        v_dot1 := INSTR(p_jwt, '.', 1, 1);
        v_dot2 := INSTR(p_jwt, '.', 1, 2);
        IF v_dot1 = 0 OR v_dot2 = 0 THEN
            RETURN NULL;
        END IF;

        v_b64 := SUBSTR(p_jwt, v_dot1 + 1, v_dot2 - v_dot1 - 1);
        v_b64 := REPLACE(REPLACE(v_b64, '-', '+'), '_', '/');
        v_pad := MOD(LENGTH(v_b64), 4);
        IF v_pad > 0 THEN
            v_b64 := v_b64 || RPAD('=', 4 - v_pad, '=');
        END IF;

        v_payload := UTL_RAW.CAST_TO_VARCHAR2(
            UTL_ENCODE.BASE64_DECODE(UTL_RAW.CAST_TO_RAW(v_b64))
        );

        APEX_JSON.PARSE(v_payload);
        RETURN APEX_JSON.GET_VARCHAR2('sid');
    EXCEPTION
        WHEN OTHERS THEN
            RETURN NULL;
    END extract_sid_from_jwt;

    FUNCTION authenticate_user(
        p_username IN VARCHAR2,
        p_password IN VARCHAR2
    ) RETURN BOOLEAN IS
        v_payload    CLOB;
        v_resp       CLOB;
        v_status     NUMBER;
        v_session_id VARCHAR2(64);
        v_access     VARCHAR2(4000);
        v_refresh    VARCHAR2(4000);
        v_role       VARCHAR2(32);
        v_err_msg    VARCHAR2(1000);
    BEGIN
        set_standard_headers(NULL);
        APEX_JSON.INITIALIZE_CLOB_OUTPUT;
        APEX_JSON.OPEN_OBJECT;
        APEX_JSON.WRITE('email', LOWER(TRIM(p_username)));
        APEX_JSON.WRITE('password', p_password);
        APEX_JSON.CLOSE_OBJECT;
        v_payload := APEX_JSON.GET_CLOB_OUTPUT;
        APEX_JSON.FREE_OUTPUT;

        v_resp := APEX_WEB_SERVICE.MAKE_REST_REQUEST(
            p_url              => build_url('/api/v1/auth/login'),
            p_http_method      => 'POST',
            p_body             => v_payload,
            p_transfer_timeout => RIP_APEX.pkg_api_config.get_timeout_seconds()
        );
        v_status := APEX_WEB_SERVICE.g_status_code;

        IF v_status = 200 THEN
            APEX_JSON.PARSE(v_resp);
            v_session_id := APEX_JSON.GET_VARCHAR2('session_id');
            v_access     := APEX_JSON.GET_VARCHAR2('access_token');
            v_refresh    := APEX_JSON.GET_VARCHAR2('refresh_token');
            v_role       := APEX_JSON.GET_VARCHAR2('role');
            IF v_session_id IS NULL AND v_access IS NOT NULL THEN
                v_session_id := extract_sid_from_jwt(v_access);
            END IF;

            -- Restricted session items protected by Session State Protection (APX-05)
            APEX_UTIL.SET_SESSION_STATE('P_RIP_SESSION_ID', v_session_id);
            APEX_UTIL.SET_SESSION_STATE('P_RIP_ACCESS_TOKEN', v_access);
            APEX_UTIL.SET_SESSION_STATE('P_RIP_REFRESH_TOKEN', v_refresh);
            APEX_UTIL.SET_SESSION_STATE('P_RIP_ROLE', v_role);
            RETURN TRUE;
        END IF;

        BEGIN
            APEX_JSON.PARSE(v_resp);
            v_err_msg := APEX_JSON.GET_VARCHAR2('message');
        EXCEPTION
            WHEN OTHERS THEN
                v_err_msg := 'تعذر تسجيل الدخول. تحقق من البريد الإلكتروني وكلمة المرور.';
        END;
        APEX_UTIL.SET_CUSTOM_AUTH_STATUS(p_status => SUBSTR(v_err_msg, 1, 255));
        RETURN FALSE;
    EXCEPTION
        WHEN OTHERS THEN
            APEX_UTIL.SET_CUSTOM_AUTH_STATUS(
                p_status => 'خدمة المصادقة غير متاحة حالياً. حاول مجدداً.'
            );
            RETURN FALSE;
    END authenticate_user;

    PROCEDURE init_tenant_session IS
        v_sess_hex VARCHAR2(64);
    BEGIN
        v_sess_hex := APEX_UTIL.GET_SESSION_STATE('P_RIP_SESSION_ID');
        IF v_sess_hex IS NOT NULL THEN
            RIP_OWNER.pkg_ctx.set_tenant(HEXTORAW(REPLACE(v_sess_hex, '-', '')));
        END IF;
    END init_tenant_session;

    PROCEDURE cleanup_tenant_session IS
    BEGIN
        RIP_OWNER.pkg_ctx.clear_tenant();
    END cleanup_tenant_session;

    FUNCTION call_api_get(p_path IN VARCHAR2) RETURN CLOB IS
        v_token VARCHAR2(4000);
        v_resp  CLOB;
    BEGIN
        v_token := APEX_UTIL.GET_SESSION_STATE('P_RIP_ACCESS_TOKEN');
        set_standard_headers(v_token);
        v_resp := APEX_WEB_SERVICE.MAKE_REST_REQUEST(
            p_url              => build_url(p_path),
            p_http_method      => 'GET',
            p_transfer_timeout => RIP_APEX.pkg_api_config.get_timeout_seconds()
        );
        IF APEX_WEB_SERVICE.g_status_code = 401 AND try_refresh_access_token() THEN
            v_token := APEX_UTIL.GET_SESSION_STATE('P_RIP_ACCESS_TOKEN');
            set_standard_headers(v_token);
            v_resp := APEX_WEB_SERVICE.MAKE_REST_REQUEST(
                p_url              => build_url(p_path),
                p_http_method      => 'GET',
                p_transfer_timeout => RIP_APEX.pkg_api_config.get_timeout_seconds()
            );
        END IF;
        RETURN v_resp;
    END call_api_get;

    FUNCTION call_api_post_json(
        p_path      IN VARCHAR2,
        p_body_json IN CLOB,
        p_method    IN VARCHAR2 DEFAULT 'POST'
    ) RETURN CLOB IS
        v_token VARCHAR2(4000);
        v_resp  CLOB;
    BEGIN
        v_token := APEX_UTIL.GET_SESSION_STATE('P_RIP_ACCESS_TOKEN');
        set_standard_headers(v_token);
        v_resp := APEX_WEB_SERVICE.MAKE_REST_REQUEST(
            p_url              => build_url(p_path),
            p_http_method      => UPPER(p_method),
            p_body             => p_body_json,
            p_transfer_timeout => RIP_APEX.pkg_api_config.get_timeout_seconds()
        );
        IF APEX_WEB_SERVICE.g_status_code = 401 AND try_refresh_access_token() THEN
            v_token := APEX_UTIL.GET_SESSION_STATE('P_RIP_ACCESS_TOKEN');
            set_standard_headers(v_token);
            v_resp := APEX_WEB_SERVICE.MAKE_REST_REQUEST(
                p_url              => build_url(p_path),
                p_http_method      => UPPER(p_method),
                p_body             => p_body_json,
                p_transfer_timeout => RIP_APEX.pkg_api_config.get_timeout_seconds()
            );
        END IF;
        RETURN v_resp;
    END call_api_post_json;

    PROCEDURE logout_session IS
        v_refresh VARCHAR2(4000);
        v_payload CLOB;
        v_unused  CLOB;
    BEGIN
        v_refresh := APEX_UTIL.GET_SESSION_STATE('P_RIP_REFRESH_TOKEN');
        IF v_refresh IS NOT NULL THEN
            APEX_JSON.INITIALIZE_CLOB_OUTPUT;
            APEX_JSON.OPEN_OBJECT;
            APEX_JSON.WRITE('refresh_token', v_refresh);
            APEX_JSON.CLOSE_OBJECT;
            v_payload := APEX_JSON.GET_CLOB_OUTPUT;
            APEX_JSON.FREE_OUTPUT;
            v_unused := call_api_post_json('/api/v1/auth/logout', v_payload, 'POST');
        END IF;
        APEX_UTIL.SET_SESSION_STATE('P_RIP_SESSION_ID', NULL);
        APEX_UTIL.SET_SESSION_STATE('P_RIP_ACCESS_TOKEN', NULL);
        APEX_UTIL.SET_SESSION_STATE('P_RIP_REFRESH_TOKEN', NULL);
        APEX_UTIL.SET_SESSION_STATE('P_RIP_ROLE', NULL);
        cleanup_tenant_session();
    EXCEPTION
        WHEN OTHERS THEN
            cleanup_tenant_session();
    END logout_session;
END pkg_api_bridge;
/

REVOKE EXECUTE ON RIP_APEX.pkg_api_bridge FROM PUBLIC;
GRANT EXECUTE ON RIP_APEX.pkg_api_bridge TO RIP_APEX;
