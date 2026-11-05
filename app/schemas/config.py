"""Схемы конфигурации AD и SMTP.

Принцип: зашифрованные колонки (``*_encrypted``) не покидают слой БД — в Read
их заменяет булев флаг ``*_password_set``.

Семантика Update-полей разная, и это намеренно:

* секреты (``bind_password``, ``password``): ``null`` **или** пустая строка —
  «не менять». Пустое поле в форме админки означает «я его не трогал», а
  случайно стёртый пароль сервисной учётки обрушил бы и SSO, и почту. Смена
  пароля всегда явная: передан непустой значение;
* e-mail (``from_email``, ``it_email``): ``null`` — не менять, ``""`` —
  очистить. Здесь пустое значение безопасно.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.infrastructure.db.models.enums import SMTPEncryption
from app.schemas.common import normalize_email, with_secret_flag

MAX_SECRET_LENGTH = 256


def _optional_email(value: str | None) -> str | None:
    """``None`` — поле не трогали, ``""`` — очищено, иначе проверенный адрес."""
    return None if value is None else normalize_email(value)


class LDAPConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    host: str
    port: int
    use_ssl: bool
    base_dn: str
    bind_dn: str
    user_filter: str
    bind_password_set: bool = False
    last_sync_at: datetime | None = None
    last_sync_status: str | None = None
    last_sync_error: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _mask_secret(cls, data: Any) -> dict[str, Any]:
        return with_secret_flag(data, "bind_password_encrypted", "bind_password_set")


class LDAPConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    use_ssl: bool | None = None
    base_dn: str | None = Field(default=None, max_length=255)
    bind_dn: str | None = Field(default=None, max_length=255)
    user_filter: str | None = Field(default=None, max_length=512)
    #: Пароль сервисной учётки; сервис шифрует перед записью. Пусто = не менять.
    bind_password: str | None = Field(default=None, max_length=MAX_SECRET_LENGTH)

    @field_validator("host", "base_dn", "bind_dn", "user_filter")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()

    @model_validator(mode="after")
    def _require_a_change(self) -> LDAPConfigUpdate:
        if not self.model_fields_set:
            raise ValueError("Нужно изменить хотя бы один параметр")
        return self


class SMTPConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    host: str
    port: int
    encryption: SMTPEncryption
    username: str | None = None
    from_email: str
    it_email: str
    timeout: int
    password_set: bool = False

    @model_validator(mode="before")
    @classmethod
    def _mask_secret(cls, data: Any) -> dict[str, Any]:
        return with_secret_flag(data, "password_encrypted", "password_set")


class SMTPConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    encryption: SMTPEncryption | None = None
    username: str | None = Field(default=None, max_length=255)
    #: Пароль SMTP; сервис шифрует перед записью. Пусто = не менять.
    password: str | None = Field(default=None, max_length=MAX_SECRET_LENGTH)
    from_email: str | None = Field(default=None, max_length=255)
    it_email: str | None = Field(default=None, max_length=255)
    timeout: int | None = Field(default=None, ge=1, le=120)

    @field_validator("host", "username")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()

    @field_validator("from_email", "it_email")
    @classmethod
    def _email(cls, value: str | None) -> str | None:
        return _optional_email(value)

    @model_validator(mode="after")
    def _require_a_change(self) -> SMTPConfigUpdate:
        if not self.model_fields_set:
            raise ValueError("Нужно изменить хотя бы один параметр")
        return self


class SMTPTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to_email: str = Field(min_length=3, max_length=255)

    @field_validator("to_email")
    @classmethod
    def _valid_recipient(cls, value: str) -> str:
        normalized = normalize_email(value)
        if not normalized:
            raise ValueError("Укажите адрес получателя тестового письма")
        return normalized


class SMTPTestResult(BaseModel):
    """Результат синхронной проверки SMTP."""

    status: str = "sent"
    to: str
    message_id: str | None = None


class SyncAccepted(BaseModel):
    """Синхронизация AD ушла в фон: 202 без ожидания обхода каталога."""

    status: str = "scheduled"
    detail: str = "Синхронизация запущена, следите за последним статусом в этом разделе"
