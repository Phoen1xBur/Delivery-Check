import re
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _validate_optional_hhmm(value: str | None) -> str | None:
    if value is None or value == "":
        return value
    if not TIME_HHMM_RE.match(value):
        raise ValueError("Time must be in HH:mm format or empty")
    return value


class LoginRequest(BaseModel):
    login: str = Field(..., min_length=1, max_length=30)
    password: str = Field(..., min_length=1, max_length=128)


class UserPublic(BaseModel):
    id: int
    login: str
    is_admin: bool
    deleted: bool = False


class LoginResponse(BaseModel):
    token: str
    expires_at: datetime
    user: UserPublic


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=4, max_length=128)


class OrganizationOut(BaseModel):
    id: int
    org_id: str
    org_name: str
    org_code: str


class OrderOut(BaseModel):
    id: int
    code: int
    order_time: str
    step: str
    addr_phone: str
    can_delivered: str
    courier_received: str
    courier_gave: str
    last: str
    description: str
    organization_id: str
    deleted: bool
    delivery: bool
    create_date: date
    unique_code: str


class OrderListResponse(BaseModel):
    items: list[OrderOut]
    total: int


class OrderCreateRequest(BaseModel):
    create_date: date
    description: str = Field(..., min_length=1, max_length=5000)
    code: int = Field(default=0, ge=0, le=999999)
    order_time: str = Field(default="00:00", max_length=5)
    step: str = Field(default="00:00", max_length=5)
    addr_phone: str = Field(default="+7", max_length=1000)
    can_delivered: str = Field(default="00:00", max_length=5)
    organization_id: str = Field(default="", max_length=40)
    delivery: bool = True

    @field_validator("order_time", "step", "can_delivered")
    @classmethod
    def check_hhmm(cls, v: str) -> str:
        if not TIME_HHMM_RE.match(v):
            raise ValueError("Time must be in HH:mm format")
        return v


class OrderPatchRequest(BaseModel):
    courier_received: str | None = Field(default=None, max_length=200)
    courier_gave: str | None = Field(default=None, max_length=5)
    can_delivered: str | None = Field(default=None, max_length=5)
    last: str | None = Field(default=None, max_length=5)
    description: str | None = Field(default=None, max_length=5000)
    deleted: bool | None = None

    @field_validator("courier_gave", "can_delivered")
    @classmethod
    def check_optional_hhmm(cls, v: str | None) -> str | None:
        return _validate_optional_hhmm(v)


class UserCreateRequest(BaseModel):
    login: str = Field(..., min_length=1, max_length=30)
    password: str = Field(..., min_length=4, max_length=128)
    is_admin: bool = False

    @field_validator("login")
    @classmethod
    def strip_login(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Login cannot be empty")
        return cleaned


class UserPatchRequest(BaseModel):
    password: str | None = Field(default=None, min_length=4, max_length=128)
    is_admin: bool | None = None
    deleted: bool | None = None


class AuditEntryOut(BaseModel):
    created_at: str
    user: str
    caption_action: str
    action: str
    ip_address: str | None = None
    source: Literal["api", "legacy"]


class AuditListResponse(BaseModel):
    items: list[AuditEntryOut]
