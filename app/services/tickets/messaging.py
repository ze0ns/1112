"""Переписка в тикете.

Сообщение — единственная причина, по которой закрытый тикет возвращается в
работу, и делает это только заявитель. Инженер обязан сначала взять тикет,
иначе он пишет в «мёртвую» заявку, а статус при этом не меняется самовольно.

Строка тикета блокируется ``FOR UPDATE``: иначе параллельные «закрыть» и
«ответить» породили бы ``in_progress`` тикет с выставленным ``closed_at``.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.core.security import Principal
from app.infrastructure.db.models import (
    Ticket,
    TicketAction,
    TicketMessage,
    TicketStatus,
)
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.schemas import MessageCreate
from app.services.tickets.logs import add_log


class TicketMessageService:
    def __init__(
        self,
        session: AsyncSession,
        tickets: TicketRepository,
        messages: MessageRepository,
        logs: LogRepository,
    ) -> None:
        self._session = session
        self._tickets = tickets
        self._messages = messages
        self._logs = logs

    async def add_employee_message(
        self, actor: Principal, ticket_id: UUID, data: MessageCreate
    ) -> TicketMessage:
        """Ответ заявителя. Закрытый тикет при этом реанимируется."""
        ticket = await self._locked(ticket_id)
        if ticket.employee_id != actor.id:
            raise NotFound("Тикет не найден")

        reopened = ticket.status is TicketStatus.CLOSED
        if reopened:
            ticket.status = TicketStatus.IN_PROGRESS
            ticket.closed_at = None

        created = await self._messages.add(
            TicketMessage(ticket_id=ticket.id, author_employee_id=actor.id, body=data.body)
        )
        if reopened:
            # Порядок зафиксирован планом: сначала REOPENED, затем MESSAGE_ADDED.
            await add_log(
                self._logs,
                ticket.id,
                TicketAction.REOPENED,
                actor=actor,
                text="Тикет возвращён в работу сообщением заявителя",
                details={"from": TicketStatus.CLOSED.value, "to": TicketStatus.IN_PROGRESS.value},
            )
        await add_log(
            self._logs,
            ticket.id,
            TicketAction.MESSAGE_ADDED,
            actor=actor,
            text=f"Сообщение заявителя: {actor.name}",
            details={"reopened": reopened},
        )

        await self._session.commit()
        # Связи (автор, вложения) обязаны быть загружены: сериализация в
        # async-контексте не умеет поднимать их лениво.
        posted = await self._messages.get_loaded(created.id)
        assert posted is not None  # pragma: no cover - только что создан
        return posted

    async def add_user_message(
        self, actor: Principal, ticket_id: UUID, data: MessageCreate
    ) -> TicketMessage:
        """Ответ инженера или администратора. Статус не трогает."""
        ticket = await self._locked(ticket_id)
        self._guard_staff_can_write(actor, ticket)

        created = await self._messages.add(
            TicketMessage(ticket_id=ticket.id, author_user_id=actor.id, body=data.body)
        )
        await add_log(
            self._logs,
            ticket.id,
            TicketAction.MESSAGE_ADDED,
            actor=actor,
            text=f"Ответ исполнителя: {actor.name}",
        )

        await self._session.commit()
        # Связи (автор, вложения) обязаны быть загружены: сериализация в
        # async-контексте не умеет поднимать их лениво.
        posted = await self._messages.get_loaded(created.id)
        assert posted is not None  # pragma: no cover - только что создан
        return posted

    # -- служебное -------------------------------------------------------
    async def _locked(self, ticket_id: UUID) -> Ticket:
        ticket = await self._tickets.get_for_update(ticket_id)
        if ticket is None:
            raise NotFound("Тикет не найден")
        return ticket

    @staticmethod
    def _guard_staff_can_write(actor: Principal, ticket: Ticket) -> None:
        """Инженер — только по взятому им тикету, администратор — по любому."""
        if actor.kind != "user":
            raise Forbidden("Действие доступно только сотрудникам ИТ-отдела")

        if actor.is_admin:
            return

        if ticket.assignee_id != actor.id:
            raise Forbidden("Ответ возможен только по взятому в работу тикету")

        if ticket.status is TicketStatus.NEW:
            raise Conflict("Сначала возьмите тикет в работу")
        if ticket.status is TicketStatus.CLOSED:
            raise Conflict("Тикет закрыт: возобновить переписку может только заявитель")
