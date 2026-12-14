"""Чтение тикетов: разделение контуров заявителя и инженера.

Граница прав simple и жёсткая: заявитель получает **404** на чужой тикет, а не
403 — существование чужой заявки не раскрывается (PLAN.md раздел 7).
"""

from __future__ import annotations

from uuid import UUID

from app.core.exceptions import NotFound
from app.core.security import Principal
from app.infrastructure.db.models import Ticket, TicketAttachment, TicketStatus
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.tickets import TicketRepository


class TicketQueryService:
    def __init__(self, tickets: TicketRepository, attachments: AttachmentRepository) -> None:
        self._tickets = tickets
        self._attachments = attachments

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
        q: str | None = None,
        category_id: UUID | None = None,
        sort: str = "created_desc",
    ) -> tuple[list[Ticket], int]:
        """Общий пул инженеров: все тикеты компании с фильтрами и поиском."""
        return await self._tickets.list_for_workspace(
            status,
            page,
            size,
            assignee_id=assignee_id,
            unassigned_only=unassigned_only,
            q=q,
            category_id=category_id,
            sort=sort,
        )

    async def get_workspace(self, ticket_id: UUID) -> Ticket:
        ticket = await self._tickets.get_detail(ticket_id)
        if ticket is None:
            raise NotFound("Тикет не найден")
        return ticket

    async def get_status(self, ticket_id: UUID) -> TicketStatus | None:
        """Прежний статус для письма о смене состояния (без загрузки карточки)."""
        return await self._tickets.get_status(ticket_id)

    async def get_ticket(self, actor: Principal, ticket_id: UUID) -> Ticket:
        """Карточка с учётом прав: заявитель — только своя, staff — любая.

        Единая точка, чтобы маршрут не расходилcя с сервисом в правиле
        «чужой тикет = 404».
        """
        ticket = await self._tickets.get_detail(ticket_id)
        if ticket is None:
            raise NotFound("Тикет не найден")
        if actor.kind == "employee" and ticket.employee_id != actor.id:
            raise NotFound("Тикет не найден")
        return ticket

    async def get_attachment(
        self, actor: Principal, ticket_id: UUID, attachment_id: UUID
    ) -> TicketAttachment:
        """Метаданные вложения, если принципал имеет право его читать."""
        await self.get_ticket(actor, ticket_id)
        attachment = await self._attachments.get(attachment_id)
        if attachment is None or attachment.ticket_id != ticket_id:
            raise NotFound("Вложение не найдено")
        return attachment
