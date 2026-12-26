"""Static SQL & PL/SQL catalog compliance checks (DB-01..08, ARC-20..25, COD-04)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = ROOT / "oracle_db" / "schema"
PLSQL_DIR = ROOT / "oracle_db" / "plsql"


def _read_all_sql() -> tuple[str, str]:
    schema_sql = "\n".join(p.read_text(encoding="utf-8") for p in sorted(SCHEMA_DIR.glob("*.sql")))
    plsql_sql = "\n".join(p.read_text(encoding="utf-8") for p in sorted(PLSQL_DIR.glob("*.sql")))
    return schema_sql, plsql_sql


def test_no_float_columns_in_oracle_ddl() -> None:
    schema_sql, _ = _read_all_sql()
    assert not re.search(r"\b(BINARY_FLOAT|BINARY_DOUBLE|FLOAT)\b", schema_sql, re.IGNORECASE)


def test_all_tables_have_created_and_updated_at() -> None:
    schema_sql, _ = _read_all_sql()
    blocks = re.findall(
        r"CREATE TABLE\s+RIP_OWNER\.(\w+)\s*\((.*?)\n\s*\)\s*\]'",
        schema_sql,
        flags=re.DOTALL | re.IGNORECASE,
    )
    assert len(blocks) >= 21  # 14 Stage 2 + schema_versions + 7 Stage 3 = 22 tables
    for table_name, body in blocks:
        assert re.search(r"\bcreated_at\b", body, re.IGNORECASE), f"{table_name} missing created_at"
        assert re.search(r"\bupdated_at\b", body, re.IGNORECASE), f"{table_name} missing updated_at"
        if re.search(r"\brestaurant_id\b", body, re.IGNORECASE) and table_name.upper() not in {
            "EXCHANGE_RATES",
            "AUDIT_LOGS",
        }:
            assert re.search(
                rf"CREATE OR REPLACE VIEW\s+RIP_OWNER\.v_{table_name}\b",
                schema_sql,
                re.IGNORECASE,
            ), f"{table_name} missing secured view v_{table_name} (DB-08)"


def test_rip_admin_never_granted_business_objects() -> None:
    schema_sql, plsql_sql = _read_all_sql()
    combined = schema_sql + "\n" + plsql_sql
    forbidden_targets = [
        "SALES_UNIFIED",
        "V_SALES_UNIFIED",
        "INVENTORY",
        "V_INVENTORY",
        "EXPENSES",
        "V_EXPENSES",
        "PURCHASE_INVOICES",
        "V_PURCHASE_INVOICES",
        "AI_OFFERS",
        "V_AI_OFFERS",
        "OFFER_FEEDBACK",
        "V_OFFER_FEEDBACK",
        "UPLOADED_FILES",
        "V_UPLOADED_FILES",
        "INGESTION_JOBS",
        "V_INGESTION_JOBS",
        "DATA_QUALITY_ISSUES",
        "V_DATA_QUALITY_ISSUES",
    ]
    for line in combined.splitlines():
        if "RIP_ADMIN" in line.upper() and "GRANT" in line.upper():
            for target in forbidden_targets:
                assert target not in line.upper(), f"RIP_ADMIN granted {target} in: {line}"


def test_plsql_packages_declare_authid_and_revoke_public() -> None:
    for pkg_file in PLSQL_DIR.glob("*.sql"):
        text = pkg_file.read_text(encoding="utf-8")
        if re.search(r"CREATE\s+OR\s+REPLACE\s+PACKAGE\s+(?!BODY\b)", text, re.IGNORECASE):
            assert re.search(r"\bAUTHID\s+(DEFINER|CURRENT_USER)\b", text, re.IGNORECASE), (
                f"{pkg_file.name} missing explicit AUTHID (COD-04)"
            )
            assert "REVOKE EXECUTE ON" in text.upper() and "FROM PUBLIC" in text.upper(), (
                f"{pkg_file.name} missing REVOKE EXECUTE ... FROM PUBLIC (DB-07)"
            )


def test_audit_logs_immutable_trigger_exists() -> None:
    stage3_sql = (SCHEMA_DIR / "03_stage3_auth_tables.sql").read_text(encoding="utf-8")
    assert "trg_audit_logs_immutable" in stage3_sql
    assert "BEFORE UPDATE OR DELETE ON RIP_OWNER.audit_logs" in stage3_sql
    assert "GRANT SELECT, INSERT ON RIP_OWNER.v_audit_logs" in stage3_sql


def test_utplsql_isolation_suite_present() -> None:
    ut_path = ROOT / "oracle_db" / "tests" / "ut_tenant_isolation.sql"
    assert ut_path.exists()
    content = ut_path.read_text(encoding="utf-8")
    assert "test_permanent_catalog_audit" in content
    assert "test_cross_tenant_isolation" in content
    assert "test_admin_cannot_access_business_data" in content
