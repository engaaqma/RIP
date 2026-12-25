"""Live integration test fixtures enforcing TEN-11 (operational Oracle accounts only)."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path
from typing import Any

import oracledb
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from redis import Redis

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.db.oracle_client import FORBIDDEN_RUNTIME_USERS, OraclePoolManager
from ai_service_fastapi.app.main import create_app
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore

ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = ROOT / ".env"

ALLOWED_ADMIN_USER = "RIP_ADMIN"


def _load_env() -> dict[str, str]:
    raw = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    merged: dict[str, str] = {}
    for k, v in raw.items():
        if k and v is not None:
            merged[k] = v
    for k, v in os.environ.items():
        merged[k] = v
    return merged


def _assert_not_privileged(username: str) -> None:
    upper = username.strip().upper()
    if upper in FORBIDDEN_RUNTIME_USERS or upper in {"DBA", "SYSDBA", "SYSOPER"}:
        raise RuntimeError(
            f"TEN-11 violation: integration tests must never connect as '{username}'"
        )


@pytest.fixture(scope="session")
def env_map() -> dict[str, str]:
    return _load_env()


@pytest.fixture(scope="session")
def live_settings(env_map: dict[str, str]) -> Settings:
    app_user = env_map.get("ORACLE_APP_USER", "RIP_APP")
    jobs_user = env_map.get("ORACLE_JOBS_USER", "RIP_JOBS")
    _assert_not_privileged(app_user)
    _assert_not_privileged(jobs_user)

    redis_pwd = env_map["REDIS_PASSWORD"]
    return Settings(
        oracle_dsn="localhost:1521/FREEPDB1",
        oracle_app_user=app_user,
        oracle_app_password=env_map["ORACLE_APP_PASSWORD"],
        oracle_jobs_user=jobs_user,
        oracle_jobs_password=env_map["ORACLE_JOBS_PASSWORD"],
        oracle_pool_min=2,
        oracle_pool_max=6,
        oracle_pool_increment=1,
        redis_url=f"redis://:{redis_pwd}@127.0.0.1:6379/1",
        jwt_current_kid=env_map.get("JWT_CURRENT_KID", "v1"),
        jwt_secret_v1=env_map["JWT_SECRET_V1"],
        jwt_access_expire_minutes=15,
        jwt_refresh_expire_days=14,
        rate_limit_login_max=50,
        rate_limit_login_window_seconds=300,
        rate_limit_refresh_max=50,
        rate_limit_refresh_window_seconds=300,
        lockout_threshold=5,
        lockout_base_seconds=60,
        lockout_max_seconds=3600,
        argon2_time_cost=1,
        argon2_memory_cost=8192,
        argon2_parallelism=1,
    )


@pytest.fixture(scope="session")
def oracle_pool(live_settings: Settings) -> Generator[OraclePoolManager, None, None]:
    pool = OraclePoolManager(live_settings)
    pool.init_pools()
    pool.init_jobs_pool()
    try:
        yield pool
    finally:
        pool.close()


@pytest.fixture(scope="session")
def redis_client(live_settings: Settings) -> Generator[Redis, None, None]:
    client = Redis.from_url(live_settings.redis_url, decode_responses=True, socket_timeout=2.0)
    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()


@pytest.fixture(scope="session")
def redis_store(redis_client: Redis) -> RedisSecurityStore:
    return RedisSecurityStore(redis_client)


@pytest.fixture(scope="session")
def live_client(
    live_settings: Settings,
    oracle_pool: OraclePoolManager,
    redis_store: RedisSecurityStore,
) -> Generator[TestClient, None, None]:
    app = create_app(
        settings=live_settings,
        oracle_pool=oracle_pool,
        redis_store=redis_store,
    )
    with TestClient(app) as client:
        yield client


@pytest.fixture(scope="session")
def admin_db_conn(env_map: dict[str, str]) -> Generator[Any, None, None]:
    admin_user = env_map.get("ORACLE_ADMIN_USER", ALLOWED_ADMIN_USER)
    _assert_not_privileged(admin_user)
    conn = oracledb.connect(
        user=admin_user,
        password=env_map["ORACLE_ADMIN_PASSWORD"],
        dsn="localhost:1521/FREEPDB1",
    )
    try:
        yield conn
    finally:
        conn.close()
