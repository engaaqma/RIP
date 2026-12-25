"""Oracle connection pool and tenant-isolated context lifecycle (TEN-02, TEN-03, TEN-05)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import oracledb

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid_to_raw16
from ai_service_fastapi.app.core.logging import get_logger

logger = get_logger(__name__)

FORBIDDEN_RUNTIME_USERS = frozenset({"SYS", "SYSTEM", "RIP_OWNER"})


def _map_oracle_ctx_error(exc: oracledb.Error) -> AppError:
    msg = str(exc)
    if "ACCOUNT_SUSPENDED" in msg:
        return AppError(
            status_code=403,
            code="ACCOUNT_SUSPENDED",
            message_ar="تم تعليق الحساب أو المطعم. تواصل مع إدارة المنصة.",
            message_en="Account or restaurant is suspended. Contact platform support.",
        )
    if "MEMBERSHIP_INACTIVE" in msg:
        return AppError(
            status_code=403,
            code="MEMBERSHIP_INACTIVE",
            message_ar="عضويتك في هذا المطعم غير نشطة.",
            message_en="Your membership in this restaurant is inactive.",
        )
    if "ORA-20403" in msg or "FORBIDDEN" in msg:
        return AppError(
            status_code=403,
            code="FORBIDDEN",
            message_ar="ليست لديك الصلاحية الكافية لتنفيذ هذا الإجراء.",
            message_en="You do not have permission to perform this action.",
        )
    if "ORA-20401" in msg or "UNAUTHORIZED" in msg or "SESSION_" in msg:
        return AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message_ar="الجلسة غير صالحة أو منتهية. يرجى تسجيل الدخول مجدداً.",
            message_en="Session is invalid or expired. Please sign in again.",
        )
    if "ORA-20404" in msg:
        return AppError(
            status_code=404,
            code="NOT_FOUND",
            message_ar="المورد المطلوب غير موجود.",
            message_en="Requested resource was not found.",
        )
    logger.error("oracle_context_error", error=msg)
    return AppError(
        status_code=503,
        code="DATABASE_UNAVAILABLE",
        message_ar="تعذر التحقق من جلسة قاعدة البيانات حالياً. حاول مرة أخرى.",
        message_en="Database session verification failed temporarily. Please retry.",
    )


class OraclePoolManager:
    """Manages RIP_APP and RIP_JOBS pools with strict context setup and cleanup (TEN-05)."""

    def __init__(self, settings: Settings) -> None:
        if settings.oracle_app_user.upper() in FORBIDDEN_RUNTIME_USERS:
            raise ValueError("Runtime app pool must never connect as SYS/SYSTEM/RIP_OWNER (TEN-11)")
        if settings.oracle_jobs_user.upper() in FORBIDDEN_RUNTIME_USERS:
            raise ValueError(
                "Runtime jobs pool must never connect as SYS/SYSTEM/RIP_OWNER (TEN-11)"
            )
        self._settings = settings
        self._app_pool: oracledb.ConnectionPool | None = None
        self._jobs_pool: oracledb.ConnectionPool | None = None

    def init_pools(self) -> None:
        if self._app_pool is None:
            self._app_pool = oracledb.create_pool(
                user=self._settings.oracle_app_user,
                password=self._settings.oracle_app_password,
                dsn=self._settings.oracle_dsn,
                min=self._settings.oracle_pool_min,
                max=self._settings.oracle_pool_max,
                increment=self._settings.oracle_pool_increment,
            )

    def init_jobs_pool(self) -> None:
        if self._jobs_pool is None:
            self._jobs_pool = oracledb.create_pool(
                user=self._settings.oracle_jobs_user,
                password=self._settings.oracle_jobs_password,
                dsn=self._settings.oracle_dsn,
                min=1,
                max=max(2, self._settings.oracle_pool_min),
                increment=1,
            )

    def close(self) -> None:
        if self._app_pool is not None:
            self._app_pool.close(force=True)
            self._app_pool = None
        if self._jobs_pool is not None:
            self._jobs_pool.close(force=True)
            self._jobs_pool = None

    def ping(self) -> bool:
        if self._app_pool is None:
            return False
        try:
            with self._app_pool.acquire() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1 FROM DUAL")
                    return cur.fetchone() is not None
        except Exception:
            return False

    @contextmanager
    def acquire_app_connection(self) -> Generator[Any, None, None]:
        """Acquire clean RIP_APP connection without tenant context."""
        if self._app_pool is None:
            self.init_pools()
        assert self._app_pool is not None
        with self._app_pool.acquire() as conn:
            try:
                with conn.cursor() as cur:
                    cur.callproc("RIP_OWNER.pkg_ctx.clear_tenant")
                yield conn
            finally:
                try:
                    with conn.cursor() as cur:
                        cur.callproc("RIP_OWNER.pkg_ctx.clear_tenant")
                except Exception:
                    logger.warning("clear_tenant_failed_on_app_release")

    @contextmanager
    def acquire_tenant_connection(self, session_id: UUID) -> Generator[Any, None, None]:
        """Acquire RIP_APP connection, bind RIP_CTX via set_tenant, and ALWAYS clear."""
        if self._app_pool is None:
            self.init_pools()
        assert self._app_pool is not None
        sid_raw = uuid_to_raw16(session_id)
        with self._app_pool.acquire() as conn:
            try:
                with conn.cursor() as cur:
                    try:
                        cur.callproc("RIP_OWNER.pkg_ctx.set_tenant", [sid_raw])
                    except oracledb.Error as exc:
                        raise _map_oracle_ctx_error(exc) from exc
                yield conn
            finally:
                try:
                    with conn.cursor() as cur:
                        cur.callproc("RIP_OWNER.pkg_ctx.clear_tenant")
                except Exception:
                    logger.warning("clear_tenant_failed_on_release")

    @contextmanager
    def acquire_job_connection(self, restaurant_id: UUID) -> Generator[Any, None, None]:
        """Acquire RIP_JOBS connection, bind RIP_CTX via set_job_tenant, and ALWAYS clear."""
        if self._jobs_pool is None:
            self.init_jobs_pool()
        assert self._jobs_pool is not None
        rest_raw = uuid_to_raw16(restaurant_id)
        with self._jobs_pool.acquire() as conn:
            try:
                with conn.cursor() as cur:
                    try:
                        cur.callproc("RIP_OWNER.pkg_ctx.set_job_tenant", [rest_raw])
                    except oracledb.Error as exc:
                        raise _map_oracle_ctx_error(exc) from exc
                yield conn
            finally:
                try:
                    with conn.cursor() as cur:
                        cur.callproc("RIP_OWNER.pkg_ctx.clear_tenant")
                except Exception:
                    logger.warning("clear_job_tenant_failed_on_release")
