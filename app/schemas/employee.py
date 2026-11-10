"""Схемы сотрудников из Active Directory."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, computed_field, field_validator


def _none_to_blank(value: object) -> str:
    """ORM default применяется только на flush, а сериализовать могут и «пыльный» объект.

    Колонка ``NOT NULL DEFAULT ''``: в базе пустая строка всегда, но транзиентный
    экземпляр до ``flush()`` несёт ``None``.
    """
    return "" if value is None else str(value)


class EmployeeShort(BaseModel):
    """Минимум, нужный чату и списку тикетов."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    username: str
    first_name: str
    last_name: str

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _blank_names(cls, value: object) -> str:
        return _none_to_blank(value)

    @computed_field
    @property
    def display_name(self) -> str:
        """«Фамилия Имя», как принято в русских интерфейсах; иначе логин."""
        name = " ".join(part for part in (self.last_name, self.first_name) if part)
        return name or self.username


class EmployeeRead(EmployeeShort):
    """Профиль для админского справочника."""

    email: str | None = None
    department: str | None = None
    phone: str | None = None
    is_active: bool
    last_synced_at: datetime | None = None


class PhonebookEntry(EmployeeShort):
    """Строка телефонного справочника: только контакты, без служебных полей.

    ``is_active`` и ``last_synced_at`` намеренно не отдаются: справочник
    показывает только активных сотрудников, а дата синхронизации — деталь
    админ-панели.
    """

    email: str | None = None
    department: str | None = None
    phone: str | None = None
