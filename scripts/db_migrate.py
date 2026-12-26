"""Idempotent Oracle migration runner tracking applied versions in schema_versions (COD-09)."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "oracle_db" / "schema"
PLSQL_DIR = ROOT / "oracle_db" / "plsql"
ROLLBACK_DIR = SCHEMA_DIR / "rollback"


@dataclass(frozen=True)
class MigrationStep:
    version: str
    description: str
    sql_path: Path
    rollback_path: Path | None = None


MIGRATIONS: list[MigrationStep] = [
    MigrationStep(
        version="001_stage2_tables",
        description="Stage 2 base tables, schema_versions, and indexes",
        sql_path=SCHEMA_DIR / "01_tables.sql",
        rollback_path=ROLLBACK_DIR / "01_tables_rollback.sql",
    ),
    MigrationStep(
        version="002_stage2_views_context",
        description="Stage 2 RIP_CTX context, secured views, and least-privilege grants",
        sql_path=SCHEMA_DIR / "02_views_indexes.sql",
        rollback_path=ROLLBACK_DIR / "02_views_indexes_rollback.sql",
    ),
    MigrationStep(
        version="003_stage2_pkg_ids",
        description="Stage 2 pkg_ids UUID v7 package",
        sql_path=PLSQL_DIR / "pkg_ids.sql",
    ),
    MigrationStep(
        version="004_stage2_pkg_ctx",
        description="Stage 2 pkg_ctx context manager package",
        sql_path=PLSQL_DIR / "pkg_ctx.sql",
    ),
    MigrationStep(
        version="005_stage2_pkg_platform",
        description="Stage 2 pkg_platform narrow platform package",
        sql_path=PLSQL_DIR / "pkg_platform.sql",
    ),
    MigrationStep(
        version="006_stage2_pkg_inventory_alerts",
        description="Stage 2 pkg_inventory_alerts and DBMS_SCHEDULER job",
        sql_path=PLSQL_DIR / "pkg_inventory_alerts.sql",
    ),
    MigrationStep(
        version="007_stage3_auth_tables",
        description=(
            "Stage 3 auth, memberships, sessions, audit, notifications, and integration tables"
        ),
        sql_path=SCHEMA_DIR / "03_stage3_auth_tables.sql",
        rollback_path=ROLLBACK_DIR / "03_stage3_auth_tables_rollback.sql",
    ),
    MigrationStep(
        version="008_stage3_pkg_ctx_auth",
        description="Stage 3 pkg_ctx.set_tenant session validation",
        sql_path=PLSQL_DIR / "pkg_ctx_stage3.sql",
    ),
    MigrationStep(
        version="009_stage3_pkg_auth",
        description="Stage 3 pkg_auth identity, session rotation, and integration verification",
        sql_path=PLSQL_DIR / "pkg_auth.sql",
    ),
    MigrationStep(
        version="010_stage4_etl_tables",
        description="Stage 4 uploaded_files, ingestion_jobs, data_quality_issues and secured views",
        sql_path=SCHEMA_DIR / "04_stage4_etl_tables.sql",
        rollback_path=ROLLBACK_DIR / "04_stage4_etl_tables_rollback.sql",
    ),
    MigrationStep(
        version="011_stage4_pkg_etl_time",
        description="Stage 4 pkg_etl_time local business day helper matching Python ETL-12",
        sql_path=PLSQL_DIR / "pkg_etl_time.sql",
    ),
    MigrationStep(
        version="012_stage6_offer_feedback",
        description="Stage 6 offer_feedback table, index, and secured v_offer_feedback view",
        sql_path=SCHEMA_DIR / "05_stage6_ml_offers_tables.sql",
        rollback_path=ROLLBACK_DIR / "05_stage6_ml_offers_tables_rollback.sql",
    ),
    MigrationStep(
        version="013_stage10_commercial_tables",
        description="Stage 10 plans, subscriptions, receipts, TOTP, scheduler_locks, Trial seeder",
        sql_path=SCHEMA_DIR / "06_stage10_commercial_tables.sql",
        rollback_path=ROLLBACK_DIR / "06_stage10_commercial_tables_rollback.sql",
    ),
    MigrationStep(
        version="014_stage10_pkg_commercial",
        description="Stage 10 pkg_commercial public receipt verify and pkg_retention",
        sql_path=PLSQL_DIR / "pkg_commercial.sql",
    ),
]


def compute_checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def split_oracle_script(sql_text: str) -> list[str]:
    """Split SQL*Plus-style script into executable statements for python-oracledb."""
    statements: list[str] = []
    buffer: list[str] = []
    in_plsql_block = False

    for raw_line in sql_text.splitlines():
        stripped = raw_line.strip()
        upper = stripped.upper()

        if not buffer and (not stripped or stripped.startswith("--")):
            continue
        if (
            upper.startswith("WHENEVER SQLERROR")
            or upper.startswith("DEFINE ")
            or upper.startswith("UNDEFINE ")
        ):
            continue

        if stripped == "/":
            stmt = "\n".join(buffer).strip()
            if stmt:
                statements.append(stmt)
            buffer = []
            in_plsql_block = False
            continue

        if not buffer and re.match(
            r"^(DECLARE|BEGIN|CREATE\s+OR\s+REPLACE\s+(PACKAGE|PROCEDURE|FUNCTION|TRIGGER))\b",
            upper,
        ):
            in_plsql_block = True

        buffer.append(raw_line)

        if not in_plsql_block and stripped.endswith(";"):
            stmt = "\n".join(buffer).strip().rstrip(";").strip()
            if stmt:
                statements.append(stmt)
            buffer = []

    trailing = "\n".join(buffer).strip()
    if trailing:
        statements.append(trailing.rstrip(";").strip())

    return statements


def _connect_owner() -> Any:
    import oracledb

    dsn = os.environ.get("ORACLE_DSN", "localhost:1521/FREEPDB1")
    user = os.environ.get("ORACLE_OWNER_USER", "RIP_OWNER")
    password = os.environ["ORACLE_OWNER_PASSWORD"]
    return oracledb.connect(user=user, password=password, dsn=dsn)


def _applied_versions(cursor: Any) -> dict[str, str]:
    cursor.execute("SELECT COUNT(*) FROM user_tables WHERE table_name = 'SCHEMA_VERSIONS'")
    if cursor.fetchone()[0] == 0:
        return {}
    cursor.execute("SELECT version, checksum FROM RIP_OWNER.schema_versions")
    return {row[0]: row[1] for row in cursor.fetchall()}


def cmd_upgrade(target: str | None = None) -> int:
    with _connect_owner() as conn:
        with conn.cursor() as cur:
            applied = _applied_versions(cur)
            for step in MIGRATIONS:
                if not step.sql_path.exists():
                    print(f"Skipping unavailable migration {step.version}: {step.sql_path}")
                    continue
                checksum = compute_checksum(step.sql_path)
                if step.version in applied:
                    if applied[step.version] != checksum:
                        print(
                            f"WARNING: Checksum mismatch for {step.version} "
                            f"(db={applied[step.version][:8]}, file={checksum[:8]})"
                        )
                    else:
                        print(f"[SKIP] {step.version} already applied")
                else:
                    print(f"[APPLY] {step.version} — {step.description}")
                    statements = split_oracle_script(step.sql_path.read_text(encoding="utf-8"))
                    for stmt in statements:
                        try:
                            cur.execute(stmt)
                        except Exception as exc:
                            is_revoke = stmt.strip().upper().startswith("REVOKE ")
                            if not (is_revoke and "ORA-01927" in str(exc)):
                                raise
                    cur.execute(
                        """
                        MERGE INTO RIP_OWNER.schema_versions sv
                        USING (SELECT :ver AS version FROM DUAL) src
                        ON (sv.version = src.version)
                        WHEN MATCHED THEN
                            UPDATE SET description = :descr,
                                       checksum = :chk,
                                       updated_at = SYSTIMESTAMP
                        WHEN NOT MATCHED THEN
                            INSERT (version, description, checksum)
                            VALUES (:ver, :descr, :chk)
                        """,
                        {"ver": step.version, "descr": step.description, "chk": checksum},
                    )
                    conn.commit()
                    print(f"[OK] {step.version}")
                if target and step.version == target:
                    break
    return 0


def cmd_rollback(version: str) -> int:
    step = next((m for m in MIGRATIONS if m.version == version), None)
    if step is None or step.rollback_path is None or not step.rollback_path.exists():
        print(f"No rollback script available for version '{version}'", file=sys.stderr)
        return 1
    with _connect_owner() as conn:
        with conn.cursor() as cur:
            print(f"[ROLLBACK] {step.version}")
            statements = split_oracle_script(step.rollback_path.read_text(encoding="utf-8"))
            for stmt in statements:
                try:
                    cur.execute(stmt)
                except Exception as exc:
                    is_revoke = stmt.strip().upper().startswith("REVOKE ")
                    if not (is_revoke and "ORA-01927" in str(exc)):
                        raise
            cur.execute("SELECT COUNT(*) FROM user_tables WHERE table_name = 'SCHEMA_VERSIONS'")
            if cur.fetchone()[0] > 0:
                cur.execute(
                    "DELETE FROM RIP_OWNER.schema_versions WHERE version = :ver",
                    {"ver": step.version},
                )
            conn.commit()
            print(f"[OK] Rolled back {step.version}")
    return 0


def cmd_status() -> int:
    with _connect_owner() as conn:
        with conn.cursor() as cur:
            applied = _applied_versions(cur)
            for step in MIGRATIONS:
                state = "APPLIED" if step.version in applied else "PENDING"
                print(f"{state:8s} | {step.version:32s} | {step.description}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="RIP Oracle DB Migration Runner")
    sub = parser.add_subparsers(dest="command", required=True)
    up = sub.add_parser("upgrade", help="Apply pending migrations")
    up.add_argument("--target", help="Stop after applying this version")
    rb = sub.add_parser("rollback", help="Rollback a specific migration version")
    rb.add_argument("version", help="Migration version ID to roll back")
    sub.add_parser("status", help="Show migration status")

    args = parser.parse_args()
    if args.command == "upgrade":
        return cmd_upgrade(args.target)
    if args.command == "rollback":
        return cmd_rollback(args.version)
    return cmd_status()


if __name__ == "__main__":
    raise SystemExit(main())
