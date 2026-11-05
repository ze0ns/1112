"""Жизненный цикл тикета: взятие в работу и закрытие.

Переходы (PLAN.md раздел 4): ``new -> in_progress`` (take), ``in_progress ->
closed`` (close), ``closed -> in_progress`` — только сообщением заявителя
(см. ``messaging``). Любое другое сочетание отвергается как ``Conflict``.

Все изменения идут через ``get_for_update``: гонка двух инженеров за один
тикет должна закончиться 409 у проигравшего, а не двумя «владельцами».
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.core.logging import get_logger
from app.core.security import Principal
from app.infrastructure.db.models import Ticket, TicketAction, TicketStatus
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository
from app.services.tickets.logs import add_log

logger = get_logger(__name__)


class TicketWorkflowService:
    def __init__(
        self,
        session: AsyncSession,
        tickets: TicketRepository,
        logs: LogRepository,
        users: UserRepository,
    ) -> None:
        self._session = session
        self._tickets = tickets
        self._logs = logs
        self._users = users

    async def take(self, actor: Principal, ticket_id: UUID) -> Ticket:
        """Взять тикет в работу: только новый и ещё не назначенный."""
        self._require_staff(actor)
        ticket = await self._locked(ticket_id)

        if ticket.status is TicketStatus.CLOSED:
            raise Conflict("Закрытый тикет нельзя взять в работу")
        if ticket.assignee_id is not None or ticket.status is TicketStatus.IN_PROGRESS:
            raise Conflict("Тикет уже взят в работу")
        if ticket.status is not TicketStatus.NEW:
            raise Conflict("Взять в работу можно только новый тикет")

        previous = ticket.status
        # Связь, а не только FK: объект тикета лежит в identity map, и ответ без
        # этого вернул бы assignee=None, хотя исполнитель уже назначен.
        assignee = await self._users.get_by_id(actor.id)
        if assignee is None:
            raise NotFound("Учётная запись исполнителя не найдена")
        ticket.status = TicketStatus.IN_PROGRESS
        ticket.assignee = assignee

        await add_log(
            self._logs,
            ticket.id,
            TicketAction.ASSIGNED,
            actor=actor,
            text=f"Исполнитель назначен: {actor.name}",
            details={"assignee": actor.name},
        )
        await add_log(
            self._logs,
            ticket.id,
            TicketAction.STATUS_CHANGED,
            actor=actor,
            text=f"Статус изменён: {previous.value} → {ticket.status.value}",
            details={"from": previous.value, "to": ticket.status.value},
        )

        await self._session.commit()
        logger.info("ticket %s taken by %s", ticket.id, actor.name)
        return await self._detail(ticket.id)

    async def close(self, actor: Principal, ticket_id: UUID) -> Ticket:
        """Закрыть тикет: только из in_progress и только исполнителю либо админу."""
        self._require_staff(actor)
        ticket = await self._locked(ticket_id)

        if not actor.is_admin and ticket.assignee_id != actor.id:
            raise Forbidden("Закрыть тикет может только его исполнитель")
        if ticket.status is TicketStatus.CLOSED:
            raise Conflict("Тикет уже закрыт")
        if ticket.status is not TicketStatus.IN_PROGRESS:
            raise Conflict("Закрыть можно только тикет в работе")

        previous = ticket.status
        ticket.status = TicketStatus.CLOSED
        ticket.closed_at = datetime.now(UTC)

        await add_log(
            self._logs,
            ticket.id,
            TicketAction.STATUS_CHANGED,
            actor=actor,
            text=f"Статус изменён: {previous.value} → {ticket.status.value}",
            details={"from": previous.value, "to": ticket.status.value},
        )

        await self._session.commit()
        logger.info("ticket %s closed by %s", ticket.id, actor.name)
        return await self._detail(ticket.id)

    # -- служебное -------------------------------------------------------
    @staticmethod
    def _require_staff(actor: Principal) -> None:
        if actor.kind != "user":
            raise Forbidden("Действие доступно только сотрудникам ИТ-отдела")

    async def _locked(self, ticket_id: UUID) -> Ticket:
        ticket = await self._tickets.get_for_update(ticket_id)
        if ticket is None:
            raise NotFound("Тикет не найден")
        return ticket

    async def _detail(self, ticket_id: UUID) -> Ticket:
        detail = await self._tickets.get_detail(ticket_id)
        if detail is None:  # pragma: no cover - тикет только что использовался
            raise NotFound("Тикет не найден")
        return detail
