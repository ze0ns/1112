"""Chat messages attached to a ticket."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.employee import Employee
from app.infrastructure.db.models.mixins import UUIDPrimaryKeyMixin
from app.infrastructure.db.models.user import User

if TYPE_CHECKING:
    from app.infrastructure.db.models.attachment import TicketAttachment
    from app.infrastructure.db.models.ticket import Ticket


class TicketMessage(UUIDPrimaryKeyMixin, Base):
    """A single message in the ticket chat.

    The author is either an AD employee (requester) or a local user
    (engineer/admin), never both: ``num_nonnulls(...) = 1`` enforces the XOR at
    the database level.
    """

    __tablename__ = "ticket_messages"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(author_employee_id, author_user_id) = 1",
            name="one_author",
        ),
        Index("ix_ticket_messages_ticket_created", "ticket_id", "created_at"),
        Index("ix_ticket_messages_ticket_seq", "ticket_id", "seq"),
    )

    ticket_id: Mapped[UUID] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    author_employee_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("employees.id", ondelete="RESTRICT")
    )
    author_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), nullable=False
    )  # monotonic insertion order; created_at is identical inside one transaction
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    ticket: Mapped[Ticket] = relationship(back_populates="messages", lazy="raise")
    author_employee: Mapped[Employee | None] = relationship(lazy="selectin")
    author_user: Mapped[User | None] = relationship(lazy="selectin")
    attachments: Mapped[list[TicketAttachment]] = relationship(
        back_populates="message",
        lazy="raise",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
