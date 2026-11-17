"""Схемы тикетов."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.infrastructure.db.models.enums import TicketAction, TicketStatus
from app.schemas.attachment import AttachmentRead
from app.schemas.category import CategoryRead
from app.schemas.employee import EmployeeRead, EmployeeShort
from app.schemas.message import MessageRead
from app.schemas.user import UserShort

MIN_SUBJECT_LENGTH = 3
MAX_SUBJECT_LENGTH = 200  # размер колонки tickets.subject
MAX_DESCRIPTION_LENGTH = 10000


def _reject_blank(value: str, message: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(message)
    return cleaned


class TicketCreate(BaseModel):
    """JSON/`multipart`-часть создания тикета; файл идёт отдельным полем формы."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=MIN_SUBJECT_LENGTH, max_length=MAX_SUBJECT_LENGTH)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION_LENGTH)
    category_id: UUID

    @field_validator("subject")
    @classmethod
    def _strip_subject(cls, value: str) -> str:
        return _reject_blank(value, "Тема не может быть пустой")

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str) -> str:
        return _reject_blank(value, "Описание не может быть пустым")


class TicketAssign(BaseModel):
    """Передача заявки другому исполнителю."""

    model_config = ConfigDict(extra="forbid")

    assignee_id: UUID


class TicketClose(BaseModel):
    """Закрытие заявки: исполнитель указывает отработанные часы.

    Поле необязательно: заявка может быть закрыта без учёта времени.
    Значение — до ``9999.99``, точность до четверти часа вполне покрывается
    двумя знаками после запятой.
    """

    model_config = ConfigDict(extra="forbid")

    worked_hours: Decimal | None = Field(
        default=None,
        ge=0,
        le=9999.99,
        max_digits=6,
        decimal_places=2,
        description="Отработанные часы, например 1.5",
    )


class TicketRead(BaseModel):
    """Пункт списка: связей достаточно, истории нет."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    #: Человекочитаемый номер заявки («№ 12»): по нему ссылаются в письмах
    #: и переписке, UUID остаётся техническим идентификатором.
    number: int
    subject: str
    status: TicketStatus
    category: CategoryRead
    employee: EmployeeShort
    #: Нужен фронтенду для проверки прав: ``assignee`` — объект, но сравнение
    #: с текущим пользователем идёт по стабильному id, а не по вложенному полю.
    assignee_id: UUID | None = None
    assignee: UserShort | None = None
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None = None
    #: Часы, указанные исполнителем при закрытии (нет — закрыли без учёта).
    worked_hours: Decimal | None = None


class LogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    action: TicketAction
    text: str
    created_at: datetime


class TicketDetail(TicketRead):
    """Карточка тикета.

    Поля ``messages``/``logs``/``attachments`` идут из ``get_detail``: у модели
    эти коллекции объявлены как ``lazy="raise"``, поэтому сериализация пункта
    списка (``TicketRead``) обязана остаться на этом классе, иначе будет ошибка.
    """

    # Инженеру нужны контакты заявителя (ТЗ: справочник используется для
    # отображения контактных данных), поэтому карточка расширяет короткую
    # карточку из пункта списка. Заявитель видит здесь только свои же данные.
    employee: EmployeeRead
    description: str
    messages: list[MessageRead] = []
    logs: list[LogRead] = []
    attachments: list[AttachmentRead] = []
