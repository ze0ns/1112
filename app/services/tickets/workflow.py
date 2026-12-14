"""Жизненный цикл тикета: взятие в работу и закрытие.

Переходы (PLAN.md раздел 4): ``new -> in_progress`` (take), ``in_progress ->
closed`` (close), ``closed -> in_progress`` — только сообщением заявителя
(см. ``messaging``). Любое другое сочетание отвергается как ``Conflict``.

Все изменения идут через ``get_for_update``: гонка двух инженеров за один
тикет должна закончиться 409 у проигравшего, а не двумя «владельцами».
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.core.logging import get_logger
from app.core.security import Principal
from app.infrastructure.db.models import Ticket, TicketAction, TicketStatus, User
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

    async def close(
        self,
        actor: Principal,
        ticket_id: UUID,
        worked_hours: Decimal | None = None,
    ) -> Ticket:
        """Закрыть тикет: только из in_progress и только исполнителю либо админу.

        ``worked_hours`` — отработанные часы (необязательно): значение ставится
        только когда передано, при переоткрытии и повторном закрытии старое
        остаётся до явного указания нового.
        """
        self._require_staff(actor)
        ticket = await self._locked(ticket_id)

        if not actor.is_admin and ticket.assignee_id != actor.id:
            raise Forbidden("Закрыть тикет может только его исполнитель")
        if ticket.status is TicketStatus.CLOSED:
            raise Conflict("Тикет уже закрыт")
        if ticket.status not in (TicketStatus.IN_PROGRESS, TicketStatus.WAITING):
            raise Conflict("Закрыть можно только заявку в работе или ожидающую заявителя")

        previous = ticket.status
        ticket.status = TicketStatus.CLOSED
        ticket.closed_at = datetime.now(UTC)
        if worked_hours is not None:
            ticket.worked_hours = worked_hours

        details: dict[str, str] = {"from": previous.value, "to": ticket.status.value}
        if worked_hours is not None:
            details["worked_hours"] = str(worked_hours)

        await add_log(
            self._logs,
            ticket.id,
            TicketAction.STATUS_CHANGED,
            actor=actor,
            text=f"Статус изменён: {previous.value} → {ticket.status.value}",
            details=details,
        )

        await self._session.commit()
        logger.info("ticket %s closed by %s", ticket.id, actor.name)
        return await self._detail(ticket.id)

    async def wait_for_applicant(self, actor: Principal, ticket_id: UUID) -> Ticket:
        """Отложить заявку: исполнитель ждёт реакции заявителя."""
        self._require_staff(actor)
        ticket = await self._locked(ticket_id)

        if not actor.is_admin and ticket.assignee_id != actor.id:
            raise Forbidden("Отложить заявку может только её исполнитель")
        if ticket.status is TicketStatus.CLOSED:
            raise Conflict("Закрытую заявку нельзя отложить")
        if ticket.status is TicketStatus.WAITING:
            raise Conflict("Заявка уже ждёт заявителя")
        if ticket.status is not TicketStatus.IN_PROGRESS:
            raise Conflict("Отложить можно только заявку в работе")

        previous = ticket.status
        ticket.status = TicketStatus.WAITING

        await add_log(
            self._logs,
            ticket.id,
            TicketAction.STATUS_CHANGED,
            actor=actor,
            text=f"Статус изменён: {previous.value} → {ticket.status.value}",
            details={"from": previous.value, "to": ticket.status.value},
        )

        await self._session.commit()
        logger.info("ticket %s waiting for applicant", ticket.id)
        return await self._detail(ticket.id)

    async def list_assignees(self) -> list[User]:
        """Кандидаты в исполнители: активные локальные учётные записи."""
        return await self._users.list_active_staff()

    async def assign(self, actor: Principal, ticket_id: UUID, assignee_id: UUID) -> Ticket:
        """Передать заявку другому исполнителю.

        Инженер может передать только свою заявку, администратор — любую
        незакрытую. Назначение на новую заявку сразу переводит её в работу:
        иначе она осталась бы «свободной» в фильтре пула, хотя исполнитель уже
        есть. Повторное назначение того же человека — идемпотентный 200 без
        записи в аудит.
        """
        self._require_staff(actor)
        ticket = await self._locked(ticket_id)

        if ticket.status is TicketStatus.CLOSED:
            raise Conflict("Закрытую заявку нельзя передать другому исполнителю")

        target = await self._users.get_by_id(assignee_id)
        if target is None:
            raise NotFound("Исполнитель не найден")
        if not target.is_active:
            raise Conflict("Учётная запись исполнителя отключена")

        if ticket.assignee_id is None:
            if not actor.is_admin:
                raise Forbidden("Сначала возьмите заявку в работу")
        elif not actor.is_admin and ticket.assignee_id != actor.id:
            raise Forbidden("Передать заявку может только её исполнитель")

        if ticket.assignee_id == target.id:
            return await self._detail(ticket.id)

        previous = ticket.assignee
        previous_name = previous.full_name if previous is not None else None
        previous_status = ticket.status

        ticket.assignee = target
        if ticket.status is TicketStatus.NEW:
            ticket.status = TicketStatus.IN_PROGRESS

        await add_log(
            self._logs,
            ticket.id,
            TicketAction.ASSIGNED,
            actor=actor,
            text=(
                f"Исполнитель изменён: {previous_name} → {target.full_name}"
                if previous_name
                else f"Исполнитель назначен: {target.full_name}"
            ),
            details={
                "from": previous.login if previous is not None else None,
                "to": target.login,
            },
        )
        if previous_status is not ticket.status:
            await add_log(
                self._logs,
                ticket.id,
                TicketAction.STATUS_CHANGED,
                actor=actor,
                text=f"Статус изменён: {previous_status.value} → {ticket.status.value}",
                details={"from": previous_status.value, "to": ticket.status.value},
            )

        await self._session.commit()
        logger.info("ticket %s assigned to %s by %s", ticket.id, target.login, actor.name)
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
