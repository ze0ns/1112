"""Employee directory synchronised from Active Directory."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, true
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

    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    email: Mapped[str | None] = mapped_column(String(255), index=True)
    first_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default=""
    )
    last_name: Mapped[str] = mapped_column(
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
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default=true())
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Поля, которые администратор изменил вручную. Синхронизация с AD их
    #: пропускает, иначе правка «телефон добавочный 3081» жила бы до первого
    #: прохода каталога. Список сбрасывается отдельным действием.
    manual_fields: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=sql_text("'[]'::jsonb")
    )
