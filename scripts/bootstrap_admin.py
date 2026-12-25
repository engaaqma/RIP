"""One-time Platform Admin bootstrap script reading credentials strictly from env (AUT-10)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import oracledb

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_service_fastapi.app.config import get_settings  # noqa: E402
from ai_service_fastapi.app.core.ids import uuid7, uuid_to_raw16  # noqa: E402
from ai_service_fastapi.app.core.security import PasswordService  # noqa: E402


def main() -> int:
    email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
    full_name = os.environ.get("BOOTSTRAP_ADMIN_NAME", "Platform Administrator").strip()
    password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")

    if not email or not password:
        print(
            "BOOTSTRAP_ADMIN_EMAIL and BOOTSTRAP_ADMIN_PASSWORD must be set in environment.",
            file=sys.stderr,
        )
        return 1

    settings = get_settings()
    pwd_svc = PasswordService(settings)
    pwd_svc.validate_strength(password)
    pwd_hash = pwd_svc.hash_password(password)

    dsn = os.environ.get("ORACLE_DSN", settings.oracle_dsn)
    owner_user = os.environ.get("ORACLE_OWNER_USER", "RIP_OWNER")
    owner_pwd = os.environ["ORACLE_OWNER_PASSWORD"]

    user_id = uuid7()
    with oracledb.connect(user=owner_user, password=owner_pwd, dsn=dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM RIP_OWNER.users "
                "WHERE is_platform_admin = 1 AND deleted_at IS NULL"
            )
            if int(cur.fetchone()[0]) > 0:
                print("Platform admin already exists; bootstrap skipped.")
                return 0

            cur.execute(
                """
                INSERT INTO RIP_OWNER.users (
                    id, email, full_name, password_hash,
                    is_platform_admin, is_active, must_change_password
                ) VALUES (
                    :user_id, :email, :fname, :phash, 1, 1, 1
                )
                """,
                {
                    "user_id": uuid_to_raw16(user_id),
                    "email": email,
                    "fname": full_name,
                    "phash": pwd_hash,
                },
            )
        conn.commit()
    print(f"Bootstrapped initial platform admin ({email}) with must_change_password=1.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
