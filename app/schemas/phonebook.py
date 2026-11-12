"""Публичные схемы телефонного справочника.

Справочник открыт для всех без авторизации, поэтому схемы отдают только
контакты: ни ``username``, ни служебных полей синхронизации здесь нет.
Дерево собирается из редактируемой таблицы узлов (``phonebook_nodes``),
а не из разбора строк AD: админская структура приоритетна.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
)

from app.schemas.employee import _none_to_blank

#: Имя псевдо-узла для сотрудников без отдела. Такие карточки показываются
#: в дереве, иначе они выпадали бы из навигации: у них нет ``node_id``.
NO_DEPARTMENT_NAME = "Без отдела"


class PublicNode(BaseModel):
    """Узел публичного дерева справочника.

    ``count`` — число активных сотрудников во всём поддереве, а не только
    в узле: клик по филиалу должен показывать и его подразделения. У
    псевдо-узла «Без отдела» ``id is None`` — у него нет строки в БД.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID | None = None
    name: str
    node_type: str
    count: int = 0
    phone: str | None = None
    email: str | None = None
    site: str | None = None
    address: str | None = None
    children: list[PublicNode] = Field(default_factory=list)


class PublicEntry(BaseModel):
    """Карточка публичного справочника: рабочие контакты без служебного.

    ``username`` (логин AD) и следы синхронизации намеренно не отдаются:
    справочник открыт всем, и логин в нём не нужен.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    first_name: str
    last_name: str
    position: str | None = None
    phone: str | None = None
    mobile_phone: str | None = None
    email: str | None = None
    note: str | None = None
    messenger: str | None = None

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _blank_names(cls, value: object) -> str:
        return _none_to_blank(value)

    @computed_field
    @property
    def display_name(self) -> str:
        """«Фамилия Имя», как принято в русских интерфейсах."""
        return " ".join(part for part in (self.last_name, self.first_name) if part)


class NodeCreate(BaseModel):
    """Создание узла структуры администратором.

    Филиал всегда корень (``parent_id is None``), подразделение обязано
    быть вложено в филиал или в другой отдел — это же правило держит
    CHECK-ограничение в БД, но сервис проверяет раньше и понятнее.
    """

    model_config = ConfigDict(extra="forbid")

    node_type: Literal["branch", "department"]
    name: str = Field(min_length=1, max_length=255)
    parent_id: UUID | None = None
    phone: str | None = Field(default=None, max_length=50)
    email: str | None = Field(default=None, max_length=255)
    site: str | None = Field(default=None, max_length=255)
    address: str | None = Field(default=None, max_length=500)


class NodeUpdate(BaseModel):
    """Частичная правка узла: переименование, перенос, контакты, порядок.

    ``node_type`` менять нельзя: перевод отдела в филиал менял бы форму
    дерева целиком, а админ может создать филиал заново. ``ad_path``
    тоже не редактируется — это ключ синхронизации, а не данные админа.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255)
    parent_id: UUID | None = None
    phone: str | None = Field(default=None, max_length=50)
    email: str | None = Field(default=None, max_length=255)
    site: str | None = Field(default=None, max_length=255)
    address: str | None = Field(default=None, max_length=500)
    sort_order: int | None = None


class AdminNodeRead(BaseModel):
    """Узел структуры для панели администратора.

    В отличие от ``PublicNode`` здесь плоская форма (без вложенных
    ``children``): панель редактирует родителя отдельно, дереву она нужна
    как список строк. Счётчики — прямые, без поддерева: решение о
    переносе или удалении принимается по содержимому самого узла.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_id: UUID | None
    node_type: str
    name: str
    ad_path: str | None = None
    sort_order: int
    is_mapped: bool
    phone: str | None = None
    email: str | None = None
    site: str | None = None
    address: str | None = None
    employees_count: int = 0
    children_count: int = 0


class EmployeeOrderRequest(BaseModel):
    """Порядок сотрудников узла: идентификаторы в нужной последовательности.

    Чужие идентификаторы (из другого узла) — ошибка запроса, а не тихий
    частичный результат: админ должен увидеть, что порядок не сохранился.
    """

    model_config = ConfigDict(extra="forbid")

    employee_ids: list[UUID] = Field(min_length=1)


class FeedbackCreate(BaseModel):
    """Сообщение из формы обратной связи на странице справочника.

    Форма открыта всем без авторизации, поэтому «имя» и «контакт» —
    необязательные строки свободной формы, а не поля профиля. Минимум на
    сообщении отсекает случайные клики и пустые заявки.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=100)
    contact: str | None = Field(default=None, max_length=100)
    message: str = Field(min_length=10, max_length=2000)

    @field_validator("message", "name", "contact", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class FeedbackAccepted(BaseModel):
    """Заявка создана: номер показываем отправителю — по нему он ссылается в переписке."""

    ticket_id: UUID
    number: int
