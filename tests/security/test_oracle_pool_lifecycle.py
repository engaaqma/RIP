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
