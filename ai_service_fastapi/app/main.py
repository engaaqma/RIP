"""FastAPI application entrypoint, security headers, request_id, and error handlers."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis import Redis

from ai_service_fastapi.app.config import Settings, get_settings
from ai_service_fastapi.app.core.errors import AppError, ErrorEnvelope
from ai_service_fastapi.app.core.logging import configure_logging, get_logger, request_id_ctx
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.routers import (
    admin,
    algorithms,
    analytics,
    auth,
    commercial,
    health,
    ml,
    offers,
    operations_4b,
    restaurant_security,
    uploads,
)
from ai_service_fastapi.app.services.rate_limiter import RedisSecurityStore

logger = get_logger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    settings: Settings = app.state.settings
    configure_logging(settings.log_level)
    oracle_pool: OraclePoolManager | None = getattr(app.state, "oracle_pool", None)
    if oracle_pool is not None:
        try:
            oracle_pool.init_pools()
        except Exception as exc:
            logger.warning("oracle_pool_init_failed", error=str(exc))
    yield
    if oracle_pool is not None:
        oracle_pool.close()


def create_app(
    *,
    settings: Settings | None = None,
    oracle_pool: OraclePoolManager | None = None,
    redis_store: RedisSecurityStore | None = None,
    auth_repo: Any | None = None,
    etl_repo: Any | None = None,
    ml_offers_repo: Any | None = None,
    commercial_repo: Any | None = None,
    storage_backend: Any | None = None,
    job_dispatcher: Any | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    app = FastAPI(
        title="Restaurant Intelligence Platform (RIP) API",
        version="1.0.0",
        description=(
            "Identity, Tenant Isolation, ETL, Analytics, ML, Offers & Commercial (Stages 1-10)"
        ),
        lifespan=_lifespan,
    )
    app.state.settings = cfg
    app.state.oracle_pool = oracle_pool or OraclePoolManager(cfg)
    app.state.redis_store = redis_store or RedisSecurityStore(
        Redis.from_url(cfg.redis_url, decode_responses=True, socket_timeout=2.0)
    )
    if auth_repo is not None:
        app.state.auth_repo = auth_repo
    if etl_repo is not None:
        app.state.etl_repo = etl_repo
    if ml_offers_repo is not None:
        app.state.ml_offers_repo = ml_offers_repo
    if commercial_repo is not None:
        app.state.commercial_repo = commercial_repo
    if storage_backend is not None:
        app.state.storage_backend = storage_backend
    if job_dispatcher is not None:
        app.state.job_dispatcher = job_dispatcher

    # Strict CORS allowlist (API-07, AUT-13: no APEX browser origin)
    origins = cfg.cors_origins_list()
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
        )

    @app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next: Any) -> Any:
        req_id = request.headers.get("X-Request-ID") or str(uuid4())
        token = request_id_ctx.set(req_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            if request.url.scheme == "https" or request.headers.get("X-Forwarded-Proto") == "https":
                response.headers["Strict-Transport-Security"] = (
                    "max-age=31536000; includeSubDomains"
                )
            return response
        finally:
            request_id_ctx.reset(token)

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        envelope = ErrorEnvelope(
            code=exc.code,
            message=exc.formatted_message(),
            request_id=request_id_ctx.get(),
            details=exc.details,
        )
        return JSONResponse(status_code=exc.status_code, content=envelope.model_dump())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        envelope = ErrorEnvelope(
            code="VALIDATION_ERROR",
            message=(
                "البيانات المدخلة غير مكتملة أو بصيغة غير صحيحة. راجع الحقول المطلوبة. "
                "| Invalid request input."
            ),
            request_id=request_id_ctx.get(),
            details={"errors": exc.errors()},
        )
        return JSONResponse(status_code=422, content=envelope.model_dump())

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        # SEC-09: never expose internal SQL, paths, or stack traces to callers
        logger.error("unhandled_exception", error_type=type(exc).__name__)
        envelope = ErrorEnvelope(
            code="INTERNAL_ERROR",
            message=(
                "حدث خطأ غير متوقع في الخادم. حاول مجدداً أو تواصل مع الدعم. "
                "| Unexpected internal error."
            ),
            request_id=request_id_ctx.get(),
        )
        return JSONResponse(status_code=500, content=envelope.model_dump())

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(restaurant_security.router)
    app.include_router(uploads.router)
    app.include_router(operations_4b.router)
    app.include_router(analytics.router)
    app.include_router(algorithms.router)
    app.include_router(ml.router)
    app.include_router(offers.router)
    app.include_router(commercial.router)

    return app


app = create_app()
