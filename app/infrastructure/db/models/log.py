"""Append-only audit trail for tickets."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, Index, String, func
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.enums import TicketAction
from app.infrastructure.db.models.mixins import UUIDPrimaryKeyMixin, pg_enum

if TYPE_CHECKING:
    from app.infrastructure.db.models.ticket import Ticket


class TicketLog(UUIDPrimaryKeyMixin, Base):
    """Immutable audit record: created, status changed, assigned, etc."""

    __tablename__ = "ticket_logs"
    __table_args__ = (
        Index("ix_ticket_logs_ticket_created", "ticket_id", "created_at"),
        Index("ix_ticket_logs_ticket_seq", "ticket_id", "seq"),
    )

    ticket_id: Mapped[UUID] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    actor_employee_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL")
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    action: Mapped[TicketAction] = mapped_column(
        pg_enum(TicketAction, "ticket_action"), nullable=False
    )
    text: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=sql_text("'{}'::jsonb")
    )
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), nullable=False
    )  # monotonic insertion order; created_at is identical inside one transaction
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    ticket: Mapped[Ticket] = relationship(back_populates="logs", lazy="raise")
