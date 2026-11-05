"""Схемы локальных учётных записей (инженеры и администратор)."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import MIN_PASSWORD_LENGTH
from app.infrastructure.db.models.enums import UserRole
from app.schemas.common import normalize_email

LOGIN_PATTERN = r"^[a-zA-Z0-9_.-]{3,64}$"
#: 72 байта — физический предел bcrypt; больше обрезать бессмысленно.
MAX_PASSWORD_LENGTH = 72


class UserShort(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    login: str
    full_name: str


class UserRead(UserShort):
    email: str | None = None
    role: UserRole
    is_active: bool


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: str = Field(pattern=LOGIN_PATTERN)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
    full_name: str = Field(min_length=1, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    role: UserRole = UserRole.ENGINEER

    @field_validator("login", mode="before")
    @classmethod
    def _trim_login(cls, value: object) -> object:
        """Пробелы по краям — артефакт вставки из буфера, а не часть логина."""
        return value.strip() if isinstance(value, str) else value

    @field_validator("login")
    @classmethod
    def _lowercase_login(cls, value: str) -> str:
        """Регистр не несёт смысла: логин хранится и ищется в нижнем."""
        return value.lower()

    @field_validator("full_name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("full_name не может быть пустым")
        return cleaned

    @field_validator("email")
    @classmethod
    def _blank_email_to_none(cls, value: str | None) -> str | None:
        """Пустая строка в форме = «без e-mail», а не «невалидный адрес»."""
        if value is None or not value.strip():
            return None
        return normalize_email(value)


class UserUpdate(BaseModel):
    """Частичное обновление; пароль меняется только если он передан."""

    model_config = ConfigDict(extra="forbid")

    password: str | None = Field(
        default=None, min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH
    )
    full_name: str | None = Field(default=None, min_length=1, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    role: UserRole | None = None
    is_active: bool | None = None

    @field_validator("full_name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("full_name не может быть пустым")
        return cleaned

    @field_validator("email")
    @classmethod
    def _email(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_email(value)
