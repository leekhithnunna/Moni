"""Pydantic request/response models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Source = Literal["window", "process", "idle", "browser", "terminal"]
Role = Literal["user", "admin"]


def to_utc(value: datetime) -> datetime:
    """Treat naive datetimes as UTC; convert aware ones to UTC; drop sub-seconds."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).replace(microsecond=0)


def iso(value: datetime | None) -> str | None:
    """Canonical stored form, e.g. 2026-12-17T09:00:00+00:00 (sorts as text)."""
    return None if value is None else to_utc(value).isoformat()


# ---------- auth ----------


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    device_name: str = Field(min_length=1, max_length=128)


class LoginResponse(BaseModel):
    token: str
    role: Role
    expires_at: datetime


# ---------- events ----------


class EventIn(BaseModel):
    """One event from an agent. Unknown fields (including any user_id) are ignored:
    the owner always comes from the token."""

    client_event_id: str = Field(min_length=1, max_length=64)
    source: Source
    app_name: str | None = Field(default=None, max_length=256)
    title: str | None = Field(default=None, max_length=2048)
    extra: dict[str, Any] | None = None
    start_ts: datetime
    end_ts: datetime | None = None
    duration_sec: int | None = Field(default=None, ge=0)

    @field_validator("start_ts", "end_ts")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return None if value is None else to_utc(value)

    @model_validator(mode="after")
    def _end_after_start(self) -> EventIn:
        if self.end_ts is not None and self.end_ts < self.start_ts:
            raise ValueError("end_ts is before start_ts")
        return self


class IngestResponse(BaseModel):
    accepted: int


class EventOut(BaseModel):
    id: int
    user_id: int
    username: str
    device_name: str | None
    source: str
    app_name: str | None
    title: str | None
    extra: dict[str, Any] | None
    start_ts: str
    end_ts: str | None
    duration_sec: int | None


# ---------- users ----------


class UserOut(BaseModel):
    id: int
    username: str
    role: Role
    display_name: str | None
    created_at: str
    last_seen: str | None = None
    active_sessions: int = 0  # open, unexpired logins (agents + dashboard)


class RevokeOut(BaseModel):
    user_id: int
    username: str
    sessions_ended: int


class MeOut(BaseModel):
    id: int
    username: str
    role: Role
    session_id: int
    device_id: int | None


class TotalOut(BaseModel):
    """Summed duration for one group (an app, a user, a user+app pair, or a website)."""

    user_id: int | None
    username: str | None
    app_name: str | None
    domain: str | None = None
    total_sec: int
    events: int


class DailyOut(BaseModel):
    """Summed duration for one local calendar day (YYYY-MM-DD)."""

    day: str
    total_sec: int
    events: int


class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    role: Role = "user"
    display_name: str | None = Field(default=None, max_length=128)


class RoleChange(BaseModel):
    role: Role


class UserRoleOut(BaseModel):
    user_id: int
    username: str
    role: Role


class RegisterRequest(BaseModel):
    """Self-registration: always creates a 'user' (never an admin)."""

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    invite_code: str = Field(min_length=1, max_length=256)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)
