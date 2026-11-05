"""Persistence adapter for the ticket audit trail.

``ticket_logs`` is append-only: this repository exposes ``add`` and reads, and
deliberately has no update or delete — history must not be rewritten.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import TicketAction, TicketLog


class LogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        ticket_id: UUID,
        action: TicketAction,
        *,
        actor_employee_id: UUID | None = None,
        actor_user_id: UUID | None = None,
        text: str = "",
        details: dict[str, Any] | None = None,
    ) -> TicketLog:
        log = TicketLog(
            ticket_id=ticket_id,
            action=action,
            actor_employee_id=actor_employee_id,
            actor_user_id=actor_user_id,
            text=text,
            details=details or {},
        )
        self._session.add(log)
        await self._session.flush()
        return log

    async def list_by_ticket(self, ticket_id: UUID) -> list[TicketLog]:
        """Audit trail in insertion order.

        Ordering uses ``seq`` because a single request writes several rows and
        they all share one transaction timestamp.
        """
        rows = await self._session.scalars(
            select(TicketLog).where(TicketLog.ticket_id == ticket_id).order_by(TicketLog.seq)
        )
        return list(rows.all())

    async def get(self, log_id: UUID) -> TicketLog | None:
        return await self._session.get(TicketLog, log_id)
