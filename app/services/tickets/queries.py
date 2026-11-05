"""Чтение тикетов: разделение контуров заявителя и инженера.

Граница прав simple и жёсткая: заявитель получает **404** на чужой тикет, а не
403 — существование чужой заявки не раскрывается (PLAN.md раздел 7).
"""

from __future__ import annotations

from uuid import UUID

from app.core.exceptions import NotFound
from app.infrastructure.db.models import Ticket, TicketStatus
from app.infrastructure.repositories.tickets import TicketRepository


class TicketQueryService:
    def __init__(self, tickets: TicketRepository) -> None:
        self._tickets = tickets

    async def list_my(
        self,
        employee_id: UUID,
        status: TicketStatus | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[Ticket], int]:
        """История заявителя: только его собственные тикеты."""
        return await self._tickets.list_for_employee(employee_id, status, page, size)

    async def get_my(self, ticket_id: UUID, employee_id: UUID) -> Ticket:
        ticket = await self._tickets.get_detail(ticket_id)
        if ticket is None or ticket.employee_id != employee_id:
            raise NotFound("Тикет не найден")
        return ticket

    async def list_workspace(
        self,
        status: TicketStatus | None = None,
        page: int = 1,
        size: int = 20,
        *,
        assignee_id: UUID | None = None,
        unassigned_only: bool = False,
    ) -> tuple[list[Ticket], int]:
        """Общий пул инженеров: все тикеты компании с фильтрами."""
        return await self._tickets.list_for_workspace(
            status,
            page,
            size,
            assignee_id=assignee_id,
            unassigned_only=unassigned_only,
        )

    async def get_workspace(self, ticket_id: UUID) -> Ticket:
        ticket = await self._tickets.get_detail(ticket_id)
        if ticket is None:
            raise NotFound("Тикет не найден")
        return ticket
