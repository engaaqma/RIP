"""Password hashing (argon2id), JWT tokens with kid rotation, and API key helpers."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError

COMMON_WEAK_PASSWORDS = frozenset(
    {
        "1234567890",
        "password123",
        "admin12345",
        "qwerty12345",
        "restaurant123",
        "changeme123",
        "0000000000",
        "1111111111",
    }
)


class PasswordService:
    """Argon2id password policy and hashing service (AUT-03)."""

    def __init__(self, settings: Settings) -> None:
        self._hasher = PasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_cost,
            parallelism=settings.argon2_parallelism,
        )
        # Precomputed dummy hash for constant-work timing equalization when user is missing (AUT-07)
        self.dummy_hash = self._hasher.hash("DummyConstantWork!2026#RIP")

    def validate_strength(self, password: str) -> None:
        if len(password) < 10:
            raise AppError(
                status_code=422,
                code="WEAK_PASSWORD",
                message_ar="كلمة المرور قصيرة جداً. أدخل 10 أحرف على الأقل.",
                message_en="Password must be at least 10 characters long.",
            )
        if password.lower() in COMMON_WEAK_PASSWORDS or len(set(password)) < 4:
            raise AppError(
                status_code=422,
                code="WEAK_PASSWORD",
                message_ar="كلمة المرور شائعة أو ضعيفة. اختر كلمة مرور أقوى.",
                message_en="Password is too common or weak. Choose a stronger password.",
            )

    def hash_password(self, password: str, *, check_strength: bool = True) -> str:
        if check_strength:
            self.validate_strength(password)
        return self._hasher.hash(password)

    def verify_password(self, password: str, password_hash: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except VerifyMismatchError:
            return False
        except Exception:
            return False


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: UUID
    session_id: UUID
    is_platform_admin: bool
    kid: str


class JwtService:
    """Short-lived JWT Access Token creation & verification with kid rotation (AUT-04)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def create_access_token(
        self,
        *,
        user_id: UUID,
        session_id: UUID,
        is_platform_admin: bool,
    ) -> tuple[str, int]:
        now = datetime.now(UTC)
        expires_in = self._settings.jwt_access_expire_minutes * 60
        exp = now + timedelta(seconds=expires_in)
        kid = self._settings.jwt_current_kid
        secret = self._settings.jwt_keyring().get(kid)
        if not secret:
            raise RuntimeError("JWT_SECRET_V1 (>= 32 bytes) must be configured in environment")
        payload: dict[str, Any] = {
            "sub": str(user_id),
            "sid": str(session_id),
            "adm": is_platform_admin,
            "typ": "access",
            "iat": int(now.timestamp()),
            "exp": int(exp.timestamp()),
        }
        token = jwt.encode(
            payload,
            secret,
            algorithm=self._settings.jwt_algorithm,
            headers={"kid": kid},
        )
        return token, expires_in

    def decode_access_token(self, token: str) -> AccessTokenClaims:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AppError(
                status_code=401,
                code="UNAUTHORIZED",
                message_ar="رمز الدخول غير صالح. يرجى تسجيل الدخول مجدداً.",
                message_en="Invalid access token. Please sign in again.",
            ) from exc

        kid = str(header.get("kid") or "")
        keyring = self._settings.jwt_keyring()
        secret = keyring.get(kid)
        if not secret:
            raise AppError(
                status_code=401,
                code="UNAUTHORIZED",
                message_ar="انتهت صلاحية مفتاح الجلسة. يرجى تسجيل الدخول مجدداً.",
                message_en="Token key identifier is unknown or expired. Please sign in again.",
            )

        try:
            payload = jwt.decode(
                token,
                secret,
                algorithms=[self._settings.jwt_algorithm],
                options={"require": ["sub", "sid", "exp", "iat", "typ"]},
            )
            if payload.get("typ") != "access":
                raise jwt.InvalidTokenError("Invalid token type")
            return AccessTokenClaims(
                user_id=UUID(str(payload["sub"])),
                session_id=UUID(str(payload["sid"])),
                is_platform_admin=bool(payload.get("adm", False)),
                kid=kid,
            )
        except jwt.ExpiredSignatureError as exc:
            raise AppError(
                status_code=401,
                code="TOKEN_EXPIRED",
                message_ar="انتهت الجلسة المؤقتة. جارٍ التجديد أو إعادة تسجيل الدخول.",
                message_en="Access token expired. Refresh or sign in again.",
            ) from exc
        except (jwt.PyJWTError, ValueError) as exc:
            raise AppError(
                status_code=401,
                code="UNAUTHORIZED",
                message_ar="رمز الدخول غير صالح. يرجى تسجيل الدخول مجدداً.",
                message_en="Invalid access token. Please sign in again.",
            ) from exc


def generate_refresh_token() -> str:
    """Generate a high-entropy opaque refresh token (>= 256 bits)."""
    return secrets.token_urlsafe(48)


def hash_sha256(raw_secret: str) -> str:
    """Return hex SHA-256 digest for refresh tokens and API keys (AUT-04, AUT-15)."""
    return hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()


def generate_integration_api_key() -> tuple[str, str, str]:
    """Return (plaintext_key, key_prefix, key_sha256_hash) with >= 256-bit entropy (AUT-15)."""
    raw_token = secrets.token_urlsafe(36)
    plaintext = f"rip_live_{raw_token}"
    prefix = plaintext[:16]
    return plaintext, prefix, hash_sha256(plaintext)
