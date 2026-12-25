"""Fail-closed Redis rate limiter and 24h Idempotency-Key store (AUT-08, API-14)."""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from redis import Redis
from redis.exceptions import RedisError

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.logging import get_logger

logger = get_logger(__name__)


def extract_client_ip(request: Request, settings: Settings) -> str:
    """Resolve client IP, trusting forwarding header ONLY from configured proxy CIDRs (AUT-08)."""
    peer_ip = request.client.host if request.client else "127.0.0.1"
    try:
        peer_addr = ipaddress.ip_address(peer_ip)
    except ValueError:
        return peer_ip

    is_trusted_proxy = False
    for net_str in settings.trusted_proxy_networks():
        try:
            if peer_addr in ipaddress.ip_network(net_str, strict=False):
                is_trusted_proxy = True
                break
        except ValueError:
            continue

    if is_trusted_proxy:
        header_val = request.headers.get(settings.client_ip_header, "")
        if header_val:
            first_ip = header_val.split(",")[0].strip()
            if first_ip:
                return first_ip
    return peer_ip


@dataclass
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_seconds: int


class RedisSecurityStore:
    """Redis-backed rate limiter (fail-closed) and Idempotency-Key cache."""

    def __init__(self, redis_client: Redis) -> None:
        self._redis = redis_client

    def ping(self) -> bool:
        try:
            return bool(self._redis.ping())
        except RedisError:
            return False

    def check_rate_limit(
        self,
        *,
        bucket: str,
        subject: str,
        max_requests: int,
        window_seconds: int,
    ) -> RateLimitResult:
        """Increment and enforce rate limit. Fails CLOSED if Redis is unavailable (AUT-08)."""
        key = f"rl:{bucket}:{subject}"
        try:
            pipe = self._redis.pipeline(transaction=True)
            pipe.incr(key)
            pipe.ttl(key)
            count, ttl = pipe.execute()
            if int(ttl) == -1:
                self._redis.expire(key, window_seconds)
                ttl = window_seconds
            count_int = int(count)
            ttl_int = max(1, int(ttl))
            if count_int > max_requests:
                raise AppError(
                    status_code=429,
                    code="RATE_LIMIT_EXCEEDED",
                    message_ar=(
                        f"تم تجاوز الحد المسموح من المحاولات. "
                        f"انتظر {ttl_int} ثانية ثم حاول مجدداً."
                    ),
                    message_en=f"Too many requests. Wait {ttl_int} seconds and try again.",
                    details={"retry_after_seconds": ttl_int},
                )
            return RateLimitResult(
                allowed=True,
                remaining=max(0, max_requests - count_int),
                retry_after_seconds=0,
            )
        except AppError:
            raise
        except RedisError as exc:
            logger.error("redis_rate_limit_fail_closed", bucket=bucket, error=str(exc))
            raise AppError(
                status_code=503,
                code="SERVICE_UNAVAILABLE",
                message_ar="خدمة الحماية من المعدل غير متاحة حالياً. حاول بعد قليل.",
                message_en=(
                    "Rate limiting protection is temporarily unavailable. "
                    "Please retry shortly."
                ),
            ) from exc

    def get_idempotent_response(self, scope: str, idempotency_key: str) -> dict[str, Any] | None:
        key = f"idem:{scope}:{idempotency_key}"
        try:
            raw = self._redis.get(key)
            if raw is None:
                return None
            return json.loads(str(raw))  # type: ignore[no-any-return]
        except RedisError as exc:
            logger.error("redis_idempotency_fail_closed", scope=scope, error=str(exc))
            raise AppError(
                status_code=503,
                code="SERVICE_UNAVAILABLE",
                message_ar="تعذر التحقق من مفتاح عدم التكرار حالياً. حاول لاحقاً.",
                message_en="Idempotency store is temporarily unavailable. Please retry.",
            ) from exc

    def save_idempotent_response(
        self, scope: str, idempotency_key: str, payload: dict[str, Any], ttl_seconds: int = 86400
    ) -> None:
        key = f"idem:{scope}:{idempotency_key}"
        try:
            self._redis.set(key, json.dumps(payload, default=str), ex=ttl_seconds)
        except RedisError as exc:
            logger.error("redis_idempotency_save_error", scope=scope, error=str(exc))
