"""Authentication, RBAC, Admin, and Security API schemas (Stage 3)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

RoleType = Literal["platform_admin", "owner", "manager", "viewer"]
TenantRoleType = Literal["owner", "manager", "viewer"]
IntegrationScopeType = Literal["sales", "inventory", "expenses", "purchases"]


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)
    password: str = Field(..., min_length=1, max_length=256)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=16, max_length=512)


class LogoutRequest(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=512)


class SwitchRestaurantRequest(BaseModel):
    restaurant_id: UUID


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=10, max_length=256)


class MembershipSummary(BaseModel):
    restaurant_id: UUID
    name_ar: str
    name_en: str | None = None
    role: TenantRoleType
    status: str


class TokenPairResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105
    expires_in: int
    must_change_password: bool = False
    active_restaurant_id: UUID | None = None
    role: RoleType | None = None
    memberships: list[MembershipSummary] = Field(default_factory=list)


class MeResponse(BaseModel):
    user_id: UUID
    email: str
    full_name: str
    is_platform_admin: bool
    active_restaurant_id: UUID | None = None
    role: RoleType | None = None
    memberships: list[MembershipSummary] = Field(default_factory=list)


class CreateRestaurantRequest(BaseModel):
    name_ar: str = Field(..., min_length=2, max_length=200)
    name_en: str | None = Field(default=None, max_length=200)
    timezone: str = Field(default="Asia/Aden", max_length=64)
    base_currency: Literal["YER", "SAR", "USD"] = "YER"
    business_day_cutoff_hour: int = Field(default=4, ge=0, le=23)
    owner_email: str = Field(..., min_length=3, max_length=320)
    owner_full_name: str = Field(..., min_length=2, max_length=150)


class CreateRestaurantResponse(BaseModel):
    restaurant_id: UUID
    owner_user_id: UUID
    owner_email: str
    temporary_password: str
    must_change_password: bool = True


class SuspendResponse(BaseModel):
    status: Literal["suspended"] = "suspended"
    target_id: UUID


class BranchCreateRequest(BaseModel):
    name_ar: str = Field(..., min_length=2, max_length=150)
    name_en: str | None = Field(default=None, max_length=150)


class BranchResponse(BaseModel):
    id: UUID
    restaurant_id: UUID
    name_ar: str
    name_en: str | None = None
    is_active: bool


class MemberInviteRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)
    full_name: str = Field(..., min_length=2, max_length=150)
    role: TenantRoleType
    temporary_password: str = Field(..., min_length=10, max_length=256)


class MembershipResponse(BaseModel):
    id: UUID
    restaurant_id: UUID
    user_id: UUID
    role: TenantRoleType
    is_active: bool


class IntegrationKeyCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    scopes: list[IntegrationScopeType] = Field(..., min_length=1)


class IntegrationKeyCreateResponse(BaseModel):
    id: UUID
    restaurant_id: UUID
    name: str
    key_prefix: str
    api_key: str
    scopes: list[IntegrationScopeType]


class IntegrationKeySummary(BaseModel):
    id: UUID
    restaurant_id: UUID
    name: str
    key_prefix: str
    scopes: list[str]
    is_active: bool
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None


class AuditLogItem(BaseModel):
    id: UUID
    restaurant_id: UUID | None = None
    actor_user_id: UUID | None = None
    event_type: str
    target_type: str | None = None
    target_id: str | None = None
    request_id: str
    created_at: datetime
