"""Схемы сообщений чата тикета."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.schemas.attachment import AttachmentRead
from app.schemas.employee import EmployeeShort
from app.schemas.user import UserShort

MAX_BODY_LENGTH = 10000


class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=MAX_BODY_LENGTH)

    @field_validator("body")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Сообщение не может быть пустым")
        return cleaned


class MessageRead(BaseModel):
    """Автор всегда один: сотрудник (SSO) или локальный пользователь (staff)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    body: str
    created_at: datetime
    author_employee: EmployeeShort | None = None
    author_user: UserShort | None = None
    attachments: list[AttachmentRead] = []

    @computed_field
    @property
    def author_kind(self) -> Literal["employee", "user", "system"]:
        if self.author_employee is not None:
            return "employee"
        if self.author_user is not None:
            return "user"
        return "system"

    @computed_field
    @property
    def author_name(self) -> str:
        if self.author_employee is not None:
            return self.author_employee.display_name
        if self.author_user is not None:
            return self.author_user.full_name
        return "Система"
