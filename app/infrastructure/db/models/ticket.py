"""Ticket aggregate root."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, Integer, Numeric, Sequence, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.category import Category
from app.infrastructure.db.models.employee import Employee
from app.infrastructure.db.models.enums import TicketStatus
from app.infrastructure.db.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin, pg_enum
from app.infrastructure.db.models.user import User

if TYPE_CHECKING:
    from app.infrastructure.db.models.attachment import TicketAttachment
    from app.infrastructure.db.models.log import TicketLog
    from app.infrastructure.db.models.message import TicketMessage


class Ticket(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A user request with a controlled lifecycle (new -> in_progress -> closed).

    Scalar lookups (category/employee/assignee) are eager-loaded with
    ``selectin`` because every ticket representation needs them. Collections
    (messages/attachments/logs) are ``lazy="raise"`` on purpose: a ticket list
    must not drag thousands of rows, so repositories load them explicitly with
    ``selectinload`` only for the detail view.
    """

    __tablename__ = "tickets"
    __table_args__ = (
        Index("ix_tickets_status_created", "status", "created_at"),
        Index("ix_tickets_employee_created", "employee_id", "created_at"),
        Index("ix_tickets_assignee_status", "assignee_id", "status"),
    )

    #: Сквозной человекочитаемый номер: Postgres-последовательность, а не
    #: ``max(number)+1`` — nextval атомарна при конкурентных созданиях. UUID
    #: остаётся техническим ключом, номером пользуются люди (письма, UI).
    #: Конструкция ``Sequence`` в колонке создаёт последовательность вместе с
    #: тестовой схемой, server_default заставляет ORM забрать значение через
    #: RETURNING сразу после INSERT.
    number: Mapped[int] = mapped_column(
        Integer,
        Sequence("ticket_number_seq"),
        nullable=False,
        server_default=text("nextval('ticket_number_seq')"),
    )

    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[TicketStatus] = mapped_column(
        pg_enum(TicketStatus, "ticket_status"),
        nullable=False,
        default=TicketStatus.NEW,
        server_default=text("'new'"),
    )

    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT"), nullable=False
    )
    employee_id: Mapped[UUID] = mapped_column(
        ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False
    )
    assignee_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Отработанные часы: исполнитель указывает их при закрытии заявки.
    #: Необязательно (``None`` — закрыли без учёта времени); при переоткрытии
    #: значение сохраняется и перезаписывается только следующим закрытием.
    worked_hours: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))

    category: Mapped[Category] = relationship(lazy="selectin")
    employee: Mapped[Employee] = relationship(lazy="selectin")
    assignee: Mapped[User | None] = relationship(lazy="selectin")

    messages: Mapped[list[TicketMessage]] = relationship(
        back_populates="ticket",
        lazy="raise",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="TicketMessage.seq",
    )
    attachments: Mapped[list[TicketAttachment]] = relationship(
        back_populates="ticket",
        lazy="raise",
        cascade="all, delete-orphan",
        passive_deletes=True,
        # Только файлы самой заявки: вложения сообщений живут в переписке и
        # показываются в пузыре реплики, а не дублируются в общем списке.
        primaryjoin=(
            "and_(Ticket.id == TicketAttachment.ticket_id,"
            " TicketAttachment.message_id.is_(None))"
        ),
        foreign_keys="TicketAttachment.ticket_id",
    )
    logs: Mapped[list[TicketLog]] = relationship(
        back_populates="ticket",
        lazy="raise",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="TicketLog.seq",
    )
