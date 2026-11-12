"""Публичные схемы телефонного справочника.

Справочник открыт для всех без авторизации, поэтому схемы отдают только
контакты: ни ``username``, ни служебных полей синхронизации здесь нет.
Дерево собирается из редактируемой таблицы узлов (``phonebook_nodes``),
а не из разбора строк AD: админская структура приоритетна.
"""

from __future__ import annotations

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
