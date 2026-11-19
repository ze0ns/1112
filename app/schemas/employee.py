"""Схемы сотрудников из Active Directory."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.schemas.common import normalize_email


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
    middle_name: str

    @field_validator("first_name", "last_name", "middle_name", mode="before")
    @classmethod
    def _blank_names(cls, value: object) -> str:
        return _none_to_blank(value)

    @computed_field
    @property
    def display_name(self) -> str:
        """«Фамилия Имя Отчество», как принято в русских интерфейсах; иначе логин."""
        name = " ".join(
            part for part in (self.last_name, self.first_name, self.middle_name) if part
        )
        return name or self.username


class EmployeeRead(EmployeeShort):
    """Профиль для админского справочника."""

    email: str | None = None
    department: str | None = None
    position: str | None = None
    phone: str | None = None
    mobile_phone: str | None = None
    note: str | None = None
    messenger: str | None = None
    is_active: bool
    last_synced_at: datetime | None = None
    #: Узел справочника, куда помещена карточка; None — «Без отдела».
    node_id: UUID | None = None
    #: Организация (AD «company»): разделы публичного справочника.
    organization: str | None = None
    #: Порядок 1–100: виден и задаётся только администратором, в публичные
    #: схемы не попадает. 0 — не задан (алфавитный порядок в разделе).
    sort_order: int = 0
    #: Поля, которые синхронизация с AD больше не перезаписывает.
    manual_fields: list[str] = Field(default_factory=list)

    @field_validator("manual_fields", mode="before")
    @classmethod
    def _manual_fields_default(cls, value: object) -> list[str]:
        """Транзиентный объект до flush() несёт None вместо server_default."""
        return list(value) if value else []

    @field_validator("sort_order", mode="before")
    @classmethod
    def _order_none_is_zero(cls, value: object) -> object:
        """Тот же случай транзиентного объекта: колонка NOT NULL DEFAULT 0,
        но атрибут до flush() ещё None. «Не задано» = 0."""
        return 0 if value is None else value


class EmployeeAdminRead(EmployeeRead):
    """Карточка в админском справочнике: добавлено состояние доступа.

    Отдельная схема, потому что :class:`EmployeeRead` участвует ещё и в
    карточке заявки (``TicketDetail.employee``) — там признак доступа к
    сервису лишний.
    """

    #: Доступ выдан вручную. Учитывается только в режиме ``selected``.
    service_access: bool = False

    @field_validator("service_access", mode="before")
    @classmethod
    def _none_is_revoked(cls, value: object) -> bool:
        """Транзиентный объект до flush() несёт None вместо server_default."""
        return bool(value)


class EmployeeUpdate(BaseModel):
    """Частичное редактирование карточки сотрудника администратором.

    ``extra="forbid"`` не даёт случайно прислать ``username``, ``is_active`` или
    ``service_access``: логин — естественный ключ AD, активность приходит из
    каталога, а доступ к сервису меняется отдельным действием
    (``PUT /{employee_id}/access``), чтобы он не терялся в общей правке карточки.
    Отсутствующее поле не трогается; пустая строка в контактах означает
    «очистить».
    """

    model_config = ConfigDict(extra="forbid")

    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    #: Отчество — необязательное: пустая строка (и null в JSON) очищают поле.
    middle_name: str | None = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=255)
    department: str | None = Field(default=None, max_length=255)
    position: str | None = Field(default=None, max_length=150)
    phone: str | None = Field(default=None, max_length=50)
    mobile_phone: str | None = Field(default=None, max_length=50)
    note: str | None = Field(default=None, max_length=500)
    messenger: str | None = Field(default=None, max_length=100)
    #: Организация — раздел публичного справочника. Ручная правка закрепляется
    #: в ``manual_fields``: синхронизация не перезапишет её из AD.
    organization: str | None = Field(default=None, max_length=255)
    #: Порядок 1–100 (0 — не задан): кто раньше в списке своего отдела.
    #: ``None`` в JSON тоже означает «очистить» — колонка NOT NULL.
    sort_order: int | None = Field(default=None, ge=0, le=100)
    #: Перенос карточки в узел справочника вручную: закрепляется за
    #: карточкой (``manual_fields``), синхронизация размещения не трогает.
    node_id: UUID | None = None

    @field_validator("first_name", "last_name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("Имя не может быть пустым")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Имя не может быть пустым")
        return cleaned

    @field_validator("middle_name")
    @classmethod
    def _strip_middle(cls, value: str | None) -> str:
        """Отчество необязательное: null или пустая строка — очистить поле."""
        if value is None:
            return ""
        return value.strip()

    @field_validator("email")
    @classmethod
    def _email(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_email(value)

    @field_validator("messenger")
    @classmethod
    def _messenger(cls, value: str | None) -> str | None:
        """«Telegram:login» -> «telegram:login»: префикс в нижний регистр.

        Формат совпадает с демо-справочником: ``telegram:имя``, ``wa:+7…``,
        ``skype:логин``. Рендер на клиенте разбирает префикс и строит ссылку.
        """
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if ":" in cleaned:
            scheme, rest = cleaned.split(":", 1)
            cleaned = scheme.strip().lower() + ":" + rest.strip()
        return cleaned

    @field_validator("department", "position", "phone", "mobile_phone", "note", "organization")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("sort_order", mode="before")
    @classmethod
    def _empty_order_is_zero(cls, value: object) -> object:
        """Явный null или пустое поле формы означают «порядок не задан»."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return 0
        return value


class PhonebookEntry(EmployeeShort):
    """Строка телефонного справочника: только контакты, без служебных полей.

    ``is_active`` и ``last_synced_at`` намеренно не отдаются: справочник
    показывает только активных сотрудников, а дата синхронизации — деталь
    админ-панели.
    """

    email: str | None = None
    department: str | None = None
    position: str | None = None
    phone: str | None = None
    mobile_phone: str | None = None
    note: str | None = None
    messenger: str | None = None


class DepartmentNode(BaseModel):
    """Узел дерева отделов.

    Дерево строится из плоских строк AD с разделителем ``/``: отдельной
    таблицы иерархии нет, потому что источник истины — каталог. ``count`` —
    число активных сотрудников во всём поддереве, а не только в этом узле:
    клик по «Администрация» должен показывать и её подразделения.
    """

    name: str
    path: str
    count: int = 0
    children: list[DepartmentNode] = Field(default_factory=list)
