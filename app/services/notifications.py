"""Постановка почтовых заданий в ``BackgroundTasks``.

Правило порядка: вызывать **после** коммита сервиса. Задание читает БД в
собственной сессии и ничего не увидит в незакоммиченной транзакции — письмо о
тикете, который так и не появился, хуже, чем молчание.

Передать в задание можно только сериализуемые id: объекты ORM после закрытия
сессии отсоединены, а ленивые связи под ``lazy="raise"``.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import BackgroundTasks

from app.infrastructure.db.models import TicketStatus
from app.workers import jobs


def schedule_ticket_created(background_tasks: BackgroundTasks, ticket_id: UUID) -> None:
    """Письмо в общий ящик ИТ о новой заявке."""
    background_tasks.add_task(jobs.send_ticket_created, str(ticket_id))


def schedule_message(background_tasks: BackgroundTasks, ticket_id: UUID, message_id: UUID) -> None:
    """Ответ инженера — заявителю; сообщение заявителя — исполнителю."""
    background_tasks.add_task(jobs.send_message, str(ticket_id), str(message_id))


def schedule_status_changed(
    background_tasks: BackgroundTasks,
    ticket_id: UUID,
    old: TicketStatus | str,
    new: TicketStatus | str,
) -> None:
    """Смена статуса — заявителю."""
    background_tasks.add_task(jobs.send_status_changed, str(ticket_id), str(old), str(new))


def schedule_assignment(
    background_tasks: BackgroundTasks,
    ticket_id: UUID,
    assignee_id: UUID,
) -> None:
    """Письмо исполнителю о назначении или смене исполнителя."""
    background_tasks.add_task(jobs.send_assignment, str(ticket_id), str(assignee_id))
