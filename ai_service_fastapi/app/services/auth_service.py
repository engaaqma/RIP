"""Authentication, token rotation, reuse detection, lockout, and suspension service."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from ai_service_fastapi.app.config import Settings
from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.core.logging import get_logger
from ai_service_fastapi.app.core.security import (
    JwtService,
    PasswordService,
    generate_refresh_token,
    hash_sha256,
)
from ai_service_fastapi.app.db.repository import AuthRepository
from ai_service_fastapi.app.schemas.auth import (
    CreateRestaurantRequest,
    CreateRestaurantResponse,
    RoleType,
    TokenPairResponse,
)

logger = get_logger(__name__)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class AuthService:
    """Implements AUT-01..AUT-15 and TEN-06."""

    def __init__(
        self,
        *,
        settings: Settings,
        repo: AuthRepository,
        passwords: PasswordService,
        jwt_service: JwtService,
    ) -> None:
        self._settings = settings
        self._repo = repo
        self._passwords = passwords
        self._jwt = jwt_service

    def login(
        self, *, email: str, password: str, request_id: str, ip_address: str
    ) -> TokenPairResponse:
        normalized_email = email.strip().lower()
        candidate = self._repo.get_login_candidate(normalized_email)
        now = datetime.now(UTC)

        if candidate is None:
            # Equalize Argon2id work so missing accounts are indistinguishable (AUT-07)
            self._passwords.verify_password(password, self._passwords.dummy_hash)
            self._repo.insert_audit_log(
                restaurant_id=None,
                actor_user_id=None,
                event_type="LOGIN_FAILED",
                target_type="user",
                target_id=None,
                metadata={"reason": "invalid_credentials"},
                request_id=request_id,
                ip_address=ip_address,
            )
            raise AppError(
                status_code=401,
                code="INVALID_CREDENTIALS",
                message_ar=(
                    "البريد الإلكتروني أو كلمة المرور غير صحيحة. "
                    "تحقق من البيانات وحاول مجدداً."
                ),
                message_en="Invalid email or password. Check your credentials and try again.",
            )

        locked_until = _utc(candidate.locked_until)
        if locked_until is not None and locked_until > now:
            # Verify dummy anyway for consistent timing, then return generic lock/denied
            self._passwords.verify_password(password, self._passwords.dummy_hash)
            raise AppError(
                status_code=429,
                code="ACCOUNT_LOCKED",
                message_ar="تم قفل المحاولات مؤقتاً بسبب تكرار الفشل. انتظر قليلاً ثم أعد المحاولة.",
                message_en="Too many failed attempts. Wait before trying again.",
            )

        if not self._passwords.verify_password(password, candidate.password_hash):
            new_attempts = candidate.failed_attempts + 1
            new_locked_until: datetime | None = None
            if new_attempts >= self._settings.lockout_threshold:
                exponent = min(new_attempts - self._settings.lockout_threshold, 6)
                lock_seconds = min(
                    self._settings.lockout_base_seconds * (2**exponent),
                    self._settings.lockout_max_seconds,
                )
                new_locked_until = now + timedelta(seconds=lock_seconds)
            self._repo.record_login_failure(candidate.user_id, new_attempts, new_locked_until)
            self._repo.insert_audit_log(
                restaurant_id=None,
                actor_user_id=candidate.user_id,
                event_type="LOGIN_FAILED",
                target_type="user",
                target_id=str(candidate.user_id),
                metadata={"attempts": new_attempts},
                request_id=request_id,
                ip_address=ip_address,
            )
            raise AppError(
                status_code=401,
                code="INVALID_CREDENTIALS",
                message_ar=(
                    "البريد الإلكتروني أو كلمة المرور غير صحيحة. "
                    "تحقق من البيانات وحاول مجدداً."
                ),
                message_en="Invalid email or password. Check your credentials and try again.",
            )

        if not candidate.is_active:
            raise AppError(
                status_code=403,
                code="ACCOUNT_SUSPENDED",
                message_ar="تم تعليق حسابك. تواصل مع إدارة المنصة أو مالك المطعم.",
                message_en="Your account has been suspended. Contact support.",
            )

        memberships = (
            []
            if candidate.is_platform_admin
            else self._repo.get_user_memberships(candidate.user_id)
        )
        active_memberships = [m for m in memberships if m.status == "active"]

        if not candidate.is_platform_admin and not active_memberships:
            raise AppError(
                status_code=403,
                code="ACCOUNT_SUSPENDED",
                message_ar="لا يوجد مطعم نشط مرتبط بحسابك حالياً.",
                message_en="No active restaurant is associated with this account.",
            )

        active_restaurant_id = (
            None if candidate.is_platform_admin else active_memberships[0].restaurant_id
        )
        role: RoleType = (
            "platform_admin" if candidate.is_platform_admin else active_memberships[0].role
        )

        self._repo.record_login_success(candidate.user_id)

        session_id = uuid7()
        family_id = uuid7()
        refresh_token = generate_refresh_token()
        refresh_hash = hash_sha256(refresh_token)
        refresh_exp = now + timedelta(days=self._settings.jwt_refresh_expire_days)

        self._repo.create_session(
            session_id=session_id,
            user_id=candidate.user_id,
            active_restaurant_id=active_restaurant_id,
            refresh_hash=refresh_hash,
            family_id=family_id,
            expires_at=refresh_exp,
        )

        access_token, expires_in = self._jwt.create_access_token(
            user_id=candidate.user_id,
            session_id=session_id,
            is_platform_admin=candidate.is_platform_admin,
        )

        self._repo.insert_audit_log(
            restaurant_id=active_restaurant_id,
            actor_user_id=candidate.user_id,
            event_type="LOGIN_SUCCESS",
            target_type="session",
            target_id=str(session_id),
            metadata={"role": role},
            request_id=request_id,
            ip_address=ip_address,
        )

        return TokenPairResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=expires_in,
            must_change_password=candidate.must_change_password,
            active_restaurant_id=active_restaurant_id,
            role=role,
            memberships=active_memberships,
        )

    def refresh(self, *, refresh_token: str, request_id: str, ip_address: str) -> TokenPairResponse:
        now = datetime.now(UTC)
        rec = self._repo.get_refresh_session(hash_sha256(refresh_token))
        if rec is None:
            raise AppError(
                status_code=401,
                code="UNAUTHORIZED",
                message_ar="رمز التجديد غير صالح. يرجى تسجيل الدخول مجدداً.",
                message_en="Invalid refresh token. Please sign in again.",
            )

        # Distinguish suspension revocation from token reuse/theft (AUT-05)
        if (
            rec.revoke_reason == "suspended"
            or not rec.user_active
            or rec.restaurant_status == "suspended"
        ):
            raise AppError(
                status_code=403,
                code="ACCOUNT_SUSPENDED",
                message_ar="تم تعليق الحساب أو المطعم. تواصل مع إدارة المنصة.",
                message_en="Account or restaurant has been suspended.",
            )

        # Reuse detection (AUT-04): rotated token presented again -> revoke entire family + audit
        if rec.is_rotated:
            self._repo.revoke_token_family(rec.family_id, "reuse_detected")
            self._repo.insert_audit_log(
                restaurant_id=rec.active_restaurant_id,
                actor_user_id=rec.user_id,
                event_type="REFRESH_TOKEN_REUSE_DETECTED",
                target_type="token_family",
                target_id=str(rec.family_id),
                metadata={"session_id": str(rec.session_id)},
                request_id=request_id,
                ip_address=ip_address,
            )
            logger.warning(
                "refresh_token_reuse_detected",
                user_id=str(rec.user_id),
                family_id=str(rec.family_id),
            )
            raise AppError(
                status_code=401,
                code="TOKEN_REUSE_DETECTED",
                message_ar=(
                    "تم اكتشاف إعادة استخدام رمز تجديد منتهٍ وإيقاف الجلسة للحماية. "
                    "سجّل الدخول مجدداً."
                ),
                message_en=(
                    "Refresh token reuse detected; session family revoked. "
                    "Please sign in again."
                ),
            )

        exp_utc = _utc(rec.expires_at)
        if rec.revoked_at is not None or exp_utc is None or exp_utc <= now:
            raise AppError(
                status_code=401,
                code="SESSION_REVOKED",
                message_ar="انتهت صلاحية الجلسة. يرجى تسجيل الدخول مجدداً.",
                message_en="Session is revoked or expired. Please sign in again.",
            )

        new_session_id = uuid7()
        new_refresh = generate_refresh_token()
        new_expires = now + timedelta(days=self._settings.jwt_refresh_expire_days)
        self._repo.rotate_session(
            old_session_id=rec.session_id,
            new_session_id=new_session_id,
            user_id=rec.user_id,
            active_restaurant_id=rec.active_restaurant_id,
            new_refresh_hash=hash_sha256(new_refresh),
            family_id=rec.family_id,
            expires_at=new_expires,
        )

        memberships = [] if rec.is_platform_admin else self._repo.get_user_memberships(rec.user_id)
        active_memberships = [m for m in memberships if m.status == "active"]
        role: RoleType = "platform_admin"
        if not rec.is_platform_admin:
            matched = next(
                (m for m in active_memberships if m.restaurant_id == rec.active_restaurant_id),
                None,
            )
            if matched is None:
                raise AppError(
                    status_code=403,
                    code="MEMBERSHIP_INACTIVE",
                    message_ar="تم إيقاف صلاحيتك على هذا المطعم.",
                    message_en="Your membership on this restaurant is no longer active.",
                )
            role = matched.role

        access_token, expires_in = self._jwt.create_access_token(
            user_id=rec.user_id,
            session_id=new_session_id,
            is_platform_admin=rec.is_platform_admin,
        )
        return TokenPairResponse(
            access_token=access_token,
            refresh_token=new_refresh,
            expires_in=expires_in,
            active_restaurant_id=rec.active_restaurant_id,
            role=role,
            memberships=active_memberships,
        )

    def logout(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        restaurant_id: UUID | None,
        request_id: str,
        ip_address: str,
    ) -> None:
        self._repo.revoke_session_by_id(session_id, "logout")
        self._repo.insert_audit_log(
            restaurant_id=restaurant_id,
            actor_user_id=user_id,
            event_type="LOGOUT",
            target_type="session",
            target_id=str(session_id),
            metadata=None,
            request_id=request_id,
            ip_address=ip_address,
        )

    def switch_restaurant(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        target_restaurant_id: UUID,
        request_id: str,
        ip_address: str,
    ) -> tuple[UUID, RoleType]:
        new_role = self._repo.switch_session_restaurant(
            session_id=session_id,
            user_id=user_id,
            new_restaurant_id=target_restaurant_id,
        )
        self._repo.insert_audit_log(
            restaurant_id=target_restaurant_id,
            actor_user_id=user_id,
            event_type="SWITCH_RESTAURANT",
            target_type="restaurant",
            target_id=str(target_restaurant_id),
            metadata={"role": new_role},
            request_id=request_id,
            ip_address=ip_address,
        )
        return target_restaurant_id, new_role

    def change_password(
        self,
        *,
        user_id: UUID,
        email: str,
        current_password: str,
        new_password: str,
        request_id: str,
        ip_address: str,
    ) -> None:
        candidate = self._repo.get_login_candidate(email)
        if candidate is None or not self._passwords.verify_password(
            current_password, candidate.password_hash
        ):
            raise AppError(
                status_code=401,
                code="INVALID_CREDENTIALS",
                message_ar="كلمة المرور الحالية غير صحيحة.",
                message_en="Current password is incorrect.",
            )
        new_hash = self._passwords.hash_password(new_password)
        self._repo.update_password_hash(user_id, new_hash)
        self._repo.insert_audit_log(
            restaurant_id=None,
            actor_user_id=user_id,
            event_type="PASSWORD_CHANGED",
            target_type="user",
            target_id=str(user_id),
            metadata=None,
            request_id=request_id,
            ip_address=ip_address,
        )

    def create_restaurant_with_owner(
        self,
        *,
        session_id: UUID,
        actor_user_id: UUID,
        payload: CreateRestaurantRequest,
        request_id: str,
    ) -> CreateRestaurantResponse:
        temp_password = f"Rip#{secrets.token_urlsafe(12)}"
        owner_hash = self._passwords.hash_password(temp_password, check_strength=False)
        restaurant_id = uuid7()
        owner_user_id = uuid7()
        membership_id = uuid7()
        owner_email = payload.owner_email.strip().lower()

        self._repo.create_restaurant_with_owner(
            session_id=session_id,
            restaurant_id=restaurant_id,
            name_ar=payload.name_ar,
            name_en=payload.name_en,
            timezone_name=payload.timezone,
            base_currency=payload.base_currency,
            cutoff_hour=payload.business_day_cutoff_hour,
            owner_user_id=owner_user_id,
            owner_email=owner_email,
            owner_name=payload.owner_full_name,
            owner_hash=owner_hash,
            membership_id=membership_id,
            actor_user_id=actor_user_id,
            request_id=request_id,
        )
        return CreateRestaurantResponse(
            restaurant_id=restaurant_id,
            owner_user_id=owner_user_id,
            owner_email=owner_email,
            temporary_password=temp_password,
            must_change_password=True,
        )
