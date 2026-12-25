"""Health and readiness probe endpoints (API-08)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.dependencies import get_app_settings, get_oracle_pool, get_redis_store
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore

router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness probe."""
    return {"status": "ok"}


@router.get("/readyz")
def readyz(
    request: Request,
    oracle_pool: OraclePoolManager = Depends(get_oracle_pool),
    redis_store: RedisSecurityStore = Depends(get_redis_store),
    settings: Settings = Depends(get_app_settings),
) -> JSONResponse:
    """Readiness probe verifying Oracle and Redis connectivity (API-08)."""
    oracle_ok = oracle_pool.ping()
    if (
        not oracle_ok
        and getattr(oracle_pool, "_app_pool", None) is None
        and settings.oracle_app_password
        and getattr(request.app.state, "auth_repo", None) is None
    ):
        try:
            oracle_pool.init_pools()
            oracle_ok = oracle_pool.ping()
        except Exception:
            oracle_ok = False
    redis_ok = redis_store.ping()
    status_code = 200 if (oracle_ok and redis_ok) else 503
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ready" if status_code == 200 else "degraded",
            "checks": {
                "oracle": "ok" if oracle_ok else "unavailable",
                "redis": "ok" if redis_ok else "unavailable",
            },
        },
    )
