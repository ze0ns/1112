"""Employee directory synchronised from Active Directory."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    false,
    true,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.mixins import UUIDPrimaryKeyMixin


class Employee(UUIDPrimaryKeyMixin, Base):
    """A company employee imported from AD (ticket requester).

    ``username`` is the AD ``sAMAccountName`` and is the natural key used by
    the SSO flow. Employees are never deleted: records missing from AD are
    only flagged with ``is_active = false`` so that existing tickets keep a
    valid ``employee_id``.
    """

    __tablename__ = "employees"
    __table_args__ = (
        # Разделы и группы публичного справочника собираются из полей
        # карточки, поэтому выборки всегда идут по активным записям.
        Index("ix_employees_org_active", "organization", "is_active"),
        Index("ix_employees_dept_active", "department", "is_active"),
        # «Кому выдан доступ» — штатный фильтр админского списка.
        Index("ix_employees_service_access", "service_access"),
    )

    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    email: Mapped[str | None] = mapped_column(String(255), index=True)
    #: Организация (AD-атрибут ``company``) — верхний уровень публичного
    #: справочника: разделы-вкладки собираются из её различных значений.
    organization: Mapped[str | None] = mapped_column(String(255))
    first_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default=""
    )
    last_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default=""
    )
    #: Отчество. В AD живёт в ``cn`` («Фамилия Имя Отчество»); если запись не
    #: разбивается на три слова — пустое, как у большинства сотрудников.
    middle_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default=""
    )
    department: Mapped[str | None] = mapped_column(String(255))
    position: Mapped[str | None] = mapped_column(String(150))
    phone: Mapped[str | None] = mapped_column(String(50))
    mobile_phone: Mapped[str | None] = mapped_column(String(50))
    note: Mapped[str | None] = mapped_column(String(500))
    #: Мессенджер в формате демо-справочника: «telegram:login», «wa:+7…»,
    #: «skype:login». В AD такого атрибута нет — заполняется администратором.
    messenger: Mapped[str | None] = mapped_column(String(100))
    #: Узел дерева справочника (филиал/отдел). Синхронизация проставляет его по
    #: пути ``department``, ручной перенос администратора закрепляет поле.
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("phonebook_nodes.id", ondelete="SET NULL"), index=True
    )
    #: Порядок отображения в отделе: задаётся администратором, иначе — по ФИО.
    sort_order: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default=sql_text("0")
    )
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default=true())
    #: Личное разрешение войти в сервис. Учитывается только в режиме
    #: ``selected`` (``service_access_configuration``); в режиме ``all`` входит
    #: любой активный сотрудник AD, и флаг ничего не меняет.
    #:
    #: Поле намеренно не входит в ``_TRACKED_FIELDS`` синхронизации: решение о
    #: доступе принимает ИТ-отдел, каталог его не перезаписывает.
    service_access: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default=false()
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Поля, которые администратор изменил вручную. Синхронизация с AD их
    #: пропускает, иначе правка «телефон добавочный 3081» жила бы до первого
    #: прохода каталога. Список сбрасывается отдельным действием.
    manual_fields: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=sql_text("'[]'::jsonb")
    )
