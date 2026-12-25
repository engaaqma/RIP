"""Bilingual error envelopes and domain exceptions (API-04, COD-06, SEC-09, UX-02)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class ErrorEnvelope(BaseModel):
    """Standard API error payload."""

    code: str
    message: str
    request_id: str
    details: dict[str, Any] | None = None


class AppError(Exception):
    """Application exception mapped cleanly to ErrorEnvelope without leaking internals."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message_ar: str,
        message_en: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message_ar = message_ar
        self.message_en = message_en
        self.details = details
        super().__init__(f"{code}: {message_en}")

    def formatted_message(self) -> str:
        return f"{self.message_ar} | {self.message_en}"
