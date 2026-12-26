"""Stage 7 static, security & contract tests for Oracle APEX (RIP_APEX) artifacts."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APEX_DIR = ROOT / "oracle_db" / "apex"


def test_apex_required_files_exist() -> None:
    expected = [
        APEX_DIR / "api_endpoint_config.sql",
        APEX_DIR / "pkg_api_bridge.sql",
        APEX_DIR / "rip_apex_app.sql",
        APEX_DIR / "custom_assets" / "dashboard.css",
        APEX_DIR / "custom_assets" / "dashboard.js",
        APEX_DIR / "custom_assets" / "fonts" / "README.md",
        ROOT / "scripts" / "e2e_apex_playwright.py",
    ]
    for path in expected:
        assert path.exists(), f"Missing Stage 7 APEX artifact: {path}"


def test_apex_base_url_single_source_and_no_browser_api_calls() -> None:
    """Enforce ARC-27, APX-11, APX-13, and AUT-13."""
    for sql_file in APEX_DIR.rglob("*.sql"):
        text = sql_file.read_text(encoding="utf-8")
        if sql_file.name != "api_endpoint_config.sql":
            assert not re.search(r"\bBASE_URL\b", text), (
                f"BASE_URL forbidden in {sql_file.name} (ARC-27)"
            )

    js_text = (APEX_DIR / "custom_assets" / "dashboard.js").read_text(encoding="utf-8")
    forbidden_js = [
        "fetch(",
        "XMLHttpRequest",
        "axios",
        "/api/v1",
        "Bearer ",
        "Authorization",
        "access_token",
        "refresh_token",
        "BASE_URL",
    ]
    for pattern in forbidden_js:
        assert pattern not in js_text, f"Forbidden browser API/token reference '{pattern}' in JS"


def test_apex_css_rtl_dark_mode_and_self_hosted_fonts_only() -> None:
    """Enforce APX-09 and APX-10: RTL, Dark Mode, Sage & Saffron palette, no external CDNs."""
    css_text = (APEX_DIR / "custom_assets" / "dashboard.css").read_text(encoding="utf-8")
    assert 'dir="rtl"' in css_text
    assert 'data-theme="dark"' in css_text
    assert "#1f4e3d" in css_text.lower()
    assert "#d4a24c" in css_text.lower()
    assert "@font-face" in css_text
    assert "fonts/Cairo-Regular.woff2" in css_text
    assert "http://" not in css_text and "https://" not in css_text


def test_apex_plsql_security_auth_context_and_bind_variables() -> None:
    """Enforce APX-01..08, AUT-12, COD-04, DB-07."""
    bridge_sql = (APEX_DIR / "pkg_api_bridge.sql").read_text(encoding="utf-8")
    app_sql = (APEX_DIR / "rip_apex_app.sql").read_text(encoding="utf-8")
    cfg_sql = (APEX_DIR / "api_endpoint_config.sql").read_text(encoding="utf-8")

    for name, sql_text in [
        ("pkg_api_bridge.sql", bridge_sql),
        ("rip_apex_app.sql", app_sql),
        ("api_endpoint_config.sql", cfg_sql),
    ]:
        assert "AUTHID DEFINER" in sql_text, f"{name} missing AUTHID DEFINER"
        assert "FROM PUBLIC" in sql_text.upper(), f"{name} missing REVOKE ... FROM PUBLIC"

    # Custom auth & restricted session items (AUT-12, APX-05)
    assert "authenticate_user" in bridge_sql
    assert "/api/v1/auth/login" in bridge_sql
    assert "/api/v1/auth/refresh" in bridge_sql
    assert "P_RIP_SESSION_ID" in bridge_sql
    assert "P_RIP_ACCESS_TOKEN" in bridge_sql
    assert "P_RIP_REFRESH_TOKEN" in bridge_sql
    assert "RIP_OWNER.pkg_ctx.set_tenant" in bridge_sql
    assert "RIP_OWNER.pkg_ctx.clear_tenant" in bridge_sql

    # App security settings (APX-01, APX-04, APX-05, APX-06, APX-07)
    assert "RIP_APEX" in app_sql
    assert "Session State Protection: ENABLED" in app_sql
    assert "HttpOnly = YES" in app_sql
    assert "frame-ancestors 'none'" in app_sql
    assert ":P3_SEARCH" in app_sql
    assert "is_any_tenant_role" in app_sql
    assert "is_manager_or_owner" in app_sql
    assert "is_owner_only" in app_sql
