"""Unit tests for OraclePoolManager context lifecycle and tenant isolation guards (TEN-05/11)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager


def test_runtime_pool_forbids_sys_and_rip_owner() -> None:
    with pytest.raises(ValueError):
        OraclePoolManager(Settings(oracle_app_user="RIP_OWNER"))
    with pytest.raises(ValueError):
        OraclePoolManager(Settings(oracle_app_user="SYS"))
    with pytest.raises(ValueError):
        OraclePoolManager(Settings(oracle_jobs_user="RIP_OWNER"))


def test_tenant_context_always_cleared_even_on_exception_and_across_requests() -> None:
    calls: list[tuple[str, Any]] = []

    class FakeCursor:
        def __enter__(self) -> FakeCursor:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def callproc(self, name: str, params: list[Any] | None = None) -> None:
            calls.append((name, params))

    class FakeConn:
        def cursor(self) -> FakeCursor:
            return FakeCursor()

    class FakePool:
        @contextmanager
        def acquire(self):
            yield FakeConn()

        def close(self, force: bool = False) -> None:
            pass

    manager = OraclePoolManager(Settings())
    with patch("oracledb.create_pool", return_value=FakePool()):
        sid1 = uuid4()
        sid2 = uuid4()

        # Request 1 raises mid-flight -> clear_tenant MUST still run
        with pytest.raises(RuntimeError):
            with manager.acquire_tenant_connection(sid1):
                raise RuntimeError("simulated handler crash")

        # Request 2 on same pool gets fresh context and clears on exit
        with manager.acquire_tenant_connection(sid2):
            pass

        # Job connection uses set_job_tenant and clears on exit
        rid = uuid4()
        with manager.acquire_job_connection(rid):
            pass

    proc_names = [c[0] for c in calls]
    assert proc_names == [
        "RIP_OWNER.pkg_ctx.set_tenant",
        "RIP_OWNER.pkg_ctx.clear_tenant",
        "RIP_OWNER.pkg_ctx.set_tenant",
        "RIP_OWNER.pkg_ctx.clear_tenant",
        "RIP_OWNER.pkg_ctx.set_job_tenant",
        "RIP_OWNER.pkg_ctx.clear_tenant",
    ]
    assert calls[0][1] == [sid1.bytes]
    assert calls[2][1] == [sid2.bytes]
    assert calls[4][1] == [rid.bytes]
    manager.close()


def test_ping_returns_false_when_uninitialized_or_broken() -> None:
    manager = OraclePoolManager(Settings())
    assert manager.ping() is False
    mock_pool = MagicMock()
    mock_pool.acquire.side_effect = RuntimeError("db down")
    manager._app_pool = mock_pool
    assert manager.ping() is False


def test_map_oracle_ctx_error_distinguishes_all_codes() -> None:
    from ai_service_fastapi.app.db.oracle_client import _map_oracle_ctx_error

    assert (
        _map_oracle_ctx_error(Exception("ORA-20403: ACCOUNT_SUSPENDED")).code == "ACCOUNT_SUSPENDED"
    )  # type: ignore[arg-type]
    assert (
        _map_oracle_ctx_error(Exception("ORA-20403: MEMBERSHIP_INACTIVE")).code
        == "MEMBERSHIP_INACTIVE"
    )  # type: ignore[arg-type]
    assert _map_oracle_ctx_error(Exception("ORA-20403: FORBIDDEN")).code == "FORBIDDEN"  # type: ignore[arg-type]
    assert _map_oracle_ctx_error(Exception("ORA-20401: SESSION_REVOKED")).code == "UNAUTHORIZED"  # type: ignore[arg-type]
    assert _map_oracle_ctx_error(Exception("ORA-20404: NOT_FOUND")).code == "NOT_FOUND"  # type: ignore[arg-type]
    assert (
        _map_oracle_ctx_error(Exception("ORA-12541: TNS no listener")).code
        == "DATABASE_UNAVAILABLE"
    )  # type: ignore[arg-type]


def test_readyz_lazy_pool_init_fallback() -> None:
    from fastapi.testclient import TestClient

    from ai_service_fastapi.app.main import create_app
    from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore

    mock_redis = MagicMock()
    mock_redis.ping.return_value = True
    mock_pool = MagicMock()
    mock_pool._app_pool = None
    mock_pool.ping.side_effect = [False, True]
    mock_pool.init_pools.return_value = None

    app = create_app(
        settings=Settings(oracle_app_password="secret-password-placeholder"),
        oracle_pool=mock_pool,
        redis_store=RedisSecurityStore(mock_redis),
    )
    res = TestClient(app).get("/readyz")
    assert res.status_code == 200
    assert res.json() == {"status": "ready", "checks": {"oracle": "ok", "redis": "ok"}}
    mock_pool.init_pools.assert_called_once()
