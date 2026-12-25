"""Structured JSON logging with request_id injection and secret redaction (INF-09, API-05)."""

from __future__ import annotations

import logging
from collections.abc import MutableMapping
from contextvars import ContextVar
from typing import Any

import structlog

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="no-request-id")

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "new_password",
        "current_password",
        "temp_password",
        "password_hash",
        "token",
        "access_token",
        "refresh_token",
        "refresh_token_hash",
        "authorization",
        "x-api-key",
        "api_key",
        "secret",
        "jwt_secret",
        "totp_secret",
    }
)


def _redact_dict(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).lower() in SENSITIVE_KEYS:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = _redact_dict(v)
        return cleaned
    if isinstance(obj, list):
        return [_redact_dict(item) for item in obj]
    return obj


def _add_request_id(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    event_dict.setdefault("request_id", request_id_ctx.get())
    return _redact_dict(dict(event_dict))  # type: ignore[no-any-return]


def configure_logging(log_level: str = "INFO") -> None:
    """Configure structlog JSON renderer."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.add_log_level,
            _add_request_id,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> Any:
    """Return a bound structlog logger."""
    return structlog.get_logger(name)
